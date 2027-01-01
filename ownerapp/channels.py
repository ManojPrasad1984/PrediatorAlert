"""Ways to reach a contact. send() returns normally when the provider accepted, and raises otherwise.

A channel without a provider is in test mode: nothing leaves the server, and the app says so.
Another provider needs only a class with the same send() and a line in build_channels().
"""

from __future__ import annotations

import base64
import json
import re
import secrets
import smtplib
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Protocol

from ownerapp.settings import Settings

CHANNELS = ("telegram", "call", "whatsapp", "sms", "email")
PAID = {"call", "whatsapp", "sms"}


@dataclass
class Outgoing:
    channel: str
    phone: str
    email: str
    subject: str
    text: str
    photo: bytes | None = None
    telegram: int | str = ""  # the person's chat with our bot
    purpose: str = "alert"  # alert, message or code: providers want a template for each
    facts: dict = field(default_factory=dict)  # what, place, time, link, text, code
    buttons: list[tuple[str, str]] = field(default_factory=list)


class Unreachable(Exception):
    """Trying again would not help."""


class Channel(Protocol):
    live: bool

    def send(self, msg: Outgoing) -> None: ...


class DryChannel:
    live = False

    def __init__(self):
        self.sent: list[Outgoing] = []  # the last few, for tests

    def send(self, msg: Outgoing) -> None:
        self.sent = [*self.sent[-49:], msg]


class EmailChannel:
    live = True

    def __init__(self, cfg: Settings):
        self.cfg = cfg

    def send(self, msg: Outgoing) -> None:
        mail = EmailMessage()
        mail["Subject"], mail["From"], mail["To"] = msg.subject, self.cfg.smtp_from, msg.email
        mail.set_content(msg.text)
        if msg.photo:
            mail.add_attachment(msg.photo, maintype="image", subtype="jpeg", filename="alert.jpg")
        with self._open() as smtp:
            smtp.send_message(mail)

    def _open(self) -> smtplib.SMTP:
        smtp = smtplib.SMTP(self.cfg.smtp_host, self.cfg.smtp_port, timeout=20)
        try:
            smtp.starttls(context=ssl.create_default_context())
            if self.cfg.smtp_user:
                smtp.login(self.cfg.smtp_user, self.cfg.smtp_password)
        except Exception:
            smtp.close()
            raise
        return smtp

    def check(self) -> None:
        self._open().quit()


def post(url: str, body: bytes | dict, headers: dict[str, str] | None = None, auth: tuple[str, str] | None = None, as_json: bool = False, name: str = "") -> dict:
    """POST (or GET without a body). Raises with the provider's own short reason; never with the address, which can hold a key."""
    headers = dict(headers or {})
    if auth:
        headers["Authorization"] = "Basic " + base64.b64encode(":".join(auth).encode()).decode()
    if as_json:
        body, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    elif isinstance(body, dict):
        body = urllib.parse.urlencode(body).encode() if body else b""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body or None, headers), timeout=20) as r:
            data = r.read()
    except urllib.error.HTTPError as exc:
        try:
            got = json.load(exc)
            err = got.get("error") if isinstance(got.get("error"), dict) else got.get("RestException") or got
            detail = err.get("error_data", {}).get("details") or err.get("description") or err.get("message") or err.get("Message") or ""
        except Exception:
            detail = ""
        raise RuntimeError(f"{name} refused ({exc.code}){': ' + str(detail)[:150] if detail else ''}") from None
    except urllib.error.URLError:
        raise RuntimeError(f"{name} could not be reached") from None
    try:
        return json.loads(data)
    except ValueError:
        return {}


class Filled:
    """The texts that providers want approved beforehand: fixed words with a few places to fill in."""

    def __init__(self, cfg: Settings):
        self.cfg = cfg

    def sms(self, msg: Outgoing) -> str:
        form = {"alert": self.cfg.sms_alert, "message": self.cfg.sms_message, "code": self.cfg.sms_code}[msg.purpose]
        facts = defaultdict(str, product=self.cfg.product_name, **msg.facts)
        return form.format_map(facts)[:1000]

    @staticmethod
    def values(msg: Outgoing) -> list[str]:
        """What goes into a WhatsApp template as {{1}}, {{2}}, ... No line breaks are allowed there."""
        names = {"alert": ("what", "place", "time", "link"), "message": ("place", "text"), "code": ("code",)}[msg.purpose]
        return [re.sub(r"\s+", " ", str(msg.facts.get(n, ""))).strip()[:600] or "-" for n in names]


def spoken(msg: Outgoing) -> str:
    return re.sub(r"[<>&]", " ", " ".join(ln for ln in msg.text.splitlines() if ln.strip() and "http" not in ln))[:600]


class TwilioChannel(Filled):
    live = True

    def send(self, msg: Outgoing) -> None:
        c = self.cfg
        fields = {"To": msg.phone, "From": c.twilio_from_number}
        what = "Messages"
        if msg.channel == "sms":
            fields["Body"] = self.sms(msg)
        elif msg.channel == "whatsapp":
            fields = {"To": f"whatsapp:{msg.phone}", "From": f"whatsapp:{c.twilio_whatsapp_from}"}
            if sid := {"alert": c.twilio_wa_alert, "message": c.twilio_wa_message, "code": c.twilio_wa_code}[msg.purpose]:
                fields |= {"ContentSid": sid, "ContentVariables": json.dumps({str(i + 1): v for i, v in enumerate(self.values(msg))})}
            else:
                fields["Body"] = msg.text[:1500]
        else:
            what, say = "Calls", spoken(msg)
            fields["Twiml"] = f'<Response><Pause length="1"/><Say language="en-IN">{say}</Say><Pause length="1"/><Say language="en-IN">Again. {say}</Say></Response>'
        post(f"https://api.twilio.com/2010-04-01/Accounts/{c.twilio_account_sid}/{what}.json", fields, auth=(c.twilio_account_sid, c.twilio_auth_token), name="Twilio")


class ExotelChannel(Filled):
    """Calls run a flow made once in Exotel's own pages: a Greeting that reads the text from our address /hooks/exotel."""

    live = True

    def __init__(self, cfg: Settings, keep_speech):
        super().__init__(cfg)
        self.keep_speech = keep_speech  # stores the words and gives back an id for them

    def send(self, msg: Outgoing) -> None:
        c = self.cfg
        if msg.channel == "sms":
            template = {"alert": c.dlt_alert, "message": c.dlt_message, "code": c.dlt_code}[msg.purpose]
            fields = {"From": c.exotel_sms_from, "To": msg.phone, "Body": self.sms(msg), "DltEntityId": c.dlt_entity, "SmsType": "transactional"}
            what, fields = "Sms/send", fields | ({"DltTemplateId": template} if template else {})
        else:
            say = spoken(msg)
            what = "Calls/connect"
            fields = {
                "From": msg.phone, "CallerId": c.exotel_from_number, "Url": f"http://my.exotel.com/{c.exotel_sid}/exoml/start_voice/{c.exotel_flow}",
                "CallType": "trans", "CustomField": self.keep_speech(f"{say} Again. {say}"),
            }
        post(f"https://{c.exotel_host}/v1/Accounts/{c.exotel_sid}/{what}.json", fields, auth=(c.exotel_key, c.exotel_token), name="Exotel")


class MetaWhatsApp(Filled):
    """WhatsApp straight from Meta. Every message we start needs a template that Meta has approved."""

    live = True

    def send(self, msg: Outgoing) -> None:
        c = self.cfg
        name = {"alert": c.meta_wa_alert, "message": c.meta_wa_message, "code": c.meta_wa_code}[msg.purpose]
        if not name:
            raise RuntimeError("No WhatsApp template is set for this kind of message")
        params = [{"type": "text", "text": v} for v in self.values(msg)]
        parts: list[dict] = [{"type": "body", "parameters": params}]
        if msg.purpose == "code":  # Meta's code templates have a copy button that wants the code too
            parts.append({"type": "button", "sub_type": "url", "index": "0", "parameters": params})
        body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": msg.phone, "type": "template", "template": {"name": name, "language": {"code": c.meta_wa_language}, "components": parts}}
        post(f"https://graph.facebook.com/{c.meta_version}/{c.meta_phone_id}/messages", body, {"Authorization": f"Bearer {c.meta_token}"}, as_json=True, name="WhatsApp")


class TelegramChannel:
    """Free. A person is reached only after opening our bot once (telegram.py)."""

    live = True

    def __init__(self, cfg: Settings):
        self.cfg = cfg

    def call(self, method: str, **fields) -> dict:
        return post(f"https://api.telegram.org/bot{self.cfg.telegram_token}/{method}", fields, as_json=True, name="Telegram").get("result") or {}

    def send(self, msg: Outgoing) -> None:
        if not msg.telegram:
            raise Unreachable("has not opened our Telegram bot yet")
        keys = {"reply_markup": {"inline_keyboard": [[{"text": t, "callback_data": d}] for t, d in msg.buttons]}} if msg.buttons else {}
        if not msg.photo:
            self.call("sendMessage", chat_id=msg.telegram, text=msg.text[:4000], link_preview_options={"is_disabled": True}, **keys)
            return
        edge = "photo" + secrets.token_hex(12)
        fields = {"chat_id": str(msg.telegram), "caption": msg.text[:1000], **{k: json.dumps(v) for k, v in keys.items()}}
        body = b"".join(f'--{edge}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
        body += f'--{edge}\r\nContent-Disposition: form-data; name="photo"; filename="alert.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'.encode() + msg.photo + f"\r\n--{edge}--\r\n".encode()
        post(f"https://api.telegram.org/bot{self.cfg.telegram_token}/sendPhoto", body, {"Content-Type": f"multipart/form-data; boundary={edge}"}, name="Telegram")


def has(cfg: Settings, *names: str) -> bool:
    return all(getattr(cfg, n) for n in names)


def build_channels(cfg: Settings, keep_speech=lambda text: "") -> dict[str, Channel]:
    """Which provider each way uses is a setting. One that is not set up completely stays in test mode."""
    dry = DryChannel()
    twilio = has(cfg, "twilio_account_sid", "twilio_auth_token") and TwilioChannel(cfg)
    exotel = has(cfg, "exotel_sid", "exotel_key", "exotel_token") and ExotelChannel(cfg, keep_speech)
    ready = {
        ("call", "twilio"): twilio and has(cfg, "twilio_from_number") and twilio,
        ("sms", "twilio"): twilio and has(cfg, "twilio_from_number") and twilio,
        ("whatsapp", "twilio"): twilio and has(cfg, "twilio_whatsapp_from") and twilio,
        ("call", "exotel"): exotel and has(cfg, "exotel_from_number", "exotel_flow") and exotel,
        ("sms", "exotel"): exotel and has(cfg, "exotel_sms_from", "dlt_entity") and exotel,
        ("whatsapp", "meta"): has(cfg, "meta_phone_id", "meta_token") and MetaWhatsApp(cfg),
    }
    return {
        "telegram": TelegramChannel(cfg) if cfg.telegram_token else dry,
        "call": ready.get(("call", cfg.call_provider)) or dry,
        "whatsapp": ready.get(("whatsapp", cfg.whatsapp_provider)) or dry,
        "sms": ready.get(("sms", cfg.sms_provider)) or dry,
        "email": EmailChannel(cfg) if has(cfg, "smtp_host", "smtp_from") else dry,
    }
