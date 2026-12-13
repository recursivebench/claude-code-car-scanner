"""Whole scans against the simulated cars: generic 11-bit, generic 29-bit and the Fit."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from car_scanner import guard, privacy, profiles, scorecard, simulator
from car_scanner.elm import ElmLink
from car_scanner.scanner import PHASES, Options, Scanner

FIXTURES = Path(__file__).parent / "fixtures"
FIT = profiles.load("honda_fit_2015_2020")
TEST11 = profiles.load(str(FIXTURES / "generic11_test.toml"))


def _scan(
    tmp_path: Path,
    car: str,
    profile: profiles.Profile | None = None,
    confirm: bool = True,
    lines: list[str] | None = None,
    **kwargs: Any,
) -> tuple[Scanner, dict[str, Any], simulator.FakeElm]:
    sim_args = {k: kwargs.pop(k) for k in ("engine_running", "stored_code", "plug") if k in kwargs}
    adapter = kwargs.pop("adapter", simulator.STN)
    tmp_path.mkdir(parents=True, exist_ok=True)
    sim = simulator.FakeElm(car, adapter, **sim_args)
    link = ElmLink(
        sim, clock=sim.clock, sleep=sim.sleep, command_probes=kwargs.get("command_probes", False)
    )
    opts = Options(simulated=car, port_name="sim", sweep_seconds=30.0, **kwargs)
    out = lines if lines is not None else []
    scan = Scanner(link, tmp_path, opts, profile, simulator.SimPerson(confirm), out.append)
    scan.run()
    return scan, scan.run_json(), sim


def _verdicts(run: dict[str, Any]) -> list[str]:
    return [r.verdict for r in scorecard.rows(run)]


def _every_line_passed_the_guard(sim: simulator.FakeElm) -> None:
    """Replay what the simulator received through a fresh guard state: all allowed."""
    header = protocol = priority = None
    for line in sim.sent_lines:
        verdict = guard.check_line(line, guard.NO_GRANTS, header, protocol, priority)
        if not verdict.allowed:
            assert verdict.kind == "clear" or line.replace(" ", "") == "04", line
        header = guard.header_after(line, header)
        protocol = guard.protocol_after(line, protocol)
        priority = guard.priority_after(line, priority)


# -- the two scorecards the README shows ------------------------------------------------------


def test_a_generic_11_bit_car_with_no_profile(tmp_path: Path) -> None:
    scan, run, sim = _scan(tmp_path, "generic11")
    assert run["obd"]["bits"] == 11 and run["obd"]["engine_reply"] == "7E8"
    assert [r["reply"] for r in run["responders"]] == ["7E8", "7E9"]
    assert _verdicts(run) == ["yes", "yes", "partly", scorecard.NEEDS, scorecard.NEEDS,
                              "not tested", "no"]  # fmt: skip
    card = scorecard.rows(run)
    assert scorecard.headline(card) == "2 yes, 1 partly, 1 no, 1 not tested, 2 need a car profile"
    assert "needs a car profile" in card[2].evidence
    assert not any(line.upper().startswith(("22", "19")) for line in sim.sent_lines[:20])
    _every_line_passed_the_guard(sim)


def test_the_fit_profile_on_29_bit_gives_the_videos_result(tmp_path: Path) -> None:
    scan, run, sim = _scan(tmp_path, "fit", FIT)
    assert run["obd"]["bits"] == 29
    assert run["obd"]["engine_reply"] == "18DAF10E"  # learned, not assumed to be 10
    assert run["obd"]["engine_request"] == "18DA0EF1"
    assert _verdicts(run) == ["yes", "yes", "partly", "partly", "partly", "not tested", "no"]
    card = scorecard.rows(run)
    assert scorecard.headline(card) == "2 yes, 3 partly, 1 no, 1 not tested"
    assert "C0077-78" in card[4].evidence and "17-005" in " ".join(card[4].detail)
    assert "29-bit" not in card[5].evidence  # not offered at all in this run
    assert "never swept" in " ".join(run["sweep"]["skipped"])
    assert not any(m["name"].startswith("airbags") for m in run["sweep"]["modules"])
    assert run["listen"]["known"]  # the profile's DBC names some of the traffic
    _every_line_passed_the_guard(sim)


def test_a_generic_29_bit_car_learns_unit_10(tmp_path: Path) -> None:
    _, run, _ = _scan(tmp_path, "generic29")
    assert run["obd"]["engine_reply"] == "18DAF110"
    assert sorted(r["unit"] for r in run["responders"]) == ["10", "18"]
    assert _verdicts(run)[:2] == ["yes", "yes"]


def test_a_plain_elm327_adapter_works_too(tmp_path: Path) -> None:
    _, run, _ = _scan(tmp_path, "fit", FIT, adapter=simulator.ELM)
    assert not run["adapter"]["stn"]
    assert _verdicts(run)[:2] == ["yes", "yes"]


def test_an_11_bit_profile_asks_its_computers_and_never_sweeps_the_airbags(
    tmp_path: Path,
) -> None:
    _, run, sim = _scan(tmp_path, "generic11", TEST11)
    mine = {c["address"]: c for c in run["computers"] if c["source"] == "profile"}
    assert mine["760"]["present"] and mine["760"]["ident"]["F112"] == "SIM-ABS-ALT"
    assert mine["737"]["present"] and mine["737"]["codes"] is None
    assert any(m["address"] == "760" for m in run["sweep"]["modules"])
    swept_airbags = [x for x in sim.sent_lines if x == "ATSH737"]
    assert len(swept_airbags) == 1  # asked once for who it is, never swept
    v = _verdicts(run)
    assert v[3] == "partly" and v[4] == "partly"


# -- the loose plug ----------------------------------------------------------------------------


@pytest.mark.parametrize(("car", "plug", "why"), [
    ("generic11", "loose", "0.2 V"),
    ("fit", "loose", "0.2 V"),
    ("generic11", "half", "hears the car's own traffic"),
    ("fit", "half", "hears the car's own traffic"),
])  # fmt: skip
def test_a_loose_plug_is_the_first_thing_said(
    tmp_path: Path, car: str, plug: str, why: str
) -> None:
    lines: list[str] = []
    _, run, _ = _scan(tmp_path, car, plug=plug, lines=lines)
    assert lines[0] == (
        "PLUG: The plug is probably not fully seated: push it in firmly and try again."
    )
    assert why in lines[1]
    assert run["plug"]["plug"] is True
    assert list(run["phases"]) == ["connect"]  # nothing else was asked
    assert set(_verdicts(run)) == {"not tested"}
    assert "not fully seated" in scorecard.rows(run)[0].evidence


def test_a_seated_plug_says_nothing_about_the_plug(tmp_path: Path) -> None:
    lines: list[str] = []
    _, run, _ = _scan(tmp_path, "generic11", lines=lines)
    assert not run["plug"] and not any("PLUG" in x for x in lines)


# -- clear codes: locked as in the source --------------------------------------------------


def test_clear_codes_works_once_on_an_11_bit_car_with_the_persons_yes(tmp_path: Path) -> None:
    scan, run, sim = _scan(tmp_path, "generic11", offer_clear=True, stored_code="P0456")
    assert run["clear"]["result"] == "cleared" and scan.link.clears_sent == 1
    assert sim.sent_lines.count("04") == 1
    i = sim.sent_lines.index("04")
    assert sim.sent_lines[i - 3 : i] == ["ATSP6", "ATSH7DF", "ATAR"]
    row = scorecard.rows(run)[5]
    assert row.verdict == "yes" and "Erased: P0456" in row.evidence


def test_clear_codes_is_never_sent_on_a_29_bit_car(tmp_path: Path) -> None:
    for car in ("fit", "generic29"):
        _, run, sim = _scan(tmp_path / car, "fit" if car == "fit" else car, offer_clear=True,
                            stored_code="P0456")  # fmt: skip
        assert run["clear"]["result"] == "refused" and "29-bit" in run["clear"]["reason"]
        assert "04" not in sim.sent_lines
        assert scorecard.rows(run)[5].verdict == "not tested"


def test_clear_codes_needs_the_persons_yes_and_the_engine_off(tmp_path: Path) -> None:
    _, run, sim = _scan(tmp_path / "no", "generic11", confirm=False, offer_clear=True,
                        stored_code="P0456")  # fmt: skip
    assert run["clear"]["result"] == "declined" and "04" not in sim.sent_lines
    _, run, sim = _scan(tmp_path / "running", "generic11", offer_clear=True,
                        stored_code="P0456", engine_running=True)  # fmt: skip
    assert run["clear"]["result"] == "refused" and "engine is running" in run["clear"]["reason"]
    assert "04" not in sim.sent_lines
    _, run, sim = _scan(tmp_path / "off", "generic11", stored_code="P0456")
    assert run["clear"]["result"] == "not offered" and "04" not in sim.sent_lines


def test_clear_codes_needs_the_read_saved_first(tmp_path: Path) -> None:
    phases = tuple(p for p in PHASES if p != "codes")
    _, run, sim = _scan(tmp_path, "generic11", offer_clear=True, phases=phases)
    assert run["clear"]["result"] == "refused" and "not saved" in run["clear"]["reason"]
    assert "04" not in sim.sent_lines


# -- probes: only with the flag, the profile and the guard's list --------------------------------


def test_probes_go_only_to_the_guards_listed_computers(tmp_path: Path) -> None:
    _, run, sim = _scan(tmp_path, "fit", FIT, command_probes=True)
    sent_to = {r["address"] for r in run["probes"]["results"]}
    assert sent_to == {"18DA28F1", "18DA30F1", "18DA60F1", "18DAEFF1"}
    assert "18DA53F1" not in sent_to  # never the airbags
    row = scorecard.rows(run)[6]
    assert row.verdict == "no" and "say they have a control service" in row.evidence
    _, run, sim = _scan(tmp_path / "generic", "generic11", TEST11, command_probes=True)
    assert run["probes"]["results"] == [] and not any(x.startswith("2F") for x in sim.sent_lines)


# -- privacy -------------------------------------------------------------------------------------


def test_the_vin_is_masked_on_screen_and_never_saved(tmp_path: Path) -> None:
    for car, profile in (("generic11", None), ("fit", FIT)):
        lines: list[str] = []
        out = tmp_path / car
        out.mkdir()
        scan, run, sim = _scan(out, car, profile, lines=lines, offer_clear=True)
        text = "\n".join(lines)
        assert simulator.VIN not in text and "*************4321" in text
        for path in out.iterdir():
            body = path.read_text(encoding="utf-8")
            assert simulator.VIN not in body, path
            assert not privacy.VIN_RE.search(body), path
        assert run["generic"]["vin_last4"] == "4321"
        assert "22F190" not in sim.sent_lines and "22F18C" not in sim.sent_lines


def test_the_run_folder_holds_the_scorecard(tmp_path: Path) -> None:
    _scan(tmp_path, "fit", FIT)
    saved = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    text = (tmp_path / "scorecard.txt").read_text(encoding="utf-8")
    assert "Result: 2 yes, 3 partly, 1 no, 1 not tested (of 7)." in text
    assert scorecard.headline(scorecard.rows(saved)) == "2 yes, 3 partly, 1 no, 1 not tested"
