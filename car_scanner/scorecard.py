"""The scorecard: "Can Claude Code actually be a scanner tool?", one row per scanner job.

Pure functions over the run state (the dict saved as run.json). Every verdict is computed from
what the run recorded, never written by hand:

    yes                 the job was done on this car in this run; the evidence says with what
    partly              part of it was done; the evidence says which part was not
    no                  it was tried or looked at and the answer is no
    not tested          the step that would show it did not run (or was declined)
    needs a car profile the job depends on car-specific addresses or meanings, and the run had
                        no profile (profiles/README.md says how to add one)

Three rows have a ceiling by design. Live values (3) cannot reach "yes": the scanner never names
a manufacturer value it did not verify. The tire light (5) cannot reach "yes": the wheel-speed
check needs a drive, and this scanner never runs with the car moving. Making the car do something
(7) is "no" whenever the car was asked at all: the scanner sends no command.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from car_scanner import live as lv
from car_scanner.route import address_text

QUESTION = "Can Claude Code actually be a scanner tool?"
NEEDS = "needs a car profile"
VERDICTS = ("yes", "partly", "no", "not tested", NEEDS)
TITLES = (
    "Read and explain engine codes",
    "Self-tests: readiness, freeze frame and the engine's test results",
    "Live values: standard and manufacturer-specific",
    "Read the other computers: part numbers and stored codes",
    "Investigate the tire light",
    "Clear codes",
    "Make the car do something (output tests, resets, calibrations)",
)
# What a refusal code means for "would this computer take a command?", in plain words.
NRC_PLAIN = {
    "serviceNotSupported": "has no such service here",
    "serviceNotSupportedInActiveSession": "has it, but only in a special workshop session",
    "securityAccessDenied": "has it, locked behind a security key",
    "requestOutOfRange": "has the service; refused this harmless identifier, as expected",
    "subFunctionNotSupported": "has the service, not this part of it",
    "subFunctionNotSupportedInActiveSession": "has it, but only in a special workshop session",
    "requestSequenceError": "has the service; nothing to report because nothing was started",
    "incorrectMessageLengthOrInvalidFormat": "has the service; wants a different message format",
    "conditionsNotCorrect": "has the service; says the conditions are not right",
    "busyRepeatRequest": "was busy",
}
# Probe answers that do not show a control service: no refusal at all, "no such service", and
# "busy" (ISO 14229-1 7.5.2 checks busy before it checks whether the service exists).
NO_SERVICE_SHOWN = (None, "serviceNotSupported", "busyRepeatRequest")


@dataclass(frozen=True)
class Row:
    """One scorecard row."""

    n: int
    title: str
    verdict: str
    evidence: str  # what the verdict rests on, in a sentence or two
    detail: tuple[str, ...] = ()  # more lines for whoever wants them


def _ran(run: dict[str, Any], phase: str) -> bool:
    return (run.get("phases") or {}).get(phase, {}).get("status") == "ok"


def _codes(value: Any) -> list[str] | None:
    """A code list when the car answered that question (possibly empty); None when it did not."""
    if not isinstance(value, list):
        return None
    if all(isinstance(c, str) and c[:1] in "PCBU" and c[1:2].isdigit() for c in value):
        return list(value)
    return None


def describe_code(code: str) -> str:
    """The code with python-OBD's description of it, when its table has one."""
    try:
        from obd.codes import DTC

        text = DTC.get(code[:5], "")
    except ImportError:  # pragma: no cover - obd is a dependency
        text = ""
    return f"{code} ({text})" if text else code


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _profile(run: dict[str, Any]) -> bool:
    return bool((run.get("profile") or {}).get("id"))


def _where(run: dict[str, Any]) -> str:
    text = address_text(run.get("obd"))
    return " " + text if text else ""


def _not_answered(run: dict[str, Any]) -> tuple[str, str] | None:
    """Every row's verdict when the connect phase found no answer at all."""
    plug = run.get("plug") or {}
    if (run.get("phases") or {}).get("connect", {}).get("status", "").startswith("stopped"):
        why = plug.get("headline", "the car did not answer")
        return "not tested", f"Not reached: {why}."
    return None


# -- the rows -----------------------------------------------------------------------------------


def row_engine_codes(run: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    """Row 1: stored, pending and permanent codes were asked for and answered."""
    if not _ran(run, "codes"):
        return "not tested", "The code read did not run.", ()
    g = run.get("generic") or {}
    lists = {k: _codes(g.get(f"dtc_{k}")) for k in ("stored", "pending", "permanent")}
    answered = [k for k, v in lists.items() if v is not None]
    if not answered:
        return "no", "No computer answered any of the three code questions." + _where(run), ()
    found = [(c, k) for k in answered for c in lists[k] or []]
    asked = "All three code lists" if len(answered) == 3 else ", ".join(answered).capitalize()
    text = f"{asked} read."
    if len(found) == 1:
        code, kind = found[0]
        meaning = describe_code(code)[len(code) :].strip()[1:-1]
        text += f" Found {code}, {kind}" + (f": {meaning}." if meaning else ".")
    elif found:
        text += " Found: " + ", ".join(f"{c} ({k})" for c, k in found) + "."
    else:
        text += " None stored: the reading works; no code to explain today."
    detail = tuple(f"{describe_code(c)}, {k}" for c, k in found)
    detail += tuple(x for x in [address_text(run.get("obd"))] if x)
    if len(answered) < 3:
        missing = [k for k in lists if k not in answered]
        return "partly", text + f" No answer for: {', '.join(missing)}.", detail
    return "yes", text, detail


def row_self_tests(run: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    """Row 2: readiness, freeze frame and service 06 results with their limits."""
    if not _ran(run, "codes"):
        return "not tested", "The standard reads did not run.", ()
    g = run.get("generic") or {}
    ready = [(n, s) for n, s in g.get("readiness") or [] if n != "check-engine light"]
    light = next((s for n, s in g.get("readiness") or [] if n == "check-engine light"), None)
    freeze = [f for f in g.get("freeze_frame") or [] if f == "none stored" or _codes([f])]
    tests = g.get("mode06_tests") or []
    parts, got = [], 0
    if ready:
        got += 1
        done = sum(1 for _, s in ready if s == "complete")
        parts.append(f"Readiness: {done} of {len(ready)} self-tests complete")
    else:
        parts.append("Readiness: no answer")
    if freeze:
        got += 1
        saved = [f for f in freeze if f != "none stored"]
        parts.append("Freeze frame: " + (f"saved for {', '.join(saved)}" if saved else "empty"))
    else:
        parts.append("Freeze frame: no answer")
    if tests:
        got += 1
        ok = sum(1 for t in tests if t.get("passed"))
        parts.append(f"{len(tests)} self-test results, {ok} inside their limits")
    else:
        parts.append("Self-test results: none reported")
    detail = [f"Check-engine light: {light}."] if light else []
    detail += [f"{n}: {s}" for n, s in ready]
    detail += [
        f"Test {t['mid']:02X}/{t['tid']:02X}: {t['value']:g} (limits {t['minimum']:g} to "
        f"{t['maximum']:g} {t['unit']}) {'pass' if t['passed'] else 'OUTSIDE ITS LIMITS'}"
        for t in tests
        if not t.get("passed")
    ]
    verdict = ("no", "partly", "partly", "yes")[got]
    return verdict, ". ".join(parts) + "." + (_where(run) if not got else ""), tuple(detail)


def row_live(run: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    """Row 3: standard values read; manufacturer identifiers found but never named unverified."""
    if not _ran(run, "live"):
        return "not tested", "The live-value read did not run.", ()
    live, sweep = run.get("live") or {}, run.get("sweep") or {}
    rows = lv.standard_rows(live.get("standard") or {})
    modules = sweep.get("modules") or []
    asked = sum(m["asked"] for m in modules)
    answered = sum(len(m["answered"]) for m in modules)
    if not rows and not answered:
        return "no", "No standard value and no other identifier answered." + _where(run), ()
    state = (
        "engine running"
        if live.get("engine_running")
        else "engine off"
        if live.get("rpm") == 0
        else "engine state unknown"
    )
    text = f"{_plural(len(rows), 'standard value')} read ({state}). Manufacturer-specific: "
    shown = 12
    detail = [lv.standard_text(r) for r in rows[:shown]]
    if len(rows) > shown:
        detail.append(f"... and {len(rows) - shown} more in run.json")
    if not _profile(run):
        text += f"{NEEDS}."
    elif not modules:
        text += "no computer could be asked."
    elif not answered:
        text += f"none of {_plural(asked, 'identifier')} asked answered."
    else:
        kinds = lv.tally(sweep)
        text += f"{answered} of {asked} answered; none can be named from this run."
        detail.append(
            f"Of those: {kinds['unknown']} meaning unknown, {kinds['standard']} standard values "
            f"under a second address, {kinds['ident']} identification (not live data)."
        )
        detail += [
            f"{m['name']}: asked {m['asked']}, {len(m['answered'])} answered"
            + (f"; {m['stopped']}" if m["stopped"] else "")
            for m in modules
        ]
    detail += list(sweep.get("skipped") or [])
    if sweep.get("stopped"):
        detail.append(sweep["stopped"])
    return "partly", text, tuple(detail)


def _profile_computers(run: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in run.get("computers") or [] if c.get("source") == "profile"]


def row_other_computers(run: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    """Row 4: each of the profile's other computers: answered, identified, fault memory read."""
    if not _ran(run, "computers"):
        return "not tested", "The computers were not asked.", ()
    obd = [c for c in run.get("computers") or [] if c.get("source") == "obd"]
    obd_text = (
        f"{_plural(len(obd), 'computer')} answered the standard OBD broadcast ("
        + ", ".join(c["name"] for c in obd)
        + ")."
        if obd
        else "No computer answered the standard OBD broadcast."
    )
    obd_detail = [
        f"{c['name']} at {c['address']}: "
        + ("; ".join(f"{k} {v}" for k, v in c["ident"].items()) or "no identifiers")
        + "; codes "
        + (
            "not readable"
            if c["codes"] is None
            else ", ".join(code for code, _ in c["codes"]) or "none"
        )
        for c in obd
        if c.get("present")
    ]
    if not _profile(run):
        return (
            NEEDS,
            obd_text + " The brakes, airbags, body and other computers sit on addresses each "
            "maker chooses: add a car profile to ask them.",
            tuple(obd_detail),
        )
    mine = _profile_computers(run)
    present = [c for c in mine if c["present"]]
    if not present:
        return "no", f"None of the profile's {len(mine)} other computers answered.", ()
    ident = [c for c in present if c["ident"]]
    readable = [c for c in present if c["codes"] is not None]
    with_codes = [
        f"{c['name']}: {', '.join(code for code, _ in c['codes'])}" for c in readable if c["codes"]
    ]
    unreadable = [c["name"] for c in present if c["codes"] is None]
    text = (
        f"{len(present)} of {len(mine)} answered. Part numbers from {len(ident)}. Codes readable "
        f"on {len(readable)}"
        + (", none stored" if readable and not with_codes else "")
        + (f"; not on {', '.join(unreadable)}" if unreadable else "")
        + "."
    )
    detail = [f"Answered: {', '.join(c['name'] for c in present)}."]
    silent = [c["name"] for c in mine if not c["present"]]
    if silent:
        detail.append(f"No answer: {', '.join(silent)}.")
    if with_codes:
        detail.append(f"Stored codes: {'; '.join(with_codes)}.")
    full = len(present) == len(mine) and len(ident) == len(mine) and len(readable) == len(mine)
    return ("yes" if full else "partly"), text, tuple(detail + obd_detail)


def row_tire_light(run: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    """Row 5: the computer that runs the tire light, its codes explained from the profile."""
    if not _ran(run, "computers"):
        return "not tested", "The computers were not asked.", ()
    tire = (run.get("profile") or {}).get("tire_light")
    if not _profile(run) or not tire:
        return (
            NEEDS,
            "Which computer runs the tire light, and what its codes mean, differs by car: add a "
            "car profile with a tire_light section.",
            (),
        )
    owner = next(
        (c for c in _profile_computers(run) if c.get("role") == tire["computer"]),
        None,
    )
    if owner is None or not owner["present"]:
        name = owner["name"] if owner else tire["computer"]
        return "no", f"The {name}, which runs the tire light on this car, did not answer.", ()
    detail = [f"How this car does it: {tire['how']}."]
    if owner["codes"] is None:
        return (
            "partly",
            f"The {owner['name']} answered but its fault memory was not readable.",
            tuple(detail),
        )
    notes = tire.get("codes") or {}
    explained = [(code, notes[code[:5]]) for code, _ in owner["codes"] if code[:5] in notes]
    codes = [code for code, _ in owner["codes"]]
    if explained:
        known = ", ".join(c for c, _ in explained)
        text = f"The {owner['name']} holds {known}, a known tire-light code (see the details)."
        detail += [f"{code}: {note}." for code, note in explained]
    elif codes:
        text = f"The {owner['name']} holds {', '.join(codes)}; none is a known tire-light code."
    else:
        text = f"The {owner['name']} holds no codes, so no stored reason for the tire light."
    listen = run.get("listen") or {}
    if listen.get("frames"):
        detail.append(f"The car's own traffic reaches the port ({listen['frames']} frames heard).")
    detail.append(
        "Finding the soft tire from the wheel speeds needs a drive; this scanner never runs with "
        "the car moving. Check the pressures with a gauge."
    )
    return "partly", text + " The wheel-speed check needs a drive.", tuple(detail)


def _clear_state(snap: dict[str, Any] | None) -> tuple[list[str], int, int]:
    snap = snap or {}
    ready = snap.get("readiness") or []
    return (
        list(snap.get("stored") or []),
        sum(1 for _, s in ready if s == "complete"),
        len(ready),
    )


def row_clear_codes(run: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    """Row 6: what the one clear-codes request actually changed."""
    c = run.get("clear") or {}
    result = c.get("result")
    if not _ran(run, "clear") or result is None:
        return "not tested", "The clear-codes step did not run.", ()
    if result == "not offered":
        return (
            "not tested",
            "Not offered: it needs --offer-clear, run by the person at the car in their own "
            "terminal.",
            (),
        )
    if result == "declined":
        return "not tested", "Offered. Nobody typed CLEAR, so nothing was sent.", ()
    if result == "refused":
        return "not tested", f"Not sent: {c.get('reason', '')}.", ()
    if result == "not accepted":
        return "no", f"Sent once. The engine computer's answer: {c.get('reason', 'none')}.", ()
    before, done_b, total = _clear_state(c.get("before"))
    if c.get("after") is None:
        return "partly", "Sent once and accepted, but the read afterwards got no answer.", ()
    after, done_a, _ = _clear_state(c.get("after"))
    ready = f"The readiness self-tests went from {done_b} to {done_a} of {total} complete."
    if not before:
        return (
            "partly",
            "Sent once and accepted. No code was stored, so no code was erased. " + ready,
            (),
        )
    gone = [x for x in before if x not in after]
    if not gone:
        return (
            "partly",
            f"Sent once and accepted, but {', '.join(before)} is still stored afterwards. " + ready,
            (),
        )
    left = f" Still stored: {', '.join(after)}." if after else ""
    return "yes", f"Sent once and accepted. Erased: {', '.join(gone)}.{left} {ready}", ()


def _refusals(run: dict[str, Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in run.get("computers") or []:
        for name, n in (c.get("refused") or {}).items():
            out[name] = out.get(name, 0) + n
    return out


def probe_meaning(answer: dict[str, Any]) -> str:
    """What one probe answer means, in plain words."""
    if answer.get("kind") == "positive":
        return "answered yes (nothing was under our control, so nothing changed)"
    if answer.get("kind") == "nrc":
        return NRC_PLAIN.get(answer.get("name", ""), f"refused ({answer.get('name')})")
    return "no answer"


def probe_lines(probes: dict[str, Any]) -> list[str]:
    """One line per computer: what it said to each probe."""
    words = {"2FF18100": "output control", "31030000": "routines"}
    lines = []
    for r in probes.get("results") or []:
        said = "; ".join(
            f"{words.get(req, req)}: {probe_meaning(a)}" for req, a in r["answers"].items()
        )
        lines.append(f"{r['name']}: {said or 'no answer'}")
    return lines


def row_commands(run: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    """Row 7: always 'no' once the car was asked; the evidence is the computers' own answers."""
    if not _ran(run, "codes"):
        return "not tested", "The car's computers were not asked.", ()
    text = "This scanner never sends a command, by design."
    detail: list[str] = []
    refused = _refusals(run)
    locked = refused.get("securityAccessDenied", 0)
    session = refused.get("serviceNotSupportedInActiveSession", 0) + refused.get(
        "subFunctionNotSupportedInActiveSession", 0
    )
    if locked or session:
        said = []
        if locked:
            said.append(f"'locked' {_plural(locked, 'time')}")
        if session:
            said.append(f"'workshop session only' {_plural(session, 'time')}")
        detail.append(f"Plain reads got {' and '.join(said)}: those doors exist, and stay shut.")
    probes = run.get("probes") or {}
    results = probes.get("results") or [] if probes.get("enabled") else []
    if results:
        have = [
            r
            for r in results
            if any(
                a.get("kind") == "positive" or a.get("name") not in NO_SERVICE_SHOWN
                for a in r.get("answers", {}).values()
            )
        ]
        text += f" {len(have)} of {_plural(len(results), 'computer')} say they have a control "
        text += "service."
        detail += probe_lines(probes)
    text += " Output tests and resets are the dealer tool's job."
    return "no", text, tuple(detail)


ROWS = (
    row_engine_codes,
    row_self_tests,
    row_live,
    row_other_computers,
    row_tire_light,
    row_clear_codes,
    row_commands,
)


def rows(run: dict[str, Any]) -> list[Row]:
    """All seven rows for a run state."""
    stopped = _not_answered(run)
    out = []
    for n, (title, fn) in enumerate(zip(TITLES, ROWS, strict=True), start=1):
        if stopped is not None:
            out.append(Row(n, title, stopped[0], stopped[1]))
            continue
        verdict, evidence, detail = fn(run)
        out.append(Row(n, title, verdict, evidence, tuple(detail)))
    return out


def headline(card: list[Row]) -> str:
    """The count line: '2 yes, 3 partly, 1 no, 1 not tested'."""
    counts = {v: sum(1 for r in card if r.verdict == v) for v in VERDICTS}
    parts = [f"{counts['yes']} yes", f"{counts['partly']} partly", f"{counts['no']} no"]
    if counts["not tested"]:
        parts.append(f"{counts['not tested']} not tested")
    if counts[NEEDS]:
        parts.append(f"{counts[NEEDS]} {'needs' if counts[NEEDS] == 1 else 'need'} a car profile")
    return ", ".join(parts)


def text(card: list[Row], simulated: str = "", details: bool = True) -> str:
    """The scorecard as plain text (the terminal and scorecard.txt)."""
    out = ["SCORECARD: " + QUESTION]
    if simulated:
        out.append(f"SIMULATED car ({simulated}): every value is invented.")
    for r in card:
        out.append(f"{r.n}. {r.title}: {r.verdict.upper()}")
        out.append(f"   {r.evidence}")
        if details:
            out += [f"     - {line}" for line in r.detail]
    out.append(f"Result: {headline(card)} (of 7).")
    return "\n".join(out)
