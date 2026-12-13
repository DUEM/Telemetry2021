# ESC 2026 Grafana dashboards

_The four Grafana dashboards used at ESC 2026, exported from the team's Grafana on the race laptop (folder "ESC 2026", last changed 9 to 18 September 2026). They read the InfluxDB data written by this branch's receiver, [`Live-Telem-05-09-2024-WIP.py`](../Receiver/Live-Telem-05-09-2024-WIP.py)._

| File | Dashboard | Panels |
|---|---|---|
| `export_Battery_edwke5crkkzcwd-ESC-2026.json` | Battery | Pack voltage (average, last, minimum), SOC, cell voltages (high, low, delta), temperatures |
| `export_Electrical_fdx5t6iywuf40a-ESC-2026.json` | Electrical | Set speed and velocity, set and actual current, phase currents, SOC and pack voltage, Orion and motor controller power, solar power, motor temperature |
| `export_Race Strategy_fdx5pgrjen7k0d-ESC-2026.json` | Race Strategy | Pack voltage, session distance, odometer, set speed, motor temperature, controller power |
| `export_Race Engineer - WORKING_bdx5pnoxbp43kc-ESC-2026-TPB.json` | Race Engineer - WORKING | Map of the car's GPS position |

They are kept as exported, unchanged.

## What they read

This branch's receiver writes **one InfluxDB measurement per signal**, named as in [`CAN-decode-sheet.csv`](../Receiver/CAN-decode-sheet.csv), with the value in the field `Float_value` (see the InfluxDB schema in [Receiver/README.md](../Receiver/README.md)). The dashboards query those names, for example `Pack SOC`, `Pack Inst. Voltage`, `Pack Current`, `LowCellVoltage`, `HighCellVoltage`, `Bus Voltage 22`, `Motor Velocity 22`, `Motor Temp 22`, `Odometer 22`, `Driver Set Speed 22`, and the GPS position in the `location` measurement.

The values are stored raw, so the dashboards apply the scaling themselves (e.g. pack voltage / 10, cell voltage / 10000, SOC x 0.5).

They **do not work with the `PERI-PRODUCTION` receiver**, which writes one measurement per CAN message with the values already scaled. Converted copies for that branch are in [`Grafana/` on PERI-PRODUCTION](https://github.com/DUEM/Telemetry2021/tree/PERI-PRODUCTION/Grafana), whose README lists every change.

## Importing

The files are Grafana **API exports**: the dashboard is inside a `"dashboard"` object, next to Grafana's `"meta"` data. They also refer to the race laptop's InfluxDB data source by its ID, `fdx3aaap0s5q8c`, which does not exist on another Grafana.

To import one into another Grafana (needs `jq`):

1. In Grafana, open **Connections → Data sources → InfluxDB** (the one reading the `DUSCiESC` database) and copy its UID from the address bar (`.../datasources/edit/<UID>`).
2. Extract the dashboard and point it at that data source:
   ```shell
   jq --arg ds "<UID>" '.dashboard | .id = null
       | walk(if type == "object" and .uid == "fdx3aaap0s5q8c" then .uid = $ds else . end)' \
       "export_Battery_edwke5crkkzcwd-ESC-2026.json" > battery.json
   ```
3. In Grafana, go to **Dashboards → New → Import**, upload `battery.json` and click **Import**.

On the race laptop itself, where the data source exists, step 2 only needs `jq '.dashboard | .id = null'`.

## Known problems

These are as they were used at ESC 2026. The PERI-PRODUCTION copies fix them:

* **Solar power has the wrong sign.** It is calculated as Orion power − controller power, but the Orion BMS reports pack current negative while discharging, so solar power is controller power + Orion power.
* **A second motor controller ("20").** It is in Phase Currents, Drive Power, Power Flow, Controller Power, the solar power panels and the "Tritium 20 Power" gauge. Its series are empty if the car has one controller, and a sum that includes an empty series shows no data. In Drive Power, controller 20's power also uses Bus Current 22 instead of Bus Current 20.
* **"Thermistor Value #1"** (Battery) reads a measurement the receiver never writes, so it never shows data.
* **Display problems:**
  * several units are not Grafana unit IDs (`km/h`, `A`, `V`, `C`, `%`), so they are not shown;
  * the Velocity gauge's range is 0 to 0, so its needle cannot move;
  * the Average Pack Voltage gauge has its minimum (130) above its maximum (90);
  * several series overrides do not match their series (e.g. `Motor Temp 22.mean`);
  * "SoC + Pack Voltage" plots only the pack voltage.
* **Race Engineer map:**
  * it opens centred on Durham (54.91 N, 1.48 W), so at Zolder it must be moved to the circuit;
  * its query has `mean(...) IS NOT NULL` in the `WHERE` clause, and InfluxQL does not normally accept functions there. If the map shows no data, remove that condition.
