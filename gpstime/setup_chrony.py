#!/usr/bin/env python3
"""Set chrony up to take the laptop's time from the car's GPS, through the telemetry receiver.

    sudo python3 gpstime/setup_chrony.py            set chrony up (run it again after editing the .conf file)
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
5. checks the new configuration, restarts chrony and shows its time sources.

Every file it changes is first copied to /var/backups/telemetry-gpstime/<date-time>/, which --undo restores.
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

    def __init__(self, root=Path("/"), conf_file=CONF_FILE, receiver_config=RECEIVER_CONFIG):
        self.root = Path(root)
        self.conf_file = conf_file
        self.receiver_config = receiver_config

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
        return changes, notes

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
        for copy in sorted(p for p in backup.rglob("*") if p.is_file() and p.name != CREATED_LIST):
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
    parser.add_argument("--root", type=Path, default=Path("/"), help=argparse.SUPPRESS)  # for the tests
    args = parser.parse_args(argv)
    live = args.root == Path("/")
    setup = Setup(args.root)

    if live and not args.dry_run and os.geteuid() != 0:
        raise SystemExit("This changes chrony's settings in /etc: run it with sudo, e.g.\n"
                         "  sudo python3 gpstime/setup_chrony.py" + (" --undo" if args.undo else ""))

    if args.undo:
        done = setup.undo()
        if done is None:
            raise SystemExit(f"No backup in {BACKUPS}: nothing to undo")
        for line in done:
            print(f"  {line}")
        if live:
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
          "To put chrony back as it was: sudo python3 gpstime/setup_chrony.py --undo")


if __name__ == "__main__":
    main()
