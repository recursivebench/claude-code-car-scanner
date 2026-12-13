"""The guard's two narrow grants, and every write-type service refused on 11-bit and 29-bit alike.

The first five tests are the source's (discovery kit) clear-codes and probe tests, with the one
change the protocol tracking needs: a granted request now also names the protocol it goes out on
(`protocol=6` for the clear, `protocol=7, priority="18"` for the probes). The rest are new.
"""

from __future__ import annotations

import pytest

from car_scanner import guard
from car_scanner.elm import ElmLink
from car_scanner.guard import Grants, ReadOnlyViolation, check_line, check_outgoing

ALL_GRANTS = Grants(clear_codes=True, command_probes=True)
HEADERS = (None, "7DF", "7E0", "DB33F1", "DA10F1", "DA28F1", "DA30F1", "DA53F1", "DA60F1", "DAEFF1")
# 11-bit and 29-bit request addresses as the adapter's ATSH takes them: functional, the engine,
# a body computer, the airbags, an arbitrary one.
ELEVEN_HEADERS = ("7DF", "7E0", "7E1", "760", "737", "7B0")
TWENTY_NINE_HEADERS = ("DB33F1", "DA10F1", "DA0EF1", "DA28F1", "DA53F1", "DAEFF1", "DA18F1")
PROTOCOLS = (None, 1, 3, 6, 7, 8, 9, 0xA, 0xC)
PRIORITIES = (None, "18", "00", "1F")
FORBIDDEN = (0x04, 0x05, 0x08, 0x11, 0x14, 0x23, 0x27, 0x28, 0x2C, 0x2E, 0x2F, 0x31, 0x34, 0x35,
             0x36, 0x37, 0x3D, 0x85, 0x87)  # fmt: skip
TAILS = ([], [0x00], [0x01], [0x03], [0x00, 0x00], [0x01, 0x00, 0x00], [0x03, 0x00, 0x00],
         [0xF1, 0x81, 0x00], [0xF1, 0x81, 0x03, 0x00], [0xFF, 0xFF, 0xFF])  # fmt: skip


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


# -- from the source, with the protocol named --------------------------------------------------


def test_clear_codes_is_refused_everywhere_without_the_grant() -> None:
    for header in HEADERS:
        for protocol in PROTOCOLS:
            for line in ("04", "04 00", "0400", "041", "14 FF FF FF", "14FFFFFF"):
                assert not check_line(line, header=header, protocol=protocol).allowed
    assert not check_outgoing(b"04\r").allowed
    assert not check_outgoing(b"04\r", header="7DF", protocol=6).allowed
    assert not check_outgoing(
        b"04\r", grants=Grants(command_probes=True), header="7DF", protocol=6
    ).allowed


def test_the_clear_grant_allows_exactly_one_form_on_one_address() -> None:
    armed = Grants(clear_codes=True)
    assert check_line("04", armed, "7DF", 6).allowed
    assert check_line("04", armed, "7DF", 6).kind == "clear"
    for header in HEADERS:
        if header != "7DF":
            assert not check_line("04", armed, header, 6).allowed, header
    for line in ("04 00", "0400", "041", "04 FF", "14 FF FF FF", "08 01", "11 01", "2E F1 90 00"):
        assert not check_line(line, armed, "7DF", 6).allowed, line
    assert not check_outgoing(
        b"04\r", auto_format=False, grants=armed, header="7DF", protocol=6
    ).allowed
    assert not check_outgoing(b"04\r04\r", grants=armed, header="7DF", protocol=6).allowed


def test_every_forbidden_service_stays_refused_with_every_grant_on() -> None:
    exceptions = {(0x04,), *guard.COMMAND_PROBES}
    for header in HEADERS:
        for protocol, priority in ((None, None), (6, None), (7, "18")):
            for sid in range(0x100):
                for tail in TAILS:
                    payload = [sid, *tail]
                    verdict = guard.check_bus_request(
                        payload, ALL_GRANTS, header, protocol, priority
                    )
                    if tuple(payload) in exceptions or sid in guard.ALLOWED_SERVICES:
                        continue
                    assert not verdict.allowed, (payload, header, protocol)
            for sid in FORBIDDEN:
                for line in (f"{sid:02X} 01", f"{sid:02X} 01 00", f"{sid:02X} FF 00 00"):
                    if tuple(bytes.fromhex(line.replace(" ", ""))) in exceptions:
                        continue
                    assert not check_line(line, ALL_GRANTS, header, protocol, priority).allowed
            for line in ("10 02", "10 03", "27 01", "27 02 00 00", "3E 01", "19 04 00 00 00 01"):
                assert not check_line(line, ALL_GRANTS, header, protocol, priority).allowed


def test_command_probes_are_two_exact_requests_to_five_computers_never_the_airbags() -> None:
    probes = Grants(command_probes=True)
    lines = ("2F F1 81 00", "31 03 00 00")
    for line in lines:
        for header in HEADERS:
            want = header in guard.PROBE_HEADERS
            assert check_line(line, probes, header, 7, "18").allowed is want, (line, header)
            assert not check_line(line, header=header, protocol=7, priority="18").allowed
            assert not check_line(line, Grants(clear_codes=True), header, 7, "18").allowed
    assert "DA53F1" not in guard.PROBE_HEADERS  # the airbag computer
    assert not any(h.startswith("DB") or len(h) == 3 for h in guard.PROBE_HEADERS)  # no broadcast
    others = ("2F F1 81 01", "2F F1 81 02", "2F F1 81 03", "2F F1 81 03 00", "2F F1 81 00 FF",
              "2F 01 32 00", "2F F1 81", "31 01 00 00", "31 02 00 00", "31 03 FF 00",
              "31 03 E2 00", "31 03 00 01", "31 03 00 00 00", "31 03", "31 01 FF 00")  # fmt: skip
    for line in others:
        for header in guard.PROBE_HEADERS:
            assert not check_line(line, probes, header, 7, "18").allowed, line
    assert not check_outgoing(
        b"2FF18100\r", auto_format=False, grants=probes, header="DA10F1", protocol=7, priority="18"
    ).allowed


def test_the_header_is_forgotten_on_a_reset_or_a_protocol_change() -> None:
    assert guard.header_after("AT SH 7DF", None) == "7DF"
    assert guard.header_after("ATSHDA28F1", "7DF") == "DA28F1"
    for line in ("ATZ", "ATWS", "ATD", "ATSP6", "AT SP 7"):
        assert guard.header_after(line, "7DF") is None
    assert guard.header_after("ATH1", "7DF") == "7DF"


def test_the_link_sends_clear_codes_once_per_run_and_only_when_granted() -> None:
    port = RecordingPort()
    link = ElmLink(port)
    link.command("ATSP6")
    link.command("ATSH7DF")
    with pytest.raises(ReadOnlyViolation):
        link.command("04")  # not granted
    assert link.grant_clear_once() is True
    link.command("ATSP6")  # the address is forgotten: the grant alone is not enough
    with pytest.raises(ReadOnlyViolation):
        link.command("04")
    link.command("ATSH7E0")
    with pytest.raises(ReadOnlyViolation):
        link.command("04")  # wrong address
    link.command("ATSH7DF")
    link.command("04")
    assert link.clears_sent == 1 and port.written.count(b"04\r") == 1
    with pytest.raises(ReadOnlyViolation):
        link.command("04")  # the grant is spent
    assert link.grant_clear_once() is False  # and cannot be given again on this link
    with pytest.raises(ReadOnlyViolation):
        link.command("04")
    assert port.written.count(b"04\r") == 1


def test_a_revoked_grant_sends_nothing_and_probes_need_their_flag() -> None:
    port = RecordingPort()
    link = ElmLink(port)
    link.command("ATSP6")
    link.command("ATSH7DF")
    assert link.grant_clear_once()
    link.revoke_clear()
    with pytest.raises(ReadOnlyViolation):
        link.command("04")
    link.command("ATSP7")
    link.command("ATCP18")
    link.command("ATSHDA10F1")
    for line in ("2FF18100", "31030000"):
        with pytest.raises(ReadOnlyViolation):
            link.command(line)
    assert b"04" not in port.written and b"2F" not in port.written and b"31" not in port.written
    probing = ElmLink(RecordingPort(), command_probes=True)
    probing.command("ATSP7")
    probing.command("ATCP18")
    probing.command("ATSHDA53F1")
    with pytest.raises(ReadOnlyViolation):
        probing.command("2FF18100")  # the airbag computer, even with the flag
    probing.command("ATSHDA10F1")
    probing.command("2FF18100")


# -- new: the protocol a grant holds on ----------------------------------------------------------


def test_the_clear_grant_holds_only_on_11_bit_can_set_by_hand() -> None:
    armed = Grants(clear_codes=True)
    assert check_line("04", armed, "7DF", 6).allowed
    assert check_line("04", armed, "7DF", 8).allowed  # 11-bit, 250 kbit
    for protocol in (None, 1, 2, 3, 4, 5, 7, 9, 0xA, 0xB, 0xC):
        verdict = check_line("04", armed, "7DF", protocol)
        assert not verdict.allowed, protocol
        assert "11-bit" in verdict.reason
    # 18DB33F1, the 29-bit broadcast, stays refused for a clear on every protocol.
    for protocol in PROTOCOLS:
        assert not check_line("04", armed, "DB33F1", protocol, "18").allowed


def test_probes_hold_only_on_29_bit_can_with_the_standard_priority() -> None:
    probes = Grants(command_probes=True)
    for header in guard.PROBE_HEADERS:
        assert check_line("2F F1 81 00", probes, header, 7, "18").allowed
        assert check_line("2F F1 81 00", probes, header, 9, "18").allowed
        for protocol in (None, 6, 8, 1, 0xA):
            assert not check_line("2F F1 81 00", probes, header, protocol, "18").allowed
        for priority in (None, "00", "1F"):
            assert not check_line("2F F1 81 00", probes, header, 7, priority).allowed


def test_every_write_type_service_is_refused_on_both_address_styles() -> None:
    """Whatever the address style, protocol, priority and grants: no write ever gets through."""
    writes = [sid for sid in range(0x100) if sid not in guard.ALLOWED_SERVICES]
    exceptions = {(0x04,), *guard.COMMAND_PROBES}
    styles = [(h, p) for h in ELEVEN_HEADERS for p in (6, 8)]
    styles += [(h, p) for h in TWENTY_NINE_HEADERS for p in (7, 9)]
    for header, protocol in styles:
        for priority in PRIORITIES:
            for grants in (guard.NO_GRANTS, Grants(clear_codes=True), ALL_GRANTS):
                for sid in writes:
                    for tail in TAILS:
                        payload = [sid, *tail]
                        if tuple(payload) in exceptions and grants != guard.NO_GRANTS:
                            continue  # checked exactly in the tests above
                        verdict = guard.check_bus_request(
                            payload, grants, header, protocol, priority
                        )
                        assert not verdict.allowed, (payload, header, protocol, grants)


def test_the_grants_only_open_their_one_address_on_both_styles() -> None:
    armed = ALL_GRANTS
    for header in ELEVEN_HEADERS:
        for protocol in (6, 8):
            assert check_line("04", armed, header, protocol).allowed is (header == "7DF")
            assert not check_line("2F F1 81 00", armed, header, protocol, "18").allowed
            assert not check_line("31 03 00 00", armed, header, protocol, "18").allowed
    for header in TWENTY_NINE_HEADERS:
        for protocol in (7, 9):
            assert not check_line("04", armed, header, protocol, "18").allowed
            want = header in guard.PROBE_HEADERS
            assert check_line("2F F1 81 00", armed, header, protocol, "18").allowed is want
    assert not check_line("2F F1 81 00", armed, "DA53F1", 7, "18").allowed  # the airbags


def test_reads_are_allowed_on_every_style_without_any_grant() -> None:
    for header in (*ELEVEN_HEADERS, *TWENTY_NINE_HEADERS, None):
        for protocol in PROTOCOLS:
            for line in ("01 00", "03", "07", "0A", "06 00", "09 02", "02 02 00", "22 F1 87",
                         "19 02 FF", "3E 00", "10 01"):  # fmt: skip
                assert check_line(line, header=header, protocol=protocol).allowed, line


def test_protocol_and_priority_tracking() -> None:
    assert guard.protocol_after("AT SP 6", None) == 6
    assert guard.protocol_after("ATSPA", 6) == 0xA
    assert guard.protocol_after("ATSP0", 6) is None  # auto-detect: unknown to the guard
    for line in ("ATZ", "ATWS", "ATD", "ATPC"):
        assert guard.protocol_after(line, 7) is None
    assert guard.protocol_after("ATH1", 7) == 7
    assert guard.priority_after("AT CP 18", None) == "18"
    assert guard.priority_after("ATSP7", "18") == "18"
    for line in ("ATZ", "ATWS", "ATD"):
        assert guard.priority_after(line, "18") is None


def test_the_link_needs_the_protocol_set_again_after_a_reset() -> None:
    port = RecordingPort()
    link = ElmLink(port)
    for cmd in ("ATSP6", "ATSH7DF"):
        link.command(cmd)
    assert link.grant_clear_once()
    link.command("ATSP0")  # auto-detect: the guard cannot know the protocol
    link.command("ATSH7DF")
    with pytest.raises(ReadOnlyViolation):
        link.command("04")
    link.command("ATSP7")  # 29-bit: 7DF would not be the OBD broadcast here
    link.command("ATSH7DF")
    with pytest.raises(ReadOnlyViolation):
        link.command("04")
    link.command("ATSP6")
    link.command("ATSH7DF")
    link.command("04")
    assert port.written.count(b"04\r") == 1


def test_the_link_sends_probes_only_on_29_bit_with_atcp18() -> None:
    port = RecordingPort()
    link = ElmLink(port, command_probes=True)
    link.command("ATSP6")
    link.command("ATSHDA28F1")
    with pytest.raises(ReadOnlyViolation):
        link.command("2FF18100")  # 11-bit: DA28F1 would be a different ID
    link.command("ATSP7")
    link.command("ATSHDA28F1")
    with pytest.raises(ReadOnlyViolation):
        link.command("2FF18100")  # priority not set since the link started
    link.command("ATCP18")
    link.command("2FF18100")
    link.command("ATZ")
    link.command("ATSP7")
    link.command("ATSHDA28F1")
    with pytest.raises(ReadOnlyViolation):
        link.command("31030000")  # the reset forgot the priority
    assert port.written.count(b"2FF18100\r") == 1
