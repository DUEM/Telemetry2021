"""Unit tests for TelemetryParser core functionality."""

from datetime import datetime, timedelta, timezone

import numpy as np
import pytest



class TestTelemetryParserTime:
    """Tests for time handling in TelemetryParser."""

    def test_get_time_basic(self, run_in_receiver, patch_receiver_config):
        """Test basic time calculation with no overflow."""
        from Receiver.telemetry_parser import TelemetryParser
        import numpy as np

        # Arrange
        parser = TelemetryParser()
        parser.last_gps_time = datetime(
            year=2024, month=1, day=15, hour=10, minute=0, second=0, tzinfo=timezone.utc
        )
        parser.time_fetched = np.uint32(0)

        # Act
        result_time = parser._TelemetryParser__get_time(np.uint32(1000))  # 1 second later

        # Assert
        expected_time = datetime(
            year=2024, month=1, day=15, hour=10, minute=0, second=1, tzinfo=timezone.utc
        )
        assert result_time == expected_time

    def test_get_time_with_milliseconds(self, run_in_receiver, patch_receiver_config):
        """Test time calculation with millisecond precision."""
        from Receiver.telemetry_parser import TelemetryParser
        import numpy as np

        # Arrange
        parser = TelemetryParser()
        parser.last_gps_time = datetime(
            year=2024, month=1, day=15, hour=10, minute=0, second=0, tzinfo=timezone.utc
        )
        parser.time_fetched = np.uint32(0)

        # Act
        result_time = parser._TelemetryParser__get_time(np.uint32(1500))  # 1.5 seconds

        # Assert
        expected_time = datetime(
            year=2024,
            month=1,
            day=15,
            hour=10,
            minute=0,
            second=1,
            microsecond=500000,
            tzinfo=timezone.utc,
        )
        assert result_time == expected_time

    def test_get_time_with_overflow(self, run_in_receiver, patch_receiver_config):
        """Test time calculation with uint32 overflow wraparound."""
        from Receiver.telemetry_parser import TelemetryParser
        import numpy as np

        # Arrange
        parser = TelemetryParser()
        parser.last_gps_time = datetime(
            year=2024, month=1, day=15, hour=10, minute=0, second=0, tzinfo=timezone.utc
        )
        # Set time_fetched to a value close to uint32 max
        parser.time_fetched = np.uint32(2**32 - 1000)

        # Act: Pass a value that wraps around (e.g., 100)
        # This simulates: received_millis (100) < time_fetched (close to max)
        result_time = parser._TelemetryParser__get_time(np.uint32(100))

        # Assert: Should handle overflow correctly
        # Delta should be 100 - (2^32 - 1000) + 2^32 = 1100 ms
        expected_time = datetime(
            year=2024,
            month=1,
            day=15,
            hour=10,
            minute=0,
            second=1,
            microsecond=100000,
            tzinfo=timezone.utc,
        )
        assert result_time == expected_time


class TestTelemetryParserCRC:
    """Tests for CRC validation in TelemetryParser."""

    def test_check_crc_valid(self, run_in_receiver, patch_receiver_config):
        """Test CRC check with valid CRC."""
        from Receiver.telemetry_parser import TelemetryParser

        # Arrange
        parser = TelemetryParser()
        # Valid message: time (4) + can_id (2) + dlc (1) + data (8) + crc (2)
        msg_bytes = bytearray(b'\x00\x00\x00\x00\x01\x05\x08\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00')

        # Recalculate expected CRC
        from crccheck.crc import Crc16Modbus

        data = msg_bytes[0:-2]
        crc = Crc16Modbus.calc(data)
        msg_bytes[-2:] = crc.to_bytes(2, 'big')

        # Act
        result = parser._TelemetryParser__check_crc(msg_bytes)

        # Assert
        assert result is True

    def test_check_crc_invalid(self, run_in_receiver, patch_receiver_config):
        """Test CRC check with corrupted data."""
        from Receiver.telemetry_parser import TelemetryParser

        # Arrange
        parser = TelemetryParser()
        # Create a message with intentionally wrong CRC
        msg_bytes = bytearray(b'\x00\x00\x00\x00\x01\x05\x08\x00\x00\x00\x00\x00\x00\x00\x00\xFF\xFF')

        # Act
        result = parser._TelemetryParser__check_crc(msg_bytes)

        # Assert
        assert result is False


class TestTelemetryParserGPS:
    """Tests for GPS time update logic."""

    def test_update_last_gps_time_valid(self, run_in_receiver, patch_receiver_config):
        """Test GPS time update with valid GPS data."""
        from Receiver.telemetry_parser import TelemetryParser
        import numpy as np

        # Arrange
        parser = TelemetryParser()
        gps_message = {
            "GpsHour": 14,
            "GpsMinute": 30,
            "GpsSeconds": 45,
            "GpsDay": 15,
            "GpsMonth": 1,
            "GpsYear": 24,  # Year - 2000
        }

        # Act
        parser.update_last_gps_time(gps_message, np.uint32(5000))

        # Assert
        # the GPS time plus its average age (see GPS_TIME_AGE)
        expected_time = datetime(
            year=2024, month=1, day=15, hour=14, minute=30, second=45, microsecond=500000,
            tzinfo=timezone.utc,
        )
        assert parser.last_gps_time == expected_time
        assert parser.time_fetched == np.uint32(5000)

    def test_update_last_gps_time_invalid(self, run_in_receiver, patch_receiver_config):
        """Test GPS time update with invalid values (should not crash)."""
        from Receiver.telemetry_parser import TelemetryParser
        import numpy as np

        # Arrange
        parser = TelemetryParser()
        original_time = parser.last_gps_time
        gps_message = {
            "GpsHour": 25,  # Invalid hour
            "GpsMinute": 30,
            "GpsSeconds": 45,
            "GpsDay": 15,
            "GpsMonth": 1,
            "GpsYear": 24,
        }

        # Act & Assert - should log error but not crash
        parser.update_last_gps_time(gps_message, np.uint32(5000))
        # Time should not have been updated
        assert parser.last_gps_time == original_time


class TestDbcDecoderAsciiSignals:
    """Tests for signals the dbc marks with the "ascii" unit."""

    @pytest.mark.parametrize(
        "can_id, signal, char",
        [(248, "GpsLat", "N"), (249, "GpsLon", "W")],
    )
    def test_hemisphere_decodes_to_str(
        self, run_in_receiver, patch_receiver_config, can_id, signal, char
    ):
        """GPS hemisphere indicators decode to a str, not an int or bytes.

        The storers depend on this: a str is quoted by influx line protocol and
        written as text by openpyxl and the csv writers. An int would silently
        write 78 instead of N, and bytes would leak a b'N' repr into the csv.
        Fails if the dbc loses the "ascii" unit on these signals.
        """
        import struct
        from Receiver.can_dbc_decoder import DbcDecoder

        # Arrange - message is a 4 byte float coordinate plus a 1 byte char
        decoder = DbcDecoder()
        msg_bytes = struct.pack("<fc", 5427.34, char.encode())

        # Act
        _, _, decoded = decoder.decode_can_msg(can_id, msg_bytes)

        # Assert
        assert decoded[signal] == char
        assert isinstance(decoded[signal], str)


class TestGpsPositionMessage:
    """GpsPosition (0x0FB): latitude and longitude in one frame, as degrees x 1e7."""

    @pytest.mark.parametrize(
        "lat_e7, lon_e7, lat, lon",
        [
            (544556803, -15555867, 54.4556803, -1.5555867),  # Durham: north, west
            (-349285000, 1386007000, -34.9285, 138.6007),  # Adelaide: south, east
            (900000000, -1800000000, 90.0, -180.0),  # range limits
        ],
    )
    def test_decodes_to_signed_decimal_degrees(
        self, run_in_receiver, patch_receiver_config, lat_e7, lon_e7, lat, lon
    ):
        """Frame packed as the Mega lays out _GpsPosition (Telemetry/GpsPosition.hpp).

        Two little-endian int32s. Fails if the dbc treats the signals as floats
        (SIG_VALTYPE_ ... : 1), loses the sign, or changes the 1e-7 scaling.
        """
        import struct
        from Receiver.telemetry_parser import TelemetryParser

        frame = make_frame(0x0FB, struct.pack("<ii", lat_e7, lon_e7))
        name, source, body, _, crc_ok = TelemetryParser().translate_msg(frame)

        assert (name, source, crc_ok) == ("GpsPosition", "Telemetry", True)
        assert body["GpsLatitudeDeg"] == pytest.approx(lat, abs=1e-9)
        assert body["GpsLongitudeDeg"] == pytest.approx(lon, abs=1e-9)



def make_frame(can_id, data, dlc=None, extra=b"", millis=1000):
    """A frame as the board sends it (without the end of frame marker), with a valid CRC.

    Format: millis (4 bytes, little-endian), CAN ID (2, big-endian), DLC (1),
    data, then `extra` bytes the DLC does not cover, then CRC16 (2, big-endian).
    """
    from crccheck.crc import Crc16Modbus

    body = (
        millis.to_bytes(4, "little")
        + can_id.to_bytes(2, "big")
        + bytes([len(data) if dlc is None else dlc])
        + bytes(data)
        + extra
    )
    return bytearray(body + Crc16Modbus.calc(body).to_bytes(2, "big"))


class TestTelemetryParserFrameLength:
    """The decoder gets exactly the DLC's data bytes: never the CRC after them."""

    def test_zero_length_message_does_not_decode_the_crc(self, run_in_receiver, patch_receiver_config):
        # MPPT poll requests (0x711) carry no data. The CRC bytes used to be
        # passed to the decoder and stored as a 'Blank' signal.
        from Receiver.telemetry_parser import TelemetryParser

        name, source, body, _, crc_ok = TelemetryParser().translate_msg(make_frame(0x711, b""))

        assert (name, source, body, crc_ok) == ("MpptPollJaved", "Telemetry", {}, True)

    def test_data_bytes_are_decoded_exactly(self, run_in_receiver, patch_receiver_config):
        from Receiver.telemetry_parser import TelemetryParser

        data = [0xFF, 0xFF, 0x00, 0x66, 0x01, 0x00, 0x00, 0x00]
        _, _, body, _, _ = TelemetryParser().translate_msg(make_frame(0x111, data))

        assert list(body.values()) == data

    def test_more_bytes_than_the_dlc_is_an_error(self, run_in_receiver, patch_receiver_config):
        # e.g. in ESC_2026_0638AM.BIN: a velocity frame that lost its end, run
        # together with a whole 0x300 frame, passed the CRC by chance. Decoding
        # its first DLC bytes would store a nonsense velocity.
        from Receiver.telemetry_parser import TelemetryParser

        frame = make_frame(0x303, [0x00, 0x7C, 0xAC, 0x86, 0x00, 0x03, 0x00, 0x08], extra=b"\x03\x40\x00\x00")
        name, source, body, _, crc_ok = TelemetryParser().translate_msg(frame)

        assert (name, source, crc_ok) == ("DLC MISMATCH", "ERROR", True)
        assert body == {"ID": 0x303, "DLC": 8, "Bytes": 12}

    def test_fewer_bytes_than_the_dlc_is_an_error(self, run_in_receiver, patch_receiver_config):
        from Receiver.telemetry_parser import TelemetryParser

        frame = make_frame(0x111, [1, 2, 3, 4, 5], dlc=8)
        name, source, body, _, crc_ok = TelemetryParser().translate_msg(frame)

        assert (name, source, crc_ok) == ("DLC MISMATCH", "ERROR", True)
        assert body == {"ID": 0x111, "DLC": 8, "Bytes": 5}

    def test_fewer_bytes_than_the_dbc_message_is_a_decode_error(self, run_in_receiver, patch_receiver_config):
        # MPPT status (0x771) is 7 bytes in the dbc; a consistent 2 byte frame
        # used to be padded out with the CRC bytes and decoded as garbage.
        from Receiver.telemetry_parser import TelemetryParser

        name, source, body, _, _ = TelemetryParser().translate_msg(make_frame(0x771, [1, 2]))

        assert (name, source, body) == ("DECODE ERROR", "ERROR", {"ID": 0x771, "DLC": 2})


def test_hex2influx_skips_messages_without_fields():
    from tools.hex2influx import to_point

    assert to_point("MpptPollJaved", "Telemetry", {}, datetime(2026, 1, 1, tzinfo=timezone.utc), True) == ""


class TestTelemetryParserGpsDate:
    """GPS time messages (0x0F6) set the clock only when their date is plausible.

    Frames from /run/media/toby/TOBYKEY/DUSC/data/BIN/Test12092006.BIN (12 September 2026).
    """

    # GPS module's default date before it has the date from the satellites: 2080-01-06, no fix
    DEFAULT_2080 = "9f 24 01 00 00 f6 08 0f 0b 06 0c 01 50 00 00 64 d0"
    # correct date and time (2026-09-12 15:12:18) before a position fix
    NO_FIX_2026 = "04 3e 02 00 00 f6 08 0f 0c 12 0c 09 1a 00 00 74 43"
    # correct date and time (2026-09-12 15:15:00) with a position fix
    FIX_2026 = "40 b7 04 00 00 f6 08 0f 0f 00 0c 09 1a 01 01 ea 76"

    @staticmethod
    def frame(hex_string):
        return bytearray.fromhex(hex_string)

    def test_default_2080_date_does_not_set_the_clock(self, run_in_receiver, patch_receiver_config):
        from Receiver.telemetry_parser import TelemetryParser

        parser = TelemetryParser()
        before = datetime.now(timezone.utc)

        name, _, body, msg_time, _ = parser.translate_msg(self.frame(self.DEFAULT_2080))

        assert name == "TimeAndFix" and body["GpsYear"] == 80 and body["GpsFix"] == 0
        # the clock stays on the laptop's time, set from this first frame
        assert parser.time_fetched == 0x0001249F
        assert before <= parser.last_gps_time <= datetime.now(timezone.utc)
        assert msg_time == parser.last_gps_time

    def test_date_without_a_position_fix_sets_the_clock(self, run_in_receiver, patch_receiver_config):
        from Receiver.telemetry_parser import TelemetryParser

        parser = TelemetryParser()
        parser.translate_msg(self.frame(self.NO_FIX_2026))

        assert parser.last_gps_time == datetime(2026, 9, 12, 15, 12, 18, 500000, tzinfo=timezone.utc)

    def test_default_date_after_a_valid_one_keeps_the_valid_clock(self, run_in_receiver, patch_receiver_config):
        from Receiver.telemetry_parser import TelemetryParser

        parser = TelemetryParser()
        parser.translate_msg(self.frame(self.FIX_2026))      # board millis 0x04b740
        # the 2080 default date, 0.5 s later (DEFAULT_2080's own millis are
        # earlier, which would now count as a board restart)
        parser.translate_msg(make_frame(0x0F6, bytes.fromhex("0f0b060c01500000"), millis=0x04B740 + 500))

        assert parser.last_gps_time == datetime(2026, 9, 12, 15, 15, 0, 500000, tzinfo=timezone.utc)
        # a later message (board status, 1 s after the valid date) is timestamped from it, not from 2080
        _, _, _, msg_time, _ = parser.translate_msg(
            make_frame(0x111, [1, 255, 255, 103, 0, 0, 0, 0], millis=0x04B740 + 1000)
        )
        assert msg_time == datetime(2026, 9, 12, 15, 15, 1, 500000, tzinfo=timezone.utc)

    def test_rejected_dates_are_logged_once_per_run(self, run_in_receiver, patch_receiver_config, caplog):
        from Receiver.telemetry_parser import TelemetryParser

        parser = TelemetryParser()
        for hex_string in (self.DEFAULT_2080, self.DEFAULT_2080, self.FIX_2026, self.DEFAULT_2080):
            parser.translate_msg(self.frame(hex_string))

        assert caplog.text.count("Ignoring implausible GPS date") == 2


class TestTimeBeforeGps:
    """Until the first GPS time, frames are timed from the laptop's clock when
    the first frame arrived, not from when the board was switched on."""

    # Telemetry/SystemStatusMessages, as in a receiver log of 2026-11-15
    # where the board had been on for 100 minutes (millis 6016480)
    @staticmethod
    def status_frame(millis):
        from crccheck.crc import Crc16Modbus

        body = millis.to_bytes(4, "little") + bytes.fromhex("0111 08 01ff008301000000")
        return bytearray(body + Crc16Modbus.calc(body).to_bytes(2, "big"))

    def test_first_frame_is_timed_now_however_long_the_board_has_been_on(self, patch_receiver_config):
        from Receiver.telemetry_parser import TelemetryParser

        parser = TelemetryParser()
        before = datetime.now(timezone.utc)

        *_, first, ok1 = parser.translate_msg(self.status_frame(6016480))
        *_, second, ok2 = parser.translate_msg(self.status_frame(6017480))

        assert ok1 and ok2
        assert before <= first <= datetime.now(timezone.utc)
        assert second - first == timedelta(milliseconds=1000)

    def test_gps_frame_is_timed_from_its_own_gps_time(self, patch_receiver_config):
        from Receiver.telemetry_parser import TelemetryParser

        parser = TelemetryParser()
        parser.translate_msg(self.status_frame(0x0004B700))  # laptop time reference

        name, _, _, msg_time, _ = parser.translate_msg(
            bytearray.fromhex(TestTelemetryParserGpsDate.FIX_2026)
        )

        assert name == "TimeAndFix"
        # its GPS time plus the average age (GPS_TIME_AGE), not the laptop's clock
        assert msg_time == datetime(2026, 9, 12, 15, 15, 0, 500000, tzinfo=timezone.utc)


class TestBoardRestart:
    """When the board restarts its millis go back to 0. Until its next GPS
    time, frames are timed from the laptop's clock, not from the old GPS time
    plus a uint32 difference of about 49.7 days."""

    # Frames from the 16 Dec 2026 track test radio log: the last TimeAndFix
    # before the board restarted at 15:12:21 (millis 57233), then the first
    # frame received after the restart, a thermistor module frame (millis 994,
    # the radio lost the TimeAndFix at 890), then the next TimeAndFix (1001)
    GPS_BEFORE = (57233, 0x0F6, "0f0c15100c1a0101")  # 2026-12-16 15:12:21, fix
    AFTER_RESTART = (994, 0xF380, "001d121d0e141603")
    GPS_AFTER = (1001, 0x0F6, "0f0c1e100c1a0100")  # 2026-12-16 15:12:30, no fix

    @staticmethod
    def frame(millis, can_id, data_hex):
        return make_frame(can_id, bytes.fromhex(data_hex), millis=millis)

    def test_frame_after_a_restart_is_timed_now_not_in_2027(self, run_in_receiver, patch_receiver_config, caplog):
        from Receiver.telemetry_parser import TelemetryParser

        parser = TelemetryParser()
        *_, gps_time, _ = parser.translate_msg(self.frame(*self.GPS_BEFORE))
        assert gps_time == datetime(2026, 12, 16, 15, 12, 21, 500000, tzinfo=timezone.utc)

        before = datetime.now(timezone.utc)
        *_, restart_time, crc_ok = parser.translate_msg(self.frame(*self.AFTER_RESTART))

        assert crc_ok
        # was 2027-02-04T08:14:12.057 (15:12:21 + (994 - 57233) mod 2**32 ms)
        assert before <= restart_time <= datetime.now(timezone.utc)
        assert parser.time_fetched == 994
        assert "board restarted" in caplog.text

        # the next TimeAndFix sets the clock to GPS time again
        name, _, _, next_gps_time, _ = parser.translate_msg(self.frame(*self.GPS_AFTER))
        assert name == "TimeAndFix"
        assert next_gps_time == datetime(2026, 12, 16, 15, 12, 30, 500000, tzinfo=timezone.utc)
        assert parser.time_fetched == 1001

    def test_frames_after_a_restart_keep_their_spacing(self, run_in_receiver, patch_receiver_config):
        from Receiver.telemetry_parser import TelemetryParser

        parser = TelemetryParser()
        parser.translate_msg(self.frame(*self.GPS_BEFORE))
        *_, first, _ = parser.translate_msg(make_frame(0x111, [1, 255, 255, 107, 1, 0, 0, 0], millis=994))
        *_, second, _ = parser.translate_msg(make_frame(0x111, [1, 255, 255, 107, 1, 0, 0, 0], millis=999))

        assert second - first == timedelta(milliseconds=5)

    def test_millis_wrapping_after_49_7_days_is_not_a_restart(self, run_in_receiver, patch_receiver_config, caplog):
        from Receiver.telemetry_parser import TelemetryParser

        parser = TelemetryParser()
        gps_time = datetime(2026, 12, 16, 15, 12, 21, tzinfo=timezone.utc)
        parser.last_gps_time = gps_time
        parser.time_fetched = np.uint32(2**32 - 1000)

        *_, msg_time, _ = parser.translate_msg(make_frame(0x111, [1, 255, 255, 107, 1, 0, 0, 0], millis=100))

        assert msg_time == gps_time + timedelta(milliseconds=1100)
        assert parser.time_fetched == 2**32 - 1000
        assert "board restarted" not in caplog.text

    def test_frames_long_after_a_gps_time_are_not_a_restart(self, run_in_receiver, patch_receiver_config):
        """Going forward is never a restart, even an hour without a GPS time."""
        from Receiver.telemetry_parser import TelemetryParser

        parser = TelemetryParser()
        parser.translate_msg(self.frame(*self.GPS_BEFORE))
        *_, msg_time, _ = parser.translate_msg(
            make_frame(0x111, [1, 255, 255, 107, 1, 0, 0, 0], millis=57233 + 3_600_000)
        )

        assert msg_time == datetime(2026, 12, 16, 16, 12, 21, 500000, tzinfo=timezone.utc)


def test_gps_time_id_and_years_come_from_the_dbc_files(run_in_receiver, patch_receiver_config, monkeypatch, tmp_path):
    """The parser finds the GPS time message by its name in the DBC files: its
    CAN ID and the years accepted (GpsYear's range) are not set in the code."""
    from Receiver import receiver_config
    from Receiver.telemetry_parser import TelemetryParser

    # the shipped DBC files: TimeAndFix is 0x0F6, years 20 to 79
    parser = TelemetryParser()
    assert (parser.gps_time_id, parser.gps_year_min, parser.gps_year_max) == (0x0F6, 20, 79)

    # a copy of telemetry.dbc with TimeAndFix moved to 0x0E0 and years 25 to 30
    telemetry_dbc, = (f for f in receiver_config.dbc_files
                      if f.name == "telemetry.dbc")
    dbc = telemetry_dbc.read_text()
    dbc = dbc.replace("BO_ 246 TimeAndFix", "BO_ 224 TimeAndFix").replace(" 246 ", " 224 ")
    dbc = dbc.replace("SG_ GpsYear : 40|8@1+ (1,0) [20|79]", "SG_ GpsYear : 40|8@1+ (1,0) [25|30]")
    (tmp_path / "telemetry.dbc").write_text(dbc)
    monkeypatch.setattr(receiver_config, "dbc_files", [tmp_path / "telemetry.dbc"])

    parser = TelemetryParser()
    assert (parser.gps_time_id, parser.gps_year_min, parser.gps_year_max) == (0x0E0, 25, 30)
    # a valid 2026 date at the new ID sets the clock; 2024 is now out of range
    fix_2026 = TestTelemetryParserGpsDate.frame(TestTelemetryParserGpsDate.FIX_2026)
    fix_2026[4:6] = b"\x00\xe0"
    from crccheck.crc import Crc16Modbus
    fix_2026[-2:] = Crc16Modbus.calc(fix_2026[:-2]).to_bytes(2, "big")
    _, _, _, msg_time, _ = parser.translate_msg(fix_2026)
    assert msg_time == datetime(2026, 9, 12, 15, 15, 0, 500000, tzinfo=timezone.utc)
    assert parser.update_last_gps_time(
        {"GpsHour": 1, "GpsMinute": 0, "GpsSeconds": 0, "GpsDay": 1, "GpsMonth": 1, "GpsYear": 24}, 0
    ) is None and parser.last_gps_time.year == 2026


class TestGpsClockSmoothing:
    """The GPS time in TimeAndFix is in whole seconds and is sent on the board's
    own timer (every 1001 ms), so against millis it wanders by up to a second
    and, where the timer crosses the GPS second, flickers by a whole second.
    The receiver's clock must follow it smoothly, never going back."""

    START = datetime(2026, 12, 16, 15, 0, 0, tzinfo=timezone.utc)

    @classmethod
    def time_and_fix(cls, millis, true_ms, flicker=False):
        # the GPS second that began at least 0.3 s (the GPS module's output
        # delay) before the board sends it; one second earlier on a flicker
        shown = cls.START + timedelta(seconds=(true_ms - 300) // 1000 - (1 if flicker else 0))
        data = [shown.hour, shown.minute, shown.second, shown.day, shown.month, shown.year - 2000, 1, 1]
        return make_frame(0x0F6, data, millis=millis)

    def run(self, parser, n, offset_ms=0, flicker_every=0):
        """n TimeAndFix messages every 1001 ms of millis, each followed by a
        status message 500 ms later. Returns (timestamp, true time) of each frame."""
        out = []
        for k in range(n):
            millis = 10_000 + 1001 * k
            for frame, m in (
                (self.time_and_fix(millis, millis + offset_ms, flicker_every and k % flicker_every == 7), millis),
                (make_frame(0x111, [1, 255, 255, 103, 1, 0, 2, 0], millis=millis + 500), millis + 500),
            ):
                *_, stamp, ok = parser.translate_msg(frame)
                assert ok
                out.append((stamp, self.START + timedelta(milliseconds=m + offset_ms)))
        return out

    def test_timestamps_never_go_back_and_stay_close_to_gps_time(self, patch_receiver_config):
        from Receiver.telemetry_parser import TelemetryParser

        parser = TelemetryParser()
        # 1200 messages: the board's timer drifts through more than a whole GPS second
        frames = self.run(parser, 1200, flicker_every=40)
        stamps = [s for s, _ in frames]
        assert all(b >= a for a, b in zip(stamps, stamps[1:]))
        # after it has settled, within the band the messages themselves give:
        # here the GPS time is 0.3 to 1.3 s old, so with the half second added
        # each one is 0.8 s early to 0.2 s late. Smoothing removes the
        # flickers, not the slow drift of the board's timer through the second.
        errors = [(s - t).total_seconds() for s, t in frames[100:]]
        assert -0.85 < min(errors) and max(errors) < 0.25

    def test_a_flicker_of_a_whole_second_moves_the_clock_only_a_little(self, patch_receiver_config):
        from Receiver.telemetry_parser import TelemetryParser

        parser = TelemetryParser()
        frames = self.run(parser, 60)
        before = frames[-1][0]
        # a TimeAndFix showing the previous second, then a status 500 ms later
        millis = 10_000 + 1001 * 60
        *_, flicker_time, _ = parser.translate_msg(self.time_and_fix(millis, millis, flicker=True))
        *_, after, _ = parser.translate_msg(make_frame(0x111, [1, 255, 255, 103, 1, 0, 2, 0], millis=millis + 500))
        assert flicker_time >= before
        # 1001 ms of millis after the previous status: the GPS time 1 s early
        # moves the clock back by only about 1/30 of a second
        assert abs((after - before) - timedelta(milliseconds=1001)) < timedelta(milliseconds=60)

    def test_a_jump_of_more_than_3_s_sets_the_clock_at_once(self, patch_receiver_config, caplog):
        from Receiver.telemetry_parser import TelemetryParser

        parser = TelemetryParser()
        self.run(parser, 10)
        millis = 10_000 + 1001 * 10
        # the GPS time is suddenly an hour later
        *_, stamp, _ = parser.translate_msg(self.time_and_fix(millis, millis + 3_600_000))
        expected = self.START + timedelta(seconds=(millis + 3_600_000 - 300) // 1000, milliseconds=500)
        assert stamp == expected
        assert "from the receiver's clock: setting the clock to it" in caplog.text
