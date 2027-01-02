"""HTTP: the owner app and its JSON calls (/api), what site phones send (/v1), and the page behind an alert link (/a)."""

import hmac
import html
import json
import logging
import re
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

import segno
from fastapi import Depends, FastAPI, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, ValidationError

from ownerapp import __version__
from ownerapp.logs import Catcher
from ownerapp.service import PAUSES, SESSION_SECONDS, TRUST_SECONDS, NotFound, Problem, Service, Worker, headline
from ownerapp.settings import Settings
from ownerapp.superadmin import ADMIN_SECONDS

log = logging.getLogger(__name__)
WEB = Path(__file__).parent / "web"
COOKIE = "watchdog"
ADMIN_COOKIE = "watchdog_admin"
DEVICE_COOKIE = "watchdog_device"  # says that the codes were given on this device before; worth nothing without the password
MAX_PHOTO_BYTES = 2_000_000
MAX_BODY = 3 * MAX_PHOTO_BYTES + 100_000
TYPES = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".woff2": "font/woff2", ".webmanifest": "application/manifest+json"}

Short = Annotated[str, Field(max_length=100)]
Text = Annotated[str, Field(max_length=200)]


class Signup(BaseModel):
    email: Text
    password: Text
    name: Short
    phone: Annotated[str, Field(max_length=25)] = ""
    invite: Annotated[str, Field(max_length=120)] = ""


class Login(BaseModel):
    email: Text
    password: Text
    code: Annotated[str, Field(max_length=12)] = ""


class Code(BaseModel):
    code: Short


Otp = Annotated[str, Field(max_length=12)]
Key = Annotated[str, Field(max_length=40)]


class AdminNew(BaseModel):
    code: Short
    username: Short
    password: Text


class AdminCreate(AdminNew):
    secret: Key
    otp: Otp


class AdminLogin(BaseModel):
    username: Short
    password: Text
    code: Otp


class AdminPassword(BaseModel):
    username: Short
    recovery: Short
    code: Otp
    password: Text


class AdminPhone(BaseModel):
    username: Short
    recovery: Short
    password: Text
    secret: Key = ""
    code: Otp = ""


class AdminMe(BaseModel):
    email: Annotated[str, Field(max_length=200)] = ""
    phone: Annotated[str, Field(max_length=25)] = ""


class AdminKey(BaseModel):
    secret: Key = ""
    code: Otp = ""


class Token(BaseModel):
    invite: Annotated[str, Field(max_length=120)]


class InviteIn(BaseModel):
    email: Text
    note: Short = ""


class LinkFor(BaseModel):
    replaces: Annotated[str, Field(max_length=40)] = ""


class Reset(BaseModel):
    email: Text
    recovery: Short = ""
    password: Text


class Password(BaseModel):
    old: Text
    new: Text


class Ticket(BaseModel):
    ticket: Annotated[str, Field(min_length=20, max_length=80)]


class Typed(Ticket):
    email: Annotated[str, Field(max_length=12)] = ""
    phone: Annotated[str, Field(max_length=12)] = ""
    app: Annotated[str, Field(max_length=12)] = ""
    their_email: Annotated[str, Field(max_length=12)] = ""
    their_phone: Annotated[str, Field(max_length=12)] = ""
    recovery: Annotated[str, Field(max_length=40)] = ""


class NewEmail(BaseModel):
    email: Text
    password: Text


class NewPhone(BaseModel):
    phone: Annotated[str, Field(max_length=25)]


class Name(BaseModel):
    name: Short


class DeleteMe(BaseModel):
    password: Text


class SiteIn(BaseModel):
    name: Short
    timezone: Short = "Asia/Kolkata"


class SiteEdit(BaseModel):
    name: Short | None = None
    pause: int | None = None
    no_zones: bool | None = None


Share = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class Zone(BaseModel):
    """A place in the picture. Corners are shares of its width and height; none = the whole picture."""

    id: Annotated[str, Field(max_length=20, pattern=r"^[A-Za-z0-9_-]+$")]
    name: Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[^\x00-\x1f<>]+$")]
    watch: Literal["enter", "stay", "parked"]
    points: list[tuple[Share, Share]] = Field([], max_length=12)
    start: int = Field(0, ge=0, lt=1440)
    end: int = Field(0, ge=0, lt=1440)
    seconds: int = Field(30, ge=5, le=3600)


class CameraEdit(BaseModel):
    zones: list[Zone] | None = Field(None, max_length=8)
    label: Short | None = None
    active: bool | None = None
    animals: bool | None = None
    people: bool | None = None
    start: int | None = Field(None, ge=0, lt=1440)
    end: int | None = Field(None, ge=0, lt=1440)


class Contact(BaseModel):
    name: Short
    phone: Annotated[str, Field(max_length=25)] = ""
    email: Text = ""
    step: int = Field(1, ge=1, le=5)
    channels: list[Literal["telegram", "call", "whatsapp", "sms", "email"]]


class Answer(BaseModel):
    answer: Literal["confirmed", "false"]


class Plan(BaseModel):
    plan: Short


class Values(BaseModel):
    values: dict[Annotated[str, Field(max_length=40)], str | int | list[dict]] = Field(max_length=80)


class Do(BaseModel):
    what: Literal["pause", "resume", "plan", "days", "sign-out", "delete"]
    value: Text = ""


class Trouble(BaseModel):
    text: Annotated[str, Field(max_length=300)]


class On(BaseModel):
    on: bool


class What(BaseModel):
    what: Annotated[str, Field(max_length=20)]


class Push(BaseModel):
    endpoint: Annotated[str, Field(max_length=1000)]


class Link(BaseModel):
    code: Annotated[str, Field(max_length=20)]
    device_name: Short = ""
    app_version: Annotated[str, Field(max_length=40)] = ""
    api: int = Field(1, ge=1, le=99)
    public_key: Annotated[str, Field(max_length=600, pattern=r"^[A-Za-z0-9+/=]*$")] = ""


Id = Annotated[str, Field(max_length=40, pattern=r"^[A-Za-z0-9_-]*$")]
Word = Annotated[str, Field(max_length=40)]


class PhoneCamera(BaseModel):
    id: Annotated[str, Field(max_length=40)] = ""
    name: Annotated[str, Field(min_length=1, max_length=100)]
    online: bool = True
    on: bool = True
    channel: int | None = Field(None, ge=0, le=1000)
    state: Word | None = None
    check_seconds: float | None = Field(None, ge=0, le=100_000, allow_inf_nan=False)
    behind: bool = False


class PhoneRecorder(BaseModel):
    id: Id
    state: Word = ""
    brand: Word = ""
    channels: list[Annotated[int, Field(ge=0, le=1000)]] = Field([], max_length=64)


class Found(BaseModel):
    host: Short
    brand: Word = ""
    name: Short = ""
    channels: int | None = Field(None, ge=0, le=1000)


class Health(BaseModel):
    key: Annotated[str, Field(min_length=1, max_length=60)]
    level: Literal["warn", "bad"]
    since: float = Field(0, allow_inf_nan=False)
    text: Annotated[str, Field(max_length=300)]


class Result(BaseModel):
    id: Id
    ok: bool
    text: Annotated[str, Field(max_length=500)] = ""


class LocalRecorder(BaseModel):
    id: Annotated[Id, Field(min_length=1)]
    brand: Word = ""
    host: Short = ""


class LocalCamera(BaseModel):
    id: Annotated[Id, Field(min_length=1)]
    recorder: Id = ""
    channel: int = Field(0, ge=0, le=1000)
    name: Annotated[str, Field(min_length=1, max_length=100)]
    on: bool = True
    animals: bool = True
    people: bool = True
    start: int = Field(0, ge=0, lt=1440)
    end: int = Field(0, ge=0, lt=1440)
    seconds: int = Field(0, ge=0, le=3600)


class Local(BaseModel):
    recorders: list[LocalRecorder] = Field([], max_length=64)
    cameras: list[LocalCamera] = Field([], max_length=64)


class PhoneModel(BaseModel):
    model: Short = ""
    ram_mb: int | None = None
    check_ms: float | None = Field(None, allow_inf_nan=False)
    memory_mb: float | None = Field(None, allow_inf_nan=False)


class Heartbeat(BaseModel):
    cameras_total: int = Field(0, ge=0, le=1000)
    cameras_offline: list[Short] = Field([], max_length=64)
    cameras: list[PhoneCamera] | None = Field(None, max_length=64)
    battery: int | None = Field(None, ge=0, le=100)
    charging: bool | None = None
    temp_c: float | None = Field(None, ge=-50, le=150, allow_inf_nan=False)
    # version 2
    api: int = Field(1, ge=1, le=99)
    rev: int = Field(0, ge=0)
    public_key: Annotated[str, Field(max_length=600, pattern=r"^[A-Za-z0-9+/=]*$")] = ""
    error: Annotated[str, Field(max_length=300)] | None = None
    watching: bool | None = None
    recorders: list[PhoneRecorder] | None = Field(None, max_length=64)
    found: list[Found] | None = Field(None, max_length=64)
    missing: list[Word] | None = Field(None, max_length=20)
    locked: bool | None = None
    stopped_for: int | None = Field(None, ge=0)
    going_off: bool = False
    phone: PhoneModel | None = None
    results: list[Result] | None = Field(None, max_length=20)
    local: Local | None = None
    free_mb: int | None = Field(None, ge=0)
    wifi_dbm: int | None = Field(None, ge=-200, le=50)
    network: Word | None = None
    since_start: int | None = Field(None, ge=0)
    load_test: bool = False
    can: list[Word] | None = Field(None, max_length=20)  # what this version of the site app understands, such as "zones"
    log: list | None = None  # looked at one by one, so that a strange entry can't stop a phone from reporting
    problems: list[Health] | None = Field(None, max_length=100)
    app_version: Annotated[str, Field(max_length=40)] = ""


class RecorderIn(BaseModel):
    id: Id = ""
    host: Short
    brand: Word = ""
    login: Annotated[str, Field(max_length=400)]


class CamerasIn(BaseModel):
    recorder: Id = ""
    channels: list[Annotated[int, Field(ge=1, le=1000)]] = Field([], max_length=64)


class CommandIn(BaseModel):
    type: Word
    recorder: Id = ""


class PhoneEdit(BaseModel):
    name: Short | None = None
    watching: bool | None = None
    sharp: bool | None = None
    lock: bool | None = None
    alarm_here: bool | None = None


class Report(BaseModel):
    uid: str = Field(min_length=8, max_length=64)
    kind: Literal["detection", "health"]
    # Both by the phone's own clock, so a wrong clock on site does not matter.
    ts: float = Field(allow_inf_nan=False)
    sent_at: float = Field(allow_inf_nan=False)
    camera: Short = ""
    camera_id: Annotated[str, Field(max_length=40)] = ""
    urgent: bool = False  # only with a zone
    zone: Annotated[str, Field(max_length=20, pattern=r"^[A-Za-z0-9_-]*$")] = ""
    watch: Annotated[str, Field(max_length=20, pattern=r"^[a-z_-]*$")] = ""
    species: Annotated[str, Field(max_length=40, pattern=r"^[\w -]*$")] = ""
    rule: Short = ""
    confidence: float | None = Field(None, ge=0, le=1)
    text: Annotated[str, Field(max_length=500)] = ""
    test: bool = False


HEADERS = {
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Strict-Transport-Security": "max-age=31536000",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; "
    "connect-src 'self'; manifest-src 'self'; worker-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
}


class Limiter:
    """At most `most` tries per address in `seconds`. In memory: enough for one server."""

    def __init__(self):
        self.hits: dict[tuple[str, str], deque] = defaultdict(deque)

    def check(self, what: str, who: str, most: int, seconds: int) -> None:
        now = time.time()
        if len(self.hits) > 20_000:
            self.hits.clear()
        q = self.hits[(what, who)]
        while q and q[0] < now - seconds:
            q.popleft()
        if len(q) >= most:
            raise Problem("Too many tries. Please wait a few minutes.", 429)
        q.append(now)


def device_name(agent: str) -> str:
    """What the list of signed-in devices shows. Only a hint: a browser can call itself anything."""
    system = next((n for k, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"), ("Mac OS", "Mac"), ("Linux", "Linux")) if k in agent), "")
    browser = next((n for k, n in (("Edg", "Edge"), ("SamsungBrowser", "Samsung Internet"), ("OPR", "Opera"), ("Firefox", "Firefox"), ("Chrome", "Chrome"), ("CriOS", "Chrome"), ("Safari", "Safari")) if k in agent), "")
    return " on ".join(x for x in (browser, system) if x) or "Unknown device"


def is_jpeg(data: bytes) -> bool:
    return data.startswith(b"\xff\xd8\xff")


def simple_page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta name="robots" content="noindex"><title>{html.escape(title)}</title><link rel="stylesheet" href="/app.css"></head>'
        f'<body class="plain"><main class="slip">{body}</main></body></html>',
        status,
    )


def create_app(cfg: Settings | None = None, service: Service | None = None, worker: bool = True) -> FastAPI:
    svc = service or Service(cfg or Settings.from_env())
    cfg = svc.cfg
    limit = Limiter()
    secure = cfg.public_url.startswith("https://")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        catcher, loggers = Catcher(svc), [logging.getLogger(n) for n in ("ownerapp", "uvicorn.error")]
        for x in loggers:
            x.addHandler(catcher)
        w = Worker(svc) if worker else None
        if w:
            w.start()
        yield
        if w:
            w.stop()
            w.join(timeout=30)
        for x in loggers:
            x.removeHandler(catcher)

    app = FastAPI(title="Owner app", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def who(request: Request) -> str:
        if cfg.behind_proxy and (chain := request.headers.get("x-forwarded-for")):
            return chain.split(",")[-1].strip()
        return request.client.host if request.client else "?"

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path, method = request.url.path, request.method
        svc.hits += 1
        response = None
        if method not in ("GET", "HEAD"):
            size = request.headers.get("content-length", "0" if method == "DELETE" else "")
            if not size.isdigit():
                response = JSONResponse({"detail": "Content-Length needed"}, 411)
            elif int(size) > (MAX_BODY if path.startswith("/v1/") else 20_000):
                response = JSONResponse({"detail": "Too large"}, 413)
            # Another website can not add this header, so it can not act in the owner's name.
            elif path.startswith("/api/") and request.headers.get("x-watchdog") != "1":
                response = JSONResponse({"detail": "Please reload the app."}, 403)
        if response is None:
            response = await call_next(request)
        response.headers.update(HEADERS)
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(Problem)
    async def _problem(_request: Request, exc: Problem) -> JSONResponse:
        return JSONResponse({"detail": str(exc), **exc.extra}, exc.status)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_request: Request, exc: RequestValidationError) -> JSONResponse:
        where = ".".join(str(x) for x in exc.errors()[0]["loc"][1:])
        return JSONResponse({"detail": f"Something is missing or not valid{f' ({where})' if where else ''}."}, 422)

    # ---------------------------------------------------------------- signing in
    def user(request: Request) -> tuple[str, str]:
        found = svc.session(request.cookies.get(COOKIE, ""))
        if not found:
            raise Problem("Please sign in.", 401)
        return found

    User = Annotated[tuple[str, str], Depends(user)]

    def fresh(request: Request) -> tuple[str, str]:
        """For security steps: also the codes from email and mobile, unless given here in the last minutes."""
        u = user(request)
        svc.fresh(*u)
        return u

    def admin(request: Request) -> tuple[str, str]:
        found = svc.session(request.cookies.get(ADMIN_COOKIE, ""), admin=True)
        if not found:
            raise Problem("Please sign in as admin.", 401)
        return found

    def ours(request: Request) -> tuple[str, str]:
        u = admin(request)
        svc.enter(*u)
        return u

    def ours_change(request: Request) -> tuple[str, str]:
        u = admin(request)
        svc.enter(*u, change=True)
        return u

    Ours, OursChange = Annotated[tuple[str, str], Depends(ours)], Annotated[tuple[str, str], Depends(ours_change)]
    Fresh = Annotated[tuple[str, str], Depends(fresh)]
    Proof = Annotated[str, Header(alias="X-Ticket", max_length=80)]

    def signed_in(token: str, known: str = "", body: dict | None = None) -> JSONResponse:
        response = JSONResponse({"ok": True, **(body or {})})
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, secure=secure, samesite="lax")
        if known:
            response.set_cookie(DEVICE_COOKIE, known, max_age=TRUST_SECONDS, httponly=True, secure=secure, samesite="strict", path="/api/login")
        return response

    def agent(request: Request) -> str:
        return device_name(request.headers.get("user-agent", "")[:400])

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "version": __version__}

    @app.get("/api/config")
    def config() -> dict:
        return {
            "product": cfg.product_name, "plans": [{**p, **svc.price(p)} for p in cfg.plans if not p.get("hidden")], "business": {"name": cfg.business_name, "gstin": cfg.gstin, "gst": cfg.gst_percent},
            "telegram": svc.bot_name(), "codes_by": cfg.phone_codes if svc.codes.live()["phone"] else "", "invite": not svc.open_now(), "admin_setup": svc.needs_setup(), "pauses": PAUSES, "payments": "razorpay" if svc.paying() else "test",
            "live": {name: ch.live for name, ch in svc.channels.items()}, "codes": svc.codes.live(), "push_key": svc.pusher.public,
            "app_first": cfg.app_first_seconds, "confirm": cfg.confirm_seconds, "retention": cfg.retention_days,
        }

    @app.post("/api/signup")
    def signup(request: Request, b: Signup, ticket: Proof = "") -> JSONResponse:
        limit.check("signup", who(request), 10, 3600)
        token, known, recovery = svc.signup(b.email, b.password, b.name, b.invite, agent(request), b.phone, ticket)
        return signed_in(token, known, {"recovery": recovery})

    @app.post("/api/invited")
    def invited(request: Request, b: Token) -> dict:
        limit.check("invited", who(request), 20, 600)
        return {"email": svc.invited_email(b.invite)}

    @app.post("/api/login")
    def login(request: Request, b: Login, ticket: Proof = "") -> JSONResponse:
        limit.check("login", who(request), 20, 600)
        return signed_in(*svc.login(b.email, b.password, b.code, agent(request), request.cookies.get(DEVICE_COOKIE, ""), ticket))

    @app.post("/api/reset")
    def reset(request: Request, b: Reset, ticket: Proof = "") -> JSONResponse:
        limit.check("reset", who(request), 10, 3600)
        token, known, recovery = svc.reset(b.email, b.recovery, b.password, agent(request), ticket)
        return signed_in(token, known, {"recovery": recovery})

    @app.post("/api/verify")
    def verify(request: Request, b: Typed) -> dict:
        """The ticket is the key here: only who was asked for the codes has it."""
        limit.check("verify", who(request), 40, 600)
        return {"ok": True, **svc.verify(b.ticket, {"email": b.email, "phone": b.phone, "app": b.app, "their_email": b.their_email, "their_phone": b.their_phone, "recovery": b.recovery})}

    @app.post("/api/verify/again")
    def verify_again(request: Request, b: Ticket) -> dict:
        limit.check("verify-again", who(request), 20, 3600)
        return {"failed": svc.codes.again(b.ticket)}

    @app.post("/api/logout")
    def logout(u: User) -> JSONResponse:
        svc.logout(*u)
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE)
        return response

    # ---------------------------------------------------------------- the owner
    @app.get("/api/state")
    def state(u: User) -> dict:
        return svc.state(u[0])

    @app.patch("/api/me")
    def rename(u: User, b: Name) -> dict:
        svc.rename(u[0], b.name)
        return {"ok": True}

    @app.post("/api/email")
    def change_email(u: User, b: NewEmail, ticket: Proof = "") -> dict:
        limit.check("two-step", u[0], 20, 600)
        svc.change_email(*u, b.email, b.password, ticket)
        return {"ok": True}

    @app.post("/api/phone")
    def change_phone(u: User, b: NewPhone, ticket: Proof = "") -> dict:
        svc.change_phone(*u, b.phone, ticket)
        return {"ok": True}

    @app.post("/api/password")
    def password(u: Fresh, b: Password) -> dict:
        svc.change_password(*u, b.old, b.new)
        return {"ok": True}

    @app.post("/api/recovery")
    def new_recovery(u: Fresh) -> dict:
        return {"recovery": svc.new_recovery(u[0])}

    @app.post("/api/site-app")
    def site_app(u: User) -> dict:
        """A link for the phone that stays at the site."""
        limit.check("site-app", u[0], 30, 3600)
        url = svc.app_link(u[0])
        return {"url": url, "qr": segno.make(url, error="m").svg_data_uri(scale=6, border=2, dark="#10231c", light="#fff")}

    @app.post("/api/delete-account")
    def delete_me(request: Request, u: Fresh, b: DeleteMe) -> JSONResponse:
        limit.check("login", who(request), 20, 600)
        svc.delete_account(u[0], b.password)
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE)
        return response

    @app.get("/api/sessions")
    def sessions(u: User) -> dict:
        return {"sessions": svc.sessions(*u)}

    @app.delete("/api/sessions/{session}")
    def end_session(u: User, session: str) -> dict:
        svc.end_session(u[0], session)
        return {"ok": True}

    @app.post("/api/sessions/end-others")
    def end_others(u: User) -> dict:
        svc._end_sessions(u[0], keep=u[1])
        return {"ok": True}

    @app.post("/api/two-step/start")
    def two_step_start(u: Fresh) -> dict:
        found = svc.totp_start(u[0])
        return {"secret": found["secret"], "qr": segno.make(found["url"], error="m").svg_data_uri(scale=6, border=2, dark="#10231c", light="#fff")}

    @app.post("/api/two-step/on")
    def two_step_on(u: User, b: Code) -> dict:
        limit.check("two-step", u[0], 10, 600)
        svc.totp_on(u[0], b.code)
        return {"ok": True}

    @app.post("/api/two-step/off")
    def two_step_off(u: Fresh, b: DeleteMe) -> dict:
        limit.check("two-step", u[0], 10, 600)
        svc.totp_off(u[0], b.password)
        return {"ok": True}

    # ---------------------------------------------------------------- the super admin
    def admin_in(token: str, body: dict | None = None) -> JSONResponse:
        response = JSONResponse({"ok": True, **(body or {})})
        response.set_cookie(ADMIN_COOKIE, token, max_age=ADMIN_SECONDS, httponly=True, secure=secure, samesite="strict", path="/api")
        return response

    def with_qr(found: dict) -> dict:
        return {"secret": found["secret"], "qr": segno.make(found["url"], error="m").svg_data_uri(scale=6, border=2, dark="#10231c", light="#fff")}

    @app.post("/api/admin/begin")
    def admin_begin(request: Request, b: AdminNew) -> dict:
        limit.check("admin-setup", who(request), 20, 3600)
        return with_qr(svc.admin_begin(b.code, b.username, b.password))

    @app.post("/api/admin/create")
    def admin_create(request: Request, b: AdminCreate) -> JSONResponse:
        limit.check("admin-setup", who(request), 20, 3600)
        token, recovery = svc.admin_create(b.code, b.username, b.password, b.secret, b.otp, agent(request))
        return admin_in(token, {"recovery": recovery})

    @app.post("/api/admin/login")
    def admin_login(request: Request, b: AdminLogin) -> JSONResponse:
        limit.check("admin-login", who(request), 20, 600)
        return admin_in(svc.admin_login(b.username, b.password, b.code, agent(request)))

    @app.post("/api/admin/new-password")
    def admin_new_password(request: Request, b: AdminPassword) -> JSONResponse:
        limit.check("admin-login", who(request), 20, 600)
        token, recovery = svc.admin_new_password(b.username, b.recovery, b.code, b.password, agent(request))
        return admin_in(token, {"recovery": recovery})

    @app.post("/api/admin/new-phone")
    def admin_new_phone(request: Request, b: AdminPhone) -> Response:
        limit.check("admin-login", who(request), 20, 600)
        found = svc.admin_new_phone(b.username, b.recovery, b.password, b.secret, b.code, agent(request))
        return admin_in(found["token"], {"recovery": found["recovery"]}) if b.secret else JSONResponse(with_qr(found))

    @app.get("/api/admin/state")
    def admin_state(u: Ours) -> dict:
        return svc.admin_state(*u)

    @app.patch("/api/admin/me")
    def admin_edit(u: OursChange, b: AdminMe) -> dict:
        svc.admin_edit(u[0], b.email, b.phone)
        return {"ok": True}

    @app.post("/api/admin/password")
    def admin_password(u: OursChange, b: Password) -> dict:
        limit.check("two-step", u[0], 10, 600)
        svc.admin_change_password(*u, b.old, b.new)
        return {"ok": True}

    @app.post("/api/admin/recovery")
    def admin_recovery(u: OursChange) -> dict:
        return {"recovery": svc.admin_recovery(u[0])}

    @app.post("/api/admin/authenticator")
    def admin_authenticator(u: OursChange, b: AdminKey) -> dict:
        limit.check("two-step", u[0], 10, 600)
        found = svc.admin_authenticator(u[0], b.secret, b.code)
        return with_qr(found) if found else {"ok": True}

    @app.delete("/api/admin/sessions/{session}")
    def admin_end_session(u: Ours, session: str) -> dict:
        svc.end_session(u[0], session)
        return {"ok": True}

    @app.post("/api/admin/logout")
    def admin_logout(request: Request) -> JSONResponse:
        svc.logout(*admin(request))
        response = JSONResponse({"ok": True})
        response.delete_cookie(ADMIN_COOKIE, path="/api")
        return response

    @app.get("/api/invites")
    def invites(u: Ours) -> dict:
        return {"invites": svc.invites(u[0])}

    @app.post("/api/invites")
    def invite(u: Ours, b: InviteIn) -> dict:
        return svc.invite(u[0], b.email, b.note)

    @app.delete("/api/invites/{invite}")
    def cancel_invite(u: Ours, invite: str) -> dict:
        svc.cancel_invite(u[0], invite)
        return {"ok": True}

    @app.post("/api/plan")
    def plan(u: User, b: Plan) -> dict:
        limit.check("plan", u[0], 20, 3600)
        return {"ok": True, **svc.choose_plan(u[0], b.plan)}

    # ---------------------------------------------------------------- the business page, for us only
    @app.get("/api/business")
    def business(u: Ours) -> dict:
        return svc.business_view(u[0])

    @app.put("/api/business")
    def save_business(u: OursChange, b: Values) -> dict:
        return svc.save_business(u[0], b.values)

    @app.post("/api/business/test")
    def try_out(u: Ours, b: What) -> dict:
        limit.check("try", u[0], 30, 3600)
        return {"said": svc.try_out(u[0], b.what)}

    @app.post("/api/business/summary-key")
    def summary_key(u: OursChange, b: On) -> dict:
        return {"key": svc.summary_key(u[0], b.on)}

    @app.get("/api/business/report")
    def business_report(u: Ours, days: Annotated[int, Query(ge=7, le=365)] = 30) -> dict:
        return svc.report_view(days)

    @app.get("/api/business/logs")
    def business_logs(u: Ours) -> dict:
        return svc.log_view(7)

    @app.get("/api/business/customers")
    def customers(u: Ours) -> dict:
        return {"customers": svc.customers()}

    @app.get("/api/business/customers/{customer}")
    def customer(u: Ours, customer: str) -> dict:
        return svc.customer(customer)

    @app.post("/api/business/customers/{customer}")
    def customer_do(u: OursChange, customer: str, b: Do) -> dict:
        svc.customer_do(u[0], customer, b.what, b.value)
        return {"ok": True}

    @app.get("/v1/summary")
    def summary(request: Request, authorization: Annotated[str, Header()] = "") -> dict:
        """Read only, without names: what Claude looks through for suggestions."""
        limit.check("summary", who(request), 20, 3600)
        return svc.summary(authorization.removeprefix("Bearer ").strip())

    @app.post("/api/log")
    def trouble(u: User, b: Trouble) -> dict:
        """An error in the web app. Only from people who are signed in, and only a few."""
        limit.check("log", u[0], 20, 3600)
        svc.note("web app", "error", b.text, __version__, u[0])
        return {"ok": True}

    @app.post("/api/sites")
    def add_site(u: User, b: SiteIn) -> dict:
        return {"id": svc.add_site(u[0], b.name, b.timezone)}

    @app.patch("/api/sites/{site}")
    def edit_site(u: User, site: str, b: SiteEdit) -> dict:
        svc.edit_site(u[0], site, b.name, b.pause, b.no_zones)
        return {"ok": True}

    @app.delete("/api/sites/{site}")
    def delete_site(u: Fresh, site: str) -> dict:
        svc.delete_site(u[0], site)
        return {"ok": True}

    @app.post("/api/sites/{site}/link-code")
    def link_code(u: Fresh, site: str, b: LinkFor | None = None) -> dict:
        found = svc.link_code(u[0], site, b.replaces if b else "")
        return {**found, "qr": segno.make(found["url"], error="m").svg_data_uri(scale=6, border=2, dark="#10231c", light="#fff")}

    @app.post("/api/sites/{site}/test-alert")
    def test_alert(request: Request, u: User, site: str) -> dict:
        limit.check("test", u[0], 10, 3600)
        return {"id": svc.test_alert(u[0], site)}

    @app.delete("/api/sites/{site}/devices/{device}")
    def remove_device(u: Fresh, site: str, device: str) -> dict:
        svc.remove_device(u[0], site, device)
        return {"ok": True}

    @app.patch("/api/sites/{site}/devices/{device}")
    def edit_phone(request: Request, u: User, site: str, device: str, b: PhoneEdit) -> dict:
        if b.watching is False:
            svc.fresh(*u)
        svc.edit_phone(u[0], site, device, b.model_dump(exclude_none=True))
        return {"ok": True}

    @app.post("/api/sites/{site}/devices/{device}/near")
    def near(u: User, site: str, device: str) -> dict:
        svc.near(u[0], site, device)
        return {"ok": True}

    @app.post("/api/sites/{site}/devices/{device}/recorders")
    def save_recorder(u: Fresh, site: str, device: str, b: RecorderIn) -> dict:
        return {"id": svc.save_recorder(u[0], site, device, b.id, b.host, b.brand, b.login)}

    @app.delete("/api/sites/{site}/devices/{device}/recorders/{recorder}")
    def remove_recorder(u: Fresh, site: str, device: str, recorder: str) -> dict:
        svc.remove_recorder(u[0], site, device, recorder)
        return {"ok": True}

    @app.post("/api/sites/{site}/devices/{device}/cameras")
    def add_cameras(u: User, site: str, device: str, b: CamerasIn) -> dict:
        svc.add_cameras(u[0], site, device, b.recorder, b.channels)
        return {"ok": True}

    @app.post("/api/sites/{site}/devices/{device}/commands")
    def command(u: User, site: str, device: str, b: CommandIn) -> dict:
        return {"id": svc.command(u[0], site, device, b.type, b.recorder)}

    @app.patch("/api/sites/{site}/cameras/{camera}")
    def edit_camera(u: User, site: str, camera: str, b: CameraEdit) -> dict:
        svc.edit_camera(u[0], site, camera, b.model_dump(exclude_none=True))
        return {"ok": True}

    @app.delete("/api/sites/{site}/cameras/{camera}")
    def remove_camera(u: User, site: str, camera: str) -> dict:
        svc.remove_camera(u[0], site, camera)
        return {"ok": True}

    @app.get("/api/sites/{site}/cameras/{camera}/photo")
    def camera_photo(u: User, site: str, camera: str) -> Response:
        return jpeg(svc.still(u[0], site, camera))

    @app.post("/api/sites/{site}/contacts")
    def add_contact(u: User, site: str, b: Contact, ticket: Proof = "") -> dict:
        return {"id": svc.save_contact(u[0], site, None, b.model_dump(), ticket)}

    @app.put("/api/sites/{site}/contacts/{contact}")
    def edit_contact(u: User, site: str, contact: str, b: Contact, ticket: Proof = "") -> dict:
        return {"id": svc.save_contact(u[0], site, contact, b.model_dump(), ticket)}

    @app.delete("/api/sites/{site}/contacts/{contact}")
    def remove_contact(u: User, site: str, contact: str) -> dict:
        svc.remove_contact(u[0], site, contact)
        return {"ok": True}

    @app.post("/api/sites/{site}/contacts/{contact}/telegram")
    def telegram_link(u: User, site: str, contact: str) -> dict:
        url = svc.telegram_link(u[0], site, contact)
        return {"url": url, "qr": segno.make(url, error="m").svg_data_uri(scale=6, border=2, dark="#10231c", light="#fff")}

    @app.delete("/api/sites/{site}/contacts/{contact}/telegram")
    def telegram_undo(u: User, site: str, contact: str) -> dict:
        svc.telegram_undo(u[0], site, contact)
        return {"ok": True}

    @app.get("/api/alerts")
    def alerts(u: User, before: float | None = None) -> dict:
        return {"alerts": svc.alerts(u[0], before)}

    @app.get("/api/alerts/{alert}")
    def alert(u: User, alert: str) -> dict:
        return svc.alert(u[0], alert)

    @app.post("/api/alerts/{alert}")
    def answer(u: User, alert: str, b: Answer) -> dict:
        svc.answer(u[0], alert, b.answer, svc._account(u[0])["name"])
        return {"ok": True}

    @app.get("/api/alerts/{alert}/photo/{n}")
    def alert_photo(u: User, alert: str, n: int) -> Response:
        return jpeg(svc.alert_photo(u[0], alert, n))

    @app.post("/api/push")
    def add_push(u: User, b: Push) -> dict:
        svc.add_push(*u, b.endpoint)
        return {"ok": True}

    @app.post("/api/push/off")
    def remove_push(u: User, b: Push) -> dict:
        svc.remove_push(u[0], b.endpoint)
        return {"ok": True}

    @app.get("/api/alarm")
    def alarm(u: User) -> dict:
        a = svc.alarm(u[0])
        if not a:
            return {"alert": None}
        title = f"{'Test: ' if a['test'] else ''}{headline(a)} at {a['site_name']}" if a["type"] == "detection" else f"Message from {a['site_name']}"
        if a.get("level") in ("bad", "warn"):
            title = f"{'Site phone needs help' if a['level'] == 'bad' else 'Site phone, early warning'}: {a['site_name']}"
        return {"alert": {"id": a["id"], "title": title, "text": a["camera"] or a["text"], "urgent": a["status"] == "open"}}

    def jpeg(data: bytes | None) -> Response:
        if not data:
            raise NotFound
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})

    # ---------------------------------------------------------------- site phones
    @app.post("/v1/link")
    def link(request: Request, b: Link) -> dict:
        limit.check("link", who(request), 10, 600)
        limit.check("link", "everybody", 300, 600)
        return svc.link(b.code, b.device_name, b.app_version, b.api, b.public_key)

    def phone(authorization: Annotated[str, Header()] = "") -> dict:
        found = svc.device_for_key(authorization[7:].strip()) if authorization.startswith("Bearer ") else None
        if not found:
            raise Problem("This phone is no longer linked. Link it again.", 401)
        return found

    Phone = Annotated[dict, Depends(phone)]

    @app.post("/v1/heartbeat")
    def heartbeat(d: Phone, b: Heartbeat) -> dict:
        return svc.heartbeat2(d, b.model_dump()) if b.api >= 2 else svc.heartbeat(d, b.model_dump())

    @app.post("/v1/reports")
    def report(d: Phone, report: Annotated[str, Form()], photos: Annotated[list[UploadFile], File()] = []) -> dict:
        try:
            r = Report.model_validate(json.loads(report))
        except (ValidationError, ValueError):
            raise Problem("Report is not valid") from None
        if r.kind == "detection" and not (r.camera and r.species):
            raise Problem("A detection needs camera and species")
        images = [p.file.read(MAX_PHOTO_BYTES + 1) for p in photos[:3]]
        if any(len(i) > MAX_PHOTO_BYTES or not is_jpeg(i) for i in images):
            raise Problem("Photos must be JPEG, at most 2 MB each")
        answer = svc.report(d, r.model_dump(), images)
        return {**answer, "rev": d["rev"]} if d.get("api") == 2 and "rev" in d else answer

    @app.post("/v1/camera-photo")
    async def still(request: Request, d: Phone, camera: Annotated[str, Field(max_length=100)]) -> dict:
        from starlette.concurrency import run_in_threadpool

        data = await request.body()
        if len(data) > 500_000 or not is_jpeg(data):
            raise Problem("Send one JPEG, at most 500 KB")
        await run_in_threadpool(svc.camera_photo, d, camera, data)
        return {"ok": True}

    @app.get("/link")
    def link_page(code: str = "") -> HTMLResponse:
        """Seen when the QR code is scanned with a normal camera app instead of the site app."""
        digits = re.sub(r"\D", "", code)[:8]
        shown = f'<p class="code">{digits[:4]} {digits[4:]}</p>' if len(digits) == 8 else ""
        name = html.escape(cfg.product_name)
        return simple_page("Link a site phone", f"<h1>Open the {name} site app</h1><p>On the phone that stays at the site, open the app, tap Scan the QR code, then scan it again or type it:</p>{shown}")

    @app.get("/get/{ref}")
    def get_app(request: Request, ref: str) -> HTMLResponse:
        """Opened on the site phone: how to put the site app on it. Nobody signs in there."""
        limit.check("get", who(request), 30, 600)
        name = html.escape(cfg.product_name)
        if not svc.app_address(ref):
            return simple_page("Link not valid", "<h1>This link is too old</h1><p>It works for one day. In the owner app, press Get the site app again.</p>", 404)
        google = "<li>Google may say that it can’t check such a large file. Tap <b>Download anyway</b>.</li>" if "google.com/" in cfg.site_app_url else ""
        return simple_page("Get the site app", f"""<h1>Put {name} on this phone</h1><p>This is the phone that stays at the site on a charger, not your own mobile. It needs Android and about 2 GB of free space.</p>
            <p><a class="btn" href="/get/{ref}/app" rel="noreferrer">Download the site app</a></p>
            <ol class="how">{google}<li>Open the downloaded file. Android asks if this browser may install apps: tap <b>Settings</b>, allow it, and go back.</li><li>Tap <b>Install</b>, then <b>Open</b>.</li>
            <li>In the owner app on your own mobile, press <b>It is installed</b>. It shows a picture. Here, tap <b>Scan the QR code</b> and scan it.</li></ol>
            <p class="small soft">The app is not in the Play Store, so Android may warn that it does not know it.</p>""")

    @app.get("/get/{ref}/app")
    def get_file(request: Request, ref: str) -> RedirectResponse:
        limit.check("get", who(request), 30, 600)
        url = svc.app_address(ref)
        return RedirectResponse(url or f"/get/{ref}", 302, {"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})

    # ---------------------------------------------------------------- the link in a message
    # Opening it changes nothing: WhatsApp and email scanners open links by themselves.
    @app.get("/a/{token}")
    def show(token: str) -> HTMLResponse:
        found = svc.open_link(token)
        if not found:
            return simple_page("Link not valid", "<h1>This link is not valid</h1><p>It may be too old.</p>", 404)
        a, e = found["alert"], html.escape
        when = datetime.fromtimestamp(a["ts"], ZoneInfo(a["timezone"])).strftime("%d %b %Y, %I:%M %p")
        if a["type"] == "health":
            return simple_page("Message", f"<h1>Message from {e(a['site_name'])}</h1><p>{when}</p><p>{e(a['text'])}</p>")
        title = ("Test: " if a["test"] else "") + headline(a) + ("" if a.get("zone") else " detected")
        out = [f"<h1>{e(title)}</h1><p>{e(a['site_name'])}, {e(a['camera'])}<br>{when}</p>"]
        if a["photos"]:
            out.append(f'<img src="/a/{token}/photo" alt="Photo from the camera">')
        if a["status"] in ("confirmed", "false"):
            said = "is handling this" if a["status"] == "confirmed" else "marked this as a false alarm"
            out.append(f"<p class=note><b>{e(a['closed_by'])}</b> {said}. Nobody else will be called.</p>")
        elif a["status"] in ("open", "unanswered"):
            out.append(
                f'<form method="post" action="/a/{token}"><button class="btn" name="answer" value="confirmed">I will handle this</button>'
                '<button class="btn quiet" name="answer" value="false">False alarm</button></form>'
            )
        return simple_page(title, "".join(out))

    @app.post("/a/{token}")
    def answer_link(token: str, answer: Annotated[Literal["confirmed", "false"], Form()]) -> RedirectResponse:
        found = svc.open_link(token)
        if not found:
            raise NotFound
        svc.answer(found["account"], found["alert"]["id"], answer, found["person"])
        return RedirectResponse(f"/a/{token}", 303)

    @app.get("/a/{token}/photo")
    def link_photo(token: str) -> Response:
        found = svc.open_link(token)
        return jpeg(svc.alert_photo(found["account"], found["alert"]["id"], 0) if found else None)

    # ---------------------------------------------------------------- what providers send us
    @app.post("/hooks/telegram")
    def telegram_hook(update: dict, secret: Annotated[str, Header(alias="X-Telegram-Bot-Api-Secret-Token")] = "") -> dict:
        if not cfg.telegram_token or not hmac.compare_digest(secret.encode(), svc.hook_secret().encode()):
            raise NotFound
        try:
            svc.telegram_update(update)
        except Exception as exc:  # an error answer would make Telegram send the same thing again and again
            log.warning("Telegram update not handled: %s", exc)
        return {"ok": True}

    @app.post("/hooks/razorpay")
    async def razorpay_hook(request: Request, signature: Annotated[str, Header(alias="X-Razorpay-Signature")] = "") -> dict:
        from starlette.concurrency import run_in_threadpool

        body = await request.body()
        if not svc.razorpay_hook(body, signature):
            raise NotFound
        try:
            ref = json.loads(body)["payload"]["payment_link"]["entity"]["reference_id"]
        except (ValueError, KeyError, TypeError):
            return {"ok": True}  # another kind of event
        await run_in_threadpool(svc.settle, str(ref))  # a failure here answers 500, and Razorpay tries again
        return {"ok": True}

    @app.get("/paid")
    def paid(request: Request, razorpay_payment_link_reference_id: str = "") -> RedirectResponse:
        """Where the payment page sends the owner back to. What it claims is not believed: settle() asks Razorpay."""
        limit.check("paid", who(request), 30, 600)
        try:
            svc.settle(razorpay_payment_link_reference_id)
        except RuntimeError as exc:
            log.warning("Payment not checked yet: %s", exc)
        return RedirectResponse("/#plan", 303)

    @app.get("/hooks/exotel")
    def exotel_says(CustomField: str = "") -> Response:
        """The words of a call, for the Greeting in the Exotel flow."""
        text = svc.speech(CustomField)
        if not text:
            raise NotFound
        return Response(text, media_type="text/plain")

    # ---------------------------------------------------------------- the app itself
    files = {p.name: p for p in WEB.iterdir() if p.is_file()}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(WEB / "index.html", media_type="text/html", headers={"Cache-Control": "no-cache"})

    @app.get("/admin")
    def admin_page() -> FileResponse:
        return FileResponse(WEB / "index.html", media_type="text/html", headers={"Cache-Control": "no-cache", "X-Robots-Tag": "noindex"})

    @app.get("/demo")
    def demo() -> HTMLResponse:
        """The same app on made-up data, in the visitor's browser. Nothing is saved."""
        page = (WEB / "index.html").read_text("utf-8").replace('<script src="/app.js">', '<script src="/demo.js"></script>\n<script src="/app.js">')
        return HTMLResponse(page, headers={"Cache-Control": "no-cache"})

    @app.get("/{name}")
    def asset(name: str) -> Response:
        if name == "app.webmanifest":
            return JSONResponse(
                {
                    "name": cfg.product_name, "short_name": cfg.product_name, "start_url": "/", "display": "standalone", "id": "/",
                    "background_color": "#0c1d17", "theme_color": "#0c1d17",
                    "icons": [{"src": f"/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", "purpose": p} for n in (192, 512) for p in ("any", "maskable")],
                },
                media_type="application/manifest+json", headers={"Cache-Control": "no-cache"},
            )
        path = files.get(name)
        if not path or path.suffix not in TYPES:
            raise NotFound
        keep = "public, max-age=31536000, immutable" if path.suffix == ".woff2" else "no-cache"
        return FileResponse(path, media_type=TYPES[path.suffix], headers={"Cache-Control": keep})

    return app
