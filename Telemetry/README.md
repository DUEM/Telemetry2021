# Telemetry board firmware (on vehicle)

This Arduino firmware runs on the vehicle telemetry board. It started from the firmware on the [`LEGACY-ESC-CODE`](https://github.com/DUEM/Telemetry2021/tree/LEGACY-ESC-CODE/Telemetry) branch and uses the same CANApi submodule commit (`8d050b1`, the `CanApiv04` API) and the same radio frame format, so both branches' receivers can read its frames. It has since gained a radio send queue, CAN reception fixes, the NMEA log, the board health status bytes, GPS time at start-up and the GpsPosition message (0x0FB, defined in [GpsPosition.hpp](GpsPosition.hpp), not in CANApi), all described below, which `LEGACY-ESC-CODE` does not have. It no longer sends the separate Latitude and Longitude messages (0x0F8, 0x0F9), so an `LEGACY-ESC-CODE` receiver gets no position from it. The branch [`PERI-DEVELOPMENT-OF-2026-the-big-refactor`](https://github.com/DUEM/Telemetry2021/tree/PERI-DEVELOPMENT-OF-2026-the-big-refactor) has newer firmware updated to CANApi v1.0-beta.4, which has **not** been merged into this branch.

It relays every CAN message it receives (`PROCESS_ALL_MSG` in [UseMsgList.hpp](UseMsgList.hpp)) over the XBee radio and logs it to the SD card. It also:

* adds GPS messages: time and fix (sent once the GPS has the time, with or without a position fix, as soon as the GPS second's RMC sentence arrives, every `gps_update` ms rounded to whole seconds: see [GPS time](#gps-time); its `GpsFix` field says which), and speed and angle, position (latitude and longitude in one message, GpsPosition 0x0FB, signed degrees × 10^7), altitude and satellites (sent only with a fix)
* adds a periodic system status message
* sends the MPPT poll requests (0x711, 0x712) onto the CAN bus every `mppt_update` ms, and also logs them and sends them over the radio

## CAN reception

In `setup()`, `setupCAN()` resets the MCP2515 and then sets the bit rate and normal mode again ([Telemetry.ino](Telemetry.ino)). The reset turns on rollover from receive buffer 0 to receive buffer 1 and clears the acceptance masks and filters, so the controller can hold two frames while the board is busy. Each pass of `loop()`, `readCAN()` reads every frame waiting in the two buffers, up to 8, so that a long burst cannot hold up the GPS, SD card and status work. Each frame is built in one buffer, added to the SD card log buffer in RAM (see [SD card](#sd-card)), and put in a 512-byte radio send queue (`sendMessage` in [SendMessage.cpp](SendMessage.cpp)). `serviceXBee()`, called by `sendMessage()` and on every pass of `loop()`, moves queued bytes to the XBee serial port only as fast as its 64-byte send buffer has room, so the board never waits for the radio. Before the queue, each 18-byte frame took 1.6 ms to send at 115200 baud, and during a burst of CAN frames (about 1 ms apart) the board waited for the serial port while the MCP2515 dropped frames: about 20% of some WaveSculptor messages were missing from both the SD card log and the radio. The queue holds about 28 frames. If it is ever full, the new frame is left out of the radio stream (it is still on the SD card) and counted in the status message. `CANHandler` (CANApi) keeps its MCP2515 object private, so the firmware uses a second handle on the same chip, `canController`, for the reset and for checking for waiting frames.

## Hardware

| Item | Connection |
|---|---|
| Board | Arduino **Mega 2560** |
| CAN controller | MCP2515, SPI chip select pin **10** (CAN bus runs at **125 kbit/s**) |
| SD card | SPI chip select pin **12** |
| GPS (Adafruit) | `Serial1` |
| XBee radio | `Serial2` @ **115200** baud |
| USB debug serial | `Serial` @ **230400** baud |
| Status LEDs | pins 35, 37, 39 (3-bit setup progress code, all off when setup is complete) |
| Sleep / flag inputs | pins 33 / 22 (input pull-up) |

## Building and uploading

These steps use Arduino IDE 2. The commands are for Linux (written for openSUSE Tumbleweed; other distributions are similar); on Windows or macOS, install the IDE from <https://www.arduino.cc/en/software> and carry on from step 3.

1. **Get the code, including the CANApi submodule:**
   ```shell
   git switch PERI-PRODUCTION
   git pull origin PERI-PRODUCTION
   git submodule update --init
   ```
   If `src/CANApi/` is empty, the build fails because `CanApiv04.hpp` cannot be found.

2. **Install Arduino IDE 2**, either as an AppImage or with Flatpak:
   * AppImage: download the Linux 64-bit AppImage from <https://www.arduino.cc/en/software>. It needs FUSE 2 (`libfuse2` on openSUSE; `libfuse2t64` or `libfuse2` on Ubuntu and Debian):
     ```shell
     sudo zypper install libfuse2
     chmod +x ~/Downloads/arduino-ide_*_Linux_64bit.AppImage
     ~/Downloads/arduino-ide_*_Linux_64bit.AppImage
     ```
   * Flatpak:
     ```shell
     flatpak install flathub cc.arduino.IDE2
     flatpak run cc.arduino.IDE2
     ```

   To upload, your user must be allowed to use serial ports. On Linux, add yourself to the `dialout` group (`sudo usermod -aG dialout $USER`), then log out and back in; check with `groups`.

3. **Install the Mega 2560 board package:** **Tools → Board → Boards Manager**, search for **Arduino AVR Boards** and install it (the IDE usually offers it on first start).

4. **Install the libraries:** **Tools → Manage Libraries**. If the IDE asks to install dependencies, click **Install All**.

   | Search for | Install | Used for |
   |---|---|---|
   | `Adafruit GPS` | **Adafruit GPS Library** by Adafruit | `Adafruit_GPS.h` |
   | `ArduinoJson` | **ArduinoJson** by Benoit Blanchon, version **6.21.x** (choose it in the version list, not 7.x) | reading `config.txt`; the code uses the version 6 `DynamicJsonDocument` |
   | `autowp-mcp2515` | **autowp-mcp2515** by autowp | `mcp2515.h`, the MCP2515 CAN controller, used by CANApi and by `setupCAN()` / `readCAN()` |
   | `SD` | **SD** by Arduino | normally already installed |

5. **Open and compile:**
   1. **File → Open** `Telemetry2021/Telemetry/Telemetry.ino`. Open it from there: the sketch's folder must be called `Telemetry`, and the IDE compiles `src/CANApi` from inside it.
   2. **Tools → Board → Arduino AVR Boards → Arduino Mega or Mega 2560**, and check that **Tools → Processor** is **ATmega2560**.
   3. Click **Verify** (the tick). At the end, check the line `Global variables use … bytes`: the Mega has 8,192 bytes of RAM, and much more than about 6,000 used by global variables leaves too little for the stack.

6. **Upload:** connect the board by USB, choose its port in **Tools → Port**, and click **Upload** (the arrow). The port is usually `/dev/ttyACM0` for a genuine Mega, or `/dev/ttyUSB…` for a clone. Do not pick the XBee's port by mistake, which is also a `/dev/ttyUSB…`: `ls /dev/ttyACM* /dev/ttyUSB*` before and after plugging the board in shows which is which.

7. **Optional, for bench debugging only:** turn on `DEBUG` in [SerialDebugMacros.hpp](SerialDebugMacros.hpp) (debug messages, including every GPS NMEA sentence) and/or `LOG_TO_SERIAL` in [SendMessage.cpp](SendMessage.cpp) (a hex copy of every transmitted frame), upload, and open the Serial Monitor at 230400 baud. Both are **off** by default: printing over USB slows the board down enough that it loses CAN messages, so turn them off again before using the car.

### If the build or upload fails

| Error | Fix |
|---|---|
| `CanApiv04.hpp: No such file or directory` | The CANApi submodule is empty: run `git submodule update --init` at the top of the repository (step 1). |
| `mcp2515.h: No such file or directory` | Install **autowp-mcp2515** (step 4). |
| `DynamicJsonDocument` errors or deprecation warnings | ArduinoJson 7 is installed: install 6.21.x instead (step 4). |
| `Permission denied` opening the port | Add yourself to the `dialout` group, then log out and back in (step 2). |
| No port listed (Flatpak) | Use the AppImage instead, or allow the Flatpak access to devices (e.g. with Flatseal). |

### From the command line instead

[arduino-cli](https://arduino.github.io/arduino-cli/) builds and uploads without the IDE. From the top of the repository:

```shell
arduino-cli core install arduino:avr
arduino-cli lib install "Adafruit GPS Library" "ArduinoJson@6.21.5" "autowp-mcp2515" "SD"
arduino-cli compile --fqbn arduino:avr:mega Telemetry
arduino-cli upload  --fqbn arduino:avr:mega -p /dev/ttyACM0 Telemetry
```

## SD card

Copy [config.txt](config.txt) to the **root** of the SD card. It is JSON, and all times are in milliseconds:

| Key | Meaning | In the supplied `config.txt` | Default if the file can't be read |
|---|---|---|---|
| `gps_update` | Interval between GPS CAN messages, rounded to whole GPS seconds (anything under 1500, including 0, is every second, the most the GPS module gives) | 1000 | 2000 |
| `sd_update` | Interval between SD card flushes | 10000 | 2000 |
| `status_update` | Interval between system status messages | 500 | 500 |
| `mppt_update` | Interval between MPPT polls | 1000 | 1000 |
| `gps_nmea_log` | `1`: record the raw GPS NMEA stream in `YYMMDDNN.GPS` (see below); `0`: don't | 1 | 1 |

If the file is present, any key missing from it is read as **0**, except `gps_nmea_log`, which is **1** (on) if missing. The firmware reads `config.txt` into a 384-byte buffer that must hold every key and value in it: if you add many keys (any other key is ignored) and the file no longer fits, the whole file is ignored and the defaults are used. This does not show in the status message: "Loaded Config" is set to `0xBB` (using defaults) but then replaced by the log file number when the log file opens, before the first status message is sent (unless no log file name was free). Wrong intervals (e.g. GPS messages every 2 s instead of 1 s) are the sign; turn on `DEBUG` to see the parse error.

Each power-up creates a new log file `YYMMDDNN.BIN` (GPS date, plus a counter `NN` from 00 to 99; the SD library stores file names in upper case). It uses the same binary frame format as the radio link. `NN` is the first number for which neither `YYMMDDNN.BIN` nor `YYMMDDNN.GPS` exists; if all 100 are taken, nothing is logged, so clear old files off the card.

Alongside it, `YYMMDDNN.GPS` (same name) records the raw NMEA stream from the GPS module, every byte as received, before parsing, unless `gps_nmea_log` is `0` in `config.txt`. It is plain text and opens in any NMEA or GPS tool. At start-up the board waits up to 3 s (`GPS_TIME_WAIT_MS` in [SensorInputs.hpp](SensorInputs.hpp)) for the GPS to report the date, before opening the files. With a working backup battery in the GPS module it keeps the time while the car is off and reports it within about a second, without needing a fix. If it has no date by then (e.g. a flat or missing battery), both files are named `000000NN`.

### When the SD card is written

The MCP2515 CAN controller holds only two received frames, and its interrupt pin is not wired, so `loop()` must read it at least every 2 ms or so while a burst of CAN frames is arriving (at 125 kbit/s a frame takes about 1 ms). A write to the SD card can take several ms. Until December 2026 each frame was written to the card as it arrived, so a block write often happened in the middle of a WaveSculptor burst: about 3% of CAN frames were lost on the car in the 12 Dec 2026 bench test (4 to 16% of the WaveSculptor messages 0x304 to 0x30E), on both the SD card and the radio. The older firmware in the iESC 2026 and WSC 2023 SD card logs lost far more: about 30% of all WaveSculptor frames, and over 85% of some (0x305, 0x308, 0x30B, 0x30E), so those logs have big gaps in these messages.

So both files are now collected in RAM (1.5 kB for `.BIN`, about 1 s of frames; 1 kB for `.GPS`, about 7 s) and written to the card in whole 512-byte blocks by `serviceSDLogs()` ([SD.cpp](SD.cpp)), called on every pass of `loop()` after `readCAN()`. A block is only written:

* when no CAN frame has been read for 10 ms (`CAN_QUIET_MICROS` in [Telemetry.ino](Telemetry.ino)). The longest gap inside a WaveSculptor burst is about 8 ms, and the bursts are 40 to 200 ms apart, so a write starts after a burst has finished. A single frame arriving during a write fits in the MCP2515; and
* when the card has finished storing the previous block.

The exception: once a flush has waited more than 2 s for a quiet moment, `serviceSDLogs()` stops waiting for one, and writes a pending block and the flush even in the middle of a CAN burst (only the card must be ready). The SD library's `availableForWrite()` returns 0 while the card is busy, and also puts the file in non-blocking mode: a block write then sends the 512 bytes (about 1 ms) and returns without waiting for the card to store them, while the board carries on reading CAN frames.

The library decides whether the card is busy from the first byte the card sends after it is selected. On the car that byte is wrong (`0x3F`, not `0xFF`) even when the card is free, so `cardReady()` selects the card and throws one byte away before asking. Without this the card always looked busy, every block waited until the buffer was full, and the flush never ran. Bench test, 13 Dec 2026 (car stationary): CAN overflows fell from about 102 to 1 or fewer per minute, and lost WaveSculptor frames from 5.8% to 0.03% or less.

One block is written per pass of `loop()`. The flush every `sd_update` ms, which saves both files' sizes in the card's directory, also waits for a quiet moment (at most 2 s). If a buffer ever fills before a quiet moment comes, a block is written straight away, as before; with `DEBUG` on, these are printed after each status message. Replaying the CAN timing of the 12 Dec 2026 bench log, the old firmware's block writes overlapped a burst about 650 times in 8 minutes (the board reported 538 CAN overflows), and the new writes none, with at most 761 bytes waiting.

Whole blocks also keep the two files out of each other's way. The SD library has a single 512-byte block cache shared by all open files, and a write of less than a whole block goes through it: switching the cache between the two files costs a block write and a block read on the card, a few ms each. A whole, block-aligned 512-byte write bypasses the cache, and the files' lengths are always a multiple of 512.

As a result, the data still in RAM is lost when the power goes: up to about 1 s of CAN frames (the radio still has them) and up to about 7 s of NMEA, and each file's size on the card lags by up to that much. Set `gps_nmea_log` to `0` if you do not need the NMEA log (e.g. on race days) and want the SD card to do as little as possible.

## GPS time

Once a second the GPS module sends a GGA sentence (altitude, satellites) then an RMC sentence (time, date, fix, speed), at 9600 baud. The board sends the GPS messages (TimeAndFix, and the position messages with a fix) as soon as an RMC sentence has been parsed, every `gps_update` ms rounded to whole GPS seconds (`gpsUpdateSeconds()` in [SensorInputs.cpp](SensorInputs.cpp)): with 1000 every GPS second, with 2000 every other one, and so on. The time in TimeAndFix is in whole seconds, so it is then always about the same age when sent: the GPS module's output delay, about 150 ms to receive the two sentences at 9600 baud, and up to one pass of `loop()` (usually under 20 ms). This relies on the module's fix times being on whole seconds, which they are once it has settled: in the 16 December 2026 NMEA logs, within 13 s of power-up (before that they have a fraction of a second, e.g. `115538.565`, which TimeAndFix does not carry).

Firmware before 21 December 2026 sent the GPS messages on a timer of their own, every `gps_update` ms (strictly, every `gps_update` + 1 ms, as the timer tests `>`), not lined up with the GPS second. The time it sent was then 0 to 1 s old, drifting slowly as the timer slid through the GPS second, and where the timer crossed the start of a second it flickered by a whole second from one message to the next (290 times in the 8 SD card logs of the Nissan track test, 16 December 2026). The receiver smooths this out (see [Receiver/README.md](../Receiver/README.md#timestamps)), but can then be no closer than about ±0.5 s.

**The GPS module stays at 9600 baud.** A faster rate (the module can do up to 115200 with `PMTK251`) would not make the time more accurate: the only gain is that the RMC sentence arrives sooner after the GPS second, but by the same amount every second, which is a fixed offset, not an error that varies. It would also make lost NMEA more likely. The board reads `Serial1`, whose receive buffer holds 64 bytes, once per pass of `loop()`, so a pass longer than the time the buffer takes to fill loses characters if the GPS is sending then. At 9600 baud the buffer fills in about 67 ms, and in the 16 December 2026 logs only 3 of 35,204 NMEA sentences failed their checksum. At 115200 it fills in about 6 ms, and passes of `loop()` longer than that (CAN bursts, SD card writes) happened in 9% of the status intervals, against 0.03% for 67 ms. A faster rate would also need code to find the module's current rate at start-up, as it keeps the setting on its backup battery. It would only be worth it for more frequent position updates (5 or 10 a second, which need more than 9600 baud), with a larger `Serial1` buffer.

## Radio frame format

```
[millis 4B, little-endian][CAN ID 2B, big-endian][DLC 1B][data, DLC bytes][CRC16 2B, big-endian][0x7E]
```

Only the lowest 16 bits of the CAN ID are sent, so 29-bit extended IDs (e.g. from the Orion thermistor module) arrive truncated.

The CRC is AVR `_crc16_update` with initial value `0xFFFF`, calculated over the millis, CAN ID, DLC and data bytes. `0x7E` is not escaped inside frames. See [SendMessage.cpp](SendMessage.cpp) and [Receiver/README.md](../Receiver/README.md).

## System status message (CAN ID 0x111)

The bytes are, in order (counting from 0): Power, Writing to SD, GPS Time Obtained, Loaded Config, Flag, CAN Overflows, Max Loop Time and Radio Drops.

"Writing to SD" and "GPS Time Obtained" use these values:

* `0xFF`: good
* `0xAA`: bad
* `0xBB`: using defaults
* `0x00`: unknown

"Power" is `0xFF` while the board starts up, then the state of the sleep input (pin 33), which is wired to the dashboard power on the vehicle: `1` car on, `0` car off. It is set from the input in the first loop after start-up (so `0xFF` is only seen in the status message sent at the end of start-up), then changes whenever the input changes. Firmware before 12 December 2026 only set it when the input changed, so if the car was off at start-up it stayed `0xFF` until the input first changed. "Flag" is the state of the marker flag input (pin 22), `0` or `1`, wired to the telemetry flag switch on the driver's dashboard so the driver can mark a moment in the data. The input has a pull-up and reads `1` whenever the switch is not used (as in every log so far), so `0` probably means the switch is on: check this on the car. Like Power, it is only set when the input changes after start-up, so the status message sent at the end of start-up always has Flag `0`, whatever the switch says.

"GPS Time Obtained" is `0x00` (unknown) until the first GPS sentence is parsed, then `0xFF` (good) while the GPS module knows the date and time and `0xAA` (bad) while it does not (it reports year 0 or its default date, 5 January 1980). It is updated from every parsed sentence. The module keeps the time without a position fix (and, with its backup battery, while the car is off).

"Loaded Config" is set to `0xFF` (config.txt loaded) or `0xBB` (using defaults) while `config.txt` is read, but is overwritten with `100 + NN` once the SD log file `YYMMDDNN.BIN` is opened, or with `90` if the file could not be opened (e.g. no SD card), all before the first status message (see [SD.cpp](SD.cpp)). So in practice it shows the log file number; it keeps `0xFF` or `0xBB` only if all 100 log file names for the day were taken.

The last three bytes measure whether the board is keeping up with the CAN bus and the radio. All three cover the time since the previous status message, are reset after each one, and are capped at 255:

* **CAN Overflows** (byte 5): the number of times the MCP2515 had to drop a CAN message because both its receive buffers were full (its RX0OVR / RX1OVR error flags, checked on every pass of `loop()`). Each one is at least one message lost on the car, before it reached the SD card or the radio, so this should be 0.
* **Max Loop Time** (byte 6): the longest pass of `loop()`, in ms, rounded up. It is 0 in the first two status messages of each log, before a pass of `loop()` has been timed. CAN messages can arrive about 1 ms apart and the MCP2515 holds only two, so loops much longer than 2 ms are when messages can be lost.
* **Radio Drops** (byte 7): the number of messages left out of the radio stream because the radio send queue was full. They are still written to the SD card. This should be 0; if it is not, the board has more to send than the radio link can carry (see [CAN reception](#can-reception)). It does not count messages lost after the board has sent them, in the XBee or over the air: the board cannot see those (it does not watch the XBee's CTS signal, and the radio link sends no acknowledgement back to it). At the track test of 16 December 2026 it was 0 throughout while 18 % of messages were lost over the radio. The Grafana dashboards estimate that loss from the status messages received instead (Radio loss, see [Grafana/README.md](../Grafana/README.md)).

In CANApi these bytes are still called `Spare1`, `Spare2` and `Spare3` (set by `setCanOverflowsStatus()`, `setMaxLoopTimeStatus()` and `setRadioDropsStatus()` in [StatusMsg.cpp](StatusMsg.cpp)). The receiver decodes them as `CanOverflows`, `MaxLoopTime` and `RadioDrops` (in InfluxDB measurement `Telemetry/SystemStatusMessages`), so they can be plotted in Grafana. Firmware from before December 2026 always sent 0 in all three.
