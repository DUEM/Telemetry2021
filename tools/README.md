# Tools

Standalone Python scripts for working with the telemetry system outside the live receiver. Run them with `python3 tools/<script>.py` from the top of the repository (or `python3 <path to script>` from any directory), with the virtual environment active. File names you give them are relative to the directory you run them from. Every script except `dbc_to_markdown.py` prints its options with `-h`; `dbc_to_markdown.py` takes no options and always rewrites `dbc/SIGNALS.md`.

| Script | What it does | Documented in |
|---|---|---|
| [hex2csv.py](hex2csv.py) | Decodes an SD card log (`.BIN`) to a CSV file | [Receiver/README.md](../Receiver/README.md#offline-tools-sd-card-logs) |
| [hex2influx.py](hex2influx.py) | Decodes an SD card log into InfluxDB | [Receiver/README.md](../Receiver/README.md#offline-tools-sd-card-logs) |
| [batch_Read_Hex.py](batch_Read_Hex.py) | Runs `hex2influx.py` on every SD card log in a directory | [Receiver/README.md](../Receiver/README.md#offline-tools-sd-card-logs) |
| [dbc_to_markdown.py](dbc_to_markdown.py) | Regenerates [dbc/SIGNALS.md](../dbc/SIGNALS.md) from the DBC files | [dbc/README.md](../dbc/README.md#how-the-documentation-is-kept-up-to-date) |
| [check_xbee_settings.py](check_xbee_settings.py) | Reads and reports all the settings of an XBee radio | [below](#check_xbee_settingspy) |
| [compare_bins.py](compare_bins.py) | Compares the car's SD card log with the receiver's BIN output, to find the frames the radio lost | [below](#compare_binspy) |
| [csv_filter.py](csv_filter.py) | Picks one field of one message out of `hex2csv.py` CSV files, for a chosen time range, saves it with its times, and plots it (by Ben Jennery) | [below](#csv_filterpy) |

The [xbee-settings/](xbee-settings/README.md) folder is a log of the telemetry XBees' settings: readouts, what was changed and why, results, and how to undo it.

## Requirements

* `hex2csv.py`, `hex2influx.py`, `batch_Read_Hex.py`, `dbc_to_markdown.py` and `compare_bins.py` use the receiver's packages: `pip install -r Receiver/requirements.txt` (see [Receiver/README.md](../Receiver/README.md)).
* `check_xbee_settings.py` only needs pyserial, which is in the receiver's requirements too. To use it on its own: `pip install -r tools/requirements.txt`.
* `csv_filter.py` needs polars and matplotlib, which are not receiver packages: `pip install -r tools/requirements.txt` (or `pip install polars matplotlib`).

## compare_bins.py

Compares the car's SD card log with the receiver's BIN output for the same session, frame by frame, to show exactly which frames the radio lost. The telemetry board writes every frame to its SD card (`YYMMDDNN.BIN`) and sends the same bytes over the radio; with `binEnabled: true` in [Receiver/config.yml](../Receiver/config.yml), the receiver saves what it gets in `session-logs/BIN/<sessionLogName>-YYYY-MM-DD-HHMMSS.BIN`. The frames carry no sequence number, so comparing the two files is the only way to count radio losses exactly.

```shell
python3 tools/compare_bins.py CAR_BIN RADIO_BIN
python3 tools/compare_bins.py /media/$USER/SDCARD/26120607.BIN session-logs/BIN/telem-received-2026-12-06-150835.BIN
python3 tools/compare_bins.py CAR_BIN RADIO_BIN --gaps         # also estimate frames lost on the car itself
```

| Option | Meaning |
|---|---|
| `CAR_BIN` | The SD card log from the car (`YYMMDDNN.BIN`). The file with the session's frames is the one whose `NN` matches "Loaded Config" in the session's status messages: `100 + NN` (e.g. 107 for `…07.BIN`) |
| `RADIO_BIN` | The receiver's BIN output for the same session |
| `--gaps` | Also estimate the frames lost on the car before they were logged (see below) |
| `--clusters N` | List at most `N` clusters of missing frames (default 15) |

**How frames are matched.** A frame is identified by its content: the board's `millis` timestamp, CAN ID and data. Only complete frames (right length, CRC correct) are compared; the rest are counted as "bad pieces". The receiver usually runs for only part of the car's session, so frames are compared only between the first and last frame the receiver got, by the car's `millis`. Car frames before and after that window were sent while the receiver was not running: they are reported, but not as radio losses. If the board restarted during a log (its `millis` went back by more than 1 s), each log is split into one part per run of the board, and each part of the radio log is compared with the part of the car log it shares most frames with.

Example (from a session in December 2026):

```text
Car SD log  00000000.BIN: 70861 good frames, 0 bad pieces, millis 0.8 s .. 1160.2 s
Radio log   production-2026-12-06-2026-12-06-113629.BIN: 45984 good frames, 1 bad pieces, millis 310.1 s .. 1060.7 s
Exact duplicate frames: car 0, radio 0

While the receiver was running: car millis 310.1 s .. 1060.7 s (750.6 s)
  car frames sent:       45984
  received by radio:     45984
  MISSING from radio:    0 (0.00%)
  radio-only frames:     0
  same order as the car: yes
  car frames sent before the receiver started: 18777, after it stopped: 6100 (not radio losses)

Radio loss overall: 0 of 45984 frames (0.00%)
```

**Reading the report:**

* **Bad pieces** are bytes that do not make a complete frame. One at the start of the radio log is normal: the receiver started in the middle of a frame. More in the radio log are frames damaged on the radio link; any in the car log mean the SD card log itself is damaged.
* **MISSING from radio** are frames the car sent while the receiver was running that it never got. They are listed by CAN ID and grouped into clusters (missing frames 200 ms or less apart are one cluster), with their time in the car's `millis`. Many short clusters point at the radio link; one long cluster is a dropout, e.g. out of range or the receiver's USB disconnected.
* **Radio-only frames** are received frames that are not in the car log. There should be none: if there are, the two files are probably not from the same session, or a damaged frame passed the CRC check by chance.
* **Same order as the car** is `no` if any frame is missing or extra, or if the receiver got frames in a different order (which the radio link should never do).
* **Exact duplicate frames** should be 0 in both logs: duplicates in the radio log only mean the radio sent a frame twice.

**`--gaps`: frames lost on the car.** A frame the board never read from the CAN bus is in neither log, so the comparison above cannot see it. With `--gaps`, the tool estimates those losses from the car log alone: for each CAN ID with at least 20 frames, the usual interval is the median gap between its frames, and a gap of about *n* intervals counts as *n* − 1 missing frames. It lists the IDs with missing frames and the total, then adds up the board's own counts from its status messages (0x111, see [Telemetry/README.md](../Telemetry/README.md#system-status-message-can-id-0x111)): CAN Overflows (frames the CAN controller dropped, at least one per count), Radio Drops (frames left out of the radio stream because its send queue was full) and the longest loop. Firmware from before December 2026 always reports 0 for those. The gap estimate is only a guide: an ID that is sent only some of the time shows gaps that are not losses (e.g. the GPS messages, which wait for the GPS, and the slower WaveSculptor messages), and if most of an ID's frames were lost, its usual interval looks longer than it is and the loss is underestimated.

**If it says "Cannot read":** check the paths. File names are relative to the directory you run it from; the SD card is usually under `/run/media/$USER/` or `/media/$USER/`.

## csv_filter.py

A quick way to look at one message from a session without InfluxDB or Grafana. It reads CSV files written by [hex2csv.py](../Receiver/README.md#offline-tools-sd-card-logs), cuts them down to a time range if you want one, and picks out one field (e.g. `PackSoc`) of one message (e.g. `PackParameters`). It writes a new CSV with two columns, `Time` and the field, and plots it. The plotted line is broken wherever readings are more than 2 s apart, so lost data shows as a gap rather than a straight line. Written by Ben Jennery.

```shell
python3 tools/csv_filter.py                                        # asks for everything
python3 tools/csv_filter.py 230718.csv -m PackParameters -f PackSoc
python3 tools/csv_filter.py csv-logs/ -m Velocity -f VehicleVelocity -o velocity.csv
python3 tools/csv_filter.py 230718.csv -c 3 -m Orion --no-plot      # every message from one device
python3 tools/csv_filter.py csv-logs/ -m Velocity --start 3pm --end 4pm
python3 tools/csv_filter.py csv-logs/ -m Velocity --start 1 --end 2    # from flag 1 to flag 2
```

| Option | Meaning |
|---|---|
| `PATH` | A CSV file, or a folder: every `.csv` file in it is read, and they are treated as one log. If not given, it asks (the default is `Tests/data`, the test captures) |
| `-c`, `--column N` | The column to filter on, counting from 1: 2 = message name (the default), 3 = the device that sent it (e.g. `Orion`, `Tritium`) |
| `-m`, `--message` | The value to keep in that column, e.g. `PackParameters`. If not given, it shows the first rows, asks for the column, then lists every value with its number of rows and asks which to keep |
| `--start`, `--end` | Keep only the rows between these two points. Each can be a time (`15:00`, `15:00:30`, `3pm`, `3:30pm`), a date and time (`"06/12/2026 15:00"`) or a flag number, in any mix. With only one of them, the range runs from the start, or to the end, of that day. Asked for if `--start`, `--end` and `-m` are all missing (press Enter at both to keep the whole log) |
| `-f`, `--field` | The field to save and plot, e.g. `PackSoc`. If not given, it lists the message's fields and asks; press Enter to save the message's whole rows instead, in the input's layout, with no plot. Not asked for with both `-m` and `--no-plot`: whole rows are saved |
| `-o`, `--output` | The CSV file to write (default `<message>_<field>.csv`, or `<message>.csv` for whole rows, in the current directory). Asked for if neither `-o` nor `-m` is given |
| `--no-plot` | Write the CSV only |

Only numeric values are plotted: text values, such as the hex `Data` of a `CRCFail` row, are skipped. Times are as `hex2csv.py` wrote them, in UTC: in British Summer Time, take an hour off the clock time.

**Flags.** The numbered list shows the date and time of every flag: a change of `Flag` in the board's `SystemStatusMessages` (the marker input on pin 22). Changes within 10 s of a flag count as part of it, so a press and its release are one flag (`FLAG_SECONDS` in the script). `Flag` also changes each time the board starts; those are listed too, marked "board start-up".

**Times without a date** are taken to be on the day of the start point, or otherwise the day most of the rows have. For a folder covering several days, use flag numbers or give the date as well.

**Times from before the GPS fix.** `hex2csv.py` can only guess these (1970, or the day the file was decoded). This tool works out the real times from the first GPS time and the board's `millis`, and uses them in the CSV it writes. If the GPS never got the time, it says so and leaves the dates as they are.

It only reads the CSV layout of `hex2csv.py` (no header row; time, item, source, then name/value pairs, CRC result and `millis`). The live receiver's CSV output (`session-logs/csv/`, with a `Timestamp,Source,Item,Message Body,CRC` header) has a different layout, and the tool stops with a message if it is given one: decode the session's BIN file with `hex2csv.py` and use that CSV instead. All the files read together must have the same number of columns, as `hex2csv.py` always writes.

## check_xbee_settings.py

Connects to an XBee radio on a serial port and lists its settings: firmware and serial number, network (channel, network ID, addresses), RF (power level, data rate, retries, signal strength), serial interface (baud rate, flow control, API mode), sleep and diagnostics (supply voltage, temperature). It also points out any setting that does not suit the telemetry link.

It **only reads** settings. It puts the XBee into AT command mode (`+++`), asks for each setting (e.g. `ATBD`), and leaves command mode (`ATCN`). It never changes or saves a setting, so it is safe to run on a working radio. To change settings, use Digi's XCTU program.

```shell
python3 tools/check_xbee_settings.py                       # the XBee on /dev/ttyUSB0 at 115200 baud
python3 tools/check_xbee_settings.py -p /dev/ttyUSB1       # a different port
python3 tools/check_xbee_settings.py --scan                # also try the other standard baud rates
python3 tools/check_xbee_settings.py --json > xbee.json    # save the settings, e.g. to compare two radios
```

| Option | Meaning |
|---|---|
| `-p`, `--port` | Serial port (default `/dev/ttyUSB0`; on Windows e.g. `COM8`) |
| `-b`, `--baud` | Baud rate (default 115200, as used by the telemetry board and the receiver) |
| `--scan` | If the XBee does not answer at `--baud`, try 9600, 57600 and the other standard rates. Useful for a radio straight from the box (factory setting 9600) |
| `--json` | Print the settings as JSON instead of a table |

Example (shortened):

```text
XBee on /dev/ttyUSB0 at 115200 baud

Identity
  VR  Firmware version                                           10EF
  HV  Hardware version                                           not supported
  SH  Serial number, high 32 bits                                13A200
  SL  Serial number, low 32 bits                                 41B2C3D4
  ...
Serial interface
  BD  Serial baud rate                                           7  (115200 baud)
  AP  API mode                                                   0  (transparent)
  D7  DIO7 / CTS flow control                                    0  (disabled)
  ...
Worth checking
  * D7 is not CTS flow control: if data arrives faster than the radio can send it, the XBee's buffer overflows and data is lost without the board knowing (the telemetry board does not use flow control either).
```

Values are shown as the XBee sends them (hexadecimal), with their meaning in brackets where the tool knows it. XBee families (802.15.4, Zigbee, DigiMesh, 900 MHz, 868 MHz) support different settings; the ones a module does not have are listed as `not supported`. Some settings mean different things on different families: look them up in the module's Digi user guide, using the firmware version (`VR`) and device type (`DD`) to find the right one. For example, the RF data rate `BR` on an XBee-PRO 900HP is 0 = 10 kbps and 1 = 200 kbps.

The "Worth checking" list flags settings that do not match what the telemetry link needs: transparent mode (`AP` = 0), 115200 baud (`BD`), no sleep (`SM` = 0), and CTS flow control (`D7`). Without flow control, if the board sends faster than the radio can transmit, the XBee's buffer overflows and frames are lost without the board knowing. To check whether the radio is losing frames, compare a session's SD card log with the receiver's BIN output using [compare_bins.py](#compare_binspy).

**Before running it:**

* Nothing else may have the port open: stop `LiveTelemetry.py`, and close XCTU, the Arduino serial monitor and any other serial program.
* The XBee should be in transparent mode (`AP` = 0), as the telemetry radios are. A radio in API mode may not answer `+++`; read it with XCTU instead.
* The receiver's XBee can be read while the car is transmitting: radio data arriving at the same time is ignored. Reading it takes a few seconds, because the XBee needs about 1 s of silence before and after `+++`.
* To read the car's XBee, take it off the telemetry board and connect it to the laptop with an XBee USB adapter.

**If it says "No XBee answered":** check the port (`ls /dev/ttyUSB*`), try `--scan` in case the baud rate is not 115200, and check the XBee is in transparent mode. If it stops part way with "no reply", run it again: the XBee left command mode, which it does by itself after its command mode timeout (`CT`, 10 s by default) without a command.
