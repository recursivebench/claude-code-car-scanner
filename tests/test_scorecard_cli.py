from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import scan as cli
from car_scanner import scorecard


def _run(**parts: Any) -> dict[str, Any]:
    run: dict[str, Any] = {"phases": {p: {"status": "ok"} for p in parts.pop("phases", ())}}
    run.update(parts)
    return run


def test_nothing_run_is_not_tested_and_says_so() -> None:
    card = scorecard.rows(_run())
    assert [r.verdict for r in card[:6]] == ["not tested"] * 6
    assert card[6].verdict == "not tested"
    assert scorecard.headline(card) == "0 yes, 0 partly, 0 no, 7 not tested"


def test_codes_rows_are_computed_from_the_answers() -> None:
    generic = {
        "dtc_stored": ["P0456"],
        "dtc_pending": [],
        "dtc_permanent": ["NO DATA"],
        "readiness": [["check-engine light", "ON"], ["misfire", "complete"]],
        "freeze_frame": ["P0456"],
        "mode06_tests": [],
    }
    card = scorecard.rows(_run(phases=("codes",), generic=generic))
    assert card[0].verdict == "partly" and "No answer for: permanent" in card[0].evidence
    assert "Found: P0456 (stored)" not in card[0].evidence and "P0456" in card[0].evidence
    assert card[1].verdict == "partly" and "Self-test results: none reported" in card[1].evidence
    assert card[6].verdict == "no"


def test_profile_rows_say_needs_a_car_profile_without_one() -> None:
    run = _run(phases=("codes", "computers", "live"), computers=[], live={"standard": {}})
    card = scorecard.rows(run)
    assert card[3].verdict == scorecard.NEEDS and card[4].verdict == scorecard.NEEDS
    assert scorecard.headline(card).endswith("2 need a car profile")


def test_a_silent_tire_light_computer_is_a_no() -> None:
    profile = {"id": "x", "tire_light": {"computer": "brakes", "how": "indirect", "codes": {}}}
    computers = [
        {"name": "ABS", "role": "brakes", "source": "profile", "present": False, "ident": {},
         "codes": None, "address": "760"},
    ]  # fmt: skip
    card = scorecard.rows(_run(phases=("computers",), profile=profile, computers=computers))
    assert card[4].verdict == "no" and "did not answer" in card[4].evidence
    assert card[3].verdict == "no"


def test_the_cli_runs_the_simulated_cars_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "REPO", tmp_path)
    cli.main(["scan", "--simulate", "fit", "--profile", "honda_fit_2015_2020"])
    out = capsys.readouterr().out
    assert "Result: 2 yes, 3 partly, 1 no, 1 not tested (of 7)." in out
    assert "18DAF10E (unit 0E)" in out
    with pytest.raises(SystemExit) as stop:
        cli.main(["check", "--simulate", "generic11", "--sim-plug", "loose"])
    assert stop.value.code == 2
    assert capsys.readouterr().out.startswith("PLUG: The plug is probably not fully seated")
    cli.main(["check", "--simulate", "generic29"])
    assert "engine computer replies from 18DAF110" in capsys.readouterr().out
    run = next((tmp_path / "runs" / "simulated").iterdir())
    cli.main(["scorecard", str(run)])
    assert "SCORECARD" in capsys.readouterr().out


def test_the_cli_names_a_missing_profile(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["scan", "--simulate", "generic11", "--profile", "nope"])
    assert "honda_fit_2015_2020" in capsys.readouterr().err
