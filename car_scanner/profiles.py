"""Car profiles: the car-specific parts, kept as data in ``profiles/<id>.toml``.

The scanner's core needs no profile: everything standard (SAE J1979 services 01, 03, 06, 07, 09,
0A) works on any CAN car. A profile adds what differs from car to car:

* the other computers (brakes, steering, airbags, gauge, gateway, ...): their names and their
  request and reply addresses, which manufacturers choose;
* which manufacturer identifiers to ask each one for, and where to look for live values;
* which computer runs the tire light, and what its codes mean;
* a DBC file (signal definitions) for listening to the car's own traffic;
* notes and sources.

``profiles/_template.toml`` documents every field; ``profiles/README.md`` says how an agent writes
one from public sources. Files whose name starts with ``_`` are not profiles. Pure loading and
validation; nothing here talks to the car.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
PROFILE_DIR = REPO / "profiles"
ROLES = (
    "engine",
    "transmission",
    "brakes",
    "steering",
    "airbags",
    "gauge",
    "gateway",
    "body",
    "climate",
    "other",
)
NEVER_SWEPT = ("airbags",)  # never swept for live values and never probed, whatever a profile says
FUNCTIONAL = ("7DF", "18DB33F1")  # broadcast addresses: never a computer's own address


class ProfileError(ValueError):
    """A profile file is missing, malformed or asks for something the scanner never does."""


@dataclass(frozen=True)
class Span:
    """One identifier range to ask (service 22), first to last inclusive, and why."""

    first: int
    last: int
    why: str

    def dids(self) -> range:
        """The identifiers in the range."""
        return range(self.first, self.last + 1)

    @property
    def text(self) -> str:
        """The range as hex, e.g. 2600-26FF."""
        return f"{self.first:04X}-{self.last:04X}"


@dataclass(frozen=True)
class Computer:
    """One computer of the car, as the profile describes it."""

    role: str
    name: str
    request: str  # "learned" (the engine: from the OBD reply), or "7B0" / "18DA28F1"
    reply: str  # "" when learned
    sweep: tuple[Span, ...] = ()
    sweep_share: float = 0.0  # of the sweep's time budget
    gap_s: float = 0.05  # shortest time between two sweep requests

    @property
    def learned(self) -> bool:
        """True when its address comes from the car's OBD answer (the engine computer)."""
        return self.request == "learned"


@dataclass(frozen=True)
class TireLight:
    """How the profile's car runs the tire pressure light."""

    computer: str  # the role of the computer that owns it
    how: str
    codes: dict[str, str] = field(default_factory=dict)  # code prefix (C0077) -> what it means


@dataclass(frozen=True)
class Profile:
    """One car's profile."""

    id: str
    name: str
    years: tuple[int, int]
    tested: str
    notes: str
    sources: tuple[str, ...]
    computers: tuple[Computer, ...]
    identifiers: dict[int, str]  # extra identification DIDs to read from every computer
    tire_light: TireLight | None
    dbc: Path | None
    path: Path

    def by_role(self, role: str) -> Computer | None:
        """The first computer with this role."""
        return next((c for c in self.computers if c.role == role), None)

    @property
    def others(self) -> tuple[Computer, ...]:
        """The computers other than the engine (the scorecard's "other computers")."""
        return tuple(c for c in self.computers if c.role != "engine")


def _hex(value: Any, what: str, digits: tuple[int, ...]) -> str:
    text = str(value).upper().replace(" ", "")
    if len(text) not in digits or not re.fullmatch(r"[0-9A-F]+", text):
        raise ProfileError(f"{what}: {value!r} is not {' or '.join(map(str, digits))} hex digits")
    return text


def _address_pair(raw: dict[str, Any], where: str) -> tuple[str, str]:
    request = _hex(raw.get("request"), f"{where} request", (3, 8))
    reply = _hex(raw.get("reply"), f"{where} reply", (3, 8))
    if len(request) != len(reply):
        raise ProfileError(f"{where}: request and reply must both be 11-bit or both 29-bit")
    if request in FUNCTIONAL or reply in FUNCTIONAL:
        raise ProfileError(f"{where}: {request} is a broadcast address, not one computer's")
    if len(request) == 8:
        if not (request.startswith("18DA") and request.endswith("F1")):
            raise ProfileError(f"{where}: a 29-bit request must look like 18DAxxF1")
        if reply != f"18DAF1{request[4:6]}":
            raise ProfileError(f"{where}: the reply to {request} is 18DAF1{request[4:6]}")
    return request, reply


def _computer(raw: dict[str, Any], n: int) -> Computer:
    where = f"computer {n} ({raw.get('name', '?')})"
    role = str(raw.get("role", ""))
    if role not in ROLES:
        raise ProfileError(f"{where}: role {role!r} is not one of {', '.join(ROLES)}")
    if str(raw.get("request", "")).lower() == "learned":
        if role != "engine":
            raise ProfileError(f"{where}: only the engine computer's address is learned")
        request, reply = "learned", ""
    else:
        request, reply = _address_pair(raw, where)
    spans = []
    for s in raw.get("sweep") or []:
        first = int(_hex(s.get("first"), f"{where} sweep first", (4,)), 16)
        last = int(_hex(s.get("last"), f"{where} sweep last", (4,)), 16)
        if last < first:
            raise ProfileError(f"{where}: sweep range {first:04X}-{last:04X} is backwards")
        spans.append(Span(first, last, str(s.get("why", ""))))
    if spans and role in NEVER_SWEPT:
        raise ProfileError(f"{where}: the {role} computer is never swept; remove its ranges")
    share = float(raw.get("sweep_share", 0.0 if not spans else 0.1))
    gap = float(raw.get("gap_s", 0.05))
    if gap < 0.02:
        raise ProfileError(f"{where}: gap_s below 0.02 s floods the computer; use 0.05 or more")
    return Computer(role, str(raw.get("name") or role), request, reply, tuple(spans), share, gap)


def parse(data: dict[str, Any], path: Path) -> Profile:
    """Build a Profile from a parsed TOML document.

    Raises:
        ProfileError: With the field that is wrong and why.
    """
    pid = str(data.get("id", ""))
    if not re.fullmatch(r"[a-z0-9_]+", pid):
        raise ProfileError(f"{path.name}: id {pid!r} must be lower-case letters, digits and _")
    years = data.get("years") or [0, 0]
    computers = tuple(_computer(c, n) for n, c in enumerate(data.get("computer") or [], start=1))
    roles = [c.role for c in computers]
    if roles.count("engine") > 1:
        raise ProfileError(f"{path.name}: more than one engine computer")
    shares = sum(c.sweep_share for c in computers if c.sweep)
    if shares > 1.0001:
        raise ProfileError(f"{path.name}: sweep_share adds up to {shares:.2f}, more than 1")
    idents = {}
    for key, text in (data.get("identifiers") or {}).items():
        did = int(_hex(key, "identifier", (4,)), 16)
        if did in (0xF190, 0xF18C):
            raise ProfileError("identifiers: F190 (VIN) and F18C (serial number) stay unread")
        idents[did] = str(text)
    tire = data.get("tire_light")
    tire_light = None
    if tire:
        owner = str(tire.get("computer", ""))
        if owner not in roles:
            raise ProfileError(f"tire_light: no computer with role {owner!r} in this profile")
        codes = {str(k).upper(): str(v) for k, v in (tire.get("codes") or {}).items()}
        tire_light = TireLight(owner, str(tire.get("how", "")), codes)
    dbc = None
    if data.get("dbc"):
        dbc = (path.parent.parent / str(data["dbc"]["file"])).resolve()
        if not dbc.is_file():
            raise ProfileError(f"dbc: file {data['dbc']['file']} not found")
    return Profile(
        id=pid,
        name=str(data.get("name", pid)),
        years=(int(years[0]), int(years[-1])),
        tested=str(data.get("tested", "not tested on a real car")),
        notes=str(data.get("notes", "")).strip(),
        sources=tuple(str(s) for s in data.get("sources") or ()),
        computers=computers,
        identifiers=idents,
        tire_light=tire_light,
        dbc=dbc,
        path=path,
    )


def load(name: str, directory: Path = PROFILE_DIR) -> Profile:
    """Load a profile by id (``honda_fit_2015_2020``) or by path to a .toml file.

    Raises:
        ProfileError: When it is not found or not valid; the message lists what exists.
    """
    path = Path(name)
    if path.suffix != ".toml":
        path = directory / f"{name}.toml"
    if not path.is_file():
        known = ", ".join(p.id for p in available(directory)) or "none"
        raise ProfileError(f"no profile {name!r}. Profiles here: {known}")
    with path.open("rb") as fh:
        try:
            data = tomllib.load(fh)
        except tomllib.TOMLDecodeError as exc:
            raise ProfileError(f"{path.name}: not valid TOML: {exc}") from exc
    return parse(data, path)


def available(directory: Path = PROFILE_DIR) -> list[Profile]:
    """Every valid profile in the folder (files starting with ``_`` are templates)."""
    out = []
    for path in sorted(directory.glob("*.toml")):
        if path.name.startswith("_"):
            continue
        out.append(load(str(path), directory))
    return out
