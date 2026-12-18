import base64
import json
import time
import urllib.error
import urllib.request

import numpy as np
import pytest

from predatoralert.config import ConfigError, parse_config
from predatoralert.confirm import ConfirmedAlert
from predatoralert.dashboard import Dashboard
from predatoralert.detector import Detection
from predatoralert.storage import Storage


def cfg(tmp_path, **dash):
    return parse_config(
        {
            "site_name": "Test Resort",
            "cameras": [{"name": "Gate", "source": "rtsp://x"}, {"name": "Kitchen", "source": "rtsp://y"}],
            "storage": {"data_dir": str(tmp_path)},
            "dashboard": {"port": 0, **dash},
        }
    )


def add_event(storage, species="leopard", camera="Gate", ts=None):
    a = ConfirmedAlert(camera, species, 0.81, Detection(species, 0.81, (10, 10, 50, 50)), ts or time.time())
    event_id, _ = storage.save_event(a, np.zeros((120, 160, 3), np.uint8), None)
    return event_id


@pytest.fixture
def server(tmp_path):
    c = cfg(tmp_path)
    storage = Storage(tmp_path)
    dash = Dashboard(c, storage)
    url = dash.start()
    base = f"http://127.0.0.1:{dash.server.server_address[1]}"
    yield base, storage
    dash.stop()
    storage.close()


def get(url, headers=None):
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=5) as r:
        return r.status, r.headers.get("Content-Type"), r.read()


def post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def test_page_and_status_in_review_mode(server):
    base, storage = server
    add_event(storage, "tiger")
    status, ctype, body = get(base + "/")
    assert status == 200 and "text/html" in ctype and b"PredatorAlert" in body
    st = json.loads(get(base + "/api/status")[2])
    assert st["mode"] == "review" and st["site"] == "Test Resort"
    assert [c["name"] for c in st["cameras"]] == ["Gate", "Kitchen"]
    assert st["today"] == {"tiger": 1}


def test_events_filters_and_snapshot(server):
    base, storage = server
    a = add_event(storage, "leopard", "Gate")
    add_event(storage, "sloth_bear", "Kitchen")
    add_event(storage, "tiger", "Gate", ts=time.time() - 3 * 86400)
    data = json.loads(get(base + "/api/events")[2])
    assert data["total"] == 3 and "snapshot" not in data["items"][0]  # no file paths leak to the browser
    assert json.loads(get(base + "/api/events?camera=Kitchen")[2])["total"] == 1
    today = time.strftime("%Y-%m-%d")
    assert json.loads(get(base + f"/api/events?date={today}")[2])["total"] == 2
    status, ctype, jpg = get(base + f"/media/{a}/snapshot.jpg")
    assert status == 200 and ctype == "image/jpeg" and jpg[:2] == b"\xff\xd8"


def test_feedback_round_trip(server):
    base, storage = server
    a = add_event(storage)
    assert post(base + f"/api/events/{a}/feedback", {"feedback": "false"})["ok"]
    assert storage.get_event(a)["feedback"] == "false"
    assert json.loads(get(base + "/api/events?feedback=false")[2])["total"] == 1
    st = json.loads(get(base + "/api/status")[2])
    assert st["today"] == {} and st["today_feedback"] == {"false": 1}  # false alarms not counted as sightings
    post(base + f"/api/events/{a}/feedback", {"feedback": None})
    assert storage.get_event(a)["feedback"] is None


def test_bad_feedback_and_missing_event(server):
    base, storage = server
    a = add_event(storage)
    with pytest.raises(urllib.error.HTTPError) as e:
        post(base + f"/api/events/{a}/feedback", {"feedback": "maybe"})
    assert e.value.code == 400
    with pytest.raises(urllib.error.HTTPError) as e:
        get(base + "/media/999/snapshot.jpg")
    assert e.value.code == 404


def test_no_path_traversal(server):
    base, _ = server
    for path in ["/media/1/../../predatoralert.db", "/media/..%2f..%2fetc/passwd/x", "/../predatoralert.db"]:
        with pytest.raises(urllib.error.HTTPError):
            get(base + path)


def test_network_dashboard_requires_password(tmp_path):
    with pytest.raises(ConfigError):
        cfg(tmp_path, host="0.0.0.0")


def test_password_protects_everything(tmp_path):
    c = cfg(tmp_path, password="tiger123")
    storage = Storage(tmp_path)
    dash = Dashboard(c, storage)
    dash.start()
    base = f"http://127.0.0.1:{dash.server.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            get(base + "/api/status")
        assert e.value.code == 401
        bad = {"Authorization": "Basic " + base64.b64encode(b"admin:wrong").decode()}
        with pytest.raises(urllib.error.HTTPError):
            get(base + "/api/status", bad)
        good = {"Authorization": "Basic " + base64.b64encode(b"admin:tiger123").decode()}
        assert get(base + "/api/status", good)[0] == 200
    finally:
        dash.stop()
        storage.close()


def test_busy_port_moves_to_next(tmp_path):
    import socket

    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()
    busy = blocker.getsockname()[1]
    c = cfg(tmp_path, port=busy)
    storage = Storage(tmp_path)
    dash = Dashboard(c, storage)
    try:
        dash.start()
        assert dash.server.server_address[1] != busy
    finally:
        dash.stop()
        storage.close()
        blocker.close()
