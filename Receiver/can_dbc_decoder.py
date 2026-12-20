import logging
from typing import Union, Tuple

import cantools.database
from Receiver import receiver_config

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

# The telemetry board sends only the lowest 16 bits of each CAN ID over the
# radio and to its SD card (Telemetry/SendMessage.cpp). A 29-bit (extended)
# message in the DBC files is therefore found by those 16 bits, its radio ID.
RADIO_ID_MASK = 0xFFFF

# The Orion thermistor expansion module's two temperature messages share radio
# ID 0xF380 (dbc/peri-WSC-2027/orion-thermister-expansion.dbc): type 1, ThermistorModuleToBms
# (0x1839F380), whose byte 7 is a checksum, and type 2, ThermistorGeneral
# (0x1838F380), which has none. A frame is type 1 if its checksum is correct.
THERMISTOR_TYPE_1 = "ThermistorModuleToBms"
THERMISTOR_TYPE_2 = "ThermistorGeneral"
# Its J1939 address claim (0x18EEFF80), which the telemetry board's CAN
# controller filters out (Telemetry/Telemetry.ino, setupCAN)
THERMISTOR_ADDRESS_CLAIM = "AddressClaim"
THERMISTOR_CHECKSUM_SEED = 0x39  # from its CAN ID, 0x1839F380 (Orion's thermistor_module_canbus.pdf)


def thermistor_checksum_ok(data) -> bool:
    """True if byte 7 is the checksum of a type 1 message:
    (sum of bytes 0 to 6 + 0x39 + length) & 0xFF."""
    return len(data) == 8 and (sum(data[:7]) + THERMISTOR_CHECKSUM_SEED + len(data)) & 0xFF == data[7]


def extended_by_radio_id(database) -> dict:
    """{radio ID: [extended messages]}: the extended messages in a cantools
    database by the lowest 16 bits of their CAN ID."""
    by_radio_id: dict[int, list] = {}
    for message in database.messages:
        if message.is_extended_frame:
            by_radio_id.setdefault(message.frame_id & RADIO_ID_MASK, []).append(message)
    return by_radio_id


def pick_extended(candidates, msg_bytes):
    """The one of `candidates` (extended messages with the same radio ID) that
    a frame with these data bytes is, or None if that cannot be told."""
    if len(candidates) == 1:
        return candidates[0]
    names = {m.name: m for m in candidates}
    if set(names) == {THERMISTOR_TYPE_1, THERMISTOR_TYPE_2}:
        return names[THERMISTOR_TYPE_1 if thermistor_checksum_ok(msg_bytes) else THERMISTOR_TYPE_2]
    return None


class DbcDecoder:
    def __init__(self, source_files=None):
        if source_files is None:
            # read at call time so monkeypatching receiver_config takes effect
            source_files = receiver_config.dbc_files
        database = cantools.database.Database()
        for dbc_file in source_files:
            database.add_dbc_file(dbc_file)
        self.database = database
        # Extended messages by radio ID (the lowest 16 bits of their CAN ID)
        self.by_radio_id = extended_by_radio_id(database)

    def find_message(self, can_id, msg_bytes):
        """The DBC message for a frame received with this CAN ID (as sent over
        the radio) and these data bytes. Raises KeyError if there is none.

        An 11-bit ID is looked up directly. Otherwise the ID is the lowest 16
        bits of a 29-bit ID: if one extended message has those bits it is the
        one; the two Orion thermistor messages sharing 0xF380 are told apart
        by type 1's checksum."""
        try:
            return self.database.get_message_by_frame_id(can_id)
        except KeyError:
            pass
        candidates = self.by_radio_id.get(can_id, [])
        message = pick_extended(candidates, msg_bytes)
        if message is not None:
            return message
        if candidates:
            logger.warning(
                "CAN ID %x: more than one extended message in the dbc files has these lowest 16 bits (%s)",
                can_id, ", ".join(sorted(m.name for m in candidates)),
            )
        raise KeyError(can_id)

    def decode_can_msg(
        self, can_id, msg_bytes
    ) -> Tuple[str, str, dict[str, Union[int, float, str]]]:
        """Decode a CAN message into its name, sender and signal values.

        Signal values are int or float, except for signals whose dbc unit is
        "ascii", which are returned as a single character str. Storers rely on
        this: a str is quoted by influx line protocol and written as text by
        openpyxl and the csv writers.

        Returns:
            (message name, sender, {signal name: value})
        """
        decode_msg: dict[str, Union[int, float, str]]
        message = self.find_message(can_id, msg_bytes)
        # Keep numbers, not value table labels: the VAL_ tables in the dbc
        # files are documentation (see dbc/SIGNALS.md). Decoding them to text
        # would turn numeric influx fields into strings.
        decode_msg = message.decode(msg_bytes, decode_choices=False)
        name = message.name
        sender = message.senders
        if len(sender) > 1:
            logger.warning("More than one sender present for message %s", name)
        if len(sender) >= 1:
            sender = sender[0]
        else:
            sender = ""

        # Signals marked with the "ascii" unit in the dbc carry a character, not
        # a number (the GPS hemisphere indicators N/S and E/W, sent as a char by
        # the car). Decode to str so every storer renders them as text; bytes
        # would leak a b'N' repr into the csv outputs.
        for signal in message.signals:
            if signal.unit == "ascii":
                decode_msg[signal.name] = chr(decode_msg[signal.name])
        return name, sender, decode_msg
