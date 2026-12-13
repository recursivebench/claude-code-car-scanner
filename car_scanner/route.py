"""Where the car answers the standard OBD questions, and who answered. Learned, never assumed.

A CAN car answers the standard questions (SAE J1979 services 01 to 0A) on one of two kinds of
address (ISO 15765-4), at 500 kbit (most cars) or 250 kbit:

    11-bit   functional request 7DF; computer n answers from 7E8+n and listens on 7E0+n
    29-bit   functional request 18DB33F1; computer xx answers from 18DAF1xx and listens on
             18DAxxF1

Which one a car uses, and which computer is the engine's, differ from car to car. The 2016 Honda
Fit, for one, broadcasts its own traffic on 11-bit but answers OBD questions only on 29-bit, and
its engine computer answers as unit 0E, not the 10 many tools assume. So the scanner decides from
evidence:

1. the adapter's own auto-detect: after ATSP0 a first 0100 is answered, and the sender of that
   answer (8 digits: 29-bit, 3 digits: 11-bit) plus ATDPN say which addressing it was;
2. otherwise each addressing in turn (the auto-detect's guess first): the first one whose 0100
   gets a positive answer is the one.

Every sender of a positive answer is an OBD computer (`Responder`); its own request address
follows from its reply address. Which responder is the engine is decided later from what it
supports (engine speed, PID 0C), in scanner.py.

Pure data and decisions; the link work is in scanner.py.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Route:
    """One way of addressing the standard OBD questions."""

    bits: int  # 11 or 29
    protocol: int  # ELM protocol number: 6, 7 (500 kbit), 8, 9 (250 kbit)
    functional: str  # the ATSH value for the functional (broadcast) request address
    label: str  # how the run record and the scorecard name it

    def setup(self) -> list[str]:
        """Adapter commands that point the next requests at this route's functional address."""
        cmds = [f"ATSP{self.protocol}"]
        if self.bits == 29:
            cmds.append("ATCP18")
        return cmds + [f"ATSH{self.functional}", "ATAR"]

    @property
    def kbit(self) -> int:
        """Bus speed in kbit/s."""
        return 500 if self.protocol in (6, 7) else 250


ELEVEN = Route(11, 6, "7DF", "7DF (functional 11-bit)")
TWENTY_NINE = Route(29, 7, "DB33F1", "18DB33F1 (functional 29-bit)")
ELEVEN_250 = Route(11, 8, "7DF", "7DF (functional 11-bit, 250 kbit)")
TWENTY_NINE_250 = Route(29, 9, "DB33F1", "18DB33F1 (functional 29-bit, 250 kbit)")
BY_PROTOCOL = {r.protocol: r for r in (ELEVEN, TWENTY_NINE, ELEVEN_250, TWENTY_NINE_250)}


def from_dpn(lines: list[str] | None) -> Route | None:
    """The route the adapter's protocol number names ("A7" or "7" -> 29-bit), else None.

    ATDPN prints the protocol number, with an ``A`` in front when it was found by auto-detect.
    Only the four ISO 15765-4 CAN protocols (6 to 9) are routes here.
    """
    for line in lines or []:
        text = line.strip().upper().removeprefix("A")
        if text in ("6", "7", "8", "9"):
            return BY_PROTOCOL[int(text)]
    return None


def from_answers(answers: list[dict[str, Any]], hint: Route | None = None) -> Route | None:
    """The route a positive answer came on: an 8-digit sender is 29-bit, a 3-digit one 11-bit.

    The bus speed comes from the hint (ATDPN) when it agrees on the kind, else 500 kbit.
    """
    for a in answers:
        if a.get("positive"):
            bits = 29 if len(str(a.get("sender", ""))) == 8 else 11
            if hint is not None and hint.bits == bits:
                return hint
            return TWENTY_NINE if bits == 29 else ELEVEN
    return None


def order(hint: Route | None) -> tuple[Route, ...]:
    """The routes to try, the hinted one first. Without a hint: 11-bit, then 29-bit, at 500.

    A 250 kbit route is only tried when the adapter's auto-detect named it: asking at the wrong
    speed puts error frames on the car's bus.
    """
    if hint is None:
        return ELEVEN, TWENTY_NINE
    if hint.kbit == 250:
        other = TWENTY_NINE_250 if hint.bits == 11 else ELEVEN_250
        return hint, other
    return (ELEVEN, TWENTY_NINE) if hint.bits == 11 else (TWENTY_NINE, ELEVEN)


@dataclass(frozen=True)
class Responder:
    """One computer that answered a standard OBD question, addressed from its own reply."""

    reply: str  # the ID it answered from: "7E8" or "18DAF10E"
    request: str  # the ID it listens on: "7E0" or "18DA0EF1"
    bits: int

    @property
    def unit(self) -> str:
        """Its number: 0 to 7 on 11-bit (7E8 is 0), the source byte on 29-bit ("0E")."""
        if self.bits == 11:
            return str(int(self.reply, 16) - 0x7E8)
        return self.reply[-2:]

    def setup(self, route: Route) -> list[str]:
        """Adapter commands to ask this computer alone (physical address, replies filtered)."""
        return physical_setup(self.request, self.reply, route.kbit)


def responder(sender: str) -> Responder | None:
    """The responder an answer's sender is, or None when its request address cannot be known.

    ISO 15765-4: 11-bit replies come from 7E8 to 7EF (request = reply - 8); 29-bit replies from
    18DAF1xx (request 18DAxxF1). Anything else answered, but on an address this rule does not
    cover, so it cannot be asked on its own.
    """
    text = sender.upper()
    if len(text) == 3:
        value = int(text, 16)
        if 0x7E8 <= value <= 0x7EF:
            return Responder(text, f"{value - 8:03X}", 11)
        return None
    if len(text) == 8 and text.startswith("18DAF1"):
        return Responder(text, f"18DA{text[6:8]}F1", 29)
    return None


def responders(answers: list[dict[str, Any]]) -> list[Responder]:
    """Every distinct computer that gave a positive answer, in the order they answered."""
    out: list[Responder] = []
    for a in answers:
        if not a.get("positive"):
            continue
        r = responder(str(a.get("sender", "")))
        if r is not None and r not in out:
            out.append(r)
    return out


def physical_setup(request: str, reply: str, kbit: int = 500) -> list[str]:
    """Adapter commands that point requests at one computer and listen only to its reply.

    Args:
        request: Its request ID, 3 hex digits (11-bit) or 8 (29-bit, ``18DAxxF1``).
        reply: Its reply ID, same size.
        kbit: The bus speed, 500 or 250.

    Raises:
        ValueError: For an address that is not a plain 11-bit ID or a 29-bit ``18DA`` one.
    """
    fast = kbit == 500
    if len(request) == 3:
        return ["ATSP6" if fast else "ATSP8", "ATST32", f"ATSH{request}", f"ATCRA{reply}"]
    if len(request) == 8 and request.startswith("18DA"):
        return [
            "ATSP7" if fast else "ATSP9",
            "ATCP18",
            "ATST32",
            f"ATSH{request[2:]}",
            f"ATCRA{reply}",
        ]
    raise ValueError(f"not an address the adapter can be pointed at: {request}")


def record(route: Route, confirmed: bool, how: str, tried: dict[str, bool]) -> dict[str, Any]:
    """The run record's `obd` entry: which address the standard questions use, and why."""
    return {
        "address": route.label,
        "bits": route.bits,
        "protocol": route.protocol,
        "confirmed": confirmed,
        "how": how,
        "tried": dict(tried),
    }


def address_text(obd: dict[str, Any] | None) -> str:
    """Plain words for the scorecard: which address answered, or what was tried."""
    if not obd:
        return ""
    if obd.get("confirmed"):
        return f"The car answered on {obd['address']}."
    tried = [label for label, ok in (obd.get("tried") or {}).items() if not ok]
    if tried:
        return f"Nothing answered on {' or '.join(tried)}."
    return ""


# The clear-codes rule in guard.py (mode 04 only to 7DF, on 11-bit CAN) is kept on purpose.
CLEAR_29_REASON = (
    "this car's engine computer listens on the 29-bit address (18DB33F1), and the guard only "
    "lets a clear go to 7DF on 11-bit CAN"
)
