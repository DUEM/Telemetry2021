"""Import (or update) every Peri dashboard in this folder into Grafana in one go.

    python3 Grafana/update_dashboards.py

The command-line version of Dashboards -> New -> Import with Overwrite, for all
the `Peri - *.json` files at once. It asks for Grafana's address, username and
password, offering the ones used last time (press Enter to keep them), which
it keeps in Grafana/.env (ignored by git; it holds the password, so do not
commit or share it). The dashboards' data source (${DS_INFLUXDB}) is set to
Grafana's InfluxDB data source; if there is more than one, it asks which.

A dashboard already in Grafana is replaced, in the folder it is in; any changes
made to it in Grafana are lost. A new one goes in the top level (Dashboards).
"""
import getpass
import json
import os
import sys
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE / ".env"
DEFAULT_URL = "http://localhost:3000"
DEFAULT_USERNAME = "admin"
TIMEOUT = 10  # seconds per request

# setting -> key in Grafana/.env
KEYS = {
    "url": "GRAFANA_URL",
    "username": "GRAFANA_USERNAME",
    "password": "GRAFANA_PASSWORD",
    "datasource": "GRAFANA_DATASOURCE_UID",
}


def read_last_used(path=ENV_FILE):
    """{setting: value} from the .env file of last used settings ({} if there is
    none). Lines are KEY=value; blank lines, # comments and unknown keys are ignored."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as e:
        print(f"Cannot read the last used settings in {path} ({e}): ignoring them")
        return {}
    names = {key: name for name, key in KEYS.items()}
    found = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        key = key.strip()
        if sep and key in names and value.strip():
            found[names[key]] = value.strip()
    return found


def write_last_used(values, path=ENV_FILE):
    """Save {setting: value} as the last used settings, readable only by this user."""
    lines = [
        "# Grafana/update_dashboards.py: the Grafana address, login and data source",
        "# used last time, offered as defaults. It holds the Grafana password:",
        "# do not commit or share it (it is ignored by git).",
    ]
    lines += [f"{key}={values[name]}" for name, key in KEYS.items() if values.get(name)]
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.chmod(path, 0o600)  # also if the file was already there
    except OSError as e:
        print(f"Cannot save the settings in {path} ({e})")


def ask_settings(last, ask=input, ask_password=getpass.getpass):
    """Ask for Grafana's address, username and password; Enter keeps the value shown."""
    url = ask(f"Grafana address [{last.get('url', DEFAULT_URL)}]: ").strip() or last.get("url", DEFAULT_URL)
    username = ask(f"Grafana username [{last.get('username', DEFAULT_USERNAME)}]: ").strip() \
        or last.get("username", DEFAULT_USERNAME)
    hint = " [Enter: the saved one]" if last.get("password") else ""
    password = ask_password(f"Grafana password{hint}: ") or last.get("password", "")
    return {"url": url.rstrip("/"), "username": username, "password": password}


def choose_datasource(sources, last_uid=None, ask=input):
    """The UID of the InfluxDB data source to use, asking if there is more than one."""
    influx = [s for s in sources if s.get("type") == "influxdb"]
    if not influx:
        raise SystemExit("Grafana has no InfluxDB data source: add one first (Part 5 of SETUP.md).")
    if len(influx) == 1:
        return influx[0]["uid"]
    uids = [s["uid"] for s in influx]
    default = last_uid if last_uid in uids else uids[0]
    print("Grafana has more than one InfluxDB data source:")
    for i, s in enumerate(influx, 1):
        print(f"  {i}. {s['name']} (database {s.get('database') or s.get('jsonData', {}).get('dbName', '?')})"
              + ("  <- last used" if s["uid"] == last_uid else ""))
    while True:
        answer = ask(f"Which one [{uids.index(default) + 1}]: ").strip()
        if not answer:
            return default
        if answer.isdigit() and 1 <= int(answer) <= len(influx):
            return uids[int(answer) - 1]
        print(f"  Type a number from 1 to {len(influx)}")


def import_payload(dashboard, datasource_uid, folder_uid=""):
    """The body for POST /api/dashboards/import: overwrite, with ${DS_INFLUXDB} set."""
    return {
        "dashboard": dashboard,
        "overwrite": True,
        "folderUid": folder_uid,
        "inputs": [{"name": i["name"], "type": "datasource", "pluginId": i.get("pluginId", "influxdb"),
                    "value": datasource_uid}
                   for i in dashboard.get("__inputs", []) if i.get("type") == "datasource"],
    }


def current_folder(session, url, uid):
    """The UID of the folder a dashboard is in ("" for the top level, or if it is not in Grafana)."""
    r = session.get(f"{url}/api/dashboards/uid/{uid}", timeout=TIMEOUT)
    if r.status_code != 200:
        return ""
    return r.json().get("meta", {}).get("folderUid", "") or ""


def update_all(session, url, datasource_uid, files):
    """Import each dashboard file; returns the number that failed."""
    failed = 0
    for path in files:
        dashboard = json.loads(path.read_text(encoding="utf-8"))
        folder = current_folder(session, url, dashboard.get("uid", ""))
        r = session.post(f"{url}/api/dashboards/import", json=import_payload(dashboard, datasource_uid, folder),
                         timeout=TIMEOUT)
        if r.status_code == 200:
            print(f"  updated  {path.name}")
        else:
            failed += 1
            try:
                reason = r.json().get("message", r.text)
            except ValueError:
                reason = r.text
            print(f"  FAILED   {path.name}: HTTP {r.status_code} {reason}")
    return failed


def main(ask=input, ask_password=getpass.getpass, session=None):
    files = sorted(HERE.glob("Peri - *.json"))
    if not files:
        raise SystemExit(f"No 'Peri - *.json' dashboards in {HERE}")
    last = read_last_used()
    settings = ask_settings(last, ask, ask_password)
    session = session or requests.Session()
    session.auth = (settings["username"], settings["password"])
    url = settings["url"]
    try:
        r = session.get(f"{url}/api/user", timeout=TIMEOUT)
        if r.status_code == 401:
            raise SystemExit("Grafana did not accept that username and password (nothing saved or changed).")
        r.raise_for_status()
        r = session.get(f"{url}/api/datasources", timeout=TIMEOUT)
        if r.status_code == 403:
            raise SystemExit(f"{settings['username']} may not list data sources: log in as an Admin or Editor.")
        r.raise_for_status()
        settings["datasource"] = choose_datasource(r.json(), last.get("datasource"), ask)
        write_last_used(settings)  # the login worked: offer these next time
        print(f"Updating {len(files)} dashboards in {url}:")
        failed = update_all(session, url, settings["datasource"], files)
    except requests.RequestException as e:
        raise SystemExit(f"Cannot reach Grafana at {url} ({e})")
    if failed:
        raise SystemExit(f"{failed} of {len(files)} dashboards were not updated")
    print("Done. Reload the dashboards open in the browser to see the changes.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print()
        sys.exit(1)
