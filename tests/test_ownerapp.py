import base64
import json
import time

import pytest
from fastapi.testclient import TestClient

from ownerapp import push
from ownerapp.channels import DryChannel
from ownerapp.service import Service, in_hours
from ownerapp.settings import Settings
from ownerapp.store import CosmosStore, SqliteStore
from ownerapp.web import create_app

JPEG = b"\xff\xd8\xff\xe0" + b"x" * 500
H = {"X-WatchDog": "1"}


class FakeCosmos:
    """The few container calls that CosmosStore makes."""

    class Err(Exception):
        def __init__(self, code):
            self.status_code = code

    def __init__(self):
        self.d = {}

    def read_item(self, id, partition_key):
        if (partition_key, id) not in self.d:
            raise self.Err(404)
        return {**self.d[(partition_key, id)], "_etag": "x"}

    def upsert_item(self, item):
        assert len(json.dumps(item)) < 2_000_000
        self.d[(item["pk"], item["id"])] = json.loads(json.dumps(item))

    def create_item(self, item):
        if (item["pk"], item["id"]) in self.d:
            raise self.Err(409)
        self.upsert_item(item)

    def delete_item(self, id, partition_key):
        if self.d.pop((partition_key, id), None) is None:
            raise self.Err(404)

    def query_items(self, q, partition_key, parameters=()):
        p = {x["name"]: x["value"] for x in parameters}
        rows = [v for (pk, _), v in self.d.items() if pk == partition_key]
        if p:
            rows = [r for r in rows if r.get("kind") == p["@k"] and p["@s"] <= r["ts"] < p["@b"]]
            rows = sorted(rows, key=lambda r: -r["ts"])[: p["@n"]]
        return iter(rows)


class Inline:
    """Runs the sending jobs at once, so tests see the result."""

    def submit(self, fn, *a):
        fn(*a)


@pytest.fixture(params=["sqlite", "cosmos"])
def svc(request):
    store = SqliteStore(":memory:") if request.param == "sqlite" else CosmosStore("", "", "", "", client=FakeCosmos())
    s = Service(Settings(public_url="http://test"), store)
    s.pool = Inline()
    return s


@pytest.fixture
def owner(svc):
    c = TestClient(create_app(service=svc, worker=False), headers=H)
    r = c.post("/api/signup", json={"email": "A@b.in", "password": "long enough", "name": "Asha"})
    assert r.status_code == 200, r.text
    c.recovery = r.json()["recovery"]
    c.site = c.post("/api/sites", json={"name": "Moharli"}).json()["id"]
    return c


def link(owner):
    code = owner.post(f"/api/sites/{owner.site}/link-code").json()["code"]
    phone = TestClient(owner.app)
    r = phone.post("/v1/link", json={"code": code, "device_name": "realme"})
    assert r.status_code == 200
    assert phone.post("/v1/link", json={"code": code}).status_code == 404  # one use
    phone.headers["Authorization"] = "Bearer " + r.json()["key"]
    return phone


def beat(phone, *names, **kw):
    r = phone.post("/v1/heartbeat", json={"cameras_total": len(names), "cameras": [{"id": n, "name": f"Camera {n}"} for n in names], **kw})
    assert r.status_code == 200, r.text
    return r.json()


def detect(phone, camera="c1", species="leopard", uid=None, age=0, photos=1, **kw):
    now = time.time()
    report = {"uid": uid or f"uid-{time.perf_counter_ns()}", "kind": "detection", "ts": now - age, "sent_at": now, "camera": f"Camera {camera}", "camera_id": camera, "species": species, "confidence": 0.8, **kw}
    r = phone.post("/v1/reports", data={"report": json.dumps(report)}, files=[("photos", ("p.jpg", JPEG, "image/jpeg"))] * photos)
    assert r.status_code == 200, r.text
    return r.json()


def contact(owner, name="Ravi", step=1, channels=("call", "sms"), phone="98765 43210"):
    r = owner.post(f"/api/sites/{owner.site}/contacts", json={"name": name, "phone": phone, "step": step, "channels": list(channels)})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def state(owner):
    return owner.get("/api/state").json()


def test_accounts(owner, svc):
    app = owner.app
    other = TestClient(app, headers=H)
    assert other.get("/api/state").status_code == 401
    assert other.post("/api/signup", json={"email": "a@B.in", "password": "long enough", "name": "X"}).status_code == 422
    assert other.post("/api/login", json={"email": "a@b.in", "password": "wrong"}).status_code == 401
    assert other.post("/api/login", json={"email": "a@b.in", "password": "long enough"}).status_code == 200
    assert TestClient(app, cookies=other.cookies).post("/api/logout").status_code == 403  # no header: another website
    assert other.post("/api/reset", json={"email": "a@b.in", "recovery": "nope", "password": "a new password"}).status_code == 401
    r = other.post("/api/reset", json={"email": "a@b.in", "recovery": owner.recovery.lower(), "password": "a new password"})
    assert r.status_code == 200 and r.json()["recovery"] != owner.recovery
    assert owner.get("/api/state").status_code == 401  # signed out everywhere
    for _ in range(5):
        other.post("/api/login", json={"email": "a@b.in", "password": "wrong"})
    assert other.post("/api/login", json={"email": "a@b.in", "password": "a new password"}).status_code == 401  # locked


def test_accounts_are_separate(owner, svc):
    phone = link(owner)
    beat(phone, "c1")
    alert = detect(phone)["id"]
    cam = state(owner)["sites"][0]["cameras"][0]["id"]
    who = contact(owner)
    b = TestClient(owner.app, headers=H)
    b.post("/api/signup", json={"email": "b@b.in", "password": "long enough", "name": "B"})
    s = f"/api/sites/{owner.site}"
    for method, path, body in [
        ("PATCH", s, {"name": "x"}), ("DELETE", s, None), ("POST", s + "/link-code", None), ("POST", s + "/test-alert", None),
        ("PATCH", f"{s}/cameras/{cam}", {"active": False}), ("GET", f"{s}/cameras/{cam}/photo", None), ("DELETE", f"{s}/contacts/{who}", None),
        ("GET", f"/api/alerts/{alert}", None), ("GET", f"/api/alerts/{alert}/photo/0", None), ("POST", f"/api/alerts/{alert}", {"answer": "false"}),
        ("GET", "/api/alerts/account", None),
    ]:
        assert b.request(method, path, json=body).status_code == 404, path
    assert state(b)["alerts"] == [] and state(owner)["alerts"][0]["status"] == "open"


def test_invitation_code():
    s = Service(Settings(signup_code="tadoba"), SqliteStore(":memory:"))
    c = TestClient(create_app(service=s, worker=False), headers=H)
    body = {"email": "a@b.in", "password": "long enough", "name": "A"}
    assert c.post("/api/signup", json=body).status_code == 422
    assert c.post("/api/signup", json={**body, "code": " tadoba "}).status_code == 200


def test_phone_links_and_reports(owner, svc):
    phone = link(owner)
    assert beat(phone, "c1", "c2", battery=80, charging=True)["muted"] == []
    assert phone.post("/v1/camera-photo?camera=c1", content=JPEG).status_code == 200
    s = state(owner)["sites"][0]
    assert [c["label"] for c in s["cameras"]] == ["Camera c1", "Camera c2"]
    assert s["devices"][0]["battery"] == 80 and s["devices"][0]["online"]
    assert owner.get(f"/api/sites/{owner.site}/cameras/{s['cameras'][0]['id']}/photo").content == JPEG
    # The older format, without a camera list
    phone.post("/v1/heartbeat", json={"cameras_total": 2, "cameras_offline": ["Camera c1"]})
    # A camera taken out on the phone goes away here too
    beat(phone, "c2")
    assert [c["name"] for c in state(owner)["sites"][0]["cameras"]] == ["Camera c2"]
    owner.delete(f"/api/sites/{owner.site}/devices/{s['devices'][0]['id']}")
    assert phone.post("/v1/heartbeat", json={}).status_code == 401
    assert state(owner)["sites"][0]["cameras"] == []


def test_old_format_marks_the_named_camera_offline(owner):
    phone = link(owner)
    phone.post("/v1/heartbeat", json={"cameras_total": 2, "cameras_offline": ["Gate cam", "Pool"]})
    phone.post("/v1/heartbeat", json={"cameras_total": 2, "cameras_offline": ["Pool"]})
    assert {c["name"]: c["online"] for c in state(owner)["sites"][0]["cameras"]} == {"Gate cam": True, "Pool": False}


def test_camera_switched_off_is_quiet_at_once(owner):
    phone = link(owner)
    beat(phone, "c1")
    cam = state(owner)["sites"][0]["cameras"][0]["id"]
    url = f"/api/sites/{owner.site}/cameras/{cam}"
    owner.patch(url, json={"active": False})
    r = detect(phone)
    assert not r["new"] and r["muted"] == ["c1"]
    assert state(owner)["alerts"] == [] and state(owner)["sites"][0]["cameras"][0]["muted"] == 1
    owner.patch(url, json={"active": True, "label": "Gate", "people": False})
    assert not detect(phone, species="person")["new"]
    assert detect(phone)["new"]
    assert state(owner)["alerts"][0]["camera"] == "Gate"
    assert owner.patch(url, json={"animals": False}).status_code == 422  # neither left


def test_hours():
    assert in_hours(100, 0, 0) and in_hours(1400, 1200, 360) and in_hours(10, 1200, 360)
    assert not in_hours(700, 1200, 360) and in_hours(700, 600, 800) and not in_hours(800, 600, 800)


def test_plan_limits_active_cameras(owner):
    phone = link(owner)
    owner.post("/api/plan", json={"plan": "basic"})
    beat(phone, *"abcdef")
    cams = state(owner)["sites"][0]["cameras"]
    assert sum(c["active"] for c in cams) == 4 and sum(c["over_plan"] for c in cams) == 2
    off = next(c["id"] for c in cams if not c["active"])
    assert owner.patch(f"/api/sites/{owner.site}/cameras/{off}", json={"active": True}).status_code == 409
    owner.post("/api/plan", json={"plan": "intermediate"})
    assert owner.patch(f"/api/sites/{owner.site}/cameras/{off}", json={"active": True}).status_code == 200
    assert owner.post("/api/plan", json={"plan": "basic"}).status_code == 422
    assert owner.post("/api/plan", json={"plan": "free"}).status_code == 404


def test_alert_calls_one_after_the_other_and_stops_when_answered(owner, svc):
    contact(owner, "Ravi", 1)
    contact(owner, "Meena", 2, ("whatsapp",))
    phone = link(owner)
    beat(phone, "c1")
    alert = detect(phone, uid="same-uid-1")["id"]
    assert detect(phone, uid="same-uid-1")["new"] is False  # sent twice, one alert
    assert not detect(phone)["new"]  # the same leopard again: joined
    now = time.time()
    svc.tick(now)
    a = owner.get(f"/api/alerts/{alert}").json()
    assert [(m["name"], m["channel"], m["status"]) for m in a["messages"]] == [("Ravi", "call", "test"), ("Ravi", "sms", "test")]
    assert a["repeats"] == 1 and a["photos"] == 2
    svc.tick(now + 50)
    assert len(owner.get(f"/api/alerts/{alert}").json()["messages"]) == 2
    svc.tick(now + 95)
    svc.tick(now + 96)
    text = svc.channels["whatsapp"].sent[-1].text
    assert "Leopard detected" in text and "http://test/a/" in text
    page = TestClient(owner.app)
    path = "/a/" + text.rsplit("/a/", 1)[1]
    assert "I will handle this" in page.get(path).text
    assert page.get(path + "/photo").content == JPEG
    assert page.get(path[:-1] + ("0" if path[-1] != "0" else "1")).status_code == 404
    assert owner.get(f"/api/alerts/{alert}").json()["status"] == "open"  # looking is not answering
    assert "Meena" in page.post(path, data={"answer": "confirmed"}).text
    svc.tick(now + 1000)
    a = owner.get(f"/api/alerts/{alert}").json()
    assert a["closed_by"] == "Meena" and len(a["messages"]) == 3 and not svc._due
    assert state(owner)["usage"]["alerts"] == 2


def test_nobody_answers(owner, svc):
    contact(owner)
    phone = link(owner)
    alert = detect(phone)["id"]
    now = time.time()
    for s in range(0, 400, 10):
        svc.tick(now + s)
    a = owner.get(f"/api/alerts/{alert}").json()
    assert a["status"] == "unanswered" and len(a["messages"]) == 4 and not svc._due


def test_failing_provider_is_retried_then_next_person(owner, svc):
    class Broken(DryChannel):
        live = True

        def send(self, msg):
            raise RuntimeError("no credit")

    svc.channels["call"] = Broken()
    contact(owner, channels=("call",))
    contact(owner, "Meena", 2, ("sms",))
    alert = detect(link(owner))["id"]
    now = time.time()
    for s in range(0, 60, 5):
        svc.tick(now + s)
    a = owner.get(f"/api/alerts/{alert}").json()
    assert [(m["name"], m["status"], m["attempts"]) for m in a["messages"]] == [("Ravi", "failed", 3), ("Meena", "test", 1)]


def test_app_alarm_first_for_people_but_not_for_a_leopard(owner, svc):
    rung = []
    svc.pusher.send = rung.append
    assert owner.post("/api/push", json={"endpoint": "https://evil.example/x"}).status_code == 422
    assert owner.post("/api/push", json={"endpoint": "https://fcm.googleapis.com/fcm/send/abc"}).status_code == 200
    contact(owner)
    phone = link(owner)
    person = detect(phone, species="person")["id"]
    now = time.time()
    svc.tick(now)
    assert len(rung) == 1 and owner.get(f"/api/alerts/{person}").json()["messages"] == []
    assert owner.get("/api/alarm").json()["alert"]["title"] == "Person at Moharli"
    svc.tick(now + 65)
    svc.tick(now + 66)
    assert len(owner.get(f"/api/alerts/{person}").json()["messages"]) == 2
    leopard = detect(phone)["id"]
    assert len(owner.get(f"/api/alerts/{leopard}").json()["messages"]) == 2


def test_pause_late_and_test(owner, svc):
    contact(owner)
    phone = link(owner)
    owner.patch(f"/api/sites/{owner.site}", json={"pause": 30})
    assert owner.get(f"/api/alerts/{detect(phone)['id']}").json()["status"] == "paused"
    t = owner.post(f"/api/sites/{owner.site}/test-alert").json()["id"]
    svc.tick()
    assert "TEST, no danger" in svc.channels["sms"].sent[-1].text
    assert owner.get(f"/api/alerts/{t}").json()["status"] == "open"
    owner.patch(f"/api/sites/{owner.site}", json={"pause": 0})
    late = owner.get(f"/api/alerts/{detect(phone, species='tiger', age=2000)['id']}").json()
    assert late["status"] == "info" and [m["channel"] for m in late["messages"]] == ["sms"]
    assert state(owner)["usage"]["alerts"] == 1  # the test is free


def test_silent_phone_is_reported_once(owner, svc):
    contact(owner)
    phone = link(owner)
    beat(phone, "c1")
    now = time.time()
    svc.tick(now + 4000)
    svc.tick(now + 8000)
    msgs = [a["text"] for a in state(owner)["alerts"]]
    assert len(msgs) == 1 and "not being watched" in msgs[0]
    beat(phone, "c1")
    assert any("back online" in a["text"] for a in state(owner)["alerts"])


def test_restart_carries_on(owner, svc):
    contact(owner)
    alert = detect(link(owner))["id"]
    again = Service(svc.cfg, svc.store)
    again.pool = Inline()
    again.tick()
    assert [m["status"] for m in owner.get(f"/api/alerts/{alert}").json()["messages"]] == ["test", "test"]


def test_large_photo_and_delete_everything(owner, svc):
    phone = link(owner)
    beat(phone, "c1")
    big = JPEG + b"y" * 1_900_000
    r = {"uid": "big-photo-1", "kind": "detection", "ts": 1, "sent_at": 1, "camera": "Camera c1", "camera_id": "c1", "species": "tiger"}
    alert = phone.post("/v1/reports", data={"report": json.dumps(r)}, files=[("photos", ("p.jpg", big, "image/jpeg"))]).json()["id"]
    assert owner.get(f"/api/alerts/{alert}/photo/0").content == big
    assert owner.post("/api/delete-account", json={"password": "wrong one"}).status_code == 422
    assert owner.post("/api/delete-account", json={"password": "long enough"}).status_code == 200
    assert phone.post("/v1/heartbeat", json={}).status_code == 401
    account = [k for k in (svc.store.c.d if isinstance(svc.store, CosmosStore) else [r[:2] for r in svc.store._run("SELECT pk,id FROM docs")])]
    assert {pk for pk, _ in account} == {"system"}


def test_bad_reports(owner):
    phone = link(owner)
    good = {"uid": "12345678", "kind": "detection", "ts": 1, "sent_at": 1, "camera": "c", "species": "tiger"}
    for change in ({"uid": "x"}, {"species": "<b>"}, {"species": ""}, {"ts": None}):
        assert phone.post("/v1/reports", data={"report": json.dumps({**good, **change})}).status_code == 422
    assert phone.post("/v1/reports", data={"report": json.dumps(good)}, files=[("photos", ("p", b"GIF89a", "image/jpeg"))]).status_code == 422
    assert phone.post("/v1/reports", headers={"content-length": "99999999"}).status_code == 413


def test_push_token_is_valid():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    p = push.Pusher(push.Pusher.new_key(), "https://x.in")
    head, body, sig = p.token("https://fcm.googleapis.com/fcm/send/abc").split(".")
    raw = base64.urlsafe_b64decode(sig + "==")
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    p.key.public_key().verify(der, f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
    assert json.loads(base64.urlsafe_b64decode(body + "=="))["aud"] == "https://fcm.googleapis.com"
    assert not push.allowed("https://fcm.googleapis.com.evil.in/") and not push.allowed("http://fcm.googleapis.com/") and not push.allowed("https://x@evil.in/")
