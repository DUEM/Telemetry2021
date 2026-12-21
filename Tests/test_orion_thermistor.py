"""The Orion thermistor expansion module (dbc/peri-WSC-2027/orion-thermister-expansion.dbc):
its 29-bit IDs arrive as their lowest 16 bits, and the two messages sharing
0xF380 are told apart by type 1's checksum (Receiver/can_dbc_decoder.py)."""

import pytest
from crccheck.crc import Crc16Modbus

from Receiver.can_bus_load import CanBusLoad, frame_bits
from Receiver.can_dbc_decoder import DbcDecoder, thermistor_checksum_ok
from Receiver.frame_reader import frame_is_complete, read_frames
from Receiver.telemetry_parser import TelemetryParser

# Examples from Tests/data/NRT.BIN (Ortus-T, iESC 2026), as in dbc/README.md
TYPE_1 = bytes.fromhex("00111a17280007b2")  # 0x1839F380 module -> BMS: checksum 0xb2 correct
TYPE_2 = bytes.fromhex("00211921111a0007")  # 0x1838F380 general broadcast: no checksum
ADDRESS_CLAIM = bytes.fromhex("f30080f300401e90")
LEGACY = bytes.fromhex("061600a0")


@pytest.fixture(scope="module")
def decoder():
    return DbcDecoder()


def radio_frame(can_id, data, millis=1000):
    body = millis.to_bytes(4, "little") + can_id.to_bytes(2, "big") + bytes([len(data)]) + bytes(data)
    return body + Crc16Modbus.calc(body).to_bytes(2, "big")


def test_checksum():
    assert thermistor_checksum_ok(TYPE_1)
    assert not thermistor_checksum_ok(TYPE_2)
    assert not thermistor_checksum_ok(TYPE_1[:7])
    # (sum of bytes 0 to 6 + 0x39 + 8) & 0xFF, worked by hand for TYPE_1
    assert (0x00 + 0x11 + 0x1A + 0x17 + 0x28 + 0x00 + 0x07 + 0x39 + 8) & 0xFF == 0xB2


def test_type_1_decodes_as_module_to_bms(decoder):
    name, source, values = decoder.decode_can_msg(0xF380, TYPE_1)
    assert (source, name) == ("OrionThermistor", "ThermistorModuleToBms")
    assert values == {
        "ModuleNumber": 0, "LowestTemperature": 17, "HighestTemperature": 26, "AverageTemperature": 23,
        "ThermistorsEnabled": 40, "ThermistorFault": 0, "HighestThermistorId": 0, "LowestThermistorId": 7,
    }  # byte 7, the checksum, is not a signal: 8 signals at most for tools/hex2csv.py


def test_type_2_decodes_as_general_broadcast(decoder):
    name, source, values = decoder.decode_can_msg(0xF380, TYPE_2)
    assert (source, name) == ("OrionThermistor", "ThermistorGeneral")
    assert values == {
        "ThermistorId": 33, "Temperature": 25, "ModuleThermistorId": 33, "ThermistorFault": 0,
        "LowestTemperature": 17, "HighestTemperature": 26, "HighestThermistorId": 0, "LowestThermistorId": 7,
    }


def test_signed_temperatures_and_fault_bit(decoder):
    # thermistor 300 (2 bytes) at -12 degC, module thermistor 5 with its fault bit set
    _, _, values = decoder.decode_can_msg(0xF380, bytes([0x01, 0x2C, 0xF4, 0x85, 0xF0, 0x0A, 3, 4]))
    assert values["ThermistorId"] == 300
    assert values["Temperature"] == -12
    assert (values["ModuleThermistorId"], values["ThermistorFault"]) == (5, 1)
    assert (values["LowestTemperature"], values["HighestTemperature"]) == (-16, 10)


def test_address_claim_and_legacy_broadcast(decoder):
    name, _, values = decoder.decode_can_msg(0xFF80, ADDRESS_CLAIM)
    assert name == "AddressClaim"
    assert values == {"J1939Identifier": 0xF30080, "BmsTargetAddress": 0xF3, "ModuleNumber": 0, "Constant": 0x401E90}
    name, _, values = decoder.decode_can_msg(0x080, LEGACY)
    assert name == "LegacyBroadcast"
    assert values == {"Reading": 6, "HighestTemperature": 22, "Status": 0}


@pytest.mark.parametrize("data, expected", [
    ("050a0093", {"Reading": 5, "LowestTemperature": 10, "Status": 0}),
    ("061600a0", {"Reading": 6, "HighestTemperature": 22, "Status": 0}),
    ("05f4007d", {"Reading": 5, "LowestTemperature": -12, "Status": 0}),  # signed
    ("0612019d", {"Reading": 6, "HighestTemperature": 18, "Status": 1}),
    ("04100199", {"Reading": 4, "OtherValue": 16, "Status": 1}),  # never seen: kept, not a decode error
])
def test_legacy_broadcast_lowest_or_highest_temperature(decoder, data, expected):
    data = bytes.fromhex(data)
    assert (data[0] + data[1] + data[2] + 0x80 + 4) & 0xFF == data[3]  # byte 3: the checksum, not a signal
    assert decoder.decode_can_msg(0x080, data)[2] == expected


def test_legacy_broadcast_in_nrt_matches_the_module_summary(decoder):
    """In NRT.BIN (Ortus-T, iESC 2026) every 0x080 alternates between the lowest (5) and
    highest (6) temperature, with a correct checksum, and within 1 degC of the latest
    ThermistorModuleToBms (the temperature can change in between)."""
    summary, legacy = None, []
    for f in read_frames("Tests/data/NRT.BIN"):
        if not frame_is_complete(f):
            continue
        can_id, data = f[4] << 8 | f[5], bytes(f[7:-2])
        if can_id == 0xF380 and thermistor_checksum_ok(data):
            summary = decoder.decode_can_msg(can_id, data)[2]
        elif can_id == 0x080 and len(data) == 4:
            assert (sum(data[:3]) + 0x80 + 4) & 0xFF == data[3]
            values = decoder.decode_can_msg(can_id, data)[2]
            legacy.append(values["Reading"])
            if summary:
                for name in ("LowestTemperature", "HighestTemperature"):
                    if name in values:
                        assert abs(values[name] - summary[name]) <= 1
    assert legacy and set(legacy) == {5, 6}


def test_unknown_ids_still_raise(decoder):
    with pytest.raises(KeyError):
        decoder.decode_can_msg(0xF381, TYPE_2)  # a second module: not in the dbc file
    with pytest.raises(KeyError):
        decoder.decode_can_msg(0x7F0, bytes(8))


def test_parser_no_longer_reports_them_unrecognised():
    parser = TelemetryParser()
    for can_id, data, name in ((0xF380, TYPE_1, "ThermistorModuleToBms"), (0xF380, TYPE_2, "ThermistorGeneral"),
                               (0xFF80, ADDRESS_CLAIM, "AddressClaim"), (0x080, LEGACY, "LegacyBroadcast")):
        item, source, _, _, crc_ok = parser.translate_msg(bytearray(radio_frame(can_id, data)))
        assert (item, source, crc_ok) == (name, "OrionThermistor", True)


def test_every_f380_frame_in_nrt_is_one_of_the_two_types(decoder):
    """NRT.BIN (Ortus-T, iESC 2026) has both types: each decodes consistently."""
    frames = [f for f in read_frames("Tests/data/NRT.BIN") if frame_is_complete(f) and (f[4] << 8 | f[5]) == 0xF380]
    types = {"ThermistorModuleToBms": [], "ThermistorGeneral": []}
    for f in frames:
        name, _, values = decoder.decode_can_msg(0xF380, bytes(f[7:-2]))
        types[name].append(values)
    summary, general = types["ThermistorModuleToBms"], types["ThermistorGeneral"]
    assert summary and general and len(summary) + len(general) == len(frames)
    assert all(v["ThermistorsEnabled"] == 40 and v["ModuleNumber"] == 0 for v in summary)
    assert all(v["LowestTemperature"] <= v["AverageTemperature"] <= v["HighestTemperature"] for v in summary)
    assert all(v["ThermistorId"] == v["ModuleThermistorId"] < 40 for v in general)
    assert all(v["LowestTemperature"] <= v["Temperature"] <= v["HighestTemperature"] for v in general)


def test_bus_load_uses_the_full_id_of_each_type():
    load = CanBusLoad()
    load.add_frame(radio_frame(0xF380, TYPE_1))
    assert load.take_bits() == frame_bits(0x1839F380, TYPE_1, extended=True)
    load.add_frame(radio_frame(0xF380, TYPE_2))
    assert load.take_bits() == frame_bits(0x1838F380, TYPE_2, extended=True)
    load.add_frame(radio_frame(0xFF80, ADDRESS_CLAIM))
    assert load.take_bits() == frame_bits(0x18EEFF80, ADDRESS_CLAIM, extended=True)


def claim_bits():
    return frame_bits(0x18EEFF80, ADDRESS_CLAIM, extended=True)


def test_bus_load_adds_the_filtered_address_claim_while_temperatures_arrive():
    """The board's CAN filter drops the address claim (every 200 ms): it is
    added for the board time covered by the module's 0xF380 messages."""
    load = CanBusLoad()
    temperature = frame_bits(0x1838F380, TYPE_2, extended=True)
    for ms in range(0, 1001, 100):  # 11 type 2 messages, 1 s of board time
        load.add_frame(radio_frame(0xF380, TYPE_2, millis=50_000 + ms))
    assert load.take_bits() == 11 * temperature + 5 * claim_bits()

    # either type counts; part of a period carries over to the next message
    load.add_frame(radio_frame(0xF380, TYPE_1, millis=51_150))  # 150 ms: no claim yet
    assert load.take_bits() == frame_bits(0x1839F380, TYPE_1, extended=True)
    load.add_frame(radio_frame(0xF380, TYPE_2, millis=51_250))  # 250 ms: 1 claim, 50 ms over
    assert load.take_bits() == temperature + claim_bits()
    load.add_frame(radio_frame(0xF380, TYPE_2, millis=51_400))  # 50 + 150 ms: 1 claim
    assert load.take_bits() == temperature + claim_bits()


def test_bus_load_adds_no_address_claim_across_a_gap_or_without_the_module():
    load = CanBusLoad()
    temperature = frame_bits(0x1838F380, TYPE_2, extended=True)
    load.add_frame(radio_frame(0xF380, TYPE_2, millis=1000))
    load.add_frame(radio_frame(0xF380, TYPE_2, millis=4000))  # 3 s gap: module off or radio loss
    assert load.take_bits() == 2 * temperature
    load.add_frame(radio_frame(0xF380, TYPE_2, millis=4200))
    assert load.take_bits() == temperature + claim_bits()
    # millis wraps round
    load.add_frame(radio_frame(0xF380, TYPE_2, millis=2**32 - 100))
    load.add_frame(radio_frame(0xF380, TYPE_2, millis=100))
    assert load.take_bits() == 2 * temperature + claim_bits()  # 200 ms across the wrap
    # no thermistor messages: nothing added
    load = CanBusLoad()
    load.add_frame(radio_frame(0x303, bytes(8), millis=0))
    load.add_frame(radio_frame(0x303, bytes(8), millis=1000))
    assert load.take_bits() == 2 * frame_bits(0x303, bytes(8))


def test_bus_load_counts_received_address_claims_only_once():
    """In a recording from before the board's CAN filter the address claims
    are there: they are counted as received, not added as well."""
    load = CanBusLoad()
    temperature = frame_bits(0x1838F380, TYPE_2, extended=True)
    load.add_frame(radio_frame(0xFF80, ADDRESS_CLAIM, millis=0))
    for ms in range(0, 1001, 100):
        load.add_frame(radio_frame(0xF380, TYPE_2, millis=ms))
    assert load.take_bits() == claim_bits() + 11 * temperature
