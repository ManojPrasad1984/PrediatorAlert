"""Local web dashboard: live cameras, alerts with photos and clips, camera health,
and the guard's buttons (silence alarm, mark an alert real or false).

Built on the Python standard library only, so it adds nothing to install and
runs in the same process as the detector (it shows the very frames the model sees).

By default it listens on 127.0.0.1 (this PC only). To open it from phones on the
resort Wi-Fi set dashboard.host to 0.0.0.0; a password is then required.
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
import mimetypes
import sys
import threading
import time
from datetime import datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, unquote, urlparse

import cv2
import numpy as np

from predatoralert import __version__
from predatoralert.config import AppConfig
from predatoralert.storage import Storage

if TYPE_CHECKING:
    from predatoralert.app import Engine

log = logging.getLogger(__name__)

LIVE_WIDTH = 960
LIVE_FPS = 4


def _page() -> bytes:
    return resources.files("predatoralert").joinpath("web/index.html").read_bytes()


def _day_bounds(day: str) -> tuple[float, float]:
    start = datetime.strptime(day, "%Y-%m-%d")
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


def live_jpeg(image: np.ndarray, zone: list[tuple[float, float]] | None) -> bytes:
    h, w = image.shape[:2]
    if w > LIVE_WIDTH:
        image = cv2.resize(image, (LIVE_WIDTH, int(h * LIVE_WIDTH / w)))
        h, w = image.shape[:2]
    else:
        image = image.copy()
    if zone:
        pts = np.array([(int(x * w), int(y * h)) for x, y in zone], dtype=np.int32)
        overlay = image.copy()
        cv2.fillPoly(overlay, [pts], (255, 255, 0))
        image = cv2.addWeighted(overlay, 0.12, image, 0.88, 0)
        cv2.polylines(image, [pts], True, (255, 255, 0), 2)
    ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 75])
    return buf.tobytes() if ok else b""


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets two programs share one port silently, so the browser
    # can end up talking to the other program. Refuse a busy port there instead.
    allow_reuse_address = sys.platform != "win32"


class Dashboard:
    """Holds what the request handler needs. `engine` is None in --dashboard-only mode."""

    def __init__(self, cfg: AppConfig, storage: Storage, engine: Engine | None = None):
        self.cfg = cfg
        self.storage = storage
        self.engine = engine
        self.started = time.time()
        self.server: _Server | None = None
        self._thread: threading.Thread | None = None

    # ---- data for the API ---------------------------------------------------
    def status(self) -> dict:
        now = time.time()
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        cams = []
        configured = {c.name: c for c in self.cfg.cameras if c.enabled}
        for name, cam in configured.items():
            entry = {"name": name, "zone": cam.zone, "live": False, "connected": False, "last_frame_age": None}
            if self.engine and name in self.engine.readers:
                r = self.engine.readers[name]
                entry["live"] = True
                entry["connected"] = bool(r.connected)
                entry["finished"] = bool(r.finished)
                entry["last_frame_age"] = round(now - r.last_frame_time, 1) if r.last_frame_time else None
                entry["offline"] = name in self.engine.health.offline
                entry["showing"] = getattr(r, "current_file", None)
            cams.append(entry)
        e = self.engine
        return {
            "site": self.cfg.site_name,
            "version": __version__,
            "mode": "live" if e else "review",
            "uptime_seconds": int(now - (e.started_at if e and e.started_at else self.started)),
            "cameras": cams,
            "alarm": {"active": bool(e and e.alarm.active), "seconds_left": max(0, int(e.alarm._until - now)) if e else 0},
            "alert_species": self.cfg.confirm.alert_species,
            "today": self.storage.species_counts(midnight),
            "today_feedback": self.storage.feedback_counts(midnight),
            "performance": {
                "frames": e.frames_processed if e else 0,
                "ms_per_frame": round(1000 * e.detect_seconds / e.frames_processed) if e and e.frames_processed else None,
                "process_fps": self.cfg.process_fps,
            },
            "telegram": bool(self.cfg.telegram.enabled and self.cfg.telegram.bot_token),
            "server_time": now,
        }

    def events(self, q: dict[str, str]) -> dict:
        limit = min(max(int(q.get("limit", 24)), 1), 200)
        offset = max(int(q.get("offset", 0)), 0)
        since = until = None
        if q.get("date"):
            since, until = _day_bounds(q["date"])
        items, total = self.storage.query_events(
            limit=limit,
            offset=offset,
            species=q.get("species") or None,
            camera=q.get("camera") or None,
            since=since,
            until=until,
            feedback=q.get("feedback") or None,
        )
        for it in items:
            it["has_clip"] = bool(it.pop("clip", None))
            it["has_snapshot"] = bool(it.pop("snapshot", None))
        return {"items": items, "total": total, "cameras": self.storage.cameras_with_events()}

    def frame(self, camera: str) -> bytes | None:
        if not self.engine or camera not in self.engine.readers:
            return None
        f = self.engine.readers[camera].latest()
        if f is None:
            return None
        cam = next((c for c in self.cfg.cameras if c.name == camera), None)
        return live_jpeg(f.image, cam.zone if cam else None)

    # ---- server -------------------------------------------------------------
    def start(self) -> str:
        handler = type("Handler", (_Handler,), {"dash": self})
        port = self.cfg.dashboard.port
        tries = 1 if port == 0 else 10
        for attempt in range(tries):  # another program may already use the port: try the next ones
            try:
                self.server = _Server((self.cfg.dashboard.host, port + attempt), handler)
                break
            except OSError:
                if attempt == tries - 1:
                    raise
                log.warning("Port %s is busy, trying %s", port + attempt, port + attempt + 1)
        self._thread = threading.Thread(target=self.server.serve_forever, name="dashboard", daemon=True)
        self._thread.start()
        host = self.cfg.dashboard.host
        url = f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{self.server.server_address[1]}/"
        log.info("Dashboard: %s", url)
        return url

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()


class _Handler(BaseHTTPRequestHandler):
    dash: Dashboard
    server_version = "PredatorAlert"

    def log_message(self, fmt, *args) -> None:  # keep the console for alerts
        log.debug("dashboard %s - " + fmt, self.client_address[0], *args)

    # ---- helpers ------------------------------------------------------------
    def _authorised(self) -> bool:
        pw = self.dash.cfg.dashboard.password
        if not pw:
            return True
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            try:
                user, _, given = base64.b64decode(header[6:]).decode().partition(":")
            except Exception:
                return False
            return hmac.compare_digest(user, self.dash.cfg.dashboard.username) and hmac.compare_digest(given, pw)
        return False

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, code: int = 200) -> None:
        self._send(code, json.dumps(data).encode(), "application/json")

    def _error(self, code: int, msg: str) -> None:
        self._json({"error": msg}, code)

    def _file(self, path: str | None) -> None:
        if not path or not Path(path).is_file():
            return self._error(404, "file not found")
        p = Path(path)
        size = p.stat().st_size
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):  # browsers seek video with range requests
            start_s, _, end_s = rng[6:].partition("-")
            start = int(start_s or 0)
            end = min(int(end_s) if end_s else size - 1, size - 1)
            with open(p, "rb") as fh:
                fh.seek(start)
                body = fh.read(end - start + 1)
            return self._send(
                206, body, ctype, {"Content-Range": f"bytes {start}-{end}/{size}", "Accept-Ranges": "bytes"}
            )
        self._send(200, p.read_bytes(), ctype, {"Accept-Ranges": "bytes"})

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        return json.loads(self.rfile.read(min(n, 10_000)) or b"{}")

    # ---- routes -------------------------------------------------------------
    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        if not self._authorised():
            return self._send(401, b"Login required", "text/plain", {"WWW-Authenticate": 'Basic realm="PredatorAlert"'})
        url = urlparse(self.path)
        parts = [unquote(p) for p in url.path.strip("/").split("/") if p]
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if not parts:
                return self._send(200, _page(), "text/html; charset=utf-8")
            if parts == ["api", "status"]:
                return self._json(self.dash.status())
            if parts == ["api", "events"]:
                return self._json(self.dash.events(q))
            if len(parts) == 3 and parts[0] == "media":
                event = self.dash.storage.get_event(int(parts[1]))
                if not event:
                    return self._error(404, "no such event")
                if parts[2] == "snapshot.jpg":
                    return self._file(event["snapshot"])
                if parts[2] == "clip.mp4":
                    return self._file(event["clip"])
                return self._error(404, "unknown media")
            if len(parts) == 2 and parts[0] == "frame":
                jpg = self.dash.frame(parts[1])
                return self._send(200, jpg, "image/jpeg") if jpg else self._error(404, "no frame yet")
            if len(parts) == 2 and parts[0] == "stream":
                return self._mjpeg(parts[1])
        except (ValueError, KeyError) as exc:
            return self._error(400, str(exc))
        self._error(404, "not found")

    def do_POST(self) -> None:
        if not self._authorised():
            return self._send(401, b"Login required", "text/plain", {"WWW-Authenticate": 'Basic realm="PredatorAlert"'})
        parts = [p for p in urlparse(self.path).path.strip("/").split("/") if p]
        engine = self.dash.engine
        try:
            if len(parts) == 4 and parts[:2] == ["api", "events"] and parts[3] == "feedback":
                fb = self._body().get("feedback")
                event_id = int(parts[2])
                if not self.dash.storage.get_event(event_id):
                    return self._error(404, "no such event")
                self.dash.storage.set_feedback(event_id, fb)
                return self._json({"ok": True, "feedback": fb})
            if parts == ["api", "alarm", "silence"]:
                if engine:
                    engine.alarm.silence()
                return self._json({"ok": True})
            if parts == ["api", "alarm", "test"]:
                if not engine:
                    return self._error(409, "detector not running (review mode)")
                engine.alarm.trigger("test from dashboard")
                return self._json({"ok": True})
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, str(exc))
        self._error(404, "not found")

    def _mjpeg(self, camera: str) -> None:
        if not self.dash.engine or camera not in self.dash.engine.readers:
            return self._error(404, "no live camera")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        last_index = None
        reader = self.dash.engine.readers[camera]
        try:
            while not self.dash.engine._stop.is_set():
                f = reader.latest()
                if f is not None and f.index != last_index:
                    last_index = f.index
                    jpg = self.dash.frame(camera)
                    if jpg:
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ")
                        self.wfile.write(str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                        self.wfile.flush()
                time.sleep(1.0 / LIVE_FPS)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # browser tab closed
