"""Estimate the CAN bus load on the car from the frames the receiver gets.

Every complete radio frame (CRC OK) that was on the car's CAN bus is
counted at its exact length on the bus in bits: start of frame, ID,
control bits, data, the CAN CRC and the stuff bits the CAN controller
inserts (after five equal bits in a row, one opposite bit), then the
CRC delimiter, ACK, end of frame and the 3-bit gap before the next frame.
A standard (11-bit ID) frame is 47 + 8 x data bytes bits before stuffing,
an extended (29-bit ID) frame 67 + 8 x data bytes.

Frames the board lost to CAN overflows never reach the radio, so each
overflow the board reports (the CanOverflows signal of its status message)
is added as one full-length frame, OVERFLOW_FRAME_BITS. That is still a
lower bound: one overflow can lose more than one frame.

No CAN IDs are set here: they all come from the DBC files the receiver
decodes with (the DBC set in use, see dbc_sets in Receiver/config.yml):
* a message whose SentOnCanBus attribute is 0 is not counted (the
  telemetry board's own GPS and status messages, which it sends only to
  the radio and SD card); messages without it are counted;
* the overflow count is the signal named OVERFLOW_SIGNAL, in whichever
  message has it;   
* the full 29-bit ID of an extended frame is taken from its DBC message.

Limits, because of what the radio frame carries:
* Only the lowest 16 bits of the CAN ID are sent. An ID above 0x7FF must
  be extended; if no extended DBC message has those lowest 16 bits, its top
  13 bits are unknown and taken as 0 (they only change the stuff bits).
* Frames lost or damaged on the radio are not counted (now about 0.01 %).
"""

from Receiver.frame_reader import frame_is_complete

# DBC message attribute: 0 if the message is not sent on the CAN bus
SENT_ON_CAN_BUS_ATTRIBUTE = "SentOnCanBus"
# DBC signal with the number of CAN overflows since the previous status message
OVERFLOW_SIGNAL = "CanOverflows"

# Highest standard (11-bit) CAN ID; anything above must be an extended ID
MAX_STANDARD_ID = 0x7FF

# Bits after the CRC, never stuffed: CRC delimiter, ACK slot, ACK
# delimiter, 7 bits end of frame, 3 bits interframe space
_TAIL_BITS = 1 + 1 + 1 + 7 + 3

# Longest possible standard frame with 8 data bytes: 111 bits, plus at
# most 24 stuff bits in its 98 stuffed bits. Used for each CAN overflow.
OVERFLOW_FRAME_BITS = 135

_CRC15_POLY = 0x4599


def _bits(value, count):
    """`value` as `count` bits, most significant first."""
    return [(value >> i) & 1 for i in range(count - 1, -1, -1)]


def crc15(bits):
    """The CAN CRC-15 of a list of bits (start of frame to end of data)."""
    crc = 0
    for bit in bits:
        crc_next = bit ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if crc_next:
            crc ^= _CRC15_POLY
    return crc


def stuff_bit_count(bits):
    """Number of stuff bits a CAN controller inserts into `bits`: one after
    every 5 equal bits in a row, the stuff bit itself starting the next run."""
    count = 0
    run_bit, run_len = None, 0
    for bit in bits:
        if bit == run_bit:
            run_len += 1
        else:
            run_bit, run_len = bit, 1
        if run_len == 5:
            count += 1
            run_bit, run_len = 1 - bit, 1  # the stuff bit is the opposite
    return count


def frame_bits(can_id, data, extended=None):
    """Length on the CAN bus, in bits, of a data frame with this ID and data,
    including stuff bits and the interframe space. `extended` is worked out
    from the ID if not given (above MAX_STANDARD_ID means a 29-bit ID)."""
    if extended is None:
        extended = can_id > MAX_STANDARD_ID
    if extended:
        header = ([0] + _bits(can_id >> 18, 11) + [1, 1]  # SOF, base ID, SRR, IDE
                  + _bits(can_id & 0x3FFFF, 18) + [0, 0, 0])  # ID extension, RTR, r1, r0
    else:
        header = [0] + _bits(can_id, 11) + [0, 0, 0]  # SOF, ID, RTR, IDE, r0
    bits = header + _bits(len(data), 4)
    for byte in data:
        bits += _bits(byte, 8)
    bits += _bits(crc15(bits), 15)
    return len(bits) + stuff_bit_count(bits) + _TAIL_BITS


def sent_on_can_bus(message, database):
    """False if the DBC marks `message` as not sent on the CAN bus
    (SentOnCanBus 0); otherwise the attribute's default, or True if the
    DBC files do not define it."""
    attribute = (message.dbc.attributes if message.dbc else {}).get(SENT_ON_CAN_BUS_ATTRIBUTE)
    if attribute is not None:
        return bool(attribute.value)
    definitions = database.dbc.attribute_definitions if database.dbc else {}
    definition = definitions.get(SENT_ON_CAN_BUS_ATTRIBUTE)
    if definition is not None and definition.default_value is not None:
        return bool(definition.default_value)
    return True


class CanBusLoad:
    """Adds up the CAN bus bits of the radio frames received; `take_bits()`
    returns the total since it was last called.

    `database` is a cantools database; by default the receiver's DBC files
    (the DBC set in use) are loaded."""

    def __init__(self, database=None):
        if database is None:
            from Receiver.can_dbc_decoder import DbcDecoder
            database = DbcDecoder().database
        # the radio frame carries only the lowest 16 bits of each CAN ID
        self._not_on_bus = {
            m.frame_id & 0xFFFF for m in database.messages if not sent_on_can_bus(m, database)
        }
        self._overflow_messages = {
            m.frame_id & 0xFFFF: m
            for m in database.messages
            if any(signal.name == OVERFLOW_SIGNAL for signal in m.signals)
        }
        self._extended_ids = {
            m.frame_id & 0xFFFF: m.frame_id for m in database.messages if m.is_extended_frame
        }
        self.bits = 0

    def add_frame(self, frame):
        """Count one radio frame (bytes as received, without the end of frame
        marker): millis 4, ID 2, DLC 1, data, CRC 2. Frames that fail the
        CRC check are not counted."""
        if not frame_is_complete(frame):
            return
        can_id = int.from_bytes(frame[4:6], "big")
        data = bytes(frame[7:7 + frame[6]])
        overflow_message = self._overflow_messages.get(can_id)
        if overflow_message is not None:
            try:
                overflows = overflow_message.decode(data, decode_choices=False)[OVERFLOW_SIGNAL]
            except Exception:  # wrong length or not decodable: no overflow count
                overflows = 0
            self.bits += int(overflows) * OVERFLOW_FRAME_BITS
        if can_id in self._not_on_bus:
            return
        full_id = self._extended_ids.get(can_id)  # an extended message in the DBC files
        if full_id is not None:
            self.bits += frame_bits(full_id, data, extended=True)
        else:  # above MAX_STANDARD_ID: extended, top 13 ID bits unknown (taken as 0)
            self.bits += frame_bits(can_id, data)

    def take_bits(self):
        bits, self.bits = self.bits, 0
        return bits
