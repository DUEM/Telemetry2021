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

1. Get the code **including the CANApi submodule**:
   ```shell
   git switch PERI-PRODUCTION
   git pull origin PERI-PRODUCTION
   git submodule update --init
   ```
   If `src/CANApi/` is empty, the build fails because `CanApiv04.hpp` cannot be found.
2. In the Arduino IDE, install these libraries (Library Manager):
   * **Adafruit GPS Library**
   * **ArduinoJson**, version **6.x** (the code uses the v6 `DynamicJsonDocument` API)
   * **SD** (bundled with the IDE)
   * any libraries required by [CANApi](https://github.com/DUEM/CANApi) for the MCP2515 (see its README)
3. Open `Telemetry2021/Telemetry/Telemetry.ino`.
4. Select **Tools → Board → Arduino Mega or Mega 2560**, then the board's port.
5. Connect the board by USB and click **Upload**.
6. Optional, for bench debugging only: turn on `DEBUG` in [SerialDebugMacros.hpp](SerialDebugMacros.hpp) (debug messages, including every GPS NMEA sentence) and/or `LOG_TO_SERIAL` in [SendMessage.cpp](SendMessage.cpp) (a hex copy of every transmitted frame), upload, and open the Serial Monitor at 230400 baud. Both are **off** by default: printing over USB slows the board down enough that it loses CAN messages, so turn them off again before using the car.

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
