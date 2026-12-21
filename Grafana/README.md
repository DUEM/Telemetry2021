# Peri Grafana dashboards

_The four ESC 2026 Grafana dashboards (Battery, Electrical, Race Strategy, Race Engineer), converted to read the InfluxDB data written by the receiver on the `PERI-PRODUCTION` branch instead of the `LEGACY-ESC-CODE` branch, and corrected for the CAN data as recorded from Ortus-T at iESC 2026, whose CAN IDs Peri shares; plus a Telemetry Board dashboard (December 2026) for the telemetry board's own status and GPS messages._

| File | What it is |
|---|---|
| `Peri - Battery.json`, `Peri - Electrical.json`, `Peri - Race Strategy.json`, `Peri - Race Engineer.json` | The converted dashboards, ready to import |
| `Peri - Telemetry Board.json` | The telemetry board's health, status bytes and GPS, and the receiver's decoding errors (see [Telemetry Board dashboard](#telemetry-board-dashboard)) |
| `Peri - Weather.json` | The weather forecast for the car's position (see [Weather dashboard](#weather-dashboard)) |
| `build_weather_dashboard.py` | Generates `Peri - Weather.json`: edit it, not the JSON, then run `python3 build_weather_dashboard.py .` |
| `update_dashboards.py` | Imports (or updates) all the `Peri - *.json` dashboards into Grafana in one go: see [Updating all the dashboards at once](#updating-all-the-dashboards-at-once) |
| `build_telemetry_dashboard.py` | Generates `Peri - Telemetry Board.json`, the "Telemetry board" row of Race Engineer, and the [flag lines](#flags): edit it, not those panels' JSON, then run `python3 build_telemetry_dashboard.py .` It makes every panel of both, including the GpsPosition latitude and longitude and the Bandwidth row. |
| (on the `LEGACY-ESC-CODE` branch) | The ESC 2026 exports they were made from, unchanged, are in [`Grafana/` on LEGACY-ESC-CODE](https://github.com/DUEM/Telemetry2021/tree/LEGACY-ESC-CODE/Grafana), for comparison |
| `.changes.json` | Machine-readable log of the changes made by the original conversion script (November 2026). It does not include the later changes (one motor controller, solar power sign, map default, scaling, December additions), which are listed under [Changes made](#changes-made) by hand |

**Panel names** give the unit and where the data comes from, as `Name (unit) – Source`. The sources are **GPS**, **Orion/BMS**, **Tritium/MotorController** and **MPPT** (the car's devices), **Driver controls**, **Telemetry board** (its own status messages) and **Receiver** (the receiver's radio and CAN bus load measurements). Legend entries carry the source in brackets, e.g. `Pack voltage (Orion/BMS)`. Counts, flags and states have no unit.

## Why the dashboards had to change

The two branches write the same vehicle data to InfluxDB in different shapes:

| | LEGACY-ESC-CODE | This branch |
|---|---|---|
| Measurement | one per signal, e.g. `Bus Voltage 22`, `Pack SOC` | one per CAN message, `<Source>/<Item>`, e.g. `Orion/PackParameters` |
| Field | always `Float_value` | the signal name, e.g. `PackSoc` |
| Values | raw: the dashboards scaled them (e.g. pack voltage / 10) | already scaled when decoded (V, A, %, degC), from the DBC files |
| GPS position | `location` measurement, decimal degrees | `Telemetry/GpsPosition`, signed decimal degrees (`GpsLatitudeDeg`, `GpsLongitudeDeg`); logs recorded with firmware from before 15 November 2026 have `Telemetry/Latitude` and `Telemetry/Longitude` in NMEA `ddmm.mmmm` instead |

So every query was rewritten. The mapping used:

| LEGACY-ESC-CODE measurement | This branch: measurement | field |
|---|---|---|
| `Bus Voltage 22`, `Bus Current 22` | `Tritium/BusMeasurement` | `BusVoltage`, `BusCurrent` |
| `Motor Velocity 22` | `Tritium/Velocity` | `MotorVelocity` |
| `Motor Temp 22`, `Heat Sink Temp 22` | `Tritium/SinkMotorTemperature` | `MotorTemp`, `HeatSinkTemp` |
| `Odometer 22` | `Tritium/OdoBusAmphours` | `Odometer` |
| `Phase B Current 22` | `Tritium/PhaseCurrent` | `PhaseBCurrent` |
| `Driver Set Speed 22` | `DriverControls/SpeedValCurrVal` | `DriverSetSpeed` (motor rpm) |
| `Driver Set Dial Current` | `DriverControls/DialCurrent` | `DriverSetDialCurrent` (0 to 1) |
| `Pack Inst. Voltage`, `Pack Current`, `Pack SOC` | `Orion/PackParameters` | `PackInstVoltage` (V), `PackCurrent` (A), `PackSoc` (%) |
| `LowCellVoltage`, `HighCellVoltage`, `InternalTemperature` | `Orion/CellVoltages` | `LowCellVoltage`, `HighCellVoltage` (V); `InternalTemperature` is no longer sent (December 2026 Orion profile) |
| `High Temperature Sensor`, `Low Temperature Sensors` | `Orion/CellTempsDCL` | `HighTemperatureSensor`, `LowTemperatureSensors` (degC) |
| `location` | `Telemetry/GpsPosition` | `GpsLatitudeDeg`, `GpsLongitudeDeg` |
| `Bus Voltage 20`, `Bus Current 20`, `Phase B Current 20` | none: Peri has one motor controller | removed (see below) |
| `Thermistor Value #1` | none: neither branch's decoder produces it | panel removed |

The motor controller queries are written as patterns such as `FROM /^Tritium\/BusMeasurement(22)?$/`, which read `Tritium/BusMeasurement` (this branch, controller at CAN base address 0x300). The legend entries are now `Name (Source)`; the ESC names `Bus Voltage 22` and `Bus Current 22` survive only as internal aliases used by the power expressions (Electrical, Race Strategy).

### One motor controller

The ESC 2026 dashboards also showed a second motor controller ("20"). Peri has one, as Ortus-T had: there is no second controller in the 16 Ortus-T recordings in `DUSC/data/received/BIN` (August to November 2026), nor in Peri's logs of the 16 December 2026 track test, nor in the DBC files. Its queries are removed, and so are its terms in the power sums (Controller Power, Drive Power, Power Flow, Solar Power): in Grafana, a sum that includes a series with no data shows no data at all. The "Tritium 20 Power" gauge, which only showed that controller, is removed. To bring them back if a second controller is fitted, add its messages to the DBC files and its queries back to the panels by hand, using the ESC originals in [`Grafana/` on the LEGACY-ESC-CODE branch](https://github.com/DUEM/Telemetry2021/tree/LEGACY-ESC-CODE/Grafana) as a guide (the conversion script that removed them, which had a `SECOND_CONTROLLER` switch for this, is not kept in this folder).

### Battery power and solar power: signs

On Peri, the Orion BMS reports pack current **negative while the battery is discharging** (supplying the motor) and positive while it is charging. So the **Battery power** panels (pack voltage x pack current) are negative while driving on the battery, and the solar power estimate is:

```
solar power = motor controller power + battery (Orion) power
```

The ESC dashboards had `Orion power - controller power`, which has the opposite sign. Checked against `iESC2026_raceday1.BIN`: the corrected estimate has a median of +93 W and is above -50 W in 95 % of samples; the old formula gives a median of -24 W.

## Telemetry Board dashboard

Shows the telemetry board itself, from its own messages in `dbc/peri-WSC-2027/telemetry.dbc` (CAN IDs 0xF6, 0xF7, 0xFA, 0xFB and 0x111) and the receiver's `ERROR/...` measurements. It refreshes every second and shows the last 5 minutes.

| Row | Panels | What to look for |
|---|---|---|
| **Board health** (over the selected time range) | CAN overflows (per minute), Radio loss (%), Longest Loop Delay Onboard (CAN incoming vs. SD Card Write), Status messages (per s), GPS time obtained, GPS fix, Satellites, SD card | Radio loss is the share of the board's messages lost on the radio link, estimated from the status messages received (orange from 5 %, red from 20 %; 18 % at range at the track test of 16 December 2026). CAN overflows are ideally 0; up to a few per minute is normal for now (orange from 4 per minute, red from 10). Longest loop is up to about 20 ms in normal running, with occasional longer ones (in the 16 December 2026 track test, 30 of 35,193 status messages were over 20 ms, the longest 94 ms; orange from 30 ms, red from 50 ms). Status messages (per s) should be 2 (the board sends a status message every 500 ms): less means the radio link is losing messages. GPS time should be Good within seconds of power-up (the GPS has a backup battery), before a position fix. |
| **Board status** (latest status message) | Power, SD log file, Marker flag, GPS date and time (UTC) | SD log file is `NN` of the board's SD card log `YYMMDDNN.BIN` for this session (the Loaded Config status byte minus 100), so you know which file to take off the card, e.g. for `tools/compare_bins.py`. |
| **Keeping up** | CAN overflows, Longest Loop Delay Onboard (CAN incoming vs. SD Card Write), Radio loss (%) and board queue drops (over time); Messages received per second; Receiver errors | Overflows line up with long loops, mostly SD card writes; spikes every `sd_update` ms (10 s) are the SD card flush. Dips in messages per second are radio losses or dropouts. Unrecognised CAN IDs are expected from the Orion thermistor module. Board queue drops (the Radio Drops status byte) should be 0: they count only messages the board could not queue for the radio, not messages lost over the air. |
| **GPS** | Fix quality, GPS speed, Heading, Altitude, Latitude and Longitude (decimal degrees, from GpsPosition); GPS speed vs motor controller speed; Satellites and fix; Altitude; Board status over time | GPS speed and the motor controller's speed should agree when the wheels are not slipping. |
| **Bandwidth** | Radio bandwidth, Radio link used, CAN bus load, CAN bus used, peak radio bandwidth and peak CAN bus load; radio bandwidth and CAN bus load over time, all in kbit/s (1 kbit = 1000 bits) | Recorded by the receiver (`Receiver/RadioLink`). |
| **Laptop clock vs GPS time** | Laptop clock − GPS time (s), now and over time | Within 1 s of 0 (green): the laptop clock follows GPS time, so the dashboards show the latest data. Negative means the laptop clock is behind, so the newest data is not shown yet. With the receiver setting the clock (see [gpstime/README.md](../gpstime/README.md)) it settles near 0 within a minute of the first GPS time message. Recorded by the receiver from December 2026 (`LaptopClockOffsetSeconds` in `Receiver/RadioLink`), good to about ±0.5 s. |

Every panel has a description (hover over the `i` next to its title) saying what it shows and what it should read. Every signal of the board's messages is shown: all 8 status bytes, all of `TimeAndFix`, and the speed, heading, position, altitude and satellites.

The same board health panels are also at the bottom of **Race Engineer**, under the map, in a row titled **Telemetry board**.

Things to know:

* **CAN overflows, Longest Loop Delay Onboard and Radio drops** (status bytes 5 to 7, counting from 0) are only measured by firmware from December 2026. Earlier firmware sends 0 in all three (and 0, Unknown, for GPS time), and the receiver's DBC files from before December 2026 call them `Spare1` to `Spare3`, so these panels show no data with an older receiver.
* **GPS time messages** (0xF6) are sent once the GPS has the time, with or without a position fix; **speed, position, altitude and satellites** are sent only with a fix, so those panels are empty until the GPS has one.
* **Status messages (per s)** always looks at the last 10 s, whatever time range is selected: it is for live use.
* **Frames that fail their CRC** are dropped by the receiver, not stored, so the Receiver errors panel cannot show them. To count radio losses exactly, compare the SD card log with the receiver's BIN output using `tools/compare_bins.py` in the Telemetry2021 repository.

## Weather dashboard

`Peri - Weather.json` shows the weather forecast for the car's latest GPS position, from [Open-Meteo](https://open-meteo.com), an open-source weather API, in 15-minute steps. It refreshes every minute, as the receiver fetches a new forecast every minute (see [Receiver/README.md](../Receiver/README.md#running) and `Receiver/weather_forecast.py`). Without a GPS position from the last 15 minutes, the forecast is for the Department of Engineering, Durham University.

The forecast comes from the finest model that covers the position: the Met Office UKV (2 km) over the UK, Ireland and nearby (including Belgium and northern France), Météo-France AROME HD (1.3 km) or DWD ICON-D2 (2.2 km) over the rest of western and central Europe, and Open-Meteo's best match (coarser) elsewhere. The models are rerun every hour or so, so the forecast for a fixed place changes about hourly; it changes every minute as the car moves.

| Row | Panels | What to look for |
|---|---|---|
| **Next 15 minutes** | Weather, Solar irradiance, Temperature, Cloud cover, Wind, Wind direction, Chance of rain this hour, Rain next hour | Solar irradiance is the sunlight power on a flat surface such as the solar array (W/m²): about 1000 in full summer sun, 100 to 300 under cloud |
| **Rain around the car** | Rain now, Rain in 30 min, Rain in 1 h, Rain in 2 h: maps of the forecast rain rate (mm/h) on a grid 60 km across around the forecast position (red) | Compare the four maps to see rain coming in: blank where no rain is forecast, light blue drizzle, blue moderate, dark blue heavy, purple and red very heavy. The grid is fetched every 30 minutes (the models are rerun about hourly). It is a forecast from the same model, not radar |
| **Forecast for the selected time** | Solar irradiance (total, direct and diffuse), Temperature and humidity, Rain and chance of rain, Wind speed and gusts, Cloud cover, Weather | The time range is the next hour by default: use the **Next 1 h / 2 h / 3 h / 6 h / 12 h** links at the top (or Grafana's time picker, e.g. `now` to `now+4h`) for up to 12 hours |
| **Where the forecast is for** | Map of the forecast position (red) and the model's grid point (orange); Forecast for (the car's GPS position, or the default); Weather model; Last updated; Position; Grid point height; Forecast ahead | If Last updated is more than a few minutes old, the laptop has no internet or the receiver is not running |

It needs internet on the laptop (e.g. a phone hotspot) and InfluxDB on in the receiver. The data is kept in InfluxDB (`Weather/Forecast`), so after a session the dashboard also shows, for any past time, the last forecast made before it.

## Flags

Flags added on the laptop (see [Adding flags](../Receiver/README.md#adding-flags)) are lines on the graphs of **Race Strategy** and **Race Engineer**. Hover over the marker at the bottom of a line for its label and type. Each type has its own colour, and a switch at the top of the dashboard. The colours are `FLAG_COLOURS` in `build_telemetry_dashboard.py`; a type not listed there is orange.

## Prerequisites

1. **The receiver from the `PERI-PRODUCTION` branch** (formerly `PERI-DEVELOPMENT-TPB-1126`), **as of November 2026** (the DBC files that scale the Orion values and put the motor controller at 0x300). With older DBC files the Orion values are raw, and these dashboards would show them 10 or 10,000 times too large. For the Telemetry Board dashboard's CAN overflows, Longest Loop Delay Onboard and Radio drops panels, the receiver and the board's firmware must be from **December 2026** or later (see [Telemetry Board dashboard](#telemetry-board-dashboard)).
2. **Grafana `min_refresh_interval` of 250 ms** (step 3 of Part 5 of `SETUP.md`): the five telemetry dashboards refresh every 1 s (Weather every minute); Grafana's default minimum is 5 s.
3. **The InfluxDB data source** (Part 5 of `SETUP.md`): InfluxQL, `http://localhost:8086`, database `DUSCiESC`.
4. **The laptop's clock close to GPS time.** The receiver stamps the data with the car's GPS time, but "now" in Grafana is the laptop's clock. If the laptop is behind, the newest data is in its future and is not shown until the clock catches up, so the dashboards seem to lag; if it is ahead, the latest values look old, and "Status messages (per s)" (which counts the last 10 s by the laptop's clock) reads low. At the track there is usually no internet time, so let the receiver set the laptop's clock from GPS time: set chrony up once with `sudo python3 gpstime/setup_chrony.py`, then answer `true` to "Set the laptop clock from GPS time" when the receiver starts (see [gpstime/README.md](../gpstime/README.md)). The Telemetry Board's "Laptop clock vs GPS time" row shows how far out it is. Without that, set the clock by hand from the GPS time on the Telemetry Board (GPS date and time) before the session.

## Importing

For each `Peri - *.json` file: in Grafana, go to **Dashboards → New → Import**, upload the file, choose the InfluxDB data source when asked, and click **Import**. To update a dashboard you imported before (e.g. Race Engineer, which now has a Telemetry board row), import the new file and choose **Overwrite** when Grafana says a dashboard with the same UID exists; any changes made to it in Grafana are lost.

### Updating all the dashboards at once

Instead of importing the files one by one, run from the repository folder:

```
python3 Grafana/update_dashboards.py
```

It asks for Grafana's address (default `http://localhost:3000`), username and password, then imports every `Peri - *.json` file with **Overwrite**, through Grafana's HTTP API (`/api/dashboards/import`), and sets their data source to Grafana's InfluxDB data source (it asks which if there is more than one). A dashboard already in Grafana stays in its folder; a new one goes in the top level. As with importing by hand, changes made to the dashboards in Grafana are lost. The user must be able to edit dashboards (Editor or Admin); the `admin` account set up in Part 5 of `SETUP.md` will do.

Once Grafana accepts the login, the address, username, password and data source are saved in `Grafana/.env` (readable only by you, and ignored by git) and offered the next time: press Enter to keep each one. The password is stored there as plain text, so do not commit or share that file; delete it to forget the login. It needs `requests`, which the receiver already installs (`Receiver/requirements.txt`).

The dashboards no longer contain the ESC Grafana's data source ID (which would not exist on another Grafana), so Grafana asks which data source to use. They have new IDs and titles starting `Peri -`, so importing them into a Grafana that still has the ESC 2026 dashboards does not overwrite those.

**Race Engineer map:** the map plots `Telemetry/GpsPosition`, which is already in signed decimal degrees, so it works anywhere without settings. It shows the last 300 GPS fixes in the selected time range (5 minutes at the default `gps_update` of 1000 ms) as light purple dots joined in time order by a light blue line, with the latest fix as a red dot, and zooms to fit them, so it follows the car. The line uses Grafana's Route layer, which is marked beta in Grafana 11. It shows nothing for data recorded with firmware from before 15 November 2026, which has only the older Latitude and Longitude messages.

## Still to check

* **Speeds** are calculated from motor rpm as `rpm x 3.6 x 0.558 x 3.141 / 60` (km/h, for a 0.558 m wheel). The recordings confirm that the motor controller is set up with the same wheel size, so `Tritium/Velocity` field `VehicleVelocity` (m/s) could be used directly instead.
* **Pack voltage scales** are for Peri's pack as of December 2026: **35 cells in series, 2.45 to 4.45 V per cell**, so 85.75 to 155.75 V (gauges 80 to 160 V). Warning colours: red below 85.75 V (2.45 V per cell) or above 154 V (4.4 V per cell), orange below 98 V (2.8 V per cell); the cell voltage panels use the same levels per cell. The iESC 2026 recordings had 30 cells (about 126 V full); the 14 December 2026 car test read 148 to 150 V at 95 % charge (4.28 V per cell). If the pack changes, change these and **Battery, Minimum pack voltage, 35 × lowest cell** (lowest cell voltage x 35).
* **Battery, Temperatures (°C)** mixes the motor controller heatsink temperature with battery temperatures, on a 0 to 80 °C scale with their own limits (battery 43 / 55 °C, heatsink 70 / 75 °C). The heatsink limits follow the WaveSculptor22 datasheet (TRI88.003 ver 2): above 70 °C the controller reduces its motor current, down to 0 A at 80 °C. Check the battery limits against the cells' ratings.
* **Orion BMS profile of 15 December 2026** (`dbc/peri-WSC-2027/orion.dbc`, from `Orion_CANBUS_20261215_2.dbc`): the cell voltages (`HighCellVoltage`, `LowCellVoltage`) are now sent as **2 bytes**, so the cell voltage panels show real values. The profile before it sent them as 1 byte (at most 0.0255 V); the panels (Battery; Lowest cell voltage on Electrical) leave out readings below 1 V, so for recordings made with it they show "No valid data". Check on the car: the temperatures (now 2 bytes, decoded as signed), pack current (signed), pack power, and the new `FanSpeed`, `PackHealth` and `TotalPackCapacity` (all three confirmed by the track test of 16 December 2026; see orion.dbc). That test also found the state of charge (`PackSoc`) unreliable: see its comment in orion.dbc. All three Orion messages now come every 504 ms (pack summary 200 ms before).
* The BMS internal temperature (`InternalTemperature`) and the discharge current limit (`PackDcl`) are no longer sent, so the Battery temperature panels no longer show the BMS internal temperature.
* **Battery, thermistor expansion module row**: one query per thermistor for T0 to T39, Peri's 40 thermistors on 16 December 2026. If more are enabled on the module, add their queries to the two panels. The thresholds are those of the pack temperatures (43 / 55 °C). The module's summary to the BMS (`OrionThermistor/ThermistorModuleToBms`, type 1) is decoded but not shown: Peri's module sent none on 16 December 2026 (Ortus-T's did at iESC 2026). Not yet tried in Grafana with live thermistor data.

## Checks

The conversion was checked automatically against the DBC files of `PERI-DEVELOPMENT-TPB-1126`, and checked again on 15 November 2026 against those of `PERI-PRODUCTION`: each of the 64 queries in the four converted dashboards reads exactly one measurement the receiver writes, with fields that exist; no query scales an already-scaled value; every override and expression refers to something that exists; the NMEA to decimal degrees formula gives 54.909523 for 5454.5714 (the centre of the original map view); and the solar power formula was checked on recorded data (above).

Checked again on 6 December 2026 against the DBC files of `PERI-PRODUCTION` (with the status message signals `CanOverflows`, `MaxLoopTime` and `RadioDrops`): all the existing queries still read measurements and fields the receiver writes, and so do the new Telemetry Board queries (the `ERROR/...` measurements and their `ID` field are written by the receiver itself, see `Receiver/README.md`, InfluxDB schema).

On 13 December 2026 all the dashboards were imported into Grafana and run against a live InfluxDB with data from the car, and all of them work, including the map, the pattern `FROM` clauses and the queries that use InfluxQL subqueries (Session Distance (today), Amp-hours used today, and the status and GPS time lines of Messages received per second).

## Changes made

_The November 2026 entries were first generated from `.changes.json` by the conversion script, which is not kept in this folder; later changes were added by hand._

**Battery**

* PACK VOLTAGE: removed override for query 'Trit 22 Power', which does not exist
* Thermistor Value #1: removed: its measurement ('Thermistor Value #1') is not produced by either branch's decoder, so the panel could never show data
* Min Pack insta Voltage: added a description: assumes 30 cells in series

**Electrical**

* Set Speed: unit 'km/h' is not a Grafana unit id: now 'velocitykmh'
* Velocity: unit 'km/h' is not a Grafana unit id: now 'velocitykmh'
* Velocity: gauge range was 0 to 0, so the needle could not move: now 0 to 100 km/h, as on the Set Speed vs Velocity graph (the Set Speed gauge goes to 98 km/h)
* Set Speed vs Velocity: unit 'km/h' is not a Grafana unit id: now 'velocitykmh'
* Set Current vs Current: removed the second motor controller ("20") from this panel: Peri has one controller, and a sum with a series that has no data shows no data
* Set Current vs Current: override for 'Phase B Current 22.mean' now matches series 'Phase B Current 22'
* Set Current vs Current: unit 'A' is not a Grafana unit id: now 'amp'
* SoC: unit '%' is not a Grafana unit id: now 'percent'
* Motor Phase Currents: removed the second motor controller ("20") from this panel: Peri has one controller, and a sum with a series that has no data shows no data
* SoC + Pack Voltage: title says SoC but only pack voltage was plotted: added Pack SOC (%, left axis)
* Drive Power: fixed: controller 20 power used Bus Current 22 x Bus Voltage 20; now Bus Current 20 x Bus Voltage 20
* Drive Power: removed the second motor controller ("20") from this panel: Peri has one controller, and a sum with a series that has no data shows no data
* Drive Power: added unit: watt
* Min Cell: unit 'V' is not a Grafana unit id: now 'volt'
* Power Flow: removed the second motor controller ("20") from this panel: Peri has one controller, and a sum with a series that has no data shows no data
* Orion Power: description: battery power is negative while discharging
* Tritium 22 Power: added unit: watt
* Tritium 20 Power: removed: it only showed the second motor controller ("20"), which Peri does not have
* Solar Power and Orion Power: removed the second motor controller ("20") from this panel: Peri has one controller, and a sum with a series that has no data shows no data
* Solar Power and Orion Power: fixed: solar power was Orion power - controller power. Orion pack current (and so Orion power) is negative while discharging, so solar power = controller power + Orion power
* MotorTemperature22: unit 'C' is not a Grafana unit id: now 'celsius'
* Solar Power: removed the second motor controller ("20") from this panel: Peri has one controller, and a sum with a series that has no data shows no data
* Solar Power: fixed: solar power was Orion power - controller power. Orion pack current (and so Orion power) is negative while discharging, so solar power = controller power + Orion power

**Race Strategy**

* Last pack voltage: added unit: volt
* Average Pack Voltage: gauge min (130) was above max (90): swapped
* Pack Voltage and Odometer: override for 'Odometer 22.mean' now matches series 'Odometer 22'
* Pack Voltage and Odometer: override for 'Pack Inst. Voltage.mean' now matches series 'Pack Inst. Voltage'
* Motor Temp: override for 'Motor Temp 22.mean' now matches series 'Motor Temp 22'
* Controller Power : removed the second motor controller ("20") from this panel: Peri has one controller, and a sum with a series that has no data shows no data

**Race Engineer** (then named Race Engineer - WORKING)

* LOCATION: rebuilt: ESC 'location' measurement (decimal degrees) does not exist on this branch. Latitude and longitude now come from Telemetry/Latitude and Telemetry/Longitude, converted from NMEA ddmm.mmmm to decimal degrees in the query, signed by the N/S and E/W dashboard variables, and joined on time
* LOCATION: removed: query B (Motor Velocity 22, field 'value', which never existed), the field type conversion of non-existent fields 'last'/'last_1', marker size taken from the Time field, and a second OpenStreetMap layer on top of the base map
* LOCATION: map longitude default changed from W to E (Zolder, Belgium)

**December 2026**

* Grafana README: the dashboards have been run against a live InfluxDB (13 December 2026): "Not tested" is now "Checks"
* Telemetry Board: new dashboard (see [Telemetry Board dashboard](#telemetry-board-dashboard)), made by `build_telemetry_dashboard.py`
* Race Engineer LOCATION and the Telemetry Board position: read `Telemetry/GpsPosition` (signed decimal degrees) instead of converting `Telemetry/Latitude` and `Telemetry/Longitude` from NMEA; the N/S and E/W selectors are gone
* Race Engineer: added a "Telemetry board" row under the map, with the board health panels from the Telemetry Board dashboard. The map is unchanged
* Battery, Electrical, Race Engineer: refresh every 1 s (Battery was 500 ms; Electrical and Race Engineer had no auto refresh), so all five dashboards refresh every 1 s
* Gauges and stats (Battery, Electrical, Race Strategy) show the latest value: `last()` with no time grouping. They used to show the mean of the latest `$__interval` (30 to 90 s on a gauge with the 6 h time range), so speeds and currents barely moved
* AVG PACK VOLTAGE (Battery), Average Pack Voltage (Race Strategy) and Set Dial Current (AVG) (Electrical) are now the average over the dashboard's whole time range; they used to be the same as the latest value
* Pack voltage panels (Battery: AVG PACK VOLTAGE, PACK VOLTAGE, LAST PACK VOLTAGE; Race Strategy: Last pack voltage, Average Pack Voltage) read the Orion BMS's `PackInstVoltage` instead of the motor controller's DC bus voltage, so they show data while the motor controller is off. The power panels still use the bus voltage, with the bus current
* Race Strategy: Session Distance renamed Session Distance (today): the distance driven since local midnight, across motor controller restarts (the Tritium odometer restarts from 0 at each power-up; the increases are added up in 10 s steps). It used to show the odometer since the last restart
* Telemetry Board, Messages received per second: adds every message received per second (`FramesPerSecond`, recorded by the receiver in `Receiver/RadioLink` from December 2026); the status and GPS time lines are worked out from the time between messages instead of counts in 10 s steps, so the latest step no longer always dips
* `build_telemetry_dashboard.py` brought up to date: it now makes the GpsPosition Latitude and Longitude panels and the Bandwidth row, which had been added to the dashboard by hand, so running it no longer removes them
* Electrical: new "Motor controller (Tritium WaveSculptor)" row: error flags and limit flags (named, red / orange when set), with a state timeline of both; CAN transmit and receive error counts; DSP board temperature; 15 V supply; phase C current; phase currents B and C, and the motor controller's temperatures, over time
* Battery: new "Relays and energy" row: Orion relay state (as a number, with the usual Orion bit meanings in its description, to be confirmed for Peri's BMS profile), and over time; amp-hours drawn by the motor controller today, across restarts (DcBusAmpHours increases added up in 10 s steps, like Session Distance (today))
* Race Strategy: new "Energy, distance and driver" row: amp-hours today; odometer and amp-hours since the motor controller's last power-up, and over time; driver set current; relay state; driver set speed and set current over time
* All five dashboards: default time range the last 5 minutes (was 6 hours; Telemetry Board 15 minutes), refreshing every 1 s. Panels that summarise the time range (the averages on Battery, Electrical and Race Strategy, the peaks and totals on Telemetry Board and Race Engineer, the map's track) now cover 5 minutes unless a longer range is chosen in the time picker; Session Distance (today) and Amp-hours used (today) always cover today
* All dashboards: every panel title gives its unit and source (`Name (unit) – Source`), and legend entries their source; the old series names with "22" (from the two-controller setup) are gone; units added where they were missing (Solar and battery power, Motor temperature over time)
* Electrical: Drive Power and Tritium 22 Power merged into one Motor controller power gauge (they showed the same value); Power Flow no longer shows the same series twice; GPS speed gauge beside Velocity, and GPS speed added to the speed graph
* Race Engineer: Velocity (motor controller) and GPS speed beside the map
* Race Strategy: every graph has the current value of what it plots on its left (new: Odometer now, Motor controller power now); rearranged into a 24 x 24 grid with no gaps, and the "Energy, distance and driver" row heading removed
* Race Engineer map: the last 300 GPS fixes (light purple) joined by a light blue line, the latest fix in red, zoomed to fit them; it used to plot every point in the time range, averaged per pixel, in dark purple, over a fixed view of Durham
* Telemetry Board: new "Laptop clock vs GPS time" row: the laptop clock minus GPS time, now and over time (`LaptopClockOffsetSeconds` in `Receiver/RadioLink`, recorded by the receiver from December 2026)
* Race Engineer: renamed from "Peri - Race Engineer - WORKING" (file `Peri - Race Engineer - WORKING.json`); the UID is unchanged, so importing it with **Overwrite** replaces the old one in Grafana
* Weather: new dashboard (see [Weather dashboard](#weather-dashboard)), made by `build_weather_dashboard.py`, from the forecast the receiver fetches from Open-Meteo every minute, with rain maps around the car (now, +30 min, +1 h, +2 h)
* Checked against the 14 December 2026 car test: pack voltage gauges and graphs (Battery, Electrical, Race Strategy) rescaled for 35 cells at 2.45 to 4.45 V (80 to 160 V, red below 85.75 V or above 155.75 V, orange below 105 V); they stopped at 130 to 135 V, for the old 30-cell pack, so the 150 V pack read off the scale. Minimum pack voltage is now 35 × lowest cell, on the same scale (it was 30 ×, on 0 to 100 V with red below 20 V). Cell voltage gauges use the same per-cell colours (2.45 / 3.0 / 4.45 V). Highest and Lowest cell voltage gauges: one query each (each had the same query twice, labelled Mean and Absolute). Cell voltage spread to 3 decimals (it showed 0.0 V). All cell voltage panels leave out readings below 1 V, so they show "No valid data (Orion sends cell voltages as 1 byte)" instead of meaningless values until the Orion profile sends 2 bytes. Temperatures bar gauge: absolute limits, 45 / 55 °C for the battery and 70 / 85 °C for the heatsink, on 0 to 80 °C (it turned orange at 28 °C: 70 % of 0 to 40). Electrical: Battery power gauge −2000 to 2000 W, orange while discharging and green while charging, and Solar power gauge 0 to 2000 W (both turned red above 80 W); motor controller error flags 128 (desaturation fault) and 256 (motor over speed) named. Motor temperature (Electrical gauge; Race Strategy gauge and graph): the same limits everywhere, yellow from 90 °C, orange from 103 °C, red from 135 °C, on 0 to 150 °C (Electrical warned at 85 / 135 °C, Race Strategy at 90 / 103 °C with its gauge stopping at 135 °C)
* Motor power limits from the track test of 16 December 2026 (cruising took about 2 kW and peaks reached 3.7 kW, so the old 1,800 W limit was red most of the time): the motor's maximum is now **5 kW**. Electrical, Motor controller power gauge and graph scaled −1000 to 5000 W (were −1000 to 2000 W); they and Race Strategy's Motor controller power stat and graph are orange from 4000 W and red from 4500 W (were 1500 / 1800 W). Electrical, Phase B current gauge red from 75 A (was 80 A, the motor's maximum). Battery temperature warning 43 °C, as the driver controls (Temperatures bar gauge orange, Cell temperatures graph red, and the thermistor module panels; was 43.5 °C). Electrical, Battery power gauge scaled −5000 to 5000 W, as its description already said (it was −2000 to 2000 W, so the 3.7 kW peaks went off the scale)
* Motor controller heatsink limits from the WaveSculptor22 datasheet (TRI88.003 ver 2) (Battery, Temperatures): orange from 70 °C, where the controller starts reducing its motor current, and red from 75 °C (was 85 °C, above the 80 °C at which it is down to 0 A).
* Telemetry Board and Race Engineer, CAN overflows (per minute) showed "No data" with an error at the track test of 16 December 2026 (issue #74): it divided by `$__range_s`, which Grafana 11.2 does not fill in for this InfluxDB query, so InfluxDB received it unchanged as a query parameter it did not have. It now adds up the overflows in each minute and averages those minutes (an InfluxQL subquery, `GROUP BY time(1m) fill(none)`), so it needs no Grafana variable; minutes in which the board sent no status messages (car off) are left out instead of counting as 0.
* Radio loss (issue #75): the Radio drops stat (Telemetry Board and Race Engineer) and graph (Telemetry Board) stayed at 0 at the track test of 16 December 2026 while 18 % of the board's messages were lost over the radio (comparing the car's SD card with the radio log, `tools/compare_bins.py`). They showed the board's Radio Drops status byte, which counts only messages the board left out because its own radio send queue was full, not losses in the XBee or over the air. The stat is now **Radio loss (%)**, estimated from the status messages received (sent every 500 ms, so the share received is 500 ms over the average time between them, leaving out gaps of 60 s or more): 18.2 % for the run in which comparing the logs found 18.3 %. Orange from 5 %, red from 20 %. The graph shows the radio loss as a line and the board's queue drops as bars on a right-hand axis. Made by `build_telemetry_dashboard.py`.
* Race Engineer, Location – GPS (issue #77): the map zoomed out to the whole world (centre 0, 0) whenever the selected time range held no GPS fixes, e.g. with the car off or the GPS without a fix for the default 5 minutes, because its queries only read fixes within the time range and a map set to fit its data has nothing to fit. It now reads the last 300 fixes up to the end of the time range from up to a day before (`time <= ${__to}ms AND time > ${__to}ms - 1d`), so it keeps showing the car's last trail and last known position. New **Time since last GPS fix** stat beside the map, in seconds, green under 10 s, orange from 10 s and red from 60 s (and red with "No fix for 5 min" when there has been none in the last 5 minutes), so a last known position is not taken for a current one. It counts the fixes in each second of the last 5 minutes and, with Grafana transformations (sort newest first, row index, filter by value), shows how many seconds back the latest one was; Velocity and GPS speed are slightly shorter to make room, and the map keeps its size.
* Race Strategy, speeds (issue #78): a new top row, with the other panels moved down unchanged. Velocity now (motor controller, 0 to 100 km/h, orange from 80, red from 90 km/h); a graph of velocity, GPS speed and set speed (as on Electrical); GPS speed now; Top speed; Average speed while moving (above 2 km/h) and Average speed including stops, both over the selected time range. The dashboard had only the set speed before.
* Fixes from the track test of 16 December 2026: Electrical, Motor controller power over time showed "No data" (its power expression was referred to as `$Trit_22_Power` by a second, hidden expression; that one is removed and the power expression renamed `ControllerPower`, as on Race Strategy); Electrical, Solar power showed the motor controller power as a second gauge (now hidden, used only to work out the solar power); Electrical, Error and limit flags over time and Weather, Weather showed "-∞+" instead of the flag and weather names (a state timeline coloured by thresholds shows the threshold band instead of the value mappings when it merges equal values: they are now coloured by their mappings, with unlisted error flags red and limit flags orange); Battery, Highest and lowest cell voltage, Cell temperatures and Charge current limit and pack power legends show the last value received (`lastNotNull`), not "No valid data" when the newest interval is empty
* Checked against the driver controls code (DriverControlsCode, `BWSC2027` branch, December 2026). Battery warning levels: cell voltages orange below 2.8 V and red above 4.4 V per cell (were 3.0 V and 4.45 V), pack voltages orange below 98 V and red above 154 V (were 105 V and 155.75 V); battery temperature 43.5 °C (Temperatures bar gauge orange, Cell temperatures graph red; was 45 °C). The driver controls' own battery warning is still below 2.75 V or above 4.45 V per cell, or above 45 °C. (Since changed, and flashed to the car: the driver controls now warn below 2.8 V or above 4.4 V per cell, or above 43 °C, reading the December 2026 Orion layout; DriverControlsCode commit fa684f7.) Electrical Set dial current gauges 0 to 130 % (the dial reaches 100 % at an analogue reading of 800 of 1023, so it can read up to 128 %; the motor current sent is capped at 100 %). Race Strategy Set speed gauge 0 to 140 km/h (the speed dial can set up to about 138 km/h). In the DBC: dial current range to 1.28, power command (0x102) sent every 100 ms and the dial message (0x500) every 1 s
* Limits set from normal running in the 14 December 2026 car test and Peri's motor (a Marand solar car motor, 1,800 W and 80 A maximum). Telemetry Board and Race Engineer: CAN overflows stat is now per minute over the time range (orange from 4, red from 10; it was a total, red from 1, so it was always red); Longest loop stat and graph orange from 30 ms and red from 50 ms (were 10 / 20 ms, which normal SD card writes of up to 20 ms always reached); Radio bandwidth and CAN bus load graphs use the same limits as their stats (70 / 90 % of the serial line's 92.16 kbit/s, 50 / 70 % of the 125 kbit/s CAN bus) instead of 10 / 20. Electrical: Set dial current gauges 0 to 125 %, yellow from 90 % (was from 64 %, below the normal 66 % median); Phase B current gauge 0 to 100 A, yellow from 60 A, red from 80 A (was yellow from 30 A, which normal driving reached), and the phase B axis on the set dial current graph to 100 A (was 62.5 A); Motor controller power gauge −1000 to 2000 W, blue below 0, orange from 1500 W, red from 1800 W, and its graph −1000 to 2000 W (both were ±5000 W); Battery power gauge −2000 to 2000 W; speed graph thresholds in order (orange 80, red 90 km/h). Race Strategy: Motor controller power stat and graph orange from 1500 W, red from 1800 W (were red from 8000 W); Set speed gauge 0 to 100 km/h (red from 80); Session Distance (today) no longer turns red at 80 km
* Battery, for the December 2026 Orion BMS profile: Temperatures and Cell temperatures no longer show the BMS internal temperature (no longer sent); new Charge current limit and Pack power stats beside the state of charge graph; new "Which sensors and cells" row with the hottest and coldest temperature sensor, the highest and lowest cell, and the charge current limit and pack power over time. The cell voltage panels (Battery, Electrical) say in their descriptions that the profile sends cell voltages as 1 byte
* Orion pack current and pack power labelled **(-ve = discharging/driving)**: Electrical's Battery power gauge (title and value), the battery power line of "Solar and battery power", and the pack current queries behind them; Battery's Pack power stat and the pack power line of "Charge current limit and pack power", whose right axis can now go below 0. New **Pack current (A) (-ve = discharging/driving)** stat and graph on Battery, above the "Relays and energy" row (orange while discharging, green while charging). Pack power is now decoded signed (dbc/orion.dbc), so a discharge shows as negative instead of about 25 kW
* Race Strategy and Race Engineer: flags added on the laptop drawn as lines on the graphs (see [Flags](#flags))
* Battery: new **Thermistor expansion module** row at the bottom, from the Orion thermistor expansion module (decoded from December 2026, [dbc/peri-WSC-2027/orion-thermister-expansion.dbc](../dbc/peri-WSC-2027/orion-thermister-expansion.dbc)): the module's lowest and highest temperature, its hottest and coldest thermistor, thermistor faults, each thermistor's latest temperature (bar gauge, T0 to T39) and each thermistor over time (graph, 40 lines, legend sorted by maximum). Each thermistor is a query on `OrionThermistor/ThermistorGeneral` with `"ThermistorId" = n`, leaving out readings with the thermistor's fault bit set
* Telemetry Board, Bandwidth row: radio bandwidth now in kbit/s like the CAN bus load (was kB/s), and both in kbit/s of 1000 bits, the unit the rest of the documentation uses (the CAN bus is 125 kbit/s; it was shown as 122.07 kbit/s of 1024 bits). The receiver still stores kB/s of 1024 bytes and kbit/s of 1024 bits, so the queries multiply by 8.192 and 1.024, and older recordings show correctly. Limits unchanged: the serial line's 11,520 bytes/s is 92.16 kbit/s

**All dashboards**

* HighCellVoltage: removed the dashboards' own scaling (/10000): the receiver now stores HighCellVoltage already scaled (dbc/orion.dbc)
* LowCellVoltage: removed the dashboards' own scaling (/10000): the receiver now stores LowCellVoltage already scaled (dbc/orion.dbc)
* PackCurrent: removed the dashboards' own scaling (/10): the receiver now stores PackCurrent already scaled (dbc/orion.dbc)
* PackInstVoltage: removed the dashboards' own scaling (/10): the receiver now stores PackInstVoltage already scaled (dbc/orion.dbc)
* PackSoc: removed the dashboards' own scaling (*0.5): the receiver now stores PackSoc already scaled (dbc/orion.dbc)

* Queries rewritten for this branch's measurements and fields (see the mapping table), as raw InfluxQL.
* Data source set to an import-time choice (`${DS_INFLUXDB}`) instead of the ESC Grafana's data source ID `fdx3aaap0s5q8c`.
* Exported Grafana metadata removed; dashboard ID cleared and new UIDs (ending `-peri`), so they import as new dashboards.
* Titles start `Peri - `, tagged `peri` and `PERI-PRODUCTION`.
