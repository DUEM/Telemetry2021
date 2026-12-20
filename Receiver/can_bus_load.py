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
* the full 29-bit ID of an extended frame is taken from its DBC message
  (for the two Orion thermistor messages that share 0xF380, the one picked
  by Receiver/can_dbc_decoder.py's checksum test).

The Orion thermistor module's J1939 address claim (AddressClaim in the DBC
files) is on the bus but filtered out by the board's CAN controller, so it
is added: one frame per its DBC cycle time (200 ms) of board time while the
module's temperature messages (0xF380) arrive (THERMISTOR_MAX_GAP_MS). In a
recording from before that filter the address claims are received, and are
counted as they arrive instead.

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

# The Orion thermistor module's J1939 address claim is on the CAN bus whenever
# the module is on, but the board's CAN controller filters it out, so it never
# reaches the radio. It is added from the module's temperature messages
# (0xF380, either type), which do: one address claim per cycle time of the
# AddressClaim message in the DBC files (200 ms) of board time between them.
# A gap longer than this between them (module off, or frames lost on the
# radio, which are not counted either) adds none.
THERMISTOR_MAX_GAP_MS = 1000
# Its data, always the same for module 1 (dbc/peri-WSC-2027/orion-thermister-expansion.dbc),
# for its exact length on the bus with stuff bits
ADDRESS_CLAIM_DATA = bytes.fromhex("f30080f300401e90")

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
        from Receiver.can_dbc_decoder import (
            THERMISTOR_ADDRESS_CLAIM, THERMISTOR_TYPE_1, THERMISTOR_TYPE_2,
            extended_by_radio_id, pick_extended,
        )
        self._extended = extended_by_radio_id(database)
        self._pick_extended = pick_extended
        # The thermistor module's address claim, added while its temperature
        # messages arrive: only if the DBC files have all three, and the
        # address claim's cycle time
        names = {m.name: m for m in database.messages}
        claim = names.get(THERMISTOR_ADDRESS_CLAIM)
        if claim is not None and claim.cycle_time and {THERMISTOR_TYPE_1, THERMISTOR_TYPE_2} <= set(names):
            self._thermistor_messages = {THERMISTOR_TYPE_1, THERMISTOR_TYPE_2}
            self._claim_period_ms = claim.cycle_time
            self._claim_bits = frame_bits(claim.frame_id, ADDRESS_CLAIM_DATA, extended=True)
            self._claim_name = THERMISTOR_ADDRESS_CLAIM
        else:
            self._thermistor_messages = set()
            self._claim_name = None
        self._last_thermistor_ms = None  # board millis of the last temperature message
        self._claim_ms = 0  # board time since the last address claim was added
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
        # an extended message in the DBC files (two can share the radio ID: see pick_extended)
        message = self._pick_extended(self._extended.get(can_id, []), data)
        if message is not None:
            self.bits += frame_bits(message.frame_id, data, extended=True)
            if message.name in self._thermistor_messages:
                self._add_address_claims(int.from_bytes(frame[0:4], "little"))
            elif message.name == self._claim_name:
                # received, so the board passes it on (firmware before its
                # CAN filters): it is counted as it is, never added as well
                self._thermistor_messages = set()
        else:  # above MAX_STANDARD_ID: extended, top 13 ID bits unknown (taken as 0)
            self.bits += frame_bits(can_id, data)

    def _add_address_claims(self, millis):
        """Add the address claims sent since the module's last temperature
        message, at board time `millis`: one per claim period, carrying the
        remainder over to the next message."""
        last, self._last_thermistor_ms = self._last_thermistor_ms, millis
        if last is None:
            return
        gap = (millis - last) & 0xFFFFFFFF  # millis is a uint32 and wraps round
        if gap > THERMISTOR_MAX_GAP_MS:
            return  # module off, board restarted, or frames lost on the radio
        self._claim_ms += gap
        claims, self._claim_ms = divmod(self._claim_ms, self._claim_period_ms)
        self.bits += claims * self._claim_bits

    def take_bits(self):
        bits, self.bits = self.bits, 0
        return bits
