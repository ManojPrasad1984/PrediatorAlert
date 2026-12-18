"""Phone alerts through a Telegram bot.

Messages go into the on-disk outbox first and a background thread sends
them, so an alert raised while the internet is down is delivered when it
comes back, and the detection loop never waits on the network.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import requests

from predatoralert.config import TelegramConfig
from predatoralert.storage import Storage

log = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/{method}"


class TelegramSender:
    def __init__(self, cfg: TelegramConfig, session: requests.Session | None = None):
        self.cfg = cfg
        self.session = session or requests.Session()

    def send(self, text: str, photo: str | None) -> bool:
        """Send to every chat. True only if all chats got it."""
        ok_all = True
        for chat in self.cfg.chat_ids:
            try:
                if photo and Path(photo).exists():
                    with open(photo, "rb") as fh:
                        r = self.session.post(
                            API.format(token=self.cfg.bot_token, method="sendPhoto"),
                            data={"chat_id": chat, "caption": text[:1024]},
                            files={"photo": fh},
                            timeout=20,
                        )
                else:
                    r = self.session.post(
                        API.format(token=self.cfg.bot_token, method="sendMessage"),
                        data={"chat_id": chat, "text": text},
                        timeout=20,
                    )
                if r.status_code != 200:
                    log.warning("Telegram chat %s: HTTP %s %s", chat, r.status_code, r.text[:200])
                    ok_all = False
            except requests.RequestException as exc:
                log.warning("Telegram chat %s: %s", chat, exc)
                ok_all = False
        return ok_all


class Notifier(threading.Thread):
    """Drains the outbox. Retries every `retry_seconds` while offline."""

    def __init__(self, storage: Storage, sender: TelegramSender | None, retry_seconds: float = 15.0):
        super().__init__(name="notifier", daemon=True)
        self.storage = storage
        self.sender = sender
        self.retry_seconds = retry_seconds
        self._wake = threading.Event()
        self._stop = threading.Event()

    def queue(self, kind: str, text: str, photo: Path | None = None) -> None:
        self.storage.queue_message(kind, text, photo)
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def drain_once(self) -> int:
        """Try to send everything pending. Returns how many were sent."""
        if self.sender is None:
            return 0
        sent = 0
        for msg in self.storage.pending_messages():
            if self.sender.send(msg["text"], msg["photo"]):
                self.storage.mark_sent(msg["id"])
                sent += 1
            else:
                self.storage.mark_failed(msg["id"])
                break  # probably offline: keep order, try again later
        return sent

    def run(self) -> None:
        while not self._stop.is_set():
            self.drain_once()
            self._wake.wait(self.retry_seconds)
            self._wake.clear()
