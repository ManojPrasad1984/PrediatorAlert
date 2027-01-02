"""The rules of the owner app. No web code here.

Partitions: "a:<account>" holds everything of one account, "email" finds an account by address,
"device" holds the site phones, "link" the open link codes, "due" the alerts still being worked on.
All of it is in the store, so a restart in the middle of an alert carries on with the next contact.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

from ownerapp import totp
from ownerapp.admin import Business
from ownerapp.channels import CHANNELS, PAID, Channel, Outgoing, Unreachable, build_channels
from ownerapp.codes import Authenticator, Codes, build_senders, recovery_hash
from ownerapp.common import EMAIL, NotFound, Problem, acct, check_password, clean_phone, digest, hash_password
from ownerapp.desk import Desk
from ownerapp.logs import Logs, scrub
from ownerapp.payments import Payments
from ownerapp.phones import SitePhones
from ownerapp.push import Gone, Pusher, allowed
from ownerapp.settings import Settings
from ownerapp.store import Exists, Store, build_store
from ownerapp.superadmin import ADMIN_SECONDS, SuperAdmin
from ownerapp.telegram import TelegramBot

log = logging.getLogger(__name__)

SESSION_SECONDS = 60 * 86400
TRUST_SECONDS = 180 * 86400  # a device that gave the codes once is known for this long
FRESH_SECONDS = 600  # after the codes, security steps on the same device need no new ones
LINK_SECONDS = 15 * 60
INVITE_DAYS = 7
MIN_PASSWORD = 10
BIG_ANIMALS = {"tiger", "leopard", "sloth_bear", "elephant", "lion"}  # everything goes out at once
STUCK_SECONDS = 120
PHOTO_CHUNK = 1_400_000  # characters; a Cosmos document may hold 2 MB
MAX_PHOTOS = 4
PAUSES = (30, 120, 480)
MAX_SITES = 20
MAX_CONTACTS = 10
MAX_CAMERAS_PER_SITE = 64
NAMES = {"telegram": "Telegram", "call": "Call", "whatsapp": "WhatsApp", "sms": "SMS", "email": "Email"}


def label(species: str) -> str:
    return species.replace("_", " ").capitalize()


def headline(a: dict) -> str:
    """What was seen, in words. For a zone the phone says it: "Someone is in the yard"."""
    return a["text"] if a.get("zone") and a["text"] else label(a["species"])


_DUMMY = hash_password(secrets.token_hex(8))  # same work for unknown emails, so timing tells nothing


def in_hours(minute: int, start: int, end: int) -> bool:
    """start == end means all day; a span may run past midnight."""
    return start == end or (start <= minute < end if start < end else minute >= start or minute < end)


class Service(SuperAdmin, SitePhones, TelegramBot, Payments, Business, Desk, Logs):
    def __init__(self, cfg: Settings, store: Store | None = None, channels: dict[str, Channel] | None = None):
        self.cfg = cfg
        self.store = store or build_store(cfg)
        self.channels = channels or build_channels(cfg, self.keep_speech)
        self._locks: dict[str, threading.RLock] = defaultdict(threading.RLock)
        self._due: dict[tuple[str, str], float] = {}  # (account, alert) -> when to look at it next
        self.pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="send")
        # Just woken: the phones that report now get a moment before we call them silent.
        self._last_silent_check = time.time() - 15
        self._woken: dict[str, float] = {}
        self._last_awake = 0.0
        self._up_since, self._snapshot_at, self._metered, self.hits = time.time(), 0.0, time.time(), 0
        self._start_logs()
        system = self.store.get("system", "keys")
        if not system:
            try:
                self.store.create("system", {"id": "keys", "links": secrets.token_hex(32), "vapid": Pusher.new_key()})
            except Exists:
                pass
            system = self.store.get("system", "keys")
        self._link_secret = system["links"].encode()
        self._retire_staff()
        self.pusher = Pusher(system["vapid"], cfg.public_url)
        if saved := self.store.get("system", "config"):
            self.use_config(saved)
        self.codes = Codes(cfg, self.store, build_senders(cfg, self.channels, self.chat_of), self._link_secret, self.pool)
        self.codes.senders["app"] = Authenticator(self._totp_right)
        self.codes.on_sent = lambda: self.cfg.phone_codes != "telegram" and self.count("codes", sent_code=1)
        for d in self.store.list("due", "due"):
            self._due[(d["account"], d["id"])] = 0.0

    # ---------------------------------------------------------------- accounts
    def signup(self, email: str, password: str, name: str, invite: str = "", device: str = "", phone: str = "", ticket: str = "") -> tuple[str, str, str]:
        """Returns (session token, device token, recovery code). The recovery code is shown only now.

        Anyone may open one with a code to their email, or with a personal invitation from the admin (`open_now`).
        Email and mobile are proved with a code before anything is stored."""
        email, name, mobile = email.strip().lower(), name.strip(), clean_phone(phone)
        found, closed = None, not self.open_now()
        if invite or closed:
            if not invite:
                raise Problem("New accounts can't be opened here just now. With a personal invitation link you can.")
            found = self._invite(invite)
            if not found:
                raise Problem("This invitation is used, cancelled or too old. Ask us for a new one.", 404)
            if email != found["email"]:
                raise Problem("This invitation is for another email address.")
        if not re.fullmatch(EMAIL, email):
            raise Problem("Please enter a valid email address.")
        if not name:
            raise Problem("Please enter your name.")
        if not mobile and (phone.strip() or self.codes.live()["phone"]):
            raise Problem("Please enter a 10-digit mobile number, or one that starts with + and the country code.")
        self._check_new_password(password)
        if not ticket and not found:
            self._one_more_signup()
        if self.store.get("email", digest(email)):
            if self.cfg.signup_code and not found:  # only the mailbox learns that, not who asks
                self._already_here(email, mobile)
            raise Problem("There is already an account with this email. Sign in instead.")
        proved = self.codes.require("signup", digest(f"{email} {mobile}"), ticket, {"email": email, "phone": mobile}, proved=False)
        if self.cfg.signup_code and not found and not proved:
            raise Problem("New accounts can't be opened just now. Please try again later.", 503)
        with self._locks["invite"]:
            if found:
                found = self._invite(invite)  # used at the same moment
                if not found:
                    raise Problem("This invitation is used, cancelled or too old. Ask us for a new one.", 404)
            made = self._open_account(email, password, name, device, phone=mobile, proved=proved)
            if found:
                found.update(status="used", used_at=time.time())
                self.store.put("invite", found, 90 * 86400)
        return made

    def open_now(self) -> bool:
        """Without an invitation only while we can check the email: a made-up address must not get an account."""
        return not self.cfg.signup_code or bool(self.cfg.open_signup and self.codes.live()["email"])

    def _one_more_signup(self) -> None:
        if not self.cfg.signup_code:
            return
        day = f"signups-{datetime.now(ZoneInfo('Asia/Kolkata')):%Y-%m-%d}"
        with self._locks["invite"]:
            n = (self.store.get("code", day) or {"n": 0})["n"]
            if n >= self.cfg.signups_per_day:
                log.error("The daily limit of new accounts is reached (%s)", self.cfg.signups_per_day)
                raise Problem("Many people are joining today. Please try again tomorrow.", 429)
            self.store.put("code", {"id": day, "n": n + 1}, 2 * 86400)

    def _already_here(self, email: str, mobile: str) -> None:
        """Looks exactly like a new account, up to the code that never comes. The owner gets a note instead."""
        if not self.codes._may_send("email", email, False):
            self._tell_now(Outgoing("email", "", email, f"{self.cfg.product_name}: you already have an account",
                                    "Somebody, perhaps you, tried to open an account with this email. You have one already: choose Sign in, or Forgot password.\n\nThis was not you? Then you need to do nothing."))
        self.codes.require("signup", "taken", "", {"email": email, "phone": mobile}, proved=False, real=False)

    # ---------------------------------------------------------------- invitations
    def invite(self, account_id: str, email: str, note: str = "") -> dict:
        """One link for one customer: works once, for their email only, for a week. We keep only its hash."""
        self._admin(account_id)
        email = email.strip().lower()
        if not re.fullmatch(EMAIL, email):
            raise Problem("Please enter the customer's email address.")
        if self.store.get("email", digest(email)):
            raise Problem("This customer already has an account.")
        with self._locks["invite"]:
            for old in self.store.list("invite", "invite"):
                if old["email"] == email and old["status"] == "open":  # a new link replaces the old one
                    self.store.put("invite", {**old, "status": "cancelled"}, 90 * 86400)
            iid, secret, now = secrets.token_hex(8), secrets.token_urlsafe(32), time.time()
            self.store.put(
                "invite",
                {"id": iid, "kind": "invite", "ts": now, "hash": digest(secret), "email": email, "note": note.strip(), "expires": now + INVITE_DAYS * 86400, "status": "open"},
                90 * 86400,
            )
        # After the #, so the secret part never reaches a server log.
        return {"id": iid, "url": f"{self.cfg.public_url}/#join-{iid}-{secret}", "days": INVITE_DAYS}

    def _invite(self, token: str) -> dict | None:
        m = re.fullmatch(r"([0-9a-f]{16})-([\w-]{20,80})", token or "", re.ASCII)
        doc = m and self.store.get("invite", m[1])
        ok = doc and hmac.compare_digest(doc["hash"], digest(m[2])) and doc["status"] == "open" and time.time() < doc["expires"]
        return doc if ok else None

    def invited_email(self, token: str) -> str:
        found = self._invite(token)
        if not found:
            raise Problem("This invitation is used, cancelled or too old. Ask us for a new one.", 404)
        return found["email"]

    def invites(self, account_id: str) -> list[dict]:
        self._admin(account_id)
        now = time.time()
        return [
            {k: i.get(k) for k in ("id", "email", "note", "ts", "expires", "used_at")} | {"status": "expired" if i["status"] == "open" and now >= i["expires"] else i["status"]}
            for i in self.store.list("invite", "invite")
        ]

    def cancel_invite(self, account_id: str, invite_id: str) -> None:
        self._admin(account_id)
        with self._locks["invite"]:
            found = self.store.get("invite", invite_id)
            if not found or found["status"] != "open":
                raise NotFound
            self.store.put("invite", {**found, "status": "cancelled"}, 90 * 86400)

    # ---------------------------------------------------------------- signing in
    def _open_account(self, email: str, password: str, name: str, device: str, phone: str, proved: bool) -> tuple[str, str, str]:
        account_id, recovery = secrets.token_hex(8), self._recovery()
        try:
            self.store.create("email", {"id": digest(email), "account": account_id, "kind": "email", "ts": time.time()})
        except Exists:
            raise Problem("There is already an account with this email. Sign in instead.") from None
        self.store.put(
            acct(account_id),
            {
                "id": "account", "email": email, "name": name, "password": hash_password(password),
                "recovery": recovery_hash(recovery), "plan": self.cfg.trial_plan, "trial": True,
                "created": time.time(), "failed": 0, "locked_until": 0,
                "phone": phone, **({f"{k}_ok": time.time() for k, on in self.codes.live().items() if on} if proved else {}),
            },
        )
        return *self._new_session(account_id, device, proved), recovery

    @staticmethod
    def _recovery() -> str:
        raw = "".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(16))
        return "-".join(raw[i : i + 4] for i in range(0, 16, 4))

    @staticmethod
    def _check_new_password(password: str) -> None:
        if len(password) < MIN_PASSWORD:
            raise Problem(f"Use at least {MIN_PASSWORD} characters for the password.")

    def _account_by_email(self, email: str) -> tuple[str, dict] | None:
        found = self.store.get("email", digest(email.strip().lower()))
        account = found and self.store.get(acct(found["account"]), "account")
        if account and "kind" not in found:  # from before customers were listed
            self.store.put("email", {**found, "kind": "email", "ts": account["created"]})
        return (found["account"], account) if account else None

    def _new_session(self, account_id: str, device: str = "", proved: bool = False, trust: str = "", recent: bool = False, admin: bool = False) -> tuple[str, str]:
        """(session token, device token). `proved`: the codes were right just now, so this device is known from here on.
        `recent`: everything that can be asked was given just now, without codes by email or mobile."""
        sid, secret, now, known = secrets.token_hex(8), secrets.token_urlsafe(32), time.time(), ""
        if proved:
            trust, key = secrets.token_hex(8), secrets.token_urlsafe(32)
            self.store.put(acct(account_id), {"id": f"trust-{trust}", "kind": "trust", "ts": now, "hash": digest(key)}, TRUST_SECONDS)
            known = f"{account_id}.{trust}.{key}"
        self.store.put(
            acct(account_id),
            {"id": f"session-{sid}", "kind": "session", "ts": now, "seen": now, "device": device, "hash": digest(secret), "trust": trust, "proved": now if proved or recent else 0, **({"admin": True} if admin else {})},
            ADMIN_SECONDS if admin else SESSION_SECONDS,
        )
        return f"{account_id}.{sid}.{secret}", known

    def _trusted(self, account_id: str, known: str) -> str:
        """The id of this device's trust, if the codes were given on it before."""
        m = re.fullmatch(r"([0-9a-f]{16})\.([0-9a-f]{16})\.([\w-]{20,80})", known or "", re.ASCII)
        doc = m and m[1] == account_id and self.store.get(acct(account_id), f"trust-{m[2]}")
        return m[2] if doc and hmac.compare_digest(doc["hash"], digest(m[3])) else ""

    @staticmethod
    def _addresses(account: dict) -> dict[str, str]:
        """Where codes go. A mobile counts only once it is proved, or a mistyped one would shut the owner out."""
        if account.get("admin"):  # always the authenticator
            return {"email": "", "phone": ""}
        return {"email": account["email"], "phone": account.get("phone", "") if account.get("phone_ok") else ""}

    def _tell(self, email: str, subject: str, text: str, theirs: bool = True) -> None:
        """A note about a security step, so that the owner notices one they did not take. Only with a real email sender."""
        if self.channels["email"].live:
            text += "" if not theirs else "\n\nThis was not you? Use Forgot password in the app at once: it signs out every device."
            self.pool.submit(self._tell_now, Outgoing("email", "", email, f"{self.cfg.product_name}: {subject}", text))

    def _tell_now(self, msg: Outgoing) -> None:
        try:
            self.channels["email"].send(msg)
        except Exception as exc:
            log.warning("A security note was not sent: %s", type(exc).__name__)

    def login(self, email: str, password: str, code: str = "", device: str = "", known: str = "", ticket: str = "") -> tuple[str, str]:
        """Returns (session token, device token). Five wrong passwords or codes lock the account for 15 minutes.
        A device that is not known yet also needs the codes from email and mobile."""
        wrong = Problem("Wrong email or password. After 5 wrong tries the account is locked for 15 minutes.", 401)
        found = self._account_by_email(email)
        if not found:
            check_password(password, _DUMMY)
            raise wrong
        account_id, _ = found
        with self._locks[account_id]:
            account = self._account(account_id)
            now = time.time()
            if now < account["locked_until"] or not check_password(password, account["password"]):
                if now >= account["locked_until"]:
                    account["failed"] += 1
                    if account["failed"] >= 5:
                        account.update(failed=0, locked_until=now + 900)
                    self.store.put(acct(account_id), account)
                raise wrong
            passed = ticket and self._pass_login(account_id, account, ticket)
            if account.get("totp") and not passed:  # a passed ticket was only given after this step
                code = re.sub(r"\s", "", code)
                if not code:
                    raise Problem("Now type the 6-digit code from your authenticator app.", 401, need="code")
                step = totp.match(account["totp"], code, account["totp_step"])
                if step is None:
                    account["failed"] += 1
                    if account["failed"] >= 5:
                        account.update(failed=0, locked_until=now + 900)
                    self.store.put(acct(account_id), account)
                    raise Problem("That code is not right. Wait for the next one and try again.", 401, need="code")
                account["totp_step"] = step
            if account["failed"] or account.get("totp"):
                account["failed"] = 0
                self.store.put(acct(account_id), account)
            if account.get("suspended"):
                raise Problem("This account is paused. Please contact us.", 403)
        trust = "" if passed else self._trusted(account_id, known)
        if not passed and not trust:
            self._pass_login(account_id, account, "", ask=True)  # sends the codes and raises, unless in test mode
        if passed:
            self._tell(account["email"], "new device signed in", f"Your account was opened on a new device: {device or 'unknown device'}.")
        return self._new_session(account_id, device, bool(passed), trust, recent=bool(account.get("totp")) and not any(self.codes.live().values()))

    def _pass_login(self, account_id: str, account: dict, ticket: str, ask: bool = False) -> bool:
        if not ask:
            return self.codes._take(ticket, "login", account_id)
        return self.codes.require("login", account_id, "", self._addresses(account), recovery=account["recovery"])

    # ---------------------------------------------------------------- codes by email and mobile
    def fresh(self, account_id: str, sid: str, seconds: int = FRESH_SECONDS) -> None:
        """Before a security step: the codes from email and mobile, unless given on this device in the last minutes."""
        session = self.store.get(acct(account_id), f"session-{sid}")
        if not session:
            raise NotFound
        if time.time() - session.get("proved", 0) > seconds:
            account = self._account(account_id)
            to = self._addresses(account)
            if account.get("totp") and not (to["phone"] and self.codes.live()["phone"]):
                to["app"] = account_id
            self.codes.require("session", f"{account_id}:{sid}", "", to, recovery=account["recovery"])

    def _totp_right(self, account_id: str, code: str) -> bool:
        with self._locks[account_id]:
            account = self._account(account_id)
            step = account.get("totp") and totp.match(account["totp"], code, account["totp_step"])
            if step:
                self.store.put(acct(account_id), {**account, "totp_step": step})
            return bool(step)

    def verify(self, ticket: str, given: dict[str, str]) -> dict:
        """Checks typed codes. A used recovery code is replaced, and the new one is in the answer."""
        doc, rescued = self.codes.check(ticket, given)
        account_id, _, sid = doc["subject"].partition(":")
        if doc["purpose"] not in ("login", "session"):
            return {}
        with self._locks[account_id]:
            account = self._account(account_id)
            if "email" in doc["ok"]:
                account["email_ok"] = account.get("email_ok") or time.time()
            new = self._recovery() if rescued else ""
            if new:
                account["recovery"] = recovery_hash(new)
            self.store.put(acct(account_id), account)
            session = doc["purpose"] == "session" and self.store.get(acct(account_id), f"session-{sid}")
            if session:
                self.store.put(acct(account_id), {**session, "proved": time.time()}, SESSION_SECONDS)
        if new:
            self._tell(account["email"], "recovery code used", "Your recovery code was used in place of a code from your email or mobile. The app showed a new one.")
        return {"recovery": new} if new else {}

    def change_email(self, account_id: str, sid: str, email: str, password: str, ticket: str = "") -> None:
        email = email.strip().lower()
        account = self._account(account_id)
        if not check_password(password, account["password"]):
            raise Problem("Your password is not right.")
        if not re.fullmatch(EMAIL, email):
            raise Problem("Please enter a valid email address.")
        if email == account["email"] and (account.get("email_ok") or not self.codes.live()["email"]):
            raise Problem("This is your email address already.")
        taken = self.store.get("email", digest(email))
        if taken and taken["account"] != account_id:
            raise Problem("There is already an account with this email.")
        self.fresh(account_id, sid)
        proved = self.codes.require("email", f"{account_id}:{email}", ticket, {"email": email})
        with self._locks[account_id]:
            account = self._account(account_id)
            old = account["email"]
            if email != old:
                try:
                    self.store.create("email", {"id": digest(email), "account": account_id, "kind": "email", "ts": time.time()})
                except Exists:
                    raise Problem("There is already an account with this email.") from None
            account.update(email=email, email_ok=time.time() if proved else 0)
            self.store.put(acct(account_id), account)
            if email != old:
                self.store.delete("email", digest(old))
        if email != old:
            self._tell(old, "email address changed", f"Your account now uses {email}.")

    def change_phone(self, account_id: str, sid: str, phone: str, ticket: str = "") -> None:
        phone = clean_phone(phone)
        if not phone:
            raise Problem("Please enter a 10-digit mobile number, or one that starts with + and the country code.")
        self.fresh(account_id, sid)
        proved = self.codes.require("phone", f"{account_id}:{phone}", ticket, {"phone": phone})
        with self._locks[account_id]:
            account = self._account(account_id)
            account.update(phone=phone, phone_ok=time.time() if proved else 0)
            self.store.put(acct(account_id), account)
        self._tell(account["email"], "mobile number changed", f"Codes now go to the mobile that ends in {phone[-4:]}.")

    # ---------------------------------------------------------------- second sign-in step
    def totp_start(self, account_id: str) -> dict:
        with self._locks[account_id]:
            account = self._account(account_id)
            if account.get("totp"):
                raise Problem("The extra sign-in lock is on already.")
            account["totp_new"] = totp.new_secret()
            self.store.put(acct(account_id), account)
        return {"secret": account["totp_new"], "url": totp.address(account["totp_new"], account["email"], self.cfg.product_name)}

    def totp_on(self, account_id: str, code: str) -> None:
        """Only a working code switches it on, so nobody locks themselves out."""
        with self._locks[account_id]:
            account = self._account(account_id)
            step = account.get("totp_new") and totp.match(account["totp_new"], re.sub(r"\s", "", code))
            if not step:
                raise Problem("That code is not right. Check that the app shows this account, and try the next code.")
            account.update(totp=account.pop("totp_new"), totp_step=step)
            self.store.put(acct(account_id), account)

    def totp_off(self, account_id: str, password: str) -> None:
        with self._locks[account_id]:
            account = self._account(account_id)
            if not check_password(password, account["password"]):
                raise Problem("Your password is not right.")
            account.pop("totp", None)
            self.store.put(acct(account_id), account)

    # ---------------------------------------------------------------- signed-in devices
    def sessions(self, account_id: str, sid: str) -> list[dict]:
        return [
            {"id": s["id"].removeprefix("session-"), "device": s.get("device") or "Unknown device", "since": s["ts"], "seen": s.get("seen", s["ts"]), "this": s["id"] == f"session-{sid}"}
            for s in self.store.list(acct(account_id), "session")
        ]

    def end_session(self, account_id: str, which: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{16}", which) or not self.store.get(acct(account_id), f"session-{which}"):
            raise NotFound
        trust = (self.store.get(acct(account_id), f"session-{which}") or {}).get("trust")
        if trust:  # signing in there again then needs the codes
            self.store.delete(acct(account_id), f"trust-{trust}")
        self.logout(account_id, which)

    def session(self, token: str, admin: bool = False) -> tuple[str, str] | None:
        """(account id, session id) for a valid session cookie. Admin and customer sessions never stand in for each other."""
        m = re.fullmatch(r"([0-9a-f]{16})\.([0-9a-f]{16})\.([\w-]{20,80})", token or "", re.ASCII)
        doc = m and self.store.get(acct(m[1]), f"session-{m[2]}")
        if not doc or not hmac.compare_digest(doc["hash"], digest(m[3])):
            return None
        if bool(doc.get("admin")) != admin or admin and time.time() - doc["ts"] > ADMIN_SECONDS:
            return None
        if time.time() - doc.get("seen", 0) > 3600:  # an hour is exact enough, and saves writes
            self.store.put(acct(m[1]), {**doc, "seen": time.time()}, SESSION_SECONDS)
        return m[1], m[2]

    def logout(self, account_id: str, sid: str) -> None:
        """A signed-out device must not ring either."""
        self.store.delete(acct(account_id), f"session-{sid}")
        for p in self.store.list(acct(account_id), "push"):
            if p.get("session") == sid:
                self.store.delete(acct(account_id), p["id"])

    def _end_sessions(self, account_id: str, keep: str = "") -> None:
        mine = (self.store.get(acct(account_id), f"session-{keep}") or {}).get("trust") if keep else ""
        for t in self.store.list(acct(account_id), "trust"):
            if t["id"] != f"trust-{mine}":
                self.store.delete(acct(account_id), t["id"])
        for s in self.store.list(acct(account_id), "session"):
            if s["id"] != f"session-{keep}":
                self.store.delete(acct(account_id), s["id"])
        for p in self.store.list(acct(account_id), "push"):  # a signed-out phone must not ring either
            if p.get("session") != keep:
                self.store.delete(acct(account_id), p["id"])

    def reset(self, email: str, recovery: str, password: str, device: str = "", ticket: str = "") -> tuple[str, str, str]:
        """A new password. Needs two of: email code, mobile code, recovery code. In test mode the recovery code alone.
        Returns (session token, device token, new recovery code). It also switches the authenticator step off:
        this is the way back in when that app is lost."""
        self._check_new_password(password)
        found = self._account_by_email(email)
        to = self._addresses(found[1]) if found else {"email": email.strip().lower(), "phone": ""}
        if self.codes.live()["email"] and not self.codes.live()["phone"]:  # then the authenticator can be the second proof
            to["app"] = found[0] if found and found[1].get("totp") else ""
        proved = self.codes.require("reset", digest(email.strip().lower()), ticket, to, recovery=found[1]["recovery"] if found else "", proved=False, two_of=True, real=bool(found))
        if not found or (not proved and not hmac.compare_digest(found[1]["recovery"], recovery_hash(recovery))):
            raise Problem("The email or the recovery code is not right.", 401)
        if found[1].get("suspended"):
            raise Problem("This account is paused. Please contact us.", 403)
        account_id = found[0]
        with self._locks[account_id]:
            account, code = self._account(account_id), self._recovery()
            account.update(password=hash_password(password), recovery=recovery_hash(code), failed=0, locked_until=0)
            account.pop("totp", None)
            self.store.put(acct(account_id), account)
            self._end_sessions(account_id)
        self._tell(account["email"], "new password set", "A new password was set with Forgot password. All devices were signed out.")
        return *self._new_session(account_id, device, proved), code

    def change_password(self, account_id: str, sid: str, old: str, new: str) -> None:
        self._check_new_password(new)
        with self._locks[account_id]:
            account = self._account(account_id)
            if not check_password(old, account["password"]):
                raise Problem("Your present password is not right.")
            account["password"] = hash_password(new)
            self.store.put(acct(account_id), account)
            self._end_sessions(account_id, keep=sid)
        self._tell(account["email"], "password changed", "Your password was changed and your other devices were signed out.")

    def new_recovery(self, account_id: str) -> str:
        """For an owner who lost the code but is still signed in. The old one stops working."""
        with self._locks[account_id]:
            account, code = self._account(account_id), self._recovery()
            self.store.put(acct(account_id), {**account, "recovery": recovery_hash(code)})
        self._tell(account["email"], "new recovery code", "A new recovery code was made in the app. The old one no longer works.")
        return code

    def rename(self, account_id: str, name: str) -> None:
        if not name.strip():
            raise Problem("Please enter your name.")
        with self._locks[account_id]:
            self.store.put(acct(account_id), {**self._account(account_id), "name": name.strip()})

    def delete_account(self, account_id: str, password: str) -> None:
        with self._locks[account_id]:
            account = self._account(account_id)
            if not check_password(password, account["password"]):
                raise Problem("Your password is not right.")
            self._erase(account_id, account)

    def _erase(self, account_id: str, account: dict) -> None:
        with self._locks[account_id]:
            self._forget_counts(account_id)
            for site in self._sites(account_id):
                self._drop_devices(site)
            for key in [k for k in self._due if k[0] == account_id]:
                self._forget(key)
            self.store.delete("email", digest(account["email"]))
            self.store.drop(acct(account_id))

    def _account(self, account_id: str) -> dict:
        doc = self.store.get(acct(account_id), "account")
        if not doc:
            raise NotFound
        return doc

    # ---------------------------------------------------------------- plans
    def _plan(self, account: dict) -> dict:
        return self.cfg.plan_by_id.get(account["plan"], self.cfg.plans[0])

    @staticmethod
    def _active_cameras(sites: list[dict]) -> int:
        return sum(c["active"] and not c.get("lost") for s in sites for c in s["cameras"].values())

    def _usage(self, account_id: str) -> dict:
        doc_id = f"usage-{datetime.now(ZoneInfo('Asia/Kolkata')):%Y-%m}"
        return self.store.get(acct(account_id), doc_id) or {"id": doc_id, "alerts": 0}

    # ---------------------------------------------------------------- sites
    def _sites(self, account_id: str) -> list[dict]:
        return sorted(self.store.list(acct(account_id), "site"), key=lambda s: s["ts"])

    def _site(self, account_id: str, site_id: str) -> dict:
        doc = self.store.get(acct(account_id), f"site-{site_id}")
        if not doc:
            raise NotFound
        return doc

    def add_site(self, account_id: str, name: str, timezone: str = "Asia/Kolkata") -> str:
        if not name.strip():
            raise Problem("Please give the site a name.")
        try:
            ZoneInfo(timezone)
        except Exception:
            raise Problem("Unknown time zone.") from None
        with self._locks[account_id]:
            if len(self._sites(account_id)) >= MAX_SITES:
                raise Problem(f"One account can have {MAX_SITES} sites.")
            site_id = secrets.token_hex(6)
            self.store.put(
                acct(account_id),
                {
                    "id": f"site-{site_id}", "kind": "site", "ts": time.time(), "name": name.strip(), "timezone": timezone,
                    "cameras": {}, "contacts": [], "devices": [], "paused_until": 0,
                },
            )
        return site_id

    def edit_site(self, account_id: str, site_id: str, name: str | None = None, pause: int | None = None, no_zones: bool | None = None) -> None:
        with self._locks[account_id]:
            site = self._site(account_id, site_id)
            if name is not None:
                if not name.strip():
                    raise Problem("Please give the site a name.")
                site["name"] = name.strip()
            if pause is not None:
                if pause and pause not in PAUSES:
                    raise Problem("Choose one of the offered pause lengths.")
                site["paused_until"] = time.time() + pause * 60 if pause else 0
            if no_zones is not None:
                site["no_zones"] = no_zones  # the guide then no longer asks for one
            self.store.put(acct(account_id), site)

    def _drop_devices(self, site: dict) -> None:
        for device_id in site["devices"]:
            self._end_key(device_id, "unlinked")

    def delete_site(self, account_id: str, site_id: str) -> None:
        with self._locks[account_id]:
            site = self._site(account_id, site_id)
            self._drop_devices(site)
            for a in self.store.list(acct(account_id), "alert"):
                if a["site"] == site_id:
                    self._forget((account_id, a["id"]))
                    for i in range(a["photos"]):
                        self._drop_photo(account_id, f"{a['id']}-{i}")
                    self.store.delete(acct(account_id), a["id"])
            for cam in site["cameras"]:
                self._drop_photo(account_id, self._still(site_id, cam))
            self.store.delete(acct(account_id), site["id"])

    # ---------------------------------------------------------------- cameras
    def edit_camera(self, account_id: str, site_id: str, camera_id: str, change: dict) -> None:
        with self._locks[account_id]:
            site = self._site(account_id, site_id)
            cam = site["cameras"].get(camera_id)
            if not cam:
                raise NotFound
            if change.get("active") and not cam["active"]:
                plan = self._plan(self._account(account_id))
                if self._active_cameras(self._sites(account_id)) >= plan["cameras"]:
                    raise Problem(f"Your {plan['name']} plan covers {plan['cameras']} active cameras. Switch another one off, or choose a bigger plan.", 409)
            if "label" in change:
                change["label"] = change["label"].strip() or cam["name"]
            if not change.get("animals", cam["animals"]) and not change.get("people", cam["people"]):
                raise Problem("Choose animals, people or both. To stop all alerts, switch the camera off.")
            if "zones" in change:
                zones = [{**z, "name": z["name"].strip(), "points": [[round(x, 4), round(y, 4)] for x, y in z["points"]]} for z in change["zones"]]
                if len({z["id"] for z in zones}) < len(zones) or not all(z["name"] for z in zones):
                    raise Problem("Every zone needs a name of its own.")
                if any(0 < len(z["points"]) < 3 for z in zones):
                    raise Problem("A zone needs at least three corners.")
                cam["zones"] = zones
            cam.update({k: change[k] for k in ("label", "active", "animals", "people", "start", "end") if k in change})
            cam["muted"] = 0
            self.store.put(acct(account_id), site)
            self.wake_cameras(site, camera_id)

    def remove_camera(self, account_id: str, site_id: str, camera_id: str) -> None:
        with self._locks[account_id]:
            site = self._site(account_id, site_id)
            if not site["cameras"].pop(camera_id, None):
                raise NotFound
            self._drop_photo(account_id, self._still(site_id, camera_id))
            self.store.put(acct(account_id), site)
            self.wake_cameras(site, camera_id)

    # ---------------------------------------------------------------- contacts
    def save_contact(self, account_id: str, site_id: str, contact_id: str | None, data: dict, ticket: str = "") -> str:
        name, phone, email = data["name"].strip(), clean_phone(data["phone"]), data["email"].strip()
        channels = [c for c in CHANNELS if c in data["channels"]]
        if not name:
            raise Problem("Please enter a name.")
        if not channels:
            raise Problem("Choose at least one way to reach them.")
        if set(channels) - {"email", "telegram"} and not phone:
            raise Problem("Please enter a 10-digit mobile number, or one that starts with + and the country code.")
        if "email" in channels and not re.fullmatch(EMAIL, email):
            raise Problem("Please enter a valid email address.")
        site = self._site(account_id, site_id)
        if contact_id and contact_id not in {c["id"] for c in site["contacts"]}:
            raise NotFound
        account = self._account(account_id)
        ask = {kind: to for kind, to in self._reached(phone, email, channels).items() if not self._agreed(account, kind, to)}
        if ask:
            if not self.codes.require("contact", f"{account_id}:{digest(json.dumps(ask, sort_keys=True))}", ticket, ask, proved=False):
                raise Problem("We can't ask this person just now. Please try again later.", 503)
            with self._locks[account_id]:
                account = self._account(account_id)
                account["agreed"] = [*account.get("agreed", []), *(digest(f"{k}:{to}") for k, to in ask.items())][-200:]
                self.store.put(acct(account_id), account)
        with self._locks[account_id]:
            site = self._site(account_id, site_id)
            person = {"id": contact_id or secrets.token_hex(4), "name": name, "phone": phone, "email": email, "step": data["step"], "channels": channels}
            if contact_id:
                if contact_id not in {c["id"] for c in site["contacts"]}:
                    raise NotFound
                person |= next({k: c.get(k, "") for k in ("telegram", "telegram_name")} for c in site["contacts"] if c["id"] == contact_id)
                site["contacts"] = [person if c["id"] == contact_id else c for c in site["contacts"]]
            else:
                if len(site["contacts"]) >= MAX_CONTACTS:
                    raise Problem(f"One site can have {MAX_CONTACTS} people.")
                site["contacts"].append(person)
            site["contacts"].sort(key=lambda c: c["step"])
            self.store.put(acct(account_id), site)
        return person["id"]

    def _reached(self, phone: str, email: str, channels: list[str]) -> dict[str, str]:
        """The addresses that really get something. Telegram is not here: that person pressed Start themselves."""
        live = [c for c in channels if self.channels[c].live]
        return ({"their_email": email.lower()} if "email" in live else {}) | ({"their_phone": phone} if PAID & set(live) else {})

    @staticmethod
    def _agreed(account: dict, kind: str, to: str) -> bool:
        own = account["email"] if kind == "their_email" and account.get("email_ok") else account.get("phone") if kind == "their_phone" and account.get("phone_ok") else None
        return to == own or digest(f"{kind}:{to}") in account.get("agreed", [])

    def _unsure(self, account: dict, c: dict) -> list[str]:
        """Ways of a person that stay silent until they have agreed. Happens when a way was connected later."""
        open_ = {k for k, to in self._reached(c["phone"], c["email"], c["channels"]).items() if not self._agreed(account, k, to)}
        return [ch for ch in c["channels"] if self.channels[ch].live and ("their_email" if ch == "email" else "their_phone" if ch in PAID else "") in open_]

    def remove_contact(self, account_id: str, site_id: str, contact_id: str) -> None:
        with self._locks[account_id]:
            site = self._site(account_id, site_id)
            left = [c for c in site["contacts"] if c["id"] != contact_id]
            if len(left) == len(site["contacts"]):
                raise NotFound
            site["contacts"] = left
            self.store.put(acct(account_id), site)

    # ---------------------------------------------------------------- the app for the site phone
    def app_link(self, account_id: str) -> str:
        """Only a signed-in owner gets it, for the site phone, where nobody should sign in. It ends after a day."""
        if not self.cfg.site_app_url:
            raise Problem("The site app can't be downloaded yet. Please try again later.")
        ref = secrets.token_urlsafe(9)
        self.store.put("get", {"id": ref, "account": account_id}, 86400)
        return f"{self.cfg.public_url}/get/{ref}"

    def app_address(self, ref: str) -> str:
        found = self.store.get("get", ref) if re.fullmatch(r"[\w-]{12}", ref, re.ASCII) else None
        return self.cfg.site_app_url if found else ""

    # ---------------------------------------------------------------- site phones
    def link_code(self, account_id: str, site_id: str, replaces: str = "") -> dict:
        """With `replaces` (one of the site's phones), the new phone takes over that phone's cameras."""
        if replaces and replaces not in self._site(account_id, site_id)["devices"]:
            raise NotFound
        self._site(account_id, site_id)
        for _ in range(5):
            code = f"{secrets.randbelow(10**8):08d}"
            try:
                self.store.create("link", {"id": code, "account": account_id, "site": site_id, "replaces": replaces}, LINK_SECONDS)
                return {"code": code, "url": f"{self.cfg.public_url}/link?code={code}", "seconds": LINK_SECONDS}
            except Exists:
                continue
        raise Problem("Please try again.", 503)

    def link(self, code: str, device_name: str, version: str, api: int = 1, public_key: str = "") -> dict:
        code = re.sub(r"\D", "", code)
        found = self.store.get("link", code) if len(code) == 8 else None
        if not found:
            raise Problem("This code is wrong or too old. Get a new one in the owner app.", 404)
        account_id = found["account"]
        with self._locks[account_id]:
            if not self.store.get("link", code):  # used at the same moment
                raise Problem("This code was already used. Get a new one in the owner app.", 404)
            self.store.delete("link", code)
            site = self._site(account_id, found["site"])
            device_id, secret = secrets.token_hex(8), secrets.token_urlsafe(32)
            now = time.time()
            self.store.put(
                "device",
                {
                    "id": device_id, "kind": "device", "ts": now, "hash": digest(secret), "account": account_id, "site": found["site"],
                    "name": device_name.strip() or "Site phone", "version": version, "last_seen": now, "silent": False,
                    "replaces": found.get("replaces") if found.get("replaces") in site["devices"] else "",
                },
            )
            if api >= 2:
                d = self.store.get("device", device_id)
                before = self.store.get("device", d["replaces"]) if d["replaces"] else None
                inherited = self._without_logins(before["setup"]) if before and before.get("setup") else None if before else site.pop("left", None)
                d.update(api=2, rev=0, applied=0, public_key=public_key, busy_until=now + 600, heir=bool(inherited), **({"setup": inherited} if inherited else {}))
                self.store.put("device", d)
            site["devices"].append(device_id)
            self.store.put(acct(account_id), site)
        old = self.store.get("device", found["replaces"]) if found.get("replaces") else None
        cameras = [{"id": c["cid"], "name": c["name"], "channel": c.get("channel")} for k, c in site["cameras"].items() if c.get("lost") or (old and k.startswith(old["id"] + "-"))]
        extra = {"replaces": {"name": old["name"] if old else "", "cameras": cameras}} if cameras or old else {}
        return {**extra, "key": f"{device_id}.{secret}", "site_name": site["name"], "server": self.cfg.public_url, "heartbeat_seconds": self.cfg.heartbeat_seconds, "account": self.opaque(account_id)}

    def device_for_key(self, key: str) -> dict | None:
        m = re.fullmatch(r"([0-9a-f]{16})\.([\w-]{20,80})", key or "", re.ASCII)
        doc = m and self.store.get("device", m[1])
        if not doc or not hmac.compare_digest(doc["hash"], digest(m[2])):
            return None
        if doc["kind"] == "replaced":
            raise Problem("Another phone has taken over from this one.", 401, reason="replaced")
        if doc["kind"] == "unlinked":
            raise Problem("The owner has unlinked this phone.", 401, reason="unlinked")
        return doc

    def remove_device(self, account_id: str, site_id: str, device_id: str) -> None:
        with self._locks[account_id]:
            site = self._site(account_id, site_id)
            if device_id not in site["devices"]:
                raise NotFound
            self._retire(site, device_id)
            self.store.put(acct(account_id), site)

    def _retire(self, site: dict, device_id: str, replaced: bool = False) -> None:
        """The phone's key stops working at once. Its cameras keep their settings and wait for the next phone."""
        old = self._end_key(device_id, "replaced" if replaced else "unlinked")
        if old and old.get("setup") and not replaced:  # the next phone of this site starts with these, and asks for the logins
            site["left"] = self._without_logins(old["setup"])
        site["devices"].remove(device_id)
        for k, c in site["cameras"].items():
            if k.startswith(device_id + "-"):
                c.update(lost=True, online=False)

    def _end_key(self, device_id: str, why: str) -> dict | None:
        """Lets that phone know it may stop and forget its cameras. On any other refusal it keeps watching."""
        old = self.store.get("device", device_id)
        if old:
            self.store.put("device", {"id": device_id, "kind": why, "ts": time.time(), "hash": old["hash"]}, 90 * 86400)
        return old

    @staticmethod
    def _without_logins(setup: dict) -> dict:
        return {**setup, "recorders": [{**r, "login": "", "needs_login": True} for r in setup["recorders"]]}

    def _take_over(self, account_id: str, site: dict, device: dict, now: float) -> None:
        """The new phone has shown that it works: now, and not before, the old one is retired."""
        old = self.store.get("device", device["replaces"])
        device["replaces"] = ""
        self.store.put("device", device)
        if old and old["id"] in site["devices"]:
            self._retire(site, old["id"], replaced=True)
            self._new_alert(
                account_id, device["site"], site, "alert-" + secrets.token_hex(12), now, "info", now, kind="health",
                text=f"{device['name']} has taken over from {old['name']}. Check that every camera is watching.",
            )

    def _found_again(self, account_id: str, site: dict, key: str, cid: str, name: str) -> dict | None:
        """A camera that an earlier phone watched, by its id or else its name: it keeps its settings."""
        name = name or "\0"
        lost = [(k, c) for k, c in site["cameras"].items() if c.get("lost")]
        hit = next((x for x in lost if x[1]["cid"] == cid), None) or next((x for x in lost if x[1]["name"] == name), None)
        if not hit:
            return None
        old_key, cam = hit
        if cam["active"]:
            others = [s for s in self._sites(account_id) if s["id"] != site["id"]] + [site]
            if self._active_cameras(others) >= self._plan(self._account(account_id))["cameras"]:
                cam.update(active=False, over_plan=True)
        site_id = site["id"].removeprefix("site-")
        photo = self._get_photo(account_id, self._still(site_id, old_key))
        if photo:
            self._put_photo(account_id, self._still(site_id, key), photo, self.cfg.retention_days * 86400)
            self._drop_photo(account_id, self._still(site_id, old_key))
        del site["cameras"][old_key]
        cam.update(cid=cid, lost=False)
        site["cameras"][key] = cam
        return cam

    @staticmethod
    def _camera_key(device_id: str, cid: str) -> str:
        """Safe in addresses and ids, whatever the phone calls its camera."""
        return f"{device_id}-{cid if re.fullmatch(r'[A-Za-z0-9_-]{1,40}', cid, re.ASCII) else digest(cid)[:16]}"

    def _add_camera(self, account_id: str, site: dict, key: str, cid: str, name: str) -> dict | None:
        if again := self._found_again(account_id, site, key, cid, name):
            return again
        if len(site["cameras"]) >= MAX_CAMERAS_PER_SITE:
            return None
        plan = self._plan(self._account(account_id))
        room = self._active_cameras([s for s in self._sites(account_id) if s["id"] != site["id"]] + [site]) < plan["cameras"]
        cam = {
            "cid": cid, "name": name, "label": name, "active": room, "over_plan": not room, "animals": True, "people": True,
            "start": 0, "end": 0, "online": True, "on": True, "muted": 0, "photo_at": 0, "since": time.time(),
        }
        site["cameras"][key] = cam
        return cam

    def muted(self, site: dict, device_id: str) -> list[str]:
        return [c["cid"] for k, c in site["cameras"].items() if k.startswith(device_id + "-") and not c["active"]]

    def heartbeat(self, device: dict, body: dict, now: float | None = None) -> dict:
        now = now or time.time()
        account_id = device["account"]
        with self._locks[account_id]:
            site = self._site(account_id, device["site"])
            stored = self.store.get("device", device["id"])
            if not stored:
                raise NotFound
            was_silent = stored["silent"]
            if was_silent:
                self.count(account_id, now, down=now - stored["last_seen"])
            stored.update({k: body[k] for k in ("battery", "charging", "temp_c") if body.get(k) is not None})
            stored.update(last_seen=now, silent=False, version=body.get("app_version") or stored["version"])
            self.store.put("device", stored)
            cameras = body.get("cameras")
            offline = set(body.get("cameras_offline") or [])
            if stored.get("replaces"):
                works = any(c.get("online", True) and c.get("on", True) for c in cameras) if cameras is not None else body.get("cameras_total", 0) > len(offline)
                if not works:  # still being set up: the old phone keeps watching, and its settings stay with it
                    return {"ok": True, "site_name": site["name"], "heartbeat_seconds": self.cfg.heartbeat_seconds, "muted": []}
                self._take_over(account_id, site, stored, now)
            if cameras is None:  # the older format names only the cameras that are down
                cameras = [{"name": n, "online": False} for n in offline]
                for k, c in site["cameras"].items():
                    if k.startswith(device["id"] + "-") and c["name"] not in offline:
                        c["online"] = True
            else:
                seen = set()
                for c in cameras:
                    seen.add(self._camera_key(device["id"], c.get("id") or c["name"]))
                for k in [k for k in site["cameras"] if k.startswith(device["id"] + "-") and k not in seen]:
                    self._drop_photo(account_id, self._still(device["site"], k))
                    del site["cameras"][k]  # taken out on the phone
            for c in cameras:
                cid = c.get("id") or c["name"]
                key = self._camera_key(device["id"], cid)
                cam = site["cameras"].get(key) or self._add_camera(account_id, site, key, cid, c["name"])
                if cam:
                    if cam["label"] == cam["name"]:
                        cam["label"] = c["name"]
                    if c.get("channel") is not None:
                        cam["channel"] = c["channel"]
                    cam.update(name=c["name"], online=c.get("online", True), on=c.get("on", True))
            self.store.put(acct(account_id), site)
        if was_silent:
            self._health(account_id, device["site"], f"{stored['name']} is back online. The site is being watched again.", now)
        return {"ok": True, "site_name": site["name"], "heartbeat_seconds": self.cfg.heartbeat_seconds, "muted": self.muted(site, device["id"])}

    # ---------------------------------------------------------------- photos
    @staticmethod
    def _still(site_id: str, camera_id: str) -> str:
        return f"still-{site_id}-{camera_id}"

    def _put_photo(self, account_id: str, photo_id: str, data: bytes, ttl: int | None) -> None:
        text = base64.b64encode(data).decode()
        parts = [text[i : i + PHOTO_CHUNK] for i in range(0, len(text), PHOTO_CHUNK)]
        for i, part in reversed(list(enumerate(parts))):
            self.store.put(acct(account_id), {"id": f"photo-{photo_id}-{i}", "parts": len(parts), "jpeg": part}, ttl)

    def _get_photo(self, account_id: str, photo_id: str) -> bytes | None:
        first = self.store.get(acct(account_id), f"photo-{photo_id}-0")
        if not first:
            return None
        parts = [first] + [self.store.get(acct(account_id), f"photo-{photo_id}-{i}") for i in range(1, first["parts"])]
        return base64.b64decode("".join(p["jpeg"] for p in parts)) if all(parts) else None

    def _drop_photo(self, account_id: str, photo_id: str) -> None:
        first = self.store.get(acct(account_id), f"photo-{photo_id}-0")
        for i in range(first["parts"] if first else 0):
            self.store.delete(acct(account_id), f"photo-{photo_id}-{i}")

    def camera_photo(self, device: dict, cid: str, data: bytes) -> None:
        account_id, key = device["account"], self._camera_key(device["id"], cid)
        with self._locks[account_id]:
            site = self._site(account_id, device["site"])
            cam = site["cameras"].get(key)
            if not cam:
                raise NotFound
            if not cam["active"]:
                return  # switched off: we keep no pictures from it
            self._put_photo(account_id, self._still(device["site"], key), data, self.cfg.retention_days * 86400)
            cam["photo_at"] = time.time()
            self.store.put(acct(account_id), site)

    def still(self, account_id: str, site_id: str, camera_id: str) -> bytes | None:
        return self._get_photo(account_id, self._still(site_id, camera_id))

    def alert_photo(self, account_id: str, alert_id: str, n: int) -> bytes | None:
        return self._get_photo(account_id, f"{alert_id}-{n}")

    # ---------------------------------------------------------------- alerts
    def report(self, device: dict, r: dict, photos: list[bytes], now: float | None = None) -> dict:
        """A detection or a message from a site phone. The same uid twice is one alert."""
        now = now or time.time()
        account_id, site_id = device["account"], device["site"]
        alert_id = "alert-" + digest(f"{device['id']}:{r['uid']}")[:24]
        with self._locks[account_id]:
            site = self._site(account_id, site_id)
            answer = {"id": alert_id, "new": False, "muted": self.muted(site, device["id"])}
            if self.store.get(acct(account_id), alert_id) or self.store.get(acct(account_id), f"seen-{alert_id}"):
                return answer
            age = max(0.0, r["sent_at"] - r["ts"])
            ts = now - age
            stored = self.store.get("device", device["id"])
            if stored:
                stored["last_seen"] = max(now, stored["last_seen"])
                self.store.put("device", stored)
                if stored.get("replaces") and r["kind"] == "detection" and not r.get("test"):
                    self._take_over(account_id, site, stored, now)
                    self.store.put(acct(account_id), site)
            if r["kind"] == "health":
                self._new_alert(account_id, site_id, site, alert_id, ts, "info", now, kind="health", text=r.get("text", ""))
                return {**answer, "new": True}
            cid = r.get("camera_id") or r["camera"]
            key = self._camera_key(device["id"], cid)
            cam = site["cameras"].get(key) or next((c for k, c in site["cameras"].items() if k.startswith(device["id"] + "-") and c["name"] == r["camera"]), None)
            if not cam:
                make = self._found_again if device.get("api") == 2 else self._add_camera  # there only the owner adds cameras
                cam = make(account_id, site, key, cid, r["camera"])
                self.store.put(acct(account_id), site)
            test = bool(r.get("test"))
            if cam and not test and not self._wanted(site, cam, r["species"], ts, r.get("zone", "")):
                cam["muted"] += 1
                self.store.put(acct(account_id), site)
                self._seen(account_id, alert_id)
                return answer
            where = cam["label"] if cam else r["camera"]
            late = age > self.cfg.late_seconds
            urgent = bool(r.get("urgent") and r.get("zone"))
            parent = None if test else self._same_sighting(account_id, site_id, cid, r["species"], ts, late, r.get("zone", ""))
            louder = bool(parent and urgent and not late and ts >= site["paused_until"] and now - parent.get("urgent_at", 0) > self.cfg.group_seconds)
            if louder and parent["status"] == "confirmed":
                parent = None  # somebody saw the first one, not this: a new alert, and their answer stays as it is
            if parent:
                room = MAX_PHOTOS - parent["photos"]
                for i, p in enumerate(photos[: min(1, room)]):
                    self._put_photo(account_id, f"{parent['id']}-{parent['photos'] + i}", p, self.cfg.retention_days * 86400)
                    if louder:
                        parent["lead"] = parent["photos"]  # the photo that goes with the new text
                    parent["photos"] += 1
                parent["repeats"] += 1
                parent["last_ts"] = max(parent.get("last_ts", 0), ts)
                if louder:
                    parent.update(urgent_at=now, seen_at=ts, text=r.get("text", "")[:200] or parent["text"])
                    self._call_again(account_id, parent, site, now)
                self._save_alert(account_id, parent)
                self._seen(account_id, alert_id)
                return answer
            for i, p in enumerate(photos[:3]):
                self._put_photo(account_id, f"{alert_id}-{i}", p, self.cfg.retention_days * 86400)
            status = "paused" if ts < site["paused_until"] and not test else "info" if late else "open"
            self._new_alert(
                account_id, site_id, site, alert_id, ts, status, now, camera=where, camera_id=cid, species=r["species"], zone=r.get("zone", ""), watch=r.get("watch", ""), text=r.get("text", "")[:200] if r.get("zone") else "", rule=r.get("rule", ""),
                confidence=r.get("confidence"), photos=min(3, len(photos)), test=test, late=late,
                **({"urgent_at": now} if urgent else {}),
            )
        return {**answer, "new": True}

    def _seen(self, account_id: str, alert_id: str) -> None:
        self.store.put(acct(account_id), {"id": f"seen-{alert_id}"}, 7 * 86400)

    @staticmethod
    def _wanted(site: dict, cam: dict, species: str, ts: float, zone: str = "") -> bool:
        local = datetime.fromtimestamp(ts, ZoneInfo(site["timezone"]))
        if zone:  # it has hours of its own, and the phone may still know one that the owner has just removed
            minute, z = local.hour * 60 + local.minute, next((z for z in cam.get("zones", []) if z["id"] == zone), None)
            return bool(cam["active"] and z) and any(in_hours((minute - late) % 1440, z["start"], z["end"]) for late in (0, 1, 2))
        kind = "people" if species == "person" else "animals"
        return cam["active"] and cam[kind] and in_hours(local.hour * 60 + local.minute, cam["start"], cam["end"])

    def _same_sighting(self, account_id: str, site_id: str, cid: str, species: str, ts: float, late: bool, zone: str = "") -> dict | None:
        """A false alarm must never hide the real thing that comes after it, nor a delayed report a live one."""
        for a in self.store.list(acct(account_id), "alert", limit=50, since=ts - self.cfg.group_seconds):
            if (
                a["site"] == site_id and a.get("camera_id") == cid and a.get("species") == species and a.get("zone", "") == zone and not a["test"]
                and a["status"] in (("info",) if late else ("open", "confirmed"))
                and abs(max(a["ts"], a.get("last_ts", 0)) - ts) <= self.cfg.group_seconds and ts - a["ts"] <= 6 * self.cfg.group_seconds
            ):
                return a
        return None

    def _new_alert(self, account_id: str, site_id: str, site: dict, alert_id: str, ts: float, status: str, now: float, **extra) -> dict:
        a = {
            "id": alert_id, "kind": "alert", "type": "detection", "ts": ts, "received": now, "site": site_id, "site_name": site["name"],
            "timezone": site["timezone"], "camera": "", "species": "", "rule": "", "confidence": None, "text": "", "photos": 0, "repeats": 0,
            "test": False, "late": False, "status": status, "step": 0, "round": 1, "next_at": None, "messages": [], "closed_by": "", "closed_at": None,
            **{("type" if k == "kind" else k): v for k, v in extra.items()},
        }
        if self._account(account_id).get("suspended"):
            a["status"] = status = "paused"
        if a["type"] == "detection" and not a["test"]:
            self.count(account_id, ts, alerts=1)
        if status in ("open", "info"):
            a["push"] = self._push(account_id)
            urgent = a["species"] in BIG_ANIMALS or a.get("zone") or a["test"] or not a["push"]
            if status == "open" and not urgent:
                a["next_at"] = now + self.cfg.app_first_seconds
            elif a.get("level") == "warn" or not self._next_step(account_id, a, site, now):
                a["next_at"] = now + 900 if status == "open" else None  # nobody to call: leave it open for the app
            self.store.put("due", {"id": alert_id, "kind": "due", "ts": now, "account": account_id})
            self._due[(account_id, alert_id)] = 0.0
        self._save_alert(account_id, a)
        return a

    def _call_again(self, account_id: str, a: dict, site: dict, now: float) -> None:
        """It became urgent while nobody had answered: everybody is told again, from the first person on."""
        if self._account(account_id).get("suspended"):
            return
        for m in a["messages"]:
            m["round"] = 0  # before it was urgent
            if m["status"] == "queued":
                m["status"] = "cancelled"
        a.update(step=0, round=1, push=self._push(account_id))
        if not self._next_step(account_id, a, site, now):
            a["next_at"] = now + 900
        self.store.put("due", {"id": a["id"], "kind": "due", "ts": now, "account": account_id})
        self._due[(account_id, a["id"])] = 0.0

    def _save_alert(self, account_id: str, a: dict) -> None:
        self.store.put(acct(account_id), a, self.cfg.retention_days * 86400)

    def _health(self, account_id: str, site_id: str, text: str, now: float, level: str = "") -> None:
        """Level: bad, warn or good. A warning goes only to the app."""
        with self._locks[account_id]:
            site = self._site(account_id, site_id)
            self._new_alert(account_id, site_id, site, "alert-" + secrets.token_hex(12), now, "info", now, kind="health", text=text, level=level)

    def test_alert(self, account_id: str, site_id: str) -> str:
        with self._locks[account_id]:
            site = self._site(account_id, site_id)
            if not site["contacts"] and not self.store.list(acct(account_id), "push", limit=1):
                raise Problem("Add a person to alert first, or switch on alarms on this phone.")
            now = time.time()
            a = self._new_alert(account_id, site_id, site, "alert-" + secrets.token_hex(12), now, "open", now, camera="Test camera", species="person", test=True)
            self.store.put(acct(account_id), {**site, "tested": now})
        return a["id"]

    def _next_step(self, account_id: str, a: dict, site: dict, now: float, after: int = 0) -> bool:
        steps = sorted({c["step"] for c in site["contacts"] if c["step"] > after})
        if not steps:
            return False
        people = [c for c in site["contacts"] if c["step"] == steps[0]]
        for p in people:
            wanted = p["channels"]
            if a["status"] == "info":  # not urgent: do not ring, unless a call is the only way to reach them
                wanted = [ch for ch in wanted if ch != "call"] or wanted
            for ch in wanted:
                a["messages"].append(
                    {"n": len(a["messages"]), "contact": p["id"], "name": p["name"], "channel": ch, "step": steps[0], "round": a["round"],
                     "status": "queued", "attempts": 0, "at": now, "error": ""}
                )
        if not a["test"] and a["type"] == "detection":
            usage = self._usage(account_id)
            usage["alerts"] += len(people)
            self.store.put(acct(account_id), usage)
        a.update(step=steps[0], next_at=now + self.cfg.confirm_seconds)
        return True

    # ---------------------------------------------------------------- the worker
    def tick(self, now: float | None = None) -> None:
        """Everything that is due. Called every second."""
        now = now or time.time()
        for key, at in list(self._due.items()):
            if now >= at:
                try:
                    self._work(key, now)
                except Exception:  # one bad alert must not hold up the others
                    log.exception("Alert %s: error, trying again", key[1])
                    self._due[key] = now + 5
        if abs(now - self._last_silent_check) >= 60:
            self._last_silent_check = now
            self.find_silent(now)
        if now - self._metered >= 300:
            self._metered = now
            self.meter(now)
            self.save_notes(now)
        if self._due and self.cfg.public_url.startswith("https://") and now - self._last_awake > 60:
            self._last_awake = now  # a free server sleeps when nobody visits: not in the middle of an alert
            self.pool.submit(self._stay_awake)

    def _stay_awake(self) -> None:
        try:
            urllib.request.urlopen(f"{self.cfg.public_url}/healthz", timeout=20).close()
        except OSError as exc:
            log.warning("Could not reach our own address: %s", exc)

    def _forget(self, key: tuple[str, str]) -> None:
        self._due.pop(key, None)
        self.store.delete("due", key[1])

    def _work(self, key: tuple[str, str], now: float) -> None:
        account_id, alert_id = key
        with self._locks[account_id]:
            a = self.store.get(acct(account_id), alert_id)
            site = a and self.store.get(acct(account_id), f"site-{a['site']}")
            if not a or not site:
                return self._forget(key)
            for m in a["messages"]:
                if m["status"] == "sending" and now - m["at"] > STUCK_SECONDS:
                    m["status"] = "queued"  # cut off by a restart: twice is better than never
                if m["status"] == "queued" and a["status"] in ("confirmed", "false"):
                    m["status"] = "cancelled"
            was = a["status"]
            if a["status"] == "open" and a["next_at"] is not None:
                current = [m for m in a["messages"] if m["step"] == a["step"] and m["round"] == a["round"]]
                all_failed = bool(current) and all(m["status"] in ("failed", "cancelled") for m in current)
                time_up = now >= a["next_at"]
                if time_up or all_failed:
                    if not self._next_step(account_id, a, site, now, after=a["step"]) and time_up:
                        if a["step"] and a["round"] < self.cfg.rounds:
                            a["round"] += 1
                            if not self._next_step(account_id, a, site, now):
                                a["status"] = "unanswered"
                        else:
                            a["status"] = "unanswered"
            if was != a["status"] and not a["test"]:
                self.count(account_id, a["ts"], unanswered=1)
            due = [m for m in a["messages"] if m["status"] == "queued" and m["at"] <= now]
            people = {c["id"]: c for c in site["contacts"]}
            for m in due:
                m["status"] = "sending" if m["contact"] in people else "cancelled"
                m["at"] = now
            due = [m for m in due if m["status"] == "sending"]
            self._save_alert(account_id, a)
            photo = self.alert_photo(account_id, alert_id, a.get("lead", 0)) if due and a["photos"] and any(m["channel"] in ("email", "telegram") for m in due) else None
            waiting = [m["at"] + (STUCK_SECONDS if m["status"] == "sending" else 0) for m in a["messages"] if m["status"] in ("queued", "sending")]
            if a["status"] == "open" and a["next_at"] is not None:
                waiting.append(a["next_at"])
            if waiting:
                self._due[key] = min(waiting)
            else:
                self._forget(key)
        for m in due:
            self.pool.submit(self._send, account_id, a, site, dict(m), people[m["contact"]], photo)

    def _send(self, account_id: str, a: dict, site: dict, m: dict, person: dict, photo: bytes | None) -> None:
        channel = self.channels[m["channel"]]
        try:
            if m["channel"] in self._unsure(self._account(account_id), person):
                raise Unreachable("Not sent: this person has not confirmed yet. Press Confirm under People.")
            if m["channel"] in PAID and channel.live and self.billing(self._account(account_id))["state"] == "over":
                raise Unreachable("Not sent: the plan is not paid")
            subject, text = self.message_text(account_id, a, site, person["id"])
            when = datetime.fromtimestamp(a.get("seen_at", a["ts"]), ZoneInfo(site["timezone"])).strftime("%d %b, %I:%M %p")
            health = a["type"] == "health"
            facts = {"place": site["name"] if health else f"{site['name']}, {a['camera']}", "time": when, "text": a["text"], "what": ("Test: " if a["test"] else "") + headline(a), "link": text.rsplit("\n", 1)[-1]}
            buttons = self.alert_buttons(account_id, a, person["id"]) if a["status"] == "open" else []
            channel.send(Outgoing(m["channel"], person["phone"], person["email"], subject, text, photo, person.get("telegram", ""), "message" if health else "alert", facts, buttons))
            result = {"status": "sent" if channel.live else "test", "error": ""}
            self.count(account_id, **{f"{result['status']}_{m['channel']}": 1})
        except Unreachable as exc:
            result = {"status": "failed", "error": str(exc)}
        except Exception as exc:  # any provider failure: retry, then give up on this channel
            log.info("Alert %s: %s attempt %d failed: %s", a["id"], m["channel"], m["attempts"] + 1, exc)
            self.note("server", "sending", f"{NAMES[m['channel']]}: {scrub(exc)}", account_id=account_id)
            self.count(account_id, **{f"failed_{m['channel']}": 1})
            result = {"status": "queued" if m["attempts"] + 1 < self.cfg.send_attempts else "failed", "error": f"{exc}"[:200]}
        try:
            with self._locks[account_id]:
                fresh = self.store.get(acct(account_id), a["id"])
                if not fresh:
                    return
                target = fresh["messages"][m["n"]]
                target.update(result, attempts=m["attempts"] + 1, at=time.time())
                if result["status"] == "queued":
                    target["at"] += self.cfg.retry_seconds * target["attempts"]
                self._save_alert(account_id, fresh)
                if (account_id, a["id"]) in self._due:
                    self._due[(account_id, a["id"])] = 0.0
        except Exception:
            log.exception("Alert %s: result not saved", a["id"])

    def message_text(self, account_id: str, a: dict, site: dict, contact_id: str) -> tuple[str, str]:
        product = self.cfg.product_name
        when = datetime.fromtimestamp(a.get("seen_at", a["ts"]), ZoneInfo(site["timezone"])).strftime("%d %b, %I:%M %p")
        if a["type"] == "health":
            return f"{product}: message from {site['name']}", f"{product}: {site['name']}, {when}\n{a['text']}"
        what = headline(a) if a.get("zone") else f"{label(a['species'])} detected"
        head = "TEST, no danger" if a["test"] else "DELAYED ALERT" if a["late"] else "URGENT ALERT" if a.get("urgent_at") else "ALERT"
        lines = [f"{product} {head}: {what}", f"{site['name']}, {a['camera']}", when]
        lines += ["See the photo and answer:", f"{self.cfg.public_url}/a/{self.link_token(account_id, a['id'], contact_id)}"]
        return f"{product} {head}: {what} at {site['name']}", "\n".join(lines)

    def _patience(self, d: dict) -> float:
        """Two missed reports."""
        return 2 * self.cfg.report_seconds + 30 if d.get("api") == 2 else self.cfg.silent_seconds

    def find_silent(self, now: float) -> None:
        for d in self.store.list("device", "device"):
            if d["silent"] or d.get("replaces") or now - d["last_seen"] < self._patience(d):
                continue
            with self._locks[d["account"]]:
                fresh = self.store.get("device", d["id"])
                if not fresh or fresh["silent"] or fresh["last_seen"] != d["last_seen"]:
                    continue
                self.store.put("device", {**fresh, "silent": True})
                minutes = int((now - d["last_seen"]) // 60)
                last = "".join(f" Before that: {p['text']}" for p in fresh.get("problems", [])[:2])
                try:
                    self._health(d["account"], d["site"], f"No word from {d['name']} for {minutes} minutes. The site is not being watched. Check its power and internet.{last}", now, level="bad")
                except NotFound:
                    self.store.delete("device", d["id"])

    # ---------------------------------------------------------------- app alarms
    def add_push(self, account_id: str, sid: str, endpoint: str) -> None:
        if len(endpoint) > 1000 or not allowed(endpoint):
            raise Problem("This browser cannot receive alarms.")
        if len(self.store.list(acct(account_id), "push")) >= 20:
            raise Problem("Alarms are already on for 20 devices.")
        self.store.put(acct(account_id), {"id": f"push-{digest(endpoint)[:32]}", "kind": "push", "ts": time.time(), "endpoint": endpoint, "session": sid})

    def remove_push(self, account_id: str, endpoint: str) -> None:
        self.store.delete(acct(account_id), f"push-{digest(endpoint)[:32]}")

    def _push(self, account_id: str) -> int:
        """Rings every phone where the owner switched alarms on. Returns how many."""
        subs = self.store.list(acct(account_id), "push")
        for s in subs:
            self.pool.submit(self._push_one, account_id, s)
        return len(subs)

    def _push_one(self, account_id: str, sub: dict) -> None:
        try:
            self.pusher.send(sub["endpoint"])
        except Gone:
            self.store.delete(acct(account_id), sub["id"])
        except Exception as exc:
            log.warning("App alarm failed: %s", exc)

    # ---------------------------------------------------------------- answering
    def answer(self, account_id: str, alert_id: str, status: str, by: str) -> None:
        with self._locks[account_id]:
            a = self.alert(account_id, alert_id)
            if a["type"] != "detection":
                raise NotFound
            if not a["test"]:
                old = a["status"] if a["status"] in ("confirmed", "false") and a["status"] != status else ""
                if a["status"] != status:
                    self.count(account_id, a["ts"], **{status: 1}, **({old: -1} if old else {}))
            a.update(status=status, closed_by=by, closed_at=time.time(), next_at=None)
            self._save_alert(account_id, a)
            if (account_id, alert_id) in self._due:
                self._due[(account_id, alert_id)] = 0.0

    def link_token(self, account_id: str, alert_id: str, contact_id: str) -> str:
        body = f"{account_id}-{alert_id.removeprefix('alert-')}-{contact_id}"
        return f"{body}-{hmac.new(self._link_secret, body.encode(), hashlib.sha256).hexdigest()[:40]}"

    def open_link(self, token: str) -> dict | None:
        """The alert behind the link in a message, or None if the link is wrong or too old."""
        m = re.fullmatch(r"([0-9a-f]{16})-([0-9a-f]{24})-([0-9a-f]{8})-[0-9a-f]{40}", token, re.ASCII)
        if not m or not hmac.compare_digest(token, self.link_token(m[1], f"alert-{m[2]}", m[3])):
            return None
        a = self.store.get(acct(m[1]), f"alert-{m[2]}")
        site = a and self.store.get(acct(m[1]), f"site-{a['site']}")
        person = site and next((c for c in site["contacts"] if c["id"] == m[3]), None)
        return {"account": m[1], "alert": a, "person": person["name"]} if person else None

    # ---------------------------------------------------------------- what the app shows
    def alert(self, account_id: str, alert_id: str) -> dict:
        a = self.store.get(acct(account_id), alert_id) if re.fullmatch(r"alert-[0-9a-f]{24}", alert_id, re.ASCII) else None
        if not a:
            raise NotFound
        return a

    def alerts(self, account_id: str, before: float | None = None, limit: int = 40) -> list[dict]:
        return self.store.list(acct(account_id), "alert", limit=limit, before=before)

    def alarm(self, account_id: str) -> dict | None:
        """For the phone that was just rung: the newest thing it should show."""
        def rang(a: dict) -> float:
            return max(a["received"], a.get("urgent_at", 0))

        recent = [a for a in self.alerts(account_id, limit=20) if time.time() - rang(a) < 900 and a["status"] in ("open", "info", "unanswered")]
        return max(recent, key=rang) if recent else None

    def state(self, account_id: str) -> dict:
        account, now = self._account(account_id), time.time()
        sites = []
        for s in self._sites(account_id):
            devices = []
            for d in filter(None, (self.store.get("device", i) for i in s["devices"])):
                view = {k: d.get(k) for k in ("id", "name", "version", "last_seen", "battery", "charging", "temp_c", "replaces")}
                devices.append(view | {"online": now - d["last_seen"] < self._patience(d) and not (d.get("api") == 2 and d["silent"]), "heard": "battery" in d or bool(s["cameras"])} | self.phone_view(s, d))
            up = {d["id"] for d in devices if d["online"]}
            cameras = [{"id": k, **{x: v for x, v in c.items() if x != "cid"}, "lost": bool(c.get("lost")), "phone_online": k.split("-")[0] in up} for k, c in s["cameras"].items()]
            sites.append(
                {
                    "id": s["id"].removeprefix("site-"), "name": s["name"], "timezone": s["timezone"],
                    "paused_until": s["paused_until"] if s["paused_until"] > now else 0,
                    "tested": s.get("tested", 0), "no_zones": bool(s.get("no_zones")), "contacts": [{**c, "unsure": self._unsure(account, c)} for c in s["contacts"]], "devices": devices, "cameras": sorted(cameras, key=lambda c: c["since"]),
                }
            )
        return {
            "now": now,
            "account": {"name": account["name"], "email": account["email"], "plan": account["plan"], "trial": account["trial"], "two_step": bool(account.get("totp")), "free": bool(account.get("free")), "created": account["created"],
                        "phone": account.get("phone", ""), "email_ok": bool(account.get("email_ok")), "phone_ok": bool(account.get("phone_ok"))},
            "plan": {**self._plan(account), **self.price(self._plan(account))}, "billing": self.billing(account, now), "payments": self.store.list(acct(account_id), "payment", limit=12),
            "usage": {"alerts": self._usage(account_id)["alerts"], "cameras": self._active_cameras(self._sites(account_id))},
            "sites": sites,
            "alerts": self.alerts(account_id),
            "site_app": bool(self.cfg.site_app_url), "guide_url": self.cfg.guide_url,
            "push_devices": len(self.store.list(acct(account_id), "push")),
        }


class Worker(threading.Thread):
    def __init__(self, service: Service, every: float = 1.0):
        super().__init__(name="alert-worker", daemon=True)
        self.service = service
        self.every = every
        self._stop_event = threading.Event()

    def stop(self) -> None:
        """Azure puts the server to sleep every few minutes: what was measured since is saved first."""
        self._stop_event.set()
        try:
            self.service.meter(time.time())
            self.service.save_notes(time.time())
        except Exception:
            log.exception("Last numbers not saved")

    def run(self) -> None:
        while not self._stop_event.wait(self.every):
            try:
                self.service.tick()
            except Exception:  # one bad moment must not end alerting
                log.exception("Worker error, trying again")
