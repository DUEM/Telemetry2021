"""gpstime/setup_chrony.py: chrony set up for GPS time, on a copy of a laptop's /etc (System76 Pop!_OS)."""

import pytest

import gpstime.setup_chrony as sc

CHRONY_CONF = """\
# Include configuration files found in /etc/chrony/conf.d.
confdir /etc/chrony/conf.d

pool ntp.ubuntu.com        iburst maxsources 4
pool 0.ubuntu.pool.ntp.org iburst maxsources 1

# Use time sources from DHCP.
sourcedir /run/chrony-dhcp

# Use NTP sources found in /etc/chrony/sources.d.
sourcedir /etc/chrony/sources.d

driftfile /var/lib/chrony/chrony.drift
rtcsync

# Step the system clock instead of slewing it if the adjustment is larger than
# one second, but only in the first three clock updates.
makestep 1 3

leapsectz right/UTC
"""
SYSTEM76_CONF = "authselectmode ignore\nnocerttimecheck 1\n"
SYSTEM76_SOURCES = """\
server virginia.time.system76.com iburst nts prefer trust
server ohio.time.system76.com iburst nts prefer trust
server paris.time.system76.com iburst nts prefer trust
"""


@pytest.fixture
def etc(tmp_path):
    chrony = tmp_path / "etc" / "chrony"
    (chrony / "conf.d").mkdir(parents=True)
    (chrony / "sources.d").mkdir()
    (chrony / "chrony.conf").write_text(CHRONY_CONF)
    (chrony / "conf.d" / "10-system76-nts.conf").write_text(SYSTEM76_CONF)
    (chrony / "sources.d" / "system76-nts.sources").write_text(SYSTEM76_SOURCES)
    return tmp_path


def read(root, path):
    return (root / path.lstrip("/")).read_text()


def test_backup_only():
    text, changed = sc.backup_only(SYSTEM76_SOURCES + "# server commented prefer\nrefclock SOCK /x prefer trust\n")
    assert changed == 3
    assert text.splitlines()[0] == "server virginia.time.system76.com iburst nts"
    # comments and the GPS refclock are not time servers: left alone
    assert text.splitlines()[-2:] == ["# server commented prefer", "refclock SOCK /x prefer trust"]
    assert sc.backup_only(text) == (text, 0)  # already done
    assert sc.backup_only("pool a.example iburst\n") == ("pool a.example iburst\n", 0)
    # as set up before December 2026: trust taken off again
    assert sc.backup_only("pool a.example iburst trust\n") == ("pool a.example iburst\n", 1)


def test_set_makestep_replaces_or_adds_it_once():
    once = sc.set_makestep(CHRONY_CONF)
    assert "makestep 1 3" not in once
    assert once.count(sc.MAKESTEP + "\n") == 1 and once.count(sc.MAKESTEP_COMMENT) == 1
    assert sc.set_makestep(once) == once
    added = sc.set_makestep("rtcsync")
    assert added.endswith(sc.MAKESTEP_COMMENT + "\n" + sc.MAKESTEP + "\n")


def test_setup_on_a_system76_laptop(etc, capsys):
    sc.main(["--root", str(etc)])

    gps = read(etc, "/etc/chrony/conf.d/20-telemetry-gps.conf")
    assert "refclock SOCK /run/chrony.telemetry.sock refid GPS" in gps and " delay 2.0 " in gps
    assert gps.rstrip().endswith(" prefer trust")
    sources = read(etc, "/etc/chrony/sources.d/system76-nts.sources")
    assert "prefer" not in sources and "trust" not in sources
    assert sources.count(" iburst nts\n") == 3
    main = read(etc, "/etc/chrony/chrony.conf")
    assert "makestep 1 -1" in main and "makestep 1 3" not in main
    assert "pool ntp.ubuntu.com        iburst maxsources 4\n" in main  # no prefer or trust: left as it was
    assert read(etc, "/etc/chrony/conf.d/10-system76-nts.conf") == SYSTEM76_CONF  # no time servers in it
    assert "/etc/chrony/conf.d/20-telemetry-gps.conf (new)" in capsys.readouterr().out


def test_setup_twice_changes_nothing_the_second_time(etc, capsys):
    sc.main(["--root", str(etc)])
    capsys.readouterr()
    sc.main(["--root", str(etc)])
    assert "already set up for GPS time: nothing to change" in capsys.readouterr().out
    assert len(sc.Setup(etc).all_backups()) == 1


def test_dry_run_changes_nothing(etc, capsys):
    sc.main(["--root", str(etc), "--dry-run"])
    assert read(etc, "/etc/chrony/chrony.conf") == CHRONY_CONF
    assert not (etc / "etc/chrony/conf.d/20-telemetry-gps.conf").exists()
    assert "Files to change:" in capsys.readouterr().out


def test_undo_puts_everything_back(etc, tmp_path):
    conf = tmp_path / "edited.conf"
    sc.main(["--root", str(etc)])
    # a second set-up after editing the .conf file: undo still goes back to before the first
    conf.write_text(sc.CONF_FILE.read_text().replace("offset 0.0", "offset 0.3"))
    setup = sc.Setup(etc, conf_file=conf.rename(tmp_path / "20-telemetry-gps.conf"))
    setup.apply(setup.plan()[0])

    sc.main(["--root", str(etc), "--undo"])

    assert read(etc, "/etc/chrony/chrony.conf") == CHRONY_CONF
    assert read(etc, "/etc/chrony/sources.d/system76-nts.sources") == SYSTEM76_SOURCES
    assert not (etc / "etc/chrony/conf.d/20-telemetry-gps.conf").exists()
    assert sc.Setup(etc).all_backups() == []  # moved aside
    with pytest.raises(SystemExit):
        sc.main(["--root", str(etc), "--undo"])


def test_without_confdir_the_file_is_included(etc):
    (etc / "etc/chrony/chrony.conf").write_text("server time.example iburst prefer\n")
    sc.main(["--root", str(etc)])
    main = read(etc, "/etc/chrony/chrony.conf")
    assert "include /etc/chrony/conf.d/20-telemetry-gps.conf" in main
    assert "server time.example iburst\n" in main


def test_socket_path_follows_the_receiver_config(etc, tmp_path):
    config = tmp_path / "config.yml"
    config.write_text("bandwidthLogInterval: 5.0\nchronySocket: /run/chrony.car.sock  # comment\n")
    setup = sc.Setup(etc, receiver_config=config)
    changes, notes = setup.plan()
    assert "refclock SOCK /run/chrony.car.sock " in changes["/etc/chrony/conf.d/20-telemetry-gps.conf"]
    assert any("/run/chrony.car.sock" in note for note in notes)


def test_repository_files_agree():
    """The socket in the .conf file is the one in Receiver/config.yml."""
    assert sc.socket_path_of(sc.CONF_FILE.read_text()) == sc.receiver_socket_path()


def test_apparmor_allows_the_socket_and_undo_removes_it(etc):
    profile = etc / "etc/apparmor.d/usr.sbin.chronyd"
    profile.parent.mkdir(parents=True)
    profile.write_text("profile chronyd /usr/sbin/chronyd {\n  #include <local/usr.sbin.chronyd>\n}\n")
    local = etc / "etc/apparmor.d/local/usr.sbin.chronyd"
    local.parent.mkdir()
    local.write_text("# Site-specific additions\n")

    sc.main(["--root", str(etc)])
    assert local.read_text().endswith("\n/run/chrony.telemetry.sock rw,\n")
    assert sc.Setup(etc).plan()[0] == {}  # not added twice

    sc.main(["--root", str(etc), "--undo"])
    assert local.read_text() == "# Site-specific additions\n"


def test_setup_from_before_december_2026_is_brought_up_to_date(etc, capsys):
    """Set-ups before December 2026 marked the time servers trust and gave the GPS delay 1.0: running the
    script again takes trust off the servers and installs the new GPS line."""
    sc.main(["--root", str(etc)])
    old_gps = read(etc, "/etc/chrony/conf.d/20-telemetry-gps.conf").replace(" delay 2.0 ", " delay 1.0 ")
    (etc / "etc/chrony/conf.d/20-telemetry-gps.conf").write_text(old_gps)
    main = (etc / "etc/chrony/chrony.conf")
    main.write_text(main.read_text().replace("maxsources 4\n", "maxsources 4 trust\n"))
    capsys.readouterr()

    sc.main(["--root", str(etc)])

    out = capsys.readouterr().out
    assert "prefer and trust taken off 1 time server line(s)" in out
    assert "pool ntp.ubuntu.com iburst maxsources 4\n" in read(etc, "/etc/chrony/chrony.conf")
    assert " delay 2.0 " in read(etc, "/etc/chrony/conf.d/20-telemetry-gps.conf")
