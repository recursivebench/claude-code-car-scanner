"""A small DBC reader and signal decoder (receive side only). Pure functions.

Supports what the opendbc files use: ``BO_`` messages, ``SG_`` signals in Motorola
(``@0``) or Intel (``@1``) byte order, signed or unsigned, scale and offset, ``VAL_`` value
names and ``CM_ SG_`` comments.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

_BO = re.compile(r"^BO_\s+(\d+)\s+(\w+)\s*:\s*(\d+)\s+(\w+)")
_SG = re.compile(
    r"^\s*SG_\s+(\w+)\s*:\s*(\d+)\|(\d+)@([01])([+-])\s*\(([^,]+),([^)]+)\)\s*"
    r"\[([^|]*)\|([^\]]*)\]\s*\"([^\"]*)\""
)
_VAL = re.compile(r"^VAL_\s+(\d+)\s+(\w+)\s+(.*);")
_CM = re.compile(r'^CM_\s+SG_\s+(\d+)\s+(\w+)\s+"([^"]*)";')
_CM_MSG = re.compile(r'^CM_\s+SG_\s+(\d+)\s+"([^"]*)";')

HOUSEKEEPING = ("COUNTER", "CHECKSUM")


@dataclass(frozen=True)
class Signal:
    """One signal inside a message."""

    name: str
    start: int
    length: int
    little_endian: bool
    signed: bool
    scale: float
    offset: float
    unit: str
    comment: str = ""
    values: tuple[tuple[int, str], ...] = ()

    @property
    def housekeeping(self) -> bool:
        """True for rolling counters and checksums, which change every frame by design."""
        return self.name.startswith(HOUSEKEEPING)


@dataclass(frozen=True)
class Message:
    """One CAN message definition."""

    can_id: int
    name: str
    length: int
    sender: str
    signals: tuple[Signal, ...]
    comment: str = ""


@dataclass
class Database:
    """Messages by CAN ID."""

    messages: dict[int, Message] = field(default_factory=dict)

    def by_name(self, name: str) -> Message | None:
        """Find a message by name (first match)."""
        return next((m for m in self.messages.values() if m.name == name), None)


def parse_dbc(text: str) -> Database:
    """Parse DBC text.

    Args:
        text: The file contents.

    Returns:
        A Database. Lines it does not understand are skipped.
    """
    raw: dict[int, dict] = {}
    current: int | None = None
    comments: dict[tuple[int, str], str] = {}
    msg_comments: dict[int, str] = {}
    values: dict[tuple[int, str], tuple[tuple[int, str], ...]] = {}
    for line in text.splitlines():
        if m := _BO.match(line):
            current = int(m.group(1))
            raw[current] = {
                "name": m.group(2),
                "length": int(m.group(3)),
                "sender": m.group(4),
                "signals": [],
            }
        elif (m := _SG.match(line)) and current is not None:
            raw[current]["signals"].append(m.groups())
        elif m := _VAL.match(line):
            pairs = re.findall(r'(-?\d+)\s+"([^"]*)"', m.group(3))
            values[(int(m.group(1)), m.group(2))] = tuple((int(k), v) for k, v in pairs)
        elif m := _CM.match(line):
            comments[(int(m.group(1)), m.group(2))] = m.group(3)
        elif m := _CM_MSG.match(line):
            msg_comments[int(m.group(1))] = m.group(2)
        elif not line.strip():
            current = None
    db = Database()
    for can_id, info in raw.items():
        sigs = tuple(
            Signal(
                name=g[0],
                start=int(g[1]),
                length=int(g[2]),
                little_endian=g[3] == "1",
                signed=g[4] == "-",
                scale=float(g[5]),
                offset=float(g[6]),
                unit=g[9],
                comment=comments.get((can_id, g[0]), ""),
                values=values.get((can_id, g[0]), ()),
            )
            for g in info["signals"]
        )
        db.messages[can_id] = Message(
            can_id, info["name"], info["length"], info["sender"], sigs, msg_comments.get(can_id, "")
        )
    return db


def load_dbc(path: Path) -> Database:
    """Read and parse a DBC file."""
    return parse_dbc(path.read_text(encoding="utf-8"))


def motorola_position(start: int) -> int:
    """Convert a DBC Motorola start bit (the signal's MSB) to an index from the frame's first bit.

    Index 0 is bit 7 of byte 0, index 7 is bit 0 of byte 0, index 8 is bit 7 of byte 1.
    """
    return (start // 8) * 8 + (7 - start % 8)


def extract_raw(data: bytes, signal: Signal) -> int | None:
    """Extract a signal's raw integer from frame bytes, or None if the frame is too short."""
    total = len(data) * 8
    mask = (1 << signal.length) - 1
    if signal.little_endian:
        if signal.start + signal.length > total:
            return None
        value = (int.from_bytes(data, "little") >> signal.start) & mask
    else:
        pos = motorola_position(signal.start)
        if pos + signal.length > total:
            return None
        value = (int.from_bytes(data, "big") >> (total - pos - signal.length)) & mask
    if signal.signed and value & (1 << (signal.length - 1)):
        value -= 1 << signal.length
    return value


def decode_signal(data: bytes, signal: Signal) -> float | None:
    """Physical value of one signal (raw times scale plus offset)."""
    raw = extract_raw(data, signal)
    if raw is None:
        return None
    return round(raw * signal.scale + signal.offset, 6)


def value_label(signal: Signal, value: float | None) -> str:
    """Value with its VAL_ name when it has one, e.g. ``4 (D)``."""
    if value is None:
        return "-"
    names = dict(signal.values)
    text = f"{value:g}"
    if value == int(value) and int(value) in names:
        text += f" ({names[int(value)]})"
    return f"{text} {signal.unit}".strip()


def decode_message(data: bytes, message: Message) -> dict[str, float | None]:
    """Decode every non-housekeeping signal of a message."""
    return {s.name: decode_signal(data, s) for s in message.signals if not s.housekeeping}


def signal_bits(signal: Signal) -> set[tuple[int, int]]:
    """The (byte, bit) positions a signal occupies, bit 7 being the byte's MSB."""
    out: set[tuple[int, int]] = set()
    if signal.little_endian:
        for k in range(signal.length):
            idx = signal.start + k
            out.add((idx // 8, idx % 8))
    else:
        pos = motorola_position(signal.start)
        for k in range(signal.length):
            idx = pos + k
            out.add((idx // 8, 7 - idx % 8))
    return out
