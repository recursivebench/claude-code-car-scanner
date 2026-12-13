"""Decode read-only OBD-II and UDS answers into plain values. Pure functions.

Sources for the tables: ISO 14229-1 negative response codes and identification DIDs (as listed in
python-udsoncan's documentation, https://udsoncan.readthedocs.io/en/latest/udsoncan/
questions_answers.html and the ISO 14229 tables it reproduces); SAE J1979 PID and mode 06 names
and units come from python-OBD's own tables (already a dependency), so they are not retyped here.
"""

from __future__ import annotations

from dataclasses import dataclass

# ISO 14229-1 negative response codes (the ones a read-only scan can meet, and a few more).
NRC_NAMES: dict[int, str] = {
    0x10: "generalReject",
    0x11: "serviceNotSupported",
    0x12: "subFunctionNotSupported",
    0x13: "incorrectMessageLengthOrInvalidFormat",
    0x14: "responseTooLong",
    0x21: "busyRepeatRequest",
    0x22: "conditionsNotCorrect",
    0x24: "requestSequenceError",
    0x25: "noResponseFromSubnetComponent",
    0x26: "failurePreventsExecutionOfRequestedAction",
    0x31: "requestOutOfRange",
    0x33: "securityAccessDenied",
    0x35: "invalidKey",
    0x36: "exceedNumberOfAttempts",
    0x37: "requiredTimeDelayNotExpired",
    0x70: "uploadDownloadNotAccepted",
    0x72: "generalProgrammingFailure",
    0x78: "requestCorrectlyReceived-ResponsePending",
    0x7E: "subFunctionNotSupportedInActiveSession",
    0x7F: "serviceNotSupportedInActiveSession",
    0x81: "rpmTooHigh",
    0x82: "rpmTooLow",
    0x83: "engineIsRunning",
    0x84: "engineIsNotRunning",
    0x88: "vehicleSpeedTooHigh",
    0x8F: "brakeSwitchNotClosed",
    0x90: "shifterLeverNotInPark",
    0x92: "voltageTooHigh",
    0x93: "voltageTooLow",
}

# ISO 14229-1 Annex C identification data identifiers (a car profile can name more).
IDENT_DIDS: dict[int, str] = {
    0xF180: "boot software identification",
    0xF181: "application software identification",
    0xF182: "application data identification",
    0xF186: "active diagnostic session",
    0xF187: "spare part number",
    0xF188: "ECU software number",
    0xF189: "ECU software version",
    0xF18A: "system supplier identifier",
    0xF18B: "ECU manufacturing date",
    0xF18C: "ECU serial number",
    0xF190: "VIN",
    0xF191: "ECU hardware number",
    0xF192: "supplier ECU hardware number",
    0xF193: "supplier ECU hardware version",
    0xF194: "supplier ECU software number",
    0xF195: "supplier ECU software version",
    0xF197: "system name or engine type",
    0xF19E: "ODX file identifier",
    0xF1A0: "manufacturer-specific F1A0",
}

# Mode 09 info types beyond python-OBD's short table (SAE J1979).
MODE09_NAMES: dict[int, str] = {
    0x00: "supported info types 01-20",
    0x01: "VIN message count",
    0x02: "VIN",
    0x03: "calibration ID message count",
    0x04: "calibration ID",
    0x05: "CVN message count",
    0x06: "calibration verification numbers",
    0x07: "in-use performance message count",
    0x08: "in-use performance tracking (spark)",
    0x09: "ECU name message count",
    0x0A: "ECU name",
    0x0B: "in-use performance tracking (compression)",
    0x0D: "engine serial number",
    0x0F: "exhaust regulation or type approval number",
    0x14: "auxiliary input/output status",
}

IPT_NAMES_SPARK = (
    "OBD monitoring conditions encountered",
    "ignition cycles",
    "catalyst B1 completions",
    "catalyst B1 conditions",
    "catalyst B2 completions",
    "catalyst B2 conditions",
    "O2 B1 completions",
    "O2 B1 conditions",
    "O2 B2 completions",
    "O2 B2 conditions",
    "EGR/VVT completions",
    "EGR/VVT conditions",
    "AIR completions",
    "AIR conditions",
    "EVAP completions",
    "EVAP conditions",
    "secondary O2 B1 completions",
    "secondary O2 B1 conditions",
    "secondary O2 B2 completions",
    "secondary O2 B2 conditions",
)

READINESS_SPARK = (
    # (byte index in the 4 data bytes of 01 41, available bit, incomplete bit, name)
    (1, 0, 4, "misfire"),
    (1, 1, 5, "fuel system"),
    (1, 2, 6, "comprehensive components"),
    (2, 0, 0, "catalyst"),
    (2, 1, 1, "heated catalyst"),
    (2, 2, 2, "evaporative system"),
    (2, 3, 3, "secondary air"),
    (2, 5, 5, "oxygen sensor"),
    (2, 6, 6, "oxygen sensor heater"),
    (2, 7, 7, "EGR/VVT"),
)


@dataclass(frozen=True)
class UdsResult:
    """Interpretation of one UDS or OBD response payload."""

    positive: bool
    service: int
    nrc: int | None
    nrc_name: str
    data: bytes


@dataclass(frozen=True)
class MonitorTest:
    """One mode 06 test result with its limits."""

    mid: int
    tid: int
    uasid: int
    value: float
    minimum: float
    maximum: float
    unit: str

    @property
    def passed(self) -> bool:
        """True when the value is within its limits."""
        return self.minimum <= self.value <= self.maximum


def interpret(request_sid: int, payload: bytes) -> UdsResult | None:
    """Classify a response payload to a request with service `request_sid`.

    Args:
        request_sid: The service byte that was sent.
        payload: The reassembled response payload.

    Returns:
        A UdsResult, or None when the payload does not answer that request.
    """
    if len(payload) >= 3 and payload[0] == 0x7F and payload[1] == request_sid:
        nrc = payload[2]
        return UdsResult(False, request_sid, nrc, NRC_NAMES.get(nrc, f"NRC 0x{nrc:02X}"), b"")
    if payload and payload[0] == (request_sid + 0x40) & 0xFF:
        return UdsResult(True, request_sid, None, "", payload[1:])
    return None


def ascii_text(data: bytes) -> str:
    """Printable text from an identifier, dropping padding and control bytes."""
    return "".join(chr(b) for b in data if 0x20 <= b < 0x7F).strip()


def supported_from_bitmap(base: int, bitmap: bytes) -> list[int]:
    """Decode a 4-byte 'supported' bitmap (PIDs, MIDs or info types).

    Args:
        base: The request's PID (0x00, 0x20, 0x40...).
        bitmap: The 4 bytes after the PID.

    Returns:
        The supported numbers, base+1 to base+32.
    """
    out: list[int] = []
    value = int.from_bytes(bitmap[:4].ljust(4, b"\0"), "big")
    for i in range(32):
        if value & (1 << (31 - i)):
            out.append(base + i + 1)
    return out


def obd_dtc(two: bytes) -> str:
    """Turn two DTC bytes into a code such as P0301."""
    letter = "PCBU"[two[0] >> 6]
    return f"{letter}{(two[0] >> 4) & 3}{two[0] & 0xF:X}{two[1]:02X}"


def obd_dtcs(data: bytes) -> list[str]:
    """Decode a mode 03/07/0A response body (after the 43/47/4A byte) on CAN.

    On CAN the first byte is the number of codes, then two bytes per code.
    """
    if not data:
        return []
    count, body = data[0], data[1:]
    codes = [obd_dtc(body[i : i + 2]) for i in range(0, min(len(body), 2 * count) - 1, 2)]
    return [c for c in codes if c != "P0000"]


def uds_dtcs(data: bytes) -> list[tuple[str, int]]:
    """Decode a 59 02 response body (after 59 02 and the availability mask).

    Args:
        data: Groups of 3 DTC bytes plus 1 status byte.

    Returns:
        (code text, status byte) pairs; the code is shown as the SAE-style letter code for its
        first two bytes plus the failure-type byte, e.g. ``C0051-00``.
    """
    out: list[tuple[str, int]] = []
    for i in range(0, len(data) - 3, 4):
        dtc = data[i : i + 3]
        out.append((f"{obd_dtc(dtc[:2])}-{dtc[2]:02X}", data[i + 3]))
    return out


def dtc_status_text(status: int) -> str:
    """Name the set bits of a UDS DTC status byte."""
    names = (
        "testFailed",
        "failedThisCycle",
        "pending",
        "confirmed",
        "notCompletedSinceClear",
        "failedSinceClear",
        "notCompletedThisCycle",
        "warningIndicator",
    )
    return ",".join(n for i, n in enumerate(names) if status & (1 << i)) or "none"


def readiness(data: bytes) -> list[tuple[str, str]]:
    """Decode the 4 data bytes of 01 01 or 01 41 for a spark engine.

    Returns:
        (monitor name, "complete" / "incomplete") for each monitor the car supports, plus the
        check-engine light state first.
    """
    if len(data) < 4:
        return []
    out = [("check-engine light", "ON" if data[0] & 0x80 else "off")]
    for idx, avail_bit, inc_bit, name in READINESS_SPARK:
        if idx == 1:
            avail = data[1] & (1 << avail_bit)
            incomplete = data[1] & (1 << inc_bit)
        else:
            avail = data[2] & (1 << avail_bit)
            incomplete = data[3] & (1 << inc_bit)
        if avail:
            out.append((name, "incomplete" if incomplete else "complete"))
    return out


def mode06_tests(data: bytes) -> list[MonitorTest]:
    """Decode a mode 06 response body (after the 46 byte): records of 9 bytes.

    Each record: MID, TID, UASID, value (2), min (2), max (2). Scaling comes from python-OBD's
    unit-and-scaling table; an unknown UASID is shown raw.
    """
    out: list[MonitorTest] = []
    for i in range(0, len(data) - 8, 9):
        mid, tid, uasid = data[i], data[i + 1], data[i + 2]
        raw = [data[i + 3 + 2 * k : i + 5 + 2 * k] for k in range(3)]
        scale, offset, signed, unit = _uas(uasid)
        vals = []
        for chunk in raw:
            v = int.from_bytes(chunk, "big")
            if signed and v & 0x8000:
                v -= 0x10000
            vals.append(round(v * scale + offset, 6))
        out.append(MonitorTest(mid, tid, uasid, vals[0], vals[1], vals[2], unit))
    return out


def _uas(uasid: int) -> tuple[float, float, bool, str]:
    try:
        from obd.UnitsAndScaling import UAS_IDS
    except ImportError:  # pragma: no cover - obd is a dependency
        return 1.0, 0.0, False, "raw"
    uas = UAS_IDS.get(uasid)
    if uas is None:
        return 1.0, 0.0, False, f"raw (UASID {uasid:02X} unknown)"
    return float(uas.scale), float(uas.offset), bool(uas.signed), str(uas.unit)


def pid_name(mode: int, pid: int, short: bool = False) -> str:
    """A name for a mode 01/06/09 number, from python-OBD's tables where it has one.

    Args:
        mode: 1, 6 or 9.
        pid: The PID, MID or info type.
        short: python-OBD's command name (e.g. MONITOR_O2_B1S1) instead of its description.
    """
    if mode == 9 and pid in MODE09_NAMES:
        return MODE09_NAMES[pid]
    try:
        import obd

        table = obd.commands[mode]
        if pid < len(table) and table[pid] is not None:
            return str(table[pid].name if short else table[pid].desc)
    except (ImportError, IndexError, KeyError):  # pragma: no cover
        pass
    return f"{mode:02X}{pid:02X}"


def in_use_ratios(data: bytes) -> list[tuple[str, int]]:
    """Decode mode 09 08 (after 49 08 and the count byte): 16-bit counters, spark names."""
    out: list[tuple[str, int]] = []
    for k in range(0, len(data) - 1, 2):
        name = IPT_NAMES_SPARK[k // 2] if k // 2 < len(IPT_NAMES_SPARK) else f"counter {k // 2}"
        out.append((name, int.from_bytes(data[k : k + 2], "big")))
    return out
