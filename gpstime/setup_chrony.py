#!/usr/bin/env python3
"""Set chrony up to take the laptop's time from the car's GPS, through the telemetry receiver.

    sudo python3 gpstime/setup_chrony.py            set chrony up (run it again after editing the .conf file)
    sudo python3 gpstime/setup_chrony.py --ethernet enp3s0   the same, naming the wired Ethernet adapter to serve
                                                    the time on (if there is more than one)
    sudo python3 gpstime/setup_chrony.py --undo     put chrony back as it was before the first set-up
    python3 gpstime/setup_chrony.py --dry-run       only show what would change (sudo only if chrony's files are
                                                    readable by root alone)

It:
1. copies gpstime/20-telemetry-gps.conf (the GPS refclock: chrony's main time source) into chrony's conf.d
   folder, with the socket path from chronySocket in Receiver/config.yml;
2. takes "prefer" and "trust" off every time server (server, pool and peer lines) in chrony.conf, conf.d/*.conf
   and sources.d/*.sources, so they are only the backup while no GPS time is coming in. The GPS is then the only
   "trust" source: the internet servers cannot reject it as disagreeing with them, so chrony goes back to GPS time
   as soon as it arrives again (e.g. when the car comes back into radio range);
3. changes makestep in chrony.conf to "makestep 1 -1": chrony steps the clock straight to GPS time whenever it
   is more than 1 s out, not just in its first three updates (at the track, the laptop may start minutes or hours
   out, and the receiver may be started long after chrony);
4. on Ubuntu, allows chronyd to create the socket in its AppArmor profile's local additions
   (/etc/apparmor.d/local/usr.sbin.chronyd), and reloads the profile;
5. makes chrony an NTP server for the local network, on the wired Ethernet adapter only (not Wi-Fi):
   30-telemetry-server.conf in conf.d binds chrony's server to that adapter (binddevice) and allows clients from
   private address ranges only. If the ufw firewall is installed, it adds rules allowing NTP (UDP port 123) in on
   that adapter from those ranges. It never enables, disables or resets ufw or changes any other rule, so rules
   for other services (e.g. Grafana, TCP port 3000) are not affected;
6. checks the new configuration, restarts chrony and shows its time sources.

Every file it changes is first copied to /var/backups/telemetry-gpstime/<date-time>/, which --undo restores
(--undo also deletes the firewall rules it added).
Only the Python standard library is used, so it runs with the system python3 under sudo. See gpstime/README.md.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONF_FILE = HERE / "20-telemetry-gps.conf"
RECEIVER_CONFIG = HERE.parent / "Receiver" / "config.yml"
BACKUPS = Path("/var/backups/telemetry-gpstime")
CREATED_LIST = "created-files.txt"  # in a backup: files the set-up added, which --undo deletes
MAKESTEP = "makestep 1 -1"
MAKESTEP_COMMENT = ("# Telemetry GPS time (gpstime/setup_chrony.py): step the clock whenever it is more than 1 s out, "
                    "not only in the first three updates")
SOURCE_DIRECTIVES = ("server", "pool", "peer")
# Ubuntu confines chronyd with AppArmor: the socket is allowed in the profile's local additions file
APPARMOR_PROFILE = "/etc/apparmor.d/usr.sbin.chronyd"
APPARMOR_LOCAL = "/etc/apparmor.d/local/usr.sbin.chronyd"
APPARMOR_COMMENT = "# Telemetry GPS time socket (gpstime/setup_chrony.py)"
# serving the time on the local network, on the wired Ethernet adapter only
SERVER_CONF_NAME = "30-telemetry-server.conf"
PRIVATE_NETWORKS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",  # private IPv4
                    "169.254.0.0/16",                                  # IPv4 link-local: a cable straight to a laptop
                    "fc00::/7", "fe80::/10")                           # private and link-local IPv6
UFW_COMMENT = "telemetry chrony NTP server"
UFW_RULES_LIST = "ufw-rules.txt"  # in a backup: the firewall rules the set-up added, which --undo deletes
# network interfaces that are not a physical wired adapter, even if they look like one
VIRTUAL_PREFIXES = ("lo", "docker", "veth", "br-", "virbr", "vbox", "vmnet", "tun", "tap", "wg", "zt", "tailscale")


# --- editing the configuration text (no files touched) ---

def backup_only(text):
    """Take "prefer" and "trust" off every server, pool and peer line, so the time servers are only the backup to
    the GPS: with "trust" they could reject the GPS (only less accurate, about +-0.5 s) as a falseticker.
    Returns (new text, lines changed)."""
    out, changed = [], 0
    for line in text.splitlines(keepends=True):
        words = line.split()
        if words and words[0] in SOURCE_DIRECTIVES and ("prefer" in words or "trust" in words):
            words = [w for w in words if w not in ("prefer", "trust")]
            indent = line[:len(line) - len(line.lstrip())]
            line = indent + " ".join(words) + ("\n" if line.endswith("\n") else "")
            changed += 1
        out.append(line)
    return "".join(out), changed


def set_makestep(text):
    """Make chrony.conf's makestep MAKESTEP (replacing any others), with MAKESTEP_COMMENT above it."""
    lines = text.splitlines(keepends=True)
    out, done = [], False
    for line in lines:
        words = line.split()
        if line.rstrip("\n") == MAKESTEP_COMMENT:
            continue  # put back above the makestep line below
        if words and words[0] == "makestep":
            if not done:
                out += [MAKESTEP_COMMENT + "\n", MAKESTEP + "\n"]
                done = True
            continue
        out.append(line)
    if not done:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out += ["\n", MAKESTEP_COMMENT + "\n", MAKESTEP + "\n"]
    return "".join(out)


def server_conf(interface):
    """The conf.d file that makes chrony an NTP server on `interface`, for private addresses only."""
    lines = [
        "# DUSC telemetry: serve this laptop's time (the car's GPS time, while the receiver is getting it) to other",
        "# computers on the local network, through the wired Ethernet adapter only (not Wi-Fi). Written by",
        "# gpstime/setup_chrony.py in the Telemetry2021 repository (see gpstime/README.md): run it again, rather",
        "# than editing this file, e.g. with --ethernet <adapter> for a different adapter.",
        "#",
        "# binddevice: answer NTP requests arriving on this adapter only",
        f"binddevice {interface}",
        "# allow: clients from private and link-local addresses only (not the internet)",
        *(f"allow {network}" for network in PRIVATE_NETWORKS),
        "# local: keep serving the time, at stratum 10, while chrony has neither GPS time nor internet time, so",
        "# the computers on the network still agree with this laptop (and so with its Grafana)",
        "local stratum 10",
    ]
    return "\n".join(lines) + "\n"


def wired_interfaces(net_dir):
    """The physical wired Ethernet adapters in `net_dir` (/sys/class/net): not Wi-Fi, loopback or virtual."""
    found = []
    for path in sorted(net_dir.iterdir()) if net_dir.is_dir() else []:
        name = path.name
        kind = path / "type"
        if (name.startswith(VIRTUAL_PREFIXES) or not (path / "device").exists()
                or (path / "wireless").exists() or (path / "phy80211").exists()
                or (kind.is_file() and kind.read_text().strip() != "1")):  # 1: Ethernet
            continue
        found.append(name)
    return found


def ufw_rules(interface):
    """The ufw rules (argument lists) allowing NTP in on `interface` from each private network."""
    return [["allow", "in", "on", interface, "from", network, "to", "any", "port", "123", "proto", "udp",
             "comment", UFW_COMMENT] for network in PRIVATE_NETWORKS]


def directive_args(text, name):
    """The first argument of every `name` line, e.g. the folders of confdir lines."""
    found = []
    for line in text.splitlines():
        words = line.split()
        if len(words) >= 2 and words[0] == name:
            found.append(words[1])
    return found


def socket_path_of(conf_text):
    for line in conf_text.splitlines():
        words = line.split()
        if len(words) >= 3 and words[:2] == ["refclock", "SOCK"]:
            return words[2]
    return None


def receiver_socket_path(config_file=RECEIVER_CONFIG):
    """chronySocket from Receiver/config.yml (read without the yaml package), or None."""
    try:
        text = config_file.read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.search(r"^chronySocket:\s*['\"]?([^'\"\s#]+)", text, re.MULTILINE)
    return match.group(1) if match else None


# --- the plan: which files change, and how ---

class Setup:
    """Works out and applies the changes, under `root` ("/" normally; a test folder in the tests)."""

    def __init__(self, root=Path("/"), conf_file=CONF_FILE, receiver_config=RECEIVER_CONFIG, ethernet=None,
                 serve=True):
        self.root = Path(root)
        self.conf_file = conf_file
        self.receiver_config = receiver_config
        self.ethernet = ethernet      # the adapter to serve the time on; None: the only wired one, if just one
        self.serve = serve
        self.server_interface = None  # set by plan(): the adapter chrony serves the time on, if any

    def real(self, path):
        """A path named in chrony's configuration (e.g. /etc/chrony/conf.d), under root."""
        return self.root / Path(path).relative_to("/")

    def chrony_conf(self):
        for path in ("/etc/chrony/chrony.conf", "/etc/chrony.conf"):
            if self.real(path).is_file():
                return path
        raise SystemExit("Cannot find chrony's configuration (/etc/chrony/chrony.conf or /etc/chrony.conf). "
                         "Is chrony installed? sudo apt install chrony")

    def plan(self):
        """{path (as chrony names it): new text} for every file that changes, and the notes to print."""
        notes = []
        changes = {}
        conf_path = self.chrony_conf()
        main = self.real(conf_path).read_text(encoding="utf-8")

        # 1. the GPS refclock file, in the first conf.d folder under /etc (or a new one, included from chrony.conf)
        conf_dirs = [d for d in directive_args(main, "confdir") if d.startswith("/etc/")]
        if conf_dirs:
            conf_dir = conf_dirs[0]
        else:
            conf_dir = str(Path(conf_path).parent / ("conf.d" if conf_path.startswith("/etc/chrony/") else "chrony.d"))
        gps_conf = f"{conf_dir}/{self.conf_file.name}"
        self.gps_conf = gps_conf
        new_gps = self.conf_file.read_text(encoding="utf-8")
        ours = socket_path_of(new_gps)
        wanted = receiver_socket_path(self.receiver_config)
        if wanted and ours and wanted != ours:
            new_gps = new_gps.replace(ours, wanted)
            notes.append(f"Socket {wanted} (chronySocket in Receiver/config.yml) used instead of {ours}")
        existing = self.real(gps_conf).read_text(encoding="utf-8") if self.real(gps_conf).is_file() else None
        if existing != new_gps:
            changes[gps_conf] = new_gps
        if not conf_dirs and f"include {gps_conf}" not in main:
            main = main.rstrip("\n") + f"\n\n# Telemetry GPS time (gpstime/setup_chrony.py)\ninclude {gps_conf}\n"

        # 2. every time server: not prefer, not trust (the backup to the GPS)
        files = [conf_path]
        for folder in conf_dirs:
            files += sorted(str(Path(folder) / p.name) for p in self.real(folder).glob("*.conf")
                            if p.name != self.conf_file.name)
        for folder in directive_args(main, "sourcedir"):
            if folder.startswith("/etc/") and self.real(folder).is_dir():
                files += sorted(str(Path(folder) / p.name) for p in self.real(folder).glob("*.sources"))
        for path in files:
            text = main if path == conf_path else self.real(path).read_text(encoding="utf-8")
            new, changed = backup_only(text)
            if changed:
                notes.append(f"{path}: prefer and trust taken off {changed} time server line(s)")
            if path == conf_path:
                main = new
            elif changed:
                changes[path] = new

        # 3. makestep, in chrony.conf itself: it is read after conf.d, so a makestep there would win
        main = set_makestep(main)
        if main != self.real(conf_path).read_text(encoding="utf-8"):
            changes[conf_path] = main

        # 4. AppArmor (Ubuntu): let chronyd create the socket, whatever its name
        profile = self.real(APPARMOR_PROFILE)
        if profile.is_file() and "local/usr.sbin.chronyd" in profile.read_text(encoding="utf-8"):
            local = self.real(APPARMOR_LOCAL)
            text = local.read_text(encoding="utf-8") if local.is_file() else ""
            rule = f"{socket_path_of(new_gps)} rw,"
            if rule not in [line.strip() for line in text.splitlines()]:
                if text and not text.endswith("\n"):
                    text += "\n"
                changes[APPARMOR_LOCAL] = text + f"{APPARMOR_COMMENT}\n{rule}\n"

        # 5. an NTP server for the local network, on the wired Ethernet adapter only
        if self.serve:
            interface = self.choose_interface(notes)
            if interface:
                self.server_interface = interface
                server_path = f"{conf_dir}/{SERVER_CONF_NAME}"
                text = server_conf(interface)
                existing = self.real(server_path).read_text(encoding="utf-8") if self.real(server_path).is_file() else None
                if existing != text:
                    changes[server_path] = text
                if not conf_dirs and f"include {server_path}" not in changes.get(conf_path, main):
                    changes[conf_path] = changes.get(conf_path, main).rstrip("\n") + f"\ninclude {server_path}\n"
        return changes, notes

    def choose_interface(self, notes):
        """The wired Ethernet adapter to serve the time on, or None (with a note saying why)."""
        net = self.real("/sys/class/net")
        wired = wired_interfaces(net)
        if self.ethernet:
            if not (net / self.ethernet).exists():
                raise SystemExit(f"There is no network adapter {self.ethernet}. Wired Ethernet adapters: "
                                 f"{', '.join(wired) or 'none found'} (ip link lists them all)")
            if self.ethernet not in wired:
                notes.append(f"Warning: {self.ethernet} does not look like a wired Ethernet adapter "
                             f"(wired: {', '.join(wired) or 'none found'}); serving the time on it anyway")
            return self.ethernet
        if len(wired) == 1:
            notes.append(f"Serving the time on the local network through wired Ethernet adapter {wired[0]}")
            return wired[0]
        if not wired:
            notes.append("No wired Ethernet adapter found, so chrony is not set up as a time server for the local "
                         "network. Plug the adapter in (e.g. a USB Ethernet adapter) and run this again, or name it "
                         "with --ethernet <adapter>")
        else:
            notes.append(f"More than one wired Ethernet adapter ({', '.join(wired)}), so chrony is not set up as "
                         "a time server: run this again with --ethernet <adapter>")
        return None

    def recorded_ufw_rules(self):
        """The firewall rules (argument lists) the set-ups added, from every backup."""
        rules = []
        for backup in self.all_backups():
            listed = backup / UFW_RULES_LIST
            for line in listed.read_text(encoding="utf-8").splitlines() if listed.is_file() else []:
                rule = line.split("\t")
                if line and rule not in rules:
                    rules.append(rule)
        return rules

    # --- applying, backing up and undoing ---

    def backups(self):
        return self.real(BACKUPS)

    def apply(self, changes):
        """Back up, then write, the changed files. Returns the backup folder."""
        stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
        backup, n = self.backups() / stamp, 1
        while backup.exists():  # two set-ups in the same second
            n += 1
            backup = self.backups() / f"{stamp}-{n}"
        backup.mkdir(parents=True)
        created = []
        for path in changes:
            real = self.real(path)
            if real.exists():
                copy = backup / Path(path).relative_to("/")
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(real, copy)
            else:
                created.append(path)
        (backup / CREATED_LIST).write_text("".join(p + "\n" for p in created), encoding="utf-8")
        for path, text in changes.items():
            real = self.real(path)
            real.parent.mkdir(parents=True, exist_ok=True)
            real.write_text(text, encoding="utf-8")
            real.chmod(0o644)
        return backup

    def all_backups(self):
        """The backups, oldest first."""
        return sorted(p for p in self.backups().glob("*") if p.is_dir()) if self.backups().is_dir() else []

    def undo(self):
        """Restore every backup, newest first, so the files end up as they were before the first set-up; then
        move the backups aside (to telemetry-gpstime-undone-<date-time>). Returns what was done."""
        backups = self.all_backups()
        if not backups:
            return None
        done = []
        for backup in reversed(backups):
            for line in self.restore(backup):
                if line not in done:
                    done.append(line)
        self.backups().rename(self.backups().with_name(
            f"{self.backups().name}-undone-{datetime.now().strftime('%Y-%m-%d-%H%M%S')}"))
        return done

    def restore(self, backup):
        """Put back the files in `backup` and delete the files the set-up created. Returns what was done."""
        done = []
        bookkeeping = {backup / CREATED_LIST, backup / UFW_RULES_LIST}  # lists, not copies of files
        for copy in sorted(p for p in backup.rglob("*") if p.is_file() and p not in bookkeeping):
            path = "/" + str(copy.relative_to(backup))
            shutil.copy2(copy, self.real(path))
            done.append(f"restored {path}")
        created = backup / CREATED_LIST
        for path in created.read_text(encoding="utf-8").split() if created.exists() else []:
            if self.real(path).exists():
                self.real(path).unlink()
                done.append(f"removed {path}")
        return done


# --- chrony itself ---

def run(command, **kwargs):
    return subprocess.run(command, capture_output=True, text=True, check=False, **kwargs)


def chronyd():
    return shutil.which("chronyd") or next((p for p in ("/usr/sbin/chronyd", "/sbin/chronyd") if Path(p).exists()), None)


def install_chrony():
    if not shutil.which("apt-get"):
        raise SystemExit("chrony is not installed: install it with your package manager, then run this again")
    print("chrony is not installed. Installing it replaces systemd-timesyncd, Ubuntu's simpler time service.")
    if input("Install chrony now (apt-get install chrony)? [Y/n] ").strip().lower() not in ("", "y", "yes"):
        raise SystemExit("Not installed: nothing changed")
    if subprocess.run(["apt-get", "install", "-y", "chrony"], check=False).returncode != 0:
        raise SystemExit("Could not install chrony: nothing changed")


def check_config(conf_path):
    """None if chronyd accepts the configuration (or cannot check it), else its complaint."""
    result = run([chronyd(), "-p", "-f", conf_path])
    if result.returncode == 0:
        return None
    output = (result.stderr + result.stdout).strip()
    if "Usage" in output or "invalid option" in output.lower():
        print("  (this chronyd cannot check a configuration without starting: not checked)")
        return None
    return output


def reload_apparmor():
    """Reload chronyd's AppArmor profile after its local additions changed (Ubuntu)."""
    if Path(APPARMOR_PROFILE).is_file() and shutil.which("apparmor_parser"):
        result = run(["apparmor_parser", "-r", APPARMOR_PROFILE])
        if result.returncode != 0:
            print(f"  Warning: could not reload chronyd's AppArmor profile: {result.stderr.strip()}")


def restart_chrony():
    for unit in ("chrony.service", "chronyd.service"):
        if run(["systemctl", "restart", unit]).returncode == 0:
            return unit
    return None


def ufw_status():
    """ufw's status report, or None if ufw is not installed."""
    return run(["ufw", "status"]).stdout if shutil.which("ufw") else None


def update_firewall(setup, backup):
    """Allow NTP in through ufw on the adapter chrony serves the time on, and take away the rules earlier set-ups
    added for another adapter. Never enables, disables or resets ufw, or touches any other rule (e.g. Grafana's).
    Records the rules in `backup` (the newest backup), for --undo."""
    status = ufw_status()
    if status is None:
        print("  ufw (the firewall) is not installed: nothing to open")
        return
    wanted = ufw_rules(setup.server_interface)
    remove_firewall_rules([rule for rule in setup.recorded_ufw_rules() if rule not in wanted])
    failed = 0
    for rule in wanted:
        result = run(["ufw", *rule])  # ufw skips a rule it already has
        if result.returncode != 0:
            failed += 1
            print(f"  Warning: ufw {' '.join(rule)} failed: {(result.stderr or result.stdout).strip()}")
    if backup is not None:
        (backup / UFW_RULES_LIST).write_text("".join("\t".join(rule) + "\n" for rule in wanted), encoding="utf-8")
    if not failed:
        print(f"  Firewall: NTP (UDP port 123) allowed in on {setup.server_interface} from local network addresses")
    if "Status: active" not in status:
        print("  ufw is not active, so the firewall blocks nothing yet; the NTP rules take effect if it is enabled.\n"
              "  Before enabling it (sudo ufw enable), also allow SSH and Grafana if they are used from other\n"
              "  computers: sudo ufw allow ssh; sudo ufw allow 3000/tcp")
    elif not re.search(r"^3000(/tcp)?\s", status, re.MULTILINE):
        print("  Note: ufw is active and has no rule for Grafana (TCP port 3000), so other computers cannot reach\n"
              "  Grafana. Not changed; to allow it: sudo ufw allow 3000/tcp")


def remove_firewall_rules(rules):
    """Delete the ufw rules the set-ups added (for --undo)."""
    if not rules or ufw_status() is None:
        return
    for rule in rules:
        result = run(["ufw", "delete", *rule])
        output = (result.stderr + result.stdout).strip()
        if "non-existent" in output:  # already gone (e.g. deleted by hand)
            continue
        print(f"  Firewall: removed ufw {' '.join(rule)}" + ("" if result.returncode == 0 else f" (failed: {output})"))


def report_socket(socket_path):
    """Wait for chrony to create the GPS socket, and say whether the receiver can use it."""
    path = Path(socket_path)
    for _ in range(20):
        if path.is_socket():
            break
        time.sleep(0.25)
    if not path.is_socket():
        print(f"  Warning: chrony has not created {socket_path}. Check: journalctl -u chrony -n 50 "
              "(on Ubuntu, AppArmor only lets chrony create /run/chrony.*.sock)")
    elif not path.stat().st_mode & 0o002:
        print(f"  Warning: {socket_path} is not writable by other users, so the receiver (not run as root) "
              f"cannot send it GPS time. Fix with: sudo chmod 666 {socket_path}")
    else:
        print(f"  chrony is listening for GPS time on {socket_path}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Set chrony up to take the laptop's time from the car's GPS "
                                                 "(see gpstime/README.md)")
    parser.add_argument("--undo", action="store_true", help="put back every file as it was before the first set-up")
    parser.add_argument("--dry-run", action="store_true", help="only show what would change")
    parser.add_argument("--ethernet", metavar="ADAPTER",
                        help="the wired Ethernet adapter to serve the time on (e.g. enp3s0; ip link lists them). "
                             "Needed only if there is more than one")
    parser.add_argument("--no-server", action="store_true",
                        help="do not set chrony up as a time server for the local network (or change its firewall "
                             "rules)")
    parser.add_argument("--root", type=Path, default=Path("/"), help=argparse.SUPPRESS)  # for the tests
    args = parser.parse_args(argv)
    live = args.root == Path("/")
    setup = Setup(args.root, ethernet=args.ethernet, serve=not args.no_server)

    if live and not args.dry_run and os.geteuid() != 0:
        raise SystemExit("This changes chrony's settings in /etc: run it with sudo, e.g.\n"
                         "  sudo python3 gpstime/setup_chrony.py" + (" --undo" if args.undo else ""))

    if args.undo:
        rules = setup.recorded_ufw_rules()  # before undo() moves the backups aside
        done = setup.undo()
        if done is None:
            raise SystemExit(f"No backup in {BACKUPS}: nothing to undo")
        for line in done:
            print(f"  {line}")
        if live:
            remove_firewall_rules(rules)
            reload_apparmor()
            print(f"Restarted {restart_chrony() or 'nothing: restart chrony yourself'}")
        print("chrony's settings are back as they were before the first set-up")
        return

    if live and not chronyd():
        if args.dry_run:
            raise SystemExit("chrony is not installed: the set-up would install it first")
        install_chrony()

    try:
        changes, notes = setup.plan()
    except PermissionError as e:
        raise SystemExit(f"Cannot read {e.filename}: run it with sudo") from None
    for note in notes:
        print(f"  {note}")
    if not changes:
        print("chrony is already set up for GPS time: nothing to change")
    else:
        print("Files to change:" if args.dry_run else "Changing:")
        for path in changes:
            print(f"  {path}{'' if setup.real(path).exists() else ' (new)'}")
    if args.dry_run:
        return
    conf_path = setup.chrony_conf()
    backup = None
    if changes:
        backup = setup.apply(changes)
        print(f"  Backed up to {backup}")
        if live:
            problem = check_config(conf_path)
            if problem:
                setup.restore(backup)
                raise SystemExit(f"chronyd rejected the new configuration, so it has been put back:\n{problem}")
    if not live:
        return

    if setup.server_interface:
        newest = setup.all_backups()
        update_firewall(setup, backup or (newest[-1] if newest else None))
    if APPARMOR_LOCAL in changes:
        reload_apparmor()
    unit = restart_chrony()
    if unit is None:
        raise SystemExit("Could not restart chrony (systemctl restart chrony): restart it, or reboot")
    print(f"Restarted {unit}")
    report_socket(socket_path_of(setup.real(setup.gps_conf).read_text(encoding="utf-8")))
    print("\nchrony's time sources (GPS shows as #? until the receiver sends GPS time):")
    print(run(["chronyc", "sources"]).stdout)
    print("Now start the receiver (./RunTelem.sh) and answer true to \"Set the laptop clock from GPS time\".\n"
          "Within about half a minute of the first GPS time message with a fix, chronyc sources shows GPS as #* (selected).\n"
          + (f"Other computers on the wired network can take their time from this laptop: in their chrony.conf,\n"
             f"  server <this laptop's address on {setup.server_interface}> iburst\n"
             if setup.server_interface else "") +
          "To put chrony back as it was: sudo python3 gpstime/setup_chrony.py --undo")


if __name__ == "__main__":
    main()
