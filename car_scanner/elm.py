"""Talk to an ELM327/STN adapter over a serial port, through the read-only guard.

`ElmLink._write` is the only place in the scanner that writes to the adapter, and it calls
`guard.require_allowed` on the exact bytes first. Everything else (commands, monitor mode) goes
through it. The link keeps track of what the guard needs to know about the adapter's state:
CAN auto-formatting, the request header (ATSH), the protocol (ATSP) and the 29-bit priority
byte (ATCP).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, TextIO

from car_scanner import guard
from car_scanner.frames import status_of
from car_scanner.plug import PLUG_TEXT

PROMPT = b">"
FALLBACK_BAUDS = (115200, 38400, 500000, 230400, 9600)


class SerialLike(Protocol):
    """The part of pyserial's Serial the link uses; the simulator implements it too."""

    baudrate: int

    @property
    def in_waiting(self) -> int: ...

    def write(self, data: bytes) -> int | None: ...

    def read(self, size: int = 1) -> bytes: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class MonitorStats:
    """What one monitor window produced."""

    command: str
    seconds: float
    lines: int
    buffer_full: int
    restarts: int
    unsupported: bool
    statuses: tuple[str, ...]


class ElmLink:
    """A guarded command/response link to the adapter.

    Args:
        port: An open serial port (or the simulator).
        clock: Monotonic seconds; the simulator passes its virtual clock.
        sleep: Sleep function matching `clock`.
        transcript: Optional text file; every byte sent and line received is logged with time.
            It holds raw answers (the VIN among them), so the scanner only opens one on request.
        command_probes: Let the two command-row probe requests through (guard.COMMAND_PROBES);
            off unless the run was started with the flag for them.
    """

    def __init__(
        self,
        port: SerialLike,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        transcript: TextIO | None = None,
        command_probes: bool = False,
    ) -> None:
        self._port = port
        self.clock = clock
        self.sleep = sleep
        self._transcript = transcript
        self._last_line: str | None = None
        self._auto_format = True
        self._header: str | None = None
        self._protocol: int | None = None
        self._priority: str | None = None
        self._command_probes = command_probes
        self._clear_grants = 0
        self.clears_sent = 0
        self.t0 = clock()

    # -- the one write -------------------------------------------------------------------------

    def _write(self, data: bytes) -> None:
        """Write bytes to the adapter after the guard allows them. The only write path."""
        grants = guard.Grants(self._clear_grants > 0, self._command_probes)
        verdict = guard.require_allowed(
            data,
            self._last_line,
            self._auto_format,
            grants,
            self._header,
            self._protocol,
            self._priority,
        )
        if verdict.kind == "clear":
            self._clear_grants -= 1  # the grant is spent before the byte leaves
            self.clears_sent += 1
        self._port.write(data)
        self._log(">>", data.decode("ascii", errors="replace").replace("\r", "\\r"))
        if data.endswith(b"\r") and len(data) > 1:
            line = data[:-1].decode("ascii")
            self._last_line = line
            self._auto_format = guard.auto_format_after(line, self._auto_format)
            self._header = guard.header_after(line, self._header)
            self._protocol = guard.protocol_after(line, self._protocol)
            self._priority = guard.priority_after(line, self._priority)

    def grant_clear_once(self) -> bool:
        """Allow exactly one OBD mode 04 write on this link, ever. False when already used.

        Called only by the clear-codes step after the person at the car confirmed it. The grant
        is spent by the next ``04`` to the address 7DF on 11-bit CAN; a second one is refused
        like any other.
        """
        if self._clear_grants or self.clears_sent:
            return False
        self._clear_grants = 1
        return True

    def revoke_clear(self) -> None:
        """Take back an unused clear grant (the step stopped before sending)."""
        self._clear_grants = 0

    # -- helpers ------------------------------------------------------------------------------

    def now(self) -> float:
        """Seconds since the link was created."""
        return round(self.clock() - self.t0, 4)

    def _log(self, direction: str, text: str) -> None:
        if self._transcript is not None:
            self._transcript.write(f"{self.now():10.4f} {direction} {text}\n")

    def _read_chunk(self) -> bytes:
        waiting = self._port.in_waiting
        return self._port.read(waiting if waiting > 0 else 1)

    def _read_until_prompt(self, timeout: float) -> tuple[list[str], bool]:
        buf = b""
        deadline = self.clock() + timeout
        while self.clock() < deadline:
            chunk = self._read_chunk()
            if chunk:
                buf += chunk
                if buf.rstrip().endswith(PROMPT):
                    break
        else:
            lines = _split(buf)
            for line in lines:
                self._log("<<", line)
            self._log("!!", f"timeout after {timeout}s waiting for prompt")
            return lines, True
        lines = _split(buf.rstrip()[:-1])
        for line in lines:
            self._log("<<", line)
        return lines, False

    # -- public API ---------------------------------------------------------------------------

    def command(self, line: str, timeout: float = 2.0) -> list[str]:
        """Send one command and return the lines printed before the prompt.

        The echo, if any, is removed. A timeout returns what arrived (possibly nothing).
        """
        stale = self._port.in_waiting
        if stale > 0:
            self._log("<<", f"(discarded stale) {self._port.read(stale)!r}")
        self._write(line.encode("ascii") + b"\r")
        lines, _ = self._read_until_prompt(timeout)
        if lines and lines[0].replace(" ", "").upper() == line.replace(" ", "").upper():
            lines = lines[1:]
        return lines

    def drain(self, seconds: float = 0.2) -> None:
        """Read and log whatever the adapter still prints, for `seconds`."""
        deadline = self.clock() + seconds
        buf = b""
        while self.clock() < deadline:
            buf += self._read_chunk()
        for line in _split(buf):
            self._log("<<", line)

    def monitor(
        self,
        line: str,
        seconds: float,
        on_line: Callable[[float, str], None],
        max_restarts: int = 50,
    ) -> MonitorStats:
        """Run a monitor command (ATMA, STMA) for `seconds`, passing each line to `on_line`.

        On BUFFER FULL the adapter drops back to its prompt; the monitor is restarted while
        time remains (counted in `restarts`). Stopping sends the single interrupt byte.

        Args:
            line: The monitor command.
            seconds: How long to listen.
            on_line: Called with (seconds since link start, raw line) for every non-status line.
            max_restarts: Give up restarting after this many buffer overflows.
        """
        start = self.clock()
        end = start + seconds
        count = full = restarts = 0
        statuses: list[str] = []
        self._write(line.encode("ascii") + b"\r")
        buf = b""
        running = True
        unsupported = False
        while self.clock() < end:
            chunk = self._read_chunk()
            if not chunk:
                continue
            buf += chunk
            *complete, buf = _split_keep_tail(buf)
            for text in complete:
                word = status_of(text)
                if word is None:
                    if text.replace(" ", "").upper() == line.replace(" ", "").upper():
                        continue  # echo
                    count += 1
                    on_line(self.now(), text)
                    continue
                statuses.append(word)
                self._log("<<", text)
                if word == "?":
                    unsupported = True
                    running = False
                elif word in ("BUFFER FULL", "STOPPED", "CAN ERROR"):
                    full += word == "BUFFER FULL"
                    running = False
            if buf.strip() == PROMPT:
                buf = b""
                running = False
            if unsupported:
                break
            if not running and self.clock() < end:
                if restarts >= max_restarts:
                    break
                self.drain(0.05)
                self._write(line.encode("ascii") + b"\r")
                restarts += 1
                running = True
        if running:
            self._write(guard.INTERRUPT)
            tail, _ = self._read_until_prompt(1.0)
            for text in tail:
                if status_of(text) is None:
                    count += 1
                    on_line(self.now(), text)
        else:
            self.drain(0.1)
        return MonitorStats(
            line,
            round(self.clock() - start, 3),
            count,
            full,
            restarts,
            unsupported,
            tuple(statuses),
        )


def _split(buf: bytes) -> list[str]:
    text = buf.decode("ascii", errors="replace").replace("\n", "\r")
    return [part.strip() for part in text.split("\r") if part.strip() and part.strip() != ">"]


def _split_keep_tail(buf: bytes) -> list:
    """Split on CR/LF; the last element is the incomplete tail (bytes)."""
    text = buf.replace(b"\n", b"\r")
    parts = text.split(b"\r")
    tail = parts.pop()
    out: list = [p.decode("ascii", errors="replace").strip() for p in parts]
    out = [p for p in out if p and p != ">"]
    out.append(tail)
    return out


def open_serial(port: str, baud: int | None) -> tuple[SerialLike, int]:
    """Open the real adapter, trying common speeds until it answers ATI.

    Raises:
        OSError: When the port cannot be opened or nothing answers at any speed.
    """
    import serial

    for candidate in (baud,) if baud else FALLBACK_BAUDS:
        ser = serial.Serial(port, candidate, timeout=0.05)
        link = ElmLink(ser)
        link.drain(0.2)
        reply = link.command("ATI", timeout=1.0)
        if any(r.strip() and r.strip() != "?" for r in reply):
            return ser, candidate
        ser.close()
    raise OSError(
        f"{PLUG_TEXT}. No ELM327-compatible adapter answered on {port}: most cables are powered "
        "by the car through the plug, not by USB, so a loose plug looks like this."
    )
