# Receiver (telemetry laptop)

[LiveTelemetry.py](LiveTelemetry.py) reads radio frames from the XBee serial port, checks each frame's CRC and decodes it using a set of CAN database files in [../dbc/](../dbc/). Each decoded message is passed to the storage plugins enabled in [config.yml](config.yml):

* InfluxDB 1.x, database `DUSCiESC` on `localhost:8086`, for the Grafana dashboard to display (on by default)
* an Excel workbook (off by default)
* a CSV file (on by default)
* a raw `.BIN` file of every frame as received, in the same format as the SD card log (on by default)

Every decoded message is also printed to the terminal.

## Dependencies

Python 3.10 or later, and, from the top of the repository:

```shell
pip install -r Receiver/requirements.txt     # pyserial, influxdb, openpyxl, crccheck, numpy, cantools, tqdm, PyYAML
```

`influxdb` is the InfluxDB **1.x** client. The receiver will not work against InfluxDB 2.x or 3.x without code changes.

The user also needs read access to the serial port (`sudo usermod -aG dialout $USER`, then log out and in again).

The [live calculations](live_calculations/README.md) have their own, separate `requirements.txt`.

## Running

The receiver is a Python package, so run it as a module from the **top** of the repository (not from this directory):

```shell
python3 -m Receiver.LiveTelemetry
```

To decode with an older car's DBC files, e.g. when replaying one of its recordings, name their set: `python3 -m Receiver.LiveTelemetry --dbc-set shrody-WSC-2023` (or `./RunTelem.sh --dbc-set shrody-WSC-2023`). Without `--dbc-set` the default set, `dbc_default_set` in [config.yml](config.yml), is used. The choice is for this run only: it is not one of the questions, and is not saved as a last used setting. The set in use is printed at the start. Units and names can differ between sets, so use a separate InfluxDB database for another car's data; the dashboards are for the default set. `-h` lists the sets.

It first asks for these settings for this session, showing each default from [config.yml](config.yml) in square brackets. Press Enter to use the default, or type a new value; true/false questions also accept yes/no. The answers apply to this run only: `config.yml` is not changed.

Before the `Serial port` question it lists the USB serial ports, with what each one is (the XBee is always a USB device; any other serial ports are summarised on one line). If the default port is not plugged in, it also suggests the port most likely to be the XBee: the last used port if it is plugged in (type `l`), otherwise an FTDI device ("probably the XBee"), otherwise any USB serial device (type its name):

```
Receiver settings for this session (press Enter to use the default from Receiver/config.yml)
Serial ports found:
  /dev/ttyUSB1  (FT231X USB UART, FTDI)
  (and 32 other serial ports, not USB so not the XBee: /dev/ttyS0 to /dev/ttyS31)
Suggested: /dev/ttyUSB1 (FTDI USB serial, probably the XBee): type it to use it
Serial port [ default: /dev/ttyUSB0 ]:
```

The port listing and suggestion come from Ben Jennery's `PERI-DEVELOPMENT-BBJ-1126` branch ([serial_port.py](serial_port.py)).

```
Serial port [ default: /dev/ttyUSB0 ]:
Telemetry Session Name (no spaces) [ default: telem-received ]:
Excel logging (true/false) [ default: false ]:
BIN logging (true/false) [ default: true ]:
CSV logging (true/false) [ default: true ]:
InfluxDB logging (true/false) [ default: true ]:
InfluxDB database name [ default: DUSCiESC ]:
InfluxDB username [ default: admin ]:
InfluxDB password [ default: password ]:
Set the laptop clock from GPS time (true/false) [ default: false ]:
```

The InfluxDB database name, username and password are only asked for if you answer `true` to `InfluxDB logging`. The receiver then checks that the database exists:

* If it does, it says `InfluxDB database '...' found` and carries on.
* If it does not, it asks whether to **create** it or use the **default** (the database in `config.yml`, `DUSCiESC`); pressing Enter uses the default, which guards against a mistyped name. If you choose create, it says it is creating the database, and reminds you that Grafana reads from the database set in its InfluxDB data source: to see this session in Grafana, change that data source's **Database** to the new name (**Connections → Data sources → InfluxDB**), or add a second data source for it. It then waits until you press Return on its own to continue, or `q` (or `Q`) then Return to quit without starting the receiver (the new database is kept); any other answer asks again.
* If the default database itself does not exist (e.g. on a new laptop), it asks whether to create it. If you answer `false`, it says nothing will be stored in InfluxDB until the database exists, and carries on.
* If creating a database fails, it says so and, if the name was not the default, uses the default database instead.
* If InfluxDB cannot be reached (not running, or wrong username or password with authentication on), it says so and waits until you press Return on its own to start anyway, or `q` (or `Q`) then Return to quit; any other answer asks again. If you start anyway, messages are not stored in InfluxDB until it can be reached and the database exists: the receiver logs `InfluxDB cannot be reached` once, keeps running and saving its other outputs, tries again every 5 s (`influxRetryAfter` in [config.yml](config.yml)), and logs when InfluxDB can be reached again.
* Messages are written to InfluxDB in batches, one request every 0.5 s (or every 500 messages, if sooner), not one request per message, so Grafana shows them up to about 0.5 s later. The rest are written when the receiver stops. A batch InfluxDB refuses or fails to write is logged and dropped (the BIN, CSV and Excel outputs still have it, and `tools/hex2influx.py` can load it afterwards). Change the timing with `influxBatchSeconds` and `influxBatchPoints` in [config.yml](config.yml).

**Set the laptop clock from GPS time.** Answer `true` to have chrony set the laptop's clock from the car's GPS time, as it arrives in the GPS time messages (TimeAndFix), with the internet time servers as a backup. Grafana's "now" is the laptop's clock while the data is stamped with GPS time, so this keeps the dashboards up to date at the track, where there is usually no internet time. chrony must be set up for it once per laptop, with `sudo python3 gpstime/setup_chrony.py`: see [gpstime/README.md](../gpstime/README.md). If it is not, the receiver says so after the question, and once more when the first GPS time arrives, and carries on without setting the clock. Answer `false` when replaying an old log, or the laptop clock is set to the time in the log. The default is `gpsSetsLaptopClock` in [config.yml](config.yml); chrony's socket, `chronySocket`, is not asked for. How the clock is set is in [gps_clock.py](gps_clock.py).

The session name starts each output file's name (`<session name>-YEAR-MONTH-DAY-HHMMSS.csv`), so it cannot contain spaces (use `-` or `_`) or `/ \ : * ? " < > |`. The other settings in the table below are always taken from `config.yml`. If there is no keyboard input (for example, the receiver is started as a service), the defaults are used.

**Last used settings.** Once the serial port has opened, the answers are saved in a file called `.env` in the directory the receiver was started from (normally the top of the repository). The next time it is started from that directory, each question also shows the value used last time:

```
Serial port [ default: /dev/ttyUSB0, last used: /dev/ttyUSB1 ]:
```

Type `l` to use the last used value, or `d` (or press Enter) for the default from `config.yml`; you can still type a new value instead. (So while a last used value is shown, `d` and `l` cannot be used as a serial port or session name.) If InfluxDB is off, the InfluxDB database name, username and password from the time before are kept in `.env`. A setting that is missing from `.env`, or not a valid answer (e.g. after editing the file by hand), is shown without a last used value. The settings are not saved if you quit at one of the questions, or before a serial port opens (so a mistyped port is not saved). `.env` holds the InfluxDB password in plain text, so it is git-ignored: do not commit or share it. Delete it to go back to the defaults only.

While it runs, it records the radio bandwidth in InfluxDB every 5 seconds by default (if InfluxDB is on): measurement `Receiver/RadioLink`, field `KilobytesPerSecond`, the kilobytes (1 kB = 1024 bytes) received from the XBee per second, as a float (`0.0` means nothing is arriving). The Grafana panels multiply it by 8.192 to show it in kbit/s (1 kbit = 1000 bits), the unit used for bandwidth everywhere in the documentation. For scale, the serial line at 115200 baud carries at most 92.16 kbit/s. It is timestamped with the laptop clock (UTC), not the car's GPS time, and recording starts when the first frame arrives. It is not printed on the terminal or written to the CSV, Excel or BIN files. Change how often with `bandwidthLogInterval` in [config.yml](config.yml). Field `FramesPerSecond` is the number of frames (messages) received per second over the same interval, as a float, counting every frame whether or not it then passes its CRC check. For example, in Grafana, in kbit/s: `SELECT mean("KilobytesPerSecond") * 8.192 FROM "Receiver/RadioLink" WHERE $timeFilter GROUP BY time($__interval)`.

In the same measurement, field `CanBusEstimatedKilobitsPerSecond` is the estimated load on the car's CAN bus, in kilobits per second of 1024 bits, as a float. The Grafana panels multiply it by 1.024 to show it in kbit/s of 1000 bits, like every other bandwidth in the documentation. The bus runs at 125 kbit/s; the bench tests on 12 December 2026 (motor controller and driver controls only) come to about 9.1 kbit/s, 7.3 % of the bus. It is worked out in [can_bus_load.py](can_bus_load.py):
* each frame received that was on the CAN bus counts at its exact length on the bus, in bits: start of frame, ID, control bits, data, the CAN CRC, the stuff bits the CAN controller inserts, and the ACK, end of frame and 3-bit gap after it (a standard frame with 8 data bytes is 111 bits before stuffing, up to 135 with it);
* messages marked `SentOnCanBus` 0 in the DBC files are not counted: the board's own GPS and status messages (in [telemetry.dbc](../dbc/peri-WSC-2027/telemetry.dbc)), which it sends only to the radio and SD card, not onto the CAN bus. Every other message is counted, including the board's MPPT polls, which do go on the bus. A new message the board only logs needs `SentOnCanBus` 0 too (see [dbc/README.md](../dbc/README.md));
* each CAN overflow the board reports (the `CanOverflows` signal of its status message, found by that name in the DBC files) is added as one full-length frame (135 bits), because frames lost to an overflow never reach the radio. One overflow can lose more than one frame, so this is still an underestimate when there are overflows;
* frames lost or damaged on the radio are not counted. Only the lowest 16 bits of each CAN ID are sent, so for an extended (29-bit) ID the stuff bits are worked out from the full ID of the DBC message with the same lowest 16 bits; for the two Orion thermistor messages that share 0xF380, the one the decoder picks by its checksum; for an ID above 0x7FF in no DBC file, the top 13 ID bits are taken as 0, which can change its length by a few bits. No CAN IDs are set in the code;
* the Orion thermistor module's J1939 address claim (`AddressClaim`, 0x18EEFF80), which is on the bus but which the board's CAN controller filters out (see [Telemetry/README.md](../Telemetry/README.md#can-acceptance-filters)), is added: one frame (8 data bytes, always the same) per its cycle time in the DBC file, 200 ms, of board time while the module's temperature messages (0xF380, either type) are arriving, about 0.7 kbit/s. Gaps of more than 1 s between them add none (the module is off, or the frames were lost on the radio, which are not counted either). A recording made before the filter has the address claims themselves: once one is received, they are counted as they arrive instead of being added.

For example, in Grafana, in kbit/s: `SELECT mean("CanBusEstimatedKilobitsPerSecond") * 1.024 FROM "Receiver/RadioLink" WHERE $timeFilter GROUP BY time($__interval)`.

Field `LaptopClockOffsetSeconds`, in the same measurement, is how far the laptop clock is from the car's GPS time, in seconds, as a float: positive when the laptop clock is ahead, negative when it is behind. It is recorded whether or not the receiver is setting the laptop clock, as the average over the GPS time messages with a position fix received in that interval, and left out when none arrived. For each message it is the laptop clock when the frame arrived minus the GPS time in it plus 0.5 s (the board sends the time in whole seconds, on a timer, so the time in a message is on average about half a second old), so it is only good to about ±0.5 s. The Telemetry Board dashboard shows it (row "Laptop clock vs GPS time").

**Weather forecast.** With InfluxDB on and `weatherForecast: true` (the default), the receiver also prints `Weather forecast: updating every 60 s ...` and, in the background, fetches the weather forecast for the car's latest GPS position every minute from [Open-Meteo](https://open-meteo.com) (open source, free, no key), for the [Weather dashboard](../Grafana/README.md#weather-dashboard). Without a GPS position from the last 15 minutes it uses the Department of Engineering, Durham University. It uses the finest model that covers the position (`weatherModels`: the Met Office UKV, 2 km, over the UK, Ireland and nearby; Météo-France AROME HD, 1.3 km; DWD ICON-D2, 2.2 km), and stores the next 12 hours in 15-minute steps (measurement `Weather/Forecast`, see the [InfluxDB schema](#influxdb-schema)). It needs internet on the laptop: without it, the receiver prints `Weather forecast: no update (...)` once and keeps trying, and the receiver itself is not affected. To fetch the forecast while the receiver is not running: `python3 -m Receiver.weather_forecast` (add `--once` for a single update). Open-Meteo's free service is for non-commercial use and allows 10,000 requests a day. Once a minute is 1,440 requests, but Open-Meteo counts a request for more than 10 values as more than one: these ask for 12 values from each of two models, about 2.4 each, so about 3,500 a day. Keep `weatherInterval` at 60 s or more. Every 30 minutes (`weatherRainMapInterval`) it also fetches the rain forecast for the next 3 hours on a 9 x 9 grid of points 7.5 km apart around the same position (60 km across), for the dashboard's rain maps (measurement `Weather/RainMap`). Open-Meteo counts each grid point as a request, so that is about 3,900 a day: about 7,400 in all. A bigger grid or more frequent updates can go over the 10,000.

Press **Ctrl-C** to stop it. The output files and the InfluxDB connection are closed cleanly. Ctrl-C at one of the questions quits without starting the receiver.

If the serial port cannot be opened, the receiver prints `Cannot open serial port ...` with the reason and what to check, lists the ports again and asks for the port again (Enter tries the default again, e.g. after plugging the XBee in); no output is created until a port opens. For example, the XBee is not plugged in or the port is the wrong one (`... does not exist`), another program has it open, or you do not have permission to use it (on Linux, add yourself to the `dialout` group). Ctrl-C at the question quits. If there is no keyboard input to ask with (e.g. started as a service), it exits instead.

Once the port is open it prints `Opened <port> at <baud> baud`. If `serialBaud` in `config.yml` is not 115200, it also warns that it must match the XBee's baud rate: a wrong rate gives no error, only `CRC FAIL` frames. A port that opens is not proof the XBee is working: if nothing is printed, or every frame is `CRC FAIL`, check it with [tools/check_xbee_settings.py](../tools/check_xbee_settings.py).

### Adding flags

While it runs in a terminal, the receiver splits the window in two: the messages on top and the flags below. A flag marks a moment in the data with a type and a label, e.g. `Pitstop: changed front left tyre`.

1. Press **Enter** (or Space) on `[ Add flag ]`. The flag gets the car's time at this moment.
2. Choose a type with **up / down**, then press Enter.
3. Type a label (letters, numbers, spaces, `-`, `_` and `.`). To change the time, e.g. for something that was missed, choose the day, hour, minute or second with **left / right** and change it with **up / down**.
4. Press **Enter** to save. **Esc** goes back a step.

Scroll back through the messages with the **mouse wheel or trackpad** at any time, even while adding a flag (Page Up / Page Down also work). **Up / down** scroll too when no flag is being added. Esc (or End) returns to the newest.

* Flags are saved in the CSV, Excel and InfluxDB outputs, as `Laptop/Flag` with the fields `Type` and `Label`. They are not in the BIN, and are not the driver's flag switch, which is `Flag` in `Telemetry/SystemStatusMessages`.
* The types are `flagTypes` in [config.yml](config.yml).
* Flags cannot be added before the first message from the car.
* If the receiver is not run in a terminal, or is run on Windows, it prints the messages as plain text, without flags.

## Configuration

All the receiver's settings are in [config.yml](config.yml), in this folder; [receiver_config.py](receiver_config.py) reads it when the receiver starts. For the settings asked for when the receiver starts (see [Running](#running)), the values in `config.yml` are the defaults. Relative folders are relative to the top of the repository, except the three output folders, which are always inside `sessionLogsFolder` (`session-logs`). Every setting must be present: if one is missing, misspelt or the wrong type (for example `"false"` in quotes instead of `false`), the receiver stops with an error naming the file and the setting. The file has a comment explaining each one.

| Setting | Name in `config.yml` | Default |
|---|---|---|
| Serial port | `serialPort` | `/dev/ttyUSB0` |
| Output folder | `sessionLogsFolder` | `session-logs` (relative to the top of the repository, or absolute) |
| Baud rate | `serialBaud` | **115200** (must match the XBee) |
| InfluxDB host, port, user, password, database | `host`, `port`, `username`, `password`, `db` under `ifCredentials` | `localhost`, `8086`, `admin`, `password`, `DUSCiESC` |
| InfluxDB on / off | `enabled` under `ifCredentials` | `true` (on) |
| Excel on / off | `xlsxEnabled` | `false` (off) |
| Excel folder, inside `sessionLogsFolder` | `xlsxOutputFolder` | `excel` |
| Excel save interval | `xlsxSaveInterval` | **10** seconds |
| InfluxDB batches: write at least this often, or when this many messages are waiting | `influxBatchSeconds`, `influxBatchPoints` | **0.5** seconds, **500** messages |
| InfluxDB write timeout | `influxTimeout` | **2** seconds |
| Wait before trying InfluxDB again after it could not be reached | `influxRetryAfter` | **5** seconds |
| How often the radio bandwidth and CAN bus load are recorded in InfluxDB | `bandwidthLogInterval` | **5** seconds |
| Set the laptop clock from GPS time, through chrony (see [gpstime/README.md](../gpstime/README.md)) | `gpsSetsLaptopClock` | `false` (off) |
| chrony's socket for the GPS time samples: must match [gpstime/20-telemetry-gps.conf](../gpstime/20-telemetry-gps.conf) | `chronySocket` | `/run/chrony.telemetry.sock` |
| Fetch the weather forecast for the Weather dashboard (with InfluxDB on; see [weather_forecast.py](weather_forecast.py)) | `weatherForecast` | `true` (on) |
| How often the forecast is fetched | `weatherInterval` | **60** seconds |
| How far ahead it is fetched (1 to 48) | `weatherHours` | **12** hours |
| Forecast models, finest first: the first that covers the position is used | `weatherModels` | `ukmo_uk_deterministic_2km`, `meteofrance_arome_france_hd`, `icon_d2` |
| Position used without a recent GPS position: the Department of Engineering, Durham University | `weatherDefaultLatitude`, `weatherDefaultLongitude` | **54.7670**, **-1.5717** |
| A GPS position older than this is not used for the forecast | `weatherGpsMaxAge` | **900** seconds |
| Fetch the rain maps' grid (with `weatherForecast` on) | `weatherRainMap` | `true` (on) |
| How often the rain maps' grid is fetched (at least 300) | `weatherRainMapInterval` | **1800** seconds |
| Grid points along each side (odd, 3 to 15) | `weatherRainMapSize` | **9** (81 points) |
| Distance between grid points (1 to 50) | `weatherRainMapSpacing` | **7.5** km |
| Types of flag to choose from | `flagTypes` | Measure, Test, Pitstop, Driver change, Technical issue, Lap, Weather, Other |
| CSV on / off | `csvEnabled` | `true` (on) |
| CSV folder, inside `sessionLogsFolder` | `csvOutputFolder` | `csv` |
| BIN (raw) on / off | `binEnabled` | `true` (on) |
| BIN folder, inside `sessionLogsFolder` | `binOutputFolder` | `BIN` |
| Output file name | `sessionLogName` | `telem-received` (files are `telem-received-YEAR-MONTH-DAY-HHMMSS.xlsx` / `.csv` / `.BIN`) |
| DBC set used when a run does not ask for one with `--dbc-set` | `dbc_default_set` | `peri-WSC-2027` |
| Named sets of CAN database files, called CAR-EVENT-DATE (see [../dbc/README.md](../dbc/README.md#dbc-sets)) | `dbc_sets`, in folder `dbc_folder` | `peri-WSC-2027`, `ortus-ESC-2026`, `shrody-WSC-2023` |

The InfluxDB timings and `bandwidthLogInterval` must be more than 0; `influxBatchPoints` is a whole number.

Each output is switched on or off with its own `true`/`false` setting. Output files go in the `session-logs/` folder at the top of the repository, whichever directory the receiver is started from: Excel in `session-logs/excel/`, CSV in `session-logs/csv/`, BIN in `session-logs/BIN/`. The folders are created when first needed. Each run of the receiver writes **new** files, named after the laptop's local date and time when the **first frame arrived**, e.g. `session-logs/csv/telem-received-2026-11-15-143012.csv`; the files from one run have the same name. The files (and the InfluxDB connection) are only set up when the first frame arrives: if none arrives, empty files are created when the receiver stops. If the serial port cannot be opened, no files are created. `session-logs/` is git-ignored, so session logs are not committed by accident.

## Radio frame format

Each frame from the vehicle is:

```
[millis 4B, little-endian][CAN ID 2B, big-endian][DLC 1B][data, DLC bytes][CRC16 2B, big-endian][0x7E]
```

* `millis` is the board's uptime in ms when the frame was sent. It is used for the timestamp (see [Timestamps](#timestamps)).
* The CRC is CRC-16/MODBUS (reflected polynomial `0xA001`, initial value `0xFFFF`), the same as AVR `_crc16_update` on the board. It is calculated over the millis, CAN ID, DLC and data bytes. The receiver **does** check it: frames that fail are dropped from InfluxDB, and written to the Excel/CSV output as Item `CRCFail` with an empty Source, the frame's bytes in hex as field `Data`, CRC `False`, and the current reference time (see [Timestamps](#timestamps)) rather than the frame's own time, which cannot be trusted.
* Only the `DLC` data bytes are decoded. A frame with more or fewer data bytes than its DLC is rejected even if its CRC passes: frames run together after a lost end of frame marker can pass the 16-bit CRC by chance. A frame with fewer data bytes than its message's length in the DBC file is not decoded either (see below).
* `0x7E` marks the end of a frame and is **not** escaped inside the frame (see Known limitations in the top-level [README](../README.md#known-limitations)), so a `0x7E` in the millis, data or CRC splits the frame. Splitting a capture into frames is done in [frame_reader.py](frame_reader.py). It re-joins split frames: a piece that is not a complete frame (length matching its DLC, valid CRC) is joined back, with the `0x7E`, to the pieces after it until the result is complete. A piece that is a complete frame on its own is never joined. Bytes lost on the radio, sometimes including a `0x7E`, can leave what is left of one frame run into the next (often just the 4 `millis` bytes of a frame, followed by a whole frame). So before giving up on a piece, complete frames at its start and end are split off it and passed on separately; the bytes left are passed on unchanged, so they are still reported as a CRC failure. On the iESC 2026 SD card logs re-joining recovers about 2.4% of frames, which were previously lost (the SD card logs have no radio losses, so nothing is split there). On radio captures, splitting recovers about 6 to 8% more frames (`Tests/data/NRT.BIN`: 284). The live receiver `LiveTelemetry.py` and the offline tools (`hex2csv`, `hex2influx`) both use it, so they store the same frames from the same bytes. Live, a split frame is stored as soon as its last piece arrives.

## CAN decoding (DBC files)

Messages are decoded with [cantools](https://cantools.readthedocs.io/) from the standard `.dbc` CAN database files in [../dbc/](../dbc/). The default set, [peri-WSC-2027](../dbc/peri-WSC-2027/), has:

| File | Device(s) | Messages |
|---|---|---|
| [wavesculptor_22.dbc](../dbc/peri-WSC-2027/wavesculptor_22.dbc) | Tritium WaveSculptor motor controller, driver controls | motor, bus and status messages |
| [orion.dbc](../dbc/peri-WSC-2027/orion.dbc) | Orion BMS | `PackParameters` (0x700), `CellTempsDCL` (0x701), `CellVoltages` (0x702) |
| [orion-thermister-expansion.dbc](../dbc/peri-WSC-2027/orion-thermister-expansion.dbc) | Orion thermistor expansion module | `ThermistorGeneral` (0x1838F380, received as 0xF380), `ThermistorModuleToBms` (0x1839F380, also received as 0xF380: see below), `AddressClaim` (0x18EEFF80, received as 0xFF80), `LegacyBroadcast` (0x080) |
| [MPPT.dbc](../dbc/peri-WSC-2027/MPPT.dbc) | MPPTs `Javed` and `Woof`, plus the board's MPPT poll requests | `Javed` (0x771), `Woof` (0x772), `MpptPollJaved` (0x711), `MpptPollWoof` (0x712) |
| [telemetry.dbc](../dbc/peri-WSC-2027/telemetry.dbc) | The telemetry board itself | GPS `TimeAndFix` (0xF6), `SpeedAndAngle` (0xF7), `AltitudeAndSatellites` (0xFA), `GpsPosition` (0xFB), `SystemStatusMessages` (0x111); `Latitude` (0xF8) and `Longitude` (0xF9) in logs recorded with firmware from before 15 November 2026 only |

**29-bit (extended) CAN IDs.** The board sends only the lowest 16 bits of each CAN ID. An ID that is not an 11-bit ID in the DBC files is looked up among the extended messages by those 16 bits. Two of the Orion thermistor module's messages have the same lowest 16 bits (0xF380): a frame is decoded as `ThermistorModuleToBms` (type 1) if its byte 7 is that message's checksum, and as `ThermistorGeneral` (type 2) if not ([can_dbc_decoder.py](can_dbc_decoder.py); see [dbc/README.md](../dbc/README.md#orion-thermistor-expansion-module)).

**What every message and signal means, its unit and scaling, and what to query in Grafana:** see the generated [CAN signal reference (dbc/SIGNALS.md)](../dbc/SIGNALS.md). For an introduction to CAN and DBC files, and how this documentation is maintained, see [dbc/README.md](../dbc/README.md).

How a DBC entry maps to the output:

* The message name (`BO_ <id> <name>`) becomes the **Item**, e.g. `PackParameters`.
* The message's sender (the last word of the `BO_` line) becomes the **Source**, e.g. `Orion`.
* Each signal (`SG_`) becomes one field, using the DBC's scaling, offset and byte order.
* A signal with the unit `"ascii"` is decoded as a single character instead of a number. This is used for the GPS hemisphere characters `GpsLat` (N/S) and `GpsLon` (E/W), in the `Latitude` and `Longitude` messages of logs recorded with firmware from before 15 November 2026.
* Value tables (`VAL_`, e.g. 255 = "Good") are documentation only: the receiver always stores the number, so InfluxDB fields stay numeric.

The GPS position arrives in `Telemetry/GpsPosition` (0xFB), fields `GpsLatitudeDeg` and `GpsLongitudeDeg`, in signed decimal degrees. Logs recorded with firmware from before 15 November 2026 have it instead in `Telemetry/Latitude` and `Telemetry/Longitude`, in NMEA `ddmm.mmmm` format with the sign in the separate hemisphere character; the receiver stores those as sent, and [live_calculations/road_lookup.py](live_calculations/road_lookup.py) converts them.

The tests decode with the `peri-WSC-2027` files (`TEST_DBC_SET` in [../Tests/conftest.py](../Tests/conftest.py)), so `pytest` catches a DBC change that breaks the expected output.

### Adding a new CAN message

Follow the steps in [dbc/README.md](../dbc/README.md#changing-or-adding-a-message-or-signal): edit the `.dbc` file (including a plain-English comment), regenerate `dbc/SIGNALS.md`, and run `pytest`. If you add a new `.dbc` file, also list it in its set, in `dbc_sets` in [config.yml](config.yml). Then replay a capture that contains the message (see [Testing without hardware](#testing-without-hardware-software-in-the-loop-sil)) and check the decoded values.

Renaming a message, sender or signal, or changing its scaling, changes what is stored in InfluxDB; see the warning in [dbc/README.md](../dbc/README.md#changing-or-adding-a-message-or-signal).

Frames with a CAN ID that is not in any DBC file are logged as a warning and stored as Item `ID UNRECOGNISED`, Source `ERROR`, with the CAN ID as the only field. Frames of the wrong length are stored the same way, as Item `DLC MISMATCH` (a different number of data bytes from the frame's DLC) or `DECODE ERROR` (fewer data bytes than the message's length in the DBC file).

Messages with no data (the MPPT poll requests) have no fields, so they are not written to InfluxDB.

## InfluxDB schema

You need to know this schema when building Grafana panels:

| Measurement | Fields | Example |
|---|---|---|
| `<Source>/<Item>` | One field per DBC signal, named as in the DBC | `Orion/PackParameters`: `PackCurrent`, `PackInstVoltage`, `PackSoc`, `RelayState` |
| `ERROR/ID UNRECOGNISED` | `ID` (the unknown CAN ID) | |
| `ERROR/DLC MISMATCH` | `ID`, `DLC`, `Bytes` (data bytes actually received) | |
| `ERROR/DECODE ERROR` | `ID`, `DLC` | |
| `Weather/Forecast` | `Temperature` (degC), `RelativeHumidity` (%), `Precipitation` (mm in the 15 minutes before), `PrecipitationProbability` (% in that hour), `WeatherCode` (WMO code), `CloudCover` (%), `SolarIrradiance`, `DirectIrradiance`, `DiffuseIrradiance` (W/m², mean of the 15 minutes before), `WindSpeed`, `WindGusts` (km/h, 10 m up), `WindDirection` (degrees the wind comes from), `Model` | One point per 15 minutes ahead, timestamped with the time it is a forecast for; a newer forecast for the same time replaces the older one. Written by [weather_forecast.py](weather_forecast.py) |
| `Weather/RainMap` | `Latitude`, `Longitude`, `RainRate` (mm/h, from the precipitation in the 15 minutes before), `Model`; tag `Cell` (grid point, `r<row>c<column>` from the north-west) | One point per grid point per 15 minutes, for the next 3 hours, timestamped with the time it is a forecast for; a newer forecast replaces the older one. Written by [weather_forecast.py](weather_forecast.py) every `weatherRainMapInterval` seconds |
| `Weather/Location` | `Latitude`, `Longitude`, `Source` (`GPS` or `Default`), `Model`, `ForecastHours`, `ForecastPoints`, `GridLatitude`, `GridLongitude`, `GridElevation` | Where each forecast update was for, timestamped with the laptop time of the update |

Measurement names contain `/` (and sometimes spaces), so they must be double-quoted in InfluxQL:

```shell
influx -database DUSCiESC -execute 'SELECT * FROM "Orion/PackParameters" LIMIT 10'
```

The [live calculations](live_calculations/README.md) write their results back to InfluxDB under their own measurements.

### Timestamps

Points are stamped with the **vehicle's GPS time**, not the laptop's receive time:

* Each `TimeAndFix` message (CAN ID 0xF6) with a valid date gives the GPS time at the board's `millis` value when it was sent. The receiver finds this message by its name, `TimeAndFix`, in the DBC files, so its CAN ID is not set in the code. A valid date has a non-zero day and a year from 2020 to 2079 (`GpsYear` 20 to 79, the signal's range in [telemetry.dbc](../dbc/peri-WSC-2027/telemetry.dbc)): before it has the time, the GPS module reports a default date with year 80 (2080 as the receiver reads it), which is ignored, with one warning. A position fix is not needed.
* Every frame is stamped with the receiver's clock: a reference time at a reference `millis`, plus the difference between the frame's `millis` and the reference `millis`. The first valid GPS time sets the reference to that GPS time plus half a second (`GPS_TIME_AGE` in [telemetry_parser.py](telemetry_parser.py)). The GPS time is in whole seconds and the board sends it on its own `gps_update` timer, not lined up with the GPS second, so it is the start of a second that began 0 to 1 s earlier: half a second on average.
* After that, each `TimeAndFix` moves the clock only 1/30 of the way towards its GPS time (plus half a second), and the change is phased in over the following `millis` at no more than 10%, so **timestamps never go back**. The GPS time in successive messages wanders by up to a second against the board's `millis`, as the board's timer drifts through the GPS second, and where it crosses the start of a second the time flickers by a whole second from one message to the next. Setting the clock from each message, as the receiver did before, made timestamps jump back and forward by up to 1 s (290 times in the 8 SD card logs of 16 December 2026). Averaged over about 30 messages, timestamps are within about ±0.5 s of GPS time, smoothly. The `TimeAndFix` frame is stamped with the clock as it has just been moved.
* If a `TimeAndFix` is more than 3 s from the clock, the clock is set to it at once, with a warning. When the board restarts (its `millis` go back), frames are stamped from the laptop's clock, as before the first GPS time, until its next `TimeAndFix`, which then sets the clock at once.
* Until the first valid GPS time arrives, the first frame received sets the reference: the laptop's clock when it arrived, at that frame's `millis`. Timestamps from before the first GPS time are therefore only as accurate as the laptop's clock (plus the radio delay), however long the board has been running. When reading an SD card log or a replay with the offline tools, the laptop's clock is the time of the conversion, so frames before the first GPS time in the file are stamped with that.
* The laptop's clock does not affect these timestamps once the first GPS time has arrived, but it is Grafana's "now": if it is behind GPS time, the newest data is not shown until it catches up. The receiver can set it from GPS time: see [gpstime/README.md](../gpstime/README.md).
* Timestamps are in UTC, in InfluxDB, the CSV (ISO 8601 ending `+00:00`) and Excel (where they are shown without a time zone). Only the output file names use the laptop's local time.

## Output files

* **Excel** (`xlsxEnabled`, in `session-logs/excel/`): sheet `Translated Messages`, one row per message: `Date`, `Time`, `Source`, `Item`, then pairs of field name and value, with the CRC result in column U. (If a file of the same name already exists, which only happens if the receiver is restarted within the same second, it is appended to after a three-row gap.) Saving rewrites the whole workbook, so it is saved at most every `xlsxSaveInterval` seconds (and straight away for the first row), plus once more when the receiver stops. Stop the receiver with Ctrl-C so the last rows are saved.
* **CSV** (`csvEnabled`, in `session-logs/csv/`): one row per message: `Timestamp` (ISO 8601), `Source`, `Item`, `Message Body` (`name=value` pairs in one quoted column), `CRC`.
* **BIN** (`binEnabled`, in `session-logs/BIN/`): the raw radio data, exactly the bytes received, `0x7E` markers included, with frames that fail their CRC or have an unknown CAN ID kept too (bytes split off the front of a damaged piece are written without a marker, as they had none). This is the same format as the SD card log and the LEGACY-ESC-CODE receiver's `BIN/` files, so it can be decoded later with [hex2csv.py or hex2influx.py](#offline-tools-sd-card-logs), or replayed through a virtual serial port (see [Testing without hardware](#testing-without-hardware-software-in-the-loop-sil)). Each frame is written as soon as its end of frame marker arrives (a frame split by an unescaped `0x7E` once all its pieces have arrived); bytes after the last marker when the receiver stops are an unfinished frame and are not written.

Note that `tools/hex2csv.py` (below) writes a **different** CSV layout.

## Offline tools (SD card logs)

The board writes every frame to its SD card as `YYMMDDNN.BIN`, in the same frame format as the radio link (see [../Telemetry/README.md](../Telemetry/README.md#sd-card)). The scripts in [../tools/](../tools/) decode those files after a session. They are ordinary Python scripts: run them with `python3 <path to script>` from any directory, with the virtual environment active. File names are relative to the directory you run them from. From the top of the repository:

```shell
# decode to CSV, no header row: time (dd/mm/YYYY HH:MM:SS.ffffff, UTC), item, source,
# name1, value1 ... name8, value8, CRC ok, millis (-1 if the CRC failed)
python3 tools/hex2csv.py -i 23071805.BIN -o 230718.csv -m a     # -m a = append (default), w = overwrite

# decode a recording of an older car with its DBC set (dbc_sets in config.yml); hex2influx.py has the same option
python3 tools/hex2csv.py -i 00000004.BIN -o wsc.csv --dbc-set shrody-WSC-2023

# import into InfluxDB, in batches of 5000 points (much faster than the live receiver)
python3 tools/hex2influx.py 23071805.BIN

# import every log file in a directory (e.g. the SD card) into InfluxDB
python3 tools/hex2influx.py /media/$USER/SDCARD -n     # -n: only list the files it would import
python3 tools/hex2influx.py /media/$USER/SDCARD

# an older car's logs, with its DBC set, into a database of their own
python3 tools/hex2influx.py ~/data/WSC-2023/Day1BINs -s shrody-WSC-2023 -d WSC2023
```

To look at one message from a decoded log, e.g. the battery's state of charge, [csv_filter.py](../tools/README.md#csv_filterpy) picks its rows out of the CSV, saves them and plots a field against time (it needs `pip install -r tools/requirements.txt`):

```shell
python3 tools/csv_filter.py 230718.csv -m PackParameters -f PackSoc
```

To find the frames the radio lost in a session, compare the SD card log with the receiver's BIN output using [compare_bins.py](../tools/README.md#compare_binspy):

```shell
python3 tools/compare_bins.py /media/$USER/SDCARD/26120607.BIN session-logs/BIN/telem-received-2026-12-06-150835.BIN
```

Add `-h` to any of these scripts to see all its options.

[hex2influx.py](../tools/hex2influx.py) uses the receiver's InfluxDB settings in [config.yml](config.yml) (database `DUSCiESC`). To import into a different database, e.g. to keep an old session apart from live data, add `-d <database>`. Unlike the live receiver, it skips frames it cannot decode (unrecognised CAN ID, DLC mismatch or decode error) instead of storing them as `ERROR/...` measurements. Like the receiver, it drops frames that fail the CRC.

Give `hex2influx.py` any number of log files and directories (`-i FILE` also still works). For a directory it imports the files in it in name order: by default the board's log files, named `YYMMDDNN.BIN` (in upper or lower case). To choose other files, give a regular expression that the whole file name must match with `-p`; for example, `-p "231018[0-9]{2}\.BIN"` picks only the files from 18 October 2023. `-d`, `-s` and `-p` apply to all of them. Each file is decoded as a session of its own (its own GPS time and millis), with the DBC set loaded once for all of them. Points are written as it goes, 50,000 at a time, so a large file does not have to fit in memory. If a file fails (e.g. InfluxDB is not running), the rest are still imported; at the end it reports how many files were imported and lists any that failed, with a non-zero exit status. (This replaces `batch_Read_Hex.py`, whose `-d` was the directory: give the directory as a path instead.)

## Testing without hardware (software in the loop, SIL)

**Unit tests.** From the top of the repository:

```shell
pip install -r Tests/requirements-test.txt
pytest
```

The tests replay the sample captures in [../Tests/data/](../Tests/data/) and compare the decoded output with the matching `.csv` files. They do not need InfluxDB.

* `NRT.BIN`: Ortus-T at iESC 2026 (qualifying, 18 September 2026): two sections of the recording, joined. The first (GPS with a position fix) is about 1 minute long; the second (out on track, with the motor controller, driver controls and current dial) is about 8 minutes long, with radio reception getting worse towards the end. Recorded with the LEGACY-ESC-CODE receiver, whose own decoded output was used to check this branch's decoding.
* `MPPT.BIN`: an earlier (July 2023) recording with MPPT status messages, which are not in the iESC 2026 recording.

**Live replay.** You can replay a capture through a virtual serial port. Note that this **writes to the live `DUSCiESC` database** unless you answer `false` to `InfluxDB logging` when the receiver starts. To check the replay in a file instead, answer `true` to `Excel logging`, `BIN logging` or `CSV logging` (the BIN log of a replay should match the capture, up to its last `0x7E`).

```shell
# terminal 1: create a one way virtual serial port, and then replay the sample capture through it at about the rate it was received over the radio (250 bytes/s, 2 kbit/s)

pv -L 250 Tests/data/NRT.BIN | socat - PTY,link=/tmp/ttyV0,raw,echo=0,wait-slave

# terminal 2: start the receiver and enter /tmp/ttyV0 at the Serial port prompt

python3 -m Receiver.LiveTelemetry

```

Stop the receiver with Ctrl-C when the output stops.

Start terminal 1 first, as it creates `/tmp/ttyV0`. With `wait-slave`, `socat` sends nothing until the receiver opens the port, so the start of the capture is not lost while you start terminal 2.

The `-L` rate is in bytes per second (multiply by 8 and divide by 1000 for kbit/s). The board has no fixed rate: it sends each CAN message as it arrives, so choose the rate for what you want to imitate:

| `pv -L` | kbit/s | Imitates |
|---|---|---|
| `250` | 2 | A radio capture such as `NRT.BIN` at roughly the rate it was received (about 1.8–3.6 kbit/s reached the receiver at iESC 2026) |
| `1800` | 14.4 | An SD card log at the rate the board writes it while driving (about 100 frames/s of about 17 bytes) |
| `11520` | 92.16 | The limit of the board's 115200 baud XBee serial link (10 bits per byte), as a stress test |

The replay rate does not change the stored data: timestamps come from the GPS time and the board's `millis` in each frame, not from when the bytes arrive.

## Adding a storage option

Subclass `StorerExtension` in [storer_extension.py](storer_extension.py), implementing `store_data` (called with each decoded message) and `close`. To keep the raw frames as well, also override `store_raw`, which is called with each frame exactly as received, before decoding (see `BinStorer`). Then enable it in `StorerWrapper.init_storer` in [telemetry_storer.py](telemetry_storer.py), behind a setting in [config.yml](config.yml) (also add it to `_SETTINGS` and the module values in [receiver_config.py](receiver_config.py)), following how `CSVStorer` is wired up.
