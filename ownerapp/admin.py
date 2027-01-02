"""The business page: providers, keys, plans and prices are settings that the operator changes in the app, without new code.

What is saved here goes over the WATCHDOG_* environment settings. Keys are locked with WATCHDOG_CONFIG_KEY before they
are stored and are never shown again, not even to the operator.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import smtplib
import socket
import time
import urllib.request

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ownerapp.channels import Outgoing, build_channels
from ownerapp.codes import build_senders
from ownerapp.common import Problem, digest

log = logging.getLogger(__name__)


def f(name: str, label: str, hint: str = "", kind: str = "text", options: dict[str, str] | None = None, low: int = 0, high: int = 0) -> dict:
    return {"name": name, "label": label, "hint": hint, "kind": kind, **({"options": options} if options else {}), **({"low": low, "high": high} if kind == "number" else {})}


OFF = {"": "Off (test mode)"}
# tests: what the Test button of a group tries.
GROUPS = [
    {"id": "business", "title": "Your business", "note": "", "tests": [], "fields": [
        f("product_name", "Product name"),
        f("site_app_url", "Download link of the site app", "For example from Google Drive, shared with \"Anyone with the link\". Only signed-in customers are given it. Empty: they can't get the app."),
        f("guide_url", "Link of your customer guide", "Shown on the help page of your customers. May stay empty."),
        f("open_signup", "New customers", "Opening an account needs a code sent by email, so it starts once email is connected.", "choice", {"yes": "Anyone can open an account", "": "Only with my personal invitation"}),
        f("signups_per_day", "New accounts a day, at most", "Keeps strangers from using up your emails.", "number", low=1, high=10000),
        f("business_name", "Registered name", "Shown on the plan page once it is filled in."),
        f("gstin", "GST number", "Leave it empty until you are registered."),
        f("gst_percent", "GST added to prices, in percent", "0 until you are registered.", "number", low=0, high=40),
    ]},
    {"id": "plans", "title": "Plans and prices", "note": "", "tests": [], "fields": [
        f("plans_json", "Plans", kind="plans"),
        f("trial_plan", "Plan during the trial", kind="plan"),
        f("trial_days", "Free trial, in days", "Counted only once payment is on.", "number", low=0, high=365),
        f("grace_days", "Days after an unpaid month", "Then calls, SMS and WhatsApp stop. App alarms, Telegram and email never stop.", "number", low=0, high=90),
    ]},
    {"id": "telegram", "title": "Telegram", "note": "Free. In Telegram, open @BotFather, send /newbot, choose a name, and paste the token here.", "tests": ["telegram"], "fields": [
        f("telegram_token", "Bot token", kind="secret"),
    ]},
    {"id": "email", "title": "Email", "note": "Free with Gmail. You need an app password: open myaccount.google.com/apppasswords, type WatchDog as the name, and copy the 16 letters. Google offers it only when 2-Step Verification is on.", "tests": ["email"], "fields": [
        f("smtp_user", "Your Gmail address", "Customers see it as the sender."),
        f("smtp_password", "App password", "The 16 letters from Google, not your normal password.", "secret"),
        f("smtp_host", "Mail server", "Empty for Gmail. Others look like smtp.example.com.") | {"more": "Not Gmail?"},
        f("smtp_port", "Port", "Nearly always 587.", "number", low=1, high=65535) | {"more": "Not Gmail?"},
        f("smtp_from", "Sender address", "Empty: the address above.") | {"more": "Not Gmail?"},
    ]},
    {"id": "codes", "title": "Codes to the mobile", "note": "Email codes start by themselves when email is connected.", "tests": ["phone code"], "fields": [
        f("phone_codes", "Sent through", "With Telegram every owner needs the Telegram app.", "choice", {
            **OFF, "telegram": "Telegram (free)", "messagecentral": "SMS by Message Central (paid)", "twilio-verify": "SMS by Twilio Verify (paid)",
            "sms": "Your SMS provider below (paid)", "whatsapp": "Your WhatsApp provider below (paid)", "call": "A call by your provider below (paid)",
        }),
        f("phone_codes_per_day", "At most this many a day", "For all customers together, so that nobody can run up a bill.", "number", low=1, high=100000),
        f("messagecentral_customer", "Message Central customer ID"),
        f("messagecentral_password", "Message Central password", kind="secret"),
        f("twilio_verify_service", "Twilio Verify service", "Starts with VA."),
    ]},
    {"id": "ways", "title": "Calls, SMS and WhatsApp", "note": "Paid. Choose a provider for each, then fill in that provider below.", "tests": ["call", "sms", "whatsapp"], "fields": [
        f("call_provider", "Phone calls", kind="choice", options={**OFF, "exotel": "Exotel", "twilio": "Twilio"}),
        f("sms_provider", "SMS", "In India this needs a registered business and approved texts (DLT).", "choice", {**OFF, "exotel": "Exotel", "twilio": "Twilio"}),
        f("whatsapp_provider", "WhatsApp", "Needs templates that Meta has approved.", "choice", {**OFF, "meta": "Meta, without a middleman", "twilio": "Twilio"}),
        f("sms_alert", "SMS text of an alert", "Word for word as approved. It may use {product} {what} {place} {time} {link}", "long"),
        f("sms_message", "SMS text of a message", "It may use {product} {place} {text}", "long"),
        f("sms_code", "SMS text of a code", "It may use {product} {code}", "long"),
    ]},
    {"id": "costs", "title": "What messages cost you", "note": "In rupees for one, from your provider's price list. Only the forecast uses this.", "tests": [], "fields": [
        f("cost_call", "One call", kind="money"), f("cost_sms", "One SMS", kind="money"), f("cost_whatsapp", "One WhatsApp", kind="money"), f("cost_code", "One code to a mobile", kind="money"),
    ]},
    {"id": "exotel", "title": "Exotel", "note": "For calls, make a flow in Exotel with one Greeting that reads its text from the address shown here.", "tests": [], "fields": [
        f("exotel_host", "Region", kind="choice", options={"api.exotel.com": "Singapore (api.exotel.com)", "api.in.exotel.com": "Mumbai (api.in.exotel.com)"}),
        f("exotel_sid", "Account SID"), f("exotel_key", "API key", kind="secret"), f("exotel_token", "API token", kind="secret"),
        f("exotel_from_number", "ExoPhone for calls"), f("exotel_flow", "Flow ID"),
        f("exotel_sms_from", "SMS sender ID"), f("dlt_entity", "DLT entity ID"),
        f("dlt_alert", "DLT template ID, alert"), f("dlt_message", "DLT template ID, message"), f("dlt_code", "DLT template ID, code"),
    ]},
    {"id": "twilio", "title": "Twilio", "note": "", "tests": [], "fields": [
        f("twilio_account_sid", "Account SID"), f("twilio_auth_token", "Auth token", kind="secret"), f("twilio_from_number", "Number for calls and SMS"),
        f("twilio_whatsapp_from", "WhatsApp number"), f("twilio_wa_alert", "WhatsApp template, alert", "Starts with HX. Places: 1 what, 2 where, 3 time, 4 link."),
        f("twilio_wa_message", "WhatsApp template, message", "Places: 1 site, 2 text."), f("twilio_wa_code", "WhatsApp template, code", "Place: 1 code."),
    ]},
    {"id": "meta", "title": "WhatsApp by Meta", "note": "", "tests": [], "fields": [
        f("meta_phone_id", "Phone number ID"), f("meta_token", "Permanent access token", kind="secret"), f("meta_wa_language", "Template language", "Such as en or en_US."),
        f("meta_wa_alert", "Template name, alert", "Places: 1 what, 2 where, 3 time, 4 link."), f("meta_wa_message", "Template name, message", "Places: 1 site, 2 text."),
        f("meta_wa_code", "Template name, code"), f("meta_version", "API version"),
    ]},
    {"id": "payment", "title": "Payment", "note": "Customers pay one month at a time on Razorpay's page, by UPI or card.", "tests": ["payment"], "fields": [
        f("payments", "Payment", kind="choice", options={"test": "Off (plans change freely)", "razorpay": "Razorpay"}),
        f("razorpay_key_id", "Key ID"), f("razorpay_key_secret", "Key secret", kind="secret"),
        f("razorpay_webhook_secret", "Webhook secret", "You make it up in Razorpay, together with the address shown here.", "secret"),
    ]},
]
FIELDS = {x["name"]: x for g in GROUPS for x in g["fields"]}
SECRET = {n for n, x in FIELDS.items() if x["kind"] == "secret"}


class Business:
    """Part of Service."""

    # ---------------------------------------------------------------- keys at rest
    def _box(self, own: bool = True) -> AESGCM:
        # Without a key of its own it is locked with one from the database, which helps only against a careless look.
        return AESGCM(bytes.fromhex(digest(f"config:{own and self.cfg.config_key or self._link_secret.hex()}")))

    def _lock_up(self, name: str, value: str) -> str:
        nonce = os.urandom(12)
        return base64.b64encode(nonce + self._box().encrypt(nonce, value.encode(), name.encode())).decode()

    def _unlock(self, name: str, stored: str) -> str:
        raw = base64.b64decode(stored)
        try:
            return self._box().decrypt(raw[:12], raw[12:], name.encode()).decode()
        except InvalidTag:  # saved before the server had a key of its own
            return self._box(own=False).decrypt(raw[:12], raw[12:], name.encode()).decode()

    # ---------------------------------------------------------------- putting settings into use
    def _overlay(self, doc: dict) -> dict:
        values = dict(doc.get("values", {}))
        for name, entry in doc.get("keys", {}).items():
            try:
                values[name] = self._unlock(name, entry["box"])
            except (InvalidTag, ValueError):
                log.error("The saved %s can't be unlocked: WATCHDOG_CONFIG_KEY has changed. Enter it again.", name)
        return {k: v for k, v in values.items() if k in FIELDS}

    def use_config(self, doc: dict) -> None:
        """Everybody holds the same cfg, channels and senders, so they are changed in place."""
        if not hasattr(self, "_env"):
            self._env = {n: getattr(self.cfg, n) for n in FIELDS}
        new = type(self.cfg)(**{**{n: getattr(self.cfg, n) for n in self.cfg.__dataclass_fields__}, **self._env, **self._overlay(doc)})
        self.cfg.__dict__.update(new.__dict__)
        self.channels.update(build_channels(self.cfg, self.keep_speech))
        if hasattr(self, "codes"):
            self.codes.senders.update(build_senders(self.cfg, self.channels, self.chat_of))

    def keep_speech(self, text: str) -> str:
        ref = os.urandom(16).hex()
        self.store.put("say", {"id": ref, "text": text}, 3600)
        return ref

    def speech(self, ref: str) -> str:
        return (self.store.get("say", ref) or {}).get("text", "") if re.fullmatch(r"[0-9a-f]{32}", ref, re.ASCII) else ""

    # ---------------------------------------------------------------- the page
    def business_view(self, account_id: str) -> dict:
        self._admin(account_id)
        keys = (self.store.get("system", "config") or {}).get("keys", {})
        values = {n: ("" if n in SECRET else getattr(self.cfg, n)) for n in FIELDS if FIELDS[n]["kind"] != "plans"} | {"plans_json": self.cfg.plans}
        live = {n: c.live for n, c in self.channels.items()} | {"phone code": self.codes.live()["phone"], "payment": self.paying()}
        return {
            "groups": GROUPS, "values": values, "live": live, "bot": self.bot_name(), "locked": bool(self.cfg.config_key), "summary": self.summary_on(),
            "keys": {n: {"set": bool(getattr(self.cfg, n)), "at": keys.get(n, {}).get("at")} for n in SECRET},
            "addresses": {"exotel": f"{self.cfg.public_url}/hooks/exotel", "payment": f"{self.cfg.public_url}/hooks/razorpay"},
        }

    def _clean(self, name: str, value) -> str | int:
        x = FIELDS[name]
        label, kind = x["label"], x["kind"]
        if kind == "number":
            if not isinstance(value, (int, str)) or isinstance(value, bool) or not re.fullmatch(r"\d{1,6}", str(value)) or not x["low"] <= int(value) <= x["high"]:
                raise Problem(f"{label}: type a number from {x['low']} to {x['high']}.")
            return int(value)
        if kind == "plans":
            return self._clean_plans(value)
        if not isinstance(value, str) or len(value) > 1000 or (kind != "long" and re.search(r"[\x00-\x1f]", value)):
            raise Problem(f"{label}: this is too long or has signs that do not belong there.")
        value = value.strip()
        if kind == "money" and value and not re.fullmatch(r"\d{1,4}(\.\d{1,3})?", value, re.ASCII):
            raise Problem(f"{label}: type an amount such as 0.30.")
        if kind == "choice" and value not in x["options"]:
            raise Problem(f"{label}: choose one from the list.")
        if name in ("site_app_url", "guide_url") and value and not re.fullmatch(r"https://[^\s\"'<>]+", value):
            raise Problem(f"{label}: it must start with https://")
        if name == "site_app_url" and (drive := re.match(r"https://drive\.google\.com/(?:file/d/|open\?id=|uc\?(?:.*&)?id=)([\w-]{10,})", value)):
            value = f"https://drive.google.com/uc?export=download&id={drive[1]}"  # the page that downloads, not the one that shows it
        if name == "product_name" and not value:
            raise Problem("The product needs a name.")
        if kind == "long":
            try:
                value.format_map(dict.fromkeys(("product", "what", "place", "time", "link", "text", "code"), ""))
            except (KeyError, ValueError, IndexError, AttributeError):
                raise Problem(f"{label}: use only the places in {{brackets}} that are named there.") from None
            if re.search(r"\{[^}]*[^a-z}][^}]*\}", value) or not value:
                raise Problem(f"{label}: use only the places in {{brackets}} that are named there.")
        if name in ("exotel_sid", "exotel_flow", "twilio_account_sid", "twilio_verify_service", "meta_phone_id", "meta_version") and not re.fullmatch(r"[\w.-]*", value, re.ASCII):
            raise Problem(f"{label}: only letters, numbers, dots and dashes.")
        return value

    def _clean_plans(self, rows) -> str:
        out, old = [], {p["id"] for p in self.cfg.plans}
        if not isinstance(rows, list) or not 1 <= len(rows) <= 8:
            raise Problem("Offer between 1 and 8 plans.")
        for r in rows:
            try:
                plan = {"id": str(r.get("id") or ""), "name": str(r["name"]).strip()[:40], "for": str(r.get("for", "")).strip()[:100], "hidden": bool(r.get("hidden")),
                        **{k: int(r[k]) for k in ("price", "cameras", "alerts")}}
            except (KeyError, TypeError, ValueError, AttributeError):
                raise Problem("Every plan needs a name, a price, cameras and alerts.") from None
            if not plan["name"] or not 0 <= plan["price"] <= 1_000_000 or not 1 <= plan["cameras"] <= 1000 or not 0 <= plan["alerts"] <= 1_000_000:
                raise Problem(f"{plan['name'] or 'A plan'}: check the price, the cameras and the alerts.")
            plan["id"] = plan["id"] if plan["id"] in old else "plan-" + os.urandom(4).hex()
            out.append(plan)
        if old - {p["id"] for p in out}:
            raise Problem("A plan can be hidden, but not removed: customers may be on it.")
        if all(p["hidden"] for p in out):
            raise Problem("Show at least one plan.")
        return json.dumps(out)

    def save_business(self, account_id: str, values: dict) -> dict:
        """Only the given settings change. An empty key means: remove it."""
        self._admin(account_id)
        if not values or set(values) - set(FIELDS):
            raise Problem("Nothing to save.")
        clean = {n: self._clean(n, v) for n, v in values.items()}
        if any(n.startswith("smtp_") for n in clean):
            clean = self._mail_fields(clean)
        with self._locks["config"]:
            old = self.store.get("system", "config") or {"id": "config", "values": {}, "keys": {}}
            doc = {**old, "values": dict(old["values"]), "keys": dict(old["keys"])}
            for n, entry in old["keys"].items():  # lock again, should the server have got its own key since
                try:
                    doc["keys"][n] = {**entry, "box": self._lock_up(n, self._unlock(n, entry["box"]))}
                except (InvalidTag, ValueError):
                    pass
            for n, v in clean.items():
                if n in SECRET:
                    doc["keys"][n] = {"box": self._lock_up(n, v), "at": time.time()}
                else:
                    doc["values"][n] = v
            self.use_config(doc)
            try:
                if clean.get("telegram_token"):
                    self.connect_bot()
                if clean.get("site_app_url"):
                    self._try_link(clean["site_app_url"])
                if any(n.startswith("smtp_") for n in clean) and self.channels["email"].live:
                    self._try_mail()  # a wrong mail server would shut everybody out, because codes come by email
                if self.cfg.trial_plan not in self.cfg.plan_by_id or clean.get("trial_plan", self.cfg.trial_plan) != self.cfg.trial_plan:
                    raise Problem("Choose one of your plans for the trial.")
                if self.cfg.payments == "razorpay" and not self.paying():
                    raise Problem("Fill in the key ID and the key secret of Razorpay first.")
            except Problem:
                self.use_config(old)
                raise
            if self.paying() and not doc.get("paying_since"):
                doc["paying_since"] = time.time()  # trials of earlier customers start now, not in the past
            self.store.put("system", doc)
        self.deed(account_id, "settings: " + ", ".join(FIELDS[n]["label"] for n in clean)[:300])
        return self.business_view(account_id)

    def _try_link(self, url: str) -> None:
        """A customer must be able to open it without signing in anywhere."""
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-99"}), timeout=20) as r:
                if "accounts.google.com" in r.url:
                    raise Problem('Google asks for a sign-in at this link. In Google Drive choose Share, General access, "Anyone with the link". Nothing was saved.')
        except OSError:
            raise Problem("Nothing could be opened at the download link, so nothing was saved. Check it, and that it is shared with anyone who has the link.") from None

    def ready(self) -> dict:
        """What the admin does once, so that customers then need nobody."""
        return {
            "open": bool(self.cfg.open_signup), "email": self.codes.live()["email"], "site_app": bool(self.cfg.site_app_url),
            "telegram": self.channels["telegram"].live, "phone_codes": self.codes.live()["phone"],
        }

    def _mail_fields(self, clean: dict) -> dict:
        """Fills in what follows from a Gmail address. Browsers like to put that address into the server's box too."""
        hidden = r"[\s\u200b-\u200f\u2060\ufeff]"  # also the kinds of space that come along when copying
        for n in ("smtp_user", "smtp_host", "smtp_from"):
            if n in clean:
                clean[n] = re.sub(hidden, "", clean[n])
        now = {n: clean.get(n, getattr(self.cfg, n)) for n in ("smtp_user", "smtp_host", "smtp_from", "smtp_password")}
        user, host = now["smtp_user"], now["smtp_host"]
        gmail = re.fullmatch(r"[^@\s]+@(gmail|googlemail)\.com", user, re.IGNORECASE)
        if "@" in host or not host:
            if gmail:
                clean |= {"smtp_host": "smtp.gmail.com", "smtp_port": 587}
            elif host:
                raise Problem("The box Mail server holds an email address. It needs a server name, such as smtp.gmail.com. Nothing was saved.")
            elif user:
                raise Problem("Open Not Gmail? and fill in the mail server of this address." if "@" in user else "Type your whole Gmail address, such as name@gmail.com.")
        if user and "@" in user and not now["smtp_from"]:
            clean["smtp_from"] = user
        if user and not now["smtp_password"]:
            raise Problem("Type the app password too. Nothing was saved.")
        if now["smtp_password"] and clean.get("smtp_host", host) == "smtp.gmail.com":  # also one that was saved before
            clean["smtp_password"] = re.sub(hidden, "", now["smtp_password"])  # Google shows it in four groups
            if not re.fullmatch(r"[a-zA-Z]{16}", clean["smtp_password"]):
                raise Problem("An app password has exactly 16 letters. This looks like another password. Nothing was saved.")
        return clean

    def _try_mail(self) -> None:
        try:
            self.channels["email"].check()
        except Exception as exc:
            log.warning("Mail server check failed: %s", type(exc).__name__)
            at = f"{self.cfg.smtp_host}, port {self.cfg.smtp_port}"
            if isinstance(exc, smtplib.SMTPAuthenticationError):
                why = f"{at} answered, but refused the address or the app password. Make a new app password for this same address and copy it again."
            elif isinstance(exc, UnicodeError):
                why = "The address or the password holds a sign that does not belong there. Type them by hand."
            elif isinstance(exc, socket.gaierror):
                why = f"There is no mail server with the name {self.cfg.smtp_host}."
            elif isinstance(exc, smtplib.SMTPException):
                why = f"{at} answered, but the sign-in did not work ({type(exc).__name__})."
            else:
                why = f"{at} could not be reached ({type(exc).__name__}). The address and password were not tried."
            raise Problem(f"Email is not connected, and nothing was saved. {why}") from None

    def try_out(self, account_id: str, what: str) -> str:
        """Sends one real message to the operator, and nobody else. Returns what to look for."""
        account = self._admin(account_id)
        name = self.cfg.product_name
        if what == "email" and not account["email"]:
            raise Problem("First add your email in your admin profile.")
        if what == "payment":
            if not self.paying():
                raise Problem("Payment is off.")
            from ownerapp.payments import Razorpay

            try:
                Razorpay(*self._razorpay()).create(100, "test" + os.urandom(8).hex(), f"{name}: test, please do not pay", f"{self.cfg.public_url}/paid", self.cfg.business_name or name, account["email"] or self.cfg.smtp_from)
            except RuntimeError as exc:
                raise Problem(str(exc)) from None
            return "Razorpay accepted the keys and made a payment page. Nothing was charged."
        phone = account.get("phone", "")
        if what != "email" and not phone:
            raise Problem("First add your mobile number in your admin profile.")
        try:
            if what == "phone code":
                sender = self.codes.senders["phone"]
                if not sender:
                    raise Problem("Codes to the mobile are off, or their provider is not filled in completely.")
                sender.send(phone, "123456")
                return f"A code is on its way to {phone}."
            channel = self.channels.get(what)
            if not channel:
                raise Problem("Nothing to test.")
            if not channel.live:
                raise Problem("This is off, or its provider is not filled in completely.")
            chat = self.chat_of(phone)
            if what == "telegram" and not chat:
                raise Problem(f"Open https://t.me/{self.bot_name()} on your own phone, press Start and share your number. Then test again.")
            text = f"This is a test of {name}. It works."
            channel.send(Outgoing(what, phone, account["email"], f"{name}: test", text, telegram=chat, purpose="message", facts={"place": "Test", "text": "This is a test. It works."}))
        except Problem:
            raise
        except Exception as exc:
            log.warning("Test of %s failed: %s", what, type(exc).__name__)
            raise Problem(f"It did not work. {str(exc)[:250]}") from None
        return f"Sent to {account['email'] if what == 'email' else 'your Telegram' if what == 'telegram' else phone}."


