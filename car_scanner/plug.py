"""The loose-plug check: the first thing to rule out when the car does not answer.

In the video the first two runs at the car failed: no computer answered. The cable's plug was not
fully seated in the car's port. The adapter showed it twice over: it read no battery voltage (the
port's pin 16 carries the battery's 12 V, and only a seated plug reaches it), and later, half in,
it heard the car's own traffic while every question went unanswered (200 in a row until the plug
was pushed in). So before anything else the scanner looks at those two signs and says so in plain
words. Pure functions over what the connect phase recorded.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

PLUG_TEXT = "the plug is probably not fully seated: push it in firmly and try again"
NO_VOLTAGE_V = 6.0  # below this the adapter is not getting the car's battery voltage
LOW_VOLTAGE_V = 11.8  # a rested 12 V battery reads about 12.4 to 12.7 V
SILENT_IN_A_ROW = 20  # mid-run: this many unanswered questions after the car had answered


@dataclass(frozen=True)
class Evidence:
    """What the connect phase saw."""

    volts: float | None  # the adapter's ATRV reading; None when it printed no number
    volts_text: str
    frames_heard: int  # the car's own traffic, in a short listen
    requests_sent: int  # standard questions asked
    requests_answered: int  # ... that got any answer from a computer
    statuses: tuple[str, ...] = ()  # the adapter's status words (NO DATA, CAN ERROR, ...)


@dataclass(frozen=True)
class Diagnosis:
    """What to tell the person first."""

    plug: bool  # True: the plug is the likely cause
    headline: str
    detail: tuple[str, ...]


def parse_volts(text: str) -> float | None:
    """The number in an ATRV answer ("12.3V" -> 12.3), None when there is none."""
    match = re.search(r"(\d+(?:\.\d+)?)\s*V?", text.strip().upper())
    return float(match.group(1)) if match else None


def diagnose(ev: Evidence) -> Diagnosis | None:
    """The plug diagnosis, or None when the car answered and the voltage is there.

    Rules, in order:
    1. no battery voltage at the adapter: the plug is not seated (the car answers nothing);
    2. the car's own traffic is heard but every question failed: the plug is half in;
    3. nothing answered and nothing heard, with voltage: probably not the plug alone (key off,
       a car without CAN OBD-II), but re-seating it is still the first thing to try.
    """
    if ev.volts is None or ev.volts < NO_VOLTAGE_V:
        reading = f"{ev.volts:.1f} V" if ev.volts is not None else repr(ev.volts_text or "")
        detail = [
            f"The adapter reads {reading} from the car's battery pin; a seated plug reads "
            "about 12 V (engine off) or 13.5 to 14.5 V (engine running).",
            "Push the plug straight into the port under the dashboard until it stops, then "
            "run the same command again.",
        ]
        if ev.requests_answered:
            detail.append(
                "The car did answer, so the scan goes on; if the reading stays this low with the "
                "plug pushed in, this adapter's voltage reading may simply not work."
            )
        return Diagnosis(True, PLUG_TEXT, tuple(detail))
    if ev.requests_sent and not ev.requests_answered and ev.frames_heard:
        return Diagnosis(
            True,
            PLUG_TEXT,
            (
                f"The adapter hears the car's own traffic ({ev.frames_heard} frames), but none "
                f"of its {ev.requests_sent} questions got an answer.",
                "That is what a half-seated plug looked like in the video. Push it in firmly "
                "and run the same command again.",
            ),
        )
    if ev.requests_sent and not ev.requests_answered:
        return Diagnosis(
            False,
            "the car did not answer any question",
            (
                f"The adapter reads {ev.volts:.1f} V, so it is powered, but none of its "
                f"{ev.requests_sent} questions got an answer and no traffic was heard.",
                "Check, in this order: the plug pushed in firmly; the key at ON (dash lit); a car "
                "with OBD-II on CAN (most cars from 2008 on). Then run the same command again.",
            ),
        )
    return None


def low_voltage_note(volts: float | None, engine_running: bool) -> str:
    """A plain warning for a low battery with the engine off ('' when there is none)."""
    if volts is None or engine_running or volts >= LOW_VOLTAGE_V or volts < NO_VOLTAGE_V:
        return ""
    return (
        f"The battery reads {volts:.1f} V with the engine off: keep key-on time short. A reading "
        "taken with the key on is not a rested-battery test."
    )


def lines(d: Diagnosis) -> list[str]:
    """The diagnosis as the first lines of the output."""
    first = ("PLUG: " if d.plug else "NO ANSWER: ") + d.headline[0].upper() + d.headline[1:] + "."
    return [first, *("  " + x for x in d.detail)]
