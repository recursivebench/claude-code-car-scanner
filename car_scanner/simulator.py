"""A fake ELM327/STN adapter plugged into a fake car, for tests and dry runs. No cable, no car.

Everything here is invented: values, part numbers (they start with ``SIM-``), codes and the
VIN. It models what the scanner must cope with on real cars: echo, prompts, ``?`` for unknown
commands, ``NO DATA``, one ``CAN ERROR`` glitch on the first 29-bit request, ``BUFFER FULL``
when monitoring too much traffic over a slow serial link, multi-frame ISO-TP answers, ``7F``
negative responses, and the receive filter (``ATCRA``). Time is virtual, so a scan with a
two-minute sweep runs in seconds.

Three cars (`CARS`):

* ``generic11``: the common case. The engine computer answers on 11-bit 7DF/7E0 (reply 7E8) and a
  transmission computer on 7E1 (reply 7E9). It also has a brake computer at 760 and an airbag
  computer at 737, which only a car profile knows to ask (the tests ship one).
* ``generic29``: a 29-bit car with the usual numbering: engine unit 10, transmission unit 18.
* ``fit``: modelled on the 2016 Honda Fit in the video. Its own traffic is on 11-bit (frames
  built from the profile's DBC file), but it answers OBD questions only on 29-bit functional
  18DB33F1, and its engine computer answers as unit 0E (reply 18DAF10E), not 10. Its brake,
  steering, airbag, gauge and gateway computers answer on 29-bit; the brake computer holds the
  tire-light code C0077-78 and U3006-16, as the real car's did.

And the plug (`plug`): ``seated``; ``loose`` (no battery voltage at the adapter, nothing on the
bus, every request fails); ``half`` (voltage and the car's traffic are there, but every request
goes unanswered, as in the video before the plug was pushed in).

The engine computer can hold one stored code (`stored_code`) and erases it, its freeze frame
and its readiness on OBD mode 04, but only with the engine off.

For the app: `rev()` starts the engine and blips it three times (the guided rev step, car
parked), and `pace` makes virtual time also pass on the wall clock, so screens update at the
speed a real car would give them.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

from car_scanner.dbc import REPO, Database, Signal, load_dbc, motorola_position

# Invented, and assembled here so the file holds no VIN-shaped string.
VIN = "SIM" + "CAR" + "0" * 7 + "4321"
FIT_DBC = REPO / "dbc" / "honda_fit_gk_subset.dbc"
PLUGS = ("seated", "loose", "half")


@dataclass(frozen=True)
class Adapter:
    """Adapter personality."""

    name: str
    ati: str
    stn: bool
    lines_per_s_at_115200: float
    buffer_lines: int


STN = Adapter("stn", "ELM327 v1.5", True, 520.0, 400)
ELM = Adapter("elm", "ELM327 v1.5", False, 520.0, 25)


@dataclass(frozen=True)
class CarModel:
    """One simulated car."""

    key: str
    description: str
    engine_bits: int  # where the OBD computers answer: 11 or 29
    engine_unit: int  # 29-bit: the engine's unit byte; 11-bit: its offset from 7E0
    transmission_unit: int | None  # the same for the transmission computer, None for none
    body_bits: int  # where the other computers answer
    modules: dict[int, str]  # 29-bit: target byte -> kind; 11-bit: request ID -> kind
    broadcast: tuple[tuple[int, float], ...]  # the car's own 11-bit traffic: (id, period s)
    uses_dbc: bool  # build the traffic from the Fit's DBC file


# The Fit's traffic: (id, period in s). 0x1ED is not in the DBC on purpose.
FIT_SCHEDULE: tuple[tuple[int, float], ...] = (
    (0x158, 0.01), (0x17C, 0.01), (0x156, 0.01), (0x1D0, 0.02), (0x191, 0.02),
    (0x1A4, 0.02), (0x1ED, 0.02), (0x1A6, 0.04), (0x294, 0.04), (0x305, 0.1),
    (0x309, 0.1), (0x324, 0.1), (0x374, 0.1), (0x37B, 0.1), (0x516, 1.0),
)  # fmt: skip
GENERIC_SCHEDULE: tuple[tuple[int, float], ...] = (
    (0x0C9, 0.02), (0x1E9, 0.05), (0x2C3, 0.1), (0x3C1, 0.1), (0x4C9, 0.5),
)  # fmt: skip

CARS: dict[str, CarModel] = {
    "generic11": CarModel(
        "generic11",
        "a generic car answering on 11-bit CAN (engine 7E0/7E8, transmission 7E1/7E9)",
        11,
        0,
        1,
        11,
        {0x760: "brakes", 0x737: "airbags"},
        GENERIC_SCHEDULE,
        False,
    ),
    "generic29": CarModel(
        "generic29",
        "a generic car answering on 29-bit CAN (engine unit 10, transmission unit 18)",
        29,
        0x10,
        0x18,
        29,
        {},
        GENERIC_SCHEDULE,
        False,
    ),
    "fit": CarModel(
        "fit",
        "modelled on the 2016 Honda Fit: OBD on 29-bit only, engine unit 0E, body on 29-bit",
        29,
        0x0E,
        None,
        29,
        {0x28: "brakes", 0x30: "steering", 0x53: "airbags", 0x60: "gauge", 0xEF: "gateway"},
        FIT_SCHEDULE,
        True,
    ),
}


@dataclass
class FakeCar:
    """State of the fake car; values are functions of virtual time."""

    engine_running: bool = False
    counters: dict[int, int] = field(default_factory=dict)
    stored_code: str = ""  # one stored engine code, e.g. P0456 ('' for none)
    cleared: bool = False  # OBD mode 04 was accepted: readiness is reset
    engine_t0: float = 0.0
    rev_t0: float | None = None  # when the simulated person started pressing the gas pedal

    def rpm(self, t: float) -> float:
        """Engine speed: 0 off, about 750 at idle, three blips after `rev_t0`."""
        if not self.engine_running:
            return 0.0
        speed = 750.0 + 15.0 * math.sin(t * 3.1)
        if self.rev_t0 is not None:
            for at, peak in ((1.5, 2400.0), (4.2, 3100.0), (6.9, 2000.0)):
                speed += peak * math.exp(-(((t - self.rev_t0 - at) / 0.5) ** 2))
        return speed

    def values(self, t: float) -> dict[str, float]:
        """Signal values by DBC name at time t (parked: wheels still, in P)."""
        return {"ENGINE_RPM": self.rpm(t), "IMPERIAL_UNIT": 1.0, "GEAR_SHIFTER": 1.0,
                "SELECTED_P": 1.0}  # fmt: skip


def _put(data: bytearray, sig: Signal, value: float) -> None:
    """Place a physical value into frame bytes (fake-car side of the simulator only)."""
    raw = int(round((value - sig.offset) / sig.scale)) & ((1 << sig.length) - 1)
    total = len(data) * 8
    if sig.little_endian:
        full = int.from_bytes(data, "little")
        mask = ((1 << sig.length) - 1) << sig.start
        full = (full & ~mask) | (raw << sig.start)
        data[:] = full.to_bytes(len(data), "little")
        return
    shift = total - motorola_position(sig.start) - sig.length
    full = int.from_bytes(data, "big")
    mask = ((1 << sig.length) - 1) << shift
    full = (full & ~mask) | (raw << shift)
    data[:] = full.to_bytes(len(data), "big")


def car_frame(db: Database | None, car: FakeCar, can_id: int, t: float) -> bytes:
    """Bytes of one broadcast frame of the fake car at time t."""
    count = car.counters.get(can_id, 0)
    car.counters[can_id] = count + 1
    msg = db.messages.get(can_id) if db is not None else None
    if msg is None:
        data = bytearray(8)
        data[2] = min(255, int(car.rpm(t) / 16))  # an undecoded engine-speed-like byte
        data[7] = (count % 16) << 4
        return bytes(data)
    data = bytearray(msg.length)
    values = car.values(t)
    for sig in msg.signals:
        if sig.name == "COUNTER":
            _put(data, sig, count % 4)
        elif sig.name in values:
            _put(data, sig, values[sig.name])
    return bytes(data)


def isotp_frames(payload: bytes) -> list[bytes]:
    """Split a payload into ISO-TP frames, padded to 8 bytes (responder side)."""
    if len(payload) <= 7:
        return [bytes([len(payload)]) + payload.ljust(7, b"\0")]
    frames = [bytes([0x10 | (len(payload) >> 8), len(payload) & 0xFF]) + payload[:6]]
    rest, seq = payload[6:], 1
    while rest:
        frames.append(bytes([0x20 | (seq & 0xF)]) + rest[:7].ljust(7, b"\0"))
        rest, seq = rest[7:], seq + 1
    return frames


def _bitmap(numbers: list[int], base: int) -> bytes:
    value = 0
    for n in numbers:
        if base < n <= base + 32:
            value |= 1 << (31 - (n - base - 1))
    return value.to_bytes(4, "big")


MODE01 = [
    0x01, 0x03, 0x04, 0x05, 0x06, 0x07, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x11, 0x13, 0x15,
    0x1C, 0x1F, 0x20, 0x21, 0x2E, 0x30, 0x31, 0x33, 0x3C, 0x40, 0x41, 0x42, 0x44, 0x49,
]  # fmt: skip
MODE06 = [0x01, 0x02, 0x20, 0x21, 0x40, 0x41, 0x42, 0x60, 0x80, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5]
MODE09 = [0x02, 0x04, 0x06, 0x08, 0x0A]
TRANS_MODE01 = [0x01, 0x0D]


def _dtc_bytes(code: str) -> bytes:
    """Two bytes for a code such as P0456 (the inverse of decode.obd_dtc)."""
    first = ("PCBU".index(code[0]) << 6) | (int(code[1]) << 4) | int(code[2], 16)
    return bytes([first, int(code[3:5], 16)])


def pid_value(pid: int, car: FakeCar, t: float) -> bytes | None:
    """Data bytes of one service 01 value of the fake engine (invented, but they move sensibly)."""
    on = car.engine_running

    def pct(x: float) -> int:
        return int(x * 255 / 100)

    if pid == 0x0C:
        raw = int(car.rpm(t) * 4)
        return bytes([raw >> 8, raw & 0xFF])
    one = {
        0x04: pct(24) if on else 0,
        0x05: 40 + (62 if on else 60),
        0x06: 129 if on else 128,
        0x07: 126,
        0x0B: 31 if on else 99,
        0x0D: 0,
        0x0E: 152 if on else 128,
        0x0F: 40 + 22,
        0x11: pct(15) if on else pct(14),
        0x13: 0x03,
        0x1C: 0x01,
        0x2E: pct(8) if on else 0,
        0x30: 0 if car.cleared else 41,
        0x33: 99,
    }
    if pid in one:
        return bytes([one[pid]])
    two = {
        0x15: 0x5AFF if on else 0x00FF,
        0x1F: int(max(t - car.engine_t0, 0.0)) if on else 0,
        0x21: 0,
        0x31: 0 if car.cleared else 5120,
        0x3C: 4400 if on else 600,
        0x42: 14200 if on else 12300,
        0x44: 32768,
        0x49: pct(15) * 257 if on else pct(14) * 257,
    }
    if pid in two:
        return two[pid].to_bytes(2, "big")
    return None


_MODE06_VALUES: dict[int, tuple[tuple[int, int, int, int, int], ...]] = {
    0x01: ((0x01, 0x0A, 3690, 2450, 65535), (0x02, 0x0A, 1230, 0, 1640)),
    0x21: ((0x80, 0x01, 120, 0, 450),),
    0xA2: ((0x0B, 0x24, 0, 0, 65535), (0x0C, 0x24, 2, 0, 65535)),
}


def engine_answer(req: bytes, car: FakeCar, t: float) -> bytes | None:
    """The fake engine computer's answer to an OBD or UDS request, or None (no answer)."""
    sid, args = req[0], req[1:]
    stored = _dtc_bytes(car.stored_code) if car.stored_code else b""
    if sid == 0x01 and args:
        pid = args[0]
        if pid % 0x20 == 0:
            return bytes([0x41, pid]) + _bitmap(MODE01, pid) if pid <= 0x40 else None
        if pid in (0x01, 0x41):
            first = 0x81 if stored and pid == 0x01 else 0x00
            return bytes([0x41, pid, first, 0x07, 0x65, 0x65 if car.cleared else 0x00])
        value = pid_value(pid, car, t) if pid in MODE01 else None
        return bytes([0x41, pid]) + value if value is not None else None
    if sid == 0x02 and len(args) >= 2:
        if args[0] == 0x00:
            return bytes([0x42, 0x00, args[1]]) + _bitmap([0x02], 0)
        if args[0] == 0x02:
            return bytes([0x42, 0x02, args[1]]) + (stored or b"\0\0")
        return None
    if sid == 0x03:
        return bytes([0x43, 1]) + stored if stored else bytes([0x43, 0])
    if sid in (0x07, 0x0A):
        return bytes([sid + 0x40, 0])
    if sid == 0x04:
        if car.engine_running:
            return b"\x7f\x04\x22"  # conditionsNotCorrect: only with the engine off
        car.stored_code, car.cleared = "", True
        return b"\x44"
    if sid == 0x06 and args:
        mid = args[0]
        if mid % 0x20 == 0:
            return bytes([0x46, mid]) + _bitmap(MODE06, mid)
        if mid in MODE06:
            rec = []
            for tid, uas, val, lo, hi in _MODE06_VALUES.get(
                mid, ((0x80 + mid % 16, 0x24, 0, 0, 65535),)
            ):
                rec.append(
                    bytes([mid, tid, uas]) + b"".join(x.to_bytes(2, "big") for x in (val, lo, hi))
                )
            return b"\x46" + b"".join(rec)
        return None
    if sid == 0x09 and args:
        info = args[0]
        if info == 0x00:
            return b"\x49\x00" + _bitmap(MODE09, 0)
        if info == 0x02:
            return b"\x49\x02\x01" + VIN.encode()
        if info == 0x04:
            return b"\x49\x04\x01" + b"SIMCAL-0001".ljust(16, b"\0")
        if info == 0x06:
            return b"\x49\x06\x01\x12\x34\xab\xcd"
        if info == 0x08:
            return b"\x49\x08\x10" + b"".join(n.to_bytes(2, "big") for n in range(40, 56))
        if info == 0x0A:
            return b"\x49\x0a\x01" + b"ECM\0-SimEngineCtl".ljust(20, b"\0")
        return None
    return uds_answer("engine", req, car, t)


def transmission_answer(req: bytes, car: FakeCar, t: float) -> bytes | None:
    """The fake transmission computer: a few standard answers, no codes."""
    sid, args = req[0], req[1:]
    if sid == 0x01 and args:
        pid = args[0]
        if pid == 0x00:
            return b"\x41\x00" + _bitmap(TRANS_MODE01, 0)
        if pid == 0x01:
            return b"\x41\x01\x00\x00\x00\x00"
        if pid == 0x0D:
            return b"\x41\x0d\x00"
        return None
    if sid in (0x03, 0x07, 0x0A):
        return bytes([sid + 0x40, 0])
    if sid == 0x04:
        return b"\x7f\x04\x22" if car.engine_running else b"\x44"
    if sid == 0x09 and args:
        if args[0] == 0x00:
            return b"\x49\x00" + _bitmap([0x0A], 0)
        if args[0] == 0x0A:
            return b"\x49\x0a\x01" + b"TCM\0-SimTransmissn".ljust(20, b"\0")
        return None
    if sid <= 0x0A:
        return None
    return uds_answer("transmission", req, car, t)


# Identification answers per computer kind (22 F1xx). Invented.
_IDENT: dict[str, dict[bytes, bytes]] = {
    "engine": {b"\xf1\x81": b"SIM-ECM-SW-0001\0\0", b"\xf1\x87": b"SIM-ECM-0001",
               b"\xf1\x90": VIN.encode()},
    "transmission": {b"\xf1\x87": b"SIM-TCM-0001"},
    "brakes": {b"\xf1\x81": b"SIM-ABS-0001\0\0", b"\xf1\x12": b"SIM-ABS-ALT\0\0"},
    "steering": {b"\xf1\x81": b"SIM-EPS-0001\0\0"},
    "airbags": {b"\xf1\x81": b"SIM-SRS-0001\0\0"},
    "gauge": {},
    "gateway": {b"\xf1\x81": b"SIM-GW-0001\0\0"},
}  # fmt: skip
# Fault memory (19 02 FF) per kind: the DTC records, or an NRC (int) when it is refused.
_FAULTS: dict[str, bytes | int] = {
    "engine": b"",
    "transmission": b"",
    # C0077-78 (the Fit's tire-light code) and U3006-16, as on the car in the video.
    "brakes": b"\x40\x77\x78\x28\xf0\x06\x16\x28",
    "steering": b"",
    "airbags": 0x11,
    "gauge": 0x7F,
    "gateway": 0x11,
}


def _blob(size: int, seed: int, moving: dict[int, int] | None = None) -> bytes:
    """A made-up data packet: fixed filler with a few bytes that carry live values."""
    data = bytearray((seed * 7 + k * 13) & 0xFF for k in range(size))
    for at, value in (moving or {}).items():
        data[at] = value & 0xFF
    return bytes(data)


def sim_did(kind: str, did: int, car: FakeCar, t: float) -> bytes | int | None:
    """An invented manufacturer identifier: its data, a refusal code (int), or None (unknown)."""
    rpm = int(car.rpm(t) * 4)
    if kind == "engine":
        if did == 0xF400:
            return _bitmap(MODE01, 0)
        if did in (0xF405, 0xF40C, 0xF40D, 0xF411, 0xF442):
            return pid_value(did & 0xFF, car, t)
        if did == 0x2610:
            return _blob(54, 1, {4: rpm >> 8, 5: rpm, 10: 102 if car.engine_running else 100})
        if did == 0x2611:
            return _blob(63, 2)
        if did == 0x267F:
            return _blob(10, 3, {0: int(car.engine_running)})
        if did == 0x3000:
            return _blob(4, 4)
        if 0x2690 <= did <= 0x2693:
            return 0x33  # locked behind security access
    if kind == "brakes":
        if did == 0x4001:
            return _blob(56, 5)
        if did == 0x4005:
            return _blob(56, 6, {7: 0x40 if car.engine_running else 0x00})
    if kind == "steering":
        if did == 0x4818:
            return _blob(56, 8, {3: 0x8E if car.engine_running else 0x7B})
        if 0x48A0 <= did <= 0x48AF:
            return 0x33
    if kind == "gauge":
        if did == 0x7020:
            return _blob(54, 9, {2: rpm >> 8, 3: rpm})
        if 0x7040 <= did <= 0x7047:
            return 0x7F  # only in another session
    if kind == "gateway" and 0xF100 <= did <= 0xF17F:
        return 0x21  # busy: the sweep backs off
    return None


def uds_answer(kind: str, req: bytes, car: FakeCar | None = None, t: float = 0.0) -> bytes | None:
    """A fake computer's answer to a read request; None when it stays silent."""
    table = _IDENT.get(kind)
    if table is None:
        return None
    sid, args = req[0], req[1:]
    if sid == 0x3E:
        return b"\x7f\x3e\x11" if kind == "steering" else b"\x7e\x00"
    if sid == 0x10:
        return b"\x50\x01\x00\x32\x01\xf4"
    if sid == 0x22:
        did = bytes(args[:2])
        if kind == "airbags" and did == b"\xf1\x8c":
            return b"\x7f\x22\x33"
        if did in table:
            return b"\x62" + did + table[did]
        extra = sim_did(kind, int.from_bytes(did, "big"), car, t) if car and len(did) == 2 else None
        if isinstance(extra, bytes):
            return b"\x62" + did + extra
        return bytes([0x7F, 0x22, extra if extra is not None else 0x31])
    if sid == 0x19:
        faults = _FAULTS.get(kind, 0x11)
        if isinstance(faults, int):
            return bytes([0x7F, 0x19, faults])
        if args and args[0] == 0x02:
            return b"\x59\x02\xff" + faults
        if args and args[0] == 0x0A:
            return b"\x59\x0a\xff"
        return b"\x59\x01\xff\x01\x00" + bytes([len(faults) // 4])
    return b"\x7f" + bytes([sid]) + b"\x11"


class FakeElm:
    """Fake serial port: an ELM327/STN adapter connected to a fake car.

    Args:
        car: Which car (`CARS` key).
        adapter: STN (large buffer, ST commands) or ELM (small buffer, no ST commands).
        engine_running: Start with the engine running.
        stored_code: One stored engine code, e.g. "P0456" ("" for a car with no codes).
        plug: "seated", "loose" or "half" (see the module docstring).
        pace: Wall-clock seconds per virtual second (0: as fast as possible, the default).
    """

    def __init__(
        self,
        car: str = "generic11",
        adapter: Adapter = STN,
        engine_running: bool = False,
        stored_code: str = "",
        plug: str = "seated",
        pace: float = 0.0,
    ) -> None:
        if car not in CARS:
            raise ValueError(f"car is one of {', '.join(CARS)}, not {car!r}")
        if plug not in PLUGS:
            raise ValueError(f"plug is one of {', '.join(PLUGS)}, not {plug!r}")
        self.model = CARS[car]
        self.adapter = adapter
        self.plug = plug
        self.car = FakeCar(engine_running=engine_running, stored_code=stored_code)
        self.db = load_dbc(FIT_DBC) if self.model.uses_dbc else None
        self.t = 0.0
        self.pace = pace
        self._behind = 0.0
        self.baudrate = 115200
        self._pending_baud: int | None = None
        self._inbuf = b""
        self._out = bytearray()
        self.sent_lines: list[str] = []
        self._reset()

    # clock --------------------------------------------------------------------------------

    def _advance(self, seconds: float) -> None:
        self.t += seconds
        if self.pace > 0:
            self._behind += seconds * self.pace
            if self._behind >= 0.02:
                time.sleep(self._behind)
                self._behind = 0.0

    def clock(self) -> float:
        """Virtual seconds."""
        return self.t

    def sleep(self, seconds: float) -> None:
        """Advance virtual time."""
        self._advance(max(0.0, seconds))

    def set_engine(self, running: bool) -> None:
        """The simulated person starts or stops the engine."""
        if running and not self.car.engine_running:
            self.car.engine_t0 = self.t
        self.car.engine_running = running

    def rev(self) -> None:
        """The simulated person starts the engine (car parked) and presses the gas pedal."""
        self.set_engine(True)
        self.car.rev_t0 = self.t

    # adapter state ------------------------------------------------------------------------

    def _reset(self) -> None:
        self.echo = True
        self.spaces = True
        self.headers = False
        self.protocol = 0
        self.auto = True  # protocol 0: search on the next request (ATSP0, the default)
        self.header = "7DF"
        self.priority = "18"
        self.cra: str | None = None
        self.cf: str | None = None
        self.cm: str | None = None
        self.monitoring = False
        self.mon_stn = False
        self.mon_filtered = False
        self.mon_last_t = 0.0
        self.mon_next: dict[int, float] = {}
        self.mon_backlog = 0.0
        self.glitch_29 = True
        self.stn_filters: list[tuple[str, str]] = []

    @property
    def in_waiting(self) -> int:
        """Bytes ready to read; monitoring generates traffic as virtual time passes."""
        if self.monitoring:
            self._generate()
        return len(self._out)

    def read(self, size: int = 1) -> bytes:
        """Return up to `size` bytes; advance time a little when nothing is ready."""
        if self.monitoring:
            self._generate()
        if not self._out:
            self._advance(0.005)
            return b""
        chunk = bytes(self._out[:size])
        del self._out[:size]
        return chunk

    def write(self, data: bytes) -> int:
        """Accept bytes from the host."""
        self._advance(len(data) * 10 / self.baudrate)
        if self.monitoring:
            self.monitoring = False
            self._out += b"STOPPED\r\r>"
            return len(data)
        if self._pending_baud is not None and data == b"\r":
            self._out += b"OK\r\r>"
            self._pending_baud = None
            return len(data)
        self._inbuf += data
        while b"\r" in self._inbuf:
            line, _, self._inbuf = self._inbuf.partition(b"\r")
            self._handle(line.decode("ascii").strip())
        return len(data)

    def close(self) -> None:
        """Nothing to close."""

    # command handling ---------------------------------------------------------------------

    def _emit(self, *lines: str) -> None:
        self._out += ("\r".join(lines) + "\r\r>").encode("ascii")

    def _handle(self, line: str) -> None:
        self.sent_lines.append(line)
        text = line.replace(" ", "").upper()
        self._advance(0.01)
        echo = [line] if self.echo else []
        if text.startswith(("AT", "ST")):
            reply = self._adapter(text)
            if reply is None:
                return
            self._emit(*echo, *reply)
            return
        self._emit(*echo, *self._request(text))

    def _adapter(self, c: str) -> list[str] | None:
        p = self.adapter
        if c in ("ATZ", "ATWS"):
            self._reset()
            return ["", p.ati]
        if c == "ATI":
            return [p.ati]
        if c == "AT@1":
            return ["SIMULATED OBD ADAPTER"]
        if c == "ATRV":
            if self.plug == "loose":
                return ["0.2V"]
            return ["14.2V" if self.car.engine_running else "12.3V"]
        if c in ("ATDP", "ATDPN"):
            names = {6: "ISO 15765-4 (CAN 11/500)", 7: "ISO 15765-4 (CAN 29/500)"}
            if c == "ATDPN":
                return [("A" if self.auto else "") + f"{self.protocol:X}"]
            name = names.get(self.protocol, "")
            return [("AUTO, " + name) if self.auto else name or "AUTO"]
        if c.startswith("ATE"):
            self.echo = c.endswith("1")
        elif c.startswith("ATS") and c[3:] in ("0", "1"):
            self.spaces = c.endswith("1")
        elif c.startswith("ATH") and c[3:] in ("0", "1"):
            self.headers = c.endswith("1")
        elif c.startswith("ATSP"):
            self.protocol = int(c[4:], 16)
            self.auto = self.protocol == 0
        elif c.startswith("ATSH"):
            self.header = c[4:]
        elif c.startswith("ATCP"):
            self.priority = c[4:]
        elif c.startswith("ATCRA"):
            self.cra = c[5:] or None
        elif c.startswith("ATCF"):
            self.cf = c[4:]
        elif c.startswith("ATCM"):
            self.cm = c[4:]
        elif c == "ATAR":
            self.cra = None
        elif c == "ATMA" or (c in ("STMA", "STM") and p.stn):
            self.monitoring = True
            self.mon_stn = c in ("STMA", "STM")
            self.mon_filtered = c == "STM"
            self.mon_next = {cid: self.t + period * 0.37 for cid, period in self.model.broadcast}
            self.mon_backlog = 0.0
            self.mon_last_t = self.t
            return None
        elif c in ("STDI", "STI", "STIX") and p.stn:
            return {"STDI": ["SIMULATED STN-COMPATIBLE"], "STI": ["STN0000 v0.0 (sim)"]}.get(
                c, ["SIM EXTENDED ID"]
            )
        elif c == "STFCP" and p.stn:
            self.stn_filters = []
        elif c.startswith("STFPA") and p.stn:
            pattern, _, mask = c[5:].partition(",")
            self.stn_filters.append((pattern, mask))
        elif c.startswith("ST"):
            return ["?"]
        elif c.startswith("ATBRD"):
            return ["?"]
        return ["OK"]

    # monitor ------------------------------------------------------------------------------

    def _passes(self, cid: int, ext: bool) -> bool:
        if ext != (self.protocol == 7):
            return False
        if self.cra:
            return int(self.cra, 16) == cid
        if self.cf and self.cm:
            return cid & int(self.cm, 16) == int(self.cf, 16) & int(self.cm, 16)
        if self.mon_filtered:
            for pattern, mask in self.stn_filters:
                if cid & int(mask, 16) == int(pattern, 16) & int(mask, 16):
                    return True
            return False
        return True

    def _fmt(self, cid: int, ext: bool, data: bytes) -> str:
        sep = " " if self.spaces else ""
        head = f"{cid:08X}" if ext else f"{cid:03X}"
        if ext and self.spaces:
            head = " ".join(head[i : i + 2] for i in range(0, 8, 2))
        return head + sep + sep.join(f"{b:02X}" for b in data)

    def _generate(self) -> None:
        capacity = self.adapter.lines_per_s_at_115200 * self.baudrate / 115200
        if self.mon_stn:
            capacity *= 1.5
        if not self.spaces:
            capacity *= 1.35
        lines = []
        schedule = self.model.broadcast if self.plug != "loose" else ()
        for cid, period in schedule:
            nxt = self.mon_next.get(cid, self.t)
            while nxt <= self.t:
                if self._passes(cid, False):
                    frame = car_frame(self.db, self.car, cid, nxt)
                    lines.append((nxt, self._fmt(cid, False, frame)))
                nxt += period
            self.mon_next[cid] = nxt
        lines.sort()
        elapsed = max(self.t - self.mon_last_t, 0.0)
        self.mon_last_t = self.t
        if not lines:
            return
        self.mon_backlog += len(lines) - capacity * elapsed
        self.mon_backlog = max(self.mon_backlog, 0.0)
        if self.mon_backlog > self.adapter.buffer_lines * (4 if self.mon_stn else 1):
            self.monitoring = False
            self._out += b"BUFFER FULL\r\r>"
            return
        self._out += ("\r".join(text for _, text in lines) + "\r").encode("ascii")

    # requests -----------------------------------------------------------------------------

    def _obd_computers(self) -> list[tuple[str, int]]:
        """(kind, unit) of the computers that answer the standard questions."""
        m = self.model
        out = [("engine", m.engine_unit)]
        if m.transmission_unit is not None:
            out.append(("transmission", m.transmission_unit))
        return out

    def _ask(self, kind: str, req: bytes) -> bytes | None:
        if kind == "engine":
            return engine_answer(req, self.car, self.t)
        if kind == "transmission":
            return transmission_answer(req, self.car, self.t)
        return uds_answer(kind, req, self.car, self.t)

    def _answers(self, req: bytes, ext: bool, header: str) -> list[tuple[int, bytes]]:
        """Who answers `req` sent to `header`: [(sender ID, payload)]."""
        m = self.model
        answers: list[tuple[int, bytes]] = []
        obd = req[0] <= 0x0A
        if ext:
            if len(header) != 6:
                return answers
            kind, target = header[:2], int(header[2:4], 16)
            if kind == "DB" and target == 0x33:
                if m.engine_bits == 29 and obd:
                    for who, unit in self._obd_computers():
                        ans = self._ask(who, req)
                        if ans is not None:
                            answers.append((0x18DAF100 | unit, ans))
            elif kind == "DA":
                who = next((k for k, u in self._obd_computers() if u == target), None)
                if who is not None and m.engine_bits == 29:
                    ans = self._ask(who, req)
                elif m.body_bits == 29 and target in m.modules and not obd:
                    ans = self._ask(m.modules[target], req)
                else:
                    ans = None
                if ans is not None:
                    answers.append((0x18DAF100 | target, ans))
            return answers
        if len(header) != 3:
            return answers
        cid = int(header, 16)
        if m.engine_bits == 11:
            if cid == 0x7DF and obd:
                for who, unit in self._obd_computers():
                    ans = self._ask(who, req)
                    if ans is not None:
                        answers.append((0x7E8 + unit, ans))
                return answers
            for who, unit in self._obd_computers():
                if cid == 0x7E0 + unit:
                    ans = self._ask(who, req)
                    return [(0x7E8 + unit, ans)] if ans is not None else []
        if m.body_bits == 11 and cid in m.modules and not obd:
            ans = self._ask(m.modules[cid], req)
            if ans is not None:
                answers.append((cid + 8, ans))
        return answers

    def _request(self, text: str) -> list[str]:
        if self.plug == "loose":
            return ["SEARCHING...", "UNABLE TO CONNECT"] if self.protocol == 0 else ["CAN ERROR"]
        if self.plug == "half":
            return ["SEARCHING...", "UNABLE TO CONNECT"] if self.protocol == 0 else ["NO DATA"]
        if self.protocol not in (0, 6, 7):
            return ["NO DATA"]
        if len(text) % 2:
            text = text[:-1]
        req = bytes.fromhex(text)
        if self.protocol == 0:
            # Auto-detect: try 11-bit at 7DF, then 29-bit at 18DB33F1 (each protocol's default
            # functional address); the first that answers becomes the protocol.
            for protocol, header in ((6, "7DF"), (7, "DB33F1")):
                answers = self._answers(req, protocol == 7, header)
                if answers:
                    self.protocol = protocol
                    return ["SEARCHING...", *self._lines(answers, protocol == 7)]
            return ["SEARCHING...", "UNABLE TO CONNECT"]
        ext = self.protocol == 7
        if ext and self.glitch_29:
            self.glitch_29 = False
            return ["CAN ERROR"]
        return self._lines(self._answers(req, ext, self.header), ext) or ["NO DATA"]

    def _lines(self, answers: list[tuple[int, bytes]], ext: bool) -> list[str]:
        lines = []
        for cid, payload in answers:
            if self.cra and int(self.cra, 16) != cid:
                continue  # the receive filter (ATCRA) drops other senders
            if self.cf and self.cm:  # a leftover filter also drops answers
                if cid & int(self.cm, 16) != int(self.cf, 16) & int(self.cm, 16):
                    continue
            for fr in isotp_frames(payload):
                lines.append(self._fmt(cid, ext, fr))
            self._advance(0.01 * len(lines))
        return lines


class SimPerson:
    """The simulated person at the car: confirms a clear only when told to."""

    def __init__(self, confirm: bool = True, sim: FakeElm | None = None) -> None:
        self.confirm = confirm
        self.sim = sim
        self.asked: list[str] = []

    def ready(self, text: str) -> bool:
        """The rev step: start the engine and press the pedal, when there is a car to do it."""
        if self.sim is not None:
            self.sim.rev()
        return self.sim is not None

    def confirm_clear(self, text: str) -> bool:
        """Record the question and give the preset answer."""
        self.asked.append(text)
        if self.confirm:
            print("    (simulated: the person at the car typed CLEAR)")
        return self.confirm
