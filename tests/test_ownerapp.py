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


def agree(svc, email, phone="+919876543210"):
    """This person has said yes already."""
    key = f"a:{svc._account_by_email(email)[0]}"
    svc.store.put(key, {**svc.store.get(key, "account"), "agreed": [codes.digest(f"their_phone:{phone}")]})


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
    boss, c = door(svc), door(svc)
    assert c.post("/api/signup", json={"email": "x@x.in", "password": "long enough", "name": "X", "code": "tadoba-setup"}).status_code == 422
    open_admin(boss, "tadoba-setup")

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
    assert [c.get("/api/invites").status_code, c.post("/api/invites", json={"email": "z@x.in"}).status_code, c.delete(f"/api/invites/{iid}").status_code] == [401] * 3
    two, token2 = invite("two@x.in")
    boss.delete(f"/api/invites/{two}")
    assert c.post("/api/invited", json={"invite": token2}).status_code == 404
    three, token3 = invite("three@x.in")
    doc = svc.store.get("invite", three)
    assert token3.split("-", 1)[1] not in json.dumps(doc)  # only a hash is kept
    svc.store.put("invite", {**doc, "expires": time.time() - 1})
    assert c.post("/api/invited", json={"invite": token3}).status_code == 404
    assert {i["status"] for i in boss.get("/api/invites").json()["invites"]} == {"used", "cancelled", "expired"}


ADMIN = {"username": "Nagpur.Boss", "password": "a very long password"}


def otp(secret, late=0):
    return totp.code_at(secret, int(time.time() // 30) + late)


def open_admin(c, code):
    """The admin with its authenticator. Leaves the code of now unused."""
    got = c.post("/api/admin/begin", json={**ADMIN, "code": code})
    assert got.status_code == 200, got.text
    c.secret = got.json()["secret"]
    r = c.post("/api/admin/create", json={**ADMIN, "code": code, "secret": c.secret, "otp": otp(c.secret, -1)})
    assert r.status_code == 200, r.text
    c.recovery = r.json()["recovery"]
    c.id = c.cookies["watchdog_admin"].split(".")[0]


def test_admin_opens_once_with_the_setup_code(svc):
    c, other = door(svc), door(svc)
    assert c.post("/api/admin/begin", json={**ADMIN, "code": ""}).status_code == 403  # a server without a code has no admin
    svc.cfg.signup_code = "tadoba-setup"
    assert c.get("/api/config").json()["admin_setup"] and c.get("/admin").status_code == 200
    for wrong in ({"code": "guess"}, {"code": "tadoba-setup", "password": "too short"}, {"code": "tadoba-setup", "username": "a b"}, {"code": "tadoba-setup", "password": "nagpur.boss 123"}):
        assert c.post("/api/admin/begin", json={**ADMIN, **wrong}).status_code in (403, 422), wrong
    secret = c.post("/api/admin/begin", json={**ADMIN, "code": "tadoba-setup"}).json()["secret"]
    assert c.post("/api/admin/create", json={**ADMIN, "code": "tadoba-setup", "secret": secret, "otp": "000000"}).status_code == 422
    assert c.get("/api/config").json()["admin_setup"]  # nothing happened yet
    open_admin(c, "tadoba-setup")
    assert c.get("/api/admin/state").json()["account"]["name"] == "nagpur.boss"
    assert not c.get("/api/config").json()["admin_setup"]
    assert other.post("/api/admin/begin", json={**ADMIN, "code": "tadoba-setup"}).status_code == 403  # used up
    # It is no customer, and its cookie opens nothing of a customer
    assert c.get("/api/state").status_code == 401 and other.get("/api/admin/state").status_code == 401
    other.cookies.set("watchdog", c.cookies["watchdog_admin"])
    assert other.get("/api/state").status_code == 401
    # Everything lost: a new code on the server opens a new admin, and the old one is gone
    svc.cfg.signup_code = "second-code"
    assert c.get("/api/business").status_code == 200  # until somebody uses it, the old one works
    open_admin(other, "second-code")
    assert c.get("/api/admin/state").status_code == 401 and other.get("/api/business").status_code == 200


def test_admin_signs_in_and_finds_the_way_back(svc):
    svc.cfg.signup_code = "setup"
    c, new = door(svc), door(svc)
    open_admin(c, "setup")
    log_in = lambda **x: new.post("/api/admin/login", json={**ADMIN, "code": "", **x})
    assert {log_in().text, log_in(password="wrong", code=otp(c.secret)).text, log_in(username="nobody", code=otp(c.secret)).text}.__len__() == 1  # says not which part
    assert log_in(username="NAGPUR.boss", code=otp(c.secret)).status_code == 200
    assert log_in(code=otp(c.secret)).status_code == 401  # a code works once
    assert new.post("/api/login", json={"email": "nagpur.boss", "password": ADMIN["password"]}).status_code == 401  # not on the customers' page
    # Password lost
    forgot = {"username": "nagpur.boss", "recovery": c.recovery, "password": "another long password"}
    assert new.post("/api/admin/new-password", json={**forgot, "code": "000000"}).status_code == 401
    assert new.post("/api/admin/new-password", json={**forgot, "recovery": "AAAA-BBBB-CCCC-DDDD", "code": otp(c.secret, 1)}).status_code == 401
    r = new.post("/api/admin/new-password", json={**forgot, "code": otp(c.secret, 1)})
    assert r.status_code == 200 and c.get("/api/admin/state").status_code == 401
    # Authenticator lost
    lost = {"username": "nagpur.boss", "recovery": r.json()["recovery"], "password": "another long password"}
    assert new.post("/api/admin/new-phone", json={**lost, "recovery": c.recovery}).status_code == 401  # the old code is used up
    secret = new.post("/api/admin/new-phone", json=lost).json()["secret"]
    assert new.get("/api/admin/state").status_code == 200  # nothing changed so far
    r = new.post("/api/admin/new-phone", json={**lost, "secret": secret, "code": otp(secret)})
    assert r.status_code == 200 and r.json()["recovery"] != lost["recovery"]
    assert log_in(password="another long password", code=otp(c.secret, 1)).status_code == 401
    # Five wrong tries, also with the recovery code, then nothing works for a while
    for _ in range(5):
        log_in(password="wrong", code=otp(secret, 1))
    assert log_in(password="another long password", code=otp(secret, 1)).status_code == 401
    # A working day, then it ends
    account, sid, _ = new.cookies["watchdog_admin"].split(".")
    svc.store.put(f"a:{account}", {**svc.store.get(f"a:{account}", f"session-{sid}"), "ts": time.time() - 13 * 3600})
    assert new.get("/api/admin/state").status_code == 401


def test_admin_profile(us, svc):
    assert us.patch("/api/admin/me", json={"email": "me@b.in", "phone": "98765 43210"}).status_code == 200
    assert us.get("/api/admin/state").json()["account"]["phone"] == "+919876543210"
    assert us.post("/api/admin/password", json={"old": "wrong", "new": "yet another password"}).status_code == 422
    assert us.post("/api/admin/password", json={"old": ADMIN["password"], "new": "yet another password"}).status_code == 200
    assert us.post("/api/admin/recovery").json()["recovery"] != us.recovery
    secret = us.post("/api/admin/authenticator", json={}).json()["secret"]
    assert us.post("/api/admin/authenticator", json={"secret": secret, "code": "000000"}).status_code == 422
    assert us.post("/api/admin/authenticator", json={"secret": secret, "code": otp(secret)}).status_code == 200
    # Ten minutes later a change needs a code again
    sid = us.cookies["watchdog_admin"].split(".")[1]
    svc.store.put(f"a:{us.id}", {**svc.store.get(f"a:{us.id}", f"session-{sid}"), "proved": time.time() - 700})
    assert us.get("/api/business").status_code == 200
    r = us.post("/api/admin/recovery")
    assert r.json()["need"] == "verify" and list(r.json()["to"]) == ["app"]
    assert us.post("/api/verify", json={"ticket": r.json()["ticket"], "app": otp(secret, 1)}).status_code == 200
    assert us.post("/api/admin/recovery").status_code == 200
    assert us.post("/api/admin/logout").status_code == 200 and us.get("/api/admin/state").status_code == 401


def test_business_moves_from_the_customer_account_to_the_admin(owner, svc):
    """The live server of 2027-01-01: the operator was a customer account with a mark."""
    account = owner.cookies["watchdog"].split(".")[0]
    svc.store.put(f"a:{account}", {**svc.store.get(f"a:{account}", "account"), "staff": True, "phone": "+919876543210"})
    svc.store.put("system", {"id": "staff", "account": account})
    svc.store.put("system", {"id": "config", "values": {}, "keys": {}})
    svc.cfg.signup_code = "setup"
    svc._retire_staff()
    assert owner.get("/api/business").status_code == 401
    me = state(owner)
    assert me["account"]["free"] and me["sites"][0]["name"] == "Moharli"  # still signed in, nothing lost
    boss = door(svc)
    open_admin(boss, "setup")  # the code that was used for the first account opens the admin once
    assert boss.get("/api/admin/state").json()["account"]["email"] == "a@b.in"
    seen = boss.get("/api/business/customers").json()["customers"]
    assert [(c["email"], c["free"]) for c in seen] == [("a@b.in", True)]
    assert boss.get("/api/business/report").json()["now"]["income"] == 0


def test_guide_remembers_what_was_done(owner):
    s = state(owner)["sites"][0]
    assert not s["tested"] and not s["no_zones"]
    contact(owner)
    owner.post(f"/api/sites/{owner.site}/test-alert")
    owner.patch(f"/api/sites/{owner.site}", json={"no_zones": True})
    s = state(owner)["sites"][0]
    assert s["tested"] and s["no_zones"] and s["name"] == "Moharli"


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
    ids = {"site": owner.site, "device": s["devices"][0]["id"], "camera": s["cameras"][0]["id"], "contact": person, "alert": alert, "session": session, "customer": "0" * 16, "recorder": "r1", "invite": "0" * 16, "n": "0"}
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
    open_to_all = {"/api/config", "/api/signup", "/api/login", "/api/reset", "/api/invited", "/api/verify", "/api/verify/again", *(f"/api/admin/{x}" for x in ("begin", "create", "login", "new-password", "new-phone"))}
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
                ours = route.path.startswith(("/api/business", "/api/admin", "/api/invites"))
                assert r.status_code == (401 if ours else 404), (method, route.path, r.status_code)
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


def test_urgent_zone_alert_calls_again(owner, svc):
    contact(owner)
    contact(owner, "Meena", 2)
    code = owner.post(f"/api/sites/{owner.site}/link-code").json()["code"]
    phone = TestClient(owner.app)
    phone.headers["Authorization"] = "Bearer " + phone.post("/v1/link", json={"code": code, "api": 2}).json()["key"]
    d = state(owner)["sites"][0]["devices"][0]["id"]
    owner.post(f"/api/sites/{owner.site}/devices/{d}/cameras", json={"recorder": ""})
    at = f"/api/sites/{owner.site}/cameras/{state(owner)['sites'][0]['cameras'][0]['id']}"
    owner.patch(at, json={"zones": [{"id": "z1", "name": "the diesel tank", "watch": "stay", "points": [], "start": 0, "end": 0}]})

    def seen(text, **more):
        return detect(phone, camera="own-0", species="person", zone="z1", watch="stay", text=text, **more)

    first = seen("Someone is there")["id"]
    now = time.time()
    svc.tick(now)
    svc.tick(now + 95)  # the second person's turn has come
    assert owner.get(f"/api/alerts/{first}").json()["step"] == 2
    assert not seen("2 people are there", urgent=True)["new"]
    a = owner.get(f"/api/alerts/{first}").json()
    assert a["text"] == "2 people are there" and a["step"] == 1 and a["lead"] == a["photos"] - 1 == 1
    fresh = [m for m in a["messages"] if m["round"] == 1]
    assert fresh and {m["step"] for m in fresh} == {1} and all(m["status"] == "queued" for m in fresh)
    svc.tick()
    assert "URGENT ALERT: 2 people" in svc.channels["sms"].sent[-1].text
    count = len(owner.get(f"/api/alerts/{first}").json()["messages"])
    seen("Someone is there")  # not urgent: joins, and the urgent words stay
    seen("3 people are there", urgent=True)  # a phone that repeats itself does not ring without end
    a = owner.get(f"/api/alerts/{first}").json()
    assert a["text"] == "2 people are there" and len(a["messages"]) == count and a["repeats"] == 3
    svc.answer(owner.cookies["watchdog"].split(".")[0], first, "confirmed", "Ravi")
    assert not seen("3 people are there", urgent=True)["new"]  # they just saw the urgent one
    account = f"a:{owner.cookies['watchdog'].split('.')[0]}"
    a = svc.store.get(account, first)
    a.pop("urgent_at")
    svc.store.put(account, a)
    second = seen("3 people are there", urgent=True)  # they only saw the quiet one
    assert second["new"] and owner.get(f"/api/alerts/{second['id']}").json()["messages"]
    assert owner.get(f"/api/alerts/{first}").json()["status"] == "confirmed"
    assert owner.get("/api/alarm").json()["alert"]["id"] == second["id"]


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
    agree(svc, "a@b.in")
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
    assert {pk for pk, _ in account} == {"system", "device", "days"}
    assert all(set(d["by"]) == {"gone"} for d in svc.store.list("days", "day"))  # a count that belongs to nobody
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


# ---------------------------------------------------------------- our own area: settings, customers, reports, logs
TOKEN = "123456789:" + "A" * 35


@pytest.fixture
def us(svc):
    """The super admin."""
    svc.cfg.signup_code = "setup"
    c = door(svc)
    open_admin(c, "setup")
    assert c.patch("/api/admin/me", json={"email": "me@b.in"}).status_code == 200
    svc.cfg.signup_code = ""
    return c


@pytest.fixture
def customer(svc, us):
    c = door(svc)
    assert c.post("/api/signup", json={"email": "c@b.in", "password": "long enough", "name": "Ravi", "phone": "9876543210"}).status_code == 200
    c.site = c.post("/api/sites", json={"name": "Farm"}).json()["id"]
    c.id = svc._account_by_email("c@b.in")[0]
    return c


@pytest.fixture
def net(monkeypatch):
    """Stands in for every provider on the internet, and keeps what it was sent."""
    calls, answers = [], {}

    def fake(url, body, headers=None, auth=None, as_json=False, name=""):
        calls.append({"url": url, "body": body, "auth": auth, "headers": headers or {}})
        for part, answer in answers.items():
            if part in url:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        return {"result": {}}

    for m in ("channels", "payments", "codes"):
        monkeypatch.setattr(f"ownerapp.{m}.post", fake, raising=False)
    return calls, answers


def put(us, **values):
    return us.put("/api/business", json={"values": values})


def test_business_area_is_closed_to_customers(us, customer, svc):
    for route in all_routes(us.app):
        if route.path.startswith("/api/business"):
            for method in route.methods - {"HEAD"}:
                body = {"values": {"product_name": "X"}, "what": "pause", "on": True}
                r = customer.request(method, route.path.format(customer=us.id), json=body)
                assert r.status_code == 401, (method, route.path)
    assert svc.cfg.product_name == "WatchDog"
    assert us.post(f"/api/business/customers/{us.id}", json={"what": "delete", "value": "me@b.in"}).status_code == 404  # not ourselves


def test_keys_are_locked_and_never_shown(us, svc, net):
    _, answers = net
    answers["getMe"] = {"result": {"username": "our_bot"}}
    svc.cfg.public_url = "https://app.example"
    svc.cfg.config_key = "k" * 40
    r = put(us, telegram_token=TOKEN, razorpay_key_secret="very-secret", razorpay_key_id="rzp_1", gst_percent=18)
    assert r.status_code == 200, r.text
    assert r.json()["bot"] == "our_bot" and r.json()["live"]["telegram"] and r.json()["keys"]["telegram_token"]["set"]
    for shown in (r.text, us.get("/api/business").text, us.get("/api/config").text, json.dumps(svc.store.get("system", "config"))):
        assert TOKEN not in shown and "very-secret" not in shown
    again = Service(Settings(public_url="https://app.example", config_key="k" * 40), svc.store)
    assert again.cfg.telegram_token == TOKEN and again.cfg.gst_percent == 18 and again.channels["telegram"].live
    assert put(us, gst_percent=5).status_code == 200 and put(us, gst_percent=18).status_code == 200
    lost = Service(Settings(public_url="https://app.example", config_key="other"), svc.store)  # the key was changed
    assert lost.cfg.telegram_token == "" and not lost.channels["telegram"].live and lost.cfg.gst_percent == 18
    assert put(us, telegram_token="").json()["live"]["telegram"] is False  # taken out again
    svc.cfg.config_key = ""  # saved without a key of its own, then the server gets one
    put(us, telegram_token=TOKEN)
    assert Service(Settings(public_url="https://app.example", config_key="new"), svc.store).cfg.telegram_token == TOKEN


def test_wrong_settings_change_nothing(us, svc, net):
    _, answers = net
    svc.cfg.public_url = "https://app.example"
    answers["getMe"] = RuntimeError("Telegram refused (401): Unauthorized")
    before = us.get("/api/business").json()
    bad = [
        {"telegram_token": TOKEN}, {"telegram_token": "nonsense"}, {"gst_percent": 99}, {"call_provider": "nobody"}, {"payments": "razorpay"}, {"config_key": "x"}, {"store": "x"},
        {"sms_alert": "{what.__class__}"}, {"sms_alert": "{cfg}"}, {"site_app_url": "javascript:1"}, {"trial_plan": "none"}, {"plans_json": []}, {"cost_sms": "cheap"}, {},
        {"plans_json": [{"id": "basic", "name": "Basic", "price": 1, "cameras": 1, "alerts": 1}]},  # takes plans away from customers
    ]
    for values in bad:
        assert put(us, **values).status_code == 422, values
    after = us.get("/api/business").json()
    assert after == before and not svc.channels["telegram"].live


def test_plans_and_prices(us, customer, svc):
    plans = us.get("/api/business").json()["values"]["plans_json"]
    plans[0].update(price=349)
    plans[2]["hidden"] = True
    assert put(us, plans_json=[*plans, {"name": "Giant", "price": 9000, "cameras": 90, "alerts": 900}], gst_percent=18).status_code == 200
    shown = customer.get("/api/config").json()["plans"]
    assert [p["name"] for p in shown] == ["Basic", "Intermediate", "Giant"] and shown[0]["price"] == 349 and shown[0]["total"] == 411.82
    assert customer.post("/api/plan", json={"plan": "advance"}).status_code == 404
    assert customer.post("/api/plan", json={"plan": shown[2]["id"]}).status_code == 200


def test_every_provider_gets_what_it_wants(us, customer, svc, net):
    calls, _ = net
    svc.cfg.public_url = "https://app.example"
    customer.post("/api/phone", json={"phone": "9876543210"})
    us.patch("/api/admin/me", json={"email": "me@b.in", "phone": "9876500000"})
    put(us, call_provider="exotel", sms_provider="exotel", whatsapp_provider="meta", exotel_sid="ex1", exotel_key="k", exotel_token="t", exotel_from_number="080", exotel_flow="77",
        exotel_sms_from="WDOG", dlt_entity="1", dlt_message="2", meta_phone_id="55", meta_token="mt", meta_wa_message="note")
    for way in ("call", "sms", "whatsapp"):
        r = us.post("/api/business/test", json={"what": way})
        assert r.status_code == 200, r.text
    call, sms, wa = calls[-3:]
    assert "Calls/connect" in call["url"] and call["auth"] == ("k", "t") and call["body"]["From"] == "+919876500000"
    spoken = door(svc).get(f"/hooks/exotel?CustomField={call['body']['CustomField']}")
    assert spoken.status_code == 200 and "test" in spoken.text and door(svc).get("/hooks/exotel?CustomField=" + "0" * 32).status_code == 404
    assert sms["body"]["DltEntityId"] == "1" and sms["body"]["DltTemplateId"] == "2" and "This is a test" in sms["body"]["Body"]
    assert wa["url"].endswith("/55/messages") and wa["body"]["template"]["name"] == "note"
    put(us, call_provider="twilio", twilio_account_sid="AC1", twilio_auth_token="tt", twilio_from_number="+1555")
    us.post("/api/business/test", json={"what": "call"})
    assert "api.twilio.com" in calls[-1]["url"] and "Twiml" in calls[-1]["body"]
    assert us.post("/api/business/test", json={"what": "email"}).status_code == 422  # off


def hook(svc, update, secret=None):
    return door(svc).post("/hooks/telegram", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": svc.hook_secret() if secret is None else secret})


def private(user, **kw):
    return {"message": {"from": {"id": user, "first_name": "Ravi"}, "chat": {"id": user, "type": "private"}, **kw}}


def test_telegram_from_the_link_to_the_answer(us, customer, svc, net):
    calls, answers = net
    answers["getMe"] = {"result": {"username": "our_bot"}}
    svc.cfg.public_url = "https://app.example"
    assert put(us, telegram_token=TOKEN).status_code == 200
    me = customer.post(f"/api/sites/{customer.site}/contacts", json={"name": "Ravi", "channels": ["telegram"]})
    assert me.status_code == 200, me.text
    url = customer.post(f"/api/sites/{customer.site}/contacts/{me.json()['id']}/telegram").json()["url"]
    start = url.split("start=")[1]
    assert url.startswith("https://t.me/our_bot?start=") and len(start) <= 64
    assert hook(svc, private(7, text="/start " + start), secret="wrong").status_code == 404
    hook(svc, private(7, text="/start " + start[:-1] + ("0" if start[-1] != "0" else "1")))
    who = lambda: state(customer)["sites"][0]["contacts"][0]
    assert not who().get("telegram")
    hook(svc, private(7, text="/start " + start))
    assert who()["telegram"] == 7
    hook(svc, private(8, text="/start " + start))  # the link was passed on
    assert who()["telegram"] == 7 and "already" in calls[-1]["body"]["text"]
    phone = link(customer)
    beat(phone, "c1")
    n = len(calls)
    alert = detect(phone)["id"]
    svc.tick()
    sent = [c for c in calls[n:] if "sendPhoto" in c["url"]]
    assert len(sent) == 1 and JPEG in sent[0]["body"]
    data = "n" + customer.id + alert.removeprefix("alert-") + who()["id"]
    assert data.encode() in sent[0]["body"]
    press = lambda user: hook(svc, {"callback_query": {"id": "q", "from": {"id": user}, "data": data, "message": {"message_id": 1, "chat": {"id": user}}}})
    press(8)
    assert state(customer)["alerts"][0]["status"] == "open"
    press(7)
    assert state(customer)["alerts"][0]["status"] == "false" and state(customer)["alerts"][0]["closed_by"] == "Ravi"
    # Codes: only for the number that the person's own Telegram shows
    put(us, phone_codes="telegram")
    hook(svc, private(9, contact={"user_id": 1, "phone_number": "919876543210"}))
    assert svc.chat_of("+919876543210") == ""
    hook(svc, private(9, contact={"user_id": 9, "phone_number": "919876543210"}))
    r = customer.post("/api/phone", json={"phone": "9876543210"})
    assert r.json()["need"] == "verify" and not r.json()["failed"] and calls[-1]["body"]["chat_id"] == 9


def test_payment_once_and_what_stops_without_it(us, customer, svc, net):
    calls, answers = net
    svc.cfg.public_url = "https://app.example"
    assert put(us, payments="razorpay", razorpay_key_id="k", razorpay_key_secret="s", razorpay_webhook_secret="hook", gst_percent=18).status_code == 200
    assert state(customer)["billing"]["state"] == "paid" and state(customer)["billing"]["trial"]
    answers["payment_links"] = {"id": "plink_1", "short_url": "https://rzp.io/x"}
    assert customer.post("/api/plan", json={"plan": "basic"}).json()["pay"] == "https://rzp.io/x"
    ref = calls[-1]["body"]["reference_id"]
    assert calls[-1]["body"]["amount"] == 35282 and state(customer)["account"]["plan"] == "intermediate"
    answers["payment_links"] = {"status": "created", "reference_id": ref, "amount_paid": 0}
    door(svc).get(f"/paid?razorpay_payment_link_reference_id={ref}&razorpay_payment_link_status=paid", follow_redirects=False)
    assert state(customer)["account"]["plan"] == "intermediate"  # only said so
    answers["payment_links"] = {"status": "paid", "reference_id": ref, "amount_paid": 35282}
    body = json.dumps({"payload": {"payment_link": {"entity": {"reference_id": ref}}}})
    import hashlib
    import hmac

    sign = hmac.new(b"hook", body.encode(), hashlib.sha256).hexdigest()
    assert door(svc).post("/hooks/razorpay", content=body, headers={"X-Razorpay-Signature": "0" * 64}).status_code == 404
    for _ in range(2):
        assert door(svc).post("/hooks/razorpay", content=body, headers={"X-Razorpay-Signature": sign}).status_code == 200
    s = state(customer)
    assert s["account"]["plan"] == "basic" and len(s["payments"]) == 1 and 29 * 86400 < s["billing"]["until"] - time.time() < 31 * 86400
    assert us.get("/api/business/report").json()["sum"]["income"] == 352.82
    # Two months later nothing was paid: what costs money stops, the free ways go on
    put(us, sms_provider="twilio", twilio_account_sid="AC1", twilio_auth_token="tt", twilio_from_number="+1555")
    account = svc._account(customer.id)
    svc.store.put(f"a:{customer.id}", {**account, "paid_until": time.time() - 8 * 86400})
    agree(svc, "c@b.in")
    contact(customer, channels=("sms",))
    phone = link(customer)
    beat(phone, "c1")
    detect(phone)
    svc.tick()
    assert state(customer)["billing"]["state"] == "over" and "not paid" in state(customer)["alerts"][0]["messages"][0]["error"]
    assert us.post(f"/api/business/customers/{customer.id}", json={"what": "days", "value": "10"}).status_code == 200
    assert state(customer)["billing"]["state"] == "paid"


def test_customers_are_seen_without_private_things_and_controlled(us, customer, svc):
    phone = link(customer)
    beat(phone, "c1")
    phone.post("/v1/camera-photo?camera=c1", content=JPEG)
    contact(customer, name="Secret Guard", phone="9999900000")
    detect(phone)
    seen = us.get("/api/business/customers").json()["customers"]
    assert [(c["email"], c["phones"], c["cameras"], c["alerts"]) for c in seen] == [("c@b.in", 1, 1, 1)]
    one = us.get(f"/api/business/customers/{customer.id}")
    assert one.json()["sites"][0]["people"] == 1
    for text in (one.text, json.dumps(seen)):
        assert "98765" not in text and "99999" not in text and "Secret Guard" not in text and "password" not in text
    do = lambda what, value="": us.post(f"/api/business/customers/{customer.id}", json={"what": what, "value": value})
    assert do("plan", "advance").status_code == 200 and state(customer)["account"]["plan"] == "advance"
    assert do("pause").status_code == 200 and customer.get("/api/state").status_code == 401
    log_in = {"email": "c@b.in", "password": "long enough"}
    assert customer.post("/api/login", json=log_in).status_code == 403
    assert customer.post("/api/login", json={**log_in, "password": "wrong one!"}).status_code == 401  # says nothing to strangers
    beat(phone, "c1")
    detect(phone, species="tiger")
    svc.tick()
    assert svc.alerts(customer.id)[0]["status"] == "paused" and svc.alerts(customer.id)[0]["messages"] == []
    assert do("resume").status_code == 200 and customer.post("/api/login", json=log_in).status_code == 200
    assert do("delete", "someone@b.in").status_code == 422
    assert do("delete", "c@b.in").status_code == 200 and customer.get("/api/state").status_code == 401
    assert us.get("/api/business/customers").json()["customers"] == []
    report = us.get("/api/business/report").json()
    assert report["sum"]["alerts"] == 2 and "c@b.in" not in json.dumps(report)  # counted, but nobody's any more
    assert [d["what"] for d in report["deeds"]][:3] == ["delete", "resume", "pause"]


def test_report_and_forecast(us, customer, svc):
    phone = link(customer)
    beat(phone, "c1")
    a, b = detect(phone)["id"], detect(phone, species="tiger")["id"]
    for answer in ("false", "confirmed", "confirmed"):
        customer.post(f"/api/alerts/{a}", json={"answer": answer})
    customer.post(f"/api/alerts/{b}", json={"answer": "false"})
    now = time.time()
    device = svc.store.list("device", "device")[0]
    svc.store.put("device", {**device, "silent": True, "last_seen": now - 7200})
    beat(phone, "c1")
    r = us.get("/api/business/report").json()
    assert (r["sum"]["alerts"], r["sum"]["confirmed"], r["sum"]["false"], r["sum"]["down_hours"]) == (2, 1, 1, 2.0)
    assert len(r["days"]) == 30 and not r["forecast"]["enough"] and "months" not in r["forecast"]
    svc._up_since = now - 600
    svc.meter(now)
    azure = us.get("/api/business/report").json()["forecast"]["azure"]
    assert azure["hours"] == 5.0 and azure["requests"] > 0
    put(us, cost_sms="0.25")
    svc.count(customer.id, test_sms=100, test_call=3)
    for i in range(40):  # one more customer every second day
        day = now - i * 86400
        svc._count("day-" + __import__("ownerapp.logs", fromlist=["x"]).day_of(day), "", {}, size={"customers": 30 - i // 2})
    f = svc.forecast({"customers": 30, "income": 6000, "phones": 30}, now)
    assert f["enough"] and [m["likely"] for m in f["months"]] == pytest.approx([45, 60, 75], abs=2) and f["months"][0]["low"] < 45 < f["months"][0]["high"]
    assert f["cost"] == 25 and f["cost_unknown"] == ["call"]


def test_logs_hold_nothing_private(us, customer, svc):
    from ownerapp.logs import scrub

    dirty = "Failed for ravi@b.in at rtsp://admin:pass@192.168.0.11:554/x from 192.168.0.11 call +91 98765 43210 key 8f3a9c0d1e2f3a4b5c6d at RtspSource.kt:156"
    clean = scrub(dirty)
    assert "RtspSource.kt:156" in clean and not any(x in clean for x in ("ravi", "pass", "192.168", "98765", "8f3a"))
    phone = link(customer)
    log = [{"id": "a", "ts": 1, "kind": "crash", "text": dirty, "n": 2}, {"id": "b", "kind": "stats", "data": {"checks": 100, "check_ms": 400, "temp_max": 41, "x": 5, "battery_min": "no"}}, "junk", {"id": "c", "kind": "odd", "text": "x"}]
    for _ in range(2):  # our first answer got lost
        assert phone.post("/v1/heartbeat", json={"api": 2, "log": log, "phone": {"model": "realme P1 5G"}, "app_version": "0.4"}).status_code == 200
    customer.post("/api/log", json={"text": "TypeError at app.js:10"})
    try:
        raise ValueError("ravi@b.in")
    except ValueError:
        from ownerapp.web import Catcher

        record = __import__("logging").getLogger("ownerapp.x").makeRecord("x", 40, "f", 1, "Alert %s failed", ("ravi@b.in",), __import__("sys").exc_info())
        Catcher(svc).emit(record)
    text = us.get("/api/business/logs").text
    got = json.loads(text)
    assert sorted((e["source"], e["n"], e["customers"]) for e in got["entries"]) == [("server", 1, 0), ("site phone", 2, 1), ("web app", 1, 1)]
    assert got["phones"] == [{"model": "realme P1 5G", "version": "0.4", "phone_days": 1, "check_ms": 400, "checks": 100, "temp_max": 41}]
    assert "ravi" not in text and customer.id not in text
    for i in range(400):
        svc.note("web app", "error", f"Error {chr(65 + i % 26)}{chr(65 + i // 26)}")
    svc.save_notes(time.time())
    assert len(svc.store.list("log", "log")) <= 302


def test_summary_for_suggestions_is_read_only_and_nameless(us, customer, svc):
    assert us.get("/v1/summary").status_code == 404
    key = us.post("/api/business/summary-key", json={"on": True}).json()["key"]
    r = us.get("/v1/summary", headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200 and r.json()["now"]["customers"] == 1
    for private_thing in ("c@b.in", "Ravi", "Farm", customer.id, "me@b.in"):
        assert private_thing not in r.text
    assert us.get("/api/business").json()["summary"] and key not in us.get("/api/business").text
    us.post("/api/business/summary-key", json={"on": False})
    assert us.get("/v1/summary", headers={"Authorization": f"Bearer {key}"}).status_code == 404


def test_camera_test_and_lock(owner, svc, woken):
    code = owner.post(f"/api/sites/{owner.site}/link-code").json()["code"]
    phone = TestClient(owner.app)
    phone.headers["Authorization"] = "Bearer " + phone.post("/v1/link", json={"code": code, "api": 2}).json()["key"]
    d = state(owner)["sites"][0]["devices"][0]["id"]
    at = f"/api/sites/{owner.site}/devices/{d}"
    owner.post(at + "/cameras", json={"recorder": ""})
    beat(phone, api=2, rev=0, cameras=[{"id": "own-0", "name": "x", "state": "live"}])
    beat(phone, api=2, rev=0, load_test=True, cameras=[{"id": "own-0", "name": "x", "state": "connecting"}])
    s = state(owner)["sites"][0]
    assert s["cameras"][0]["state"] == "live" and s["devices"][0]["load_test"] and s["devices"][0]["lock"]
    owner.patch(at, json={"lock": False})
    assert beat(phone, api=2, rev=0)["settings"]["lock"] is False


def test_zones_for_theft(owner, svc, woken):
    code = owner.post(f"/api/sites/{owner.site}/link-code").json()["code"]
    phone = TestClient(owner.app)
    phone.headers["Authorization"] = "Bearer " + phone.post("/v1/link", json={"code": code, "api": 2}).json()["key"]
    d = state(owner)["sites"][0]["devices"][0]["id"]
    owner.post(f"/api/sites/{owner.site}/devices/{d}/cameras", json={"recorder": ""})
    at = f"/api/sites/{owner.site}/cameras/{state(owner)['sites'][0]['cameras'][0]['id']}"
    zone = {"id": "z1", "name": "the diesel tank", "watch": "stay", "points": [[0.4, 0.5], [0.6, 0.5], [0.6, 0.8]], "start": 0, "end": 0, "seconds": 20}
    for wrong in ({"points": [[0, 0], [1, 1]]}, {"points": [[0, 0], [1, 1], [2, 1]]}, {"name": "<b>"}, {"name": " "}, {"watch": "steal"}, {"id": "a b"}, {"seconds": 1}):
        assert owner.patch(at, json={"zones": [{**zone, **wrong}]}).status_code == 422, wrong
    assert owner.patch(at, json={"zones": [zone, zone]}).status_code == 422
    assert "zones" not in beat(phone, api=2, rev=0)["settings"]["cameras"][0]  # as before for a camera without zones
    gate = {**zone, "id": "z2", "name": "the gate", "watch": "enter", "points": []}
    assert owner.patch(at, json={"zones": [zone, gate]}).status_code == 200
    sent = beat(phone, api=2, rev=0, can=["zones"])["settings"]["cameras"][0]["zones"]
    assert sent == [zone, gate] and state(owner)["sites"][0]["devices"][0]["can"] == ["zones"]
    contact(owner)
    svc.pusher.send = lambda endpoint: None  # the app alarm is on, and still nobody waits for it
    svc.store.put(f"a:{owner.cookies['watchdog'].split('.')[0]}", {"id": "push-1", "kind": "push", "ts": time.time(), "endpoint": "x"})
    said = "Someone has been at the diesel tank for 20 seconds"
    first = detect(phone, camera="own-0", species="person", zone="z1", watch="stay", text=said)
    again = detect(phone, camera="own-0", species="person", zone="z1", watch="stay", text=said)
    other = detect(phone, camera="own-0", species="person", zone="z2", watch="enter", text="Someone is at the gate")
    gone = detect(phone, camera="own-0", species="vehicle", zone="z9", watch="parked", text="A vehicle is gone")
    assert [x["new"] for x in (first, again, other, gone)] == [True, False, True, False]
    alerts = {a["zone"]: a for a in state(owner)["alerts"]}
    assert set(alerts) == {"z1", "z2"} and alerts["z1"]["repeats"] == 1
    assert alerts["z1"]["messages"][0]["channel"] == "call"  # at once
    svc.tick()
    text = svc.channels["sms"].sent[0].text
    assert said in text and "Person" not in text
    link_page = owner.get("/a/" + text.rsplit("/a/", 1)[1]).text
    assert said in link_page
    minute = (int(time.time()) // 60 + 330) % 1440  # the site is in India
    owner.patch(at, json={"zones": [{**zone, "start": (minute + 60) % 1440, "end": (minute + 120) % 1440}]})
    assert not detect(phone, camera="own-0", species="person", zone="z1", watch="stay", text=said, uid="outside-hours")["new"]


# ---------------------------------------------------------------- customers who need nobody's help
def their_codes(svc, mail):
    svc.codes.senders |= {"their_email": codes.Agree(mail, "email", "WatchDog")}


def test_anyone_opens_an_account_with_a_code_to_the_email(svc):
    svc.cfg.signup_code = "setup"
    c = door(svc)
    me = {"email": "a@b.in", "password": "long enough", "name": "Asha", "phone": "98765 43210"}
    assert c.get("/api/config").json()["invite"] and c.post("/api/signup", json=me).status_code == 422  # no email sender, no check
    mail, _ = go_live(svc)
    svc.codes.senders["phone"] = None
    assert not c.get("/api/config").json()["invite"]
    r = c.post("/api/signup", json=me)
    got, ticket = prove(c, r, email="000000")
    assert got.status_code == 422 and c.post("/api/signup", json=me, headers=ticket).status_code == 403
    r = c.post("/api/signup", json=me)
    _, ticket = prove(c, r, email=mail.code())
    assert c.post("/api/signup", json=me, headers=ticket).status_code == 200
    assert state(c)["account"]["email_ok"] and not state(c)["account"]["phone_ok"]
    # Somebody tries the same address: it looks like a new one, and only the mailbox hears about it
    sent, other = len(mail.sent), door(svc)
    r2 = other.post("/api/signup", json=me)
    assert r2.status_code == 403 and {**r2.json(), "ticket": ""} == {**r.json(), "ticket": ""}
    assert len(mail.sent) == sent + 1 and "already have an account" in mail.sent[-1].subject
    got, _ = prove(other, r2, email="123456")
    assert got.status_code == 422
    # The admin can close it, and there is a limit for a day
    svc.cfg.open_signup = ""
    assert other.post("/api/signup", json={**me, "email": "n@b.in"}).status_code == 422
    svc.cfg.open_signup, svc.cfg.signups_per_day = "yes", 1
    assert other.post("/api/signup", json={**me, "email": "n@b.in"}).status_code == 429


def test_nobody_is_written_to_or_called_without_their_yes(owner, svc):
    mail, _ = go_live(svc)
    their_codes(svc, mail)
    guard = {"name": "Guard", "email": "guard@x.in", "step": 1, "channels": ["email"]}
    url = f"/api/sites/{owner.site}/contacts"
    r = owner.post(url, json=guard)
    assert r.json()["to"] == {"their_email": "g•••@x.in"} and not state(owner)["sites"][0]["contacts"]
    code = mail.sent[-1].text.split("code: ")[1][:6]
    assert mail.sent[-1].email == "guard@x.in" and "Somebody wants" in mail.sent[-1].text
    _, ticket = prove(owner, r, their_email=code)
    assert owner.post(url, json={**guard, "email": "other@x.in"}, headers=ticket).status_code == 403  # a yes is for one address
    made = owner.post(url, json=guard, headers=ticket)
    assert made.status_code == 200
    assert owner.put(f"{url}/{made.json()['id']}", json={**guard, "name": "Night guard"}).status_code == 200  # asked once
    # A way that was connected after the person was added: silent until they agree, and the owner sees it
    svc.channels["email"] = DryChannel()
    late = owner.post(url, json={**guard, "email": "late@x.in"}).json()["id"]
    svc.channels["email"] = mail
    assert {c["id"]: c["unsure"] for c in state(owner)["sites"][0]["contacts"]}[late] == ["email"]
    before = len(mail.sent)
    owner.post(f"/api/sites/{owner.site}/test-alert")
    svc.tick()
    assert [m.email for m in mail.sent[before:]] == ["guard@x.in"]
    assert any("not confirmed" in m["error"] for m in state(owner)["alerts"][0]["messages"])


def test_own_proved_address_is_not_asked_again(svc, live):
    c = join(svc, live)
    their_codes(svc, live[0])
    assert c.post(f"/api/sites/{c.site}/contacts", json={"name": "Asha", "email": "a@b.in", "channels": ["email"], "step": 1}).status_code == 200


def test_site_app_is_given_to_signed_in_owners_only(owner, svc, us, monkeypatch):
    import io
    import urllib.request

    assert owner.post("/api/site-app").status_code == 422 and not state(owner)["site_app"]
    seen = []

    def answer(url):
        def fake(req, timeout):
            seen.append(req.full_url)
            r = io.BytesIO(b"PK")
            r.url = url
            return r
        return fake

    monkeypatch.setattr(urllib.request, "urlopen", answer("https://accounts.google.com/signin"))
    shared = "https://drive.google.com/file/d/1AbCdEfGhIjKlMn/view?usp=sharing"
    r = put(us, site_app_url=shared)
    assert r.status_code == 422 and "Anyone with the link" in r.text and not svc.cfg.site_app_url
    monkeypatch.setattr(urllib.request, "urlopen", answer("https://drive.google.com/uc"))
    assert put(us, site_app_url=shared).status_code == 200
    file = "https://drive.google.com/uc?export=download&id=1AbCdEfGhIjKlMn"
    assert svc.cfg.site_app_url == file == seen[-1]
    nobody = door(svc)
    assert "drive.google" not in nobody.get("/api/config").text + owner.get("/api/state").text and nobody.post("/api/site-app").status_code == 401
    link = owner.post("/api/site-app").json()["url"].removeprefix("http://test")
    assert "Download the site app" in nobody.get(link).text
    assert nobody.get(link + "/app", follow_redirects=False).headers["location"] == file
    assert nobody.get("/get/AAAAAAAAAAAA").status_code == 404
    assert nobody.get("/get/AAAAAAAAAAAA/app", follow_redirects=False).headers["location"] == "/get/AAAAAAAAAAAA"


def test_back_in_with_email_and_authenticator_and_a_new_recovery_code(svc, live):
    c = join(svc, live)
    mail, _ = live
    new = c.post("/api/recovery").json()["recovery"]
    assert new != c.recovery
    secret = c.post("/api/two-step/start").json()["secret"]
    c.post("/api/two-step/on", json={"code": otp(secret)})
    svc.codes.senders["phone"] = None
    d = door(svc)
    want = {"email": "a@b.in", "password": "another long one"}
    r = d.post("/api/reset", json=want)
    assert r.json()["to"] == {"email": "", "app": ""}
    assert {**d.post("/api/reset", json={**want, "email": "nobody@b.in"}).json(), "ticket": ""} == {**r.json(), "ticket": ""}
    got, _ = prove(d, r, email=mail.code(), recovery=c.recovery)
    assert got.status_code == 422  # the old recovery code
    got, ticket = prove(d, r, email=mail.code(), app=otp(secret, 1))
    assert got.status_code == 200 and d.post("/api/reset", json=want, headers=ticket).status_code == 200


def test_gmail_needs_only_the_address_and_the_app_password(us, svc, monkeypatch):
    from ownerapp.channels import EmailChannel

    monkeypatch.setattr(EmailChannel, "check", lambda self: None)
    me = {"smtp_user": "shop@gmail.com", "smtp_password": "abcd efgh ijkl mnop"}
    assert "16 letters" in put(us, **{**me, "smtp_password": "Normal-Pass1"}).text
    assert "app password too" in put(us, smtp_user="shop@gmail.com").text
    assert put(us, smtp_host="a@other.in", smtp_user="a@other.in", smtp_password="x").status_code == 422
    assert put(us, **me).status_code == 200
    c = svc.cfg
    assert (c.smtp_host, c.smtp_port, c.smtp_from, c.smtp_password) == ("smtp.gmail.com", 587, "shop@gmail.com", "abcdefghijklmnop")
    # The browser put the address into the box of the server
    assert put(us, smtp_host="shop@gmail.com", smtp_from="shop@gmail.com").status_code == 200 and c.smtp_host == "smtp.gmail.com"
    assert put(us, smtp_user="a@other.in", smtp_host="mail.other.in", smtp_password="any thing").status_code == 200 and c.smtp_password == "any thing"
    assert put(us, smtp_user="", smtp_host="", smtp_from="", smtp_password="").status_code == 200 and not svc.channels["email"].live


def test_mail_errors_name_the_part_that_failed(us, svc, monkeypatch):
    import smtplib
    import socket

    from ownerapp.channels import EmailChannel

    me = {"smtp_user": "\u200bshop@gmail.com\xa0", "smtp_password": "abcd\xa0efgh\u202fijkl mnop"}
    for error, text in ((smtplib.SMTPAuthenticationError(535, b"no"), "refused the address or the app password"), (socket.gaierror(), "no mail server with the name"),
                        (TimeoutError(), "could not be reached (TimeoutError)"), (smtplib.SMTPServerDisconnected(), "answered, but the sign-in"), (UnicodeEncodeError("ascii", "x", 0, 1, ""), "by hand")):
        def fail(self, error=error):
            raise error
        monkeypatch.setattr(EmailChannel, "check", fail)
        assert text in put(us, **me).text and not svc.channels["email"].live
    # One that was saved with such spaces by an earlier version, with the box left empty
    doc = {"id": "config", "values": {}, "keys": {"smtp_password": {"box": svc._lock_up("smtp_password", me["smtp_password"]), "at": 1}}}
    svc.store.put("system", doc)
    svc.use_config(doc)
    monkeypatch.setattr(EmailChannel, "check", lambda self: None)
    assert put(us, smtp_user="shop@gmail.com", smtp_host="smtp.gmail.com").status_code == 200
    assert svc.cfg.smtp_password == "abcdefghijklmnop" and svc.cfg.smtp_user == "shop@gmail.com"
