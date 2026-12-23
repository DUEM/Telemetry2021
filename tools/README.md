# Tools

Standalone Python scripts for working with the telemetry system outside the live receiver. Run them with `python3 tools/<script>.py` from the top of the repository (or `python3 <path to script>` from any directory), with the virtual environment active. File names you give them are relative to the directory you run them from. Every script except `dbc_to_markdown.py` prints its options with `-h`; `dbc_to_markdown.py` takes no options and always rewrites `dbc/SIGNALS.md`.

| Script | What it does | Documented in |
|---|---|---|
| [hex2csv.py](hex2csv.py) | Decodes an SD card log (`.BIN`) to a CSV file | [Receiver/README.md](../Receiver/README.md#offline-tools-sd-card-logs) |
| [hex2influx.py](hex2influx.py) | Decodes SD card logs into InfluxDB: files, or every log in a directory | [Receiver/README.md](../Receiver/README.md#offline-tools-sd-card-logs) |
| [dbc_to_markdown.py](dbc_to_markdown.py) | Regenerates [dbc/SIGNALS.md](../dbc/SIGNALS.md) from the default DBC set | [dbc/README.md](../dbc/README.md#how-the-documentation-is-kept-up-to-date) |
| [check_xbee_settings.py](check_xbee_settings.py) | Reads and reports all the settings of an XBee radio | [below](#check_xbee_settingspy) |
| [compare_bins.py](compare_bins.py) | Compares the car's SD card log with the receiver's BIN output, to find the frames the radio lost | [below](#compare_binspy) |
| [csv_filter.py](csv_filter.py) | Filters `hex2csv.py` CSV files down to one message, saves those rows, and plots one of its fields against time (by Ben Jennery) | [below](#csv_filterpy) |
| [track_video.py](track_video.py) | Makes a sped-up video of the car on a satellite map from the SD card's GPS logs, with its speed, distance, driver and (optionally) lap times and plots of signals from the receiver's CSV | [below](#track_videopy) |

The [xbee-settings/](xbee-settings/README.md) folder is a log of the telemetry XBees' settings: readouts, what was changed and why, results, and how to undo it.

## Requirements

* `hex2csv.py`, `hex2influx.py`, `dbc_to_markdown.py` and `compare_bins.py` use the receiver's packages: `pip install -r Receiver/requirements.txt` (see [Receiver/README.md](../Receiver/README.md)).
* `check_xbee_settings.py` only needs pyserial, which is in the receiver's requirements too. To use it on its own: `pip install -r tools/requirements.txt`.
* `csv_filter.py` needs polars and matplotlib, which are not receiver packages: `pip install -r tools/requirements.txt` (or `pip install polars matplotlib`).
* `track_video.py` needs Pillow and matplotlib (`pip install -r tools/requirements.txt`, or `pip install pillow matplotlib`), and ffmpeg (`sudo apt install ffmpeg`).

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

A quick way to look at one message from a session without InfluxDB or Grafana. It reads CSV files written by [hex2csv.py](../Receiver/README.md#offline-tools-sd-card-logs), keeps only the rows of one message (e.g. `PackParameters`), writes them to a new CSV in the same layout, and plots one of the message's fields against time. The plotted line is broken wherever readings are more than 2 s apart, so lost data shows as a gap rather than a straight line. Written by Ben Jennery.

```shell
python3 tools/csv_filter.py                                        # asks for everything
python3 tools/csv_filter.py 230718.csv -m PackParameters -f PackSoc
python3 tools/csv_filter.py csv-logs/ -m Velocity -f VehicleVelocity -o velocity.csv
python3 tools/csv_filter.py 230718.csv -c 3 -m Orion --no-plot      # every message from one device
```

| Option | Meaning |
|---|---|
| `PATH` | A CSV file, or a folder: every `.csv` file in it is read, and they are treated as one log. If not given, it asks (the default is `Tests/data`, the test captures) |
| `-c`, `--column N` | The column to filter on, counting from 1: 2 = message name (the default), 3 = the device that sent it (e.g. `Orion`, `Tritium`) |
| `-m`, `--message` | The value to keep in that column, e.g. `PackParameters`. If not given, it shows the first rows, asks for the column, then lists every value with its number of rows and asks which to keep |
| `-f`, `--field` | The field to plot, e.g. `PackSoc`. If not given, it lists the message's fields and asks |
| `-o`, `--output` | The CSV file for the chosen rows (default `<message>.csv` in the current directory). Asked for if neither `-o` nor `-m` is given |
| `--no-plot` | Write the filtered CSV only |

Only numeric values are plotted: text values, such as the hex `Data` of a `CRCFail` row, are skipped. Times are as `hex2csv.py` wrote them, in UTC.

It only reads the CSV layout of `hex2csv.py` (no header row; time, item, source, then name/value pairs, CRC result and `millis`). The live receiver's CSV output (`session-logs/csv/`, with a `Timestamp,Source,Item,Message Body,CRC` header) has a different layout, and the tool stops with a message if it is given one: decode the session's BIN file with `hex2csv.py` and use that CSV instead. All the files read together must have the same number of columns, as `hex2csv.py` always writes.

## track_video.py

Makes a sped-up video of a run from the car's own GPS log: the car on a satellite map, a trail of its last 100 GPS points, and an inset with its GPS speed, the distance it has driven and the driver. For a run on a circuit it can also time laps, plot signals from the receiver's CSV beside the map, and show day and night. Apart from the plots, it needs no receiver data: the telemetry board writes the GPS receiver's NMEA sentences to the SD card as `YYMMDDNN.GPS` (with `gps_nmea_log 1` in the card's `config.txt`), one file per run of the board, and the tool reads the `RMC` sentences in them.

```shell
python3 tools/track_video.py /media/$USER/SDCARD -o run.mp4                    # every .GPS file on the card
python3 tools/track_video.py 26121603.GPS -o run.mp4 --utc-offset 1 --map none
python3 tools/track_video.py from_car/ -o test.mp4 --laps \
    --flags session-logs/csv/telem-received-2026-12-16-105218.csv \
    --title "Peri - test track, 16 December 2026"
python3 tools/track_video.py from_car/ -o test.mp4 --laps --preview 12:50:00 14:44:10   # check a few frames first
python3 tools/track_video.py from_car/ --laps --prefetch-only                           # only download the map imagery
python3 tools/hex2csv.py -i from_car/26121603.BIN -o run.csv -m w                         # then plots from the same run
python3 tools/track_video.py from_car/ -o test.mp4 --laps --plot-csv run.csv \
    --plot "Velocity.VehicleVelocity*3.6=Vehicle speed (km/h)" \
    --plot "PackParameters.PackSoc=Pack SOC (%)" --plot "PackParameters.PackCurrent=Pack current (A)"
python3 tools/track_video.py day2/ -o day2.mp4 --follow 1.5 --plot-window 60 \
    --distance-before 537.8 --plot-csv day2.csv \
    --plot "Velocity.VehicleVelocity*3.6=Vehicle speed (km/h)"                       # a road route: map follows the car
```

| Option | Meaning |
|---|---|
| `GPS` | `.GPS` files, or folders of them (every `.GPS` file in the folder). The fixes from all of them are put in time order, so the files of one day can be given together |
| `-o`, `--output` | The video to write (`.mp4`). `--preview` names its PNG files after it (`run-125000.png`) |
| `--title` | Text across the top of the video |
| `--flags CSV` | The receiver's CSV output (`session-logs/csv/`) for the session, for the driver (see below). Repeat for more files |
| `--driver TIME=XX` | Driver `XX` from `TIME` (`HH:MM` or `HH:MM:SS`, local time on the first day). Repeat for each change. Adds to, or corrects, the drivers from `--flags` |
| `--laps` | Time laps across a lap line where the car first joins the circuit (see below) |
| `--lap-line LAT,LON,HEADING` | Time laps across this line instead: its centre, and the direction of travel in degrees (0 = north, 90 = east). The line is 60 m wide |
| `--start`, `--end` | Only the part of the run between these local times (first day) |
| `--utc-offset HOURS` | Show local time: UTC + `HOURS` (default 0, UTC). The board's GPS time is always UTC |
| `--speedup` | Playback speed while the car moves (default 30) |
| `--idle-speedup` | Playback speed while it is stopped or switched off (default 600) |
| `--tail` | GPS points in the trail (default 100) |
| `--size`, `--fps` | Video size (default `1920x1080`) and frame rate (default 30) |
| `--map` | `satellite` (default) or `none`: a plain background, for no internet connection |
| `--tile-cache` | Where the downloaded map imagery is kept (default `~/.cache/telemetry-track-video`) |
| `--preview HH:MM:SS ...` | Only write PNG frames at these local times, to check the layout before the full render |
| `--prefetch-only` | Only download into `--tile-cache` what the video (or the `--preview` frames) needs: the map imagery and, with `--solcast`, Solcast's irradiance. Nothing is drawn, so `-o` is not needed and `--plot-csv` is not read. Give the other options as for the video (`--follow`, `--size`, `--start`, `--end`, `--plot`, `--solcast-*`), since they decide what is needed; making the video afterwards then downloads nothing. If Solcast's daily limit stops it, what was fetched is kept, and running it again the next day carries on |
| `--plot [MESSAGE.]SIGNAL[*FACTOR][=LABEL]` | Plot this signal from `--plot-csv` down the left of the frame (see below): e.g. `Velocity.VehicleVelocity*3.6=Vehicle speed (km/h)`. `MESSAGE` and the signal are as in the DBC files ([dbc/SIGNALS.md](../dbc/SIGNALS.md)); leave out `MESSAGE.` if the signal name is in only one message. `FACTOR` scales it (default 1), `LABEL` is its title (default the signal name). Repeat for more plots, top first |
| `--dusk HH:MM[:SS]`, `--dawn HH:MM[:SS]` | Night from `--dusk` to `--dawn` (local times, given together): the map is dimmed at night and a moon shows, with a sun by day (see below). E.g. the end and start of civil twilight for the place and date, from a sunrise/sunset table |
| `--plot-csv CSV` | The receiver's CSV with the `--plot` signals: the live receiver's (`session-logs/csv/`) or `hex2csv.py`'s for an SD card BIN. Repeat for more files |
| `--follow KM` | Zoom in to about `KM` km across the map, and move the map with the car, kept in its middle (see below) |
| `--plot-window MINUTES` | The plots show `MINUTES` around the frame's time and scroll with it (default: the whole run at once) |
| `--distance-before KM` | Distance driven before these GPS files, e.g. on the earlier days of an event: the distance shown is the total, with these files' own in brackets |
| `--solcast [LAT,LON]` | Plot the solar irradiance on the car's array (GTI, W/m²) from [Solcast](https://solcast.com)'s historic data, at `LAT,LON` (default: the middle of the route), as the last plot (see below) |
| `--solcast-every KM` | With `--solcast`, take the irradiance where the car was instead of at one place: the route is cut into stretches of about `KM` driven, one Solcast request each (see below) |
| `--solcast-split N` | With `--solcast-every`, N places per stretch instead of one (N = 2, 4, 8 ...), so the irradiance is every `KM`/N km; the answers already kept for N/2 are used again, so only the new places are asked for (see below) |
| `--solcast-tilt DEGREES`, `--solcast-azimuth DEGREES` | The array's tilt from flat (default 0: flat, so GTI is the irradiance on the ground) and the way it faces, as Solcast defines azimuth (no effect when flat) |

**Map.** The map is fitted to the whole run, so the same command works for a test track or a road route. The satellite imagery is [Esri World Imagery](https://www.arcgis.com/home/item.html?id=10df2279f9684e4a9f6a7f08febac2a9) (allows non-commercial use with attribution), downloaded once and cached, and credited in the corner of the video. OpenStreetMap's own tile servers refuse downloads like this, so they are not used.

**Following the car.** For a long road route the whole-run map is too small to see the road. With `--follow KM` the map is zoomed in instead: the zoom is the map zoom level that shows closest to `KM` km across the map (between the panels), at the imagery's own resolution, so it can be up to 1.4 times more or less than asked (`--follow 1.5` shows 1.6 to 1.9 km at latitudes from 35° to 12°). The car stays in the middle and the map moves under it. Every tile the video needs is downloaded before the frames are drawn, four at a time: about 1,200 tiles (about 20 MB) per 100 km of road at `--follow 1.5`.

**Playback.** Time runs at `--speedup` while the car is moving (over 2 km/h) and at `--idle-speedup` while it is stopped or the board is off, so breaks pass in a few seconds. The top right shows the time, the playback speed and whether the car is driving, stopped or off. The car is red, with an arrow for its direction, and grey when there has been no GPS fix for 5 s (board off). The distance only counts moves between fixes less than 5 s apart, while the car is moving, so GPS jitter while parked adds nothing.

**Drivers.** The driver comes from the laptop's flags in the receiver's CSV output: each `Driver change` flag whose label is one short word is taken as the new driver's initials (e.g. `SR`), and a flag of any type whose label contains `driver XX` with `XX` in capitals counts too (e.g. `driver PD out`). The drivers found are listed when the tool starts: add any that were missed, or correct them, with `--driver`. Without `--flags` or `--driver` the driver is not shown. The flags' times are read as UTC, as the receiver writes them (`+00:00`), whatever the computer's timezone; the GPS times are UTC too, so the two always line up.

**Laps.** Lap times are only shown with `--laps` or `--lap-line`. With `--laps`, the lap line is put where the car first joins the circuit, the line facing the way the laps go there. The circuit is found from the GPS: it is the part of the map (10 m squares) driven through at 30 km/h or more at least 3 times, which leaves out paddocks, pit lanes and access roads, as they are driven slower. If nothing is driven that often there is no circuit, and the tool asks for `--lap-line`. A lap runs from one crossing of the line in the direction of travel to the next. The laps are listed when the tool starts. A lap is marked `*` if it includes more than 10 s stopped, a GPS gap of 5 s or more, or a length more than 10% from the median lap (a detour, e.g. to the paddock): these laps are shown but never count as the best lap.

**Plots.** With `--plot`, each signal is plotted against time, one plot under another, in a panel down the left of the frame (30% of its width); the time axis is the video's (local time, `--start` to `--end`, else the whole run) and a dot on each line marks its value at the frame's time. The speed, distance and lap panel moves to the right, under the clock, with the lap list at the bottom right, and the map is fitted between them. A line is not joined across a gap of more than 5 s (or 10 times the signal's usual interval), e.g. while a device was off, and the dot is hidden there. A long run is drawn from the lowest and highest value in each slice of time a pixel or so wide, so a noisy signal draws as its full band. With `--plot-window MINUTES`, the time axis is that long and scrolls: the frame's time is in the middle, except in the first and last half window, where the dot moves from the left edge to the middle, and from the middle to the right edge. The CSV's times are UTC, as the receiver and `hex2csv.py` write them; reading a whole day's `hex2csv.py` output (about 11 million rows) takes a few minutes.

**Day and night.** With `--dusk` and `--dawn`, a 24-hour race (or any run into the night) shows when it was dark: from `--dusk` to `--dawn` the satellite map is dimmed to about half its brightness, and tinted blue, but not blacked out, so the circuit can still be seen. The change fades over 30 minutes centred on each time. A small panel shows a sun by day and a moon with stars at night, switching at `--dusk` and `--dawn` exactly: next to the plots with `--plot`, else under the clock. The same times are used every day of the run; they change by about 2 minutes a day, so for runs of a day or two one pair is enough. The panels, trail and car are not dimmed.

**Solar irradiance.** With `--solcast`, the irradiance on the array (GTI, global tilted irradiance, in W/m²) is added as the last plot (with or without other `--plot` plots), with a dot at the frame's time. It comes from Solcast's historic estimates, made from weather satellite images: one value every 5 minutes, each the mean over the 5 minutes to its time. Historic data is available from 2007 up to 7 days ago, for one place per request. By default the irradiance is for the middle of the route (or `LAT,LON`): right for a circuit, but a day on the road can cover 500 km. With `--solcast-every KM` it follows the car instead: the route is cut into round(distance ÷ `KM`) equal stretches of driving, each 5-minute value is Solcast's for the middle of the stretch the car was in half way through those 5 minutes, and each stretch is one request, for the time the car was in it. Each request counts against the account's limit, so choose `KM` from the distance: for example the six days of WSC 2023 (3,037 km) at `--solcast-every 60` are 50 requests. For a finer irradiance later, add `--solcast-split N` (2, 4, 8 ...) with the same `KM`: the places are then every `KM`/N from the first stretch's middle to the last's, nearest to the car each 5 minutes, and they include the places for N/2, whose kept answers serve for the shorter time each is now used for. So `--solcast-every 60 --solcast-split 2` (every 30 km) needs only the ends between the stretches: 44 more requests for WSC 2023. A kept answer for a longer time at the same place is used for any shorter request. If Solcast says there have been too many requests, it waits and tries again (up to 4 times), and a run that is stopped carries on from the requests already kept. The request needs a Solcast API key with historic data for any location: `track_video.py` reads `SOLCAST_API_KEY` from the environment or from `tools/.env`, and if there is none it asks for the key and saves it in `tools/.env` (readable only by you, and ignored by git: do not commit or share it). Solcast's answer is kept with the map imagery in `--tile-cache`, so making the video again, or previews, does not ask again. The credit in the corner then also names Solcast.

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

Values are shown as the XBee sends them (hexadecimal), with their meaning in brackets where the tool knows it. XBee families (802.15.4, Zigbee, DigiMesh, 900 MHz, 868 MHz) support different settings; the ones a module does not have are listed as `not supported`. Some settings mean different things on different families: look them up in the module's Digi user guide, using the firmware version (`VR`) and device type (`DD`) to find the right one. For example, the RF data rate `BR` on an XBee-PRO 900HP is 0 = 10 kbit/s and 1 = 200 kbit/s, while the XBee XR 868 user guide gives 0 = 10 kbit/s and 1 = 80 kbit/s (our 868 MHz radios' exact model is not confirmed; see [xbee-settings/README.md](xbee-settings/README.md#what-the-radio-can-carry)).

The "Worth checking" list flags settings that do not match what the telemetry link needs: transparent mode (`AP` = 0), 115200 baud (`BD`), no sleep (`SM` = 0), and CTS flow control (`D7`). Without flow control, if the board sends faster than the radio can transmit, the XBee's buffer overflows and frames are lost without the board knowing. To check whether the radio is losing frames, compare a session's SD card log with the receiver's BIN output using [compare_bins.py](#compare_binspy).

**Before running it:**

* Nothing else may have the port open: stop `LiveTelemetry.py`, and close XCTU, the Arduino serial monitor and any other serial program.
* The XBee should be in transparent mode (`AP` = 0), as the telemetry radios are. A radio in API mode may not answer `+++`; read it with XCTU instead.
* The receiver's XBee can be read while the car is transmitting: radio data arriving at the same time is ignored. Reading it takes a few seconds, because the XBee needs about 1 s of silence before and after `+++`.
* To read the car's XBee, take it off the telemetry board and connect it to the laptop with an XBee USB adapter.

**If it says "No XBee answered":** check the port (`ls /dev/ttyUSB*`), try `--scan` in case the baud rate is not 115200, and check the XBee is in transparent mode. If it stops part way with "no reply", run it again: the XBee left command mode, which it does by itself after its command mode timeout (`CT`, 10 s by default) without a command.
