import base64
import json
import time

import pytest
from fastapi.testclient import TestClient

from ownerapp import push, totp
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


def door(s, **headers):
    return TestClient(create_app(service=s, worker=False), headers={**H, **headers})


def test_one_invitation_per_customer(svc):
    svc.cfg.signup_code = "tadoba-setup"
    me = {"email": "me@wd.in", "password": "long enough", "name": "Me"}
    boss, c = door(svc), door(svc)
    assert boss.post("/api/signup", json=me).status_code == 422
    assert boss.post("/api/signup", json={**me, "code": "tadoba-setup"}).status_code == 200
    # The setup code is used up: it cannot be passed around
    assert c.post("/api/signup", json={**me, "email": "x@x.in", "code": "tadoba-setup"}).status_code == 422
    assert not c.get("/api/config").json()["setup"]

    def invite(email):
        r = boss.post("/api/invites", json={"email": email})
        assert r.status_code == 200, r.text
        return r.json()["id"], r.json()["url"].split("#join-")[1]

    _, first = invite("Guest@x.in")
    iid, token = invite("guest@x.in")
    guest = {"email": "guest@x.in", "password": "long enough", "name": "G"}
    assert c.post("/api/invited", json={"invite": first}).status_code == 404  # replaced by the newer one
    assert c.post("/api/invited", json={"invite": token}).json() == {"email": "guest@x.in"}
    assert c.post("/api/signup", json={**guest, "email": "thief@x.in", "invite": token}).status_code == 422
    assert c.post("/api/signup", json={**guest, "invite": token[:-1] + "!"}).status_code == 404
    assert c.post("/api/signup", json={**guest, "invite": token}).status_code == 200
    assert door(svc).post("/api/signup", json={**guest, "email": "guest@x.in", "invite": token}).status_code == 404  # once
    assert boss.post("/api/invites", json={"email": "guest@x.in"}).status_code == 422  # has an account
    # Customers cannot invite, look at or cancel invitations
    assert [c.get("/api/invites").status_code, c.post("/api/invites", json={"email": "z@x.in"}).status_code, c.delete(f"/api/invites/{iid}").status_code] == [404] * 3
    two, token2 = invite("two@x.in")
    boss.delete(f"/api/invites/{two}")
    assert c.post("/api/invited", json={"invite": token2}).status_code == 404
    three, token3 = invite("three@x.in")
    doc = svc.store.get("invite", three)
    assert token3.split("-", 1)[1] not in json.dumps(doc)  # only a hash is kept
    svc.store.put("invite", {**doc, "expires": time.time() - 1})
    assert c.post("/api/invited", json={"invite": token3}).status_code == 404
    assert {i["status"] for i in boss.get("/api/invites").json()["invites"]} == {"used", "cancelled", "expired"}
    # Our own account sees no customer's site or alert
    c.post("/api/sites", json={"name": "Private"})
    assert state(boss)["sites"] == []


def test_an_older_account_becomes_ours_once(owner, svc):
    svc.cfg.signup_code = "tadoba-setup"
    assert state(owner)["needs_setup"]
    assert owner.post("/api/staff", json={"code": "wrong"}).status_code == 422
    assert owner.post("/api/staff", json={"code": "tadoba-setup"}).status_code == 200
    assert state(owner)["account"]["staff"] and owner.post("/api/staff", json={"code": "tadoba-setup"}).status_code == 422


def test_second_step(owner, svc):
    c, me = door(svc), {"email": "a@b.in", "password": "long enough"}
    secret = owner.post("/api/two-step/start").json()["secret"]
    assert owner.post("/api/two-step/on", json={"code": "000000"}).status_code == 422
    assert c.post("/api/login", json=me).status_code == 200  # not on before a code has worked
    step = int(time.time() // 30)
    assert owner.post("/api/two-step/on", json={"code": totp.code_at(secret, step - 1)}).status_code == 200
    r = c.post("/api/login", json=me)
    assert r.status_code == 401 and r.json()["need"] == "code"
    assert "need" not in c.post("/api/login", json={**me, "password": "wrong"}).json()  # says nothing before the password is right
    good = totp.code_at(secret, step)
    assert c.post("/api/login", json={**me, "code": good}).status_code == 200
    assert c.post("/api/login", json={**me, "code": good}).status_code == 401  # a code works once
    for _ in range(5):
        c.post("/api/login", json={**me, "code": "123"})
    assert c.post("/api/login", json={**me, "code": totp.code_at(secret, step + 1)}).status_code == 401  # locked
    assert c.post("/api/reset", json={"email": "a@b.in", "recovery": owner.recovery, "password": "a new password"}).status_code == 200
    assert not state(c)["account"]["two_step"]
    assert totp.code_at("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 1) == "287082"  # RFC 6238


def test_signed_in_devices(owner, svc):
    svc.pusher.send = lambda e: None
    phone = door(svc, **{"user-agent": "Mozilla/5.0 (Linux; Android 16; RMX) AppleWebKit Chrome/130 Mobile Safari/537"})
    phone.post("/api/login", json={"email": "a@b.in", "password": "long enough"})
    assert len(state(phone)["sites"]) == 1  # a new device shows everything at once
    phone.post("/api/push", json={"endpoint": "https://fcm.googleapis.com/fcm/send/abc"})
    other = next(s for s in owner.get("/api/sessions").json()["sessions"] if not s["this"])
    assert other["device"] == "Chrome on Android"
    assert owner.delete(f"/api/sessions/{other['id']}").status_code == 200
    assert phone.get("/api/state").status_code == 401 and state(owner)["push_devices"] == 0
    phone.post("/api/login", json={"email": "a@b.in", "password": "long enough"})
    owner.post("/api/sessions/end-others")
    assert phone.get("/api/state").status_code == 401 and len(owner.get("/api/sessions").json()["sessions"]) == 1


def test_every_address_refuses_another_customer(owner, svc):
    """Walks all routes of the app, so a route added later is covered without anyone remembering to."""
    phone = link(owner)
    beat(phone, "c1")
    phone.post("/v1/camera-photo?camera=c1", content=JPEG)
    alert, person = detect(phone)["id"], contact(owner)
    s = state(owner)["sites"][0]
    session = owner.get("/api/sessions").json()["sessions"][0]["id"]
    ids = {"site": owner.site, "device": s["devices"][0]["id"], "camera": s["cameras"][0]["id"], "contact": person, "alert": alert, "session": session, "invite": "0" * 16, "n": "0"}
    bodies = {
        "answer": {"answer": "false"}, "edit_site": {"name": "Taken"}, "edit_camera": {"active": False}, "link_code": {"replaces": ids["device"]},
        "add_contact": {"name": "T", "phone": "9876543210", "channels": ["sms"]}, "edit_contact": {"name": "T", "phone": "9876543210", "channels": ["sms"]},
    }
    b = door(svc)
    b.post("/api/signup", json={"email": "b@b.in", "password": "long enough", "name": "B"})
    b_site = b.post("/api/sites", json={"name": "B"}).json()["id"]
    nobody = door(svc)
    before = (state(owner)["sites"], state(owner)["alerts"])
    open_to_all = {"/api/config", "/api/signup", "/api/login", "/api/reset", "/api/invited"}
    tried = 0
    for route in all_routes(owner.app):
        if not route.path.startswith("/api/"):
            continue
        for method in route.methods - {"HEAD"}:
            if route.path not in open_to_all:
                r = nobody.request(method, route.path.format(**ids), json=bodies.get(route.name, {}))
                assert r.status_code == 401, (method, route.path, r.status_code)
            if "{" not in route.path:
                continue
            for site in {owner.site, b_site}:  # also through B's own site
                if site == b_site and not ("{site}" in route.path and route.path.count("{") > 1):
                    continue
                r = b.request(method, route.path.format(**{**ids, "site": site}), json=bodies.get(route.name, {}))
                assert r.status_code == 404, (method, route.path, r.status_code)
                tried += 1
    assert tried >= 18
    assert b.post(f"/api/sites/{b_site}/link-code", json={"replaces": ids["device"]}).status_code == 404
    assert (state(owner)["sites"], state(owner)["alerts"]) == before
    assert state(b)["alerts"] == [] and len(b.get("/api/sessions").json()["sessions"]) == 1
    # B's phone reports under A's camera id: it stays in B's account
    code = b.post(f"/api/sites/{b_site}/link-code").json()["code"]
    theirs = TestClient(owner.app)
    theirs.headers["Authorization"] = "Bearer " + theirs.post("/v1/link", json={"code": code}).json()["key"]
    detect(theirs, camera=ids["camera"], uid="crossing-over")
    assert (state(owner)["sites"], state(owner)["alerts"]) == before and len(state(b)["alerts"]) == 1
    # A phone key with another phone's id in front
    key = theirs.headers["Authorization"].split(".")[1]
    theirs.headers["Authorization"] = f"Bearer {ids['device']}.{key}"
    assert theirs.post("/v1/heartbeat", json={}).status_code == 401
    # B's session cookie with A's account id in front
    token = b.cookies["watchdog"]
    forged = door(svc)
    forged.cookies.set("watchdog", owner.cookies["watchdog"].split(".")[0] + "." + token.split(".", 1)[1])
    assert forged.get("/api/state").status_code == 401


def all_routes(app):
    from fastapi.routing import APIRoute

    found = [r for r in app.routes if isinstance(r, APIRoute)]
    assert len(found) > 40
    return found


def test_replace_a_phone_keeps_everything(owner, svc):
    old = link(owner)
    old.post("/v1/heartbeat", json={"cameras": [{"id": f"c{n}", "name": f"Camera c{n}", "channel": n} for n in (1, 2, 3)]})
    old.post("/v1/camera-photo?camera=c1", content=JPEG)
    s = state(owner)["sites"][0]
    base = f"/api/sites/{owner.site}"
    owner.patch(f"{base}/cameras/{s['cameras'][0]['id']}", json={"label": "Gate", "people": False, "start": 60, "end": 120})
    owner.patch(f"{base}/cameras/{s['cameras'][1]['id']}", json={"active": False})
    old_id = s["devices"][0]["id"]
    code = owner.post(base + "/link-code", json={"replaces": old_id}).json()["code"]
    new = TestClient(owner.app)
    r = new.post("/v1/link", json={"code": code, "device_name": "new phone"}).json()
    assert r["replaces"]["name"] == "realme" and {"id": "c1", "name": "Camera c1", "channel": 1} in r["replaces"]["cameras"]
    new.headers["Authorization"] = "Bearer " + r["key"]
    # Not working yet: the old phone goes on
    new.post("/v1/heartbeat", json={"cameras": [{"id": "n1", "name": "Camera c1", "online": False}]})
    assert beat(old, "c1", "c2", "c3")["muted"] == ["c2"]
    assert len(state(owner)["sites"][0]["cameras"]) == 3
    # It works: one id is the same, one only the name, and the third camera is not found
    r = new.post("/v1/heartbeat", json={"cameras": [{"id": "c1", "name": "Front"}, {"id": "n2", "name": "Camera c2"}]}).json()
    assert r["muted"] == ["n2"]
    r = old.post("/v1/heartbeat", json={})
    assert r.status_code == 401 and r.json()["reason"] == "replaced"
    assert "reason" not in TestClient(owner.app, headers={"Authorization": old.headers["Authorization"] + "x"}).post("/v1/heartbeat", json={}).json()
    s = state(owner)["sites"][0]
    assert [d["name"] for d in s["devices"]] == ["new phone"]
    gate = next(c for c in s["cameras"] if c["label"] == "Gate")
    assert (gate["people"], gate["start"], gate["end"], gate["lost"]) == (False, 60, 120, False)
    assert owner.get(f"{base}/cameras/{gate['id']}/photo").content == JPEG
    assert {c["label"]: (c["active"], c["lost"]) for c in s["cameras"]} == {"Gate": (True, False), "Camera c2": (False, False), "Camera c3": (True, True)}
    assert "taken over from realme" in state(owner)["alerts"][0]["text"]
    # Found later: it is the same camera again
    beat(new, "c1", "n2", "c3")
    assert not any(c["lost"] for c in state(owner)["sites"][0]["cameras"])


def test_stolen_phone_then_a_new_one(owner):
    beat(link(owner), "c1")
    s = state(owner)["sites"][0]
    base = f"/api/sites/{owner.site}"
    owner.patch(f"{base}/cameras/{s['cameras'][0]['id']}", json={"label": "Gate"})
    owner.delete(f"{base}/devices/{s['devices'][0]['id']}")
    beat(link(owner), "c1")
    assert [(c["label"], c["lost"]) for c in state(owner)["sites"][0]["cameras"]] == [("Gate", False)]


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
    assert [c["lost"] for c in state(owner)["sites"][0]["cameras"]] == [True]  # settings wait for the next phone
    assert state(owner)["usage"]["cameras"] == 0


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
