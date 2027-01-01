"""The Telegram bot: how a person connects to it, and what happens when they press a button under an alert.

Telegram calls us at /hooks/telegram, so a sleeping server wakes up for it. We know a person only by their chat number:
a contact's chat is set by a personal link from the owner, a mobile number by the person pressing "Share my number".
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import time

from ownerapp.channels import TelegramChannel
from ownerapp.common import NotFound, Problem, acct, digest

log = logging.getLogger(__name__)
TG = "telegram"  # partition: "num-<hash of a number>" and "bot"


class TelegramBot:
    """Part of Service."""

    def bot_name(self) -> str:
        return (self.store.get(TG, "bot") or {}).get("name", "") if self.cfg.telegram_token else ""

    def hook_secret(self) -> str:
        return hmac.new(self._link_secret, b"telegram:" + self.cfg.telegram_token.encode(), hashlib.sha256).hexdigest()[:48]

    def connect_bot(self) -> str:
        """After a new token: asks Telegram who it belongs to, and has button presses sent to us. Returns the bot's name."""
        if not re.fullmatch(r"\d{5,20}:[\w-]{20,80}", self.cfg.telegram_token, re.ASCII):
            raise Problem("This does not look like a bot token. BotFather shows it as numbers, a colon and letters.")
        if not self.cfg.public_url.startswith("https://"):
            raise Problem("Telegram can only reach this app at its https address.")
        bot = TelegramChannel(self.cfg)
        try:
            name = bot.call("getMe")["username"]
            bot.call("setWebhook", url=f"{self.cfg.public_url}/hooks/telegram", secret_token=self.hook_secret(), allowed_updates=["message", "callback_query"])
        except (RuntimeError, KeyError) as exc:
            raise Problem(f"Telegram did not accept this token. {exc if isinstance(exc, RuntimeError) else ''}".strip()) from None
        self.store.put(TG, {"id": "bot", "name": name})
        return name

    def chat_of(self, phone: str) -> int | str:
        return (self.store.get(TG, f"num-{digest(phone)}") or {}).get("chat", "")

    # ---------------------------------------------------------------- connecting a person who is alerted
    def _contact_mark(self, body: str) -> str:
        return hmac.new(self._link_secret, b"contact:" + body.encode(), hashlib.sha256).hexdigest()[:24]

    def telegram_link(self, account_id: str, site_id: str, contact_id: str) -> str:
        """For one person. It works until somebody has used it; then the owner sees that name and can undo it."""
        name = self.bot_name()
        if contact_id not in {c["id"] for c in self._site(account_id, site_id)["contacts"]}:
            raise NotFound
        if not name:
            raise Problem("Telegram is not connected yet.")
        body = account_id + site_id + contact_id
        return f"https://t.me/{name}?start=c{body}{self._contact_mark(body)}"

    def telegram_undo(self, account_id: str, site_id: str, contact_id: str) -> None:
        with self._locks[account_id]:
            site = self._site(account_id, site_id)
            person = next((c for c in site["contacts"] if c["id"] == contact_id), None)
            if not person:
                raise NotFound
            person.update(telegram="", telegram_name="")
            self.store.put(acct(account_id), site)

    def _start_contact(self, token: str, chat: int, name: str) -> str:
        m = re.fullmatch(r"c(([0-9a-f]{16})([0-9a-f]{12})([0-9a-f]{8}))([0-9a-f]{24})", token, re.ASCII)
        if not m or not hmac.compare_digest(m[5], self._contact_mark(m[1])):
            return "This link is not valid. Ask for a new one."
        with self._locks[m[2]]:
            site = self.store.get(acct(m[2]), f"site-{m[3]}")
            person = site and next((c for c in site["contacts"] if c["id"] == m[4]), None)
            if not person:
                return "This link is not valid any more."
            if person.get("telegram") and person["telegram"] != chat:
                return "Somebody has used this link already. Ask the owner to disconnect it first."
            person.update(telegram=chat, telegram_name=name)
            if "telegram" not in person["channels"]:
                person["channels"] = ["telegram", *person["channels"]]
            self.store.put(acct(m[2]), site)
        return f"Connected. You now get alerts from {site['name']} here, with a photo.\n\nSwitch on sound for this chat, so that you hear them at night. This is free."

    # ---------------------------------------------------------------- what Telegram sends us
    def telegram_update(self, update: dict) -> None:
        bot = TelegramChannel(self.cfg)
        if press := update.get("callback_query"):
            said = self._pressed(str(press.get("data", "")), (press.get("from") or {}).get("id"))
            bot.call("answerCallbackQuery", callback_query_id=press["id"], text=said[:190], show_alert=True)
            shown = press.get("message") or {}
            if shown.get("chat"):
                bot.call("editMessageReplyMarkup", chat_id=shown["chat"]["id"], message_id=shown["message_id"], reply_markup={"inline_keyboard": []})
            return
        msg = update.get("message") or {}
        who, chat = msg.get("from") or {}, msg.get("chat") or {}
        if chat.get("type") != "private" or not who.get("id"):
            return
        text, contact, more = str(msg.get("text", "")), msg.get("contact"), {}
        if contact:
            if contact.get("user_id") != who["id"]:
                reply = "Please use the button to share your own number."
            else:
                number = "+" + re.sub(r"\D", "", str(contact.get("phone_number", "")))
                self.store.put(TG, {"id": f"num-{digest(number)}", "chat": chat["id"], "ts": time.time()})
                reply, more = "Thank you. Go back to the app and tap Send again. Your codes come here.", {"reply_markup": {"remove_keyboard": True}}
        elif text.startswith("/start c"):
            name = " ".join(x for x in (who.get("first_name"), who.get("last_name")) if x)[:60]
            reply = self._start_contact(text.removeprefix("/start ").strip(), chat["id"], name or "Telegram user")
        else:
            reply = f"This is {self.cfg.product_name}. To get security codes here, share your mobile number with the button below. To get alerts, open the personal link that the owner sent you."
            more = {"reply_markup": {"keyboard": [[{"text": "Share my number", "request_contact": True}]], "resize_keyboard": True, "one_time_keyboard": True}}
        bot.call("sendMessage", chat_id=chat["id"], text=reply, **more)

    @staticmethod
    def alert_buttons(account_id: str, a: dict, contact_id: str) -> list[tuple[str, str]]:
        if a["type"] != "detection":
            return []
        body = f"{account_id}{a['id'].removeprefix('alert-')}{contact_id}"  # 48 characters, Telegram allows 64
        return [("I will handle this", "y" + body), ("False alarm", "n" + body)]

    def _pressed(self, data: str, user: int | None) -> str:
        """In a private chat the chat number is the person's own number, so nobody else can press for them."""
        m = re.fullmatch(r"([yn])([0-9a-f]{16})([0-9a-f]{24})([0-9a-f]{8})", data, re.ASCII)
        alert = m and self.store.get(acct(m[2]), f"alert-{m[3]}")
        site = alert and self.store.get(acct(m[2]), f"site-{alert['site']}")
        person = site and next((c for c in site["contacts"] if c["id"] == m[4]), None)
        if not person or not user or person.get("telegram") != user:
            return "This alert is too old, or you are no longer on the list."
        if alert["status"] in ("confirmed", "false"):
            return f"{alert['closed_by']} has answered already."
        self.answer(m[2], alert["id"], "confirmed" if m[1] == "y" else "false", person["name"])
        return "Thank you. Nobody else is called." if m[1] == "y" else "Marked as a false alarm. Nobody else is called."


