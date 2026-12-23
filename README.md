# DUSC Telemetry @ Peri (2026+)

_The telemetry system for the Peri vehicle (2026 onwards): the BWSC 2023 on-vehicle firmware with the 2024 Python receiver, which decodes CAN messages using DBC files. Tested with Peri, Nov 2026._

## System overview

![Telemetry Architecture](./assets/telemetry-architecture.png)

```
 Vehicle CAN bus (125 kbit/s)
   │  BMS (Orion), motor controller (Tritium WaveSculptor), MPPTs, driver controls ...
   ▼
 Arduino Mega 2560 telemetry board  ──►  SD card (raw .BIN log of every frame)
   │  MCP2515 CAN controller, Adafruit GPS
   │  XBee radio on Serial2 @ 115200 baud
   ▼  868 MHz radio link (XBee 868 MHz, DigiMesh, 80 kbit/s RF, ~30 kbit/s usable, ~16 kbit/s used)
 XBee (USB) on the telemetry laptop  →  /dev/ttyUSB0
   ▼
 python3 -m Receiver.LiveTelemetry  (CRC check, decode with the DBC set)
   │                                 ──►  optional Excel / CSV / raw .BIN files
   ▼
 InfluxDB 1.x (database "DUSCiESC")  ◄──►  Receiver/live_calculations (optional)
   ▼
 Grafana dashboards (Grafana/, to import into Grafana)
```

* [SETUP.md](SETUP.md): **building a telemetry laptop from scratch**: Ubuntu (on a laptop, or in a VirtualBox VM with the XBee USB passed through), InfluxDB 1.x, Grafana, and VS Code for development
* [Telemetry/README.md](Telemetry/README.md): on-vehicle firmware (building, flashing, SD card `config.txt`, radio frame format)
* [Receiver/README.md](Receiver/README.md): laptop receiver (configuration, DBC decoding, InfluxDB schema, offline tools, testing without hardware)
* [dbc/SIGNALS.md](dbc/SIGNALS.md): **what every CAN message and signal means**, its unit, and what to query in Grafana (generated from the DBC files; [dbc/README.md](dbc/README.md) introduces CAN and DBC files for non-specialists)
* [Receiver/live_calculations/README.md](Receiver/live_calculations/README.md): extra values calculated from the live data (route distance, incline, power)
* [Grafana/README.md](Grafana/README.md): the Grafana dashboards, what each shows, and how to import them, including the [Weather dashboard](Grafana/README.md#weather-dashboard) (forecast for the car's position)
* [gpstime/README.md](gpstime/README.md): setting the laptop's clock from the car's GPS time, through chrony, so Grafana's "now" matches the data

## Branches

| Branch | Contents |
|---|---|
| `PERI-PRODUCTION` | **This branch.** The code used with Peri (2026+): BWSC 2023 firmware plus the DBC-based Python receiver, with tests. |
| [`LEGACY-ESC-CODE`](https://github.com/DUEM/Telemetry2021/tree/LEGACY-ESC-CODE) | The cut-down code used at ESC 2024 and ESC 2026 (formerly `ESC-CODE`; tags `Spec-ESC-2024`, and `Spec-ESC-2026` at its last commit). Older firmware with the same radio frame format, simpler receiver (see [below](#how-this-differs-from-the-legacy-esc-code-branch)). |
| [`PERI-DEVELOPMENT-OF-2026-the-big-refactor`](https://github.com/DUEM/Telemetry2021/tree/PERI-DEVELOPMENT-OF-2026-the-big-refactor) | The full BWSC 2023-era code base, including newer firmware (CANApi v1.0-beta.4) and architecture notes, not yet merged here (formerly `the-big-refactor`). |
| [`LEGACY-BWSC2023`](https://github.com/DUEM/Telemetry2021/tree/LEGACY-BWSC2023) | The code at BWSC 2023 (formerly `BWSC2023`; tag `BWSC2023-final`; tag `Spec-BWSC2023` is a later, March 2024 version). |
| [`LEGACY-2021`](https://github.com/DUEM/Telemetry2021/tree/LEGACY-2021) | The 2021 code (formerly `2021`; tag `Spec-2021`). All of it is also in this branch's history. |

Branches named `PERI-DEVELOPMENT-<initials>-<MMYY>[-topic]` are work in progress, merged into `PERI-PRODUCTION` by pull request.

## How this differs from the LEGACY-ESC-CODE branch

Both branches' firmware uses the same CANApi submodule commit and the same radio frame format, so either receiver can read either board's radio frames and SD card logs. This branch's firmware is newer (radio send queue, CAN reception fixes, NMEA log, board health status bytes, GPS time at start-up: see [Telemetry/README.md](Telemetry/README.md)). The receivers are different, and **they write different InfluxDB schemas, so Grafana dashboards are not interchangeable between them.**

| | This branch | [`LEGACY-ESC-CODE`](https://github.com/DUEM/Telemetry2021/tree/LEGACY-ESC-CODE) |
|---|---|---|
| Receiver | Python package, run as `python3 -m Receiver.LiveTelemetry` (or `./RunTelem.sh`) | Single script, [`Live-Telem-05-09-2024-WIP.py`](https://github.com/DUEM/Telemetry2021/blob/LEGACY-ESC-CODE/Receiver/Live-Telem-05-09-2024-WIP.py), started by `RunTelemetry.sh` |
| CAN definitions | Standard `.dbc` files in [dbc/](dbc/), decoded with cantools | [`CAN-decode-sheet.csv`](https://github.com/DUEM/Telemetry2021/blob/LEGACY-ESC-CODE/Receiver/CAN-decode-sheet.csv) |
| CRC check | **Yes**: corrupted frames are not written to InfluxDB | No |
| Timestamps | Vehicle GPS time plus the board's `millis()` | Laptop receive time |
| InfluxDB measurements | One per CAN message, `<Source>/<Item>` (e.g. `Orion/PackParameters`), one field per signal ([schema](Receiver/README.md#influxdb-schema)) | One per signal (e.g. `Pack SOC`), field `Float_value` ([schema](https://github.com/DUEM/Telemetry2021/blob/LEGACY-ESC-CODE/Receiver/README.md#influxdb-schema)) |
| GPS position | One `Telemetry/GpsPosition` message from the board, latitude and longitude together in signed decimal degrees (older logs: separate NMEA `ddmm.mmmm` Latitude and Longitude messages) | Separate NMEA Latitude and Longitude messages, converted to decimal degrees in a `location` measurement |
| Unknown CAN IDs | Stored as `ERROR/ID UNRECOGNISED` | Flagged with sentinel row `99` |
| Settings | Defaults in [Receiver/config.yml](Receiver/config.yml); the serial port, session name, outputs and InfluxDB database and credentials are asked for at start-up, and the last used answers remembered in `.env` | Prompted for port and file names on each run; InfluxDB settings hardwired in the script |
| Live output files | Optional Excel, CSV and/or raw `.BIN` (same format as the SD card log), each switched on or off when the receiver starts (defaults in `config.yml`: CSV and BIN on, Excel off); a new date-and-time-named file in `session-logs/` every session | Raw `.BIN` and decoded `.csv` every session (overwritten) |
| Offline tools | [`tools/hex2csv.py`, `tools/hex2influx.py`](Receiver/README.md#offline-tools-sd-card-logs) for SD card logs; [`tools/compare_bins.py`](tools/README.md#compare_binspy) to find radio losses; [`tools/csv_filter.py`](tools/README.md#csv_filterpy) to pick one message out of a CSV and plot it; [`tools/track_video.py`](tools/README.md#track_videopy) for a sped-up video of the car on a map, with lap times | None |
| Extra calculations | [live_calculations](Receiver/live_calculations/README.md) | None |
| Tests | pytest suite in [Tests/](Tests/), run by GitHub Actions | None |

For the LEGACY-ESC-CODE version of the race-day steps and limitations, see its [README](https://github.com/DUEM/Telemetry2021/blob/LEGACY-ESC-CODE/README.md).

## First-time setup (telemetry laptop)

_This assumes Ubuntu, InfluxDB 1.x and Grafana are already installed and set up. If they are not, or you are new to Linux, follow [SETUP.md](SETUP.md) instead, which covers everything from a fresh Ubuntu install (including in a VirtualBox VM) to a working test. The Grafana dashboards are in [Grafana/](Grafana/); its [README](Grafana/README.md#importing) says how to import them._

```shell
git clone -b PERI-PRODUCTION --recurse-submodules git@github.com:DUEM/Telemetry2021.git
cd Telemetry2021
python3 -m venv ~/virtualenvs/telemetry
source ~/virtualenvs/telemetry/bin/activate
pip install -r Receiver/requirements.txt
sudo usermod -aG dialout $USER     # serial port access; log out and in again afterwards
```

Create the database the receiver writes to (set in [Receiver/config.yml](Receiver/config.yml)):

```shell
influx
> CREATE DATABASE "DUSCiESC"
> exit
```

The [live calculations](Receiver/live_calculations/README.md) have their own requirements file. Install it only if you need them.

## How to run telemetry (race day)

1. Plug in the XBee and check it shows up as a serial port:
   ```shell
   ls /dev/ttyUSB*
   ```
   You would normally expect `/dev/ttyUSB0`. If it is different, type it at the `Serial port` question in step 3 (or change the default, `serialPort` in [Receiver/config.yml](Receiver/config.yml)). The receiver also lists the USB serial ports before that question and, if the default is not plugged in, suggests the one most likely to be the XBee.

2. Make sure InfluxDB is running:
   ```shell
   systemctl status influxdb
   curl -sl -I http://localhost:8086/ping
   ```

3. Start the receiver from the top of the repository:
   ```shell
   cd Telemetry2021
   source ~/virtualenvs/telemetry/bin/activate
   python3 -m Receiver.LiveTelemetry
   ```
   or, doing the same in one step (it stops with an error if `~/virtualenvs/telemetry` does not exist):
   ```shell
   ./RunTelem.sh
   ```
   (Only to replay an older car's recording: `./RunTelem.sh --dbc-set shrody-WSC-2023` decodes with that car's DBC files. Without the option the default set is used, so leave it out on race day.)

   It first asks for the serial port, the session name (used in the output file names), which outputs to turn on (Excel, BIN, CSV, InfluxDB), if InfluxDB is on, its database name, username and password, and whether to set the laptop clock from GPS time (answer `true` at the track, once chrony is set up with `sudo python3 gpstime/setup_chrony.py`, so the dashboards are not behind: see [gpstime/README.md](gpstime/README.md); `false` when replaying an old log). The session name cannot contain spaces. If the InfluxDB database does not exist, it offers to create it or use the default (see [Receiver/README.md](Receiver/README.md#running)). Each question shows its default from [Receiver/config.yml](Receiver/config.yml), e.g. `Serial port [ default: /dev/ttyUSB0 ]:`; press Enter to use it. The answers are saved in `.env` in the directory you started it from (with `./RunTelem.sh`, always the repository root), and from then on each question also shows the last used value, e.g. `[ default: /dev/ttyUSB0, last used: /dev/ttyUSB1 ]`: type `l` to use it, or `d` (or Enter) for the default.
   Every decoded message is then printed to the terminal, with `CRC OK` or `CRC FAIL`.
   If it says `Cannot open serial port`, follow the advice it prints (usually the XBee is not plugged in, or it is a different port in the list), then type the right port, or plug the XBee in and press Enter, when it asks again.

4. Check that data is reaching InfluxDB:
   ```shell
   influx -database DUSCiESC -execute 'SHOW MEASUREMENTS'
   ```

5. Open the Grafana dashboards in a browser (Grafana's default address is <http://localhost:3000>). If they are not there yet, import them from [Grafana/](Grafana/README.md#importing). The Weather dashboard needs internet on the laptop (e.g. a phone hotspot): the receiver fetches the forecast for the car's position every minute.

6. Press **Ctrl-C** to stop the receiver. Any Excel, CSV or BIN output files are closed and saved.

## Maintenance

Export a measurement from InfluxDB to CSV:

```shell
influx -database DUSCiESC -execute 'SHOW MEASUREMENTS'
influx -database DUSCiESC -execute 'SELECT * FROM "Orion/PackParameters"' -format csv > /path/to/export.csv
```

Measurement names contain `/`, so they must be double-quoted (see the InfluxDB schema in [Receiver/README.md](Receiver/README.md#influxdb-schema)).

To decode the raw `.BIN` log from the board's SD card after a session, see the offline tools in [Receiver/README.md](Receiver/README.md#offline-tools-sd-card-logs).

Run the tests:

```shell
pip install -r Tests/requirements-test.txt
pytest
```

## Updating the code on the laptop

You need internet access for this.

```shell
cd Telemetry2021
git switch PERI-PRODUCTION
git pull origin PERI-PRODUCTION
git submodule update --init
git status
```

The output should show:

```
On branch PERI-PRODUCTION
Your branch is up to date with 'origin/PERI-PRODUCTION'
```

Then switch back to the telemetry LAN.

## Updating the telemetry board

Update the code as above (the `git submodule update --init` step is required, because the firmware depends on the `CANApi` submodule). Then follow the build and upload steps in [Telemetry/README.md](Telemetry/README.md).

## Files in this repository

```
├── README.md
├── RunTelem.sh                    (starts the receiver: activates ~/virtualenvs/telemetry, runs python3 -m Receiver.LiveTelemetry)
├── assets/                        (telemetry-architecture.svg and .png, used above, with how to remake the PNG in the SVG)
├── SETUP.md                       (building a telemetry laptop: Ubuntu / VirtualBox, InfluxDB, Grafana, VS Code)
├── Grafana                        (dashboards to import into Grafana, see Grafana/README.md)
│   ├── Peri - *.json              (Battery, Electrical, Race Strategy, Race Engineer, Telemetry Board, Weather)
│   ├── README.md                  (what each dashboard shows, importing, changes made)
│   ├── build_telemetry_dashboard.py (generates the Telemetry Board dashboard, Race Engineer's Telemetry board row, and the flag lines)
│   └── build_weather_dashboard.py   (generates the Weather dashboard)
├── gpstime/                       (setting the laptop clock from the car's GPS time)
│   ├── README.md                  (how it works, set-up, checks, troubleshooting)
│   ├── setup_chrony.py            (sets chrony up for it: sudo python3 gpstime/setup_chrony.py)
│   └── 20-telemetry-gps.conf      (chrony's GPS time source, copied into /etc/chrony/conf.d/)
├── dbc/                           (CAN database files used to decode messages, by the receiver and the tests)
│   ├── README.md                  (CAN and DBC files explained, how to change them)
│   ├── SIGNALS.md                 (generated reference: every message and signal of the default set; do not edit)
│   ├── peri-WSC-2027/             (the default set, for the current car)
│   │   ├── wavesculptor_22.dbc    (Tritium motor controller, driver controls)
│   │   ├── orion.dbc              (BMS)
│   │   ├── orion-thermister-expansion.dbc (Orion thermistor expansion module: 40 extra battery temperatures)
│   │   ├── MPPT.dbc               (MPPTs and the board's MPPT poll requests)
│   │   └── telemetry.dbc          (the board's own GPS and status messages)
│   ├── ortus-ESC-2026/          (the same five files, plus orion-diagnostics-tool.dbc, for iESC 2026 recordings: --dbc-set ortus-ESC-2026)
│   └── shrody-WSC-2023/         (the same four files, plus orion-diagnostics-tool.dbc and wavesculptor-config-tool.dbc, for WSC 2023 recordings: --dbc-set shrody-WSC-2023)
├── tools                          (standalone scripts: python3 tools/<script>.py, see tools/README.md)
│   ├── README.md                  (what each tool does; check_xbee_settings.py, compare_bins.py, csv_filter.py and track_video.py in full)
│   ├── hex2csv.py                 (offline: SD card .BIN → CSV)
│   ├── hex2influx.py              (offline: SD card .BIN files, or folders of them → InfluxDB)
│   ├── dbc_to_markdown.py         (generates dbc/SIGNALS.md from the DBC files)
│   ├── check_xbee_settings.py     (reads and reports all the settings of an XBee radio)
│   ├── compare_bins.py            (offline: car SD card log vs receiver BIN output, finds radio losses)
│   ├── csv_filter.py              (offline: one message from hex2csv.py CSV files, saved and plotted)
│   ├── track_video.py             (offline: sped-up video of the car on a map from the SD card's .GPS logs, with laps)
│   ├── requirements.txt           (for check_xbee_settings.py on its own, csv_filter.py and track_video.py)
│   └── xbee-settings/             (saved XBee radio settings, before and after tuning, and its README.md)
├── Receiver                       (Python receiver software)
│   ├── README.md                  (running the receiver, settings, outputs, InfluxDB schema, offline tools)
│   ├── __init__.py
│   ├── LiveTelemetry.py           (live receiver: start-up questions, serial → decode → storage plugins)
│   ├── gps_clock.py               (sends GPS time to chrony; records laptop clock − GPS time)
│   ├── weather_forecast.py        (Open-Meteo forecast for the car's GPS position, every minute, for the Weather dashboard)
│   ├── serial_port.py             (lists the serial ports and suggests which is the XBee)
│   ├── config.yml                 (receiver settings: serial port, output on/off switches and folders, InfluxDB credentials, DBC file list)
│   ├── receiver_config.py         (reads and checks config.yml)
│   ├── can_bus_load.py            (estimates the car's CAN bus load in bits from the frames received, for InfluxDB)
│   ├── flag_screen.py             (split screen while the receiver runs: messages, and adding flags)
│   ├── frame_reader.py            (splits a capture into frames on 0x7E, re-joining split frames and splitting frames run together)
│   ├── telemetry_parser.py        (CRC check, timestamps, decoding)
│   ├── can_dbc_decoder.py         (DBC lookup with cantools)
│   ├── telemetry_storer.py        (passes decoded messages to the storage plugins)
│   ├── storer_extension.py        (InfluxDB, Excel, CSV and BIN storage plugins)
│   ├── requirements.txt
│   └── live_calculations          (route distance, incline and power, see its README.md)
├── session-logs                   (receiver output: excel/, csv/, BIN/; git-ignored, created when needed)
├── .env                           (the receiver's last used settings, if it was started here; git-ignored)
├── Tests                          (pytest suite)
│   ├── conftest.py                (shared fixtures: outputs off, InfluxDB patched out)
│   ├── requirements-test.txt      (pytest and coverage, plus polars, matplotlib and Pillow for the csv_filter.py and track_video.py tests)
│   └── data                       (sample captures and their expected decoded .csv: NRT.BIN from
│                                    Ortus-T at iESC 2026 qualifying, MPPT.BIN with MPPT messages)
├── Telemetry                      (on-vehicle Arduino firmware, see Telemetry/README.md)
│   ├── Telemetry.ino              (setup / main loop)
│   ├── SendMessage.cpp/.hpp       (radio framing, CRC, SD logging)
│   ├── SensorInputs.cpp/.hpp      (GPS)
│   ├── GpsPosition.hpp            (GpsPosition message, 0x0FB: latitude and longitude in one message)
│   ├── SD.cpp/.hpp                (SD card and config.txt loading)
│   ├── StatusMsg.cpp/.hpp         (system status message)
│   ├── SerialDebugMacros.hpp
│   ├── UseMsgList.hpp             (which CAN messages the board handles)
│   ├── config.txt                 (copy to the SD card root)
│   └── src/CANApi                 (git submodule: DUEM/CANApi)
├── .github/workflows              (GitHub Actions: runs pytest on Python 3.10 to 3.14)
├── pytest.ini, .coveragerc        (test and coverage settings)
└── pylintrc
```

## Known limitations

**Radio link and framing**
* Frames are terminated by `0x7E`, but `0x7E` bytes inside the frame are not escaped. If any timestamp, data or CRC byte equals `0x7E`, the frame is split but the receiver and the offline tools re-join split frames ([frame_reader.py](Receiver/frame_reader.py)), recovering about 2.4% of frames in the iESC 2026 SD card logs (for example). A frame damaged in the radio link cannot be repaired: it fails the CRC check and so the message is lost and does not reach InfluxDB corrupted. A whole frame run into what is left of a damaged one is split off and kept.

**Decoding**
* Only CAN IDs in the DBC set in use are decoded: the default set in [Receiver/config.yml](Receiver/config.yml), or another chosen with `--dbc-set` (see [dbc/README.md](dbc/README.md#dbc-sets)). Others are written to InfluxDB as `ERROR/ID UNRECOGNISED`. Check the DBC files cover any new hardware on the vehicle.
* The telemetry board sends only the lowest 16 bits of each CAN ID, so 29-bit extended IDs arrive shortened. The only ones on Peri come from the Orion thermistor expansion module (13% of the CAN traffic at the track test of 16 December 2026; about a third on Ortus-T at iESC 2026), and are decoded by their lowest 16 bits; two of its messages arrive with the same ID (0xF380) and are told apart by a checksum (see [dbc/README.md](dbc/README.md#orion-thermistor-expansion-module)). The board's CAN controller accepts no other extended IDs, so a new device with 29-bit IDs needs a filter added in the firmware.
* The MPPTs never reply. The board polls them every second (0x711, 0x712), but no status message (0x771, 0x772) is in any iESC 2026 recording, including the SD card logs, which do not depend on the radio. The board forwards every CAN frame it receives, so the replies never reach it. There is therefore no MPPT data, and the live power calculation cannot run. The board's polls match the MPPT's protocol (IDs, 125 kbit/s, an empty data frame is accepted as a request), so check the MPPTs and their wiring:
  * each MPPT's CAN connector supplies power to the MPPT's CAN side: the MPPT only replies when its CAN controller has power;
  * the address switches: Javed set to 1 and Woof to 2, with the fourth switch (A3) off. A3 on adds 8 to both IDs (e.g. 0x719 and 0x779), and an MPPT with all switches off never replies;
  * the MPPTs are on the same CAN bus as the telemetry board;
  * the MPPTs are powered and running (they may need voltage from the solar array to start).

  To test one MPPT on the bench, power it, connect it to the telemetry board and look for 0x771 (or 0x772) in the board's SD card log. The board also ignores whether its polls were actually sent; checking that in the firmware would rule out the board's side completely.
* [dbc/peri-WSC-2027/orion.dbc](dbc/peri-WSC-2027/orion.dbc) follows the Orion BMS profile of 15 December 2026 (`Orion_CANBUS_20261215_2.dbc`), which sends the cell voltages as 2 bytes; the profile before it sent only their low byte (confirmed by the 14 December 2026 car test). Recordings made with earlier profiles decode their 0x701 and 0x702 messages wrongly with the default set: decode the iESC 2026 recordings (and any before December 2026) with `--dbc-set ortus-ESC-2026` (see [dbc/README.md](dbc/README.md#the-iesc-2026-set-ortus-esc-2026)), and those from 1 to 14 December 2026 with orion.dbc from git history. Orion `PackCurrent` and `PackPower` are **negative when the battery is discharging** (e.g. driving): the dashboards label them "(-ve = discharging/driving)". The MPPT `VoltageOut` and `AmbientTemperature` are still stored as raw values. These and the other gaps are marked `TODO: add ...` in the DBC files and listed at the end of [dbc/SIGNALS.md](dbc/SIGNALS.md#still-to-be-documented).
* Logs recorded with firmware from before 15 November 2026 (including all iESC 2026 recordings) have the GPS position as separate Latitude and Longitude messages in NMEA `ddmm.mmmm`, with the sign in a separate N/S, E/W character, which a Grafana map panel cannot use directly. The board now sends one GpsPosition message in signed decimal degrees, which the dashboards use. [road_lookup.py](Receiver/live_calculations/road_lookup.py) reads both.
* If the serial port is lost (e.g. the XBee's USB is unplugged, or a [software-in-the-loop replay](Receiver/README.md#testing-without-hardware-software-in-the-loop-sil) ends), the receiver logs "Serial port lost" and stops as if Ctrl-C had been pressed, saving and closing its outputs. It does not reconnect: plug the XBee back in and start the receiver again.

**Timestamps**
* Grafana's time range ends at "now" by the laptop's clock, but the data is stamped with the car's GPS time. If the laptop's clock is behind GPS time, the newest data is not shown until the clock catches up, so the dashboards seem to lag. At the track there is usually no internet time to set it from, so the receiver can set it from the car's GPS time, through chrony, once chrony is set up with `sudo python3 gpstime/setup_chrony.py` (answer `true` to "Set the laptop clock from GPS time" when the receiver starts): see [gpstime/README.md](gpstime/README.md). This is only good to about ±0.5 s, because the board sends the GPS time in whole seconds, on a timer; the Telemetry Board dashboard shows how far the laptop clock is from GPS time.
* Until the first valid GPS time message arrives (non-zero day, year 2020 to 2079), timestamps are based on the laptop's clock when the first frame arrived, so they are only as accurate as the laptop's clock. The board sends the GPS time as soon as the GPS module has it, without waiting for a position fix, including in its first message after start-up; with a working backup battery in the GPS module that is within a few seconds of power-up. Without one, the module can take a minute or more to get the time from the satellites. The same applies after the board restarts (its `millis()` start again from 0) until its next GPS time message arrives: before December 2026, a frame that arrived in that gap was stamped about 49.7 days late (e.g. 2027-02-04 for a frame sent on 16 Dec 2026), when the radio lost the board's first GPS time message after the restart.

**Usability**
* InfluxDB details (host, port, user `admin`, password) are stored in plain text, in [Receiver/config.yml](Receiver/config.yml) (also used by `tools/hex2influx.py` and the live calculations, which all read it from there). They all use the database `DUSCiESC`.
* The Excel output is saved every 10 s (`xlsxSaveInterval`) and when the receiver stops. If the receiver is killed without Ctrl-C, up to that many seconds of rows are missing from the Excel file (the SD card log still has them).
* The dashboards in [Grafana/](Grafana/) are not loaded into Grafana automatically: import them again after changing them (see [Grafana/README.md](Grafana/README.md#importing)).

**Dependencies**
* InfluxDB is reached through the `influxdb` Python client (pinned to 5.3.1 in [Receiver/requirements.txt](Receiver/requirements.txt) and [Receiver/live_calculations/requirements.txt](Receiver/live_calculations/requirements.txt)), which only supports InfluxDB 1.x and is no longer maintained. It works now, but already gives a deprecation warning on recent Python (it uses `datetime.utcfromtimestamp()`) and may stop working on a future Python version. The receiver ([LiveTelemetry.py](Receiver/LiveTelemetry.py), [storer_extension.py](Receiver/storer_extension.py)), [tools/hex2influx.py](tools/hex2influx.py) and the live calculations all use it, so moving to InfluxDB 2.x or later (and its `influxdb-client` library) means changing all of them.

**Firmware**
* **A few CAN frames are still lost on the car before they are logged or sent: about 0.04 to 0.1% on the bench** (13 December 2026, car parked; about 1 CAN overflow per minute), down from about 3% with the firmware before December 2026 (4 to 16% of the WaveSculptor messages 0x304 to 0x30E; the older firmware in the iESC 2026 and WSC 2023 SD card logs lost about 30% of all WaveSculptor frames). The MCP2515 CAN controller holds only two frames and its interrupt pin is not wired, so the board must read it about every 2 ms during a burst of CAN frames. The board now keeps its SD card log in RAM and writes it to the card between bursts, without waiting for the card (see [Telemetry/README.md](Telemetry/README.md#when-the-sd-card-is-written)); the frames still lost are probably when the SD card flush (every `sd_update` ms, 10 s in the supplied `config.txt`; each takes about 10 to 17 ms) coincides with a burst. The status message's CAN Overflows byte counts them: about 2 per minute while driving in the 16 December 2026 track test (554 in 4.9 hours of SD card logs).
* The firmware has not been updated to the newer CANApi v1.0-beta.4 firmware on the `PERI-DEVELOPMENT-OF-2026-the-big-refactor` branch.

## History

* 2021: first version of the telemetry code (see branch `LEGACY-2021`, tag `Spec-2021`)
* BWSC 2023: on-vehicle firmware and the original spreadsheet-based receiver (see branch `LEGACY-BWSC2023`, tags `BWSC2023-final` and `Spec-BWSC2023`)
* ESC 2024: separate, simpler receiver script written by Ethan Glen (EG) (see branch `LEGACY-ESC-CODE`, tags `Spec-ESC-2024` and `Spec-ESC-2026`)
* 2024: receiver rewritten as a Python package with DBC decoding, storage plugins and tests, by Owen Foo (OF)
* Peri (2026+): updated and tested with Peri (Nov 2026) by Toby B (TPB), Ben G (BG), Ben J (BJJ) and Matthew T (MPT)
