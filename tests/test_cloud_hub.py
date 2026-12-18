import base64
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import cv2
import numpy as np
import pytest

from predatoralert.app import Engine
from predatoralert.cloud import CloudSync
from predatoralert.config import ConfigError, parse_config
from predatoralert.detector import Detection, MockDetector
from predatoralert.hub import CosmosStore, Hub, HubConfig, SqliteStore, ingest
from predatoralert.storage import Storage
from tests.test_engine import make_video

KEY = "k" * 24


def start_hub(tmp_path):
    cfg = HubConfig(keys={"moharli-1": KEY, "pench-2": "p" * 24}, password="pw", port=0)
    hub = Hub(cfg, store=SqliteStore(str(tmp_path / "hub.db")), host="127.0.0.1")
    hub.start()
    return hub


def get(hub, path, auth=True):
    req = urllib.request.Request(f"http://127.0.0.1:{hub.port}{path}")
    if auth:
        req.add_header("Authorization", "Basic " + base64.b64encode(b"admin:pw").decode())
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, r.read()


def cloud_cfg(port, site="moharli-1", key=KEY, **extra):
    return parse_config(
        {
            "cameras": [{"name": "Gate", "source": "x.mp4"}],
            "dashboard": {"enabled": False},
            "cloud": {"enabled": True, "url": f"http://127.0.0.1:{port}", "site_id": site, "api_key": key, **extra},
        }
    ).cloud


class Alert:
    timestamp = 1_766_000_000.0
    camera = "Gate"
    species = "leopard"
    confidence = 0.87


def test_sync_event_feedback_heartbeat_reach_hub(tmp_path):
    hub = start_hub(tmp_path)
    try:
        storage = Storage(tmp_path / "data")
        snap = tmp_path / "snap.jpg"
        cv2.imwrite(str(snap), np.full((720, 1280, 3), 90, np.uint8))
        sync = CloudSync(cloud_cfg(hub.port), storage)
        sync.queue_event(7, Alert(), snap)
        storage.db.execute(
            "INSERT INTO events (id, ts, camera, species, confidence, box) VALUES (7, 1, 'Gate', 'leopard', 0.87, '[]')"
        )
        storage.set_feedback(7, "false")
        assert sync.maybe_heartbeat("Moharli Resort", {"Gate": True, "Pool": False}, now=10_000.0)
        assert not sync.maybe_heartbeat("Moharli Resort", {"Gate": True}, now=10_010.0)  # not due yet
        assert sync.drain_once() == 3
        assert storage.pending_cloud() == []

        _, body = get(hub, "/api/events")
        ev = json.loads(body)["events"]
        assert len(ev) == 1 and ev[0]["species"] == "leopard" and ev[0]["feedback"] == "false" and ev[0]["has_snapshot"]
        status, jpg = get(hub, "/media/moharli-1/7.jpg")
        img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
        assert img.shape[1] == 640  # shrunk before upload
        sites = {s["site"]: s for s in json.loads(get(hub, "/api/sites")[1])["sites"]}
        assert sites["moharli-1"]["online"] and sites["moharli-1"]["site_name"] == "Moharli Resort"
        assert sites["moharli-1"]["cameras"] == {"Gate": True, "Pool": False}
        assert sites["moharli-1"]["events_24h"] == 0  # its only alert was marked false (and is old)
        assert not sites["pench-2"]["online"]  # key configured, never heard from
    finally:
        hub.stop()


def test_offline_hub_keeps_items_in_order(tmp_path):
    storage = Storage(tmp_path / "data")
    sync = CloudSync(cloud_cfg(9), storage)  # nothing listens on port 9
    sync.queue_event(1, Alert(), None)
    sync.queue_event(2, Alert(), None)
    assert sync.drain_once() == 0
    pending = storage.pending_cloud()
    assert [p["payload"]["event_id"] for p in pending] == [1, 2] and pending[0]["attempts"] == 1

    hub = start_hub(tmp_path)
    try:
        sync.cfg.url = f"http://127.0.0.1:{hub.port}"
        assert sync.drain_once() == 2
    finally:
        hub.stop()


def test_hub_rejects_bad_key_other_site_and_viewers_without_password(tmp_path):
    hub = start_hub(tmp_path)
    try:
        storage = Storage(tmp_path / "data")
        bad = CloudSync(cloud_cfg(hub.port, key="x" * 24), storage)
        bad.queue_event(1, Alert(), None)
        assert bad.drain_once() == 0
        # a valid key for pench-2 cannot write moharli-1
        req = urllib.request.Request(
            f"http://127.0.0.1:{hub.port}/api/ingest",
            data=json.dumps({"type": "heartbeat", "site_id": "moharli-1"}).encode(),
            headers={"Authorization": "Bearer " + "p" * 24, "Content-Type": "application/json"},
        )
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 403
        with pytest.raises(urllib.error.HTTPError) as e:
            get(hub, "/api/events", auth=False)
        assert e.value.code == 401
        assert get(hub, "/healthz", auth=False)[0] == 200
    finally:
        hub.stop()


def test_ingest_validation():
    class Null:
        def upsert_event(self, *a):
            pass

    with pytest.raises(ValueError):
        ingest(Null(), "s", {"type": "event", "site_id": "s", "event_id": "x"})
    with pytest.raises(ValueError):
        ingest(Null(), "s", {"type": "event", "site_id": "s", "event_id": 1, "ts": 1, "camera": "c",
                             "species": "tiger", "confidence": 0.9, "snapshot_jpeg_b64": base64.b64encode(b"GIF89").decode()})
    with pytest.raises(ValueError):
        ingest(Null(), "s", {"type": "nope", "site_id": "s"})


class FakeContainer:
    """Just enough of azure.cosmos ContainerProxy for CosmosStore."""

    class NotFound(Exception):
        status_code = 404

    def __init__(self):
        self.items = {}

    def upsert_item(self, item):
        self.items[(item["site_id"], item["id"])] = json.loads(json.dumps(item))

    def read_item(self, item, partition_key):
        try:
            return dict(self.items[(partition_key, item)])
        except KeyError:
            raise self.NotFound() from None

    def query_items(self, query, parameters=None, partition_key=None, enable_cross_partition_query=False):
        rows = [v for (site, _), v in self.items.items() if partition_key in (None, site)]
        if "c.kind = 'site'" in query:
            return [r for r in rows if r["kind"] == "site"]
        if "COUNT(1)" in query:
            since = parameters[0]["value"]
            return [sum(1 for r in rows if r["kind"] == "event" and r["ts"] >= since and r.get("feedback") != "false")]
        ev = sorted((r for r in rows if r["kind"] == "event"), key=lambda r: -r["ts"])
        return ev[: parameters[0]["value"]]


def test_cosmos_store_with_fake_container():
    store = CosmosStore("", "", "", container=FakeContainer())
    now = time.time()
    jpg = cv2.imencode(".jpg", np.zeros((10, 10, 3), np.uint8))[1].tobytes()
    store.upsert_event("a", {"event_id": 1, "ts": now, "camera": "Gate", "species": "tiger", "confidence": 0.9}, jpg)
    store.upsert_event("a", {"event_id": 2, "ts": now + 1, "camera": "Gate", "species": "leopard", "confidence": 0.8}, None)
    store.set_feedback("a", 2, "false")
    store.heartbeat("a", {"site_name": "A", "cameras": {"Gate": True}})
    assert [e["event_id"] for e in store.events(None, 10)] == [2, 1]
    assert store.events("a", 1)[0]["feedback"] == "false"
    assert store.snapshot("a", 1) == jpg and store.snapshot("a", 2) is None
    (site,) = store.sites()
    assert site["site"] == "a" and site["site_name"] == "A" and site["events_24h"] == 1


def test_cloud_config_validation():
    base = {"cameras": [{"name": "Gate", "source": "0"}], "dashboard": {"enabled": False}}
    with pytest.raises(ConfigError):
        parse_config({**base, "cloud": {"enabled": True, "url": "http://example.com", "site_id": "a", "api_key": "k"}})
    with pytest.raises(ConfigError):
        parse_config({**base, "cloud": {"enabled": True, "url": "https://example.com"}})
    assert not parse_config(base).cloud.enabled


def test_chat_ids_from_env_string(monkeypatch):
    monkeypatch.setenv("CHATS", "111, -1002")
    cfg = parse_config(
        {"cameras": [{"name": "Gate", "source": "0"}], "telegram": {"chat_ids": "${CHATS}"}, "dashboard": {"enabled": False}}
    )
    assert cfg.telegram.chat_ids == ["111", "-1002"]


def test_engine_queues_event_for_cloud(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    make_video(video)
    cfg = parse_config(
        {
            "process_fps": 5,
            "cameras": [{"name": "Gate", "source": str(video)}],
            "detector": {"backend": "mock"},
            "alarm": {"enabled": False},
            "storage": {"data_dir": str(tmp_path / "data"), "clip_seconds_before": 1, "clip_seconds_after": 1},
            "dashboard": {"enabled": False},
            "cloud": {"enabled": True, "url": "http://127.0.0.1:9", "site_id": "a", "api_key": KEY},
        }
    )
    engine = Engine(cfg, MockDetector([[]] * 2 + [[Detection("tiger", 0.9, (50, 150, 120, 200))]] * 10))
    engine.run(max_seconds=10)
    kinds = [p["payload"]["type"] for p in Storage(cfg.storage.data_dir).pending_cloud()]
    assert kinds.count("event") == 1 and "heartbeat" in kinds


@pytest.mark.skipif(not Path("/tmp/e2e/yolo11n.onnx").exists(), reason="needs an exported yolo11n.onnx")
def test_onnx_backend_finds_bear_in_demo_video():
    from predatoralert.config import DetectorConfig
    from predatoralert.detector import build_detector

    det = build_detector(
        DetectorConfig(backend="onnx", weights="/tmp/e2e/yolo11n.onnx", class_map={"bear": "sloth_bear", "person": "person"})
    )
    cap = cv2.VideoCapture("/tmp/e2e/bear.mp4")
    cap.set(cv2.CAP_PROP_POS_FRAMES, 100)  # the bear is in view here
    ok, frame = cap.read()
    assert ok
    found = {d.species for d in det.detect(frame)}
    assert "sloth_bear" in found
