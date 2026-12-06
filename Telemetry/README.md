# Telemetry board firmware (on vehicle)

This Arduino firmware runs on the vehicle telemetry board. It is the same firmware as on the [`ESC-CODE`](https://github.com/DUEM/Telemetry2021/tree/ESC-CODE/Telemetry) branch, including the same CANApi submodule commit (`8d050b1`, the `CanApiv04` API). The old default branch [`nick-22Library`](https://github.com/DUEM/Telemetry2021/tree/nick-22Library) has newer firmware updated to CANApi v1.0-beta.3, which has **not** been merged into this branch.

It relays every CAN message it receives (`PROCESS_ALL_MSG` in [UseMsgList.hpp](UseMsgList.hpp)) over the XBee radio and logs it to the SD card. It also:

* adds GPS messages (time and fix, speed and angle, latitude, longitude, altitude and satellites)
* adds a periodic system status message
* sends the MPPT poll requests onto the CAN bus

### CAN reception

In `setup()`, `setupCAN()` resets the MCP2515 and then sets the bit rate and normal mode again ([Telemetry.ino](Telemetry.ino)). The reset turns on rollover from receive buffer 0 to receive buffer 1 and clears the acceptance masks and filters, so the controller can hold two frames while the board is busy. Each pass of `loop()`, `readCAN()` reads every frame waiting in the two buffers, up to 8, so that a long burst cannot hold up the GPS, SD card and status work. Each frame is built in one buffer and written with a single call to the radio and a single call to the SD card (`sendMessage` in [SendMessage.cpp](SendMessage.cpp)). `CANHandler` (CANApi) keeps its MCP2515 object private, so the firmware uses a second handle on the same chip, `canController`, for the reset and for checking for waiting frames.

## Hardware

| Item | Connection |
|---|---|
| Board | Arduino **Mega 2560** |
| CAN controller | MCP2515, SPI chip select pin **10** (CAN bus runs at **125 kbps**) |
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

3. **Install the Mega 2560 board package:** **Tools → Board → Boards Manager**, search for **Arduino AVR Boards** and install it (the IDE usually offers it on first start). It includes the `SD` library.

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

| Key | Meaning | Default if the file can't be read |
|---|---|---|
| `gps_update` | Interval between GPS CAN messages | 2000 |
| `sd_update` | Interval between SD card flushes | 2000 |
| `status_update` | Interval between system status messages | 500 |
| `mppt_update` | Interval between MPPT polls | 1000 |
| `time_fix` | Maximum time to wait for a GPS time fix at start-up | 20000 |
| `serialCanMsg` | Read but currently unused | 1 |
| `spare` | Array of two spare values, read but unused | -1, -1 |

If the file is present, any key missing from it is read as **0**. The current `config.txt` has no `serialCanMsg` or `spare` keys, and its `speedtype`, `mode` and `somevalues` keys are ignored.

Each power-up creates a new log file `YYMMDDNN.bin` (GPS date, plus a counter `NN` from 00 to 99). It uses the same binary frame format as the radio link.

Alongside it, `YYMMDDNN.gps` (same name) records the raw NMEA stream from the GPS module, every byte as received, before parsing. It is plain text and opens in any NMEA or GPS tool. Both files are flushed together every `sd_update` ms. If the board has no GPS date yet when the log starts, both files are named `000000NN`.

## Radio frame format

```
[millis 4B, little-endian][CAN ID 2B, big-endian][DLC 1B][data, DLC bytes][CRC16 2B, big-endian][0x7E]
```

The CRC is AVR `_crc16_update` with initial value `0xFFFF`, calculated over the millis, CAN ID, DLC and data bytes. `0x7E` is not escaped inside frames. See [SendMessage.cpp](SendMessage.cpp) and [Receiver/README.md](../Receiver/README.md).

## System status message (CAN ID 0x111)

The bytes are, in order: Power, Writing to SD, GPS Time Obtained, Loaded Config, Flag. They use these values:

* `0xFF`: good
* `0xAA`: bad
* `0xBB`: using defaults
* `0x00`: unknown

"Loaded Config" is overwritten with `100 + NN` once the SD log file is opened, or with `90` if the file could not be opened (see [SD.cpp](SD.cpp)).
