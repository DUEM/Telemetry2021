"""Estimated CAN bus load from the radio frames (Receiver/can_bus_load.py)."""
import cantools
from crccheck.crc import Crc16Modbus

from Receiver.can_bus_load import (
    OVERFLOW_FRAME_BITS,
    CanBusLoad,
    crc15,
    frame_bits,
    stuff_bit_count,
)


def radio_frame(can_id, data, millis=1000):
    """A radio frame as the board sends it, without the end of frame marker."""
    body = millis.to_bytes(4, "little") + can_id.to_bytes(2, "big") + bytes([len(data)]) + bytes(data)
    return body + Crc16Modbus.calc(body).to_bytes(2, "big")


def test_crc15_matches_the_can_check_value():
    bits = [int(b) for byte in b"123456789" for b in format(byte, "08b")]
    assert crc15(bits) == 0x059E  # CRC-15/CAN check value


def test_stuff_bits():
    assert stuff_bit_count([0] * 4) == 0
    assert stuff_bit_count([0] * 5) == 1
    assert stuff_bit_count([0] * 9) == 1  # the stuff bit (1) starts a new run
    assert stuff_bit_count([0] * 10) == 2
    assert stuff_bit_count([0, 1] * 20) == 0


def test_frame_bits_worked_by_hand():
    # ID 0, no data: 34 zero bits up to the end of the CRC (which is 0), so a
    # stuff bit after every 5 zeros (6), then 13 unstuffed bits after the CRC
    assert frame_bits(0x000, b"") == 34 + 6 + 13


def test_frame_bits_within_can_limits():
    for data in (b"", bytes(8), b"\xff" * 8, bytes(range(8))):
        n = len(data)
        standard = frame_bits(0x303, data)
        assert 47 + 8 * n <= standard <= 47 + 8 * n + (34 + 8 * n - 1) // 4
        extended = frame_bits(0xF380, data)  # above 0x7FF: a 29-bit ID
        assert 67 + 8 * n <= extended <= 67 + 8 * n + (54 + 8 * n - 1) // 4
    assert frame_bits(0x7FF, b"\xff" * 8) <= OVERFLOW_FRAME_BITS


def test_bus_load_counts_bus_frames_and_overflows_only():
    """With the receiver's DBC files: the board's GPS and status messages are
    marked SentOnCanBus 0 in Telemetry.dbc; the overflow count is the
    CanOverflows signal of the status message."""
    load = CanBusLoad()
    load.add_frame(radio_frame(0x303, bytes(8)))  # motor controller: on the bus
    load.add_frame(radio_frame(0x711, b""))  # MPPT poll: the board sends it on the bus
    assert load.take_bits() == frame_bits(0x303, bytes(8)) + frame_bits(0x711, b"")

    # the board's own GPS and status messages are only sent to the radio and SD
    load.add_frame(radio_frame(0x0F6, bytes(8)))
    load.add_frame(radio_frame(0x0FB, bytes(8)))
    load.add_frame(radio_frame(0x111, [1, 255, 255, 103, 1, 0, 20, 0]))
    assert load.take_bits() == 0

    # but each CAN overflow in the status message counts as a full-length frame
    load.add_frame(radio_frame(0x111, [1, 255, 255, 103, 1, 3, 20, 0]))
    assert load.take_bits() == 3 * OVERFLOW_FRAME_BITS


def test_bus_load_skips_frames_that_fail_the_crc():
    load = CanBusLoad()
    frame = bytearray(radio_frame(0x303, bytes(8)))
    frame[-1] ^= 0xFF
    load.add_frame(bytes(frame))
    load.add_frame(b"\x01\x02\x03")
    assert load.take_bits() == 0


# A made-up DBC to show that the IDs come from the DBC files, not the code
TEST_DBC = """VERSION ""
BU_: Board Other
BO_ 512 BoardOnly: 1 Board
 SG_ Count : 0|8@1+ (1,0) [0|255] "" Vector__XXX
BO_ 640 Stats: 2 Board
 SG_ Spare : 0|8@1+ (1,0) [0|255] "" Vector__XXX
 SG_ CanOverflows : 8|8@1+ (1,0) [0|255] "" Vector__XXX
BO_ 2668595072 ThermistorSummary: 8 Other
 SG_ Value : 0|8@1+ (1,0) [0|255] "" Vector__XXX
BA_DEF_ BO_  "SentOnCanBus" INT 0 1;
BA_DEF_DEF_  "SentOnCanBus" 1;
BA_ "SentOnCanBus" BO_ 512 0;
"""


def test_ids_come_from_the_dbc_files():
    database = cantools.database.load_string(TEST_DBC, database_format="dbc")
    load = CanBusLoad(database)

    load.add_frame(radio_frame(0x200, [7]))  # SentOnCanBus 0: not counted
    assert load.take_bits() == 0

    load.add_frame(radio_frame(0x280, [0, 4]))  # on the bus, and has CanOverflows = 4
    assert load.take_bits() == frame_bits(0x280, bytes([0, 4])) + 4 * OVERFLOW_FRAME_BITS

    # extended ID 0x1F0F8780 (2668595072 in the DBC, with bit 31 set) is
    # sent over the radio as its lowest 16 bits, 0x8780: the full ID from the
    # DBC gives the exact stuff bits (150), not the top bits taken as 0 (148)
    load.add_frame(radio_frame(0x8780, bytes(8)))
    assert load.take_bits() == frame_bits(0x1F0F8780, bytes(8), extended=True) == 150
    assert frame_bits(0x8780, bytes(8), extended=True) == 148

    # an ID in no DBC file is counted; above 0x7FF it is taken as extended
    load.add_frame(radio_frame(0x0123, bytes(8)))
    load.add_frame(radio_frame(0xF380, bytes(8)))
    assert load.take_bits() == frame_bits(0x0123, bytes(8)) + frame_bits(0xF380, bytes(8), extended=True)


def test_without_the_attribute_every_message_is_counted():
    dbc = TEST_DBC.split("BA_DEF_")[0]  # no SentOnCanBus at all
    load = CanBusLoad(cantools.database.load_string(dbc, database_format="dbc"))
    load.add_frame(radio_frame(0x200, [7]))
    assert load.take_bits() == frame_bits(0x200, bytes([7]))
