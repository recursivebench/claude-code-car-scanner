"""Progress events from the scan, folded into what the app's screens show.

The scanner calls its `emit` callback with (kind, data). This module holds the pure parts:

* `BusTracker` turns the listen's frame stream into a few tile updates a second.
* `reduce` folds one event into the app state, so a browser that connects late gets it all.
* `view` turns that state into what each screen draws. Nothing private reaches it: the VIN is
  masked (only its last four characters are kept), home-folder paths and device paths (the
  cable's, which carry its serial number) are replaced, and the adapter is named by what it
  says it is, never by its port.
* `Hub` is the thread-safe publisher the web server reads from.

Event kinds: log, phase, listen, bus, rpm, step, run, done, error.
"""

from __future__ import annotations

import copy
import re
import threading
from dataclasses import dataclass, field
from typing import Any

from car_scanner import live, privacy, scorecard
from car_scanner.frames import Frame

MAX_TILES = 72
LOG_KEEP = 60
RPM_KEEP = 120

# Home folders in any path, on macOS, Linux and Windows (either slash): they carry the user name.
_HOME_RE = re.compile(r"(?:[A-Za-z]:)?[\\/](?:Users|home)[\\/][^\\/\s'\"]+", re.IGNORECASE)
# Serial device paths (/dev/cu.usbserial..., /dev/ttyUSB0, COM3): the cable's serial is in them.
_DEVICE_RE = re.compile(r"/dev/[^\s'\",;)]+|\bCOM\d+\b")


def safe_text(text: str) -> str:
    """Text for the screen: no home folder, no device path, no VIN-shaped string."""
    text = _HOME_RE.sub("~", text)
    text = _DEVICE_RE.sub("the cable", text)
    return privacy.scrub_text(text)


def _safe_tree(value: Any) -> Any:
    if isinstance(value, str):
        return safe_text(value)
    if isinstance(value, dict):
        return {k: _safe_tree(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_safe_tree(v) for v in value]
    return value


# -- the listen's tiles --------------------------------------------------------------------------


@dataclass
class _IdState:
    count: int = 0
    last_t: float = 0.0
    data: bytes = b""
    changes: list[int] = field(default_factory=lambda: [0] * 8)
    since: int = 0
    heat: list[float] = field(default_factory=lambda: [0.0] * 8)
    hz: float = 0.0
    count_at_emit: int = 0


class BusTracker:
    """Aggregates frames per ID for the live tiles. Pure: time comes from the caller.

    Args:
        names: CAN ID -> message name (11-bit IDs, from a profile's signal file), for labels.
        smoothing: Weight of the newest window in the exponential averages (0..1).
    """

    def __init__(self, names: dict[int, str] | None = None, smoothing: float = 0.5) -> None:
        self.names = names or {}
        self.smoothing = smoothing
        self.ids: dict[tuple[int, bool], _IdState] = {}
        self.total = 0
        self._last_emit_t: float | None = None
        self._total_at_emit = 0
        self.fps = 0.0

    def add(self, t: float, frame: Frame) -> None:
        """Count one frame."""
        key = (frame.can_id, frame.extended)
        st = self.ids.get(key)
        if st is None:
            st = self.ids[key] = _IdState()
        if st.data:
            for i in range(min(8, len(frame.data), len(st.data))):
                if frame.data[i] != st.data[i]:
                    st.changes[i] += 1
        st.since += 1
        st.count += 1
        st.last_t = t
        st.data = frame.data
        self.total += 1

    def due(self, t: float, every: float = 0.25) -> bool:
        """True when a bus event should be emitted at time t."""
        return self._last_emit_t is None or t - self._last_emit_t >= every

    def reset_window(self, t: float) -> None:
        """Start a new rate window (after the monitor was paused)."""
        self._last_emit_t = t
        self._total_at_emit = self.total
        for st in self.ids.values():
            st.count_at_emit = st.count
            st.since = 0
            st.changes = [0] * 8

    def snapshot(self, t: float) -> dict[str, Any]:
        """Frames per second, and one tile per ID with its rate, byte heat and age."""
        dt = t - self._last_emit_t if self._last_emit_t is not None else 0.0
        a = self.smoothing
        if dt > 0:
            self.fps = round((1 - a) * self.fps + a * (self.total - self._total_at_emit) / dt, 1)
        tiles = []
        for (cid, ext), st in self.ids.items():
            if dt > 0:
                st.hz = round((1 - a) * st.hz + a * (st.count - st.count_at_emit) / dt, 1)
            if st.since:
                for i in range(8):
                    st.heat[i] = round((1 - a) * st.heat[i] + a * st.changes[i] / st.since, 3)
            st.changes = [0] * 8
            st.since = 0
            st.count_at_emit = st.count
            tiles.append(
                {
                    "id": f"{cid:08X}" if ext else f"{cid:03X}",
                    "name": "" if ext else self.names.get(cid, ""),
                    "hz": st.hz,
                    "count": st.count,
                    "heat": st.heat[: max(1, len(st.data))],
                    "bytes": len(st.data),
                }
            )
        tiles.sort(key=lambda x: (len(x["id"]), x["id"]))
        if len(tiles) > MAX_TILES:
            keep = {x["id"] for x in sorted(tiles, key=lambda x: -x["count"])[:MAX_TILES]}
            tiles = [x for x in tiles if x["id"] in keep]
        self._last_emit_t = t
        self._total_at_emit = self.total
        return {"fps": self.fps, "total": self.total, "ids": len(self.ids), "tiles": tiles}


# -- the app state ---------------------------------------------------------------------------------


def initial_state(simulated: str = "", profile: str = "") -> dict[str, Any]:
    """The state before anything happened."""
    return {
        "seq": 0,
        "simulated": simulated,
        "profile": profile,
        "started": False,
        "done": False,
        "error": "",
        "phase": "",
        "phases": {},
        "log": [],
        "listen": {"state": "idle", "seconds": 0},
        "bus": {"fps": 0.0, "total": 0, "ids": 0, "tiles": []},
        "rpm": {"value": None, "history": []},
        "step": {},
        "run": {},
    }


def reduce(state: dict[str, Any], kind: str, data: Any) -> dict[str, Any]:
    """Fold one event into the state (in place) and return it."""
    if kind == "log":
        state["log"] = (state["log"] + [safe_text(str(data))])[-LOG_KEEP:]
    elif kind == "phase":
        state["phases"][data["name"]] = data["status"]
        if data["status"] == "running":
            state["phase"] = data["name"]
    elif kind == "listen":
        state["listen"] = {**state["listen"], **data}
    elif kind == "bus":
        state["bus"] = data
    elif kind == "rpm":
        value = data.get("value")
        state["rpm"]["value"] = value
        if value is not None:
            state["rpm"]["history"] = (state["rpm"]["history"] + [value])[-RPM_KEEP:]
    elif kind == "step":
        state["step"] = dict(data)
    elif kind == "run":
        state["run"] = data
    elif kind == "started":
        state["started"] = True
    elif kind == "done":
        state["done"] = True
        state["phase"] = ""
    elif kind == "error":
        state["error"] = safe_text(str(data))
    return state


# -- what the screens draw -------------------------------------------------------------------------


def adapter_name(adapter: dict[str, Any]) -> str:
    """The adapter by what it says it is (its chip), never by the port it is on."""
    chip = adapter.get("STDI") if adapter.get("stn") else ""
    name = chip or adapter.get("ATI") or ""
    return safe_text(str(name)) or "not connected yet"


def _connect_view(run: dict[str, Any]) -> dict[str, Any]:
    a = run.get("adapter") or {}
    obd = run.get("obd") or {}
    return {
        "adapter": adapter_name(a),
        "battery": a.get("volts_text") or "",
        "protocol": obd.get("address") if obd.get("confirmed") else "",
        "how": obd.get("how") or "",
        "engine_reply": obd.get("engine_reply") or "",
        "responders": len(run.get("responders") or []),
        "plug": run.get("plug") or {},
        "warnings": run.get("warnings") or [],
    }


def _listen_view(now: dict[str, Any], saved: dict[str, Any]) -> dict[str, Any]:
    out = dict(now)
    if saved:
        out.update(
            frames=saved.get("frames", 0),
            known=len(saved.get("known") or []),
            profile_messages=saved.get("profile_messages", 0),
        )
    return out


def _computers_view(run: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for c in run.get("computers") or []:
        out.append(
            {
                "name": c.get("name", ""),
                "address": c.get("address", ""),
                "source": c.get("source", ""),
                "present": bool(c.get("present")),
                "ident": c.get("ident") or {},
                "codes": c.get("codes") or [],
                "refused": c.get("refused") or {},
            }
        )
    return out


def _selftests_view(run: dict[str, Any]) -> dict[str, Any]:
    g = run.get("generic") or {}
    return {
        "ran": "codes" in (run.get("phases") or {}),
        "stored": g.get("dtc_stored"),
        "pending": g.get("dtc_pending"),
        "permanent": g.get("dtc_permanent"),
        "readiness": g.get("readiness") or [],
        "freeze_frame": g.get("freeze_frame") or [],
        "tests": g.get("mode06_tests") or [],
        "vin_last4": g.get("vin_last4") or "",
        "calibration_ids": g.get("calibration_ids") or [],
    }


def _live_view(run: dict[str, Any]) -> dict[str, Any]:
    lv = run.get("live") or {}
    sweep = run.get("sweep") or {}
    rows = [
        {"name": r.get("name") or f"PID {r['pid']}", "value": r.get("value"),
         "unit": r.get("unit", ""), "pid": r["pid"], "raw": r["raw"]}
        for r in live.standard_rows(lv.get("standard") or {})
    ]  # fmt: skip
    modules = [
        {"name": m.get("name", ""), "answered": len(m.get("answered") or {}),
         "asked": m.get("asked", 0), "stopped": m.get("stopped", "")}
        for m in sweep.get("modules") or []
    ]  # fmt: skip
    return {
        "ran": "live" in (run.get("phases") or {}),
        "rows": rows,
        "sweep": {
            "profile": bool(run.get("profile")),
            "modules": modules,
            "tally": live.tally(sweep),
            "skipped": sweep.get("skipped") or [],
            "stopped": sweep.get("stopped") or "",
        },
    }


def view(state: dict[str, Any]) -> dict[str, Any]:
    """Everything the screens draw, from the app state. Safe to show and to screenshot."""
    run = state.get("run") or {}
    card = scorecard.rows(run) if run else []
    out = {
        "seq": state["seq"],
        "simulated": state["simulated"],
        "profile": state["profile"],
        "started": state["started"],
        "done": state["done"],
        "error": state["error"],
        "phase": state["phase"],
        "phases": state["phases"],
        "log": state["log"],
        "listen": _listen_view(state["listen"], run.get("listen") or {}),
        "bus": state["bus"],
        "rpm": state["rpm"],
        "step": state["step"],
        "rev": run.get("rev") or {},
        "connect": _connect_view(run),
        "computers": _computers_view(run),
        "selftests": _selftests_view(run),
        "live": _live_view(run),
        "card": [
            {"n": r.n, "title": r.title, "verdict": r.verdict, "evidence": r.evidence,
             "detail": list(r.detail)}
            for r in card
        ],
        "headline": scorecard.headline(card) if card else "",
        "question": scorecard.QUESTION,
    }  # fmt: skip
    return _safe_tree(out)


class Hub:
    """Thread-safe state the scan thread publishes into and web handlers read from."""

    def __init__(self, state: dict[str, Any]) -> None:
        self._state = state
        self._cond = threading.Condition()

    def publish(self, kind: str, data: Any = None) -> None:
        """Reduce one event into the state and wake waiting readers."""
        with self._cond:
            reduce(self._state, kind, copy.deepcopy(data))
            self._state["seq"] += 1
            self._cond.notify_all()

    def snapshot(self) -> dict[str, Any]:
        """A deep copy of the current state."""
        with self._cond:
            return copy.deepcopy(self._state)

    def wait_since(self, seq: int, timeout: float) -> dict[str, Any]:
        """The state once its seq is past `seq`, or after `timeout` seconds."""
        with self._cond:
            if self._state["seq"] <= seq:
                self._cond.wait(timeout)
            return copy.deepcopy(self._state)
