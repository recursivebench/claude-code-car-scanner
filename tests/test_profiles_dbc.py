from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from car_scanner import profiles
from car_scanner.dbc import REPO, decode_message, decode_signal, load_dbc, parse_dbc, value_label

FIT = profiles.load("honda_fit_2015_2020")
DB = load_dbc(REPO / "dbc" / "honda_fit_gk_subset.dbc")
FIXTURES = Path(__file__).parent / "fixtures"


def _parse(text: str) -> profiles.Profile:
    return profiles.parse(tomllib.loads(text), FIXTURES / "x.toml")


BASE = 'id = "x"\nname = "x"\nyears = [2010, 2012]\n'


def test_the_fit_profile_holds_the_fit_specific_parts() -> None:
    assert FIT.id == "honda_fit_2015_2020" and FIT.years == (2015, 2020)
    engine = FIT.by_role("engine")
    assert engine is not None and engine.learned  # never assumed: learned from the reply
    assert {c.role for c in FIT.others} == {"brakes", "steering", "airbags", "gauge", "gateway"}
    brakes = FIT.by_role("brakes")
    assert brakes is not None and (brakes.request, brakes.reply) == ("18DA28F1", "18DAF128")
    assert FIT.by_role("airbags").sweep == ()  # type: ignore[union-attr]
    assert FIT.tire_light is not None and "C0077" in FIT.tire_light.codes
    assert FIT.dbc is not None and FIT.dbc.name == "honda_fit_gk_subset.dbc"
    assert 0xF112 in FIT.identifiers
    assert sum(c.sweep_share for c in FIT.computers) <= 1.0


def test_profiles_list_skips_the_template_and_the_template_stays_valid() -> None:
    ids = [p.id for p in profiles.available()]
    assert ids == ["honda_fit_2015_2020"]
    template = profiles.load(str(REPO / "profiles" / "_template.toml"))
    assert template.by_role("engine").learned  # type: ignore[union-attr]
    assert profiles.load(str(FIXTURES / "generic11_test.toml")).by_role("brakes") is not None


def test_a_missing_profile_names_the_ones_that_exist() -> None:
    with pytest.raises(profiles.ProfileError, match="honda_fit_2015_2020"):
        profiles.load("toyota_corolla_2019")


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ('role = "brakes"\nrequest = "7DF"\nreply = "7E8"', "broadcast"),
        ('role = "brakes"\nrequest = "18DB33F1"\nreply = "18DAF133"', "broadcast"),
        ('role = "brakes"\nrequest = "18DA28F1"\nreply = "18DAF129"', "the reply to"),
        ('role = "brakes"\nrequest = "760"\nreply = "18DAF128"', "both be 11-bit"),
        ('role = "brakes"\nrequest = "18DB28F1"\nreply = "18DAF128"', "18DAxxF1"),
        ('role = "brakes"\nrequest = "learned"', "only the engine"),
        ('role = "seat"\nrequest = "760"\nreply = "768"', "role"),
        (
            'role = "airbags"\nrequest = "737"\nreply = "73F"\n'
            'sweep = [{ first = "F100", last = "F1FF" }]',
            "never swept",
        ),
        (
            'role = "brakes"\nrequest = "760"\nreply = "768"\ngap_s = 0.001\n'
            'sweep = [{ first = "4000", last = "4001" }]',
            "floods",
        ),
    ],
)
def test_bad_computers_are_refused_with_the_reason(block: str, message: str) -> None:
    with pytest.raises(profiles.ProfileError, match=message):
        _parse(BASE + "[[computer]]\n" + block + "\n")


def test_the_vin_and_serial_identifiers_cannot_be_added() -> None:
    for did in ("F190", "F18C"):
        with pytest.raises(profiles.ProfileError, match="stay unread"):
            _parse(BASE + f'[identifiers]\n{did} = "x"\n')


def test_a_tire_light_needs_its_computer() -> None:
    with pytest.raises(profiles.ProfileError, match="no computer with role"):
        _parse(BASE + '[tire_light]\ncomputer = "brakes"\n')


# -- the DBC subset (from the source's tests) ------------------------------------------------


def _sig(msg_name: str, sig_name: str):  # noqa: ANN202 - test helper
    msg = DB.by_name(msg_name)
    assert msg is not None
    return next(s for s in msg.signals if s.name == sig_name)


def test_subset_is_pinned_and_licensed() -> None:
    text = (REPO / "dbc" / "honda_fit_gk_subset.dbc").read_text()
    assert "7ee5b97b6e8b6d456c2c257bf55ec481d99de42c" in text and "MIT" in text
    assert (REPO / "dbc" / "OPENDBC_LICENSE").read_text().startswith("Copyright")
    assert len(DB.messages) == 29


def test_wheel_speeds_15_bit_fields_packed_by_hand() -> None:
    raw = (1000 << 49) | (2000 << 34) | (3000 << 19) | (4000 << 4)
    values = decode_message(raw.to_bytes(8, "big"), DB.messages[0x1D0])
    assert values == {
        "WHEEL_SPEED_FL": 10.0,
        "WHEEL_SPEED_FR": 20.0,
        "WHEEL_SPEED_RL": 30.0,
        "WHEEL_SPEED_RR": 40.0,
    }


def test_steer_angle_signed_and_gear_names() -> None:
    sig = _sig("STEERING_SENSORS", "STEER_ANGLE")
    assert decode_signal(bytes.fromhex("006400000000"), sig) == -10.0
    gear = _sig("GEARBOX_CVT", "GEAR_SHIFTER")
    assert value_label(gear, decode_signal((4 << 16).to_bytes(8, "big"), gear)) == "4 (D)"


def test_parse_dbc_comments_and_values() -> None:
    db = parse_dbc(
        'BO_ 100 TEST: 2 XXX\n SG_ A : 0|4@1+ (2,1) [0|0] "u" EON\n\n'
        'CM_ SG_ 100 A "a comment";\nVAL_ 100 A 0 "zero" 1 "one" ;\n'
    )
    sig = db.messages[100].signals[0]
    assert sig.little_endian and sig.comment == "a comment" and dict(sig.values)[1] == "one"
    assert decode_signal(b"\x03\x00", sig) == 7.0
