"""A read-only OBD-II scanner for any CAN car: find the cable, read the car, print the scorecard.

    uv run scan.py ports                         list USB serial ports, the likely cable marked
    uv run scan.py profiles                      list the car profiles in profiles/
    uv run scan.py check [--port P]              the cable, the plug, and who answers (quick)
    uv run scan.py scan [--profile ID] [--port P]   the full read and the seven-job scorecard
    uv run scan.py scorecard runs/<run>          print a saved run's scorecard again
    uv run scan.py app [--profile ID]            the same read on screens in your browser

No car? Add --simulate generic11 | generic29 | fit to check, scan or app (and --sim-plug
loose|half to see the loose-plug message). Everything sent to the adapter passes
car_scanner/guard.py, which refuses anything that writes to the car. AGENTS.md is the runbook.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from car_scanner import cable, profiles, scorecard, simulator
from car_scanner.elm import ElmLink, open_serial
from car_scanner.scanner import ConsolePerson, Options, Scanner, make_run_dir

REPO = Path(__file__).resolve().parent
RUNS = REPO / "runs"


def _fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(1)


def _add_link_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("--port", help="the cable's serial port (found automatically when omitted)")
    p.add_argument("--baud", type=int, help="serial speed (tried automatically when omitted)")
    p.add_argument("--profile", help="car profile id from profiles/ (omit for the generic scan)")
    p.add_argument("--show-vin", action="store_true", help="print the full VIN (never saved)")
    sim = p.add_argument_group("simulated car (no cable, no car)")
    sim.add_argument("--simulate", choices=sorted(simulator.CARS), help="use a simulated car")
    sim.add_argument("--sim-plug", choices=simulator.PLUGS, default="seated")
    sim.add_argument("--sim-code", default="", help="a stored engine code, e.g. P0456")
    sim.add_argument("--sim-engine-running", action="store_true")
    sim.add_argument("--sim-adapter", choices=("stn", "elm"), default="stn")


def _profile(args: argparse.Namespace) -> profiles.Profile | None:
    if not args.profile:
        return None
    try:
        return profiles.load(args.profile)
    except profiles.ProfileError as exc:
        _fail(str(exc))
    return None


def _simulator(args: argparse.Namespace, pace: float = 0.0) -> simulator.FakeElm:
    return simulator.FakeElm(
        args.simulate,
        simulator.STN if args.sim_adapter == "stn" else simulator.ELM,
        engine_running=args.sim_engine_running,
        stored_code=args.sim_code.upper(),
        plug=args.sim_plug,
        pace=pace,
    )


def _link(args: argparse.Namespace) -> tuple[ElmLink, str, int]:
    """The guarded link: to the simulator, or to the real cable."""
    if args.simulate:
        sim = _simulator(args)
        return ElmLink(sim, clock=sim.clock, sleep=sim.sleep), "simulated", 115200
    port = args.port
    if not port:
        from serial.tools import list_ports

        try:
            port = cable.pick_port(list_ports.comports(), sys.platform)
        except cable.CableNotFound as exc:
            _fail(str(exc))
    try:
        ser, baud = open_serial(port, args.baud)
    except OSError as exc:
        _fail(str(exc))
    return ElmLink(ser), port, baud


def _scanner(args: argparse.Namespace, phases: tuple[str, ...], kind: str) -> Scanner:
    profile = _profile(args)
    link, port, baud = _link(args)
    options = Options(
        phases=phases,
        sweep_seconds=getattr(args, "sweep_seconds", 0.0),
        offer_clear=getattr(args, "offer_clear", False),
        simulated=args.simulate or "",
        port_name=port,
        baud=baud,
    )
    base = RUNS / "simulated" if args.simulate else RUNS
    person = simulator.SimPerson(True) if args.simulate else ConsolePerson()
    return Scanner(
        link,
        make_run_dir(base, kind),
        options,
        profile,
        person,
        print,
        show_vin=args.show_vin,
        intro=_intro(args, profile),
    )


def _intro(args: argparse.Namespace, profile: profiles.Profile | None) -> tuple[str, ...]:
    intro = []
    if args.simulate:
        intro.append(f"SIMULATED car: {simulator.CARS[args.simulate].description}. No car.")
    intro.append(
        "Car profile: "
        + (f"{profile.name} ({profile.id})" if profile else "none (the generic scan)")
    )
    return tuple(intro)


def cmd_ports(_args: argparse.Namespace) -> None:
    """List serial ports."""
    from serial.tools import list_ports

    for line in cable.port_lines(list_ports.comports()):
        print(line)


def cmd_profiles(_args: argparse.Namespace) -> None:
    """List the car profiles."""
    try:
        found = profiles.available()
    except profiles.ProfileError as exc:
        _fail(str(exc))
    for p in found:
        print(f"{p.id:<28} {p.name} (tested {p.tested})")
    print(f"{len(found)} profile(s). How to add one: profiles/README.md")


def cmd_check(args: argparse.Namespace) -> None:
    """The connect phase alone: cable, plug, voltage, who answers."""
    scan = _scanner(args, ("connect",), "check")
    state = scan.run()
    print(f"\nSaved {scan.out.relative_to(REPO)}/ (run.json; VIN masked).")
    if state.plug:
        print("Result: " + state.plug["headline"] + ".")
        sys.exit(2 if state.plug["plug"] else 1)
    obd = state.obd
    if not obd.get("confirmed"):
        status = state.phases.get("connect", {}).get("status", "not run")
        print(f"Result: no standard answer from the car (connect phase: {status}).")
        sys.exit(1)
    print(
        f"Result: the car answers on {obd['address']}; "
        f"{len(state.responders)} computer(s) answered; engine computer replies from "
        f"{obd.get('engine_reply', '?')}. Ready for `scan`."
    )


def cmd_scan(args: argparse.Namespace) -> None:
    """The full read and the scorecard."""
    scan = _scanner(args, ("connect", "codes", "computers", "live", "clear"), "scan")
    scan.run()
    run = scan.run_json()
    print()
    print(scorecard.text(scorecard.rows(run), simulated=args.simulate or ""))
    print(f"\nSaved {scan.out.relative_to(REPO)}/ (run.json and scorecard.txt; VIN masked).")
    if run.get("plug", {}).get("plug"):
        sys.exit(2)


def cmd_scorecard(args: argparse.Namespace) -> None:
    """Print a saved run's scorecard."""
    path = Path(args.run) / "run.json"
    try:
        run = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _fail(f"cannot read {path}: {exc}")
    sim = (run.get("options") or {}).get("simulated", "")
    print(scorecard.text(scorecard.rows(run), simulated=sim))


def cmd_app(args: argparse.Namespace) -> None:
    """The read on screens in the browser (127.0.0.1 only)."""
    from car_scanner import app, events

    profile = _profile(args)
    sim = None
    if args.simulate:
        sim = _simulator(args, pace=1.0)  # the screens move at a real car's speed
        link, port, baud = ElmLink(sim, clock=sim.clock, sleep=sim.sleep), "simulated", 115200
    else:
        link, port, baud = _link(args)
    hub = events.Hub(events.initial_state(args.simulate or "", profile.name if profile else ""))
    options = Options(
        phases=app.APP_PHASES,
        sweep_seconds=args.sweep_seconds
        if args.sweep_seconds is not None
        else (30.0 if args.simulate else 120.0),
        simulated=args.simulate or "",
        port_name=port,
        baud=baud,
    )
    person = app.AppPerson(hub, sim.rev if sim is not None else None)
    base = RUNS / "simulated" if args.simulate else RUNS
    session = app.Session(hub, link, options, profile, base, person, _intro(args, profile))
    app.run_app(session, args.http_port, not args.no_browser)


def main(argv: list[str] | None = None) -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("ports", help="list USB serial ports").set_defaults(fn=cmd_ports)
    sub.add_parser("profiles", help="list car profiles").set_defaults(fn=cmd_profiles)
    p = sub.add_parser("check", help="cable, plug and who answers (quick, read-only)")
    _add_link_options(p)
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("scan", help="the full read-only scan and the scorecard")
    _add_link_options(p)
    p.add_argument(
        "--sweep-seconds",
        type=float,
        default=120.0,
        help="time for the manufacturer-identifier sweep (profile only; default 120, 0 skips)",
    )
    p.add_argument(
        "--offer-clear",
        action="store_true",
        help="offer to clear the engine codes once (needs CLEAR typed by the person at the car)",
    )
    p.set_defaults(fn=cmd_scan)
    p = sub.add_parser("app", help="the same read-only scan, on screens in your browser")
    _add_link_options(p)
    p.add_argument(
        "--sweep-seconds",
        type=float,
        default=None,
        help="time for the manufacturer-identifier sweep (profile only; default 120, 30 simulated)",
    )
    p.add_argument("--http-port", type=int, default=8765, help="the page's port (default 8765)")
    p.add_argument("--no-browser", action="store_true", help="do not open a browser")
    p.set_defaults(fn=cmd_app)
    p = sub.add_parser("scorecard", help="print a saved run's scorecard")
    p.add_argument("run", help="a run folder, e.g. runs/scan_20261212_150000")
    p.set_defaults(fn=cmd_scorecard)
    args = parser.parse_args(argv)
    try:
        args.fn(args)
    except KeyboardInterrupt:
        print("\nStopped (Ctrl-C). Nothing more was sent.")
        sys.exit(130)


if __name__ == "__main__":
    main()
