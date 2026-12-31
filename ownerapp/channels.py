"""Ways to reach a contact. send() returns normally when the provider accepted, and raises otherwise.

A channel without a provider is in test mode: nothing leaves the server, and the app says so.
Another provider needs only a class with the same send() and a line in build_channels().
"""

from __future__ import annotations

import base64
import json
import re
import smtplib
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Protocol

from ownerapp.settings import Settings

CHANNELS = ("call", "whatsapp", "sms", "email")


@dataclass
class Outgoing:
    channel: str
    phone: str
    email: str
    subject: str
    text: str
    photo: bytes | None = None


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
        with smtplib.SMTP(self.cfg.smtp_host, self.cfg.smtp_port, timeout=20) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            if self.cfg.smtp_user:
                smtp.login(self.cfg.smtp_user, self.cfg.smtp_password)
            smtp.send_message(mail)


class TwilioChannel:
    live = True

    def __init__(self, cfg: Settings):
        self.cfg = cfg
        token = f"{cfg.twilio_account_sid}:{cfg.twilio_auth_token}".encode()
        self._auth = "Basic " + base64.b64encode(token).decode()

    def _post(self, what: str, fields: dict[str, str]) -> None:
        req = urllib.request.Request(
            f"https://api.twilio.com/2010-04-01/Accounts/{self.cfg.twilio_account_sid}/{what}.json",
            data=urllib.parse.urlencode(fields).encode(),
            headers={"Authorization": self._auth},
        )
        try:
            with urllib.request.urlopen(req, timeout=20):
                return
        except urllib.error.HTTPError as exc:
            try:
                body = json.load(exc)
                detail = f"Twilio error {body.get('code')}: {body.get('message')}"
            except Exception:
                detail = f"Twilio HTTP {exc.code}"
            raise RuntimeError(detail) from None

    def send(self, msg: Outgoing) -> None:
        if msg.channel == "sms":
            self._post("Messages", {"To": msg.phone, "From": self.cfg.twilio_from_number, "Body": msg.text[:1500]})
        elif msg.channel == "whatsapp":
            sender = f"whatsapp:{self.cfg.twilio_whatsapp_from}"
            self._post("Messages", {"To": f"whatsapp:{msg.phone}", "From": sender, "Body": msg.text[:1500]})
        else:
            say = re.sub(r"[<>&]", " ", " ".join(ln for ln in msg.text.splitlines() if ln.strip() and "http" not in ln))[:600]
            twiml = f'<Response><Pause length="1"/><Say language="en-IN">{say}</Say><Pause length="1"/><Say language="en-IN">Again. {say}</Say></Response>'
            self._post("Calls", {"To": msg.phone, "From": self.cfg.twilio_from_number, "Twiml": twiml})


def build_channels(cfg: Settings) -> dict[str, Channel]:
    out: dict[str, Channel] = dict.fromkeys(CHANNELS, DryChannel())
    if cfg.smtp_host and cfg.smtp_from:
        out["email"] = EmailChannel(cfg)
    if cfg.twilio_account_sid and cfg.twilio_auth_token and cfg.twilio_from_number:
        twilio = TwilioChannel(cfg)
        for ch in (c.strip() for c in cfg.twilio_channels.split(",")):
            if ch in ("call", "sms") or (ch == "whatsapp" and cfg.twilio_whatsapp_from):
                out[ch] = twilio
    return out
