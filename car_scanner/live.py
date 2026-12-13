"""Live values: the standard ones every car has, and the sweep for manufacturer identifiers.

Pure functions and tables only; the requests are sent by scanner.py.

Standard values (service 01) are named and scaled from SAE J1979. Manufacturer identifiers
(service 22) are asked only on the computers and in the ranges a car profile lists, and nothing
here names one: an identifier that answers is recorded as "answers, meaning unknown, N bytes".
Naming it takes evidence from your own car (what changes when you do what), which this scanner
does not claim.

Sources: SAE J1979 / ISO 15031-5 service 01 formulas, as tabulated at
https://en.wikipedia.org/wiki/OBD-II_PIDs; ISO 14229-1:2013 Annex C, Table C.1 (data identifier
ranges: F100-F1FF identification, F400-F4FF the OBD values under a second address).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

# The sweep's default time budget, all computers together, and its stop rules.
SWEEP_SECONDS = 120.0
MAX_BUSY = 3  # busy answers (NRC 21) from one computer: leave it alone
BUSY_WAIT_S = 1.0  # wait this long after a busy answer before the next request
MAX_SILENT_IN_A_ROW = 5  # unanswered requests in a row: the computer went quiet, leave it
MAX_ERRORS = 3  # adapter error lines for one computer
CAN_ERROR_WINDOW = 10  # a CAN error burst: this many errors ...
CAN_ERROR_BURST = 3  # ... within the last CAN_ERROR_WINDOW requests stops the whole sweep
# The first identifiers asked in F400-F4FF; if none of them answers the rest is skipped.
OBD_RANGE_TASTE = (0xF400, 0xF40C, 0xF405)


@dataclass(frozen=True)
class Standard:
    """One standard OBD value: its plain name, unit and formula (SAE J1979)."""

    name: str
    unit: str
    size: int
    value: Callable[[bytes], float]


def _u16(d: bytes) -> int:
    return d[0] * 256 + d[1]


STANDARD: dict[int, Standard] = {
    0x04: Standard("engine load", "%", 1, lambda d: d[0] * 100 / 255),
    0x05: Standard("coolant temperature", "°C", 1, lambda d: d[0] - 40),
    0x06: Standard("short-term fuel trim", "%", 1, lambda d: (d[0] - 128) * 100 / 128),
    0x07: Standard("long-term fuel trim", "%", 1, lambda d: (d[0] - 128) * 100 / 128),
    0x0B: Standard("intake manifold pressure", "kPa", 1, lambda d: float(d[0])),
    0x0C: Standard("engine speed", "rpm", 2, lambda d: _u16(d) / 4),
    0x0D: Standard("vehicle speed", "km/h", 1, lambda d: float(d[0])),
    0x0E: Standard("ignition timing", "° before TDC", 1, lambda d: d[0] / 2 - 64),
    0x0F: Standard("intake air temperature", "°C", 1, lambda d: d[0] - 40),
    0x10: Standard("air flow", "g/s", 2, lambda d: _u16(d) / 100),
    0x11: Standard("throttle position", "%", 1, lambda d: d[0] * 100 / 255),
    0x1F: Standard("time since engine start", "s", 2, lambda d: float(_u16(d))),
    0x21: Standard("distance with the engine light on", "km", 2, lambda d: float(_u16(d))),
    0x2E: Standard("evaporative purge", "%", 1, lambda d: d[0] * 100 / 255),
    0x2F: Standard("fuel level", "%", 1, lambda d: d[0] * 100 / 255),
    0x30: Standard("warm-ups since codes cleared", "", 1, lambda d: float(d[0])),
    0x31: Standard("distance since codes cleared", "km", 2, lambda d: float(_u16(d))),
    0x33: Standard("barometric pressure", "kPa", 1, lambda d: float(d[0])),
    0x42: Standard("control module voltage", "V", 2, lambda d: _u16(d) / 1000),
    0x46: Standard("outside air temperature", "°C", 1, lambda d: d[0] - 40),
    0x49: Standard("accelerator pedal position", "%", 1, lambda d: d[0] * 100 / 255),
    0x5C: Standard("engine oil temperature", "°C", 1, lambda d: d[0] - 40),
}
# Shown first, in this order, when the car supports them.
HEADLINE_PIDS = (0x0C, 0x05, 0x0F, 0x04, 0x11, 0x0B, 0x42, 0x06, 0x07, 0x0E, 0x1F, 0x33)


def standard_row(pid: int, data: bytes) -> dict[str, Any]:
    """One standard value: named and scaled when its formula is in STANDARD."""
    std = STANDARD.get(pid)
    row: dict[str, Any] = {"pid": f"{pid:02X}", "raw": data.hex().upper()}
    if std is not None and len(data) >= std.size:
        row.update(name=std.name, unit=std.unit, value=round(std.value(data), 2))
    return row


def standard_rows(snapshot: dict[str, str]) -> list[dict[str, Any]]:
    """Every value of a standard snapshot ({pid hex: data hex}), the headline ones first."""
    order = {pid: k for k, pid in enumerate(HEADLINE_PIDS)}
    pids = sorted((int(p, 16) for p in snapshot), key=lambda p: (order.get(p, 99), p))
    return [standard_row(p, bytes.fromhex(snapshot[f"{p:02X}"])) for p in pids]


def standard_text(row: dict[str, Any]) -> str:
    """One standard value as a line: "engine speed 750 rpm (PID 0C)"."""
    if "name" in row:
        unit = f" {row['unit']}" if row["unit"] else ""
        return f"{row['name']} {row['value']:g}{unit} (PID {row['pid']})"
    return f"PID {row['pid']}: {row['raw']} (no formula here; see SAE J1979)"


def budget_for(share: float, total: float = SWEEP_SECONDS) -> float:
    """Seconds one computer gets out of the sweep's total."""
    return round(total * share, 1)


def describe(did: int, data: bytes) -> str:
    """What an answering identifier is, without guessing its meaning."""
    size = f"{len(data)} byte{'s' if len(data) != 1 else ''}"
    if 0xF100 <= did <= 0xF1FF:
        return f"identification block (not live data), {size}"
    if 0xF400 <= did <= 0xF4FF:
        std = STANDARD.get(did & 0xFF)
        what = std.name if std else f"PID {did & 0xFF:02X}"
        return f"the standard {what} under its second address, {size}"
    return f"answers, meaning unknown, {size}"


def tally(sweep: dict[str, Any]) -> dict[str, int]:
    """How many identifiers answered, by kind: identification, standard, unknown."""
    counts = {"ident": 0, "standard": 0, "unknown": 0}
    for m in sweep.get("modules") or []:
        for did_hex in m.get("answered") or {}:
            did = int(did_hex, 16)
            if 0xF100 <= did <= 0xF1FF:
                counts["ident"] += 1
            elif 0xF400 <= did <= 0xF4FF:
                counts["standard"] += 1
            else:
                counts["unknown"] += 1
    return counts
