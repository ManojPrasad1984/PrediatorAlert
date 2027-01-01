"""python -m ownerapp.preview out.html   one file with the demo in it, to share without a server"""

import base64
import json
import random
import sys
import time
from pathlib import Path

from ownerapp.logs import day_of
from ownerapp.service import Service
from ownerapp.settings import Settings

WEB = Path(__file__).parent / "web"
TYPES = {".jpg": "image/jpeg", ".svg": "image/svg+xml", ".woff2": "font/woff2"}


def data(name: str) -> str:
    p = WEB / name
    return f"data:{TYPES[p.suffix]};base64,{base64.b64encode(p.read_bytes()).decode()}"


def sample() -> dict:
    """What our own area shows, from the real server code, with made-up customers in a database in memory."""
    rnd, now = random.Random(7), time.time()
    svc = Service(Settings(public_url="https://watchdog.example", sqlite_path=":memory:", config_key="sample"))
    svc.store.put("system", {"id": "staff", "account": "0" * 16})
    svc.store.put("a:" + "0" * 16, {"id": "account", "staff": True, "name": "Asha Demo", "email": "asha@example.com", "created": now})
    people = [
        ("Teak Grove Resort", "advance", 12, 62), ("Lake View Farm", "intermediate", 6, 51), ("City Transport", "advance", 9, 44), ("Green Acres", "basic", 3, 35),
        ("Hill Top Villa", "basic", 2, 27), ("Sunrise Traders", "intermediate", 5, 18), ("Old Mill House", "basic", 4, 9), ("River Camp", "intermediate", 0, 1),
    ]
    for n, (name, plan, cameras, age) in enumerate(people):
        email, i = f"{name.split()[0].lower()}@example.com", f"{n + 1:016x}"
        svc.store.put("email", {"id": f"e{n}", "kind": "email", "ts": now - age * 86400, "account": i})
        svc.store.put(f"a:{i}", {"id": "account", "email": email, "name": name, "plan": plan, "trial": age < 30, "created": now - age * 86400, "totp": n % 2 == 0})
        svc.store.put(f"a:{i}", {"id": "session-1", "kind": "session", "ts": now - n * 40_000, "seen": now - n * 9_000})
        d = f"{n + 101:016x}"
        problems = [{"key": "wifi", "level": "warn", "since": now, "text": "The Wi-Fi signal is weak. Move the phone closer to the router."}] if n == 1 else []
        if cameras:
            seen = now - (7000 if n == 3 else 120)
            svc.store.put("device", {"id": d, "kind": "device", "ts": now, "account": i, "site": "s", "name": "Site phone", "version": "0.3", "api": 2, "last_seen": seen, "silent": n == 3, "problems": problems, "phone": {"model": ("realme P1 5G", "Redmi Note 11")[n % 2]}})
        svc.store.put(f"a:{i}", {"id": "site-s", "kind": "site", "ts": now, "name": name, "cameras": {f"{d}-{c}": {"active": True, "label": "Camera"} for c in range(cameras)}, "contacts": [{}] * 2, "devices": [d] if cameras else []})
        for day in range(age):
            hits = rnd.choice((0, 0, 1, 1, 2, 3)) if cameras else 0
            wrong = sum(rnd.random() < 0.3 for _ in range(hits))
            missed = int(hits > wrong and rnd.random() < 0.12)
            svc._count(f"day-{day_of(now - day * 86400)}", i, {"alerts": hits, "false": wrong, "confirmed": hits - wrong - missed, "unanswered": missed, "test_call": hits, "test_sms": hits, "sent_telegram": hits, "down": 5400 if rnd.random() < 0.06 else 0})
    for day in range(62):
        svc._count(f"day-{day_of(now - day * 86400)}", "server", {"up": 14_000 + 900 * rnd.random(), "requests": 5200 - 60 * day}, size={"customers": sum(age > day for *_, age in people)})
    for source, kind, text, n in (("site phone", "restart", "detection did not answer for 60 s", 3), ("site phone", "camera", "r1-2 unreachable, 340 s dark", 11), ("server", "sending", "Telegram: Telegram could not be reached", 2), ("web app", "error", "TypeError: Failed to fetch at app.js:61", 4)):
        svc.note(source, kind, text, "0.3" if source == "site phone" else "", f"{n:016x}", n)
    for n, model in enumerate(("realme P1 5G", "Redmi Note 11")):
        svc._phone_stats({"id": f"x{n}", "version": "0.3"}, model, [{"checks": 9000, "check_ms": 210 + 260 * n, "slowest_camera_s": 2 + 3 * n, "temp_max": 39 + 4 * n, "dropouts": n}], now)
    svc.deed("0" * 16, "plan: advance", "city@example.com")
    customers = svc.customers()
    return json.loads(json.dumps({
        "settings": svc.business_view("0" * 16), "report": {n: svc.report_view(n) for n in (7, 30, 90)}, "logs": svc.log_view(7),
        "customers": customers, "customer": {c["id"]: svc.customer(c["id"]) for c in customers},
    }))


def build() -> str:
    css, app, demo, business = ((WEB / n).read_text("utf-8") for n in ("app.css", "app.js", "demo.js", "business.js"))
    for font in ("anek.woff2", "anek-ext.woff2"):
        css = css.replace(f"/{font}", data(font))
    images = {n: data(f"demo-{n}.jpg") for n in ("tiger", "fence", "pond", "trail")} | {"icon": data("icon.svg")}
    about = (
        "The WatchDog owner app with made-up data. A resort or house owner sees each camera, answers a wildlife alert, switches cameras on "
        "and off, chooses who is called and picks a plan. Dark green and orange, works on phone and desktop. A security camera alert app demo."
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>WatchDog owner app</title>'
        f'<meta name="claude:search" content="{about}"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
        f'<style>{css}</style></head><body><div id="app"></div><dialog id="sheet" aria-labelledby="sheet-title"></dialog>'
        '<dialog id="verify" aria-labelledby="verify-title"></dialog>'
        '<dialog id="alarm" aria-labelledby="alarm-title"></dialog><div id="toast" role="status" aria-live="polite"></div>'
        f"<script>window.DEMO_IMG={json.dumps(images)}</script><script>window.DEMO_STAFF={json.dumps(sample()).replace("</", "<\\/")}</script><script>{demo}</script><script>{business}</script><script>{app}</script></body></html>"
    )


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(build(), "utf-8")
