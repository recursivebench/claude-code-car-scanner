"""Read-only allow-list for everything the scanner sends to the adapter.

Two kinds of line reach the adapter:

* Adapter commands (``AT...`` and the STN chip's ``ST...``). They configure the cable itself;
  only a fixed list is allowed, matched by full regular expression. Commands that would make
  the adapter acknowledge or answer frames on the bus (``ATCSM0``), wake the bus, write the
  adapter's memory (``ATPP``, ``ATSD``) or change flow-control behaviour are not on it.
* Bus requests (hex bytes). The adapter transmits these on the car's CAN bus. The first byte is
  the service ID; only the read services below are allowed, each with its allowed sub-functions
  and lengths. Mode 04 (clear codes), 08, 11 (reset), 14 (clear DTCs), 27 (security access),
  28, 2E (write), 2F (IO control), 31 (routines), 34-37 (download/upload), 3D, 85 and every
  session other than the default one (10 01) are refused.

`check_outgoing` is called by `ElmLink._write`, the only function that writes to the port.

Two narrow exceptions exist, both off unless the caller passes a `Grants` that turns them on, and
both matched as exact bytes on an exact request address (the adapter's `ATSH` header) on the
right kind of CAN (the adapter's `ATSP` protocol and, for 29-bit, its `ATCP` priority byte). The
link tracks all three; a reset forgets them, so a granted request needs them set again first:

* `Grants.clear_codes`: OBD mode 04, exactly the one byte ``04``, only with the header ``7DF``
  (the standard OBD broadcast address) on an 11-bit CAN protocol (6 or 8). The link hands this
  grant out for one write only, after the person at the car confirmed it (see
  `ElmLink.grant_clear_once`).
* `Grants.command_probes`: the two requests in `COMMAND_PROBES`, only to the computers in
  `PROBE_HEADERS` (never the airbag computer, never a broadcast address), on a 29-bit CAN
  protocol (7 or 9) with the priority byte 18. They ask whether a computer has a control service
  at all, in a form that cannot start, stop or change anything. The addresses are one car's (the
  2015-20 Honda Fit, see profiles/honda_fit_2015_2020.toml); on any other car no probe can go
  out.

Why the protocol matters: the adapter builds the CAN ID from the header and the protocol. The
same ``ATSH 7DF`` on a 29-bit protocol, or ``ATSH DA28F1`` on an 11-bit one, would put the
request on a different ID than the one the grant was written for. So a grant holds only when the
protocol is known (set with ``ATSP``, not found by auto-detect) and is the kind its address
belongs to.

UDS 14 (clear), every non-default session, security access, writes, resets, mode 08 and every
other form of 2F and 31 stay refused whatever the grants are.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Single byte used to stop monitor mode. The ELM327 stops on any received character; a space is
# ignored by its command parser, so if it is kept in the input buffer it changes nothing.
INTERRUPT = b" "

# Adapter commands, after removing spaces and upper-casing. Full-match patterns.
ADAPTER_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"ATZ", "reset adapter"),
    (r"ATWS", "warm start adapter"),
    (r"ATD", "adapter defaults"),
    (r"ATI", "adapter version"),
    (r"AT@1", "adapter description"),
    (r"ATE[01]", "echo off/on"),
    (r"ATL[01]", "linefeeds off/on"),
    (r"ATS[01]", "spaces off/on"),
    (r"ATH[01]", "headers off/on"),
    (r"ATD[01]", "show DLC off/on"),
    (r"ATM0", "do not save protocol"),
    (r"ATSP[0-9A-C]", "set protocol"),
    (r"ATDP", "describe protocol"),
    (r"ATDPN", "describe protocol number"),
    (r"ATRV", "adapter voltage"),
    (r"ATCAF[01]", "CAN auto-formatting off/on"),
    (r"ATCFC1", "CAN flow control on (default)"),
    (r"ATCSM1", "CAN silent monitoring on (never acknowledge frames)"),
    (r"ATMA", "monitor all"),
    (r"ATAR", "automatic receive filter"),
    (r"ATCRA([0-9A-F]{3}|[0-9A-F]{8})?", "receive address filter"),
    (r"ATCF([0-9A-F]{3}|[0-9A-F]{8})", "receive ID filter"),
    (r"ATCM([0-9A-F]{3}|[0-9A-F]{8})", "receive ID mask"),
    (r"ATSH([0-9A-F]{3}|[0-9A-F]{6})", "set request header"),
    (r"ATCP[0-9A-F]{2}", "set 29-bit priority byte"),
    (r"ATST[0-9A-F]{2}", "response timeout"),
    (r"ATAT[012]", "adaptive timing"),
    (r"ATPC", "close protocol"),
    (r"ATBRD[0-9A-F]{2}", "try serial baud divisor (reverts if not confirmed)"),
    (r"STDI", "STN device ID"),
    (r"STI", "STN firmware ID"),
    (r"STIX", "STN extended ID"),
    (r"STMA", "STN monitor all (frames treated as ISO 15765)"),
    (r"STM", "STN monitor raw CAN through the current filters"),
    (r"STFCP", "STN clear pass filters (flow-control filters are left alone)"),
    (r"STF(PA|AP)[0-9A-F]{3,8},[0-9A-F]{3,8}", "STN add pass filter"),
    (r"STBR\d{4,7}", "STN switch serial baud (reverts if not confirmed)"),
)
_ADAPTER_RES = tuple(re.compile(p) for p, _ in ADAPTER_PATTERNS)
_BAUD_SWITCH = re.compile(r"ATBRD[0-9A-F]{2}|STBR\d{4,7}")

# Read services allowed on the bus, with what may follow the service byte.
OBD_READ_MODES = (0x01, 0x02, 0x03, 0x06, 0x07, 0x09, 0x0A)
UDS_READ_SERVICES = (0x10, 0x19, 0x22, 0x3E)
ALLOWED_SERVICES = OBD_READ_MODES + UDS_READ_SERVICES

# Named so the tests and the refusal message can say why.
FORBIDDEN_NAMES: dict[int, str] = {
    0x04: "OBD clear codes",
    0x05: "OBD O2 sensor test (non-CAN)",
    0x08: "OBD on-board test control",
    0x11: "UDS ECU reset",
    0x14: "UDS clear diagnostic information",
    0x23: "UDS read memory by address",
    0x27: "UDS security access",
    0x28: "UDS communication control",
    0x2C: "UDS dynamically define identifier",
    0x2E: "UDS write data by identifier",
    0x2F: "UDS input/output control",
    0x31: "UDS routine control",
    0x34: "UDS request download",
    0x35: "UDS request upload",
    0x36: "UDS transfer data",
    0x37: "UDS request transfer exit",
    0x3D: "UDS write memory by address",
    0x85: "UDS control DTC setting",
    0x87: "UDS link control",
}

ALLOWED_DTC_SUBFUNCTIONS = (0x01, 0x02, 0x0A)  # count, by status mask, all supported

# -- the two narrow exceptions (see the module docstring) ----------------------------------------

CLEAR_CODES_REQUEST = (0x04,)
CLEAR_CODES_HEADER = "7DF"
# ELM327 protocol numbers (ATSP): 6 = CAN 11-bit 500 kbit, 7 = 29-bit 500, 8 = 11-bit 250,
# 9 = 29-bit 250. A grant's address only means what it was written for on its own kind.
ELEVEN_BIT_PROTOCOLS = (6, 8)
TWENTY_NINE_BIT_PROTOCOLS = (7, 9)
PROBE_PRIORITY = "18"

# Exact request bytes -> what they ask. ISO 14229-1:2013: Table E.1 and 12.2.1 (returnControlToECU
# gets a positive answer "even if the dataIdentifier is currently not under tester control", and
# F181 is an identification text, not an input or output); 13.2.1.4 and Table 383
# (requestRoutineResults returns results only; a routine never started answers 0x24); Table F.1
# (routine identifiers 0x0000-0x00FF are reserved, so no routine has the number 0x0000).
COMMAND_PROBES: dict[tuple[int, ...], str] = {
    (0x2F, 0xF1, 0x81, 0x00): "IO control: return control to the ECU, for the software-ID text",
    (0x31, 0x03, 0x00, 0x00): "routine control: request results of reserved routine 0000",
}
# Request headers (ATSH, 29-bit physical) the probes may go to: engine, VSA, EPS, gauge, gateway.
# The airbag computer (DA53F1) is deliberately absent, and so is every broadcast address.
PROBE_HEADERS = ("DA10F1", "DA28F1", "DA30F1", "DA60F1", "DAEFF1")


@dataclass(frozen=True)
class Grants:
    """Exceptions to the read-only list that the caller turned on. All off by default."""

    clear_codes: bool = False
    command_probes: bool = False


NO_GRANTS = Grants()


class ReadOnlyViolation(RuntimeError):
    """Raised before sending anything outside the scanner's read-only allow-list."""


@dataclass(frozen=True)
class Verdict:
    """Result of checking one outgoing line."""

    allowed: bool
    kind: str
    reason: str


def _normalise(line: str) -> str:
    return line.replace(" ", "").upper()


def _hex_bytes(text: str) -> list[int] | None:
    if not text or len(text) % 2 or not re.fullmatch(r"[0-9A-F]+", text):
        return None
    return [int(text[i : i + 2], 16) for i in range(0, len(text), 2)]


def _granted(
    payload: list[int],
    grants: Grants,
    header: str | None,
    protocol: int | None,
    priority: str | None,
) -> Verdict | None:
    """The verdict for a request that only a grant can allow; None when no grant covers it."""
    key = tuple(payload)
    if key == CLEAR_CODES_REQUEST and grants.clear_codes:
        if header != CLEAR_CODES_HEADER:
            return Verdict(False, "bus", "clear codes only goes to the OBD address 7DF")
        if protocol not in ELEVEN_BIT_PROTOCOLS:
            return Verdict(
                False, "bus", "clear codes only goes to 7DF on 11-bit CAN set with ATSP 6 or 8"
            )
        return Verdict(True, "clear", "OBD clear codes, confirmed by the person at the car")
    if key in COMMAND_PROBES and grants.command_probes:
        if header not in PROBE_HEADERS:
            return Verdict(
                False, "bus", f"command probes never go to {header or 'an unknown address'}"
            )
        if protocol not in TWENTY_NINE_BIT_PROTOCOLS or priority != PROBE_PRIORITY:
            return Verdict(
                False, "bus", "command probes only go out on 29-bit CAN set with ATSP and ATCP18"
            )
        return Verdict(True, "probe", COMMAND_PROBES[key])
    return None


def check_bus_request(
    payload: list[int],
    grants: Grants = NO_GRANTS,
    header: str | None = None,
    protocol: int | None = None,
    priority: str | None = None,
) -> Verdict:
    """Decide whether a request payload (service byte first) may be sent.

    Args:
        payload: Request bytes, service ID first, without ISO-TP length byte.
        grants: The exceptions that are turned on (none by default).
        header: The adapter's current request header (ATSH), None when not known.
        protocol: The protocol set with ATSP (6 to 9 for CAN), None when not known or auto.
        priority: The 29-bit priority byte set with ATCP, None when not known.

    Returns:
        A Verdict; `allowed` is False for anything that is neither on the read allow-list nor
        exactly one of the granted requests on its allowed address and protocol.
    """
    if not payload:
        return Verdict(False, "bus", "empty request")
    granted = _granted(payload, grants, header, protocol, priority)
    if granted is not None:
        return granted
    sid, args = payload[0], payload[1:]
    if sid not in ALLOWED_SERVICES:
        name = FORBIDDEN_NAMES.get(sid, "not a read service on the allow-list")
        return Verdict(False, "bus", f"service {sid:02X} refused ({name})")
    if sid in (0x01, 0x02) and not 1 <= len(args) <= 6:
        return Verdict(False, "bus", f"mode {sid:02X} needs 1 to 6 PID bytes")
    if sid in (0x03, 0x07, 0x0A) and args:
        return Verdict(False, "bus", f"mode {sid:02X} takes no arguments")
    if sid in (0x06, 0x09) and len(args) > 1:
        return Verdict(False, "bus", f"mode {sid:02X} takes at most one byte")
    if sid == 0x3E and args not in ([0x00], [0x80]):
        return Verdict(False, "bus", "TesterPresent only as 3E 00 or 3E 80")
    if sid == 0x10 and args != [0x01]:
        return Verdict(False, "bus", "DiagnosticSessionControl only to the default session (10 01)")
    if sid == 0x19:
        if not args or args[0] not in ALLOWED_DTC_SUBFUNCTIONS:
            return Verdict(False, "bus", "ReadDTCInformation only sub-functions 01, 02, 0A")
        want = 1 if args[0] == 0x0A else 2
        if len(args) != want:
            return Verdict(False, "bus", f"19 {args[0]:02X} has the wrong length")
    if sid == 0x22 and (not args or len(args) % 2 or len(args) > 8):
        return Verdict(False, "bus", "ReadDataByIdentifier needs 1 to 4 two-byte identifiers")
    return Verdict(True, "bus", "read request")


def check_line(
    line: str,
    grants: Grants = NO_GRANTS,
    header: str | None = None,
    protocol: int | None = None,
    priority: str | None = None,
) -> Verdict:
    """Classify one command line (without the trailing carriage return).

    Args:
        line: What would be typed to the adapter, e.g. ``"AT SH 7E0"`` or ``"22 F1 90"``.
        grants: The exceptions that are turned on (none by default).
        header: The adapter's current request header, None when not known.
        protocol: The protocol set with ATSP, None when not known or auto.
        priority: The 29-bit priority byte set with ATCP, None when not known.

    Returns:
        A Verdict saying whether it may be sent.
    """
    text = _normalise(line)
    if not text:
        return Verdict(False, "empty", "empty line repeats the previous command; refused")
    if text.startswith(("AT", "ST")):
        for regex, (_, desc) in zip(_ADAPTER_RES, ADAPTER_PATTERNS, strict=True):
            if regex.fullmatch(text):
                return Verdict(True, "adapter", desc)
        return Verdict(False, "adapter", f"adapter command {text} is not on the allow-list")
    # ELM327 accepts one trailing hex digit after an OBD request: the number of replies to wait
    # for. Strip it for the check only when the remainder is an OBD mode.
    body = text
    if len(text) % 2 == 1 and len(text) >= 3 and int(text[:2], 16) in OBD_READ_MODES:
        body = text[:-1]
    payload = _hex_bytes(body)
    if payload is None:
        return Verdict(False, "bus", f"not hex bytes: {line!r}")
    return check_bus_request(payload, grants, header, protocol, priority)


def check_outgoing(
    data: bytes,
    previous_line: str | None = None,
    auto_format: bool = True,
    grants: Grants = NO_GRANTS,
    header: str | None = None,
    protocol: int | None = None,
    priority: str | None = None,
) -> Verdict:
    """Check the exact bytes about to be written to the adapter.

    Args:
        data: Bytes for the serial port: one command plus ``\\r``, the monitor interrupt, or a
            bare ``\\r`` confirming a baud switch.
        previous_line: The last command line sent, used only to allow the baud handshake.
        auto_format: Whether CAN auto-formatting is on (``ATCAF1``, the default). With it off
            the adapter sends the hex bytes as the raw frame, so the first byte would be the
            ISO-TP length, not the service; every bus request is then refused.
        grants: The exceptions that are turned on (none by default).
        header: The adapter's current request header, None when not known.
        protocol: The protocol set with ATSP, None when not known or auto.
        priority: The 29-bit priority byte set with ATCP, None when not known.

    Returns:
        A Verdict.
    """
    if data == INTERRUPT:
        return Verdict(True, "interrupt", "stop monitor mode")
    if data == b"\r":
        if previous_line is not None and _BAUD_SWITCH.fullmatch(_normalise(previous_line)):
            return Verdict(True, "handshake", "confirm baud switch")
        return Verdict(False, "empty", "bare carriage return repeats the previous command")
    if not data.endswith(b"\r") or b"\r" in data[:-1] or b"\n" in data:
        return Verdict(False, "framing", "one command per write, ending in a carriage return")
    try:
        line = data[:-1].decode("ascii")
    except UnicodeDecodeError:
        return Verdict(False, "framing", "non-ASCII bytes")
    verdict = check_line(line, grants, header, protocol, priority)
    if verdict.kind in ("bus", "clear", "probe") and not auto_format:
        return Verdict(False, "bus", "bus requests are refused while CAN auto-formatting is off")
    return verdict


def auto_format_after(line: str, current: bool) -> bool:
    """CAN auto-formatting state after sending `line` (resets turn it back on)."""
    text = _normalise(line)
    if text in ("ATCAF0", "ATCAF1"):
        return text == "ATCAF1"
    if text in ("ATZ", "ATWS", "ATD"):
        return True
    return current


def header_after(line: str, current: str | None) -> str | None:
    """The request header after sending `line`: set by ATSH, forgotten on a reset or a protocol
    change (so a granted request needs its address set again, explicitly, first)."""
    text = _normalise(line)
    if text.startswith("ATSH"):
        return text[4:]
    if text in ("ATZ", "ATWS", "ATD") or text.startswith("ATSP"):
        return None
    return current


def protocol_after(line: str, current: int | None) -> int | None:
    """The protocol after sending `line`: set by ATSP1 to ATSPC; unknown (None) after ATSP0
    (auto-detect: the adapter picks one the guard cannot see), a reset or ATPC."""
    text = _normalise(line)
    if re.fullmatch(r"ATSP[0-9A-C]", text):
        number = int(text[4], 16)
        return number or None
    if text in ("ATZ", "ATWS", "ATD", "ATPC"):
        return None
    return current


def priority_after(line: str, current: str | None) -> str | None:
    """The 29-bit priority byte after sending `line`: set by ATCP, unknown after a reset."""
    text = _normalise(line)
    if re.fullmatch(r"ATCP[0-9A-F]{2}", text):
        return text[4:]
    if text in ("ATZ", "ATWS", "ATD"):
        return None
    return current


def require_allowed(
    data: bytes,
    previous_line: str | None = None,
    auto_format: bool = True,
    grants: Grants = NO_GRANTS,
    header: str | None = None,
    protocol: int | None = None,
    priority: str | None = None,
) -> Verdict:
    """Raise ReadOnlyViolation unless `check_outgoing` allows the bytes; return the verdict."""
    verdict = check_outgoing(data, previous_line, auto_format, grants, header, protocol, priority)
    if not verdict.allowed:
        raise ReadOnlyViolation(
            f"Refusing to send {data!r}: {verdict.reason}. Nothing was sent to the car."
        )
    return verdict
