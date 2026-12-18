"""End-to-end with a scripted detector and a real video file (no model needed)."""

import time

import cv2
import numpy as np

from predatoralert.app import Engine, alert_text
from predatoralert.config import parse_config
from predatoralert.detector import Detection, MockDetector
from predatoralert.notify import Notifier
from predatoralert.storage import Storage


def make_video(path, seconds=4, fps=15):
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (320, 240))
    for i in range(seconds * fps):
        img = np.full((240, 320, 3), 40, np.uint8)
        cv2.circle(img, (20 + i * 3, 180), 15, (0, 140, 255), -1)
        w.write(img)
    w.release()


def config(tmp_path, video):
    return parse_config(
        {
            "site_name": "Test",
            "process_fps": 5,
            "cameras": [{"name": "Gate", "source": str(video)}],
            "detector": {"backend": "mock"},
            "alarm": {"enabled": True, "duration_seconds": 1},
            "storage": {"data_dir": str(tmp_path / "data"), "clip_seconds_before": 1, "clip_seconds_after": 1},
            "dashboard": {"enabled": False},
        }
    )


def test_engine_raises_one_alert_with_snapshot_and_clip(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    make_video(video)
    cfg = config(tmp_path, video)
    leopard = [Detection("leopard", 0.9, (50, 150, 120, 200))]
    detector = MockDetector([[]] * 3 + [leopard] * 12)
    engine = Engine(cfg, detector)
    monkeypatch.setattr(engine.alarm, "_play_once", lambda: time.sleep(0.1))
    engine.run(max_seconds=15)

    assert len(engine.alerts) == 1
    assert engine.alarm.trigger_count == 1
    storage = Storage(cfg.storage.data_dir)
    events = storage.recent_events()
    assert len(events) == 1 and events[0]["species"] == "leopard"
    assert events[0]["snapshot"] and cv2.imread(events[0]["snapshot"]) is not None
    assert events[0]["clip"] and cv2.VideoCapture(events[0]["clip"]).isOpened()
    # start-up message + the alert are queued (Telegram not configured, so unsent)
    kinds = [m["kind"] for m in storage.pending_messages()]
    assert kinds.count("alert") == 1


class FlakySender:
    def __init__(self):
        self.online = False
        self.sent = []

    def send(self, text, photo):
        if self.online:
            self.sent.append(text)
        return self.online


def test_outbox_survives_offline_then_sends_in_order(tmp_path):
    storage = Storage(tmp_path)
    sender = FlakySender()
    n = Notifier(storage, sender)
    n.queue("alert", "first")
    n.queue("alert", "second")
    assert n.drain_once() == 0
    sender.online = True
    assert n.drain_once() == 2
    assert sender.sent == ["first", "second"]
    assert storage.pending_messages() == []


def test_alert_text_names_species_and_camera():
    from predatoralert.confirm import ConfirmedAlert

    a = ConfirmedAlert("Kitchen", "sloth_bear", 0.82, Detection("sloth_bear", 0.82, (0, 0, 1, 1)), time.time())
    text = alert_text("Moharli Resort", a)
    assert "SLOTH BEAR" in text and "Kitchen" in text and "82%" in text
