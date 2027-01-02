"""One-time codes that prove an owner holds an email address and a mobile.

Email codes go through the email channel. Mobile codes go through the sender named in WATCHDOG_PHONE_CODES.
A kind without a sender is in test mode: it is not asked for, and no code is made or shown anywhere.

A challenge belongs to one purpose and one subject (an account, a session, a new number). The app holds its
ticket, types the codes, and then repeats its request with the ticket. We keep only hashes, for ten minutes.
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Protocol

from ownerapp.channels import Channel, Outgoing
from ownerapp.common import Problem, digest
from ownerapp.settings import Settings
from ownerapp.store import Store

log = logging.getLogger(__name__)

CODE_SECONDS = 600
MAX_TRIES = 5  # wrong codes per challenge; a new sending gives five more
MAX_SENDS = 4  # per challenge
PER_HOUR = {True: 10, False: 4}  # codes to one address: after a right password or in a session, and without either


def recovery_hash(typed: str) -> str:
    return digest(re.sub(r"[\s-]", "", typed).upper())


class Sender(Protocol):
    own: bool  # True: we make the code and compare it. False: the provider does both.

    def send(self, to: str, code: str) -> str: ...  # returns the provider's reference, if it has one
    def check(self, ref: str, to: str, code: str) -> bool: ...


class OwnCode:
    """Our own code through one of the alert channels: email, or call, sms, whatsapp."""

    own = True

    def __init__(self, channel: Channel, kind: str, product: str):
        self.channel, self.kind, self.product = channel, kind, product

    def send(self, to: str, code: str) -> str:
        mail = self.kind == "email"
        shown = " ".join(code) if self.kind == "call" else code
        text = f"Your {self.product} code is {shown}. It ends in 10 minutes."
        if mail:
            text += "\n\nNever give this code to anyone, also not to us. If you did not ask for it, somebody may know your password: change it."
        self.channel.send(Outgoing(self.kind, "" if mail else to, to if mail else "", f"{code} is your {self.product} code", text, purpose="code", facts={"code": code}))
        return ""

    def check(self, ref: str, to: str, code: str) -> bool:
        raise NotImplementedError


def _call(req: urllib.request.Request) -> dict:
    """The JSON answer, also of an error status. Errors never carry the address, which can hold a key."""
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as exc:
        try:
            return {"http": exc.code, **json.load(exc)}
        except Exception:
            raise RuntimeError(f"HTTP {exc.code}") from None


class MessageCentral:
    """VerifyNow. By its own description it needs no DLT registration of ours, and uses a fixed sender and text."""

    own = False
    base = "https://cpaas.messagecentral.com"

    def __init__(self, customer: str, password: str):
        self.customer, self.key = customer, base64.b64encode(password.encode()).decode()
        self._token, self._until = "", 0.0

    def _ask(self, method: str, path: str, **fields: str) -> dict:
        for fresh in (False, True):
            if fresh or time.time() > self._until:
                q = urllib.parse.urlencode({"customerId": self.customer, "key": self.key, "scope": "NEW"})
                r = _call(urllib.request.Request(f"{self.base}/auth/v1/authentication/token?{q}"))
                self._token, self._until = r.get("token") or (r.get("data") or {}).get("authToken") or "", time.time() + 3600
                if not self._token:
                    raise RuntimeError("Message Central refused the customer id or password")
            r = _call(urllib.request.Request(f"{self.base}{path}?{urllib.parse.urlencode(fields)}", method=method, headers={"authToken": self._token}))
            if r.get("http") not in (401, 403):
                break
        return r

    def send(self, to: str, code: str) -> str:
        if not to.startswith("+91"):
            raise Problem("Codes can only be sent to Indian mobile numbers (+91) for now.")
        r = self._ask("POST", "/verification/v3/send", countryCode="91", flowType="SMS", mobileNumber=to[3:], otpLength="6")
        ref = (r.get("data") or {}).get("verificationId")
        if str(r.get("responseCode")) != "200" or not ref:
            raise RuntimeError(f"Message Central error {r.get('responseCode') or r.get('http')}")
        return str(ref)

    def check(self, ref: str, to: str, code: str) -> bool:
        r = self._ask("GET", "/verification/v3/validateOtp", verificationId=ref, code=code)
        said = str(r.get("responseCode"))
        if said in ("500", "None"):
            raise RuntimeError(f"Message Central error {said}")
        return said == "200" and (r.get("data") or {}).get("verificationStatus") == "VERIFICATION_COMPLETED"


class TwilioVerify:
    own = False

    def __init__(self, sid: str, token: str, service: str):
        self.url = f"https://verify.twilio.com/v2/Services/{service}"
        self.auth = "Basic " + base64.b64encode(f"{sid}:{token}".encode()).decode()

    def _post(self, what: str, **fields: str) -> dict:
        return _call(urllib.request.Request(f"{self.url}/{what}", urllib.parse.urlencode(fields).encode(), {"Authorization": self.auth}))

    def send(self, to: str, code: str) -> str:
        r = self._post("Verifications", To=to, Channel="sms")
        if r.get("status") != "pending":
            raise RuntimeError(f"Twilio error {r.get('code') or r.get('http')}")
        return r["sid"]

    def check(self, ref: str, to: str, code: str) -> bool:
        r = self._post("VerificationCheck", VerificationSid=ref, Code=code)
        if r.get("http", 200) >= 500 or r.get("http") in (401, 403, 429):
            raise RuntimeError(f"Twilio HTTP {r['http']}")
        return r.get("status") == "approved"


class Agree(OwnCode):
    """To a person who is going to be alerted: the one code that is meant to be told to somebody. Without their yes, a
    stranger with an account could make us write to or call anybody."""

    def send(self, to: str, code: str) -> str:
        shown = " ".join(code) if self.kind == "call" else code
        text = f"Somebody wants {self.product} to alert you about their security cameras. If you know them and agree, tell them this code: {shown}. Otherwise do nothing, and you hear no more from us."
        mail = self.kind == "email"
        self.channel.send(Outgoing(self.kind, "" if mail else to, to if mail else "", f"{self.product}: may we send you alerts?", text, purpose="code", facts={"code": code}))
        return ""


class TelegramCode(OwnCode):
    """Free. Telegram has checked the number, and the person has shown it to our bot by pressing "Share my number"."""

    def __init__(self, channel: Channel, product: str, chat_of):
        super().__init__(channel, "telegram", product)
        self.chat_of = chat_of

    def send(self, to: str, code: str) -> str:
        chat = self.chat_of(to)
        if not chat:
            raise Problem("Open our Telegram bot once and share this number. Then send the code again.")
        self.channel.send(Outgoing("telegram", to, "", "", f"Your {self.product} code is {code}. It ends in 10 minutes.\n\nNever give it to anyone, also not to us.", telegram=chat, purpose="code"))
        return ""


class Authenticator:
    """The owner's authenticator app: free, and nothing is sent. Used where no mobile code can be asked for."""

    own = False

    def __init__(self, check):
        self._check = check

    def send(self, to: str, code: str) -> str:
        return "-"

    def check(self, ref: str, to: str, code: str) -> bool:
        return self._check(to, code)


def build_senders(cfg: Settings, channels: dict[str, Channel], chat_of=lambda phone: "") -> dict[str, Sender | None]:
    """Another provider needs only a class with send() and check(), and a line here."""
    email = OwnCode(channels["email"], "email", cfg.product_name) if channels["email"].live else None
    kind, phone = cfg.phone_codes, None
    if kind == "messagecentral" and cfg.messagecentral_customer and cfg.messagecentral_password:
        phone = MessageCentral(cfg.messagecentral_customer, cfg.messagecentral_password)
    elif kind == "twilio-verify" and cfg.twilio_account_sid and cfg.twilio_auth_token and cfg.twilio_verify_service:
        phone = TwilioVerify(cfg.twilio_account_sid, cfg.twilio_auth_token, cfg.twilio_verify_service)
    elif kind == "telegram" and channels["telegram"].live:
        phone = TelegramCode(channels["telegram"], cfg.product_name, chat_of)
    elif kind in ("call", "sms", "whatsapp") and channels[kind].live:
        phone = OwnCode(channels[kind], kind, cfg.product_name)
    elif kind:
        log.warning("Mobile codes: %s is not set up completely, so mobile codes stay in test mode", kind)
    way = next((c for c in ("whatsapp", "sms", "call") if channels[c].live), "")
    return {
        "email": email, "phone": phone,
        "their_email": Agree(channels["email"], "email", cfg.product_name) if email else None,
        "their_phone": Agree(channels[way], way, cfg.product_name) if way else None,
    }


def mask(kind: str, to: str) -> str:
    if "email" in kind:
        name, _, host = to.partition("@")
        return f"{name[:1]}•••@{host}"
    if kind == "app":
        return ""
    return f"•••• {to[-4:]}"


WHERE = {"email": "email", "phone": "mobile", "app": "authenticator app", "their_email": "email of that person", "their_phone": "mobile of that person"}


class Codes:
    def __init__(self, cfg: Settings, store: Store, senders: dict[str, Sender | None], secret: bytes, pool):
        self.cfg, self.store, self.senders, self.secret = cfg, store, senders, secret
        self.pool = pool
        self.on_sent = lambda: None
        self.lock = threading.RLock()

    def live(self) -> dict[str, bool]:
        return {k: bool(self.senders[k]) for k in ("email", "phone")}

    def require(self, purpose: str, subject: str, ticket: str, to: dict[str, str], *, recovery: str = "", proved: bool = True, two_of: bool = False, real: bool = True) -> bool:
        """True: the codes were right. False: nothing can be asked (test mode). Otherwise it sends codes and raises.

        `recovery` is the hash of the account's recovery code, which may stand in for one code that can't be received.
        `two_of`: two of the three are enough, whichever they are, and the answer tells nothing about the account."""
        ask = {k: v for k, v in to.items() if self.senders.get(k) and (v or not real)}
        if not ask:
            return False
        if ticket and self._take(ticket, purpose, subject):
            return True
        ticket, now = secrets.token_urlsafe(32), time.time()
        doc = {
            "id": digest(ticket), "purpose": purpose, "subject": subject, "to": ask, "recovery": recovery, "two_of": two_of, "real": real,
            "app": two_of and "app" in to, "proved": proved, "expires": now + CODE_SECONDS, "tries": 0, "sends": 1, "ok": [], "hash": {}, "ref": {}, "passed": False,
        }
        self.store.put("code", doc, 2 * CODE_SECONDS)
        if two_of:  # in the background, so that the time it takes tells nothing either
            self.pool.submit(self._send, doc)
            failed = {}
            shown = dict.fromkeys(self._asked(doc), "")
        else:
            failed = self._send(doc)
            shown = {k: mask(k, v) for k, v in ask.items()}
        raise Problem("Please type the codes we sent you.", 403, need="verify", ticket=ticket, to=shown, failed=failed, recovery=bool(recovery) or two_of, two_of=two_of)

    def _take(self, ticket: str, purpose: str, subject: str) -> bool:
        with self.lock:
            doc = self.store.get("code", digest(ticket))
            if not doc or not doc["passed"] or (doc["purpose"], doc["subject"]) != (purpose, subject) or time.time() > doc["expires"]:
                return False
            self.store.delete("code", doc["id"])
            return True

    def _asked(self, doc: dict) -> list[str]:
        """What a "two of these" dialog offers, the same for every account."""
        return [k for k, on in self.live().items() if on] + (["app"] if doc.get("app") else [])

    def _hash(self, doc_id: str, kind: str, code: str) -> str:
        return hmac.new(self.secret, f"{doc_id}:{kind}:{code}".encode(), "sha256").hexdigest()

    def _may_send(self, kind: str, to: str, proved: bool) -> str:
        """Empty, or why not. Keeps a stranger from flooding an owner, and from spending our money."""
        now = time.time()
        with self.lock:
            if kind == "app":
                return ""
            # Requests without a password have their own count, so they can't use up the owner's.
            doc_id = f"sent-{digest(f'{kind}:{to}:{proved}')}"
            doc = self.store.get("code", doc_id) or {"id": doc_id, "times": []}
            times = [t for t in doc["times"] if t > now - 3600]
            if len(times) >= PER_HOUR[proved]:
                return "Too many codes in one hour. Please try again later."
            if "phone" in kind:
                day = f"codes-{datetime.fromtimestamp(now, timezone.utc):%Y-%m-%d}"
                count = self.store.get("code", day) or {"id": day, "n": 0}
                if count["n"] >= self.cfg.phone_codes_per_day:
                    log.error("The daily limit of mobile codes is reached (%s)", self.cfg.phone_codes_per_day)
                    return "No more codes can be sent today."
                self.store.put("code", {**count, "n": count["n"] + 1}, 2 * 86400)
            self.store.put("code", {**doc, "times": [*times, now]}, 3600)
        return ""

    def _send(self, doc: dict) -> dict[str, str]:
        """Sends what is still open. Returns what did not go out, with the reason for the person."""
        failed = {}
        for kind, to in doc["to"].items():
            if kind in doc["ok"] or not doc["real"]:
                continue
            why = self._may_send(kind, to, doc["proved"])
            sender, code, ref = self.senders[kind], f"{secrets.randbelow(10**6):06d}", ""
            if not why:
                try:
                    ref = sender.send(to, code)
                    if "phone" in kind:
                        self.on_sent()
                except Problem as exc:
                    why = str(exc)
                except Exception as exc:
                    log.warning("A code by %s was not sent: %s", kind, type(exc).__name__ if "email" in kind else exc)
                    why = "It could not be sent. Wait a minute, then send it again."
            if why:
                failed[kind] = why
                continue
            with self.lock:
                now = self.store.get("code", doc["id"])
                if now:
                    now["hash" if sender.own else "ref"][kind] = self._hash(doc["id"], kind, code) if sender.own else ref
                    self.store.put("code", now, 2 * CODE_SECONDS)
        return failed

    def _open(self, ticket: str) -> dict:
        doc = self.store.get("code", digest(ticket))
        if not doc or doc["passed"] or time.time() > doc["expires"]:
            raise Problem("These codes are too old. Close this and start again.", 410)
        return doc

    def again(self, ticket: str) -> dict[str, str]:
        with self.lock:
            doc = self._open(ticket)
            if doc["sends"] >= MAX_SENDS:
                raise Problem("We sent the codes several times. Please close this and start again later.", 429)
            doc.update(sends=doc["sends"] + 1, tries=0, expires=time.time() + CODE_SECONDS)
            self.store.put("code", doc, 2 * CODE_SECONDS)
        if doc["two_of"]:
            self.pool.submit(self._send, doc)
            return {}
        return self._send(doc)

    def check(self, ticket: str, given: dict[str, str]) -> tuple[dict, bool]:
        """(challenge, recovery code was used) when everything is right, otherwise raises."""
        with self.lock:
            doc = self._open(ticket)
            if doc["tries"] >= MAX_TRIES:
                raise Problem("Too many wrong codes. Send new ones.", 429)
            doc["tries"] += 1  # before looking, so that tries at the same moment all count
            self.store.put("code", doc, 2 * CODE_SECONDS)
        ok, wrong = set(doc["ok"]), []
        broken = False
        for kind, to in doc["to"].items():
            code = re.sub(r"\D", "", given.get(kind, ""))
            if not code or kind in ok:
                continue
            good = False
            if self.senders[kind] and self.senders[kind].own:
                good = hmac.compare_digest(doc["hash"].get(kind, ""), self._hash(doc["id"], kind, code))
            elif self.senders[kind] and doc["ref"].get(kind):
                try:
                    good = self.senders[kind].check(doc["ref"][kind], to, code)
                except Exception as exc:
                    log.warning("A code by %s was not checked: %s", kind, exc)
                    broken = True
                    continue
            ok.add(kind) if good else wrong.append(f"the code from your {WHERE[kind]}")
        # A kind that this account doesn't have is simply never right.
        if doc["two_of"]:
            wrong += [f"the code from your {WHERE[k]}" for k in self._asked(doc) if k not in doc["to"] and given.get(k, "").strip()]
        rescue = False
        if given.get("recovery", "").strip():
            rescue = bool(doc["recovery"]) and hmac.compare_digest(doc["recovery"], recovery_hash(given["recovery"]))
            if not rescue:
                wrong.append("the recovery code")
        missing = len(doc["to"]) - len(ok)
        passed = len(ok) + rescue >= 2 if doc["two_of"] else missing - rescue <= 0
        used = rescue and (not doc["two_of"] and missing > 0)
        with self.lock:
            doc = self._open(ticket)
            doc["ok"] = sorted(ok | set(doc["ok"]))
            if passed:
                doc.update(passed=True, expires=time.time() + CODE_SECONDS)
            elif not wrong:
                doc["tries"] -= 1
            self.store.put("code", doc, 2 * CODE_SECONDS)
        if passed:
            return doc, used
        if wrong:
            text = " and ".join(wrong)
            raise Problem(f"{text[0].upper()}{text[1:]} {'is' if len(wrong) == 1 else 'are'} not right.", 422, done=sorted(ok))
        if broken:
            raise Problem("We could not check the mobile code just now. Please try again.", 503, done=sorted(ok))
        raise Problem("Fill in two of the three." if doc["two_of"] else "Type every code, or use your recovery code for one you can't get.", 422, done=sorted(ok))
