from __future__ import annotations

from car_scanner import decode as dec
from car_scanner.frames import Frame, parse_frame_line, parse_response, reassemble
from car_scanner.simulator import VIN, isotp_frames


def test_parse_frame_line_all_layouts() -> None:
    a = parse_frame_line("158 00 00 02 EE 00 00 00 1C")
    assert a == Frame(0x158, False, bytes.fromhex("000002EE0000001C"))
    b = parse_frame_line("158000002EE0000001C")
    assert b == a
    c = parse_frame_line("18 DA F1 28 02 7E 00")
    assert c == Frame(0x18DAF128, True, bytes.fromhex("027E00"))
    assert parse_frame_line("18DAF128027E00") == c
    damaged = parse_frame_line("1A6 00 00 <RX ERROR")
    assert damaged is not None and damaged.error == "RX ERROR"


def test_parse_frame_line_rejects_status_and_junk() -> None:
    for line in ("NO DATA", "BUFFER FULL", "?", "OK", "SEARCHING...", "ELM327 v1.5", "", "12.3V"):
        assert parse_frame_line(line) is None, line


def test_single_and_multi_frame_reassembly() -> None:
    payload = b"\x49\x02\x01" + VIN.encode()  # the simulator's invented VIN, 20 bytes in all
    lines = ["7E8 " + " ".join(f"{b:02X}" for b in fr) for fr in isotp_frames(payload)]
    assert [line[:6] for line in lines] == ["7E8 10", "7E8 21", "7E8 22"]
    msgs, statuses = parse_response(lines)
    assert statuses == []
    assert len(msgs) == 1 and msgs[0].complete
    assert msgs[0].payload[:3] == bytes.fromhex("490201")
    assert dec.ascii_text(msgs[0].payload[3:]) == VIN


def test_interleaved_senders_and_flow_control_ignored() -> None:
    frames = [
        Frame(0x7E8, False, bytes.fromhex("100A62F181414243")),
        Frame(0x7E9, False, bytes.fromhex("037F2231")),
        Frame(0x7E0, False, bytes.fromhex("3000000000000000")),
        Frame(0x7E8, False, bytes.fromhex("2144454647")),
    ]
    msgs = reassemble(frames)
    by_sender = {m.sender: m for m in msgs}
    assert by_sender[0x7E9].payload == bytes.fromhex("7F2231")
    assert by_sender[0x7E8].payload == bytes.fromhex("62F18141424344454647")
    assert by_sender[0x7E8].complete


def test_missing_consecutive_frame_marks_incomplete() -> None:
    frames = [
        Frame(0x7E8, False, bytes.fromhex("101462F181414243")),
        Frame(0x7E8, False, bytes.fromhex("2244454647484950")),  # sequence 2, 1 missing
    ]
    msgs = reassemble(frames)
    assert len(msgs) == 1 and not msgs[0].complete


def test_status_words_reported() -> None:
    msgs, statuses = parse_response(["NO DATA"])
    assert msgs == [] and statuses == ["NO DATA"]
    _, statuses = parse_response(["CAN ERROR"])
    assert statuses == ["CAN ERROR"]


def test_interpret_positive_and_negative() -> None:
    neg = dec.interpret(0x22, bytes.fromhex("7F2231"))
    assert neg is not None and not neg.positive and neg.nrc_name == "requestOutOfRange"
    pos = dec.interpret(0x22, bytes.fromhex("62F18141"))
    assert pos is not None and pos.positive and pos.data == bytes.fromhex("F18141")
    assert dec.interpret(0x22, bytes.fromhex("7E00")) is None
    assert dec.interpret(0x19, bytes.fromhex("7F1999")).nrc_name == "NRC 0x99"


def test_supported_bitmap() -> None:
    assert dec.supported_from_bitmap(0x00, bytes.fromhex("BE1FA813"))[:6] == [1, 3, 4, 5, 6, 7]
    assert 0x20 in dec.supported_from_bitmap(0x00, bytes.fromhex("00000001"))
    assert dec.supported_from_bitmap(0x20, bytes.fromhex("80000000")) == [0x21]


def test_dtc_decoding() -> None:
    assert dec.obd_dtc(bytes.fromhex("0301")) == "P0301"
    assert dec.obd_dtc(bytes.fromhex("4051")) == "C0051"
    assert dec.obd_dtcs(bytes.fromhex("0203010420")) == ["P0301", "P0420"]
    assert dec.obd_dtcs(bytes.fromhex("00")) == []
    codes = dec.uds_dtcs(bytes.fromhex("40510028"))
    assert codes == [("C0051-00", 0x28)]
    assert dec.dtc_status_text(0x28) == "confirmed,failedSinceClear"


def test_readiness_spark() -> None:
    out = dict(dec.readiness(bytes.fromhex("81076500")))
    assert out["check-engine light"] == "ON"
    assert out["misfire"] == "complete" and out["catalyst"] == "complete"
    assert "secondary air" not in out
    incomplete = dict(dec.readiness(bytes.fromhex("00076501")))
    assert incomplete["catalyst"] == "incomplete"


def test_mode06_records_with_limits() -> None:
    body = bytes.fromhex("01010A" + "0E6A" + "0992" + "FFFF" + "2180240078" + "0000" + "01C2")
    tests = dec.mode06_tests(body)
    assert len(tests) == 2
    o2, cat = tests
    assert o2.mid == 1 and o2.unit == "millivolt" and abs(o2.value - 0x0E6A * 0.122) < 1e-6
    assert o2.passed
    assert cat.value == 120 and cat.maximum == 450 and cat.passed
