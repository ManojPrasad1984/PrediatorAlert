"""Our own view of the business: customers and what we can do for them, reports, and a forecast.

It never shows camera photos, mobile numbers or the people who are alerted, and recorder logins nobody can read.
Numbers come from one small document per day, so a report costs the free database next to nothing.
"""

from __future__ import annotations

import hmac
import logging
import re
import secrets
import time
from collections import Counter
from datetime import datetime

from ownerapp.channels import PAID
from ownerapp.common import NotFound, Problem, acct, digest
from ownerapp.logs import HOME, day_of

log = logging.getLogger(__name__)
DAYS = "days"  # partition
KEEP = 400 * 86400
AREA_SECONDS = 12 * 3600
SNAPSHOT_SECONDS = 6 * 3600
FREE_HOURS, FREE_REQUESTS = 200, 2_000_000  # Azure Container Apps, a month, for our size of 0.25 processor and 0.5 GB
NEED_DAYS, NEED_CUSTOMERS = 28, 5  # below this a forecast would be a guess


def slope(values: list[float]) -> float:
    """Growth per step of the straight line through the values."""
    n = len(values)
    mid, mean = (n - 1) / 2, sum(values) / n
    return sum((i - mid) * (v - mean) for i, v in enumerate(values)) / (sum((i - mid) ** 2 for i in range(n)) or 1)


class Desk:
    """Part of Service."""

    # ---------------------------------------------------------------- who may come in
    def enter(self, account_id: str, sid: str, change: bool = False) -> None:
        """For us only, and never with a password alone. Changes want the codes from the last ten minutes."""
        account = self._staff(account_id)
        live = self.codes.live()
        if not account.get("totp") and not live["email"] and not (live["phone"] and account.get("phone_ok")):
            raise Problem("This area needs a second sign-in step. Switch it on first, it is free.", 403, need="two_step")
        if change:
            self.fresh(account_id, sid)
        else:
            self.fresh(account_id, sid, AREA_SECONDS)

    def deed(self, by: str, what: str, about: str = "") -> None:
        self.store.put("system", {"id": f"deed-{secrets.token_hex(8)}", "kind": "deed", "ts": time.time(), "by": self._account(by)["name"], "what": what, "about": about}, KEEP)

    def deeds(self) -> list[dict]:
        return self.store.list("system", "deed", limit=40)

    # ---------------------------------------------------------------- counting
    def count(self, account_id: str, ts: float | None = None, **n: float) -> None:
        """Never in the way of an alert: a count that fails is only a count."""
        try:
            self._count(f"day-{day_of(ts or time.time())}", account_id, n)
        except Exception:
            log.exception("Not counted")

    def _count(self, doc_id: str, account_id: str, n: dict, **totals) -> None:
        with self._locks["days"]:
            day = self.store.get(DAYS, doc_id) or {"id": doc_id, "kind": "day", "ts": datetime.strptime(doc_id[4:], "%Y-%m-%d").replace(tzinfo=HOME).timestamp(), "by": {}}
            if n:
                mine = Counter(day["by"].get(account_id, {}))
                mine.update(n)
                day["by"][account_id] = {k: round(v, 2) for k, v in mine.items() if v}
            day.update(totals)
            self.store.put(DAYS, day, KEEP)

    def meter(self, now: float) -> None:
        """Called by the worker now and then: how long the server was awake, and twice a day how big the business is."""
        up, self._up_since = now - self._up_since, now
        hits, self.hits = self.hits, 0
        if 0 < up < 3600:
            self.count("server", now, up=up, requests=hits)
        if now - self._snapshot_at > SNAPSHOT_SECONDS:
            doc_id = f"day-{day_of(now)}"
            self._snapshot_at = (self.store.get(DAYS, doc_id) or {}).get("size_at", 0)  # the server starts anew many times a day
            if now - self._snapshot_at > SNAPSHOT_SECONDS:
                self._snapshot_at = now
                self._count(doc_id, "", {}, size=self._size(now), size_at=now)

    def _customers(self) -> list[tuple[str, dict]]:
        pairs = [(e["account"], self.store.get(acct(e["account"]), "account")) for e in self.store.list("email", "email", limit=5000)]
        return [(i, a) for i, a in pairs if a and not a.get("staff")]

    def _worth(self, account: dict, now: float) -> float:
        """What this customer pays a month. 0 in the trial, when paused and when payment is overdue."""
        bill = self.billing(account, now)
        pays = not account["trial"] if bill["state"] == "test" else bill["state"] in ("paid", "soon", "due") and not bill.get("trial")
        return self._plan(account)["price"] if pays and not account.get("suspended") else 0

    def _size(self, now: float) -> dict:
        size = Counter({"customers": 0, "trial": 0, "paying": 0, "income": 0, "sites": 0, "cameras": 0, "phones": 0})
        for i, a in self._customers():
            sites, worth = self._sites(i), self._worth(a, now)
            size.update(customers=1, trial=int(a["trial"]), paying=int(worth > 0), income=worth, sites=len(sites), cameras=self._active_cameras(sites), phones=sum(len(s["devices"]) for s in sites))
        return dict(size)

    # ---------------------------------------------------------------- customers
    def customers(self) -> list[dict]:
        now = time.time()
        devices = {d["id"]: d for d in self.store.list("device", "device", limit=5000)}
        month = self._month_by_account(now)
        out = []
        for i, a in self._customers():
            sites = self._sites(i)
            phones = [devices[d] for s in sites for d in s["devices"] if d in devices]
            silent = sum(1 for d in phones if d["silent"] or now - d["last_seen"] > self._patience(d))
            problems = [p for d in phones for p in d.get("problems", [])]
            seen = max([s.get("seen", s["ts"]) for s in self.store.list(acct(i), "session", limit=50)] + [a["created"]])
            out.append({
                "id": i, "name": a["name"], "email": a["email"], "plan": a["plan"], "trial": a["trial"], "created": a["created"], "suspended": bool(a.get("suspended")),
                "billing": self.billing(a, now), "sites": len(sites), "cameras": self._active_cameras(sites), "phones": len(phones), "silent": silent,
                "bad": sum(p["level"] == "bad" for p in problems), "warn": sum(p["level"] == "warn" for p in problems), "seen": seen,
                "alerts": month.get(i, {}).get("alerts", 0), "false": month.get(i, {}).get("false", 0), "unanswered": month.get(i, {}).get("unanswered", 0),
            })
        return sorted(out, key=lambda c: -c["created"])

    def customer(self, customer_id: str) -> dict:
        a, now = self._customer(customer_id), time.time()
        sites = []
        for s in self._sites(customer_id):
            phones = [d for d in (self.store.get("device", i) for i in s["devices"]) if d]
            sites.append({
                "name": s["name"], "cameras": len(s["cameras"]), "active": sum(c["active"] for c in s["cameras"].values()), "people": len(s["contacts"]),
                "phones": [{"name": d["name"], "model": (d.get("phone") or {}).get("model", ""), "version": d["version"], "last_seen": d["last_seen"], "silent": d["silent"] or now - d["last_seen"] > self._patience(d),
                            "problems": [{k: p.get(k) for k in ("level", "text")} for p in d.get("problems", [])]} for d in phones],
            })
        return {"id": customer_id, "name": a["name"], "email": a["email"], "plan": a["plan"], "trial": a["trial"], "created": a["created"], "suspended": a.get("suspended", 0), "two_step": bool(a.get("totp")),
                "billing": self.billing(a, now), "sites": sites, "payments": self.store.list(acct(customer_id), "payment", limit=12), "signed_in": len(self.store.list(acct(customer_id), "session"))}

    def _customer(self, customer_id: str) -> dict:
        a = self.store.get(acct(customer_id), "account") if re.fullmatch(r"[0-9a-f]{16}", customer_id, re.ASCII) else None
        if not a or a.get("staff"):
            raise NotFound
        return a

    def customer_do(self, by: str, customer_id: str, what: str, value: str = "") -> None:
        with self._locks[customer_id]:
            a = self._customer(customer_id)
            if what == "pause":
                self.store.put(acct(customer_id), {**a, "suspended": time.time()})
                self._end_sessions(customer_id)
                self._tell(a["email"], "your account is paused", "Your account was paused. Until it is on again, nobody is alerted about anything at your sites. Please contact us.", theirs=False)
            elif what == "resume":
                self.store.put(acct(customer_id), {**a, "suspended": 0})
                self._tell(a["email"], "your account is on again", "Your account is on again, and alerts are sent. Sign in and switch on the app alarm on your phones once more.", theirs=False)
            elif what == "plan":
                plan = self.cfg.plan_by_id.get(value)
                if not plan:
                    raise NotFound
                active = self._active_cameras(self._sites(customer_id))
                if active > plan["cameras"]:
                    raise Problem(f"{plan['name']} covers {plan['cameras']} active cameras and this customer has {active}.")
                self.store.put(acct(customer_id), {**a, "plan": value})
            elif what == "days":
                if not re.fullmatch(r"\d{1,3}", value) or not 1 <= int(value) <= 366:
                    raise Problem("Type a number of days from 1 to 366.")
                if not self.paying():
                    raise Problem("Payment is not switched on, so nothing ends and no days are needed.")
                until = max(time.time(), self.billing(a)["until"]) + int(value) * 86400
                self.store.put(acct(customer_id), {**a, **({"paid_until": until} if a.get("paid_until") else {"trial_until": until})})
            elif what == "sign-out":
                self._end_sessions(customer_id)
            elif what == "delete":
                if value.strip().lower() != a["email"]:
                    raise Problem("Type the customer's email address exactly, to be sure.")
                self._erase(customer_id, a)
            else:
                raise NotFound
        shown = {"plan": f"plan: {value}", "days": f"{value} free days"}.get(what, what)
        self.deed(by, shown, "a deleted customer" if what == "delete" else a["email"])

    def _forget_counts(self, account_id: str) -> None:
        """The numbers of a deleted customer stay in our totals, but belong to nobody any more."""
        with self._locks["days"]:
            for day in self.store.list(DAYS, "day", limit=400):
                if mine := day["by"].pop(account_id, None):
                    day["by"]["gone"] = dict(Counter(day["by"].get("gone", {})) + Counter(mine))
                    self.store.put(DAYS, day, KEEP)
            for d in self.store.list("system", "deed", limit=400):
                if d.get("about") == (self.store.get(acct(account_id), "account") or {}).get("email"):
                    self.store.put("system", {**d, "about": "a deleted customer"}, KEEP)

    # ---------------------------------------------------------------- reports
    def _days(self, days: int, now: float) -> list[dict]:
        """Every day, oldest first, also those on which nothing happened."""
        have = {d["id"]: d for d in self.store.list(DAYS, "day", limit=400, since=now - (days + 1) * 86400)}
        names = [f"day-{day_of(now - i * 86400)}" for i in range(days)][::-1]
        return [have.get(n) or {"id": n, "by": {}} for n in names]

    def _month_by_account(self, now: float) -> dict[str, Counter]:
        out: dict[str, Counter] = {}
        for d in self._days(30, now):
            for i, n in d["by"].items():
                out.setdefault(i, Counter()).update(n)
        return out

    def report_view(self, days: int = 30) -> dict:
        now = time.time()
        rows, size = [], None
        for d in self._days(days, now):
            n: Counter = Counter()
            for i, x in d["by"].items():
                if i != "server":
                    n.update(x)
            size = d.get("size") or size
            rows.append({"day": d["id"][4:], "alerts": n["alerts"], "confirmed": n["confirmed"], "false": n["false"], "unanswered": n["unanswered"], "down_hours": round(n["down"] / 3600, 1),
                         "income": round(n["paid"], 2), "failed": sum(v for k, v in n.items() if k.startswith("failed_")), "customers": (d.get("size") or {}).get("customers")})
        today = self._size(now)
        devices = self.store.list("device", "device", limit=5000)
        names = ("alerts", "confirmed", "false", "unanswered", "down_hours", "income", "failed")
        return {
            "days": rows, "sum": {k: round(sum(r[k] for r in rows), 2) for k in names}, "now": today | {"silent": sum(1 for d in devices if d["silent"] or now - d["last_seen"] > self._patience(d))},
            "paying": self.paying(), "forecast": self.forecast(today, now), "deeds": self.deeds(),
        }

    def forecast(self, size: dict, now: float) -> dict:
        """An estimate for three months: a straight line through what was. Until there is enough to go by, it says so."""
        days = self._days(90, now)
        seen = [d["size"]["customers"] for d in days if d.get("size")]
        month = days[-30:]
        used = Counter()
        for d in month:
            for i, n in d["by"].items():
                used.update({("server_" if i == "server" else "") + k: v for k, v in n.items()})
        measured = max(1, sum(1 for d in month if "server" in d["by"]))
        # Providers: what was sent, or would have been sent, at the prices typed on the business page.
        cost, unknown = 0.0, []
        for way in sorted(PAID) + ["code"]:
            n = used[f"sent_{way}"] + used[f"test_{way}"]
            price = getattr(self.cfg, f"cost_{way}")
            if n and not price:
                unknown.append(way)
            cost += n * float(price or 0)
        hours, requests = used["server_up"] / 3600 / measured * 30, used["server_requests"] / measured * 30
        out = {
            "cost": round(cost, 2), "cost_unknown": unknown, "messages": {way: used[f"sent_{way}"] + used[f"test_{way}"] for way in sorted(PAID) + ["code"]},
            "azure": {"hours": round(hours, 1), "free_hours": FREE_HOURS, "requests": round(requests), "free_requests": FREE_REQUESTS, "days_measured": measured if used["server_up"] else 0},
            "enough": False, "have_days": len(seen), "need_days": NEED_DAYS, "need_customers": NEED_CUSTOMERS,
        }
        phones = size["phones"]
        if phones and measured >= 7:  # the server wakes for all phones together, so mostly the requests grow with them
            out["azure"]["phones_free"] = int(phones * FREE_REQUESTS / max(1, requests))
        if len(seen) < NEED_DAYS or size["customers"] < NEED_CUSTOMERS:
            return out
        per_day, each = slope(seen), size["income"] / size["customers"]
        spread = max(0.5 * abs(per_day), 0.02 * size["customers"] / 30)  # a wide range is honest with so few numbers
        out.update(enough=True, months=[
            {"month": m, **{name: max(0, round(size["customers"] + g * 30 * m)) for name, g in (("low", per_day - spread), ("likely", per_day), ("high", per_day + spread))}}
            for m in (1, 2, 3)
        ])
        for row in out["months"]:
            row["income"] = round(row["likely"] * each)
            row["cost"] = round(cost * row["likely"] / size["customers"])
        return out

    # ---------------------------------------------------------------- the summary that Claude reads
    def summary_key(self, by: str, make: bool) -> str:
        """Opens the summary below and nothing else. Shown once; a new one ends the old one."""
        key = secrets.token_urlsafe(32) if make else ""
        self.store.put("system", {"id": "summary", "hash": digest(key) if key else "", "ts": time.time()})
        self.deed(by, "summary key made" if make else "summary key switched off")
        return key

    def summary_on(self) -> float:
        doc = self.store.get("system", "summary") or {}
        return doc["ts"] if doc.get("hash") else 0

    def summary(self, key: str) -> dict:
        """Numbers and errors only: no customer, site, camera or person is named."""
        doc = self.store.get("system", "summary")
        if not doc or not doc["hash"] or not hmac.compare_digest(doc["hash"], digest(key)):
            raise NotFound
        report = self.report_view(28)
        return {"days": report["days"], "sum": report["sum"], "now": report["now"], "forecast": report["forecast"], "logs": self.log_view(7)}


