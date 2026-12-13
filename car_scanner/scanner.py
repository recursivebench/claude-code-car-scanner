"""The scan: one read-only session that does a scanner's seven jobs as far as this car allows.

Phases, in order (each one is wrapped so a failure is recorded and the run goes on):

    connect    adapter identity and voltage; a short listen to the car's own traffic; where the
               car answers the standard questions (11-bit or 29-bit, learned) and which computers
               answered; the loose-plug check (plug.py). With no answer at all the run stops here.
    codes      the standard reads: stored, pending and permanent codes (03, 07, 0A), readiness
               (01 01), the freeze frame (02), self-test results with their limits (06) and
               vehicle information (09; the VIN is kept as its last four characters)
    computers  every computer that answered the standard broadcast, asked on its own address for
               its part numbers and codes; with a car profile also the profile's other computers
    live       the standard live values the car says it supports; with a profile, the
               time-boxed sweep for manufacturer identifiers (never the airbag computer)
    rev        the app only: a guided step with the car parked and the engine running; the
               person presses the gas pedal a few times and engine speed is read (01 0C)
    clear      only with --offer-clear: OBD mode 04 once, after the read is saved, with the
               engine off and the person at the car typing CLEAR

Every byte goes through `ElmLink._write` and the guard. The app (app.py) passes an `emit`
callback and gets progress events: the run state (VIN masked) after each phase, the listen's bus
tiles and engine-speed readings. After the last phase the scorecard
(scorecard.py) is computed from what was recorded, and everything is saved to the run folder:
run.json and scorecard.txt, with the VIN masked.
"""

from __future__ import annotations

import json
import sys
import traceback
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from car_scanner import decode as dec
from car_scanner import events, live, plug, privacy, scorecard
from car_scanner import route as rt
from car_scanner.dbc import Database, load_dbc
from car_scanner.elm import ElmLink
from car_scanner.frames import parse_frame_line, parse_response
from car_scanner.profiles import NEVER_SWEPT, Computer, Profile

PHASES = ("connect", "codes", "computers", "live", "clear")
# Standard identification identifiers asked of every computer (ISO 14229-1 Annex C). The VIN
# (F190) and the serial number (F18C) are left out on purpose.
IDENT_READ = (0xF187, 0xF181, 0xF188, 0xF189, 0xF191, 0xF194, 0xF195, 0xF197)
LISTEN_SECONDS = 3.0
CLEAR_TEXT = "Clear the engine computer's codes? Only with your say-so."
REV_SECONDS = 10.0
REV_TEXT = (
    "Start the engine and leave it in Park (or neutral) with the parking brake on. Press "
    "Continue, then press the gas pedal briefly two or three times. The car stays parked."
)
REV_RISE_RPM = 500.0  # a pedal press shows as at least this much above idle


class Person(Protocol):
    """Who answers at the car: a real person at the terminal, or the simulator."""

    def confirm_clear(self, text: str) -> bool:
        """The person's own yes to clearing codes; anything else is a no."""


class StepPerson(Protocol):
    """A person who can do a guided step (the app's): `ready` is True when they are set."""

    def ready(self, text: str) -> bool:
        """Show the step's instructions; True when the person pressed Continue."""


class ConsolePerson:
    """The real person: the clear needs CLEAR typed in an interactive terminal."""

    def confirm_clear(self, text: str) -> bool:
        """Show what a clear erases and wait for CLEAR. Never yes without a person at a TTY."""
        print(f"\n>>> {text}")
        if not sys.stdin.isatty():
            print("    Not an interactive terminal, so nobody can type CLEAR: nothing is sent.")
            return False
        try:
            return (
                input("    Type CLEAR and Enter to erase, or just Enter to leave it: ") == "CLEAR"
            )
        except EOFError:
            return False


@dataclass
class Options:
    """Knobs for one run."""

    phases: tuple[str, ...] = PHASES
    listen_seconds: float = LISTEN_SECONDS
    sweep_seconds: float = live.SWEEP_SECONDS
    offer_clear: bool = False
    simulated: str = ""  # the simulated car's name, "" for a real car
    port_name: str = ""
    baud: int = 0


@dataclass
class RunState:
    """Everything a run learns; saved as run.json (VIN masked) and scored by scorecard.py."""

    started: str
    options: dict[str, Any]
    profile: dict[str, Any] = field(default_factory=dict)
    phases: dict[str, dict[str, Any]] = field(default_factory=dict)
    adapter: dict[str, Any] = field(default_factory=dict)
    listen: dict[str, Any] = field(default_factory=dict)
    obd: dict[str, Any] = field(default_factory=dict)  # where the car answers (route.py)
    responders: list[dict[str, Any]] = field(default_factory=list)
    plug: dict[str, Any] = field(default_factory=dict)
    generic: dict[str, Any] = field(default_factory=dict)
    computers: list[dict[str, Any]] = field(default_factory=list)
    live: dict[str, Any] = field(default_factory=dict)
    sweep: dict[str, Any] = field(default_factory=dict)
    rev: dict[str, Any] = field(default_factory=dict)
    clear: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


class SweepAbort(Exception):
    """A burst of CAN errors: stop sweeping every computer."""


class NoAnswer(Exception):
    """The car answered nothing in the connect phase: the rest of the run is skipped."""


class Scanner:
    """Runs the phases against one adapter link and writes the run folder.

    Args:
        link: The guarded adapter link.
        out_dir: The run folder (created by the caller).
        options: What to run.
        profile: The car profile, or None for the generic scan.
        person: Who confirms a clear (only asked with --offer-clear).
        echo: Where progress lines go.
        show_vin: Print the full VIN on the screen (never saved).
        intro: Lines printed at the start of the connect phase, after any plug diagnosis.
        emit: Optional progress callback (kind, data) for the app; see `events.py`.
    """

    def __init__(
        self,
        link: ElmLink,
        out_dir: Path,
        options: Options,
        profile: Profile | None = None,
        person: Person | None = None,
        echo: Callable[[str], None] = print,
        show_vin: bool = False,
        intro: tuple[str, ...] = (),
        emit: Callable[[str, Any], None] | None = None,
    ) -> None:
        self.link = link
        self._emit_cb = emit
        self.out = out_dir
        self.opt = options
        self.profile = profile
        self.person = person or ConsolePerson()
        self._echo = echo
        self._held: list[str] | None = None  # the connect phase's lines, printed after the plug
        self.show_vin = show_vin
        self.intro = intro
        self.db: Database | None = load_dbc(profile.dbc) if profile and profile.dbc else None
        self.state = RunState(datetime.now().isoformat(timespec="seconds"), asdict(options))
        if profile:
            self.state.profile = {"id": profile.id, "name": profile.name, "tested": profile.tested}
            if profile.tire_light is not None:
                self.state.profile["tire_light"] = asdict(profile.tire_light)
        self.route: rt.Route | None = None
        self._hint: rt.Route | None = None
        self.engine: rt.Responder | None = None
        self.sent = 0
        self.answered = 0
        self._silent_run = 0
        self._plug_warned = False
        self._can_errors: deque[bool] = deque(maxlen=live.CAN_ERROR_WINDOW)

    def say(self, text: str) -> None:
        """A plain-words progress line (held back during the connect phase, see there)."""
        if self._held is not None:
            self._held.append(text)
        else:
            self._echo(text)

    def emit(self, kind: str, data: Any) -> None:
        """Send one progress event to the app, when there is one."""
        if self._emit_cb is not None:
            self._emit_cb(kind, data)

    def _publish(self) -> None:
        if self._emit_cb is not None:
            self._emit_cb("run", self.run_json())

    # -- running --------------------------------------------------------------------------------

    def run(self) -> RunState:
        """Run every selected phase; one failure never stops the rest. Saves the run folder."""
        table: dict[str, Callable[[], None]] = {
            "connect": self.phase_connect,
            "codes": self.phase_codes,
            "computers": self.phase_computers,
            "live": self.phase_live,
            "rev": self.phase_rev,
            "clear": self.phase_clear,
        }
        try:
            for name in self.opt.phases:
                try:
                    self._run_phase(name, table[name])
                except NoAnswer:
                    break
        finally:
            self.save()
        return self.state

    def _run_phase(self, name: str, fn: Callable[[], None]) -> None:
        started = self.link.now()
        record: dict[str, Any] = {"status": "ok"}
        self.emit("phase", {"name": name, "status": "running"})
        try:
            fn()
        except NoAnswer:
            record["status"] = "stopped: the car did not answer"
            record["seconds"] = round(self.link.now() - started, 1)
            self.state.phases[name] = record
            self.emit("phase", {"name": name, "status": record["status"]})
            self._publish()
            raise
        except KeyboardInterrupt:
            record["status"] = "stopped (Ctrl-C)"
            self.state.phases[name] = record
            self.say(f"  {name}: stopped by Ctrl-C")
            raise
        except Exception as exc:  # noqa: BLE001 - one phase must never end the run
            record["status"] = f"error: {type(exc).__name__}: {exc}"
            record["traceback"] = traceback.format_exc()
            self.say(f"  ERROR in {name}: {exc} (recorded; going on)")
            self._recover()
        record["seconds"] = round(self.link.now() - started, 1)
        self.state.phases[name] = record
        self.emit("phase", {"name": name, "status": record["status"]})
        self._publish()

    def run_json(self) -> dict[str, Any]:
        """The run state as saved: JSON-ready, VIN-shaped text masked."""
        return privacy.scrub_tree(json.loads(json.dumps(asdict(self.state), default=str)))

    def save(self) -> None:
        """Write run.json and scorecard.txt to the run folder."""
        run = self.run_json()
        (self.out / "run.json").write_text(json.dumps(run, indent=1), encoding="utf-8")
        card = scorecard.rows(run)
        text = scorecard.text(card, simulated=self.opt.simulated)
        (self.out / "scorecard.txt").write_text(privacy.scrub_text(text) + "\n", encoding="utf-8")

    def _recover(self) -> None:
        try:
            self.link.drain(0.3)
            self.link.command("ATZ", timeout=3.0)
            self._base_setup()
        except Exception as exc:  # noqa: BLE001
            self.say(f"  adapter reset after error also failed: {exc}")

    # -- helpers -------------------------------------------------------------------------------

    def _base_setup(self) -> None:
        for cmd in ("ATE0", "ATL0", "ATS1", "ATH1", "ATAT1", "ATCAF1"):
            self.link.command(cmd)

    def request(self, line: str, timeout: float = 2.0, retries: int = 1) -> dict[str, Any]:
        """Send one bus request; return its answers, statuses and decoding (never saved raw)."""
        sid = int(line.replace(" ", "")[:2], 16)
        for attempt in range(retries + 1):
            lines = self.link.command(line, timeout=timeout)
            messages, statuses = parse_response(lines)
            if "CAN ERROR" in statuses and attempt < retries:
                self.link.sleep(0.2)
                continue
            break
        answers = []
        for m in messages:
            res = dec.interpret(sid, m.payload)
            if res is not None and res.nrc == 0x78:
                continue  # response pending; the final answer follows
            answers.append(
                {
                    "sender": f"{m.sender:08X}" if m.extended else f"{m.sender:03X}",
                    "payload": m.payload,
                    "complete": m.complete,
                    "positive": None if res is None else res.positive,
                    "nrc": None if res is None or res.nrc is None else res.nrc,
                    "nrc_name": "" if res is None else res.nrc_name,
                }
            )
        self._count(answers)
        return {"request": line, "statuses": statuses, "answers": answers}

    def _count(self, answers: list[dict[str, Any]]) -> None:
        """Count questions and answers, and warn once if a seated car goes quiet mid-run."""
        self.sent += 1
        if answers:
            self.answered += 1
            self._silent_run = 0
            return
        self._silent_run += 1
        if self.answered and self._silent_run >= plug.SILENT_IN_A_ROW and not self._plug_warned:
            self._plug_warned = True
            text = (
                f"WARNING: {self._silent_run} questions in a row got no answer after the car had "
                f"answered: {plug.PLUG_TEXT}."
            )
            self.state.warnings.append(text)
            self.say(text)

    def _volts(self) -> tuple[float | None, str]:
        text = " ".join(self.link.command("ATRV", timeout=1.0))
        return plug.parse_volts(text), text

    # -- phase: connect -------------------------------------------------------------------------

    def phase_connect(self) -> None:
        """Adapter, voltage, a short listen, the route and the responders, the plug check.

        Its progress lines are held back and printed after the plug diagnosis, so a loose plug
        is the first thing the person reads.
        """
        self._held = list(self.intro)
        try:
            self._connect()
        finally:
            held, self._held = self._held, None
            if self.state.plug:
                for text in plug.lines(plug.Diagnosis(**self.state.plug)):
                    self.say(text)
                self.say("")
            for text in held:
                self.say(text)

    def _connect(self) -> None:
        a = self.state.adapter
        a["port"] = self.opt.port_name
        a["baud"] = self.opt.baud
        self.link.drain(0.2)
        self.link.command("ATZ", timeout=3.0)
        self._base_setup()
        a["ATI"] = " ".join(self.link.command("ATI"))
        a["AT@1"] = " ".join(self.link.command("AT@1"))
        stn = self.link.command("STDI")
        a["stn"] = bool(stn) and stn != ["?"]
        a["STDI"] = " ".join(stn) if a["stn"] else ""
        volts, volts_text = self._volts()
        a["volts"], a["volts_text"] = volts, volts_text
        self.say(f"Adapter: {a['ATI'] or '(no answer)'}; battery at the plug: {volts_text or '?'}")
        self.link.command("ATSP0")
        first = self.request("0100", timeout=6.0)
        a["auto_detect"] = first["statuses"]
        dpn = self.link.command("ATDPN")
        a["protocol"] = " ".join(self.link.command("ATDP"))
        a["protocol_number"] = " ".join(dpn)
        self._hint = rt.from_dpn(dpn)
        seen = rt.from_answers(first["answers"], self._hint)
        tried: dict[str, bool] = {}
        if seen is not None:
            tried[seen.label] = True
            self._set_route(
                seen,
                f"the adapter's auto-detect found {a['protocol'].removeprefix('AUTO, ') or 'it'}",
                tried,
            )
        self._listen()
        if self.route is None:
            self._find_route(tried)
        self._learn_responders()
        self._diagnose()

    def _set_route(self, route: rt.Route, how: str, tried: dict[str, bool]) -> None:
        self.route = route
        self.state.obd = rt.record(route, True, how, tried)
        self.say(f"The car answers standard questions on {route.label} ({how}).")

    def _find_route(self, tried: dict[str, bool]) -> None:
        """Ask 0100 on each addressing in turn, the auto-detect's guess first."""
        for candidate in rt.order(self._hint):
            if candidate.label in tried:
                continue
            for cmd in candidate.setup():
                self.link.command(cmd)
            rec = self.request("0100", timeout=2.0, retries=1)
            tried[candidate.label] = any(x["positive"] for x in rec["answers"])
            if tried[candidate.label]:
                silent = [label for label, ok in tried.items() if not ok]
                how = "its 0100 was answered" + (
                    f"; nothing answered on {' or '.join(silent)}" if silent else ""
                )
                self._set_route(candidate, how, tried)
                return
        fallback = self._hint or rt.ELEVEN
        self.state.obd = rt.record(fallback, False, "no answer to 0100", tried)

    def _obd_setup(self) -> rt.Route:
        """Point the adapter at the functional address the car answered on."""
        route = self.route or self._hint or rt.ELEVEN
        for cmd in route.setup():
            self.link.command(cmd)
        return route

    def _listen(self) -> None:
        """A short, silent listen to the car's own traffic on 11-bit and 29-bit CAN."""
        heard: dict[str, int] = {}
        total = 0
        names = {cid: m.name for cid, m in self.db.messages.items()} if self.db else {}
        tracker = events.BusTracker(names)
        self.emit("listen", {"state": "on", "seconds": self.opt.listen_seconds})
        self.link.command("ATCSM1")  # silent monitoring: never acknowledge a frame
        for protocol in (6, 7):
            self.link.command(f"ATSP{protocol}")
            self.link.command("ATAR")
            tracker.reset_window(self.link.now())

            def on_line(t: float, raw: str) -> None:
                frame = parse_frame_line(raw)
                if frame is not None and not frame.error:
                    heard[frame.id_text] = heard.get(frame.id_text, 0) + 1
                    if self._emit_cb is not None:
                        tracker.add(t, frame)
                        if tracker.due(t):
                            self.emit("bus", tracker.snapshot(t))

            before = sum(heard.values())
            stats = self.link.monitor("ATMA", self.opt.listen_seconds / 2, on_line)
            total += sum(heard.values()) - before
            self.state.listen[f"protocol_{protocol}"] = {
                "frames": sum(heard.values()) - before,
                "buffer_full": stats.buffer_full,
            }
        self.state.listen["frames"] = total
        self.state.listen["ids"] = len(heard)
        if self._emit_cb is not None:
            self.emit("bus", tracker.snapshot(self.link.now()))
        self.emit("listen", {"state": "end"})
        known: list[str] = []
        if self.db is not None:
            for cid_text in heard:
                msg = self.db.messages.get(int(cid_text, 16)) if len(cid_text) == 3 else None
                if msg is not None:
                    known.append(msg.name)
            self.state.listen["profile_messages"] = len(self.db.messages)
        self.state.listen["known"] = sorted(known)
        self.say(
            f"Heard {total} frames of the car's own traffic from {len(heard)} IDs"
            + (f"; {len(known)} are in the profile's signal file" if self.db is not None else "")
            + "."
        )
        self.link.drain(0.2)
        self.link.command("ATZ", timeout=3.0)
        self._base_setup()

    def _learn_responders(self) -> None:
        """Every computer that answers the functional 0100, and which one is the engine."""
        if self.route is None:
            return
        self._obd_setup()
        rec = self.request("0100", timeout=2.0, retries=1)
        found = rt.responders(rec["answers"])
        engine_pids: dict[str, list[int]] = {}
        for ans in rec["answers"]:
            data = ans["payload"]
            if ans["positive"] and len(data) >= 6:
                engine_pids[ans["sender"]] = dec.supported_from_bitmap(0, data[2:6])
        self.state.responders = []
        for r in found:
            pids = engine_pids.get(r.reply, [])
            self.state.responders.append(
                {"reply": r.reply, "request": r.request, "unit": r.unit, "rpm": 0x0C in pids}
            )
        # The engine: the first responder that supports engine speed (PID 0C), else the first.
        self.engine = next((r for r in found if 0x0C in engine_pids.get(r.reply, [])), None)
        if self.engine is None and found:
            self.engine = found[0]
        if self.engine is not None:
            self.state.obd["engine_reply"] = self.engine.reply
            self.state.obd["engine_request"] = self.engine.request
            self.say(
                f"{len(found)} computer{'s' if len(found) != 1 else ''} answered the standard "
                f"broadcast; the engine computer replies from {self.engine.reply} "
                f"(unit {self.engine.unit})."
            )

    def _diagnose(self) -> None:
        ev = plug.Evidence(
            self.state.adapter.get("volts"),
            self.state.adapter.get("volts_text", ""),
            int(self.state.listen.get("frames", 0)),
            self.sent,
            self.answered,
        )
        found = plug.diagnose(ev)
        if found is None:
            return
        self.state.plug = asdict(found)
        if not self.answered:
            raise NoAnswer

    # -- phase: codes and the standard reads -----------------------------------------------------

    def _supported(self, mode: str, extra: str = "") -> list[int]:
        found: list[int] = []
        base = 0
        while True:
            rec = self.request(f"{mode}{base:02X}{extra}")
            got: list[int] = []
            for ans in rec["answers"]:
                data = ans["payload"]
                if ans["positive"] and len(data) >= 6:
                    off = 3 if mode == "02" else 2
                    got = sorted(
                        set(got) | set(dec.supported_from_bitmap(base, data[off : off + 4]))
                    )
            found += [n for n in got if n % 0x20]
            if base + 0x20 not in got or base >= 0xE0:
                return sorted(set(found))
            base += 0x20

    def _codes(self, mode: str) -> list[str] | list[Any]:
        """Codes from one of 03, 07, 0A on the functional address: [] when none, the adapter's
        status words when nothing answered."""
        rec = self.request(mode)
        codes: list[str] = []
        for ans in rec["answers"]:
            if ans["positive"]:
                codes += [c for c in dec.obd_dtcs(ans["payload"][1:]) if c not in codes]
        return codes if rec["answers"] else rec["statuses"] or ["NO DATA"]

    def phase_codes(self) -> None:
        """The standard reads on the address the car answers on."""
        g = self.state.generic
        route = self._obd_setup()
        g["asked_on"] = route.label
        self.say(f"Reading codes, readiness and self-test results on {route.label}.")
        for mode, key in (("03", "stored"), ("07", "pending"), ("0A", "permanent")):
            g[f"dtc_{key}"] = self._codes(mode)
        g["mode01_supported"] = self._supported("01")
        rec = self.request("0101")
        for ans in rec["answers"]:
            data = ans["payload"]
            if (
                ans["positive"]
                and len(data) >= 6
                and (self.engine is None or ans["sender"] == self.engine.reply)
            ):
                g["readiness"] = dec.readiness(data[2:6])
                break
        rec = self.request("020200")
        freeze: list[str] = []
        for ans in rec["answers"]:
            data = ans["payload"]
            if ans["positive"] and len(data) >= 5:
                freeze.append(dec.obd_dtc(data[3:5]) if data[3:5] != b"\0\0" else "none stored")
        g["freeze_frame"] = freeze or rec["statuses"] or ["NO DATA"]
        mids = self._supported("06")
        g["mode06_supported"] = mids
        tests = []
        for mid in mids:
            rec = self.request(f"06{mid:02X}", timeout=3.0)
            for ans in rec["answers"]:
                if ans["positive"]:
                    tests += [
                        asdict(t) | {"passed": t.passed}
                        for t in dec.mode06_tests(ans["payload"][1:])
                    ]
        g["mode06_tests"] = tests
        self._vehicle_info(g)
        stored = g["dtc_stored"]
        self.say(
            "  stored codes: "
            + (
                ", ".join(stored)
                if stored and _all_codes(stored)
                else "none"
                if stored == []
                else "no answer"
            )
            + f"; {len(tests)} self-test results"
        )

    def _vehicle_info(self, g: dict[str, Any]) -> None:
        """Service 09: the VIN (kept as its last four), calibration IDs, ECU names."""
        infos = self._supported("09")
        g["mode09_supported"] = infos
        names: dict[str, str] = {}
        for info in infos:
            if info not in (0x02, 0x04, 0x0A):
                continue
            rec = self.request(f"09{info:02X}", timeout=3.0)
            for ans in rec["answers"]:
                if not ans["positive"]:
                    continue
                text = dec.ascii_text(ans["payload"][3:])
                if info == 0x02 and text:
                    g["vin_last4"] = text[-4:]
                    self.say(
                        "  VIN: "
                        + (text if self.show_vin else privacy.mask_vin(text))
                        + ("" if self.show_vin else " (masked; it is never saved)")
                    )
                elif info == 0x04:
                    g.setdefault("calibration_ids", []).append(text)
                elif info == 0x0A:
                    names[ans["sender"]] = text.replace("-", " - ", 1) if "-" in text else text
        g["ecu_names"] = names

    # -- phase: computers ------------------------------------------------------------------------

    def _ask_computer(
        self, name: str, role: str, request: str, reply: str, source: str, setup: list[str]
    ) -> dict[str, Any]:
        """Hello, identification and fault memory of one computer. Decoded results only."""
        for cmd in setup:
            self.link.command(cmd)
        found: dict[str, Any] = {
            "name": name,
            "role": role,
            "address": request,
            "reply": reply,
            "source": source,
            "present": False,
            "ident": {},
            "codes": None,
            "refused": {},
        }
        rec = self.request("3E00", timeout=1.0)
        alive = bool(rec["answers"])
        self._note_refusals(found, rec)
        if not alive:
            rec = self.request("22F181", timeout=1.0)
            alive = bool(rec["answers"])
            self._note_ident(found, 0xF181, rec)
        if not alive and source == "obd":
            alive = bool(self.request("0100", timeout=1.0)["answers"])
        found["present"] = alive
        if not alive:
            self.say(f"  {name}: no answer at {request}")
            return found
        extra = tuple(self.profile.identifiers) if self.profile else ()
        for did in (*IDENT_READ, *extra):
            if did in privacy.PRIVATE_DIDS or f"{did:04X}" in found["ident"]:
                continue
            self._note_ident(found, did, self.request(f"22{did:04X}", timeout=1.5))
        rec = self.request("1902FF", timeout=1.5)
        self._note_refusals(found, rec)
        for ans in rec["answers"]:
            if ans["positive"]:
                found["codes"] = [[c, st] for c, st in dec.uds_dtcs(ans["payload"][3:])]
                break
        codes = found["codes"]
        self.say(
            f"  {name}: answered; {len(found['ident'])} identifiers, codes "
            + ("not readable" if codes is None else ", ".join(c for c, _ in codes) or "none")
        )
        return found

    def _note_ident(self, found: dict[str, Any], did: int, rec: dict[str, Any]) -> None:
        for ans in rec["answers"]:
            data = ans["payload"]
            if ans["positive"] and len(data) >= 3 and data[1:3] == did.to_bytes(2, "big"):
                text = dec.ascii_text(data[3:])
                found["ident"][f"{did:04X}"] = text if text else data[3:].hex().upper()[:32]
                return
        self._note_refusals(found, rec)

    @staticmethod
    def _note_refusals(found: dict[str, Any], rec: dict[str, Any]) -> None:
        for ans in rec["answers"]:
            if ans["nrc"] is not None:
                found["refused"][ans["nrc_name"]] = found["refused"].get(ans["nrc_name"], 0) + 1

    def _computer_setup(self, c: Computer) -> tuple[str, str, list[str]] | None:
        """(request, reply, adapter setup) for a profile computer; None for an unknown engine."""
        kbit = self.route.kbit if self.route else 500
        if c.learned:
            if self.engine is None or self.route is None:
                return None
            return self.engine.request, self.engine.reply, self.engine.setup(self.route)
        return c.request, c.reply, rt.physical_setup(c.request, c.reply, kbit)

    def phase_computers(self) -> None:
        """The OBD computers on their own addresses, then the profile's other computers."""
        self.say("Asking each computer who it is and what codes it holds (read-only).")
        asked: set[str] = set()
        if self.route is not None:
            names = self.state.generic.get("ecu_names") or {}
            for r in rt.responders(
                [{"sender": x["reply"], "positive": True} for x in self.state.responders]
            ):
                label = names.get(r.reply) or f"OBD computer, unit {r.unit}"
                role = "engine" if self.engine and r == self.engine else "obd"
                if role == "engine":
                    label = names.get(r.reply) or "engine computer"
                found = self._ask_computer(
                    label, role, r.request, r.reply, "obd", r.setup(self.route)
                )
                self.state.computers.append(found)
                asked.add(r.request)
        for c in self.profile.others if self.profile else ():
            where = self._computer_setup(c)
            if where is None or where[0] in asked:
                continue
            request, reply, setup = where
            self.state.computers.append(
                self._ask_computer(c.name, c.role, request, reply, "profile", setup)
            )
            asked.add(request)

    # -- phase: live values ------------------------------------------------------------------------

    def _rpm(self) -> float | None:
        """Engine speed from 01 0C on the engine's reply; None when nothing answered."""
        self._obd_setup()
        rec = self.request("010C", timeout=2.0, retries=2)
        for ans in rec["answers"]:
            data = ans["payload"]
            if ans["positive"] and len(data) >= 4 and data[1] == 0x0C:
                return (data[2] * 256 + data[3]) / 4
        return None

    def _standard_snapshot(self) -> dict[str, str]:
        """Every supported service 01 value once, from the engine computer: {pid: data hex}."""
        self._obd_setup()
        pids = self.state.generic.get("mode01_supported")
        if pids is None:
            pids = self._supported("01")
        out: dict[str, str] = {}
        for pid in pids:
            if pid in (0x01, 0x41) or pid % 0x20 == 0:
                continue  # status and bitmaps: read by the codes phase
            rec = self.request(f"01{pid:02X}", timeout=1.0, retries=1)
            for ans in rec["answers"]:
                data = ans["payload"]
                engine_only = self.engine is None or ans["sender"] == self.engine.reply
                if ans["positive"] and len(data) >= 3 and data[1] == pid and engine_only:
                    out[f"{pid:02X}"] = data[2:].hex().upper()
                    break
        return out

    def phase_live(self) -> None:
        """Standard live values, then (with a profile) the time-boxed identifier sweep."""
        lv = self.state.live
        self.say("Reading the standard live values.")
        rpm = self._rpm()
        self.emit("rpm", {"value": rpm, "t": round(self.link.now(), 2)})
        lv["engine_running"] = bool(rpm)
        lv["rpm"] = rpm
        lv["standard"] = self._standard_snapshot()
        self.say(
            f"  {len(lv['standard'])} standard values read, engine "
            + ("running" if rpm else "off" if rpm == 0 else "state unknown")
        )
        note = plug.low_voltage_note(self.state.adapter.get("volts"), bool(rpm))
        if note:
            self.state.warnings.append(note)
            self.say("  " + note)
        sweep = self.state.sweep
        sweep.update(budget_s=self.opt.sweep_seconds, modules=[], stopped="", skipped=[])
        if self.profile is None:
            sweep["skipped"].append("no car profile: manufacturer identifiers not asked")
            return
        present = {c["address"] for c in self.state.computers if c["present"]}
        targets = []
        for c in self.profile.computers:
            if c.role in NEVER_SWEPT:
                sweep["skipped"].append(f"{c.name}: never swept, on purpose")
                continue
            where = self._computer_setup(c)
            if not c.sweep or where is None:
                continue
            if where[0] not in present:
                sweep["skipped"].append(f"{c.name}: did not answer, not swept")
                continue
            targets.append((c, *where))
        if not targets or self.opt.sweep_seconds <= 0:
            return
        self._can_errors = deque(maxlen=live.CAN_ERROR_WINDOW)
        self.say(
            f"Asking for manufacturer identifiers ({self.opt.sweep_seconds:.0f} s in all, "
            "read-only, one request at a time)."
        )
        try:
            for c, request, reply, setup in targets:
                budget = live.budget_for(c.sweep_share, self.opt.sweep_seconds)
                rec = self._sweep_computer(c, request, setup, budget)
                sweep["modules"].append(rec)
                self.say(
                    f"  {c.name}: asked {rec['asked']}, {len(rec['answered'])} answered"
                    + (f"; stopped: {rec['stopped']}" if rec["stopped"] else "")
                )
        except SweepAbort:
            sweep["stopped"] = "a burst of CAN errors: the whole sweep was stopped"
            self.say("  WARNING: " + sweep["stopped"])

    def _ask_did(self, did: int) -> tuple[str, Any]:
        """One 22 request: ('data', size), ('nrc', (code, name)), ('silent', ''), ('error', s)."""
        rec = self.request(f"22{did:04X}", timeout=1.5, retries=0)
        self._can_errors.append("CAN ERROR" in rec["statuses"])
        if sum(self._can_errors) >= live.CAN_ERROR_BURST:
            raise SweepAbort
        for ans in rec["answers"]:
            data = ans["payload"]
            if ans["positive"] and len(data) >= 3 and data[1:3] == did.to_bytes(2, "big"):
                return "data", len(data) - 3
            if ans["nrc"] is not None:
                return "nrc", (ans["nrc"], ans["nrc_name"])
        errors = [s for s in rec["statuses"] if s not in ("NO DATA", "OK")]
        return ("error", errors[0]) if errors else ("silent", "")

    def _sweep_computer(
        self, c: Computer, request: str, setup: list[str], budget: float
    ) -> dict[str, Any]:
        rec: dict[str, Any] = {
            "address": request,
            "name": c.name,
            "budget_s": budget,
            "asked": 0,
            "answered": {},  # did hex -> number of data bytes (the bytes themselves stay unsaved)
            "refused": {},
            "silent": 0,
            "busy": 0,
            "errors": 0,
            "spans": [],
            "stopped": "",
        }
        start = self.link.now()
        for cmd in setup:
            self.link.command(cmd)
        if not self.request("3E00", timeout=1.0, retries=2)["answers"]:
            if not (c.learned and self.request("0100", timeout=1.0)["answers"]):
                rec["stopped"] = "did not answer the hello"
                return rec
        deadline = start + budget
        silent_run = 0
        for span in c.sweep:
            span_rec = {"range": span.text, "why": span.why, "asked": 0, "answered": 0, "done": ""}
            rec["spans"].append(span_rec)
            dids = [d for d in span.dids() if d not in privacy.PRIVATE_DIDS]
            taste = [d for d in live.OBD_RANGE_TASTE if span.first <= d <= span.last]
            if taste:
                dids = taste + [d for d in dids if d not in taste]
            for n, did in enumerate(dids):
                if self.link.now() >= deadline:
                    rec["stopped"] = "time budget used"
                    break
                if taste and n == len(taste) and not span_rec["answered"]:
                    span_rec["done"] = (
                        "skipped: none of " + ", ".join(f"{d:04X}" for d in taste) + " answered"
                    )
                    break
                kind, what = self._ask_did(did)
                rec["asked"] += 1
                span_rec["asked"] += 1
                silent_run = silent_run + 1 if kind == "silent" else 0
                if kind == "data":
                    rec["answered"][f"{did:04X}"] = what
                    span_rec["answered"] += 1
                elif kind == "nrc":
                    code, nrc_name = what
                    rec["refused"][nrc_name] = rec["refused"].get(nrc_name, 0) + 1
                    if code == 0x21:
                        rec["busy"] += 1
                        if rec["busy"] >= live.MAX_BUSY:
                            rec["stopped"] = f"said it was busy {rec['busy']} times: left alone"
                            break
                        self.link.sleep(live.BUSY_WAIT_S)
                elif kind == "silent":
                    rec["silent"] += 1
                    if silent_run >= live.MAX_SILENT_IN_A_ROW:
                        rec["stopped"] = f"went quiet ({silent_run} unanswered in a row)"
                        break
                else:
                    rec["errors"] += 1
                    if rec["errors"] >= live.MAX_ERRORS:
                        rec["stopped"] = f"adapter errors ({what}): left alone"
                        break
                self.link.sleep(c.gap_s)
            else:
                span_rec["done"] = "all asked"
            if rec["stopped"]:
                break
        rec["seconds"] = round(self.link.now() - start, 1)
        rec["alive_after"] = bool(self.request("3E00", timeout=1.0)["answers"]) or c.learned
        return rec

    # -- phase: the rev step (the app's guided step; the car stays parked) ----------------------

    def phase_rev(self) -> None:
        """Engine speed while the person presses the gas pedal a few times, car parked."""
        rev = self.state.rev
        rev.update(ran=False, note="", samples=0, idle=None, peak=None, rose=False)
        ready = getattr(self.person, "ready", None)
        if ready is None:
            rev["note"] = "not run: the rev step needs the app (a person at the screen)"
            return
        if self.engine is None:
            rev["note"] = "not run: no engine computer answered"
            return
        self.emit("step", {"name": "rev", "stage": "prompt", "text": REV_TEXT})
        if not ready(REV_TEXT):
            rev["note"] = "skipped by the person at the car"
            self.emit("step", {"name": "rev", "stage": "skipped"})
            return
        self.emit("step", {"name": "rev", "stage": "running", "seconds": REV_SECONDS})
        self.say("Reading engine speed while the gas pedal is pressed (the car stays parked).")
        self._obd_setup()
        seen: list[float] = []
        end = self.link.now() + REV_SECONDS
        while self.link.now() < end:
            rec = self.request("010C", timeout=0.5, retries=0)
            for ans in rec["answers"]:
                data = ans["payload"]
                if ans["positive"] and len(data) >= 4 and data[1] == 0x0C:
                    value = (data[2] * 256 + data[3]) / 4
                    seen.append(value)
                    self.emit("rpm", {"value": value, "t": round(self.link.now(), 2)})
                    break
            self.link.sleep(0.08)
        rev.update(ran=True, samples=len(seen))
        running = [v for v in seen if v > 0]
        if not running:
            rev["note"] = "the engine was not running (engine speed 0 or no answer)"
        else:
            idle, peak = min(running), max(running)
            rev.update(idle=round(idle), peak=round(peak), rose=peak - idle >= REV_RISE_RPM)
            rev["note"] = (
                f"engine speed followed the pedal: idle about {idle:.0f} rpm, peak {peak:.0f} rpm"
                if rev["rose"]
                else f"engine speed stayed near {idle:.0f} rpm: the pedal was not pressed"
            )
        self.say("  " + rev["note"])
        self.emit("step", {"name": "rev", "stage": "done", "note": rev["note"]})

    # -- phase: clear codes ----------------------------------------------------------------------

    def _clear_snapshot(self) -> dict[str, Any] | None:
        """What a clear erases, read fresh: codes, freeze frame, readiness, rpm."""
        snap: dict[str, Any] = {"rpm": self._rpm()}
        rec = self.request("0101", timeout=2.0, retries=1)
        ready: list[tuple[str, str]] = []
        for ans in rec["answers"]:
            data = ans["payload"]
            if ans["positive"] and len(data) >= 6:
                ready = dec.readiness(data[2:6])
                break
        if not ready:
            return None
        snap["mil"] = ready[0][1]
        snap["readiness"] = [[n, s] for n, s in ready[1:]]
        for mode, key in (("03", "stored"), ("07", "pending"), ("0A", "permanent")):
            got = self._codes(mode)
            snap[key] = got if _all_codes(got) else None
        rec = self.request("020200", timeout=2.0, retries=1)
        snap["freeze"] = None
        for ans in rec["answers"]:
            data = ans["payload"]
            if ans["positive"] and len(data) >= 5:
                snap["freeze"] = dec.obd_dtc(data[3:5]) if data[3:5] != b"\0\0" else "none"
        return snap

    def _read_is_saved(self) -> bool:
        """True when the full standard read is in run.json on disk."""
        self.save()
        try:
            saved = json.loads((self.out / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        g = saved.get("generic") or {}
        ok = (saved.get("phases") or {}).get("codes", {}).get("status") == "ok"
        return ok and isinstance(g.get("dtc_stored"), list) and "mode06_tests" in g

    def _clear_reachable(self) -> bool:
        """False when the car answered on 29-bit and never on 11-bit 7DF: the guard lets a clear
        go only to 7DF on 11-bit CAN, so it cannot be sent on this car."""
        obd = self.state.obd or {}
        if not obd.get("confirmed"):
            return False
        if obd.get("bits") == 11:
            return True
        return any(ok for label, ok in (obd.get("tried") or {}).items() if label.startswith("7DF"))

    def _clear_end(self, result: str, reason: str = "") -> None:
        self.state.clear.update(result=result, reason=reason)
        self.say(f"  clear codes: {result}" + (f" ({reason})" if reason else ""))

    def phase_clear(self) -> None:
        """Offer OBD mode 04 once. It is sent only after every check below has passed."""
        c = self.state.clear
        c.clear()
        c["offered"] = False
        if not self.opt.offer_clear:
            return self._clear_end("not offered", "this run was started without --offer-clear")
        if not self._clear_reachable():
            if not (self.state.obd or {}).get("confirmed"):
                return self._clear_end("refused", "the engine computer did not answer")
            return self._clear_end("refused", rt.CLEAR_29_REASON)
        if self.link.clears_sent:
            return self._clear_end("refused", "clear codes was already used once in this run")
        if not self._read_is_saved():
            return self._clear_end(
                "refused", "the full standard read is not saved, so nothing is erased"
            )
        self._obd_setup()
        before = self._clear_snapshot()
        if before is None:
            return self._clear_end("refused", "the engine computer did not answer")
        c["before"] = before
        if before["rpm"] is None or before["rpm"] > 0:
            return self._clear_end(
                "refused",
                "the engine is running: codes are cleared with the key on and the engine off",
            )
        c["erases"] = erase_list(before)
        c["offered"] = True
        for line in c["erases"]:
            self.say("    " + line)
        if not self.person.confirm_clear(CLEAR_TEXT):
            return self._clear_end("declined", "the person at the car did not type CLEAR")
        rpm = self._rpm()  # again, right before sending
        if rpm is None or rpm > 0:
            return self._clear_end("refused", "the engine was started again before the clear")
        route = self.route if self.route and self.route.bits == 11 else rt.ELEVEN
        for cmd in route.setup():  # guard.py: a clear goes to 7DF on 11-bit CAN and nowhere else
            self.link.command(cmd)
        if not self.link.grant_clear_once():
            return self._clear_end("refused", "clear codes was already used once in this run")
        try:
            rec = self.request("04", timeout=5.0, retries=0)
        finally:
            self.link.revoke_clear()
        c["sent"] = True
        answers = rec["answers"]
        c["answer"] = [
            "accepted" if a["positive"] else f"refused: {a['nrc_name']}" for a in answers
        ] or rec["statuses"]
        self.link.sleep(2.0)
        self._obd_setup()
        c["after"] = self._clear_snapshot()
        accepted = any(a["positive"] for a in answers)
        self._clear_end("cleared" if accepted else "not accepted", "; ".join(c["answer"]))


# -- pure helpers ---------------------------------------------------------------------------------


def _all_codes(value: Any) -> bool:
    """True for a list of trouble codes (possibly empty), False for status words."""
    return isinstance(value, list) and all(
        isinstance(c, str) and c[:1] in "PCBU" and c[1:2].isdigit() for c in value
    )


def erase_list(before: dict[str, Any]) -> list[str]:
    """Plain sentences: exactly what OBD mode 04 erases on this car right now."""
    stored = before.get("stored") or []
    pending = before.get("pending") or []
    ready = before.get("readiness") or []
    done = sum(1 for _, s in ready if s == "complete")
    freeze = before.get("freeze")
    return [
        "Stored codes: " + (", ".join(stored) if stored else "none stored, so none to erase") + ".",
        "Pending codes: " + (", ".join(pending) if pending else "none") + ".",
        "Freeze frame (the snapshot saved with a code): "
        + (f"saved for {freeze}" if freeze not in (None, "none") else "none")
        + ".",
        f"The readiness self-tests: {done} of {len(ready)} are complete now. All are reset, and "
        "they need days of normal driving to complete again (an inspection can fail until then).",
        "The saved self-test results and the engine computer's counters since the last clear.",
        "Not erased: permanent codes"
        + (f" ({', '.join(before['permanent'])})" if before.get("permanent") else "")
        + ", and the other computers' codes (this request only goes to the emissions computers).",
        "Clearing a code does not fix what set it.",
    ]


def make_run_dir(base: Path, kind: str = "scan") -> Path:
    """Create runs/<kind>_<timestamp>/ (or under `base`); a second one in the same second gets
    -2."""
    stamp = f"{kind}_{datetime.now():%Y%m%d_%H%M%S}"
    for n in range(1, 100):
        out = base / (stamp if n == 1 else f"{stamp}-{n}")
        try:
            out.mkdir(parents=True, exist_ok=False)
            return out
        except FileExistsError:
            continue
    raise OSError(f"could not create a run folder under {base}")
