"""Optional upload of events, staff feedback and heartbeats to the central hub.

Everything goes through the `cloud_outbox` table first, so the resort box keeps
working with no internet and catches up later. The hub is
`python -m predatoralert.hub` (on Azure Container Apps, or any server).

What leaves the site: event time, camera name, species, confidence, the staff
feedback, camera online/offline state and, if `cloud.send_snapshots` is on, one
small JPEG per event. Video and clips never leave the site.
"""

from __future__ import annotations

import base64
import logging
import threading
import time
from pathlib import Path

import cv2
import requests

from predatoralert import __version__
from predatoralert.config import CloudConfig
from predatoralert.storage import Storage

log = logging.getLogger(__name__)


def small_jpeg(path: str | Path, max_width: int) -> bytes | None:
    img = cv2.imread(str(path))
    if img is None:
        return None
    h, w = img.shape[:2]
    if w > max_width:
        img = cv2.resize(img, (max_width, round(h * max_width / w)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 75])
    return buf.tobytes() if ok else None


class CloudSync(threading.Thread):
    def __init__(
        self,
        cfg: CloudConfig,
        storage: Storage,
        retry_seconds: float = 30.0,
        session: requests.Session | None = None,
    ):
        super().__init__(name="cloud-sync", daemon=True)
        self.cfg = cfg
        self.storage = storage
        self.retry_seconds = retry_seconds
        self.session = session or requests.Session()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self.last_heartbeat = 0.0
        storage.feedback_listeners.append(self.queue_feedback)

    # ---- queueing (called from the detection loop: never touches the network)
    def _queue(self, payload: dict, photo: Path | None = None) -> None:
        payload = {"site_id": self.cfg.site_id, "sent_by": f"predatoralert/{__version__}", **payload}
        self.storage.queue_cloud(payload, photo)
        self._wake.set()

    def queue_event(self, event_id: int, alert, snapshot: Path | None) -> None:
        self._queue(
            {
                "type": "event",
                "event_id": event_id,
                "ts": alert.timestamp,
                "camera": alert.camera,
                "species": alert.species,
                "confidence": round(float(alert.confidence), 4),
            },
            snapshot if self.cfg.send_snapshots else None,
        )

    def queue_feedback(self, event_id: int, feedback: str | None) -> None:
        self._queue({"type": "feedback", "event_id": event_id, "feedback": feedback, "ts": time.time()})

    def maybe_heartbeat(self, site_name: str, cameras: dict[str, bool], now: float | None = None) -> bool:
        now = now or time.time()
        if self.cfg.heartbeat_minutes <= 0 or now - self.last_heartbeat < self.cfg.heartbeat_minutes * 60:
            return False
        self.last_heartbeat = now
        self._queue({"type": "heartbeat", "ts": now, "site_name": site_name, "cameras": cameras})
        return True

    # ---- sending
    def send(self, payload: dict, photo: str | None) -> bool:
        body = dict(payload)
        if photo:
            jpg = small_jpeg(photo, self.cfg.snapshot_max_width)
            if jpg:
                body["snapshot_jpeg_b64"] = base64.b64encode(jpg).decode("ascii")
        try:
            r = self.session.post(
                f"{self.cfg.url}/api/ingest",
                json=body,
                headers={"Authorization": f"Bearer {self.cfg.api_key}"},
                timeout=30,  # a hub that scaled to zero takes a few seconds to wake
            )
        except requests.RequestException as exc:
            log.debug("Cloud upload failed: %s", exc)
            return False
        if r.status_code in (401, 403):
            log.error("Hub refused site '%s' (HTTP %s): check cloud.site_id and cloud.api_key.", self.cfg.site_id, r.status_code)
            return False
        if r.status_code == 400:
            log.error("Hub rejected an upload as invalid, dropping it: %s", r.text[:200])
            return True  # retrying will never work; do not block the queue
        if r.status_code >= 300:
            log.warning("Hub answered HTTP %s", r.status_code)
            return False
        return True

    def drain_once(self) -> int:
        sent = 0
        for item in self.storage.pending_cloud():
            if self.send(item["payload"], item["photo"]):
                self.storage.mark_cloud(item["id"], sent=True)
                sent += 1
            else:
                self.storage.mark_cloud(item["id"], sent=False)
                break  # probably offline or hub asleep: keep order, retry later
        return sent

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                self.drain_once()
            except Exception:  # never let the sync thread die
                log.exception("Cloud sync error")
            self._wake.wait(self.retry_seconds)
            self._wake.clear()
