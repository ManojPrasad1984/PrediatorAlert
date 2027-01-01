"""Version 2 site phones: every setting is made here, the phone only applies it and tells how it is.

The wanted setup is put together from the phone's record (recorders, watching) and the site's cameras. It gets a
new number (`rev`) whenever it differs from the last one, so no other code has to remember to count.
Recorder logins arrive sealed for one phone: we can pass them on, but not read them.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import secrets
import time
import urllib.request

from ownerapp.common import NotFound, Problem, acct, digest

log = logging.getLogger(__name__)

COMMANDS = ("search", "list_channels", "retry_login", "test_detection", "test_alert", "load_test", "stop_load_test", "photo")
MAX_PHONE_CAMERAS = 10
MAX_RECORDERS = 10
BUSY_SECONDS = 120  # after a change the phone reports every few seconds for so long
BRANDS = ("CP_PLUS", "HIKVISION", "OTHER", "")
TOLD = ("battery", "charging", "temp_c", "free_mb", "wifi_dbm", "network", "since_start", "phone", "locked", "missing", "error", "recorders", "found", "can")


class SitePhones:
    """Part of Service."""

    def _phone(self, account_id: str, site_id: str, device_id: str) -> tuple[dict, dict]:
        site = self._site(account_id, site_id)
        device = self.store.get("device", device_id) if device_id in site["devices"] else None
        if not device:
            raise NotFound
        if device.get("api", 1) < 2:
            raise Problem("Update the site app on this phone first. Then you can set it up from here.", 409)
        return site, device

    @staticmethod
    def _setup(device: dict) -> dict:
        return device.setdefault("setup", {"watching": True, "sharp": True, "alarm_here": False, "lock": True, "recorders": []})

    def _phone_cameras(self, site: dict, device: dict) -> list[dict]:
        """Its own cameras, those of the phone it is to replace, and those left behind by an unlinked phone whose recorder it has."""
        mine = (device["id"] + "-", *([device["replaces"] + "-"] if device.get("replaces") else []))
        recorders = {r["id"] for r in self._setup(device)["recorders"]} | ({""} if device.get("heir") else set())
        return [
            c for k, c in site["cameras"].items()
            if "recorder" in c and (k.startswith(mine) or (c.get("lost") and c["recorder"] in recorders))
        ][:MAX_PHONE_CAMERAS]

    def settings(self, site: dict, device: dict) -> dict:
        """What the phone should do now. Changes `device` (rev) when that is new; the caller stores it."""
        setup = self._setup(device)
        want = {
            "watching": setup["watching"], "sharp": setup["sharp"], "alarm_here": setup["alarm_here"], "lock": setup.get("lock", True),
            "recorders": [{"id": r["id"], "brand": r["brand"], **({"login": r["login"]} if r.get("login") else {})} for r in setup["recorders"]],
            "cameras": [
                {"id": c["cid"], "recorder": c["recorder"], "channel": c.get("channel") or 0, "name": c["label"], "on": bool(c["active"]),
                 "animals": c["animals"], "people": c["people"], "start": c["start"], "end": c["end"], "seconds": c.get("seconds", 0), **({"zones": c["zones"]} if c.get("zones") else {})}
                for c in self._phone_cameras(site, device)
            ],
        }
        mark = digest(json.dumps(want, sort_keys=True))
        if device.get("mark") != mark:
            device.update(mark=mark, rev=device.get("rev", 0) + 1)
        return {"rev": device["rev"], **want}

    def _changed(self, device: dict, now: float | None = None) -> None:
        """Stores the phone's record after a change by the owner, and calls the phone."""
        device["busy_until"] = (now or time.time()) + BUSY_SECONDS
        self.store.put("device", device)
        self._wake(device)

    def _wake(self, device: dict) -> None:
        """A line without content to the phone's own channel, so that it reports now. It may get lost: the phone reports by the clock anyway."""
        if device.get("wake") and time.time() - self._woken.get(device["id"], 0) > 5:
            self._woken[device["id"]] = time.time()
            self.pool.submit(self._wake_now, device["wake"])

    @staticmethod
    def _wake_now(url: str) -> None:
        try:
            urllib.request.urlopen(urllib.request.Request(url, b"now", {"User-Agent": "wake"}), timeout=10).close()
        except OSError as exc:
            log.info("Wake-up not delivered: %s", type(exc).__name__)

    def wake_cameras(self, site: dict, camera_id: str = "") -> None:
        """After a change of a camera, for the phones of the site that take their settings from here."""
        for i in site["devices"]:
            device = self.store.get("device", i)
            if device and device.get("api", 1) >= 2 and (not camera_id or camera_id.startswith(i)):
                self._changed(device)

    # ---------------------------------------------------------------- what the owner does
    def near(self, account_id: str, site_id: str, device_id: str) -> None:
        """The owner looks at the setup of this phone: it should answer quickly."""
        with self._locks[account_id]:
            _, device = self._phone(account_id, site_id, device_id)
            if device.get("busy_until", 0) < time.time() + BUSY_SECONDS / 2:
                self._changed(device)

    def edit_phone(self, account_id: str, site_id: str, device_id: str, change: dict) -> None:
        with self._locks[account_id]:
            site = self._site(account_id, site_id)
            if device_id not in site["devices"]:
                raise NotFound
            device = self.store.get("device", device_id)
            if (name := change.pop("name", None)) is not None:
                if not name.strip():
                    raise Problem("Please give the phone a name.")
                device["name"] = name.strip()
            if change:
                _, _ = self._phone(account_id, site_id, device_id)
                self._setup(device).update({k: bool(v) for k, v in change.items() if k in ("watching", "sharp", "alarm_here", "lock")})
            self._changed(device)

    def save_recorder(self, account_id: str, site_id: str, device_id: str, recorder_id: str, host: str, brand: str, login: str) -> str:
        """`login` is sealed in the owner's browser with this phone's key. `host` is only for the owner to see: the
        phone believes the address inside the seal, so we could not send the password elsewhere."""
        host = host.strip()
        if not re.fullmatch(r"[A-Za-z0-9.-]{1,100}(:\d{1,5})?", host):
            raise Problem("Please type the address as in 192.168.0.11.")
        if brand not in BRANDS:
            raise Problem("Choose one of the brands.")
        try:
            sealed = len(base64.b64decode(login, validate=True))
        except ValueError:
            sealed = 0
        if sealed != 256:
            raise Problem("The login could not be sealed for this phone. Reload the page and try again.")
        with self._locks[account_id]:
            _, device = self._phone(account_id, site_id, device_id)
            recorders = self._setup(device)["recorders"]
            found = next((r for r in recorders if r["id"] == recorder_id), None)
            if recorder_id and not found:
                raise NotFound
            if not found:
                if len(recorders) >= MAX_RECORDERS:
                    raise Problem(f"One phone can have {MAX_RECORDERS} recorders or cameras with an address of their own.")
                found = {"id": "r" + secrets.token_hex(4)}
                recorders.append(found)
            found.update(host=host, brand=brand, login=login, needs_login=False, since=time.time())
            self._changed(device)
        return found["id"]

    def remove_recorder(self, account_id: str, site_id: str, device_id: str, recorder_id: str) -> None:
        with self._locks[account_id]:
            site, device = self._phone(account_id, site_id, device_id)
            setup = self._setup(device)
            left = [r for r in setup["recorders"] if r["id"] != recorder_id]
            if len(left) == len(setup["recorders"]):
                raise NotFound
            for k in [k for k, c in site["cameras"].items() if c.get("recorder") == recorder_id and (k.startswith(device_id) or c.get("lost"))]:
                self._drop_photo(account_id, self._still(site_id, k))
                del site["cameras"][k]
            setup["recorders"] = left
            self.store.put(acct(account_id), site)
            self._changed(device)

    def add_cameras(self, account_id: str, site_id: str, device_id: str, recorder_id: str, channels: list[int]) -> None:
        """`recorder_id` empty: the phone's own camera."""
        with self._locks[account_id]:
            site, device = self._phone(account_id, site_id, device_id)
            if recorder_id and recorder_id not in {r["id"] for r in self._setup(device)["recorders"]}:
                raise NotFound
            have = {(c["recorder"], c.get("channel") or 0) for c in self._phone_cameras(site, device)}
            new = [n for n in dict.fromkeys(channels if recorder_id else [0]) if (recorder_id, n) not in have]
            if len(have) + len(new) > MAX_PHONE_CAMERAS:
                raise Problem(f"One phone watches up to {MAX_PHONE_CAMERAS} cameras. For more, link a second phone.")
            for n in new:
                cid = f"{recorder_id or 'own'}-{n}"
                key = self._camera_key(device_id, cid)
                # Left behind by an older phone that sent only the channel: its settings come back.
                old = next((k for k, c in site["cameras"].items() if c.get("lost") and "recorder" not in c and recorder_id and c.get("channel") == n), None)
                if old:
                    site["cameras"][key] = {**site["cameras"].pop(old), "cid": cid, "lost": False}
                    cam = site["cameras"][key]
                else:
                    cam = self._add_camera(account_id, site, key, cid, f"Camera {n}" if recorder_id else "Phone camera")
                if cam:
                    cam.update(recorder=recorder_id, channel=n, online=False, state="new", on=True)
            self.store.put(acct(account_id), site)
            self._changed(device)

    def command(self, account_id: str, site_id: str, device_id: str, kind: str, recorder_id: str = "") -> str:
        if kind not in COMMANDS:
            raise NotFound
        with self._locks[account_id]:
            _, device = self._phone(account_id, site_id, device_id)
            if recorder_id and recorder_id not in {r["id"] for r in self._setup(device)["recorders"]}:
                raise NotFound
            now = time.time()
            old = [c for c in device.get("commands", []) if now - c["ts"] < 86400][-9:]
            for c in old:  # asked again: one is enough
                if (c["type"], c["recorder"], c["status"]) == (kind, recorder_id, "waiting"):
                    self._changed(device)
                    return c["id"]
            cmd = {"id": "q" + secrets.token_hex(6), "type": kind, "recorder": recorder_id, "ts": now, "status": "waiting", "text": ""}
            device["commands"] = [*old, cmd]
            self._changed(device)
        return cmd["id"]

    # ---------------------------------------------------------------- what the phone says
    def heartbeat2(self, device: dict, body: dict, now: float | None = None) -> dict:
        now = now or time.time()
        account_id, site_id = device["account"], device["site"]
        say: list[tuple[str, str]] = []  # (level, text) for the owner
        with self._locks[account_id]:
            site = self._site(account_id, site_id)
            d = self.store.get("device", device["id"])
            if not d:
                raise NotFound
            was_silent, name, first = d["silent"], d["name"], d.get("api", 1) < 2
            if was_silent:
                self.count(account_id, now, down=now - d["last_seen"])
            testing = d["load_test"] = bool(body.get("load_test"))
            d.update({k: body[k] for k in TOLD if body.get(k) is not None})
            d.update(api=2, last_seen=now, silent=False, version=body.get("app_version") or d["version"], applied=body["rev"])
            if body.get("log"):
                self.phone_log(d, body["log"], now)
            if first:
                d["busy_until"] = now + 600
            if "wake" not in d:
                d["wake"] = f"{self.cfg.wake_base}/wd{secrets.token_hex(20)}" if self.cfg.wake_base.startswith("https://") else ""
            if body.get("watching") is not None:
                d["watches"] = body["watching"]
            if body.get("public_key") and body["public_key"] != d.get("public_key"):
                if d.get("public_key"):  # the app was installed anew: what was sealed for the old key is useless
                    for r in self._setup(d)["recorders"]:
                        r.update(login="", needs_login=True)
                d["public_key"] = body["public_key"]
            if body.get("local") and not self._setup(d)["recorders"] and not body["rev"]:
                self._import(account_id, site, d, body["local"])
            done = {r["id"]: r for r in body.get("results") or []}
            for c in d.get("commands", []):
                if c["id"] in done and c["status"] == "waiting":
                    c.update(status="done" if done[c["id"]]["ok"] else "failed", text=done[c["id"]]["text"], at=now)
            cameras = body.get("cameras") or []
            live = any(c.get("state") == "live" or (c.get("state") is None and c.get("online")) for c in cameras)
            if d.get("replaces") and live:
                self._take_over(account_id, site, d, now)
            if not d.get("replaces") and not testing:  # the camera test makes all cameras look away for a while
                wanted = {c["cid"]: c for c in self._phone_cameras(site, d)}
                for c in cameras:
                    cid = c.get("id") or ""
                    key = self._camera_key(d["id"], cid)
                    cam = site["cameras"].get(key)
                    if not cam and cid in wanted:  # left behind by an earlier phone, and now watched by this one
                        cam = self._found_again(account_id, site, key, cid, "")
                    if cam:
                        state = c.get("state") or ("live" if c.get("online", True) else "unreachable")
                        cam.update(state=state, online=state in ("live", "off"), on=True, check_seconds=c.get("check_seconds"), behind=bool(c.get("behind")))
                say += self._problems(d, body.get("problems"), now)
            settings = self.settings(site, d)
            if body.get("going_off"):
                d["silent"] = True  # said now, so not again in twenty minutes
                say.append(("bad", f"{name} is being switched off. Nobody watches its cameras until it is on again."))
            stopped = (body.get("stopped_for") or 0) // 60
            if was_silent and not d["silent"]:
                why = f" The app was not running for {stopped} minutes." if stopped else " Only the connection was away." if body.get("stopped_for") == 0 else ""
                say.append(("good", f"{name} is back.{why} The site is being watched again."))
            elif stopped >= 5:
                say.append(("bad", f"The app on {name} was not running for {stopped} minutes. It runs again now."))
            self.store.put("device", d)
            self.store.put(acct(account_id), site)
        for level, text in say:
            self._health(account_id, site_id, text, now, level=level)
        busy = d.get("busy_until", 0) > now
        every = self.cfg.report_seconds
        answer = {
            "ok": True, "site_name": site["name"], "account": self.opaque(account_id), "rev": settings["rev"],
            "next_seconds": 5 if busy else max(30, int(every - now % every)),  # on the clock, so that all phones wake the server together
            "heartbeat_seconds": every, "muted": [], "commands": [{k: c[k] for k in ("id", "type", "recorder")} for c in d.get("commands", []) if c["status"] == "waiting" and now - c["ts"] < 3600],
        }
        if d.get("wake"):
            answer["wake"] = d["wake"]
        if settings["rev"] != body["rev"]:
            answer["settings"] = settings
        return answer

    def opaque(self, account_id: str) -> str:
        """Lets a phone notice that it is being linked to another account, and tells it nothing else."""
        return digest(f"account:{account_id}:{self._link_secret.hex()}")[:24]

    def _import(self, account_id: str, site: dict, d: dict, local: dict) -> None:
        """A phone that was set up on the phone itself hands over its recorders and cameras, once. Logins stay on it."""
        self._setup(d)["recorders"] = [{"id": r["id"], "host": r.get("host", ""), "brand": r.get("brand", ""), "login": "", "needs_login": False} for r in local.get("recorders", [])][:MAX_RECORDERS]
        known = {r["id"] for r in self._setup(d)["recorders"]}
        for c in local.get("cameras", [])[:MAX_PHONE_CAMERAS]:
            if c.get("recorder") and c["recorder"] not in known:
                continue
            key = self._camera_key(d["id"], c["id"])
            fresh = key not in site["cameras"]
            cam = site["cameras"].get(key) or self._add_camera(account_id, site, key, c["id"], c["name"])
            if not cam:
                continue
            cam.update(recorder=c.get("recorder", ""), channel=c.get("channel") or 0, seconds=c.get("seconds") or 0, on=True)
            if fresh:  # otherwise the owner has set these here already
                cam.update(animals=c["animals"], people=c["people"], start=c["start"], end=c["end"])
            if not c["on"]:
                cam["active"] = False

    def _problems(self, d: dict, now_has: list[dict] | None, now: float) -> list[tuple[str, str]]:
        """What to tell the owner: a new problem once, a serious one also when it is solved, and not every flicker."""
        if now_has is None:
            return []
        before, told, say = {p["key"]: p for p in d.get("problems", [])}, d.setdefault("told", {}), []
        for p in now_has:
            old = before.get(p["key"])
            if old and (old["level"] == p["level"] or old["level"] == "bad"):
                continue
            times = [t for t in told.get(p["key"], {}).get("times", []) if t > now - 3600]
            quiet = len(times) >= 3
            if not quiet:
                text = p["text"]
                if len(times) == 2:
                    text += " This comes and goes, so we stay quiet about it for an hour. The app shows how it is now."
                say.append((p["level"], text))
                times.append(now)
            told[p["key"]] = {"times": times, "said": not quiet}
        for key in before.keys() - {p["key"] for p in now_has}:
            if before[key]["level"] == "bad" and told.get(key, {}).get("said"):
                say.append(("good", f"Solved: {before[key]['text']}"))
        for key in [k for k, v in told.items() if k not in {p["key"] for p in now_has} and v["times"] and v["times"][-1] < now - 3600]:
            del told[key]
        d["problems"] = now_has
        return say

    def phone_view(self, site: dict, d: dict) -> dict:
        """What the owner app shows of a version 2 phone."""
        if d.get("api", 1) < 2:
            return {"api": 1}
        setup, heard = self._setup(d), {r["id"]: r for r in d.get("recorders") or []}
        want = self.settings(site, dict(d))["rev"]
        return {
            "api": 2, "watching": setup["watching"], "sharp": setup["sharp"], "alarm_here": setup["alarm_here"], "lock": setup.get("lock", True), "load_test": bool(d.get("load_test")), "can": d.get("can") or [], "public_key": d.get("public_key", ""),
            "waiting": want != d.get("applied"), "problems": d.get("problems", []), "found": d.get("found") or [],
            "recorders": [
                {k: r.get(k) for k in ("id", "host", "brand", "needs_login")} | {"state": heard.get(r["id"], {}).get("state", ""), "channels": heard.get(r["id"], {}).get("channels") or []}
                for r in setup["recorders"]
            ],
            "commands": d.get("commands", [])[-6:],
            **{k: d.get(k) for k in ("error", "free_mb", "wifi_dbm", "network", "since_start", "phone", "locked", "missing")},
        }
