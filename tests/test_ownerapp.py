import base64
import json
import time

import pytest
from fastapi.testclient import TestClient

from ownerapp import codes, push, totp
from ownerapp.channels import DryChannel, build_channels
from ownerapp.codes import OwnCode
from ownerapp.service import Service, in_hours
from ownerapp.settings import Settings
from ownerapp.store import CosmosStore, SqliteStore
from ownerapp.web import create_app

JPEG = b"\xff\xd8\xff\xe0" + b"x" * 500
H = {"X-WatchDog": "1"}
SEALED = base64.b64encode(b"s" * 256).decode()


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


class FakeSms:
    """A provider that makes and checks its own codes, like the real ones."""

    own, down = False, False

    def __init__(self):
        self.sent = []

    def send(self, to, code):
        if self.down:
            raise RuntimeError("down")
        self.sent.append((to, f"{len(self.sent) + 111111}"))
        return str(len(self.sent) - 1)

    def check(self, ref, to, code):
        return self.sent[int(ref)] == (to, code)


class LiveMail(DryChannel):
    live = True

    def code(self):
        return next(m.subject[:6] for m in reversed(self.sent) if "is your" in m.subject)


@pytest.fixture
def live(svc):
    return go_live(svc)


def go_live(svc):
    mail, sms = LiveMail(), FakeSms()
    svc.channels["email"] = mail
    svc.codes.senders |= {"email": OwnCode(mail, "email", "WatchDog"), "phone": sms}
    svc.codes.pool = svc.pool
    return mail, sms


ME = {"email": "a@b.in", "password": "long enough", "name": "Asha", "phone": "98765 43210"}


def prove(c, r, **typed):
    assert r.status_code == 403 and r.json()["need"] == "verify", r.text
    got = c.post("/api/verify", json={"ticket": r.json()["ticket"], **typed})
    return got, {"X-Ticket": r.json()["ticket"]}


def join(svc, live):
    mail, sms = live
    c = door(svc)
    r = c.post("/api/signup", json=ME)
    assert r.json()["to"] == {"email": "a•••@b.in", "phone": "•••• 3210"}
    assert mail.code() not in r.text and sms.sent[-1][1] not in r.text  # never shown in the app
    got, ticket = prove(c, r, email=mail.code(), phone=sms.sent[-1][1])
    assert got.status_code == 200
    assert c.post("/api/signup", json={**ME, "phone": "98765 43211"}, headers=ticket).status_code == 403  # proved for another number
    r = c.post("/api/signup", json=ME, headers=ticket)
    assert r.status_code == 200, r.text
    c.recovery = r.json()["recovery"]
    c.site = c.post("/api/sites", json={"name": "M"}).json()["id"]
    return c


def later(svc, c):
    account, sid, _ = c.cookies["watchdog"].split(".")
    svc.store.put(f"a:{account}", {**svc.store.get(f"a:{account}", f"session-{sid}"), "proved": 0})


def test_codes_to_open_an_account_and_on_a_new_device(svc, live):
    mail, sms = live
    c = join(svc, live)
    assert state(c)["account"]["phone_ok"] and state(c)["account"]["email_ok"]
    # Known device: signing in again needs no codes
    c.post("/api/logout")
    sent = len(sms.sent)
    assert c.post("/api/login", json=ME).status_code == 200 and len(sms.sent) == sent
    # New device: both codes, one alone is not enough, and a wrong password sends nothing
    new = door(svc)
    assert new.post("/api/login", json={**ME, "password": "wrong"}).status_code == 401 and len(sms.sent) == sent
    r = new.post("/api/login", json=ME)
    texted = sms.sent[-1][1]
    got, ticket = prove(new, r, email=mail.code())
    assert got.status_code == 422 and got.json()["done"] == ["email"]
    assert new.post("/api/login", json=ME, headers=ticket).status_code == 403
    got, ticket = prove(new, r, phone=texted)
    assert got.status_code == 200
    assert new.post("/api/login", json={**ME, "password": "wrong"}, headers=ticket).status_code == 401
    assert new.post("/api/login", json=ME, headers=ticket).status_code == 200
    assert door(svc).post("/api/login", json=ME, headers=ticket).status_code == 403  # a ticket works once
    assert "new device" in mail.sent[-2].subject
    # Signed out from the other device: that one needs the codes again
    other = next(x for x in c.get("/api/sessions").json()["sessions"] if not x["this"])
    c.delete(f"/api/sessions/{other['id']}")
    assert new.post("/api/login", json=ME).status_code == 403


def test_codes_for_security_steps_but_not_for_daily_use(svc, live):
    mail, sms = live
    c = join(svc, live)
    phone = link(c)  # codes were given a moment ago
    beat(phone, "c1")
    later(svc, c)
    cam, device = state(c)["sites"][0]["cameras"][0]["id"], state(c)["sites"][0]["devices"][0]["id"]
    sent = len(sms.sent)
    assert c.patch(f"/api/sites/{c.site}/cameras/{cam}", json={"active": False}).status_code == 200
    assert c.patch(f"/api/sites/{c.site}", json={"pause": 30}).status_code == 200
    assert c.post(f"/api/sites/{c.site}/test-alert").status_code in (200, 422)
    assert len(sms.sent) == sent
    later(svc, c)
    steps = [
        ("DELETE", f"/api/sites/{c.site}/devices/{device}", None), ("POST", f"/api/sites/{c.site}/link-code", {}), ("DELETE", f"/api/sites/{c.site}", None),
        ("POST", "/api/password", {"old": "long enough", "new": "long enough 2"}), ("POST", "/api/phone", {"phone": "9000000001"}),
        ("POST", "/api/email", {"email": "n@b.in", "password": "long enough"}), ("POST", "/api/two-step/start", None), ("POST", "/api/delete-account", {"password": "long enough"}),
    ]
    for method, path, body in steps:
        r = c.request(method, path, json=body)
        assert r.status_code == 403 and r.json()["need"] == "verify", path
    assert len(state(c)["sites"][0]["devices"]) == 1
    got, _ = prove(c, r, email=mail.code(), phone=sms.sent[-1][1])
    assert got.status_code == 200
    assert c.delete(f"/api/sites/{c.site}/devices/{device}").status_code == 200
    assert c.post("/api/delete-account", json={"password": "long enough"}).status_code == 200


def test_lost_mobile(svc, live):
    mail, sms = live
    c = join(svc, live)
    new = door(svc)
    got, ticket = prove(new, new.post("/api/login", json=ME), email=mail.code(), recovery=c.recovery.lower())
    assert got.status_code == 200
    fresh = got.json()["recovery"]
    assert fresh != c.recovery
    assert new.post("/api/login", json=ME, headers=ticket).status_code == 200
    r = new.post("/api/phone", json={"phone": "9000000001"})  # the new mobile gets the code, the old one is not needed
    assert r.json()["to"] == {"phone": "•••• 0001"} and sms.sent[-1][0] == "+919000000001"
    got, ticket = prove(new, r, recovery=fresh)
    assert got.status_code == 422  # a new number is never taken over with a recovery code
    got, ticket = prove(new, r, phone=sms.sent[-1][1])
    assert new.post("/api/phone", json={"phone": "9000000001"}, headers=ticket).status_code == 200
    assert state(new)["account"]["phone"] == "+919000000001"
    got, _ = prove(door(svc), door(svc).post("/api/login", json=ME), email="000000", recovery=c.recovery)
    assert got.status_code == 422  # the old recovery code is used up
    # A recovery code stands in for one code, not for both
    got, _ = prove(door(svc), door(svc).post("/api/login", json=ME), recovery=fresh)
    assert got.status_code == 422


def test_reset_needs_two_of_three(svc, live):
    mail, sms = live
    c = join(svc, live)
    ask = {"email": "a@b.in", "password": "brand new one"}
    for typed, ok in (({"email": 1}, 0), ({"recovery": 1}, 0), ({"email": 1, "phone": 1}, 1), ({"phone": 1, "recovery": 1}, 1)):
        d = door(svc)
        svc.codes.store.drop("code")
        r = d.post("/api/reset", json=ask)
        real = {"email": mail.code(), "phone": sms.sent[-1][1], "recovery": c.recovery}
        got, ticket = prove(d, r, **{k: real[k] for k in typed})
        assert got.status_code == (200 if ok else 422), typed
        r = d.post("/api/reset", json=ask, headers=ticket)
        assert r.status_code == (200 if ok else 403)
        if ok:
            c.recovery = r.json()["recovery"]
    assert c.get("/api/state").status_code == 401
    # An unknown address gets the same answer, and nothing is sent
    sent = len(sms.sent), len(mail.sent)
    a, b = (door(svc).post("/api/reset", json={**ask, "email": e}).json() for e in ("nobody@b.in", "a@b.in"))
    assert {**a, "ticket": 0} == {**b, "ticket": 0}
    assert (len(sms.sent), len(mail.sent)) == (sent[0] + 1, sent[1] + 1)
    got = door(svc).post("/api/verify", json={"ticket": a["ticket"], "email": "123456", "recovery": "ABCD"})
    assert got.status_code == 422


def test_codes_cannot_be_guessed_or_flooded(svc, live):
    mail, sms = live
    c = join(svc, live)
    new = door(svc)
    r = new.post("/api/login", json=ME)
    for _ in range(5):
        assert prove(new, r, email="000000" if mail.code() != "000000" else "1")[0].status_code == 422
    assert prove(new, r, email=mail.code(), phone=sms.sent[-1][1])[0].status_code == 429
    ticket = {"ticket": r.json()["ticket"]}
    old = mail.code()
    assert new.post("/api/verify/again", json=ticket).json() == {"failed": {}}
    if old != mail.code():
        assert prove(new, r, email=old)[0].status_code == 422
    assert prove(new, r, email=mail.code(), phone=sms.sent[-1][1])[0].status_code == 200
    # A stranger who asks for resets can't use up what the owner needs
    for _ in range(8):
        door(svc).post("/api/reset", json={"email": "a@b.in", "password": "brand new one"})
    assert len([1 for m in mail.sent if "is your" in m.subject]) <= 1 + 2 + 4
    r = door(svc).post("/api/login", json=ME)
    assert r.json()["failed"] == {}
    svc.cfg.phone_codes_per_day = 0
    assert "phone" in door(svc).post("/api/login", json=ME).json()["failed"]
    svc.cfg.phone_codes_per_day = 200


def test_provider_down_and_old_accounts_lock_nobody_out(owner, svc):
    """An account from test mode: no proved mobile. Codes start later."""
    mail, sms = go_live(svc)
    assert owner.get("/api/state").status_code == 200
    ask = {"email": "a@b.in", "password": "long enough"}
    new = door(svc)
    r = new.post("/api/login", json=ask)
    assert list(r.json()["to"]) == ["email"]
    got, ticket = prove(new, r, email=mail.code())
    assert new.post("/api/login", json=ask, headers=ticket).status_code == 200
    r = owner.post("/api/phone", json={"phone": "9876543210"})
    prove(owner, r, email=mail.code())
    r = owner.post("/api/phone", json={"phone": "9876543210"})
    _, ticket = prove(owner, r, phone=sms.sent[-1][1])
    assert owner.post("/api/phone", json={"phone": "9876543210"}, headers=ticket).status_code == 200
    sms.down = True
    r = door(svc).post("/api/login", json=ask)
    assert "phone" in r.json()["failed"]
    assert prove(door(svc), r, email=mail.code(), recovery=owner.recovery)[0].status_code == 200


def test_change_email(svc, live):
    mail, sms = live
    c = join(svc, live)
    want = {"email": "new@b.in", "password": "long enough"}
    assert c.post("/api/email", json={**want, "password": "no"}).status_code == 422
    r = c.post("/api/email", json=want)
    assert mail.sent[-1].email == "new@b.in"
    _, ticket = prove(c, r, email=mail.code())
    assert c.post("/api/email", json=want, headers=ticket).status_code == 200
    assert mail.sent[-1].email == "a@b.in"  # the old address hears about it
    c.post("/api/logout")
    assert c.post("/api/login", json=ME).status_code == 401
    assert c.post("/api/login", json={**ME, "email": "new@b.in"}).status_code == 200


def test_authenticator_and_codes_together(svc, live):
    mail, sms = live
    c = join(svc, live)
    key = c.post("/api/two-step/start").json()["secret"]
    step = int(time.time()) // 30
    assert c.post("/api/two-step/on", json={"code": totp.code_at(key, step - 1)}).status_code == 200
    new = door(svc)
    assert new.post("/api/login", json=ME).json()["need"] == "code"
    full = {**ME, "code": totp.code_at(key, step)}
    _, ticket = prove(new, new.post("/api/login", json=full), email=mail.code(), phone=sms.sent[-1][1])
    assert new.post("/api/login", json=full, headers=ticket).status_code == 200


@pytest.mark.parametrize("mail_on", [True, False])
def test_free_setup_email_and_authenticator(owner, svc, mail_on):
    """No mobile sender: the authenticator app takes its place for the security steps."""
    key = owner.post("/api/two-step/start").json()["secret"]
    step = int(time.time()) // 30
    owner.post("/api/two-step/on", json={"code": totp.code_at(key, step - 1)})
    if mail_on:
        mail, _ = go_live(svc)
        svc.codes.senders["phone"] = None
    r = owner.post("/api/two-step/off", json={"password": "long enough"})
    assert list(r.json()["to"]) == (["email", "app"] if mail_on else ["app"])
    typed = {"email": mail.code()} if mail_on else {}
    if mail_on:
        assert prove(owner, r, **typed)[0].status_code == 422
    assert prove(owner, r, app="000000", **typed)[0].status_code == 422
    assert prove(owner, r, app=totp.code_at(key, step), **typed)[0].status_code == 200
    assert owner.post("/api/two-step/off", json={"password": "long enough"}).status_code == 200
    if not mail_on:  # nothing left to ask
        assert owner.post(f"/api/sites/{owner.site}/link-code").status_code == 200


def test_mobile_code_providers(monkeypatch):
    asked = []

    def fake(req):
        asked.append((req.get_method(), req.full_url, req.data))
        if "token" in req.full_url:
            return {"status": 200, "token": "T"}
        if req.full_url.endswith("/Verifications"):
            return {"sid": "VE1", "status": "pending"}
        if req.full_url.endswith("/VerificationCheck"):
            return {"status": "approved" if b"Code=123456" in req.data else "pending"}
        if "/send" in req.full_url:
            return {"responseCode": 200, "data": {"verificationId": "77"}}
        good = "code=123456" in req.full_url
        return {"responseCode": 200 if good else 702, "data": {"verificationStatus": "VERIFICATION_COMPLETED" if good else ""}}

    monkeypatch.setattr(codes, "_call", fake)
    for p in (codes.MessageCentral("C1", "pw"), codes.TwilioVerify("AC", "tok", "VA1")):
        ref = p.send("+919876543210", "")
        assert ref and p.check(ref, "+919876543210", "123456") and not p.check(ref, "+919876543210", "654321")
    assert any("mobileNumber=9876543210" in a[1] and a[0] == "POST" for a in asked)
    with pytest.raises(codes.Problem):
        codes.MessageCentral("C1", "pw").send("+14155550100", "")
    # Half set up stays in test mode
    for cfg, on in ((Settings(phone_codes="messagecentral"), False), (Settings(phone_codes="sms"), False), (Settings(phone_codes="messagecentral", messagecentral_customer="C", messagecentral_password="p"), True)):
        assert bool(codes.build_senders(cfg, build_channels(cfg))["phone"]) is on


def test_every_address_refuses_another_customer(owner, svc):
    """Walks all routes of the app, so a route added later is covered without anyone remembering to."""
    phone = link(owner)
    beat(phone, "c1")
    phone.post("/v1/camera-photo?camera=c1", content=JPEG)
    alert, person = detect(phone)["id"], contact(owner)
    s = state(owner)["sites"][0]
    session = owner.get("/api/sessions").json()["sessions"][0]["id"]
    ids = {"site": owner.site, "device": s["devices"][0]["id"], "camera": s["cameras"][0]["id"], "contact": person, "alert": alert, "session": session, "recorder": "r1", "invite": "0" * 16, "n": "0"}
    bodies = {
        "answer": {"answer": "false"}, "edit_site": {"name": "Taken"}, "edit_camera": {"active": False}, "edit_phone": {"name": "Taken"}, "save_recorder": {"host": "10.0.0.1", "login": SEALED},
        "command": {"type": "search"}, "link_code": {"replaces": ids["device"]},
        "change_email": {"email": "x@y.in", "password": "x"}, "change_phone": {"phone": "9876543210"},
        "add_contact": {"name": "T", "phone": "9876543210", "channels": ["sms"]}, "edit_contact": {"name": "T", "phone": "9876543210", "channels": ["sms"]},
    }
    b = door(svc)
    b.post("/api/signup", json={"email": "b@b.in", "password": "long enough", "name": "B"})
    b_site = b.post("/api/sites", json={"name": "B"}).json()["id"]
    nobody = door(svc)
    before = (state(owner)["sites"], state(owner)["alerts"])
    open_to_all = {"/api/config", "/api/signup", "/api/login", "/api/reset", "/api/invited", "/api/verify", "/api/verify/again"}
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
    assert {pk for pk, _ in account} == {"system", "device"}
    left = [svc.store.get(*k) for k in account if k[0] == "device"]  # only what tells the phone to forget its cameras
    assert all(d.keys() <= {"id", "kind", "ts", "hash", "pk", "ttl"} for d in left), left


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


class Phone2:
    """A version 2 site phone: it applies what it is told and says how it is."""

    def __init__(self, owner, replaces="", key="QUJD"):
        code = owner.post(f"/api/sites/{owner.site}/link-code", json={"replaces": replaces}).json()["code"]
        self.c, self.rev, self.settings, self.live = TestClient(owner.app), 0, {"cameras": [], "recorders": []}, True
        self.linked = self.c.post("/v1/link", json={"code": code, "device_name": "realme", "api": 2, "public_key": key}).json()
        self.c.headers["Authorization"] = "Bearer " + self.linked["key"]
        self.id = self.linked["key"].split(".")[0]

    def beat(self, **kw):
        cams = [{"id": c["id"], "name": c["name"], "state": ("live" if self.live else "unreachable") if c["on"] else "off"} for c in self.settings["cameras"]]
        r = self.c.post("/v1/heartbeat", json={"api": 2, "rev": self.rev, "watching": True, "cameras": cams, "problems": [], **kw})
        assert r.status_code == 200, r.text
        self.last = r.json()
        if "settings" in self.last:
            self.settings = self.last["settings"]
            self.rev = self.settings["rev"]
        return self.last


def view(owner, phone):
    return next(d for d in state(owner)["sites"][0]["devices"] if d["id"] == phone.id)


def told(owner):
    return [a["text"] for a in state(owner)["alerts"] if a["type"] == "health"]


@pytest.fixture
def woken(svc, monkeypatch):
    calls = []
    monkeypatch.setattr(Service, "_wake_now", staticmethod(calls.append))
    return calls


def test_everything_is_set_up_in_the_owner_app(owner, svc, woken):
    p = Phone2(owner)
    at = f"/api/sites/{owner.site}/devices/{p.id}"
    first = p.beat(found=[{"host": "192.168.0.11", "brand": "CP_PLUS", "channels": 4}])
    assert first["next_seconds"] == 5 and first["wake"].startswith("https://ntfy.sh/wd") and first["account"] == p.linked["account"]
    assert view(owner, p)["found"][0]["host"] == "192.168.0.11" and view(owner, p)["public_key"] == "QUJD"
    for bad in ({"host": "192.168.0.11", "login": "cGxhaW4="}, {"host": "a b", "login": SEALED}, {"host": "192.168.0.11", "login": SEALED, "brand": "X"}):
        assert owner.post(at + "/recorders", json=bad).status_code == 422
    rid = owner.post(at + "/recorders", json={"host": "192.168.0.11", "brand": "CP_PLUS", "login": SEALED}).json()["id"]
    assert view(owner, p)["waiting"] and woken == [first["wake"]]
    p.beat()
    assert p.settings["recorders"] == [{"id": rid, "brand": "CP_PLUS", "login": SEALED}]
    assert SEALED not in owner.get("/api/state").text  # not even the sealed login goes back to a browser
    assert "settings" not in p.beat(recorders=[{"id": rid, "state": "ok", "channels": [1, 2, 3]}])
    assert not view(owner, p)["waiting"] and view(owner, p)["recorders"][0]["channels"] == [1, 2, 3]
    assert owner.post(at + "/cameras", json={"recorder": rid, "channels": [1, 3]}).status_code == 200
    assert owner.post(at + "/cameras", json={"recorder": rid, "channels": [1]}).status_code == 200  # twice is once
    assert owner.post(at + "/cameras", json={"recorder": "r0", "channels": [1]}).status_code == 404
    assert owner.post(at + "/cameras", json={"recorder": rid, "channels": list(range(1, 12))}).status_code == 422
    p.beat()
    p.beat()
    cams = state(owner)["sites"][0]["cameras"]
    assert [c["online"] for c in cams] == [True, True] and [c["channel"] for c in p.settings["cameras"]] == [1, 3]
    owner.patch(f"/api/sites/{owner.site}/cameras/{cams[0]['id']}", json={"active": False, "label": "Gate"})
    assert view(owner, p)["waiting"]
    p.beat()
    assert (p.settings["cameras"][0]["on"], p.settings["cameras"][0]["name"]) == (False, "Gate")
    # The phone can't add or drop cameras, nor change them
    p.beat(cameras=[{"id": "mine", "name": "Mine", "state": "live"}])
    assert len(state(owner)["sites"][0]["cameras"]) == 2
    detect(p.c, camera="mine")
    assert len(state(owner)["sites"][0]["cameras"]) == 2
    assert owner.patch(at, json={"watching": False}).status_code == 200
    p.beat()
    assert p.settings["watching"] is False
    # A command runs once
    cmd = owner.post(at + "/commands", json={"type": "test_detection"}).json()["id"]
    assert owner.post(at + "/commands", json={"type": "test_detection"}).json()["id"] == cmd
    assert owner.post(at + "/commands", json={"type": "format"}).status_code == 404
    assert [c["id"] for c in p.beat()["commands"]] == [cmd]
    assert p.beat(results=[{"id": cmd, "ok": True, "text": "Passed."}])["commands"] == []
    assert view(owner, p)["commands"][-1]["status"] == "done"
    owner.delete(f"{at}/recorders/{rid}")
    p.beat()
    assert p.settings["cameras"] == [] and p.settings["recorders"] == [] and state(owner)["sites"][0]["cameras"] == []


def test_phone_from_before_hands_over_its_setup(owner, svc, woken):
    old = link(owner)
    beat(old, "c1", "c2")
    cams = state(owner)["sites"][0]["cameras"]
    owner.patch(f"/api/sites/{owner.site}/cameras/{cams[0]['id']}", json={"label": "Gate", "people": False})
    device = state(owner)["sites"][0]["devices"][0]["id"]
    assert owner.post(f"/api/sites/{owner.site}/devices/{device}/commands", json={"type": "search"}).status_code == 409  # old app
    local = {"recorders": [{"id": "k1", "brand": "CP_PLUS", "host": "192.168.0.11"}], "cameras": [{"id": f"c{n}", "recorder": "k1", "channel": n, "name": f"Camera c{n}"} for n in (1, 2)]}
    r = old.post("/v1/heartbeat", json={"api": 2, "rev": 0, "public_key": "QUJD", "local": local, "cameras": [{"id": "c1", "name": "Camera c1", "state": "live"}]}).json()
    assert [(c["id"], c["name"], c["people"]) for c in r["settings"]["cameras"]] == [("c1", "Gate", False), ("c2", "Camera c2", True)]
    assert "login" not in r["settings"]["recorders"][0]  # the phone keeps the one it has
    assert len(state(owner)["sites"][0]["cameras"]) == 2


def test_replace_and_unlink_version_2(owner, svc, woken):
    a = Phone2(owner)
    at = f"/api/sites/{owner.site}/devices/{a.id}"
    rid = owner.post(at + "/recorders", json={"host": "192.168.0.11", "login": SEALED}).json()["id"]
    owner.post(at + "/cameras", json={"recorder": rid, "channels": [2]})
    cam = state(owner)["sites"][0]["cameras"][0]["id"]
    owner.patch(f"/api/sites/{owner.site}/cameras/{cam}", json={"label": "Gate"})
    a.beat()
    b = Phone2(owner, replaces=a.id, key="QkJC")
    b.live = False
    b.beat()
    assert b.settings["cameras"][0]["name"] == "Gate" and "login" not in b.settings["recorders"][0]
    assert view(owner, b)["recorders"][0]["needs_login"] is True
    a.beat()  # still watches
    owner.post(f"/api/sites/{owner.site}/devices/{b.id}/recorders", json={"id": rid, "host": "192.168.0.11", "login": SEALED})
    b.beat()
    b.live = True
    b.beat()
    r = a.c.post("/v1/heartbeat", json={"api": 2})
    assert (r.status_code, r.json()["reason"]) == (401, "replaced")
    cams = state(owner)["sites"][0]["cameras"]
    assert len(cams) == 1 and cams[0]["label"] == "Gate" and cams[0]["online"] and not cams[0]["lost"]
    b.beat()
    assert len(b.settings["cameras"]) == 1
    # Stolen: unlinked. The next phone starts with the same recorder and camera and needs only the login
    owner.delete(f"/api/sites/{owner.site}/devices/{b.id}")
    r = b.c.post("/v1/heartbeat", json={"api": 2})
    assert (r.status_code, r.json()["reason"]) == (401, "unlinked")
    c = Phone2(owner)
    c.beat()
    assert [x["name"] for x in c.settings["cameras"]] == ["Gate"] and view(owner, c)["recorders"][0]["needs_login"]
    c.beat()
    cams = state(owner)["sites"][0]["cameras"]
    assert len(cams) == 1 and not cams[0]["lost"] and cams[0]["online"]
    # The app is installed anew on it: another key, so the login is asked again
    owner.post(f"/api/sites/{owner.site}/devices/{c.id}/recorders", json={"id": rid, "host": "192.168.0.11", "login": SEALED})
    assert not view(owner, c)["recorders"][0]["needs_login"]
    c.beat(public_key="Q0ND")
    assert view(owner, c)["recorders"][0]["needs_login"]


def test_early_warnings(owner, svc, woken):
    contact(owner)
    p = Phone2(owner)
    power = {"key": "power", "level": "bad", "text": "The charger is unplugged. Battery 84%."}
    heat = {"key": "heat", "level": "warn", "text": "The phone is warm, 44 degrees."}
    p.beat(problems=[power, heat])
    p.beat(problems=[{**power, "text": "The charger is unplugged. Battery 80%."}, heat])
    assert sorted(told(owner)) == sorted([power["text"], heat["text"]])  # once each
    alerts = {a["text"]: a for a in state(owner)["alerts"]}
    assert alerts[power["text"]]["messages"] and not alerts[heat["text"]]["messages"]  # a warning stays in the app
    assert [x["key"] for x in view(owner, p)["problems"]] == ["power", "heat"]
    p.beat(problems=[{**heat, "level": "bad", "text": "The phone is hot."}])
    assert "The phone is hot." in told(owner) and "Solved: The charger is unplugged. Battery 80%." in told(owner)
    for _ in range(6):
        p.beat(problems=[power])
        p.beat()
    texts = [t for t in told(owner) if t.startswith("The charger is unplugged.")]
    assert len(texts) == 3 and sum("comes and goes" in t for t in texts) == 1
    assert len([t for t in told(owner) if t.startswith("Solved: The charger")]) == 3
    p.beat(stopped_for=900)
    assert "The app on realme was not running for 15 minutes. It runs again now." in told(owner)


def test_silent_version_2_phone(owner, svc, woken):
    p = Phone2(owner)
    now = time.time()
    p.beat(problems=[{"key": "power", "level": "bad", "text": "No charger power."}])
    svc.find_silent(now + 1100)
    assert not any("No word" in t for t in told(owner))
    svc.find_silent(now + 1240)
    svc.find_silent(now + 1900)
    lost = [t for t in told(owner) if "No word" in t]
    assert len(lost) == 1 and lost[0].startswith("No word from realme for 20 minutes") and lost[0].endswith("No charger power.")
    p.beat(stopped_for=0)
    assert any("Only the connection was away" in t for t in told(owner))
    p.beat(going_off=True)
    svc.find_silent(now + 9000)
    assert len([t for t in told(owner) if "No word" in t]) == 1 and any("being switched off" in t for t in told(owner))
    assert not view(owner, p)["online"]
    # Without changes it reports by the clock
    svc.store.put("device", {**svc.store.get("device", p.id), "busy_until": 0})
    assert 30 <= p.beat()["next_seconds"] <= 600


def test_codes_before_a_recorder_login_or_the_end_of_the_watch(svc, live, woken):
    mail, sms = live
    c = join(svc, live)
    p = Phone2(c)
    later(svc, c)
    at = f"/api/sites/{c.site}/devices/{p.id}"
    assert c.post(at + "/recorders", json={"host": "10.0.0.2", "login": SEALED}).json()["need"] == "verify"
    assert c.patch(at, json={"watching": False}).json()["need"] == "verify"
    assert c.patch(at, json={"watching": True}).status_code == 200
    assert c.post(at + "/commands", json={"type": "search"}).status_code == 200
