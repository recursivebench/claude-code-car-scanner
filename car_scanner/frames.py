"""Parse what an ELM327/STN adapter prints: monitor lines, responses, ISO-TP messages.

Pure functions only. Assumes headers on (``ATH1``) and, for requests, CAN auto-formatting on
(``ATCAF1``), so every response line carries its CAN ID and its ISO-TP PCI byte.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Lines the adapter prints instead of data. Values: short meaning for logs and summaries.
STATUS_WORDS: dict[str, str] = {
    "NO DATA": "no module answered before the timeout",
    "CAN ERROR": "the adapter could not talk on the bus (wrong speed, wiring, or bus off)",
    "BUFFER FULL": "the adapter's buffer overflowed: the serial link is slower than the bus",
    "STOPPED": "the adapter stopped because it received a character",
    "?": "the adapter did not understand the command",
    "UNABLE TO CONNECT": "no protocol answered",
    "BUS INIT": "bus initialisation (non-CAN protocols)",
    "BUS ERROR": "electrical bus error",
    "FB ERROR": "feedback error (wiring)",
    "DATA ERROR": "a frame failed the adapter's checks",
    "ACT ALERT": "the adapter saw no activity and went to low power",
    "LV RESET": "low-voltage reset of the adapter",
    "SEARCHING...": "the adapter is searching for a protocol",
    "OK": "command accepted",
}

_HEX = re.compile(r"[0-9A-F]+")


@dataclass(frozen=True)
class Frame:
    """One CAN frame as printed by the adapter in monitor or request mode."""

    can_id: int
    extended: bool
    data: bytes
    error: str = ""

    @property
    def id_text(self) -> str:
        """The ID as hex, 3 digits for 11-bit and 8 for 29-bit."""
        return f"{self.can_id:08X}" if self.extended else f"{self.can_id:03X}"


@dataclass(frozen=True)
class IsoTpMessage:
    """One reassembled ISO-TP message from one sender."""

    sender: int
    extended: bool
    payload: bytes
    complete: bool


def status_of(line: str) -> str | None:
    """Return the status word a line is, or None for data lines."""
    text = line.strip().upper()
    if text in STATUS_WORDS:
        return text
    for word in STATUS_WORDS:
        if word != "?" and text.startswith(word):
            return word
    return None


def parse_frame_line(line: str) -> Frame | None:
    """Parse one data line with headers on, with or without spaces.

    With spaces off the line length tells the ID size: 11-bit IDs are 3 hex digits, so the line
    has odd length; 29-bit IDs are 8 digits, so it has even length.

    Args:
        line: For example ``"158 00 00 02 EE 00 00 00 1C"``, ``"18 DA F1 28 02 7E 00"``,
            ``"1580000002EE0000001C"`` or ``"18DAF128027E00"``. A trailing ``<RX ERROR`` or
            ``<DATA ERROR`` marks the frame as damaged.

    Returns:
        A Frame, or None when the line is not a frame.
    """
    text = line.strip().upper()
    error = ""
    if "<" in text:
        text, _, tail = text.partition("<")
        error = tail.strip() or "ERROR"
        text = text.strip()
    if not text or status_of(text):
        return None
    tokens = text.split()
    if len(tokens) > 1:
        if not all(_HEX.fullmatch(t) for t in tokens):
            return None
        if len(tokens[0]) == 3 and all(len(t) == 2 for t in tokens[1:]):
            can_id, extended, rest = int(tokens[0], 16), False, tokens[1:]
        elif len(tokens) >= 4 and all(len(t) == 2 for t in tokens):
            can_id, extended, rest = int("".join(tokens[:4]), 16), True, tokens[4:]
        else:
            return None
        if len(rest) > 8:
            return None
        return Frame(can_id, extended, bytes(int(t, 16) for t in rest), error)
    if not _HEX.fullmatch(text):
        return None
    id_len = 3 if len(text) % 2 else 8
    if len(text) < id_len or len(text) - id_len > 16:
        return None
    return Frame(int(text[:id_len], 16), id_len == 8, bytes.fromhex(text[id_len:]), error)


def reassemble(frames: list[Frame]) -> list[IsoTpMessage]:
    """Reassemble ISO-TP messages from response frames, per sender, in arrival order.

    Handles single frames, first plus consecutive frames from several senders interleaved,
    and ignores flow-control frames. A message whose consecutive frames stop early is returned
    with ``complete=False`` and what arrived.

    Args:
        frames: Response frames with their PCI byte (headers on, CAN auto-formatting on).

    Returns:
        The messages, in the order their first frame arrived.
    """
    done: list[IsoTpMessage] = []
    open_msgs: dict[tuple[int, bool], tuple[int, bytearray, int]] = {}
    order: list[tuple[int, bool]] = []
    for frame in frames:
        if not frame.data or frame.error:
            continue
        key = (frame.can_id, frame.extended)
        pci = frame.data[0] >> 4
        if pci == 0:
            length = frame.data[0] & 0x0F
            body = frame.data[1 : 1 + length]
            done.append(
                IsoTpMessage(frame.can_id, frame.extended, bytes(body), len(body) == length)
            )
        elif pci == 1 and len(frame.data) >= 2:
            if key in open_msgs:
                _close(done, key, open_msgs)
            length = ((frame.data[0] & 0x0F) << 8) | frame.data[1]
            open_msgs[key] = (length, bytearray(frame.data[2:]), 1)
            order.append(key)
        elif pci == 2 and key in open_msgs:
            length, buf, expected = open_msgs[key]
            if frame.data[0] & 0x0F != expected & 0x0F:
                _close(done, key, open_msgs)
                continue
            buf.extend(frame.data[1:])
            if len(buf) >= length:
                done.append(IsoTpMessage(frame.can_id, frame.extended, bytes(buf[:length]), True))
                del open_msgs[key]
            else:
                open_msgs[key] = (length, buf, expected + 1)
    for key in order:
        if key in open_msgs:
            _close(done, key, open_msgs)
    return done


def _close(
    done: list[IsoTpMessage],
    key: tuple[int, bool],
    open_msgs: dict[tuple[int, bool], tuple[int, bytearray, int]],
) -> None:
    length, buf, _ = open_msgs.pop(key)
    done.append(IsoTpMessage(key[0], key[1], bytes(buf[:length]), False))


def parse_response(lines: list[str]) -> tuple[list[IsoTpMessage], list[str]]:
    """Split adapter output lines into reassembled messages and status words.

    Args:
        lines: Lines printed in answer to one request (echo already removed).

    Returns:
        (messages, statuses) where statuses are words like ``"NO DATA"``.
    """
    frames: list[Frame] = []
    statuses: list[str] = []
    for line in lines:
        word = status_of(line)
        if word:
            statuses.append(word)
            continue
        frame = parse_frame_line(line)
        if frame is not None:
            frames.append(frame)
    return reassemble(frames), statuses
