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
| BR | 1 | RF data rate 80 kbit/s (`BR` 0 would be 10 kbit/s) |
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
| PL | 4 | Max transmit power (32 mW EIRP) |
| EE | 0 | No encryption |
| SM | 0 | No sleep |

## What the radio can carry

The radios are **Digi XBee 868 MHz** modules (`DD` 110000, `HS` A02, firmware `VR` A00B) running
**DigiMesh** (`TO` C0), not Zigbee. **The exact model is not confirmed**: the settings readout does not name it.
Their settings (`HP`, `CM`, `BR`, `NP`, `MT`, `RR`, ...) match those of the XBee XR 868, so the figures below
are from the *XBee XR 868 RF Module User Guide* (Digi 90002461, rev. G). Once the model is known (from the label
on the module, or the product family XCTU shows), check them against that model's user guide.

| | Value |
|---|---|
| RF data rate, `BR` 1 (what we use) | 80 kbit/s, receiver sensitivity -106 dBm |
| RF data rate, `BR` 0 | 10 kbit/s, -113 dBm (longer range, but slower than our data, and no DigiMesh) |
| Maximum throughput at `BR` 1 | about 38.4 kbit/s (after packet overhead) |
| Serial link (`BD` 7) | 115200 baud, about 92 kbit/s of data |
| Transmit power (`PL` 4) | 32 mW EIRP, the most allowed with several channels |
| **Data the car sends** | **about 10 kbit/s without the BMS, about 16 kbit/s with it** (65–110 frames/s of ~18 bytes) |

So with the BMS connected there is about 2.4× headroom. That is enough, but resent packets use the same
capacity. `BR` must stay at 1: at 10 kbit/s the radio would be slower than the data.

**868 MHz duty-cycle rules.** European rules limit how much each radio may transmit, and the XBee enforces them itself:
at most **100 s of transmitting per hour on each channel**, and at least **100 ms between packets on the same channel**.
`CM` 3EFFFDFF enables 28 channels, so overall the radio may transmit at most about 78% of the time, and at most
about 280 packets/s (10 per channel). When a limit is reached, the XBee holds packets back, and its buffer fills.
(Using a single channel, `CM` 20000000 at 869.85 MHz, removes the limit but caps the power at 5 mW: worse for range.)

## Change to the Sender (car) XBee (2026-11-29)

### Why

The car's SD card log is complete, but the laptop was receiving only about 20% of frames.
The car sends 65–110 CAN frames a second (about 1.2–2 kB/s). With the original settings:

* `RO=3` ends a radio packet after only ~0.26 ms of silence on the serial line. The board pauses
  briefly after each ~18-byte frame, so **each frame went out as its own radio packet** (~110 packets/s).
* Every radio packet has a fixed cost (preamble, header, random wait before sending), however small it is.
* `DL=FFFF` means **broadcast**: the receiver sends no acknowledgement, so a lost packet is never resent.
* `MT=3` sends **every broadcast 4 times**, so ~440 transmissions/s.
* `BH=0` lets the receiver rebroadcast what it hears, adding more airtime and collisions.
* ~440 transmissions/s is more than the 868 MHz rules allow on 28 channels (at most ~280/s, see
  [What the radio can carry](#what-the-radio-can-carry)), so the XBee had to hold packets back.

The radio spent almost all its time on overhead, fell behind, its buffer filled, and new bytes were
dropped (the board doesn't watch the XBee's CTS signal). The data itself (~16 kbit/s) is well within
the radio rate (`BR=1`, 80 kbit/s), so the amount of data was not the problem: the number of packets was.
With the change below, ~8 packets/s of ~26 ms each use about 20–30% of the time on air, well within the rules.

### What was changed

Applied with `ATROFF`, `ATDH13A200`, `ATDL42524519`, `ATWR` (after checking `SL` = 4252452B, i.e. the right radio).

| Setting | Original | New | Reason |
|---|---|---|---|
| `RO` | 3 (~0.26 ms) | **FF** (~22 ms at 115200) | The board sends a frame about every 9 ms, so the line is never quiet for 22 ms. The XBee then fills each packet up to `NP` = 256 bytes (~14 frames): **~8 packets/s instead of ~110**, so far less overhead. Cost: data arrives up to ~0.1–0.2 s later, which is fine for Grafana. |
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
| `NP` | 256 | Already the largest packet. (The XR 868 user guide's `NP` entry says 73 bytes, but these radios report 256: trust the radio.) |
| `TO` | C0 (DigiMesh) | Works for two radios, but may cost data at range: see [Next changes to try](#next-changes-to-try). |
| `NH` | 7 | Only matters with DigiMesh (`TO` C0). |
| `D7` / `FT` | CTS on / 285 | The XBee already signals "buffer full". The board ignores it, which is a firmware question, not a setting. |
| `BR`, `BD`, `ID`, `HP`, `CM`, `PL` | as original | These must match on both radios or they stop talking. |
| **Receiver XBee** | all | The receiver software never transmits, so its `RO`/`DH`/`DL` don't matter. Its XBee still sends acknowledgements, whatever its `DH`/`DL`. |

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
**Track test, 16 December 2026** (Nissan test track, BMS connected, same settings): comparing the
received `.BIN` with the car's SD card log ([compare_bins.py](../compare_bins.py)) found **18.3% of
messages lost over the radio**, while the board's own send queue dropped none. Much better than ~80%,
but not yet good enough. The data rate is well within what the radio can carry, so the likely causes are range
(a weak signal needs many resends) and the stalls described below.

**Still to do:**
* Read the Receiver XBee's counters straight after a track session (see below).
* Try the changes below and compare the Grafana **Radio loss (%)** stat with the 18.3% above.

## Next changes to try

Not applied yet. Change one thing at a time and test each on track.

| What | Setting | Why |
|---|---|---|
| Read the link quality | none (read only) | The receiver now does this: if you answer `true` to its start-up question `Reset (at start) and print the laptop XBee's packet counters at close down` (the default, `xbeeLinkCounters` in [Receiver/config.yml](../../Receiver/config.yml)), it sets the laptop XBee's `GD` / `ER` (good and errored packets received) to 0 when a session starts and prints them with `DB` (signal strength of the last packet; near -106 dBm means range is the limit) when it ends with Ctrl-C (see [Receiver/README.md](../../Receiver/README.md#running)). `check_xbee_settings.py` shows them too, counted since the XBee was powered on. The car XBee's `TR` (transmission failures) and `EA` (acknowledgement failures) are useful too, but reset when the car is switched off. |
| Point-to-multipoint on the car | Sender `TO` C0 → **40** | With DigiMesh (`TO` C0), packets that are not acknowledged make the XBee look for a new route, and `NH` 7 lengthens its timeouts. Sending stops meanwhile, while the board keeps sending ~2 kB/s; the board ignores CTS, so the XBee's buffer overflows and data is lost silently. With only two radios, point-to-multipoint (`TO` 40) needs no routing. Only the sender needs changing. Undo: `TO` C0. |
| If staying on DigiMesh | Sender `NH` 7 → **1** | Shorter routing timeouts for a direct link. Not needed with `TO` 40. |
| Antennas | none (no setting) | If `DB` is close to -106 dBm, raise or move the antennas (clear of the car's metal, on both ends). No setting can make up for it: `PL` 4 is already the most power allowed, and `BR` 0 is too slow for our data. |
| CTS in the board's firmware | none (firmware) | Have the board wait while the XBee's CTS (`D7`, de-asserted at `FT` = 285 bytes) says its buffer is full, and count what it leaves out, so losses in the XBee show up as Radio drops. |

## How to undo

On the Sender (car) XBee set `RO` = 3, `DH` = 0, `DL` = FFFF, then Write (`ATWR` / XCTU Write).
Afterwards, read it with `check_xbee_settings.py` and compare with
[2026-11-29_sender_car_original.txt](2026-11-29_sender_car_original.txt).
