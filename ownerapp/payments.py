"""Plans and money. In test mode plans change freely. With Razorpay the owner pays one month at a time on Razorpay's own page
(UPI or card), so no card detail ever reaches us. We believe a payment only after asking Razorpay itself."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import time

from ownerapp.channels import post
from ownerapp.common import NotFound, Problem, acct

log = logging.getLogger(__name__)
MONTH = 30 * 86400
SOON = 5 * 86400


class Razorpay:
    base = "https://api.razorpay.com/v1/payment_links"

    def __init__(self, key: str, secret: str):
        self.auth = (key, secret)

    def create(self, paise: int, ref: str, text: str, back: str, name: str, email: str) -> dict:
        body = {
            "amount": paise, "currency": "INR", "reference_id": ref, "description": text, "expire_by": int(time.time()) + 86400, "reminder_enable": False,
            "customer": {"name": name, "email": email}, "notify": {"sms": False, "email": False}, "callback_url": back, "callback_method": "get",
        }
        return post(self.base, body, auth=self.auth, as_json=True, name="Razorpay")

    def get(self, link_id: str) -> dict:
        return post(f"{self.base}/{link_id}", b"", auth=self.auth, name="Razorpay")


class Payments:
    """Part of Service."""

    def paying(self) -> bool:
        return self.cfg.payments == "razorpay" and bool(self.cfg.razorpay_key_id and self.cfg.razorpay_key_secret)

    def price(self, plan: dict) -> dict:
        gst = round(plan["price"] * self.cfg.gst_percent / 100, 2)
        return {"price": plan["price"], "gst": gst, "total": round(plan["price"] + gst, 2)}

    def billing(self, account: dict, now: float | None = None) -> dict:
        """state: test, paid, soon, due (still everything works) or over (calls, SMS and WhatsApp stop)."""
        now = now or time.time()
        if not self.paying() or account.get("staff"):
            return {"state": "test" if not self.paying() else "paid", "until": 0}
        since = (self.store.get("system", "config") or {}).get("paying_since", 0)
        until = account.get("paid_until") or account.get("trial_until") or max(account["created"], since) + self.cfg.trial_days * 86400
        state = "over" if now > until + self.cfg.grace_days * 86400 else "due" if now > until else "soon" if now > until - SOON else "paid"
        return {"state": state, "until": until, "trial": not account.get("paid_until")}

    def choose_plan(self, account_id: str, plan_id: str) -> dict:
        """In test mode, and for a plan without a price, it starts at once. Otherwise gives the address of the payment page."""
        plan = self.cfg.plan_by_id.get(plan_id)
        if not plan or plan.get("hidden"):
            raise NotFound
        with self._locks[account_id]:
            active = self._active_cameras(self._sites(account_id))
            if active > plan["cameras"]:
                raise Problem(f"{plan['name']} covers {plan['cameras']} active cameras and you have {active}. Switch off {active - plan['cameras']} first.")
            account = self._account(account_id)
            total = self.price(plan)["total"]
            if not self.paying() or total <= 0 or account.get("staff"):
                self.store.put(acct(account_id), {**account, "plan": plan_id, "trial": False, "plan_since": time.time()})
                return {}
        ref = "p" + secrets.token_hex(12)
        try:
            link = Razorpay(*self._razorpay()).create(round(total * 100), ref, f"{self.cfg.product_name} {plan['name']}, one month", f"{self.cfg.public_url}/paid", account["name"], account["email"])
            pay = {"id": ref, "account": account_id, "plan": plan_id, "price": plan["price"], "total": total, "link": link["id"], "status": "open", "ts": time.time()}
            url = link["short_url"]
        except (RuntimeError, KeyError) as exc:
            log.error("No payment page: %s", exc)
            raise Problem("The payment page could not be opened. Please try again in a few minutes.", 503) from None
        self.store.put("pay", pay, 400 * 86400)
        return {"pay": url}

    def _razorpay(self) -> tuple[str, str]:
        return self.cfg.razorpay_key_id, self.cfg.razorpay_key_secret

    def settle(self, ref: str) -> bool:
        """Asks Razorpay about a payment, and starts the month once. Safe to call any number of times, by anybody."""
        pay = self.store.get("pay", ref) if re.fullmatch(r"p[0-9a-f]{24}", ref or "", re.ASCII) else None
        if not pay:
            return False
        if pay["status"] == "paid":
            return True
        link = Razorpay(*self._razorpay()).get(pay["link"])
        if link.get("status") != "paid" or link.get("reference_id") != ref or int(link.get("amount_paid", 0)) < round(pay["total"] * 100):
            return False
        with self._locks[pay["account"]]:
            if self.store.get("pay", ref)["status"] == "paid":
                return True
            account, now = self._account(pay["account"]), time.time()
            left = max(0.0, account.get("paid_until", 0) - now)
            if left and pay["plan"] != account["plan"] and pay["price"]:  # what is left of the old plan counts for the new one
                left *= self._plan(account)["price"] / pay["price"]
            account.update(plan=pay["plan"], trial=False, plan_since=now, paid_until=now + left + MONTH)
            self.store.put("pay", {**pay, "status": "paid", "paid_at": now}, 400 * 86400)
            self.store.put(acct(pay["account"]), account)
            self.store.put(acct(pay["account"]), {"id": f"payment-{ref}", "kind": "payment", "ts": now, "plan": self.cfg.plan_by_id[pay["plan"]]["name"] if pay["plan"] in self.cfg.plan_by_id else pay["plan"], "total": pay["total"], "until": account["paid_until"]})
        self.count(pay["account"], now, paid=pay["total"])
        return True

    def razorpay_hook(self, body: bytes, signature: str) -> bool:
        secret = self.cfg.razorpay_webhook_secret
        return bool(secret) and hmac.compare_digest(hmac.new(secret.encode(), body, hashlib.sha256).hexdigest().encode(), signature.encode())
