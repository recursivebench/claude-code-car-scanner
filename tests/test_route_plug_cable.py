from __future__ import annotations

from dataclasses import dataclass

import pytest

from car_scanner import cable, guard, plug
from car_scanner import route as rt


@dataclass
class Port:
    device: str
    description: str
    vid: int | None


# -- route.py -------------------------------------------------------------------------------------


def test_routes_and_their_adapter_setup() -> None:
    assert rt.TWENTY_NINE.setup() == ["ATSP7", "ATCP18", "ATSHDB33F1", "ATAR"]
    assert rt.ELEVEN.setup() == ["ATSP6", "ATSH7DF", "ATAR"]
    assert rt.ELEVEN_250.setup()[0] == "ATSP8" and rt.TWENTY_NINE_250.kbit == 250


def test_every_route_and_physical_command_is_on_the_allow_list() -> None:
    cmds = [c for r in rt.BY_PROTOCOL.values() for c in r.setup()]
    cmds += rt.physical_setup("7E0", "7E8") + rt.physical_setup("18DA0EF1", "18DAF10E", 250)
    for cmd in cmds:
        assert guard.check_line(cmd).allowed, cmd


def test_the_auto_detect_and_the_answers_name_the_route() -> None:
    assert rt.from_dpn(["A7"]) is rt.TWENTY_NINE and rt.from_dpn(["6"]) is rt.ELEVEN
    assert rt.from_dpn(["A9"]) is rt.TWENTY_NINE_250 and rt.from_dpn(["3"]) is None
    yes29 = [{"sender": "18DAF10E", "positive": True}]
    yes11 = [{"sender": "7E8", "positive": True}]
    assert rt.from_answers(yes29) is rt.TWENTY_NINE and rt.from_answers(yes11) is rt.ELEVEN
    assert rt.from_answers(yes11, rt.ELEVEN_250) is rt.ELEVEN_250
    assert rt.from_answers([{"sender": "7E8", "positive": False}]) is None
    assert rt.order(None) == (rt.ELEVEN, rt.TWENTY_NINE)
    assert rt.order(rt.TWENTY_NINE) == (rt.TWENTY_NINE, rt.ELEVEN)
    assert rt.order(rt.ELEVEN_250) == (rt.ELEVEN_250, rt.TWENTY_NINE_250)


def test_a_responders_address_comes_from_its_own_reply() -> None:
    fit = rt.responder("18DAF10E")
    assert fit == rt.Responder("18DAF10E", "18DA0EF1", 29) and fit.unit == "0E"
    assert fit.setup(rt.TWENTY_NINE) == ["ATSP7", "ATCP18", "ATST32", "ATSHDA0EF1", "ATCRA18DAF10E"]
    tcm = rt.responder("7E9")
    assert tcm == rt.Responder("7E9", "7E1", 11) and tcm.unit == "1"
    assert tcm.setup(rt.ELEVEN) == ["ATSP6", "ATST32", "ATSH7E1", "ATCRA7E9"]
    assert rt.responder("7A8") is None and rt.responder("18DB33F1") is None
    answers = [
        {"sender": "7E8", "positive": True},
        {"sender": "7E8", "positive": True},
        {"sender": "7E9", "positive": False},
        {"sender": "7EA", "positive": True},
    ]
    assert [r.reply for r in rt.responders(answers)] == ["7E8", "7EA"]
    with pytest.raises(ValueError):
        rt.physical_setup("12345", "12345")


def test_the_words_say_which_address_answered_or_what_was_tried() -> None:
    rec = rt.record(rt.TWENTY_NINE, True, "x", {rt.TWENTY_NINE.label: True})
    assert rt.address_text(rec) == "The car answered on 18DB33F1 (functional 29-bit)."
    silent = rt.record(rt.ELEVEN, False, "x", {rt.ELEVEN.label: False, rt.TWENTY_NINE.label: False})
    assert rt.address_text(silent).startswith("Nothing answered on 7DF (functional 11-bit) or")
    assert rt.address_text(None) == ""


# -- plug.py --------------------------------------------------------------------------------------


def test_no_battery_voltage_means_the_plug() -> None:
    for volts, text in ((0.2, "0.2V"), (None, "?"), (5.9, "5.9V")):
        d = plug.diagnose(plug.Evidence(volts, text, 0, 3, 0))
        assert d is not None and d.plug and d.headline == plug.PLUG_TEXT
    assert (
        plug.lines(d)[0] == "PLUG: The plug is probably not fully seated: push it in firmly "
        "and try again."
    )


def test_traffic_heard_but_every_question_unanswered_means_the_plug() -> None:
    d = plug.diagnose(plug.Evidence(12.3, "12.3V", 894, 200, 0))
    assert d is not None and d.plug and "200 questions" in d.detail[0]


def test_silence_with_voltage_is_not_blamed_on_the_plug_alone() -> None:
    d = plug.diagnose(plug.Evidence(12.3, "12.3V", 0, 3, 0))
    assert d is not None and not d.plug and "plug pushed in firmly" in d.detail[1]


def test_a_car_that_answers_has_no_diagnosis() -> None:
    assert plug.diagnose(plug.Evidence(12.3, "12.3V", 0, 3, 1)) is None
    assert plug.diagnose(plug.Evidence(14.2, "14.2V", 500, 30, 30)) is None


def test_voltage_parsing_and_the_low_battery_note() -> None:
    assert plug.parse_volts("12.3V") == 12.3 and plug.parse_volts(" 0.2 v") == 0.2
    assert plug.parse_volts("?") is None and plug.parse_volts("") is None
    assert "11.5 V" in plug.low_voltage_note(11.5, False)
    assert plug.low_voltage_note(11.5, True) == "" and plug.low_voltage_note(12.6, False) == ""


# -- cable.py -------------------------------------------------------------------------------------


def test_one_usb_serial_chip_is_the_cable_on_every_system() -> None:
    mac = [
        Port("/dev/cu.usbserialFAKE1", "vLinker FS", 0x0403),
        Port("/dev/tty.usbserialFAKE1", "vLinker FS", 0x0403),
        Port("/dev/cu.Bluetooth-Incoming-Port", "n/a", None),
    ]
    assert cable.pick_port(mac, "darwin") == "/dev/cu.usbserialFAKE1"
    assert cable.pick_port([Port("/dev/ttyUSB0", "USB Serial", 0x1A86)], "linux") == "/dev/ttyUSB0"
    assert cable.pick_port([Port("COM3", "Silicon Labs", 0x10C4)], "win32") == "COM3"
    assert cable.pick_port([Port("COM4", "Prolific", 0x067B)], "win32") == "COM4"


def test_none_or_several_cables_ask_for_the_port() -> None:
    with pytest.raises(cable.CableNotFound, match="No OBD cable found"):
        cable.pick_port([Port("COM1", "Communications Port", None)], "win32")
    two = [Port("/dev/ttyUSB0", "a", 0x0403), Port("/dev/ttyUSB1", "b", 0x1A86)]
    with pytest.raises(cable.CableNotFound, match="pass --port"):
        cable.pick_port(two, "linux")
    lines = cable.port_lines(two)
    assert "likely the OBD cable (FTDI)" in lines[0] and "CH340" in lines[1]
    assert cable.port_lines([])[0].startswith("No USB serial ports")


def test_no_voltage_with_answers_still_says_plug_first_but_lets_the_scan_go_on() -> None:
    d = plug.diagnose(plug.Evidence(0.0, "0.0V", 100, 3, 3))
    assert d is not None and d.plug and "scan goes on" in d.detail[-1]
