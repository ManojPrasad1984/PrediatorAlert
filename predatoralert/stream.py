"""Camera readers: one thread per camera, always holding the newest frame.

RTSP cameras drop. The reader reconnects with a growing back-off and records
when it last got a frame, so the health monitor can raise "camera offline".
It also keeps a short buffer of recent frames (JPEG-compressed, downscaled)
so an alert can be saved with the seconds *before* the animal was confirmed.
"""

from __future__ import annotations

import collections
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)

# Prefer TCP for RTSP: UDP drops packets on busy Wi-Fi and gives grey smeared frames.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")


@dataclass
class Frame:
    image: np.ndarray
    timestamp: float
    index: int


def open_capture(source: str) -> cv2.VideoCapture:
    if source.isdigit():
        return cv2.VideoCapture(int(source))
    return cv2.VideoCapture(source, cv2.CAP_FFMPEG)


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def is_file_source(source: str) -> bool:
    return not source.isdigit() and "://" not in source


def image_files(source: str) -> list[Path] | None:
    """If the source is an image or a folder of images, return them in order; else None."""
    p = Path(source)
    if p.is_dir():
        return sorted(f for f in p.iterdir() if f.suffix.lower() in IMAGE_EXTS)
    if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
        return [p]
    return None


class ClipBuffer:
    """Rolling buffer of recent frames, stored as JPEG bytes to save memory."""

    def __init__(self, seconds: float, fps: float = 8.0, max_width: int = 960):
        self.fps = fps
        self.max_width = max_width
        self._frames: collections.deque[tuple[float, bytes]] = collections.deque(maxlen=max(1, int(seconds * fps)))
        self._last_added = 0.0
        self._lock = threading.Lock()

    def maybe_add(self, image: np.ndarray, ts: float) -> None:
        if ts - self._last_added < 1.0 / self.fps:
            return
        self._last_added = ts
        h, w = image.shape[:2]
        if w > self.max_width:
            image = cv2.resize(image, (self.max_width, int(h * self.max_width / w)))
        ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if ok:
            with self._lock:
                self._frames.append((ts, buf.tobytes()))

    def snapshot(self, since: float | None = None) -> list[tuple[float, bytes]]:
        with self._lock:
            return [f for f in self._frames if since is None or f[0] >= since]


class CameraReader(threading.Thread):
    """Reads a camera in the background. Call latest() to get the newest frame."""

    def __init__(
        self,
        name: str,
        source: str,
        clip_seconds: float = 20.0,
        loop_files: bool = False,
        image_seconds: float = 4.0,
    ):
        super().__init__(name=f"cam-{name}", daemon=True)
        self.cam_name = name
        self.source = source
        self.loop_files = loop_files
        self.clip_buffer = ClipBuffer(clip_seconds)
        self._latest: Frame | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.last_frame_time = 0.0
        self.connected = False
        self.finished = False  # a video file reached its end
        self._index = 0
        self.image_seconds = image_seconds
        self.current_file: str | None = None  # image being shown, for image-folder sources

    def latest(self) -> Frame | None:
        with self._lock:
            return self._latest

    def stop(self) -> None:
        self._stop.set()

    def _publish(self, image: np.ndarray) -> None:
        now = time.time()
        self._index += 1
        with self._lock:
            self._latest = Frame(image=image, timestamp=now, index=self._index)
        self.last_frame_time = now
        self.clip_buffer.maybe_add(image, now)

    def _run_images(self, files: list[Path]) -> None:
        """Show each image for image_seconds as if a camera were pointing at it."""
        if not files:
            log.error("Camera %s: no images found in %s", self.cam_name, self.source)
            self.finished = True
            return
        self.connected = True
        fps = 5.0
        while not self._stop.is_set():
            for f in files:
                image = cv2.imread(str(f))
                if image is None:
                    log.warning("Camera %s: cannot read %s", self.cam_name, f)
                    continue
                self.current_file = f.name
                log.info("Camera %s: showing %s", self.cam_name, f.name)
                end = time.time() + self.image_seconds
                while time.time() < end and not self._stop.is_set():
                    self._publish(image)
                    time.sleep(1.0 / fps)
                if self._stop.is_set():
                    break
            if not self.loop_files:
                break
        self.connected = False
        self.finished = True

    def run(self) -> None:
        files = image_files(self.source)
        if files is not None:
            return self._run_images(files)
        backoff = 1.0
        file_mode = is_file_source(self.source)
        while not self._stop.is_set():
            cap = open_capture(self.source)
            if not cap.isOpened():
                self.connected = False
                if file_mode:
                    log.error("Camera %s: cannot open file %s", self.cam_name, self.source)
                    self.finished = True
                    return
                log.warning("Camera %s: cannot connect, retrying in %.0fs", self.cam_name, backoff)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 60)
                continue
            log.info("Camera %s: connected", self.cam_name)
            self.connected = True
            backoff = 1.0
            file_fps = (cap.get(cv2.CAP_PROP_FPS) or 25.0) if file_mode else 0.0
            failures = 0
            while not self._stop.is_set():
                t0 = time.monotonic()
                ok, image = cap.read()
                if not ok or image is None:
                    failures += 1
                    if file_mode or failures > 25:
                        break
                    time.sleep(0.05)
                    continue
                failures = 0
                self._publish(image)
                if file_mode:  # play files at their real speed so timing behaves like a camera
                    delay = 1.0 / file_fps - (time.monotonic() - t0)
                    if delay > 0:
                        time.sleep(delay)
            cap.release()
            self.connected = False
            if file_mode:
                if self.loop_files and not self._stop.is_set():
                    continue
                log.info("Camera %s: end of file", self.cam_name)
                self.finished = True
                return
            log.warning("Camera %s: stream lost, reconnecting", self.cam_name)
