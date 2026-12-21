# CAN database (DBC) files

The receiver decodes the vehicle's CAN messages using one set of `.dbc` files from this directory: the default set, [peri-WSC-2027](peri-WSC-2027/), unless another is asked for (see [DBC sets](#dbc-sets)). The DBC files are the single place where the meaning of every message and signal is written down. Unless it says otherwise, this README describes the default set.

**Looking for what a value means, or what to query in Grafana? See the generated [CAN signal reference (SIGNALS.md)](SIGNALS.md).**

| File | Device(s) |
|---|---|
| [telemetry.dbc](peri-WSC-2027/telemetry.dbc) | The DUSC telemetry board itself: GPS and board status |
| [orion.dbc](peri-WSC-2027/orion.dbc) | Orion BMS (battery management system) |
| [orion-thermister-expansion.dbc](peri-WSC-2027/orion-thermister-expansion.dbc) | Orion thermistor expansion module: 40 extra battery temperatures (see [below](#orion-thermistor-expansion-module)) |
| [MPPT.dbc](peri-WSC-2027/MPPT.dbc) | The two MPPTs (solar charge controllers), and the telemetry board's requests to them |
| [wavesculptor_22.dbc](peri-WSC-2027/wavesculptor_22.dbc) | Tritium WaveSculptor motor controller and the driver controls |

## DBC sets

The equipment on the car, and so its CAN messages, changes from one event to the next. Each set holds the files that decode the recordings of one car at one event, so the current code can decode old recordings too.

| Set | For |
|---|---|
| [peri-WSC-2027](peri-WSC-2027/) | **The default.** The current car |
| [ortus-ESC-2026](ortus-ESC-2026/) | Ortus-T at iESC 2026, August and September 2026, including [Tests/data/NRT.BIN](../Tests/data/NRT.BIN) (see [below](#the-iesc-2026-set-ortus-esc-2026)) |
| [shrody-WSC-2023](shrody-WSC-2023/) | World Solar Challenge, October 2023 (see [below](#the-wsc-2023-set-shrody-wsc-2023)) |

**Names** are CAR-EVENT-DATE, where CAR is the car's nickname in lower case (e.g. ortus, shrody, peri), and the folder has the same name as the set (capitals matter on Linux). The date is the year if one set covers the whole event, or YYYY-MM-DD if the definitions changed on a particular day: the first day the set is right for.

**Choosing a set.** The sets are listed in `dbc_sets` in [Receiver/config.yml](../Receiver/config.yml), and `dbc_default_set` names the one used when a run does not ask for another. To ask for another, for that run only:

```shell
./RunTelem.sh --dbc-set shrody-WSC-2023
python3 tools/hex2csv.py -i 00000004.BIN -o wsc.csv --dbc-set shrody-WSC-2023
```

`hex2influx.py` has the same option, for files or whole directories. Units and names can differ between sets, so keep each car's data in its own InfluxDB database.

**Adding a set:** make a folder here with its files, and list them in `dbc_sets`. **Changing the default:** set `dbc_default_set`, regenerate SIGNALS.md and update `MAX_TODOS` (see [below](#changing-or-adding-a-message-or-signal)).

## CAN in a few paragraphs

The devices in the car (battery management system, motor controller, solar charge controllers, telemetry board) are connected by a two-wire network called the **CAN bus**. Each device broadcasts short **messages** onto the bus, and any device can listen.

Each message has:

* a **CAN ID**, a number that says which message it is (e.g. `0x700` is the BMS's battery pack summary). Lower IDs win if two devices send at the same time.
* up to **8 bytes of data**. The number of bytes is the message's **length** (or DLC).

The data bytes hold several **signals**, which are the actual values (e.g. pack voltage, state of charge). A signal can be a single bit (an on/off flag), a few bits, or several bytes.

To save space, devices usually send whole numbers, not decimals. The **scaling** turns this raw number into a real value: *value = raw × scale + offset*. For example, the MPPTs send their input voltage in steps of 0.15049 V, so a raw value of 586 means 586 × 0.15049 = 88.19 V. Some devices (the motor controller, the GPS) send decimal (floating point) numbers directly, which need no scaling.

A **DBC file** is the standard text file that lists, for every message: its CAN ID, name and sender, and for every signal: where it sits in the data bytes, its scaling, its unit and what it means. Every CAN tool can read DBC files.

## Reading a DBC file

A message and one of its signals look like this (from [MPPT.dbc](peri-WSC-2027/MPPT.dbc)):

```
BO_ 1905 Javed: 7 Mppt
 SG_ VoltageIn : 1|10@0+ (0.15049,0) [0|153.95127] "V" Vector__XXX
```

| Part | Meaning |
|---|---|
| `BO_ 1905` | A message ("board object") with CAN ID 1905 (`0x771` in hexadecimal) |
| `Javed` | The message name. The receiver stores it as the InfluxDB measurement's **Item** |
| `7` | Length: 7 data bytes |
| `Mppt` | The device that sends it. The receiver stores it as the **Source** |
| `SG_ VoltageIn` | A signal called `VoltageIn`, which becomes the InfluxDB **field** name |
| `1\|10` | It starts at bit 1 and is 10 bits long |
| `@0` | Byte order: `0` = big-endian (Motorola), `1` = little-endian (Intel) |
| `+` | Unsigned (`-` would be signed) |
| `(0.15049,0)` | Scaling: value = raw × 0.15049 + 0 |
| `[0\|153.95127]` | The range of possible values (`[0\|0]` means not set) |
| `"V"` | The unit |
| `Vector__XXX` | Which devices receive it (not used here) |

The descriptions live further down the file:

```
CM_ BO_ 1905 "Status of the MPPT named Javed, ...";
CM_ SG_ 1905 VoltageIn "Voltage from the solar array into this MPPT ...";
VAL_ 1905 NoCharge 0 "No" 1 "Yes" ;
BA_ "GenMsgCycleTime" BO_ 1905 1000;
```

| Line | Meaning |
|---|---|
| `CM_ BU_` / `CM_ BO_` / `CM_ SG_` | A comment (description) for a device, a message or a signal |
| `VAL_` | A value table: what particular values of a signal mean (here 1 means "Yes"). The receiver still stores the number; the table is documentation |
| `BA_ "GenMsgCycleTime"` | How often the message is sent, in milliseconds |
| `BA_ "SentOnCanBus"` | `0` for a message that is not on the CAN bus: the telemetry board's own GPS and status messages, which it only logs and sends to the radio (defined in [telemetry.dbc](peri-WSC-2027/telemetry.dbc), default `1`). The receiver leaves these out of its estimate of the CAN bus load ([can_bus_load.py](../Receiver/can_bus_load.py)). Give any new message the board only logs `BA_ "SentOnCanBus" BO_ <id> 0;` |
| `SIG_VALTYPE_ ... : 1` | The signal is a 32-bit floating point (decimal) number |

## From the CAN bus to Grafana

Following one value all the way through:

1. The MPPT named Javed sends message `0x771` with the raw value 586 in the `VoltageIn` bits.
2. The telemetry board relays the message over the radio (and logs it to its SD card).
3. The receiver looks up CAN ID `0x771` in the DBC files, finds message `Javed` from device `Mppt`, and decodes `VoltageIn` = 586 × 0.15049 = **88.19 V**.
4. It writes the value to InfluxDB as field `VoltageIn` in measurement `"Mppt/Javed"`, i.e. `<Source>/<Item>`.
5. In Grafana, the query is:
   ```
   SELECT "VoltageIn" FROM "Mppt/Javed" WHERE $timeFilter
   ```
   The double quotes are needed because the measurement name contains `/`.

[SIGNALS.md](SIGNALS.md) gives the measurement name and an example query for every message.

## How the documentation is kept up to date

* The **DBC files** hold all the facts: names, positions, scaling, units, ranges, value tables, how often each message is sent, and a plain-English comment for every device, message and signal.
* **[SIGNALS.md](SIGNALS.md)** is generated from the files of the default set by [tools/dbc_to_markdown.py](../tools/dbc_to_markdown.py). Never edit it by hand.
* **[Tests/test_dbc_docs.py](../Tests/test_dbc_docs.py)**, run by `pytest` and in GitHub Actions, checks that, for the default set:
  * SIGNALS.md matches the DBC files
  * every device, message and signal has a comment
  * the number of `TODO` comments only ever goes down (`MAX_TODOS`)
  * value tables do not change the values the receiver stores
  * the DBC comments about the `Tests/data/NRT.BIN` capture, and the Orion thermistor module IDs in this README, are true to that capture (and [Tests/test_orion_thermistor.py](../Tests/test_orion_thermistor.py) that every thermistor frame in it decodes as the right type)

Where something is not known yet, the comment says so with **`TODO: add ...`**, naming what is missing and where to find it (e.g. the Orion BMS profile, or the MPPT datasheet). All of them are listed at the end of [SIGNALS.md](SIGNALS.md#still-to-be-documented).

## Changing or adding a message or signal

1. Edit the `.dbc` file, either in a text editor or a DBC editor (e.g. Vector CANdb++, Kvaser Database Editor, or [cantools](https://cantools.readthedocs.io/) from Python). A new message or signal needs a `CM_` comment: describe what it means in plain English, and give the unit, scaling and range.
2. If you added a new `.dbc` file, put it in its set's folder and list it in that set in `dbc_sets` in [Receiver/config.yml](../Receiver/config.yml): only the files listed there are decoded.
3. Check the file loads: `python3 -c "import cantools; cantools.database.load_file('dbc/<set>/<file>.dbc', strict=True)"`.
4. If you changed the default set, regenerate the reference from the top of the repository: `python3 tools/dbc_to_markdown.py`.
5. If you filled in a TODO, lower `MAX_TODOS` in [Tests/test_dbc_docs.py](../Tests/test_dbc_docs.py).
6. Run `pytest`. If you changed scaling or a name that appears in a test capture, update the expected output in `Tests/data/*.csv` (calculate the new expected values from the old ones by hand rather than copying the new output).
7. If the board should forward a new message, check [../Telemetry/UseMsgList.hpp](../Telemetry/UseMsgList.hpp). By default it forwards every message.

**Changes that affect InfluxDB and Grafana.** Message, sender and signal names become InfluxDB measurement and field names, so:

* **Renaming** a message, a sender or a signal starts a new measurement or field. Older data stays under the old name, and Grafana panels using the old name must be updated.
* **Adding scaling** to a signal changes its stored values from that point on (older data stays raw), and usually changes the field from a whole number to a decimal. InfluxDB 1.x **rejects** writes that change a field's type within the same shard (by default, the same week), and the receiver logs them as errors. After changing scaling, either start a new database or drop the old measurement first (`DROP MEASUREMENT "Mppt/Javed"`, which deletes its data).

## Changes made in November and December 2026

So that you can match older data:

| Change | Before | After |
|---|---|---|
| MPPT `VoltageIn` and `CurrentIn` scaled to V and A | raw (multiply by 0.15049 V and 0.00872 A) | V and A |
| Motor controller status message renamed | `"Tritium/StausInformation"` | `"Tritium/StatusInformation"` |
| Motor controller moved to Ortus-T's CAN IDs | base address 0x600 (0x600 to 0x617) | base address 0x300 (0x300 to 0x317), same message and signal names |
| Driver controls moved to Ortus-T's CAN IDs | 0x501, 0x502 | 0x101, 0x102, same names |
| Current dial message added | | `"DriverControls/DialCurrent"` (0x500) |
| Old two-motor set-up removed (`Left_*`, `Right_*`, senders `WaveSculptor20_Right` / `Tritium_Right`, `DriverControls_Right`) | 0x23, 0x41 to 0x43, 0x80 to 0x8E, 0x101 | removed: not on Peri, and 0x080 and 0x101 are used by other devices |
| Orion messages: 8 bytes, with the checksum in byte 7 | 7 bytes | 8 bytes, new `Checksum` field |
| Orion `PackInstVoltage` and `PackSoc` scaled to V and % | raw (multiply by 0.1 V and 0.5 %) | V and % |
| Orion `PackCurrent`: signed, scaled to A (**negative = discharging/driving**) | unsigned raw (e.g. 65266) | A (e.g. -27.0) |
| Orion cell voltages scaled to V; temperatures and discharge limit given units | raw (cell voltages: multiply by 0.0001 V) | V; C and A (values unchanged) |
| Driver controls: `DriverSetSpeed` unit corrected; current and dial fields documented as 0 to 1 | `DriverSetSpeed` labelled m/s | rpm (values unchanged) |
| Orion `CellVoltages` (0x702): byte 5 defined | not decoded | new `Blank5` field (unused) |
| Motor controller `StatusInformation` (0x301) widened to the WaveSculptor22 layout | `LimitFlags`, `ErrorFlags`, `ActiveMotor` 8 bits; error counts 4 bits | 16 bits; error counts 8 bits (same field names; values only differ when they were too large for the old fields) |
| Motor controller `Reserved` (0x30D): bits 0 to 31 defined | not decoded | new `Reserved0` field |
| Comments, units, ranges, value tables and message periods added | | see [SIGNALS.md](SIGNALS.md) |
| GPS position: latitude and longitude in one message, in signed decimal degrees | `"Telemetry/Latitude"` (0x0F8) and `"Telemetry/Longitude"` (0x0F9): NMEA `ddmm.mmmm`, sign in `GpsLat` / `GpsLon` | `"Telemetry/GpsPosition"` (0x0FB): `GpsLatitudeDeg`, `GpsLongitudeDeg`. The board no longer sends Latitude and Longitude; they stay in the DBC so older logs decode |
| Orion BMS profile of early December 2026 (`20261312_Orion_CANBUS.dbc`, used up to the 14 December 2026 car test): `CellTempsDCL` (0x701) | `PackDcl`, `Unknown`, temperatures, `Blank` (bytes 0 to 6) | `HighThermistorId`, `LowThermistorId` (bytes 0 to 3), temperatures (same names), `PackCcl` (charge current limit, byte 6) |
| Orion BMS profile of early December 2026: `CellVoltages` (0x702) | `LowCellVoltage`, `HighCellVoltage` (2 bytes each), `InternalTemperature`, `Blank5`, `Blank`, `Checksum` | `HighCellVoltage`, `LowCellVoltage` (**1 byte each**, bytes 0 and 1), `HighCellId`, `LowCellId`, `PackPower` (kW, signed: **negative = discharging**), `Blank1`, `Blank2`, `Blank3` |
| Orion BMS profile of early December 2026: message periods | 500 ms (all three) | `PackParameters` (0x700) 200 ms; `CellTempsDCL` (0x701) and `CellVoltages` (0x702) 504 ms |
| Orion BMS profile of 15 December 2026 (`Orion_CANBUS_20261215_2.dbc`): `PackParameters` (0x700) byte 7 | `Checksum` | `FanSpeed` (raw byte) |
| Orion BMS profile of 15 December 2026: `CellTempsDCL` (0x701) | `HighThermistorId`, `LowThermistorId` (2 bytes each, bytes 0 to 3), temperatures (1 byte each, bytes 4 and 5), `PackCcl`, `Checksum` | temperatures (**2 bytes each**, signed, bytes 0 to 3), `HighThermistorId`, `LowThermistorId` (1 byte each, bytes 4 and 5), `PackCcl` (byte 6), `PackHealth` (raw byte 7) |
| Orion BMS profile of 15 December 2026: `CellVoltages` (0x702) | cell voltages 1 byte each; `PackPower` byte 4; `Blank1` to `Blank3` | `HighCellVoltage`, `LowCellVoltage` (**2 bytes each**, bytes 0 to 3), `HighCellId`, `LowCellId` (bytes 4 and 5), `PackPower` (byte 6), `TotalPackCapacity` (Ah, byte 7) |
| Orion BMS profile of 15 December 2026: message periods | 0x700 200 ms | all three 504 ms |
| Orion `FanSpeed` and `PackHealth` decoded with offsets (after the 16 December 2026 track test) | raw byte (e.g. 184, 29) | byte - 184 (fan speed, e.g. 0), byte + 71 (health in %, e.g. 100) |
| Orion thermistor expansion module decoded (new [orion-thermister-expansion.dbc](peri-WSC-2027/orion-thermister-expansion.dbc), December 2026) | 0x080, 0xF380 and 0xFF80 stored as `ERROR/ID UNRECOGNISED` | `OrionThermistor/LegacyBroadcast`, `OrionThermistor/ThermistorModuleToBms` (0xF380 type 1), `OrionThermistor/ThermistorGeneral` (0xF380 type 2), `OrionThermistor/AddressClaim` |

The CAN IDs now match Ortus-T as recorded at iESC 2026 (the qualifying capture, a section of which is [Tests/data/NRT.BIN](../Tests/data/NRT.BIN)). Data recorded from the 2024 car, with its controller at 0x600, no longer decodes with these files: use the DBC files from git history (before these changes) for it.

[orion.dbc](peri-WSC-2027/orion.dbc) follows the Orion BMS profile of 15 December 2026 (`Orion_CANBUS_20261215_2.dbc`), keeping the existing message and signal names so the InfluxDB measurements and dashboards carry on. Where it differs from the profile export, the DBC comments say why: pack current, pack power and the temperatures are decoded as signed, as the Orion BMS sends them; byte 7 of 0x700 and 0x701 (`Fan_Speed` and `Pack_Health`, with export offsets of 1720 and 1721) holds the value plus the offset, keeping only the low byte (the 16 December 2026 track test: 184 = fan speed 0 + 1720, 29 = health 100 % + 1721), which a DBC file cannot undo, so they are decoded with offsets of -184 and +71, correct for fan speeds 0 to 71 and a health of 71 to 100 %; setting the offsets to 0 in the profile would avoid this. Before December 2026 these bytes held the Orion checksum (1720 & 0xFF = 184 and 1721 & 0xFF = 185 are the checksum seeds). `TotalPackCapacity` is 1 byte at 0.1 Ah, so at most 25.5 Ah; Peri's pack reads 22.0 Ah. Recordings made with earlier profiles, including [Tests/data/NRT.BIN](../Tests/data/NRT.BIN), decode their 0x701 and 0x702 messages wrongly: decode them with the [ortus-ESC-2026](#the-iesc-2026-set-ortus-esc-2026) set (recordings before December 2026, including NRT.BIN), or with orion.dbc from git history (the 20261312 profile for 1 to 14 December 2026). The MPPT `VoltageOut` and `AmbientTemperature` are **still raw values** (see the TODOs).

## The iESC 2026 set (ortus-ESC-2026)

[ortus-ESC-2026/](ortus-ESC-2026/) decodes the SD card logs of Ortus-T at iESC 2026 (the T-1 day and the race, August and September 2026), and [Tests/data/NRT.BIN](../Tests/data/NRT.BIN). Since then the Orion BMS profile changed (December 2026) and the board's firmware changed what it sends, so the default set decodes some of their messages wrongly. Each file is the best version in git history for these recordings, checked by decoding all 44 of them (12.3 million frames):

| File | From | Why |
|---|---|---|
| `orion.dbc` | `Orion.dbc` at commit `960cdb6` (12 November 2026), the last before the December 2026 profiles | Written from these recordings. The December profiles moved the signals in 0x701 and 0x702 and byte 7 of 0x700: with the default set, the low cell voltage reads higher than the high cell and the temperatures read 120. With this one: cells 3.3 to 4.46 V, temperatures 9 to 43 C, discharge current limit 120 A. Byte 7 of 0x700 to 0x702 is the Orion checksum. |
| `telemetry.dbc` | the default set's, with 0x111 and the GPS messages as the iESC 2026 firmware sent them | Keeps what the current receiver needs (GpsYear 20 to 79, so year 0 before the GPS has the date is not used as the time, and the `SentOnCanBus` attributes). `GpsPosition` (0x0FB, sent by firmware from 15 November 2026) is left out: these logs have the GPS position in Latitude and Longitude (0x0F8, 0x0F9). Bytes 5 to 7 of 0x111 are `Spare1` to `Spare3` (always 0), not the CAN overflow, loop time and radio drop counts of later firmware. GPS messages every 2000 ms. |
| `wavesculptor_22.dbc` | the default set's | The message layouts have not changed since iESC 2026; later changes are comments and one signal's range. |
| `MPPT.dbc` | the default set's | Unchanged since 14 November 2026. |
| `orion-thermister-expansion.dbc` | the default set's | The same module, with the same 40 thermistors (IDs 0 to 39), was on Ortus-T at iESC 2026. It decodes all 4.1 million of its frames in these logs (0x080, 0xF380, 0xFF80) with no errors: temperatures 9 to 40 C, in line with the Orion BMS's own 9 to 43 C. |
| `orion-diagnostics-tool.dbc` | new, iESC 2026 only | A diagnostic tool, probably the Orion BMS Utility on a CAN adapter, was connected to the CAN bus for part of the event and polled the Orion BMS: requests on 0x7E3 and 0x7DF, answers on 0x7EB (Orion's default diagnostic IDs; the BMS answers mode 09 PID 0x0B with the text `ORIONBMS03`). This is about 6 % of the frames in these logs (684,000). See [below](#orion-diagnostic-frames-iesc-2026-and-wsc-2023). |

With these files, every frame in these logs decodes apart from 27 frames on 0x8000, whose sender is not known: they are stored as `ERROR/ID UNRECOGNISED`. Use a separate InfluxDB database for these logs: `hex2influx.py -d <database> --dbc-set ortus-ESC-2026`.

### Orion diagnostic frames (iESC 2026 and WSC 2023)

[orion-diagnostics-tool.dbc](ortus-ESC-2026/orion-diagnostics-tool.dbc) (also in the [WSC 2023 set](#the-wsc-2023-set-shrody-wsc-2023)) decodes OBD-II / UDS diagnostic requests to the Orion BMS 2 and its answers. Each request asks for one value by its PID (e.g. mode 0x22 PID 0xF00D, the pack voltage), using the PIDs in Orion's [OBD2 PID list](https://www.orionbms.com/downloads/misc/orionbms_obd2_pids.pdf) and [Torque PID list](https://www.orionbms.com/downloads/misc/orionbms_torque_pids.pdf). The messages are sent with ISO-TP (ISO 15765-2): an answer of up to 7 bytes is a single frame; a longer one is a first frame followed by consecutive frames, with the tool's flow control frames on 0x7E3.

A DBC file can only decode one frame at a time, so the messages are multiplexed: the first byte (`IsoTpFrame`) gives the frame type, then the service and PID select the signals (all named `Obd...`). What decodes:

| Frames | Decoded as |
|---|---|
| Single frame mode 0x22 answers (PIDs 0xF004 to 0xF049) | values: `ObdPackCurrent`, `ObdPackVoltage`, `ObdPackCcl`, `ObdPackDcl`, `ObdPackSoc`, `ObdRelaysStatus`, `ObdHighTemperature`, `ObdLowTemperature`, `ObdHighCellVoltage`, `ObdLowCellVoltage`, `ObdSupplyVoltage` and the rest of Orion's list. They match the BMS's own 0x700 and 0x701 messages. 0xF027 is not in Orion's list (`ObdOtherPidData`, raw). |
| First frame of the cell voltage, open voltage and resistance answers (PIDs 0xF100, 0xF200, 0xF300 and on) | only the first cell of each block of 12: `ObdCell1Voltage`, `ObdCell13Voltage`, `ObdCell25Voltage`, `ObdCell1Resistance` and `ObdCell1Balancing`, and so on |
| Mode 01 PID 01 | `ObdMilOn` and `ObdDtcCount` (3 or 4 stored trouble codes for much of the event) |
| Modes 03, 07 and 0A (trouble codes) | `ObdDtc1`, `ObdDtc2` as numbers: in hex, 0x0AC0 is P0AC0 (current sensor fault) and 0x0AA6 is P0AA6 (high voltage isolation fault, informational only), see Orion's [trouble codes](https://orionbms.com/manuals/utility/page_trouble_codes.html) |
| Requests on 0x7E3 and 0x7DF | `ReqService` and `ReqPid` (the PID asked for), or the raw bytes |
| Consecutive frames, other services (Orion's own 0xB2/0xF2, 0x17, 0x3C, freeze frames) | raw bytes (`CfByte1` to `CfByte7`, `SfByte2` to `SfByte7`, `FfByte3` to `FfByte7`) |

The rest of a multi-frame answer (cells 2 to 12 of each block, the text `ORIONBMS03`) needs the frames reassembled, which a DBC file cannot do; the receiver does not do it either. At iESC 2026 about 7 % of the cell voltages read about 6.55 V (0xFFFF, no valid reading), and cells 31 to 36 read 0 (Ortus-T's pack has 30 cells; Shrody's at WSC 2023 had 35). Every frame decodes to at most 8 signals, the most a [hex2csv.py](../tools/hex2csv.py) row holds. A mode 0x22 answer for a PID outside 0xF000 to 0xF0FF (single frame) or 0xF000 to 0xF3FF (first frame) would be a `DECODE ERROR`: listing every possible PID makes the file take over a minute to load. None are in these logs.

## The WSC 2023 set (shrody-WSC-2023)

[shrody-WSC-2023/](shrody-WSC-2023/) holds the DBC files for the SD card logs of Shrody, the 2023 car, at the World Solar Challenge, October 2023.

**Source:** the four files as they were in commit `5044ca4` (8 November 2026). No DBC files exist from 2023 itself. **Corrections made to them:**

| Message | Signal | `5044ca4` | Here |
|---|---|---|---|
| `PackParameters` (0x700) | (length) | 7 bytes | 8 bytes |
| | `PackCurrent` | unsigned, raw | signed, × 0.1, A (positive = discharging) |
| | `PackInstVoltage` | raw | × 0.1, V |
| | `PackSoc` | raw | × 0.5, % |
| | `Checksum` | not defined | byte 7 |
| `CellTempsDCL` (0x701) | (length) | 7 bytes | 8 bytes |
| | `HighTemperatureSensor`, `LowTemperatureSensors` | no unit | C (values unchanged) |
| | `Checksum` | not defined | byte 7. It tells apart two kinds of frame, only one of which holds these signals: see its comment |
| `CellVoltages` (0x702) | (length) | 7 bytes | 8 bytes |
| | `Checksum` | not defined | byte 7 |
| `StatusInformation` (0x601) | `LimitFlags`, `ErrorFlags`, `ActiveMotor` | 8 bits | 16 bits |
| | `TransmitErrorCount`, `ReceiveErrorCount` | 4 bits | 8 bits |
| `SpeedValCurrVal` (0x501) | `DriverSetSpeed` | raw (rpm), labelled m/s | × 0.03031637, m/s |
| | `DriverSetCurrent` | labelled % | fraction, 0 to 1, no unit (values unchanged), as in the default files |
| `Maxbuscurrent` (0x502) | `MaxBusCurrent` | fraction, labelled % | × 50, A |
| `SpeedAndAngle` (0x0F7) | `GpsSpeed` | knots | × 0.51444444444, m/s |
| `MpptPollJaved`, `MpptPollWoof` (0x711, 0x712) | (length) | 1 byte | 0 bytes |
| | `Blank` | 1 byte | removed |

The multipliers come from the signal map of the WSC 2023 race analysis. They have not been checked against the WaveSculptor22 manual or the Orion BMS 2 documents.

TODO: confirm the maximum motor current setting used at WSC 2023. `DriverSetCurrent` in amps is the fraction × that setting; 50 A is assumed.

**Orion diagnostic frames.** As at iESC 2026, a diagnostic tool polled the Orion BMS for much of the race: 0x7EB, 0x7E3 and 0x7DF are 27 % of the frames in the SD card logs (4.07 million of 15.0 million). [orion-diagnostics-tool.dbc](shrody-WSC-2023/orion-diagnostics-tool.dbc), the iESC 2026 set's with the comments changed for Shrody (35 cells), decodes all of them with no errors (see [Orion diagnostic frames](#orion-diagnostic-frames-iesc-2026-and-wsc-2023)): pack voltage 110.7 to 139 V, cells 1, 13 and 25 from 3.07 to 4.05 V, and trouble codes P0A9C (battery thermistor fault) and P0AA6 (high voltage isolation fault). These are the only cell voltages in the logs: every 0x702 (`CellVoltages`) frame is the same 8 bytes, `a8 10 00 00 d8 00 00 90` (the unknown kind of 0x701 frame), not cell voltages.

**WaveSculptor configuration software.** After the finish (27 October 2023, about 05:39 to 05:47 UTC, in Adelaide, car stopped, high voltage bus off at 13.3 V) someone connected the WaveSculptor configuration software and read the motor controller's stored files over CAN: 256 frames in Day6BINs/00000003.BIN. [wavesculptor-config-tool.dbc](shrody-WSC-2023/wavesculptor-config-tool.dbc) decodes them. The protocol is **not documented** by Tritium: the [WaveSculptor22 manual](https://nusolar.github.io/training-f23/pdfs/WaveSculptor22.pdf) (Appendix C 18.5.1) gives base + 0x12 only as the Active Motor Change command, whose bytes 0 to 5 spell `ACTMOT`, and none of these frames do. The layout below is inferred from these frames, so the signal names are guesses:

| CAN ID | From | Layout (inferred) |
|---|---|---|
| 0x612 (base 0x600 + 0x12) `WsConfigCommand` | configuration software | byte 0 a command: 7 start a transfer (object 0 to 3, mode 1 block read or 2 short read, length), 1 and 3 transfer parameters (block size 7, 96 or 140 bytes, then probably a timeout of 1000 ms and 10 retries), 4 acknowledge a block (alternating 0 and 1), 8 not known, 2 end. All values little-endian. |
| 0x614 (base 0x600 + 0x14) `WsConfigData` | WaveSculptor | byte 0 the frame number in the block (0 to 19, then 128 to 147 for the next block), bytes 1 to 7 data. A 140 byte block is 20 frames. |
| 0x6F0 `Unknown6F0` | not known | 29 frames in three bursts just before the reads, bytes 0 to 5 always 0, byte 6 always 1, byte 7 from 50 to 77. Probably from the same tool or its CAN adapter. |

Object 2 is the configuration file: it starts with the text `TRITIUM CONFIG FILE` and holds the motor slot names (`Yellow`, `CSIRO surface`) and settings as IEEE 754 floats, little-endian (e.g. `00 00 80 3f` = 1.0). The board logged only some of the 0x614 frames (they came every 2 to 3 ms and many frame numbers are missing), so the files cannot be put back together from the logs: the data bytes are left raw.

Some units differ from the default files (e.g. `GpsSpeed`), so use a separate database if you import with this set: `hex2influx.py -d <database> --dbc-set shrody-WSC-2023`.

## Orion thermistor expansion module

[orion-thermister-expansion.dbc](peri-WSC-2027/orion-thermister-expansion.dbc) decodes the messages of the **Orion thermistor expansion module**, which measures extra battery temperatures (40 thermistors on Peri, IDs 0 to 39) and reports them to the Orion BMS. They follow Orion's [Thermistor Expansion CANBUS Protocol](https://www.orionbms.com/downloads/misc/thermistor_module_canbus.pdf). Until December 2026 they were in no DBC file, so the receiver stored them as `ERROR/ID UNRECOGNISED`: they were about 13% of the frames on Peri on 16 December 2026, and about a third on Ortus-T at iESC 2026 (32% of the frames in the race SD card logs, 41% the day before).

Three of its four messages have 29-bit (extended) CAN IDs. The telemetry board sends only the lowest 16 bits of a CAN ID over the radio and to its SD card (`SendMessage.cpp`), so they arrive with a 16-bit ID, the **ID as received**. The DBC file has each message under its full 29-bit ID, the one on the CAN bus; the ID as received is in each message's comment and in [SIGNALS.md](SIGNALS.md#orion-thermister-expansion). The receiver finds an extended message by its lowest 16 bits ([can_dbc_decoder.py](../Receiver/can_dbc_decoder.py)).

| ID as received | CAN ID | Message (InfluxDB measurement `OrionThermistor/...`) | Data bytes | Period | Example |
|---|---|---|---|---|---|
| 0x080 | 0x080 (11-bit) | `LegacyBroadcast`: reserved by Orion for legacy equipment and not published, but it holds the module's lowest temperature (byte 0 = 5) and highest (byte 0 = 6) in turn, in byte 1; byte 2 status (probably a fault flag); byte 3 a checksum, (sum of bytes 0 to 2 + 0x80 + 4) & 0xFF | 4 | 100 ms | `06 16 00 a0` (highest, 22 C) |
| 0xF380 | 0x1839F380 (29-bit) | `ThermistorModuleToBms`, **type 1**: the module's lowest, highest and average temperature (°C), number of thermistors enabled and a fault flag, highest and lowest thermistor ID, and a checksum (sum of bytes 0 to 6 + 0x39 + 8; used to recognise the message, not decoded as a signal, so the message has the 8 signals a [hex2csv.py](../tools/hex2csv.py) row holds) | 8 | 100 ms | `00 11 1a 17 28 00 07 b2` |
| 0xF380 | 0x1838F380 (29-bit) | `ThermistorGeneral`, **type 2**: one thermistor's ID, temperature (°C) and fault bit each time, cycling through all of them, plus the module's lowest and highest temperature and which thermistors they are | 8 | 100 ms | `00 21 19 21 11 1a 00 07` |
| 0xFF80 | 0x18EEFF80 (29-bit) | `AddressClaim`: J1939 address claim, always the same | 8 | 200 ms | `f3 00 80 f3 00 40 1e 90` |

**Types 1 and 2 of 0xF380.** The two temperature messages differ only in bit 16 of their CAN ID, so both arrive as 0xF380. The receiver tells them apart by their content: a frame whose byte 7 is the type 1 checksum, (sum of bytes 0 to 6 + 0x39 + 8) & 0xFF, is decoded as type 1 (`ThermistorModuleToBms`), any other as type 2 (`ThermistorGeneral`). In [Tests/data/NRT.BIN](../Tests/data/NRT.BIN) (Ortus-T, iESC 2026) the module sent both, and every frame decodes consistently this way (tested). On Peri on 16 December 2026 it sent only type 2: none of the 176,252 0xF380 frames on the car's SD card passes the checksum, so none would be taken for type 1 by chance either.

**Each thermistor in InfluxDB.** Type 2 carries one thermistor per message, so each thermistor's readings are the points with its `ThermistorId`, updated every 4 s for 40 thermistors. In Grafana select them with a condition on the field, e.g. `SELECT "Temperature" FROM "OrionThermistor/ThermistorGeneral" WHERE "ThermistorId" = 5 AND "ThermistorFault" = 0 AND $timeFilter`. The Battery dashboard's thermistor row does this for each of the 40 ([Grafana/README.md](../Grafana/README.md)).

**What the telemetry board passes on.** Its CAN controller now accepts every standard (11-bit ID) frame but only these two extended IDs, 0x1838F380 and 0x1839F380 (acceptance masks and filters in `setupCAN()`, [Telemetry.ino](../Telemetry/Telemetry.ino)). So the address claim (0xFF80), which carries no measurements, no longer reaches the radio or the SD card, and nor would any other device's 29-bit IDs: none are on Peri as of December 2026, but a new one needs a filter added there. `AddressClaim` stays in the DBC file to decode earlier recordings.

A second thermistor module would use the next IDs (0x1838F381 and so on, arriving as 0xF381): add its messages to the DBC file and its IDs to the board's filters.

## Glossary

| Term | Meaning |
|---|---|
| BMS | Battery management system. Here the Orion BMS: monitors the cells and switches the battery contactors |
| MPPT | Maximum power point tracker: a solar charge controller that gets the most power from part of the solar array and charges the battery |
| Motor controller | The Tritium WaveSculptor: turns battery power into drive for the motor |
| Driver controls | The unit that sends the driver's accelerator and mode commands to the motor controller |
| SOC | State of charge: how full the battery is, in % |
| CCL | Charge current limit: the most current the BMS allows into the battery right now (`PackCcl`) |
| DCL | Discharge current limit: the most current the BMS allows to be drawn from the battery right now. No longer sent (December 2026 Orion profile); it survives only in the message name `CellTempsDCL` |
| DC bus | The battery-side power connection of the motor controller |
| Back-EMF | The voltage the motor generates as it spins |
| CAN ID | The number identifying a CAN message (often written in hexadecimal, e.g. `0x700` = 1792) |
| DLC | Data length code: the number of data bytes in a CAN message (0 to 8) |
| Signal | One value inside a CAN message |
| Scaling | How to turn a signal's raw number into a real value: raw × scale + offset |
| Big-endian / little-endian | Which order the bytes of a multi-byte value are sent in |
| Measurement / field | InfluxDB's names for a table (one per CAN message here) and a column in it (one per signal) |
| NMEA `ddmm.mmmm` | The GPS's own position format: degrees × 100 + minutes, e.g. 5446.5 = 54° 46.5′ |
