from __future__ import annotations

import pytest

from car_scanner import guard
from car_scanner.elm import ElmLink
from car_scanner.guard import (
    ReadOnlyViolation,
    check_bus_request,
    check_line,
    check_outgoing,
)

# One valid read request per allowed service.
ALLOWED_EXAMPLES = {
    0x01: [0x01, 0x0C],
    0x02: [0x02, 0x02, 0x00],
    0x03: [0x03],
    0x06: [0x06, 0x00],
    0x07: [0x07],
    0x09: [0x09, 0x02],
    0x0A: [0x0A],
    0x10: [0x10, 0x01],
    0x19: [0x19, 0x02, 0xFF],
    0x22: [0x22, 0xF1, 0x90],
    0x3E: [0x3E, 0x00],
}

MUST_REFUSE = (
    0x04,
    0x08,
    0x11,
    0x14,
    0x27,
    0x28,
    0x2E,
    0x2F,
    0x31,
    0x34,
    0x35,
    0x36,
    0x37,
    0x3D,
    0x85,
)


class RecordingPort:
    """A serial port that records writes and answers nothing but a prompt."""

    baudrate = 115200

    def __init__(self) -> None:
        self.written = b""
        self._out = b""

    @property
    def in_waiting(self) -> int:
        return len(self._out)

    def write(self, data: bytes) -> int:
        self.written += data
        self._out += b"OK\r\r>"
        return len(data)

    def read(self, size: int = 1) -> bytes:
        chunk, self._out = self._out[:size], self._out[size:]
        return chunk

    def close(self) -> None:
        pass


def test_every_service_byte_outside_the_allow_list_is_refused() -> None:
    for sid in range(0x100):
        payload = ALLOWED_EXAMPLES.get(sid, [sid, 0x00, 0x00])
        verdict = check_bus_request(payload)
        assert verdict.allowed == (sid in ALLOWED_EXAMPLES), f"service {sid:02X}"


def test_named_write_and_control_services_are_refused_with_their_name() -> None:
    for sid in MUST_REFUSE:
        verdict = check_line(f"{sid:02X} 01 00")
        assert not verdict.allowed
        assert guard.FORBIDDEN_NAMES[sid] in verdict.reason


def test_sub_functions_are_restricted() -> None:
    assert not check_line("10 02").allowed  # programming session
    assert not check_line("10 03").allowed  # extended session
    assert check_line("10 01").allowed
    assert not check_line("3E 01").allowed
    assert check_line("3E 80").allowed
    assert not check_line("19 04 00 00 00 01").allowed  # snapshot records not on the list
    assert check_line("19 0A").allowed and check_line("19 01 FF").allowed
    assert not check_line("22 F1").allowed  # half an identifier
    assert not check_line("03 00").allowed
    assert not check_line("06 00 00").allowed


def test_trailing_response_count_digit_only_for_obd_modes() -> None:
    assert check_line("0100 1").allowed
    assert not check_line("041").allowed
    assert not check_line("3E001").allowed


def test_adapter_commands_allow_list() -> None:
    for ok in (
        "ATZ",
        "AT SP 6",
        "ATMA",
        "STMA",
        "AT CRA 18DAF128",
        "ATSH DA28F1",
        "ATCSM1",
        "STFPA 000,000",
        "STM",
        "STFCP",
        "STBR 2000000",
        "ATBRD 08",
        "AT CF 700",
        "ATCM 700",
    ):
        assert check_line(ok).allowed, ok
    for bad in (
        "ATCSM0",
        "ATPP 2C SV 01",
        "ATSD 01",
        "ATWM 81 10 F1 3E",
        "ATFCSH 7E0",
        "STPX H:7E0, D:1100",
        "STFAC",
        "ATMA X",
        "ATBI",
    ):
        assert not check_line(bad).allowed, bad


def test_framing_rules() -> None:
    assert not check_outgoing(b"").allowed
    assert not check_outgoing(b"\r").allowed  # would repeat the last command
    assert check_outgoing(b"\r", previous_line="STBR 2000000").allowed
    assert check_outgoing(guard.INTERRUPT).allowed
    assert not check_outgoing(b"0100\r14FF00\r").allowed
    assert not check_outgoing(b"0100").allowed
    assert not check_outgoing(b"01\xff00\r").allowed


def test_bus_requests_refused_while_auto_formatting_is_off() -> None:
    # With CAF off, "02 14 FF" would go out as a single frame meaning "clear DTCs".
    assert check_outgoing(b"0214FF\r").allowed is True  # CAF on: it is mode 02, a read
    assert not check_outgoing(b"0214FF\r", auto_format=False).allowed
    assert check_outgoing(b"ATMA\r", auto_format=False).allowed
    assert guard.auto_format_after("AT CAF 0", True) is False
    assert guard.auto_format_after("ATZ", False) is True


def test_link_never_writes_a_forbidden_request() -> None:
    port = RecordingPort()
    link = ElmLink(port)
    for bad in ("04", "14 FF FF FF", "27 01", "2E F1 90 00", "31 01 FF 00", "11 01", "10 02"):
        with pytest.raises(ReadOnlyViolation):
            link.command(bad)
    assert port.written == b""


def test_link_tracks_auto_format_state() -> None:
    port = RecordingPort()
    link = ElmLink(port)
    link.command("ATCAF0")
    with pytest.raises(ReadOnlyViolation):
        link.command("0100")
    link.command("ATCAF1")
    link.command("0100")
    assert port.written == b"ATCAF0\rATCAF1\r0100\r"
