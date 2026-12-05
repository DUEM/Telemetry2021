# XBee settings log

A record of the telemetry XBee radios' settings: what they were, what was changed, why, and how to undo it.
Settings were read with [check_xbee_settings.py](../check_xbee_settings.py) (read-only; see [tools/README.md](../README.md#check_xbee_settingspy)).

| File | What it is |
|---|---|
| [2026-11-29_receiver_laptop_original.txt](2026-11-29_receiver_laptop_original.txt) | Receiver (laptop) XBee, original settings (short form) |
| [2026-11-29_sender_car_original.txt](2026-11-29_sender_car_original.txt) | Sender (car) XBee, original settings (full readout) |
| [2026-11-29_sender_car_after_change.txt](2026-11-29_sender_car_after_change.txt) | Sender (car) XBee after the 2026-11-29 change (full readout) |

When you read or change an XBee, add its readout here as `YYYY-MM-DD_<radio>_<what>.txt` and add a line to the history below.

## History

| Date | Radio | What happened |
|---|---|---|
| 2026-11-29 | Both | Original settings read. Identical apart from name and serial number. |
| 2026-11-29 | Sender (car) | `RO` 3 → FF, `DH` 0 → 13A200, `DL` FFFF → 42524519, written with `ATWR`. Read back: only `RO`, `DH`, `DL` and `CK` changed. |
| 2026-11-29 | — | First test with the car: much better (see [Results](#results-so-far)). |

## Original settings (2026-11-29)

Both read through the same USB adapter at 115200 baud.

| | Receiver (laptop) | Sender (car) |
|---|---|---|
| NI (name) | Receiver | Sender |
| SH / SL (serial number) | 13A200 / 42524519 | 13A200 / 4252452B |
| CK (config checksum) | A1AD | BE72 (differs because NI differs) |

**Every other setting was the same on both**, and is the factory default except `BD`, `ID` and `NI`:

| Setting | Value | Meaning |
|---|---|---|
| VR / HV / HS / DD | A00B / 454A / A02 / 110000 | Firmware / hardware / model |
| BD | 7 | 115200 baud serial (changed from default) |
| ID | 2015 | Network ID (changed from default) |
| HP / CM | 0 / 3EFFFDFF | Preamble / channel mask |
| BR | 1 | RF data rate (faster setting, not 10 kbps) |
| DH / DL | 0 / FFFF | Broadcast |
| MT | 3 | Each broadcast sent 4 times |
| RR | A | 10 unicast retries (unused while broadcasting) |
| NH / BH | 7 / 0 | Max hops / broadcast hops |
| TO | C0 | DigiMesh |
| NP | 100 | 256-byte max packet |
| RO | 3 | Packet ends after 3 character times (~0.26 ms) of silence |
| FT | 11D | CTS de-asserts at 285 buffered bytes |
| D6 / D7 | 0 / 1 | RTS off, CTS on |
| AP | 0 | Transparent mode |
| PL | 4 | Max transmit power |
| EE | 0 | No encryption |
| SM | 0 | No sleep |

## Change to the Sender (car) XBee (2026-11-29)

### Why

The car's SD card log is complete, but the laptop was receiving only about 20% of frames.
The car sends 65–110 CAN frames a second (about 1.2–2 kB/s). With the original settings:

* `RO=3` ends a radio packet after only ~0.26 ms of silence on the serial line. The board pauses
  briefly after each ~14-byte frame, so **each frame went out as its own radio packet** (~110 packets/s).
* Every radio packet has a fixed cost (preamble, header, random wait before sending), however small it is.
* `DL=FFFF` means **broadcast**: the receiver sends no acknowledgement, so a lost packet is never resent.
* `MT=3` sends **every broadcast 4 times**, so ~440 transmissions/s.
* `BH=0` lets the receiver rebroadcast what it hears, adding more airtime and collisions.

The radio spent almost all its time on overhead, fell behind, its buffer filled, and new bytes were
dropped (the board doesn't watch the XBee's CTS signal). The data itself (~16 kbit/s) is well within
the radio rate (`BR=1`), so the amount of data was not the problem: the number of packets was.

### What was changed

Applied with `ATROFF`, `ATDH13A200`, `ATDL42524519`, `ATWR` (after checking `SL` = 4252452B, i.e. the right radio).

| Setting | Original | New | Reason |
|---|---|---|---|
| `RO` | 3 (~0.26 ms) | **FF** (~22 ms at 115200) | The board sends a frame about every 9 ms, so the line is never quiet for 22 ms. The XBee then fills each packet up to `NP` = 256 bytes (~18 frames): **~8 packets/s instead of ~110**, so far less overhead. Cost: data arrives up to ~0.1–0.2 s later, which is fine for Grafana. |
| `DH` | 0 | **13A200** | With `DL`, sends to the Receiver's serial number (unicast) instead of broadcast. |
| `DL` | FFFF | **42524519** | Unicast: the receiver acknowledges each packet and the car resends lost ones (up to `RR` = 10 times). No 4× broadcast repeats (`MT` no longer applies) and no rebroadcasting by the receiver. |

**Catch with unicast:** the car will only talk to *this* Receiver XBee (SL 42524519). If the laptop
XBee is ever swapped for another one, set the car's `DL` to the new XBee's `SL`, or back to `FFFF`.

### Deliberately left unchanged

| Setting | Value | Why leave it |
|---|---|---|
| `MT` | 3 | Only used for broadcast, so it does nothing once unicast is on. (If you go back to broadcast, set it to 0 or 1.) |
| `BH` | 0 | Only used for broadcast. |
| `RR` | A (10) | Retries are what make unicast reliable. |
| `NP` | 256 | Already the largest packet. |
| `TO` | C0 (DigiMesh) | Works for two radios. `40` (point-to-multipoint, no mesh routing) would be slightly leaner, but it's an extra change we don't need yet. |
| `D7` / `FT` | CTS on / 285 | The XBee already signals "buffer full". The board ignores it, which is a firmware question, not a setting. |
| `BR`, `BD`, `ID`, `HP`, `CM`, `PL` | as original | These must match on both radios or they stop talking. |
| **Receiver XBee** | all | The receiver software never transmits, so its `RO`/`DH`/`DL` don't matter. |

## Results so far

First test on 2026-11-29, car on (BMS not connected), receiver on a laptop, using the
`PERI-DEVELOPMENT-BBJ-1126-receiver-buffering` branch. Compared over 3 min 15 s each, decoded the same way:

| | Before (on track, original settings) | After (`RO` FF + unicast) |
|---|---|---|
| Frames received | 986 (~5 per second) | 11,390 (~58 per second) |
| Seconds with no data | 158 of 195 (longest silence 48 s) | 0 |
| CRC fails | — | 1 in the whole run |

At ~58 frames/s the laptop is now getting about what the car sends without the BMS (65–76/s),
and Velocity (~21–23/s) and 0x111 (~2/s) come through at about their full rate.

**Caveat:** the "after" test was with the car stationary and the laptop close by; the "before" data was on track.
**Still to do:**
* An on-track / longer-range test.
* Compare a received `.BIN` with the car's SD card log from the same run: they should nearly match.
* A test with the BMS connected (~110 frames/s).

## How to undo

On the Sender (car) XBee set `RO` = 3, `DH` = 0, `DL` = FFFF, then Write (`ATWR` / XCTU Write).
Afterwards, read it with `check_xbee_settings.py` and compare with
[2026-11-29_sender_car_original.txt](2026-11-29_sender_car_original.txt).
