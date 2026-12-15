"""Grafana/update_dashboards.py: import every Peri dashboard through Grafana's HTTP API."""
import importlib.util
import json
import stat
from pathlib import Path
from unittest.mock import MagicMock

import pytest

GRAFANA = Path(__file__).resolve().parent.parent / "Grafana"


@pytest.fixture
def ud(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("update_dashboards", GRAFANA / "update_dashboards.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ENV_FILE", tmp_path / ".env")
    return module


def response(status=200, body=None):
    r = MagicMock(status_code=status)
    r.json.return_value = body if body is not None else {}
    r.text = json.dumps(body)
    return r


def test_env_file_is_ignored_by_git():
    from subprocess import run
    result = run(["git", "check-ignore", "-q", "Grafana/.env"], cwd=GRAFANA.parent)
    assert result.returncode == 0


def test_last_used_round_trip_and_private(ud, tmp_path):
    path = tmp_path / ".env"
    assert ud.read_last_used(path) == {}
    ud.write_last_used({"url": "http://pc:3000", "username": "admin", "password": "p=ss word#1",
                        "datasource": "abc"}, path)
    assert ud.read_last_used(path) == {"url": "http://pc:3000", "username": "admin", "password": "p=ss word#1",
                                       "datasource": "abc"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_ask_settings_enter_keeps_last_used(ud):
    last = {"url": "http://pc:3000", "username": "bob", "password": "secret"}
    got = ud.ask_settings(last, ask=lambda prompt: "", ask_password=lambda prompt: "")
    assert got == {"url": "http://pc:3000", "username": "bob", "password": "secret"}
    got = ud.ask_settings({}, ask=lambda prompt: "", ask_password=lambda prompt: "pw")
    assert got == {"url": ud.DEFAULT_URL, "username": ud.DEFAULT_USERNAME, "password": "pw"}


def test_choose_datasource(ud):
    one = [{"type": "influxdb", "uid": "i1", "name": "InfluxDB"}, {"type": "loki", "uid": "l"}]
    assert ud.choose_datasource(one) == "i1"
    two = one + [{"type": "influxdb", "uid": "i2", "name": "Other"}]
    assert ud.choose_datasource(two, last_uid="i2", ask=lambda prompt: "") == "i2"
    assert ud.choose_datasource(two, ask=lambda prompt: "2") == "i2"
    with pytest.raises(SystemExit):
        ud.choose_datasource([{"type": "loki", "uid": "l"}])


def test_every_dashboard_gets_its_data_source(ud):
    for path in GRAFANA.glob("Peri - *.json"):
        dashboard = json.loads(path.read_text())
        payload = ud.import_payload(dashboard, "ds-uid", "folder")
        assert payload["overwrite"] is True and payload["folderUid"] == "folder"
        assert payload["inputs"] == [{"name": "DS_INFLUXDB", "type": "datasource", "pluginId": "influxdb",
                                      "value": "ds-uid"}], path.name


def test_main_imports_all_keeping_folders_and_saves_login(ud, tmp_path):
    session = MagicMock()

    def get(url, timeout):
        if url.endswith("/api/user"):
            return response(200, {"login": "admin"})
        if url.endswith("/api/datasources"):
            return response(200, [{"type": "influxdb", "uid": "influx-uid", "name": "InfluxDB"}])
        if url.endswith("/api/dashboards/uid/peri-weather"):
            return response(200, {"meta": {"folderUid": "race-folder"}})
        return response(404, {"message": "Dashboard not found"})

    session.get.side_effect = get
    session.post.return_value = response(200, {"status": "success"})
    answers = iter(["http://grafana:3000", "admin"])
    ud.main(ask=lambda prompt: next(answers), ask_password=lambda prompt: "pw", session=session)

    assert session.auth == ("admin", "pw")
    posted = [c.kwargs["json"] for c in session.post.call_args_list]
    assert len(posted) == len(list(GRAFANA.glob("Peri - *.json")))
    folders = {p["dashboard"]["uid"]: p["folderUid"] for p in posted}
    assert folders["peri-weather"] == "race-folder"
    assert folders["telemetry-board-peri"] == ""
    assert ud.read_last_used() == {"url": "http://grafana:3000", "username": "admin", "password": "pw",
                                   "datasource": "influx-uid"}


def test_main_wrong_password_saves_nothing(ud):
    session = MagicMock()
    session.get.return_value = response(401, {"message": "Unauthorized"})
    answers = iter(["", ""])
    with pytest.raises(SystemExit, match="did not accept"):
        ud.main(ask=lambda prompt: next(answers), ask_password=lambda prompt: "wrong", session=session)
    session.post.assert_not_called()
    assert not ud.ENV_FILE.exists()
