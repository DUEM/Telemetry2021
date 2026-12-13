"""TEMPORARY SOLUTION: read the results of the SD wait test from a BIN file.

For the firmware on branch PERI-DEVELOPMENT-BBJ-1226SDwaitTest, which sends
message 0x112 every half second saying how the SD card was written (see
"SD wait test" in Telemetry/SD.cpp). Works on the receiver's BIN or the car's
SD card BIN:

    python3 tools/read_sd_test.py session-logs/BIN/my-test.BIN
"""
import sys
from collections import Counter

STATUS_ID, TEST_ID = 0x111, 0x112


def crc16(data):
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def read_frames(data):
    """Yield (millis, CAN ID, data bytes) for every frame with a correct CRC."""
    i = 0
    while i + 10 <= len(data):
        dlc = data[i + 6]
        body = i + 7 + dlc
        if (dlc <= 8 and body + 3 <= len(data) and data[body + 2] == 0x7E
                and crc16(data[i:body]) == int.from_bytes(data[body:body + 2], "big")):
            yield (int.from_bytes(data[i:i + 4], "little"),
                   int.from_bytes(data[i + 4:i + 6], "big"), data[i + 7:body])
            i = body + 3
        else:
            i += 1


def main(path):
    with open(path, "rb") as file:
        frames = list(read_frames(file.read()))
    tests = [(millis, d) for millis, can_id, d in frames if can_id == TEST_ID]
    if not tests:
        sys.exit("No 0x112 messages: the board was not running the SD wait test firmware.")
    overflows = sum(d[5] for _, can_id, d in frames if can_id == STATUS_ID)
    results = [d for _, d in tests]
    quiet, forced, busy = (sum(d[n] for d in results) for n in range(3))
    writes = sorted(d[3] for d in results if d[3]) or [0]  # longest in each half second
    flushes = [d[4] for d in results if d[4]]
    print(f"Length:                     {(tests[-1][0] - tests[0][0]) / 1000:.0f} s")
    print(f"CAN overflows:              {overflows}")
    print(f"Blocks written when quiet:  {quiet}")
    print(f"Blocks forced (buffer full): {forced}")
    print(f"'Card is busy' answers:     at least {busy}")
    print(f"Block write time:           typical {writes[len(writes) // 2] / 10} ms,"
          f" longest {writes[-1] / 10} ms")
    print(f"Longest flush:              {max(flushes, default=0)} ms")
    stuck = Counter((d[5], d[6]) for d in results if d[7])
    print(f"Card still 'busy' 50 ms after a write: in {sum(stuck.values())} of {len(results)} messages")
    for (first, third), count in stuck.most_common(5):
        print(f"    first byte 0x{first:02X}, third byte 0x{third:02X}: {count} times")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
