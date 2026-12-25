"""The setup pages' web server: this PC only, one key per run, closes itself when it's left alone."""

from __future__ import annotations

import json
import os
import queue
import secrets
import threading
import time
import traceback
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .. import config, install, settings, slicing, uilock
from . import RUN_FILE, apps, extras, steps

WEB = Path(__file__).with_name("web")
PORT = 8127
IDLE_S = 30 * 60
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".svg": "image/svg+xml", ".png": "image/png"}
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
LINKS = {
    "studio": "https://bambulab.com/en/download/studio",
    "ha-token": "https://developers.home-assistant.io/docs/auth_api/#long-lived-access-token",
}

# Quick ones are answered at once; those that touch Studio or the printer go to the worker.
QUICK = {
    "models": steps.models, "presets": steps.presets, "mark": steps.mark, "save_printer": steps.save_printer,
    "confirm_temps": steps.confirm_temps, "set_calibration": steps.set_calibration, "keep_plate_photo": steps.keep_plate_photo,
    "plate_confirm": steps.plate_confirm, "camera_accept": steps.camera_accept,
    "apps": lambda: {"apps": [apps.describe(a) for a in apps.APPS], "paste": apps.paste_text()},
    "extras": extras.state, "set_feature": extras.set_feature, "privacy_window": extras.privacy_window,
}
SLOW = {
    "check_status": steps.check_status, "check_camera": steps.check_camera, "check_send": steps.check_send,
    "plate_photo": steps.plate_photo, "plate_look": steps.plate_look, "sheet_slice": steps.sheet_slice, "sheet_print": steps.sheet_print,
    "sheet_photo": steps.sheet_photo, "corners_photo": steps.corners_photo, "camera_fit": steps.camera_fit,
    "app_add": apps.add, "app_remove": apps.remove, "set_plug": extras.set_plug,
    "set_website": extras.set_website, "start_website": extras.start_website, "stop_website": extras.stop_website,
}
EXPECTED = (steps.StepError, apps.AppError, extras.ExtraError, settings.SetupNeeded, settings.SettingsBroken, uilock.StudioBusy, slicing.SliceError)


class SetupServer:
    def __init__(self, port: int = PORT):
        self.key = secrets.token_urlsafe(24)
        self.tasks: dict[str, dict] = {}
        self.work: queue.Queue = queue.Queue()
        self.last = time.time()
        aside = settings.repair()
        self.notice = f"Your settings file was damaged and was put aside as {aside.name}. Please go through setup again." if aside else ""
        handler = type("Handler", (_Handler,), {"app": self})
        try:
            self.http = _Http(("127.0.0.1", port), handler)
        except OSError:  # taken by another program
            self.http = _Http(("127.0.0.1", 0), handler)
        self.port = self.http.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/?key={self.key}"
        settings.write_json(RUN_FILE, {"port": self.port, "key": self.key, "pid": os.getpid()})
        threading.Thread(target=self._worker, daemon=True).start()
        threading.Thread(target=self._idle, daemon=True).start()

    def serve(self) -> None:
        try:
            self.http.serve_forever()
        finally:
            RUN_FILE.unlink(missing_ok=True)

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()

    # ---------------------------------------------------------------- tasks

    def start(self, name: str, args: dict) -> str:
        tid = secrets.token_hex(8)
        self.tasks[tid] = {"state": "waiting", "name": name}
        for old in list(self.tasks)[:-50]:
            if self.tasks[old]["state"] in ("done", "failed"):
                del self.tasks[old]
        self.work.put((tid, name, args))
        return tid

    def _worker(self) -> None:
        import comtypes

        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:
            pass  # importing comtypes just now has already set this thread up
        while True:
            tid, name, args = self.work.get()
            self.tasks[tid]["state"] = "running"
            try:
                self.tasks[tid].update(result=SLOW[name](**args), state="done")
            except Exception as e:  # noqa: BLE001 - shown on the page
                self.tasks[tid].update(error=explain(e), state="failed")
            self.last = time.time()

    def _idle(self) -> None:
        while time.time() - self.last < IDLE_S or any(t["state"] in ("waiting", "running") for t in list(self.tasks.values())):
            time.sleep(10)
        self.http.shutdown()


def explain(e: Exception) -> str:
    if not isinstance(e, EXPECTED):
        log = config.DATA_DIR / "setup-errors.txt"
        with log.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S\n") + "".join(traceback.format_exception(e)) + "\n")
    return str(e) or type(e).__name__


class _Http(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


class _Handler(BaseHTTPRequestHandler):
    app: SetupServer
    protocol_version = "HTTP/1.1"
    server_version = "setup"
    sys_version = ""

    def log_message(self, *a) -> None:
        pass

    # ---------------------------------------------------------------- answers

    def _send(self, code: int, body: bytes, kind: str, **headers: str) -> None:
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                     "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY", "Content-Security-Policy": CSP,
                     **{k.replace("_", "-"): v for k, v in headers.items()}}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _no(self, code: int, text: str) -> None:
        self._json({"error": text}, code)

    # ---------------------------------------------------------------- who may ask

    def _host_ok(self) -> bool:
        """Only this address: a web page elsewhere can't reach in through a name that points here."""
        return self.headers.get("Host") in (f"127.0.0.1:{self.app.port}", f"localhost:{self.app.port}")

    def _key_ok(self) -> bool:
        cookies = dict(c.strip().split("=", 1) for c in (self.headers.get("Cookie") or "").split(";") if "=" in c)
        return any(secrets.compare_digest(self.app.key.encode(), v.encode("utf-8", "replace"))
                   for v in (self.headers.get("X-Setup-Key") or "", cookies.get(f"setup{self.app.port}", "")))

    def _origin_ok(self) -> bool:
        return self.headers.get("Origin") in (f"http://127.0.0.1:{self.app.port}", f"http://localhost:{self.app.port}")

    # ---------------------------------------------------------------- requests

    def do_GET(self) -> None:
        if not self._host_ok():
            return self._no(HTTPStatus.FORBIDDEN, "wrong address")
        u = urlparse(self.path)
        key = parse_qs(u.query).get("key", [""])[0]
        if u.path == "/" and key:
            if not secrets.compare_digest(key.encode(), self.app.key.encode()):
                return self._closed()
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Set-Cookie", f"setup{self.app.port}={self.app.key}; HttpOnly; SameSite=Strict; Path=/")
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if not self._key_ok():
            return self._closed() if u.path == "/" else self._no(HTTPStatus.FORBIDDEN, "Open setup from the Start menu.")
        if u.path != "/api/ping":
            self.app.last = time.time()
        if u.path == "/api/ping":
            return self._json({"app": install.NAME})
        if u.path == "/api/state":
            return self._answer(lambda: {**steps.state(), "notice": self.app.notice})
        if u.path.startswith("/api/task/"):
            t = self.app.tasks.get(u.path.rsplit("/", 1)[1])
            return self._json(t) if t else self._no(404, "Unknown task")
        if u.path.startswith("/picture/"):
            return self._file(config.DATA_DIR, unquote(u.path[len("/picture/"):]), {".png"})
        return self._file(WEB, "index.html" if u.path == "/" else u.path.lstrip("/"), set(TYPES))

    do_HEAD = do_GET

    def do_POST(self) -> None:
        if not (self._host_ok() and self._key_ok() and self._origin_ok()):
            self.close_connection = True
            return self._no(HTTPStatus.FORBIDDEN, "Open setup from the Start menu.")
        self.app.last = time.time()
        try:
            n = int(self.headers.get("Content-Length") or 0)
            args = json.loads(self.rfile.read(n) or b"{}") if n <= 100_000 else None
        except ValueError:
            args = None
        if not isinstance(args, dict):
            self.close_connection = True
            return self._no(400, "Bad request")
        name = urlparse(self.path).path.removeprefix("/api/do/")
        if name in SLOW:
            return self._json({"task": self.app.start(name, args)}, 202)
        if name in QUICK:
            return self._answer(lambda: QUICK[name](**args))
        if name == "open_link" and args.get("name") in LINKS:
            webbrowser.open(LINKS[args["name"]])
            return self._json({"ok": True})
        if name == "open_folder":
            os.startfile(settings.home())  # noqa: S606 - the user's own data folder
            return self._json({"ok": True})
        if name == "close":
            self._json({"ok": True})
            threading.Thread(target=self.app.http.shutdown, daemon=True).start()
            return None
        return self._no(404, "Unknown action")

    def _answer(self, fn) -> None:
        try:
            self._json(fn())
        except Exception as e:  # noqa: BLE001 - shown on the page
            self._no(409, explain(e))

    def _closed(self) -> None:
        self._send(403, b"<!doctype html><meta charset=utf-8><title>Setup</title>"
                        b"<p>This page has expired. Open <b>Setup and calibration</b> from the Start menu.</p>", TYPES[".html"])

    def _file(self, root: Path, rel: str, kinds: set[str]) -> None:
        p = (root / rel).resolve()
        if not p.is_relative_to(root.resolve()) or p.suffix not in kinds or not p.is_file():
            return self._no(404, "Not found")
        return self._send(200, p.read_bytes(), TYPES[p.suffix])
