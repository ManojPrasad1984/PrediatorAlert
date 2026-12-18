"""Event log (SQLite), snapshots and clips on local disk, and the alert outbox.

The outbox holds phone messages that could not be sent yet (no internet).
They are kept on disk so a power cut does not lose them.
"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from predatoralert.confirm import ConfirmedAlert

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    camera TEXT NOT NULL,
    species TEXT NOT NULL,
    confidence REAL NOT NULL,
    box TEXT NOT NULL,
    snapshot TEXT,
    clip TEXT,
    feedback TEXT            -- 'real' / 'false' from the guard, for retraining
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created REAL NOT NULL,
    kind TEXT NOT NULL,      -- 'alert' / 'health'
    text TEXT NOT NULL,
    photo TEXT,              -- path or NULL
    attempts INTEGER NOT NULL DEFAULT 0,
    sent REAL
);
CREATE TABLE IF NOT EXISTS cloud_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created REAL NOT NULL,
    payload TEXT NOT NULL,   -- JSON for the hub
    photo TEXT,              -- snapshot path or NULL
    attempts INTEGER NOT NULL DEFAULT 0,
    sent REAL
);
"""


SPECIES_COLOURS = {"tiger": (0, 140, 255), "leopard": (0, 215, 255), "sloth_bear": (60, 60, 230)}


def annotate(image: np.ndarray, alert: ConfirmedAlert, zone: list[tuple[float, float]] | None) -> np.ndarray:
    out = image.copy()
    h, w = out.shape[:2]
    if zone:
        pts = np.array([(int(x * w), int(y * h)) for x, y in zone], dtype=np.int32)
        cv2.polylines(out, [pts], True, (255, 255, 0), 2)
    x1, y1, x2, y2 = (int(v) for v in alert.detection.box)
    colour = SPECIES_COLOURS.get(alert.species, (0, 0, 255))
    cv2.rectangle(out, (x1, y1), (x2, y2), colour, 3)
    label = f"{alert.species.replace('_', ' ').upper()} {alert.confidence:.0%}"
    cv2.putText(out, label, (x1, max(30, y1 - 10)), cv2.FONT_HERSHEY_SIMPLEX, 1.0, colour, 2)
    stamp = f"{alert.camera}  {datetime.fromtimestamp(alert.timestamp):%Y-%m-%d %H:%M:%S}"
    cv2.putText(out, stamp, (10, h - 15), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
    return out


def write_clip(frames: list[tuple[float, bytes]], path: Path, fps: float = 8.0) -> Path | None:
    if not frames:
        return None
    first = cv2.imdecode(np.frombuffer(frames[0][1], np.uint8), cv2.IMREAD_COLOR)
    h, w = first.shape[:2]
    # H.264 ("avc1") plays in every browser; fall back to mp4v where OpenCV lacks it.
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"avc1"), fps, (w, h))
    if not writer.isOpened():
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    try:
        for _, jpg in frames:
            img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
            if img is not None and img.shape[:2] == (h, w):
                writer.write(img)
    finally:
        writer.release()
    return path


class Storage:
    def __init__(self, data_dir: str | Path):
        self.root = Path(data_dir)
        self.events_dir = self.root / "events"
        self.events_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.db = sqlite3.connect(str(self.root / "predatoralert.db"), check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.db.commit()
        self.feedback_listeners: list = []  # called as fn(event_id, feedback) after a change

    # ---- events ---------------------------------------------------------
    def _day_dir(self, ts: float) -> Path:
        d = self.events_dir / datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def save_event(self, alert: ConfirmedAlert, image: np.ndarray, zone) -> tuple[int, Path]:
        stem = f"{datetime.fromtimestamp(alert.timestamp):%H%M%S}_{alert.camera}_{alert.species}".replace(" ", "-")
        snapshot = self._day_dir(alert.timestamp) / f"{stem}.jpg"
        cv2.imwrite(str(snapshot), annotate(image, alert, zone))
        with self._lock:
            cur = self.db.execute(
                "INSERT INTO events (ts, camera, species, confidence, box, snapshot) VALUES (?,?,?,?,?,?)",
                (
                    alert.timestamp,
                    alert.camera,
                    alert.species,
                    alert.confidence,
                    json.dumps(alert.detection.box),
                    str(snapshot),
                ),
            )
            self.db.commit()
            return int(cur.lastrowid), snapshot

    def attach_clip(self, event_id: int, frames: list[tuple[float, bytes]], ts: float, stem: str) -> Path | None:
        path = write_clip(frames, self._day_dir(ts) / f"{stem}.mp4")
        if path:
            with self._lock:
                self.db.execute("UPDATE events SET clip=? WHERE id=?", (str(path), event_id))
                self.db.commit()
        return path

    def set_feedback(self, event_id: int, feedback: str | None) -> None:
        if feedback not in ("real", "false", None):
            raise ValueError("feedback must be 'real', 'false' or None")
        with self._lock:
            self.db.execute("UPDATE events SET feedback=? WHERE id=?", (feedback, event_id))
            self.db.commit()
        for fn in self.feedback_listeners:
            fn(event_id, feedback)

    def recent_events(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self.db.execute(
                "SELECT id, ts, camera, species, confidence, snapshot, clip, feedback FROM events "
                "ORDER BY ts DESC LIMIT ?",
                (limit,),
            ).fetchall()
        keys = ["id", "ts", "camera", "species", "confidence", "snapshot", "clip", "feedback"]
        return [dict(zip(keys, r)) for r in rows]

    EVENT_KEYS = ("id", "ts", "camera", "species", "confidence", "snapshot", "clip", "feedback")

    def query_events(
        self,
        limit: int = 50,
        offset: int = 0,
        species: str | None = None,
        camera: str | None = None,
        since: float | None = None,
        until: float | None = None,
        feedback: str | None = None,
    ) -> tuple[list[dict], int]:
        """Events newest first with optional filters. Returns (page, total matching)."""
        where, args = [], []
        if species:
            where.append("species = ?")
            args.append(species)
        if camera:
            where.append("camera = ?")
            args.append(camera)
        if since is not None:
            where.append("ts >= ?")
            args.append(since)
        if until is not None:
            where.append("ts < ?")
            args.append(until)
        if feedback == "none":
            where.append("feedback IS NULL")
        elif feedback:
            where.append("feedback = ?")
            args.append(feedback)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        with self._lock:
            total = self.db.execute(f"SELECT COUNT(*) FROM events{clause}", args).fetchone()[0]
            rows = self.db.execute(
                f"SELECT {', '.join(self.EVENT_KEYS)} FROM events{clause} ORDER BY ts DESC LIMIT ? OFFSET ?",
                [*args, limit, offset],
            ).fetchall()
        return [dict(zip(self.EVENT_KEYS, r)) for r in rows], int(total)

    def get_event(self, event_id: int) -> dict | None:
        with self._lock:
            row = self.db.execute(
                f"SELECT {', '.join(self.EVENT_KEYS)} FROM events WHERE id = ?", (event_id,)
            ).fetchone()
        return dict(zip(self.EVENT_KEYS, row)) if row else None

    def species_counts(self, since: float) -> dict[str, int]:
        with self._lock:
            rows = self.db.execute(
                "SELECT species, COUNT(*) FROM events WHERE ts >= ? AND (feedback IS NULL OR feedback != 'false') "
                "GROUP BY species",
                (since,),
            ).fetchall()
        return {s: int(n) for s, n in rows}

    def feedback_counts(self, since: float) -> dict[str, int]:
        with self._lock:
            rows = self.db.execute(
                "SELECT COALESCE(feedback, 'unchecked'), COUNT(*) FROM events WHERE ts >= ? GROUP BY 1", (since,)
            ).fetchall()
        return {s: int(n) for s, n in rows}

    def cameras_with_events(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self.db.execute("SELECT DISTINCT camera FROM events ORDER BY camera").fetchall()]

    def purge_older_than(self, days: int) -> int:
        """Delete event folders and rows older than `days`. Returns folders removed."""
        cutoff = time.time() - days * 86400
        removed = 0
        for d in self.events_dir.iterdir():
            try:
                day = datetime.strptime(d.name, "%Y-%m-%d").timestamp()
            except ValueError:
                continue
            if day + 86400 < cutoff:
                shutil.rmtree(d, ignore_errors=True)
                removed += 1
        with self._lock:
            self.db.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            self.db.execute("DELETE FROM outbox WHERE sent IS NOT NULL AND sent < ?", (cutoff,))
            self.db.execute("DELETE FROM cloud_outbox WHERE sent IS NOT NULL AND sent < ?", (cutoff,))
            self.db.commit()
        return removed

    # ---- outbox ---------------------------------------------------------
    def queue_message(self, kind: str, text: str, photo: Path | None = None) -> int:
        with self._lock:
            cur = self.db.execute(
                "INSERT INTO outbox (created, kind, text, photo) VALUES (?,?,?,?)",
                (time.time(), kind, text, str(photo) if photo else None),
            )
            self.db.commit()
            return int(cur.lastrowid)

    def pending_messages(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self.db.execute(
                "SELECT id, kind, text, photo, attempts FROM outbox WHERE sent IS NULL ORDER BY id LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(zip(["id", "kind", "text", "photo", "attempts"], r)) for r in rows]

    def mark_sent(self, msg_id: int) -> None:
        with self._lock:
            self.db.execute("UPDATE outbox SET sent=? WHERE id=?", (time.time(), msg_id))
            self.db.commit()

    def mark_failed(self, msg_id: int) -> None:
        with self._lock:
            self.db.execute("UPDATE outbox SET attempts = attempts + 1 WHERE id=?", (msg_id,))
            self.db.commit()

    # ---- cloud outbox ---------------------------------------------------
    def queue_cloud(self, payload: dict, photo: Path | None = None) -> int:
        with self._lock:
            cur = self.db.execute(
                "INSERT INTO cloud_outbox (created, payload, photo) VALUES (?,?,?)",
                (time.time(), json.dumps(payload), str(photo) if photo else None),
            )
            self.db.commit()
            return int(cur.lastrowid)

    def pending_cloud(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self.db.execute(
                "SELECT id, payload, photo, attempts FROM cloud_outbox WHERE sent IS NULL ORDER BY id LIMIT ?",
                (limit,),
            ).fetchall()
        return [{"id": r[0], "payload": json.loads(r[1]), "photo": r[2], "attempts": r[3]} for r in rows]

    def mark_cloud(self, item_id: int, sent: bool) -> None:
        with self._lock:
            if sent:
                self.db.execute("UPDATE cloud_outbox SET sent=? WHERE id=?", (time.time(), item_id))
            else:
                self.db.execute("UPDATE cloud_outbox SET attempts = attempts + 1 WHERE id=?", (item_id,))
            self.db.commit()

    def close(self) -> None:
        with self._lock:
            self.db.close()
