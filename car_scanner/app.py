"""The on-screen app: the same read-only scan, shown on screens in a browser on this computer.

`uv run scan.py app` (add `--simulate generic11|generic29|fit` without a car). The server is the
standard library's, bound to 127.0.0.1 only, so nothing else on the network can reach it. The
page asks for the state and draws it; it can only start the run and answer the guided step
(Continue or Skip). Nothing it sends can reach the car: every byte still goes through the
scanner's guard, and the app never offers to clear codes (that stays in the terminal, see
AGENTS.md).

Screens: Connect, Listen, Rev (the guided step: car parked, engine running, the rpm dial),
Computers, Self-tests, Live data and the Scorecard. What the page receives is `events.view`:
the VIN masked, no device path, no home folder.
"""

from __future__ import annotations

import dataclasses
import json
import mimetypes
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from car_scanner import events
from car_scanner.elm import ElmLink
from car_scanner.profiles import Profile
from car_scanner.scanner import Options, Scanner, make_run_dir

HOST = "127.0.0.1"  # never another interface: the app is for the person at this computer
STATIC = Path(__file__).resolve().parent / "static"
STATIC_FILES = ("index.html", "app.js", "app.css")
# The clear phase runs only to record "not offered": the app never sets offer_clear.
APP_PHASES = ("connect", "rev", "codes", "computers", "live", "clear")
POLL_WAIT_S = 10.0


class AppPerson:
    """The person at the screen: answers the guided step with Continue or Skip.

    Args:
        hub: Where the step's state is published.
        on_continue: Called when the person presses Continue (the simulator revs its engine).
    """

    def __init__(self, hub: events.Hub, on_continue: Callable[[], None] | None = None) -> None:
        self.hub = hub
        self.on_continue = on_continue
        self._answer: bool | None = None
        self._cond = threading.Condition()
        self.waiting = False

    def ready(self, text: str) -> bool:
        """Wait for Continue (True) or Skip (False)."""
        with self._cond:
            self._answer = None
            self.waiting = True
            while self._answer is None:
                self._cond.wait(0.5)
            self.waiting = False
            answer = self._answer
        if answer and self.on_continue is not None:
            self.on_continue()
        return answer

    def advance(self, skip: bool = False) -> bool:
        """The page's Continue or Skip; False when no step is waiting."""
        with self._cond:
            if not self.waiting:
                return False
            self._answer = not skip
            self._cond.notify_all()
            return True

    def confirm_clear(self, text: str) -> bool:
        """The app never clears codes: always no."""
        return False


class Session:
    """One run of the scan in a background thread, started from the page."""

    def __init__(
        self,
        hub: events.Hub,
        link: ElmLink,
        options: Options,
        profile: Profile | None,
        runs: Path,
        person: AppPerson,
        intro: tuple[str, ...] = (),
    ) -> None:
        self.hub = hub
        self.link = link
        self.options = dataclasses.replace(options, offer_clear=False)  # never from the app
        self.profile = profile
        self.runs = runs
        self.person = person
        self.intro = intro
        self.thread: threading.Thread | None = None
        self.scanner: Scanner | None = None
        self._lock = threading.Lock()

    def start(self) -> bool:
        """Start the run once; False when it already started."""
        with self._lock:
            if self.thread is not None:
                return False
            self.thread = threading.Thread(target=self._run, name="scan", daemon=True)
            self.hub.publish("started")
            self.thread.start()
            return True

    def _echo(self, text: str) -> None:
        print(text, flush=True)
        self.hub.publish("log", text)

    def _run(self) -> None:
        try:
            self.scanner = Scanner(
                self.link,
                make_run_dir(self.runs, "app"),
                self.options,
                self.profile,
                self.person,
                self._echo,
                intro=self.intro,
                emit=self.hub.publish,
            )
            self.scanner.run()
            self._echo(f"Saved the run folder runs/.../{self.scanner.out.name}/ (VIN masked).")
        except Exception as exc:  # noqa: BLE001 - the page must hear about any failure
            self.hub.publish("error", f"{type(exc).__name__}: {exc}")
            self._echo(f"ERROR: {exc}")
        finally:
            self.hub.publish("done")


def make_handler(hub: events.Hub, session: Session) -> type[BaseHTTPRequestHandler]:
    """The request handler bound to this hub and session."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "CarScanner"

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet console
            return

        def _json(self, obj: Any, code: int = 200) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _static(self, name: str) -> None:
            body = (STATIC / name).read_bytes()
            ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            url = urlparse(self.path)
            name = "index.html" if url.path == "/" else url.path.lstrip("/")
            if name in STATIC_FILES:
                self._static(name)
            elif url.path == "/api/state":
                q = parse_qs(url.query)
                try:
                    since = int(q.get("since", ["-1"])[0])
                except ValueError:
                    since = -1
                state = hub.wait_since(since, POLL_WAIT_S) if since >= 0 else hub.snapshot()
                self._json(events.view(state))
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self) -> None:  # noqa: N802 - http.server API
            url = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if 0 < length < 10_000 else b"{}"
            try:
                body = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                body = {}
            if url.path == "/api/start":
                self._json({"ok": session.start()})
            elif url.path == "/api/advance":
                self._json({"ok": session.person.advance(bool(body.get("skip")))})
            else:
                self._json({"error": "not found"}, 404)

    return Handler


class _QuietServer(ThreadingHTTPServer):
    """Drops tracebacks for browsers that close a connection mid-reply (tab closed, reload)."""

    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, BrokenPipeError | ConnectionResetError | ConnectionAbortedError):
            return
        super().handle_error(request, client_address)


def serve(hub: events.Hub, session: Session, port: int = 8765) -> _QuietServer:
    """Bind on 127.0.0.1 (trying the next ports if busy); the caller runs serve_forever."""
    last: OSError | None = None
    for candidate in range(port, port + 20):
        try:
            return _QuietServer((HOST, candidate), make_handler(hub, session))
        except OSError as exc:
            last = exc
    raise OSError(f"no free port from {port} to {port + 19}: {last}")


def run_app(session: Session, port: int, browser: bool) -> None:
    """Serve until Ctrl-C."""
    server = serve(session.hub, session, port)
    url = f"http://{HOST}:{server.server_address[1]}/"
    print(f"Car scanner app: {url}  (only this computer can open it; Ctrl-C stops it)", flush=True)
    if browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nStopping. Nothing more is sent to the adapter.")
    finally:
        server.server_close()
        time.sleep(0.1)
