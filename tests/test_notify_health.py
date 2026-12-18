import time

from predatoralert.app import HealthMonitor
from predatoralert.config import TelegramConfig, parse_config
from predatoralert.notify import Notifier, TelegramSender
from predatoralert.storage import Storage


class FakeResponse:
    def __init__(self, code=200):
        self.status_code = code
        self.text = "ok"


class FakeSession:
    def __init__(self, code=200):
        self.code = code
        self.calls = []

    def post(self, url, data=None, files=None, timeout=None):
        self.calls.append((url.rsplit("/", 1)[-1], data["chat_id"], files is not None))
        return FakeResponse(self.code)


def test_telegram_sends_photo_to_every_chat(tmp_path):
    photo = tmp_path / "p.jpg"
    photo.write_bytes(b"jpg")
    s = FakeSession()
    sender = TelegramSender(TelegramConfig(enabled=True, bot_token="T", chat_ids=["1", "2"]), session=s)
    assert sender.send("leopard", str(photo))
    assert s.calls == [("sendPhoto", "1", True), ("sendPhoto", "2", True)]


def test_telegram_failure_reported():
    sender = TelegramSender(TelegramConfig(enabled=True, bot_token="T", chat_ids=["1"]), session=FakeSession(401))
    assert not sender.send("x", None)


class FakeReader:
    def __init__(self, last):
        self.last_frame_time = last
        self.finished = False


def test_camera_offline_then_back_online(tmp_path):
    cfg = parse_config({"cameras": [{"name": "Gate", "source": "rtsp://x"}], "health": {"camera_offline_seconds": 60, "heartbeat_hour": -1}})
    storage = Storage(tmp_path)
    mon = HealthMonitor(cfg, Notifier(storage, None))
    now = time.time()
    reader = FakeReader(now - 300)
    mon.check({"Gate": reader}, now)
    mon.check({"Gate": reader}, now + 5)  # no duplicate message
    reader.last_frame_time = now + 10
    mon.check({"Gate": reader}, now + 11)
    texts = [m["text"] for m in storage.pending_messages()]
    assert len(texts) == 2 and "OFFLINE" in texts[0] and "back online" in texts[1]
