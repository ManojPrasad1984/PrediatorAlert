"""What goes wrong in the server, the web app and the site phones, so that it can be improved.

Equal entries of one day are one document with a count, which keeps this small. Nothing personal is kept: whatever
looks like an address, a number or a key is taken out here, whoever sent it. Customers appear only as a code.
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time
import traceback
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

from ownerapp.common import digest

LOG = "log"  # partition
KEEP_DAYS, KEEP_STATS = 30, 90
PER_DAY = 300  # different entries; what is over is only counted
HOME = ZoneInfo("Asia/Kolkata")  # the day of the business
KINDS = {"start", "crash", "restart", "camera", "recorder", "error"}
MEANS = {"checks": sum, "alerts": sum, "dropouts": sum, "check_ms_max": max, "slowest_camera_s": max, "temp_max": max, "memory_mb": max, "battery_min": min}


def day_of(ts: float) -> str:
    return datetime.fromtimestamp(ts, HOME).strftime("%Y-%m-%d")


def scrub(text: str) -> str:
    text = re.sub(r"\b\w+://\S+", "<address>", str(text))
    text = re.sub(r"[^\s@<>,;:]+@[^\s@<>,;]+", "<email>", text)
    text = re.sub(r"\b\d{1,3}(\.\d{1,3}){3}(:\d+)?\b", "<address>", text)
    text = re.sub(r"\+?\d[\d ()-]{6,}\d", "<number>", text)
    text = re.sub(r"\b(?=[\w-]*\d)[\w-]{16,}", "<key>", text)
    return re.sub(r"\s+", " ", text).strip()[:300]


def place(exc: BaseException) -> str:
    """The kind of error and the last line of our own code, without its message, which can hold anything."""
    ours = [f for f in traceback.extract_tb(exc.__traceback__) if "ownerapp" in f.filename]
    return type(exc).__name__ + (f" at {ours[-1].filename.rsplit('/', 1)[-1]}:{ours[-1].lineno}" if ours else "")


class Catcher(logging.Handler):
    """Collects the server's own warnings and errors. The worker stores them, so logging never waits for the database."""

    def __init__(self, service):
        super().__init__(logging.WARNING)
        self.service = service

    def emit(self, record: logging.LogRecord) -> None:
        try:
            exc = record.exc_info[1] if record.exc_info else None
            # The words without what was filled in: that can be a customer's.
            text = " ".join(x for x in (str(record.msg).split("\n")[0], place(exc) if exc else "", *(type(a).__name__ for a in (record.args if isinstance(record.args, tuple) else ()) if isinstance(a, BaseException))) if x)
            self.service.note("server", "error" if record.levelno >= logging.ERROR else "warning", text)
        except Exception:
            pass


class Logs:
    """Part of Service."""

    def _start_logs(self) -> None:
        self._notes: Counter = Counter()
        self._notes_lock = threading.Lock()

    def note(self, source: str, kind: str, text: str, version: str = "", account_id: str = "", n: int = 1) -> None:
        key = (source, kind, scrub(text), scrub(version)[:20], self.opaque(account_id)[:10] if account_id else "")
        with self._notes_lock:
            if key in self._notes or len(self._notes) < 500:
                self._notes[key] += n

    def save_notes(self, now: float) -> None:
        with self._notes_lock:
            notes, self._notes = self._notes, Counter()
        if not notes:
            return
        day = day_of(now)
        known = self.store.get(LOG, f"count-{day}") or {"id": f"count-{day}", "n": 0}
        before = known["n"]
        for (source, kind, text, version, who), n in notes.items():
            doc_id = f"log-{day}-{digest(f'{source}|{kind}|{text}|{version}')[:20]}"
            doc = self.store.get(LOG, doc_id)
            if not doc:
                if known["n"] >= PER_DAY:
                    source, kind, text, version, doc_id = "server", "warning", "More kinds of entries than are kept in one day", "", f"log-{day}-more"
                    doc = self.store.get(LOG, doc_id)
                known["n"] += 1
                doc = doc or {"id": doc_id, "kind": "log", "first": now, "source": source, "what": kind, "text": text, "version": version, "n": 0, "who": []}
            doc.update(ts=now, n=doc["n"] + n, who=list(dict.fromkeys([*doc["who"], *([who] if who else [])]))[:50])
            self.store.put(LOG, doc, KEEP_DAYS * 86400)
        if known["n"] != before:
            self.store.put(LOG, known, 2 * 86400)

    # ---------------------------------------------------------------- from a site phone
    def phone_log(self, device: dict, entries: list, now: float) -> None:
        """Entries come again when our answer got lost, so `device` remembers the last ones. The caller stores it."""
        seen = device.get("logged", [])
        phone, stats = device.get("phone") or {}, []
        for e in entries[:40]:
            if not isinstance(e, dict):
                continue
            mark = digest(str(e.get("id", ""))[:40])[:8]
            if mark in seen:
                continue
            seen = [*seen, mark][-120:]
            if e.get("kind") == "stats":
                stats.append(e.get("data"))
            elif e.get("kind") in KINDS:
                n = e.get("n")
                self.note("site phone", e["kind"], e.get("text", ""), device.get("version", ""), device["account"], n if isinstance(n, int) and 0 < n < 10_000 else 1)
        device["logged"] = seen
        if stats:
            self._phone_stats(device, str(phone.get("model") or "")[:60], [s for s in stats if isinstance(s, dict)], now)

    def _phone_stats(self, device: dict, model: str, stats: list[dict], now: float) -> None:
        doc_id = f"stat-{day_of(now)}-{self.opaque(device['id'])[:12]}"
        doc = self.store.get(LOG, doc_id) or {"id": doc_id, "kind": "stat", "hours": 0, "ms_sum": 0.0, "n": {}}
        for s in stats:
            s = {k: v for k, v in s.items() if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and abs(v) < 1e9}
            doc["hours"] += 1
            doc["ms_sum"] += s.get("check_ms", 0) * s.get("checks", 0)
            for k, how in MEANS.items():
                if k in s:
                    doc["n"][k] = how([doc["n"][k], s[k]]) if k in doc["n"] else s[k]
        doc.update(ts=now, model=model, version=device.get("version", ""))
        self.store.put(LOG, doc, KEEP_STATS * 86400)

    # ---------------------------------------------------------------- what we see of it
    def log_view(self, days: int, now: float | None = None) -> dict:
        now = now or time.time()
        self.save_notes(now)
        rows: dict[tuple, dict] = {}
        for d in self.store.list(LOG, "log", limit=3000, since=now - days * 86400):
            row = rows.setdefault((d["source"], d["what"], d["text"], d["version"]), {k: d[k] for k in ("source", "what", "text", "version")} | {"n": 0, "who": set(), "days": 0, "last": 0, "first": d["first"]})
            row["n"] += d["n"]
            row["days"] += 1
            row["who"].update(d["who"])
            row["last"], row["first"] = max(row["last"], d["ts"]), min(row["first"], d["first"])
        weight = {"crash": 0, "error": 1, "restart": 2}
        entries = sorted(rows.values(), key=lambda r: (weight.get(r["what"], 3), -r["n"]))[:200]
        models: dict[tuple, dict] = {}
        for d in self.store.list(LOG, "stat", limit=3000, since=now - days * 86400):
            m = models.setdefault((d["model"] or "Unknown", d["version"]), {"model": d["model"] or "Unknown", "version": d["version"], "days": 0, "ms_sum": 0.0, "n": {}})
            m["days"] += 1
            m["ms_sum"] += d["ms_sum"]
            for k, v in d["n"].items():
                m["n"][k] = MEANS[k]([m["n"][k], v]) if k in m["n"] else v
        return {
            "entries": [{**r, "customers": len(r["who"]), "who": None} for r in entries],
            "phones": [{"model": m["model"], "version": m["version"], "phone_days": m["days"], "check_ms": round(m["ms_sum"] / m["n"]["checks"]) if m["n"].get("checks") else None, **m["n"]} for m in models.values()],
        }
