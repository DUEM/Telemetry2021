from numpy import uint32
from datetime import timezone, datetime
from unittest.mock import MagicMock


def test_hex2influx_writes_decoded_points(monkeypatch, run_in_receiver):
    # arrange
    import tools.hex2influx as hex2influx_module
    from Receiver.telemetry_parser import TelemetryParser

    # patch where the name is looked up, not where it is defined
    mock_client = MagicMock()
    monkeypatch.setattr("tools.hex2influx.InfluxDBClient", mock_client)

    telemetry_parser = TelemetryParser()
    telemetry_parser.last_gps_time = datetime(
        year=1970, month=1, day=1, hour=3, minute=0, second=0, tzinfo=timezone.utc
    )
    telemetry_parser.time_fetched = uint32(0)  # reference: millis 0 at that time

    # the receiver's real influx settings, from config.yml (conftest replaces them with a stub)
    from Receiver.receiver_config import load_config
    monkeypatch.setattr("Receiver.receiver_config.ifCredentials", load_config()["ifCredentials"])

    # act
    hex2influx_module.hex2influx("Tests/data/MPPT.BIN", telemetry_parser)

    # uses the receiver's database
    assert mock_client.call_args.kwargs["database"] == "DUSCiESC"

    # assert
    write_points = mock_client.return_value.write_points
    write_points.assert_called_once()
    points = write_points.call_args[0][0]

    javed = [point for point in points if point.startswith("Mppt/Javed")]
    assert javed, "no Mppt/Javed points were decoded"
    # raw 586 * 0.15049 V per bit (MPPT.dbc)
    assert f"VoltageIn={586 * 0.15049}" in javed[0]
    # 14:05:37 GPS time plus its average age of half a second (GPS_TIME_AGE)
    assert javed[0].endswith("1689689137500"), "timestamp is not epoch ms"

    # the whole point of this tool is writing in batches rather than per line
    assert write_points.call_args[1]["protocol"] == "line"
    assert write_points.call_args[1]["batch_size"] == 5000


def test_hex2influx_database_option(monkeypatch, run_in_receiver):
    import tools.hex2influx as hex2influx_module
    from Receiver.receiver_config import load_config

    mock_client = MagicMock()
    monkeypatch.setattr("tools.hex2influx.InfluxDBClient", mock_client)
    monkeypatch.setattr("Receiver.receiver_config.ifCredentials", load_config()["ifCredentials"])

    hex2influx_module.hex2influx("Tests/data/MPPT.BIN", database="OldSession")

    assert mock_client.call_args.kwargs["database"] == "OldSession"


# ---- files and directories (formerly tools/batch_Read_Hex.py)

import pytest


@pytest.fixture
def bin_dir(tmp_path):
    for name in ["23101801.BIN", "23101800.bin", "23101900.BIN", "notes.txt", "2310180.BIN"]:
        (tmp_path / name).write_bytes(b"")
    (tmp_path / "23101802.BIN").mkdir()  # a directory, not a file
    return tmp_path


def test_find_bin_files_default_pattern(bin_dir):
    from tools.hex2influx import find_bin_files

    found = [f.name for f in find_bin_files(bin_dir)]

    # YYMMDDNN.BIN in any case, sorted; not other names, short names or directories
    assert found == ["23101800.bin", "23101801.BIN", "23101900.BIN"]


def test_find_bin_files_custom_pattern(bin_dir):
    from tools.hex2influx import find_bin_files

    found = [f.name for f in find_bin_files(bin_dir, r"231018[0-9]{2}\.BIN")]

    assert found == ["23101800.bin", "23101801.BIN"]


def test_files_to_import_mixes_files_and_directories(bin_dir, tmp_path):
    from tools.hex2influx import files_to_import

    other = tmp_path / "notes.txt"  # a file is imported whatever its name
    found = files_to_import([str(other), str(bin_dir)], r"231018[0-9]{2}\.BIN")

    assert found == [other, bin_dir / "23101800.bin", bin_dir / "23101801.BIN"]
    with pytest.raises(FileNotFoundError):
        files_to_import([str(bin_dir / "missing")])


def fake_import(monkeypatch):
    """Patch import_files; returns the calls it gets."""
    import tools.hex2influx as hex2influx_module
    calls = []

    def import_files(files, database=None, config=None, dbc_set=None):
        calls.append((list(files), database, dbc_set))
        return [f for f in files if f.name == "23101801.BIN"]

    monkeypatch.setattr(hex2influx_module, "import_files", import_files)
    return calls


def test_main_imports_a_directory(monkeypatch, bin_dir):
    from tools.hex2influx import main
    calls = fake_import(monkeypatch)

    exit_code = main([str(bin_dir), "-p", r"231018[0-9]{2}\.BIN"])

    assert calls == [([bin_dir / "23101800.bin", bin_dir / "23101801.BIN"], None, None)]
    assert exit_code == 1  # one file failed


def test_main_passes_the_database_and_dbc_set_on(monkeypatch, bin_dir):
    from tools.hex2influx import main
    calls = fake_import(monkeypatch)

    argv = [str(bin_dir), "-p", r"23101900\.BIN", "-d", "WSC2023", "--dbc-set", "shrody-WSC-2023"]

    assert main(argv) == 0
    assert calls == [([bin_dir / "23101900.BIN"], "WSC2023", "shrody-WSC-2023")]


def test_main_keeps_the_hexfile_option(monkeypatch, bin_dir):
    from tools.hex2influx import main
    calls = fake_import(monkeypatch)

    assert main(["-i", str(bin_dir / "23101900.BIN")]) == 0
    assert calls[0][0] == [bin_dir / "23101900.BIN"]


def test_main_dry_run_imports_nothing(monkeypatch, bin_dir, capsys):
    from tools.hex2influx import main
    calls = fake_import(monkeypatch)

    assert main([str(bin_dir), "-n"]) == 0
    assert calls == []
    assert "3 files would be imported" in capsys.readouterr().out


def test_main_no_matching_files(bin_dir):
    from tools.hex2influx import main

    assert main([str(bin_dir), "-p", "nothing"]) == 1


def test_main_rejects_missing_paths(tmp_path):
    from tools.hex2influx import main

    with pytest.raises(SystemExit):
        main([str(tmp_path / "missing")])
    with pytest.raises(SystemExit):
        main([])  # nothing to import


def test_import_files_carries_on_and_times_each_file_afresh(monkeypatch, run_in_receiver):
    import tools.hex2influx as hex2influx_module
    parsers, times_on_entry = [], []

    def fake_hex2influx(hex_file, telemetry_parser, database):
        parsers.append(telemetry_parser)
        times_on_entry.append(telemetry_parser.time_fetched)
        telemetry_parser.time_fetched = 123  # as reading a file's frames would
        if hex_file.endswith("bad.BIN"):
            raise OSError("unreadable")
        return 0

    monkeypatch.setattr(hex2influx_module, "hex2influx", fake_hex2influx)

    failed = hex2influx_module.import_files(["a.BIN", "bad.BIN", "c.BIN"], "Db")

    assert failed == ["bad.BIN"]  # and c.BIN was still imported
    assert len(parsers) == 3 and len({id(p) for p in parsers}) == 3
    # the DBC set is loaded once, but each file starts with no time of its own
    assert parsers[0].decoder is parsers[2].decoder
    assert times_on_entry == [None, None, None]


def test_hex2influx_writes_in_chunks(monkeypatch, run_in_receiver):
    import tools.hex2influx as hex2influx_module
    from Receiver.receiver_config import load_config

    mock_client = MagicMock()
    monkeypatch.setattr("tools.hex2influx.InfluxDBClient", mock_client)
    monkeypatch.setattr("Receiver.receiver_config.ifCredentials", load_config()["ifCredentials"])
    monkeypatch.setattr(hex2influx_module, "WRITE_EVERY", 10)

    written = hex2influx_module.hex2influx("Tests/data/MPPT.BIN")

    chunks = [len(c[0][0]) for c in mock_client.return_value.write_points.call_args_list]
    assert len(chunks) > 1 and all(n <= 10 for n in chunks)
    assert sum(chunks) == written
    assert all(p for c in mock_client.return_value.write_points.call_args_list for p in c[0][0])  # no empty points
