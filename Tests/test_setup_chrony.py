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


# --- the NTP server for the local network, on the wired Ethernet adapter only ---

SERVER_CONF = "/etc/chrony/conf.d/30-telemetry-server.conf"


def adapters(root, **kinds):
    """Fake /sys/class/net under root: name=wired, wifi, virtual (no device), or loopback."""
    for name, kind in kinds.items():
        path = root / "sys/class/net" / name
        path.mkdir(parents=True)
        (path / "type").write_text("772\n" if kind == "loopback" else "1\n")
        if kind in ("wired", "wifi"):
            (path / "device").mkdir()
        if kind == "wifi":
            (path / "wireless").mkdir()


def test_wired_interfaces_are_physical_ethernet_only(tmp_path):
    adapters(tmp_path, enp45s0="wired", wlp46s0="wifi", lo="loopback", docker0="virtual", enx00e04c="wired")
    (tmp_path / "sys/class/net/vethab12").mkdir()
    (tmp_path / "sys/class/net/vethab12/device").mkdir()  # virtual, even with a device
    assert sc.wired_interfaces(tmp_path / "sys/class/net") == ["enp45s0", "enx00e04c"]
    assert sc.wired_interfaces(tmp_path / "nothing") == []


def test_server_conf_binds_to_the_adapter_and_allows_the_local_network_only():
    conf = sc.server_conf("enp45s0")
    lines = [line for line in conf.splitlines() if line and not line.startswith("#")]
    assert lines[0] == "binddevice enp45s0"
    assert [line.split()[1] for line in lines if line.startswith("allow ")] == list(sc.PRIVATE_NETWORKS)
    assert "allow\n" not in conf and "allow all" not in conf  # never the whole internet
    assert lines[-1] == "local stratum 10"


def test_the_only_wired_adapter_serves_the_time(etc, capsys):
    adapters(etc, enp45s0="wired", wlp46s0="wifi", lo="loopback")
    sc.main(["--root", str(etc)])
    assert read(etc, SERVER_CONF) == sc.server_conf("enp45s0")
    assert "through wired Ethernet adapter enp45s0" in capsys.readouterr().out
    sc.main(["--root", str(etc)])
    assert "nothing to change" in capsys.readouterr().out

    sc.main(["--root", str(etc), "--undo"])
    assert not (etc / SERVER_CONF.lstrip("/")).exists()


def test_no_server_without_a_single_wired_adapter(etc, capsys):
    adapters(etc, wlp46s0="wifi")
    changes, notes = sc.Setup(etc).plan()
    assert SERVER_CONF not in changes and any("No wired Ethernet adapter" in n for n in notes)

    adapters(etc, enp45s0="wired", enx00e04c="wired")
    setup = sc.Setup(etc)
    changes, notes = setup.plan()
    assert SERVER_CONF not in changes and setup.server_interface is None
    assert any("More than one wired Ethernet adapter (enp45s0, enx00e04c)" in n for n in notes)

    sc.main(["--root", str(etc), "--ethernet", "enx00e04c"])
    assert "binddevice enx00e04c\n" in read(etc, SERVER_CONF)

    capsys.readouterr()
    sc.main(["--root", str(etc), "--no-server"])  # leaves the server as it is
    assert "binddevice enx00e04c\n" in read(etc, SERVER_CONF)
    assert "nothing to change" in capsys.readouterr().out


def test_ethernet_adapter_named(etc):
    adapters(etc, enp45s0="wired", wlp46s0="wifi")
    with pytest.raises(SystemExit, match="no network adapter eth9"):
        sc.Setup(etc, ethernet="eth9").plan()
    changes, notes = sc.Setup(etc, ethernet="wlp46s0").plan()  # allowed, with a warning
    assert "binddevice wlp46s0\n" in changes[SERVER_CONF]
    assert any(n.startswith("Warning: wlp46s0 does not look like a wired") for n in notes)


def test_without_confdir_the_server_file_is_included(etc):
    (etc / "etc/chrony/chrony.conf").write_text("server time.example iburst\n")
    adapters(etc, enp45s0="wired")
    sc.main(["--root", str(etc)])
    main = read(etc, "/etc/chrony/chrony.conf")
    assert main.count("include /etc/chrony/conf.d/30-telemetry-server.conf\n") == 1
    assert "include /etc/chrony/conf.d/20-telemetry-gps.conf" in main
    assert sc.Setup(etc).plan()[0] == {}


class FakeUfw:
    """Stands in for the ufw command: records the commands, reports `status`."""

    def __init__(self, status="Status: inactive\n"):
        self.status = status
        self.commands = []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        out = self.status if command == ["ufw", "status"] else "Rule added\n"
        return sc.subprocess.CompletedProcess(command, 0, out, "")


@pytest.fixture
def ufw(monkeypatch):
    fake = FakeUfw()
    monkeypatch.setattr(sc, "run", fake)
    monkeypatch.setattr(sc.shutil, "which", lambda name: "/usr/sbin/ufw" if name == "ufw" else None)
    return fake


def test_firewall_allows_ntp_on_the_adapter_only_and_undo_removes_it(etc, ufw, capsys):
    adapters(etc, enp45s0="wired")
    setup = sc.Setup(etc)
    backup = setup.apply(setup.plan()[0])
    sc.update_firewall(setup, backup)

    added = [c[1:] for c in ufw.commands if c[:2] == ["ufw", "allow"]]
    assert added == sc.ufw_rules("enp45s0")
    for rule in added:
        assert rule[:4] == ["allow", "in", "on", "enp45s0"] and rule[8:12] == ["port", "123", "proto", "udp"]
    assert not any(c[1] in ("enable", "disable", "reset", "default") for c in ufw.commands)
    out = capsys.readouterr().out
    assert "ufw is not active" in out and "sudo ufw allow 3000/tcp" in out
    assert setup.recorded_ufw_rules() == added
    assert not any("ufw-rules.txt" in line for line in setup.restore(backup))  # not a file to put back

    # set up again on another adapter: the old adapter's rules go
    ufw.commands.clear()
    adapters(etc, enx00e04c="wired")
    setup = sc.Setup(etc, ethernet="enx00e04c")
    backup = setup.apply(setup.plan()[0])
    sc.update_firewall(setup, backup)
    assert [c[2:] for c in ufw.commands if c[:2] == ["ufw", "delete"]] == sc.ufw_rules("enp45s0")

    ufw.commands.clear()
    sc.main(["--root", str(etc), "--undo"])  # not live: chrony's files only
    assert ufw.commands == []
    rules = sc.ufw_rules("enp45s0") + sc.ufw_rules("enx00e04c")
    sc.remove_firewall_rules(rules)
    assert [c[2:] for c in ufw.commands if c[:2] == ["ufw", "delete"]] == rules


def test_firewall_leaves_grafana_alone(etc, ufw, capsys):
    adapters(etc, enp45s0="wired")
    setup = sc.Setup(etc)
    setup.plan()
    ufw.status = "Status: active\n\nTo                         Action      From\n--                         ------      ----\n22/tcp                     ALLOW       Anywhere\n"
    sc.update_firewall(setup, None)
    assert "no rule for Grafana (TCP port 3000)" in capsys.readouterr().out
    assert not any("3000" in " ".join(c) for c in ufw.commands)

    ufw.status += "3000/tcp                   ALLOW       Anywhere\n"
    sc.update_firewall(setup, None)
    assert "Grafana" not in capsys.readouterr().out


def test_no_ufw(etc, monkeypatch, capsys):
    monkeypatch.setattr(sc.shutil, "which", lambda name: None)
    adapters(etc, enp45s0="wired")
    setup = sc.Setup(etc)
    setup.plan()
    sc.update_firewall(setup, None)
    assert "ufw (the firewall) is not installed" in capsys.readouterr().out
    sc.remove_firewall_rules(sc.ufw_rules("enp45s0"))  # nothing to do, no error
