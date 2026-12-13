"""The on-screen app: what the page receives is safe to show, and the server stays on 127.0.0.1."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from car_scanner import app, events, privacy, profiles, simulator
from car_scanner.elm import ElmLink
from car_scanner.scanner import Options

FIT = profiles.load("honda_fit_2015_2020")
CABLE = "/dev/cu.usbserialFAKE1"  # what a real cable's port looks like, with its serial


def _session(
    tmp_path: Path, car: str, profile: profiles.Profile | None = None, **sim_args: Any
) -> tuple[app.Session, simulator.FakeElm]:
    sim = simulator.FakeElm(car, **sim_args)
    hub = events.Hub(events.initial_state(car, profile.name if profile else ""))
    opts = Options(phases=app.APP_PHASES, sweep_seconds=10.0, simulated=car, port_name=CABLE)
    person = simulator.SimPerson(confirm=True, sim=sim)
    link = ElmLink(sim, clock=sim.clock, sleep=sim.sleep)
    return app.Session(hub, link, opts, profile, tmp_path, person), sim  # type: ignore[arg-type]


def _run(tmp_path: Path, car: str, profile: profiles.Profile | None = None, **kw: Any) -> dict:
    session, sim = _session(tmp_path, car, profile, **kw)
    session.hub.publish("started")
    session._run()
    assert "04" not in sim.sent_lines  # the app never clears codes
    return events.view(session.hub.snapshot())


def test_the_page_never_gets_the_vin_or_the_cables_device_path(tmp_path: Path) -> None:
    for car, profile in (("generic11", None), ("fit", FIT)):
        shown = _run(tmp_path / car, car, profile)
        text = json.dumps(shown)
        assert shown["done"] and not shown["error"]
        assert not privacy.VIN_RE.search(text) and simulator.VIN not in text
        assert "usbserial" not in text and "/dev/" not in text
        assert shown["connect"]["adapter"] == "SIMULATED STN-COMPATIBLE"
        assert shown["selftests"]["vin_last4"] == simulator.VIN[-4:]


def test_the_app_shows_the_generic_and_the_fit_results(tmp_path: Path) -> None:
    generic = _run(tmp_path / "g", "generic11")
    assert generic["headline"] == "2 yes, 1 partly, 1 no, 1 not tested, 2 need a car profile"
    assert not generic["live"]["sweep"]["profile"]
    fit = _run(tmp_path / "f", "fit", FIT)
    assert fit["headline"] == "2 yes, 3 partly, 1 no, 1 not tested"
    assert fit["listen"]["known"] == 14 and fit["bus"]["tiles"]
    clear = fit["card"][5]
    assert clear["verdict"] == "not tested" and "--offer-clear" in clear["evidence"]


def test_the_rev_step_reads_engine_speed_with_the_car_parked(tmp_path: Path) -> None:
    shown = _run(tmp_path, "generic11")
    rev = shown["rev"]
    assert rev["ran"] and rev["rose"] and rev["peak"] > 2500 and 600 < rev["idle"] < 900
    assert len(shown["rpm"]["history"]) > 20
    assert shown["step"]["stage"] == "done"


def test_the_loose_plug_message_comes_first(tmp_path: Path) -> None:
    shown = _run(tmp_path, "generic11", plug="half")
    assert shown["connect"]["plug"]["plug"] is True
    assert shown["log"][0].startswith("PLUG: The plug is probably not fully seated")
    assert "codes" not in shown["phases"]  # nothing else ran


def test_the_app_never_offers_to_clear_even_when_asked(tmp_path: Path) -> None:
    session, _ = _session(tmp_path, "generic11")
    forced = app.Session(
        session.hub, session.link, Options(offer_clear=True), None, tmp_path, session.person
    )
    assert forced.options.offer_clear is False
    assert app.AppPerson(session.hub).confirm_clear("clear?") is False


def test_screen_text_is_scrubbed() -> None:
    vin_shaped = "ABC" + "0" * 10 + "1234"  # built here so the tree holds no VIN-shaped string
    home = "/" + "Users" + "/someone/x"  # a home folder, built here as well
    text = events.safe_text(f"opened {CABLE} for {home} and {vin_shaped}")
    assert "/dev/" not in text and "someone" not in text and vin_shaped not in text
    assert "1234" in text  # the last four stay


def test_the_server_listens_on_127_0_0_1_only_and_answers(tmp_path: Path) -> None:
    session, _ = _session(tmp_path, "generic11")
    session.person = app.AppPerson(session.hub)
    server = app.serve(session.hub, session, port=0)
    assert app.HOST == "127.0.0.1" and server.server_address[0] == "127.0.0.1"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/", timeout=5) as r:
            assert b"Car scanner" in r.read()
        with urllib.request.urlopen(base + "/api/state", timeout=5) as r:
            state = json.load(r)
        assert state["started"] is False and state["connect"]["adapter"] == "not connected yet"
        req = urllib.request.Request(base + "/api/advance", data=b"{}", method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            assert json.load(r) == {"ok": False}  # no step is waiting
        for path in ("/../scan.py", "/static/app.js/../../app.py", "/api/nothing"):
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(base + path, timeout=5)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
