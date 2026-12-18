"""Central hub: receives events and heartbeats from every resort box and shows them on one page.

Run:  python -m predatoralert.hub
Set up with environment variables (easy on Azure Container Apps):

  PREDATORALERT_HUB_KEYS      site keys, "moharli-1:longkey1,pench-2:longkey2" (required)
  PREDATORALERT_HUB_USER      dashboard user name (default admin)
  PREDATORALERT_HUB_PASSWORD  dashboard password (required)
  PREDATORALERT_HUB_STORE     "sqlite" (default; local disk, for tests and self-hosting)
                              or "cosmos" (Azure Cosmos DB free tier: data survives restarts)
  PREDATORALERT_HUB_SQLITE    sqlite file (default hub-data/hub.db)
  COSMOS_ENDPOINT, COSMOS_KEY Cosmos DB account address and key (store=cosmos)
  COSMOS_DATABASE             default "predatoralert"; container "items", partition key /site_id
  PORT                        default 8780
  PREDATORALERT_HUB_OFFLINE_MINUTES  a site with no heartbeat for this long shows OFFLINE (default 150)

A site's API key only lets it write its own site_id. Nothing here can reach the
resort's cameras: the boxes push, the hub never pulls.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qs, urlparse

log = logging.getLogger("predatoralert.hub")

MAX_BODY = 3 * 1024 * 1024  # a 640 px snapshot is ~60 KB; Cosmos items max out at 2 MB
SPECIES_OK = {"tiger", "leopard", "sloth_bear", "person", "snake", "elephant", "wild_boar", "dog", "cattle"}


# ---------------------------------------------------------------- config
@dataclass
class HubConfig:
    keys: dict[str, str]
    password: str
    username: str = "admin"
    store: str = "sqlite"
    sqlite_path: str = "hub-data/hub.db"
    cosmos_endpoint: str = ""
    cosmos_key: str = ""
    cosmos_database: str = "predatoralert"
    port: int = 8780
    offline_minutes: int = 150
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "HubConfig":
        env = dict(os.environ if env is None else env)
        keys = {}
        for pair in env.get("PREDATORALERT_HUB_KEYS", "").split(","):
            if pair.strip():
                site, _, key = pair.strip().partition(":")
                if not site or len(key) < 16:
                    raise ValueError(f"Bad PREDATORALERT_HUB_KEYS entry for '{site}': use site:key, key 16+ characters.")
                keys[site] = key
        if not keys:
            raise ValueError("Set PREDATORALERT_HUB_KEYS, e.g. moharli-1:<long random key>.")
        password = env.get("PREDATORALERT_HUB_PASSWORD", "")
        if not password:
            raise ValueError("Set PREDATORALERT_HUB_PASSWORD for the hub dashboard.")
        cfg = cls(
            keys=keys,
            password=password,
            username=env.get("PREDATORALERT_HUB_USER", "admin"),
            store=env.get("PREDATORALERT_HUB_STORE", "sqlite").lower(),
            sqlite_path=env.get("PREDATORALERT_HUB_SQLITE", "hub-data/hub.db"),
            cosmos_endpoint=env.get("COSMOS_ENDPOINT", ""),
            cosmos_key=env.get("COSMOS_KEY", ""),
            cosmos_database=env.get("COSMOS_DATABASE", "predatoralert"),
            port=int(env.get("PORT", "8780")),
            offline_minutes=int(env.get("PREDATORALERT_HUB_OFFLINE_MINUTES", "150")),
        )
        if cfg.store not in ("sqlite", "cosmos"):
            raise ValueError("PREDATORALERT_HUB_STORE must be sqlite or cosmos.")
        if cfg.store == "cosmos" and not (cfg.cosmos_endpoint and cfg.cosmos_key):
            raise ValueError("Set COSMOS_ENDPOINT and COSMOS_KEY for store=cosmos.")
        return cfg


# ---------------------------------------------------------------- stores
class HubStore(Protocol):
    def upsert_event(self, site: str, ev: dict, snapshot: bytes | None) -> None: ...
    def set_feedback(self, site: str, event_id: int, feedback: str | None) -> None: ...
    def heartbeat(self, site: str, info: dict) -> None: ...
    def sites(self) -> list[dict]: ...
    def events(self, site: str | None, limit: int) -> list[dict]: ...
    def snapshot(self, site: str, event_id: int) -> bytes | None: ...


class SqliteStore:
    """Local file. Fine for tests or a hub on your own server; NOT for Container Apps (disk is wiped on restart)."""

    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS events (site TEXT, event_id INTEGER, ts REAL, camera TEXT, species TEXT,
                confidence REAL, feedback TEXT, snapshot BLOB, received REAL, PRIMARY KEY (site, event_id));
            CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
            CREATE TABLE IF NOT EXISTS sites (site TEXT PRIMARY KEY, info TEXT, last_seen REAL);
            """
        )

    def upsert_event(self, site, ev, snapshot):
        with self.lock:
            self.db.execute(
                "INSERT INTO events (site, event_id, ts, camera, species, confidence, feedback, snapshot, received) "
                "VALUES (?,?,?,?,?,?,NULL,?,?) ON CONFLICT(site, event_id) DO UPDATE SET ts=excluded.ts, "
                "camera=excluded.camera, species=excluded.species, confidence=excluded.confidence, "
                "snapshot=COALESCE(excluded.snapshot, events.snapshot)",
                (site, ev["event_id"], ev["ts"], ev["camera"], ev["species"], ev["confidence"], snapshot, time.time()),
            )
            self._touch(site, None)
            self.db.commit()

    def set_feedback(self, site, event_id, feedback):
        with self.lock:
            self.db.execute("UPDATE events SET feedback=? WHERE site=? AND event_id=?", (feedback, site, event_id))
            self._touch(site, None)
            self.db.commit()

    def _touch(self, site, info):
        if info is None:
            self.db.execute(
                "INSERT INTO sites (site, info, last_seen) VALUES (?, '{}', ?) "
                "ON CONFLICT(site) DO UPDATE SET last_seen=excluded.last_seen",
                (site, time.time()),
            )
        else:
            self.db.execute(
                "INSERT INTO sites (site, info, last_seen) VALUES (?,?,?) "
                "ON CONFLICT(site) DO UPDATE SET info=excluded.info, last_seen=excluded.last_seen",
                (site, json.dumps(info), time.time()),
            )

    def heartbeat(self, site, info):
        with self.lock:
            self._touch(site, info)
            self.db.commit()

    def sites(self):
        with self.lock:
            rows = self.db.execute("SELECT site, info, last_seen FROM sites ORDER BY site").fetchall()
            since = time.time() - 86400
            counts = dict(
                self.db.execute(
                    "SELECT site, COUNT(*) FROM events WHERE ts >= ? AND COALESCE(feedback,'') != 'false' GROUP BY site",
                    (since,),
                ).fetchall()
            )
        return [{"site": s, **json.loads(i or "{}"), "last_seen": t, "events_24h": counts.get(s, 0)} for s, i, t in rows]

    def events(self, site, limit):
        q = "SELECT site, event_id, ts, camera, species, confidence, feedback, snapshot IS NOT NULL FROM events"
        args: list = []
        if site:
            q += " WHERE site=?"
            args.append(site)
        q += " ORDER BY ts DESC LIMIT ?"
        args.append(limit)
        with self.lock:
            rows = self.db.execute(q, args).fetchall()
        keys = ("site", "event_id", "ts", "camera", "species", "confidence", "feedback", "has_snapshot")
        return [dict(zip(keys, r)) | {"has_snapshot": bool(r[7])} for r in rows]

    def snapshot(self, site, event_id):
        with self.lock:
            row = self.db.execute("SELECT snapshot FROM events WHERE site=? AND event_id=?", (site, event_id)).fetchone()
        return row[0] if row and row[0] else None


class CosmosStore:
    """Azure Cosmos DB (NoSQL API). The free tier gives 1000 RU/s and 25 GB per subscription, always free.

    One container "items", partition key /site_id. Item kinds: "site", "event" and "snap" (snapshot kept
    apart so event lists stay cheap to read).
    """

    def __init__(self, endpoint: str, key: str, database: str, container=None):
        if container is None:
            from azure.cosmos import CosmosClient, PartitionKey

            client = CosmosClient(endpoint, credential=key)
            db = client.create_database_if_not_exists(database, offer_throughput=400)
            container = db.create_container_if_not_exists("items", partition_key=PartitionKey(path="/site_id"))
        self.c = container

    def upsert_event(self, site, ev, snapshot):
        old = self._read(f"event-{ev['event_id']}", site) or {}
        self.c.upsert_item(
            {
                "id": f"event-{ev['event_id']}",
                "kind": "event",
                "site_id": site,
                "event_id": ev["event_id"],
                "ts": ev["ts"],
                "camera": ev["camera"],
                "species": ev["species"],
                "confidence": ev["confidence"],
                "feedback": old.get("feedback"),
                "has_snapshot": bool(snapshot) or old.get("has_snapshot", False),
                "received": time.time(),
            }
        )
        if snapshot:
            self.c.upsert_item(
                {"id": f"snap-{ev['event_id']}", "kind": "snap", "site_id": site, "jpeg_b64": base64.b64encode(snapshot).decode()}
            )
        self._touch(site)

    def _read(self, item_id, site):
        try:
            return self.c.read_item(item_id, partition_key=site)
        except Exception as exc:  # azure.cosmos.exceptions.CosmosResourceNotFoundError
            if getattr(exc, "status_code", None) == 404 or type(exc).__name__.endswith("NotFoundError"):
                return None
            raise

    def set_feedback(self, site, event_id, feedback):
        item = self._read(f"event-{event_id}", site)
        if item:
            item["feedback"] = feedback
            self.c.upsert_item(item)
        self._touch(site)

    def _touch(self, site, info: dict | None = None):
        item = self._read("site", site) or {"id": "site", "kind": "site", "site_id": site}
        if info is not None:
            item["info"] = info
        item["last_seen"] = time.time()
        self.c.upsert_item(item)

    def heartbeat(self, site, info):
        self._touch(site, info)

    def sites(self):
        since = time.time() - 86400
        sites = list(
            self.c.query_items("SELECT * FROM c WHERE c.kind = 'site'", enable_cross_partition_query=True)
        )
        out = []
        for s in sites:
            n = list(
                self.c.query_items(
                    "SELECT VALUE COUNT(1) FROM c WHERE c.kind = 'event' AND c.ts >= @since "
                    "AND (NOT IS_DEFINED(c.feedback) OR IS_NULL(c.feedback) OR c.feedback != 'false')",
                    parameters=[{"name": "@since", "value": since}],
                    partition_key=s["site_id"],
                )
            )
            out.append({"site": s["site_id"], **s.get("info", {}), "last_seen": s.get("last_seen"), "events_24h": n[0] if n else 0})
        return sorted(out, key=lambda x: x["site"])

    def events(self, site, limit):
        q = "SELECT TOP @n c.site_id, c.event_id, c.ts, c.camera, c.species, c.confidence, c.feedback, c.has_snapshot FROM c WHERE c.kind = 'event'"
        params = [{"name": "@n", "value": int(limit)}]
        kw: dict = {"enable_cross_partition_query": True}
        if site:
            kw = {"partition_key": site}
        q += " ORDER BY c.ts DESC"
        rows = self.c.query_items(q, parameters=params, **kw)
        return [
            {
                "site": r["site_id"],
                "event_id": r["event_id"],
                "ts": r["ts"],
                "camera": r["camera"],
                "species": r["species"],
                "confidence": r["confidence"],
                "feedback": r.get("feedback"),
                "has_snapshot": bool(r.get("has_snapshot")),
            }
            for r in rows
        ]

    def snapshot(self, site, event_id):
        item = self._read(f"snap-{event_id}", site)
        return base64.b64decode(item["jpeg_b64"]) if item else None


def build_store(cfg: HubConfig) -> HubStore:
    if cfg.store == "cosmos":
        return CosmosStore(cfg.cosmos_endpoint, cfg.cosmos_key, cfg.cosmos_database)
    log.warning("Hub store is sqlite (%s): data is lost if this container restarts. Use cosmos in the cloud.", cfg.sqlite_path)
    return SqliteStore(cfg.sqlite_path)


# ---------------------------------------------------------------- ingest
class BadRequest(ValueError):
    pass


def ingest(store: HubStore, site: str, body: dict) -> str:
    kind = body.get("type")
    if body.get("site_id") != site:
        raise PermissionError("site_id does not match the API key")
    try:
        if kind == "event":
            species = str(body["species"])
            if species not in SPECIES_OK and not species.replace("_", "").isalnum():
                raise BadRequest("bad species")
            ev = {
                "event_id": int(body["event_id"]),
                "ts": float(body["ts"]),
                "camera": str(body["camera"])[:80],
                "species": species[:40],
                "confidence": float(body["confidence"]),
            }
            snap = None
            if body.get("snapshot_jpeg_b64"):
                snap = base64.b64decode(body["snapshot_jpeg_b64"], validate=True)
                if not snap.startswith(b"\xff\xd8"):
                    raise BadRequest("snapshot is not a JPEG")
            store.upsert_event(site, ev, snap)
        elif kind == "feedback":
            fb = body.get("feedback")
            if fb not in ("real", "false", None):
                raise BadRequest("bad feedback")
            store.set_feedback(site, int(body["event_id"]), fb)
        elif kind == "heartbeat":
            cams = body.get("cameras") or {}
            if not isinstance(cams, dict):
                raise BadRequest("cameras must be an object")
            info = {
                "site_name": str(body.get("site_name", site))[:120],
                "cameras": {str(k)[:80]: bool(v) for k, v in list(cams.items())[:64]},
                "version": str(body.get("sent_by", ""))[:40],
                "heartbeat": float(body.get("ts", time.time())),
            }
            store.heartbeat(site, info)
        else:
            raise BadRequest("unknown type")
    except (KeyError, TypeError, ValueError, binascii.Error) as exc:
        if isinstance(exc, BadRequest):
            raise
        raise BadRequest(f"invalid {kind}: {exc}") from exc
    return kind


# ---------------------------------------------------------------- web
PAGE = Path(__file__).with_name("web") / "hub.html"


class HubHandler(BaseHTTPRequestHandler):
    server_version = "PredatorAlertHub"
    hub: "Hub"

    def log_message(self, fmt, *args):
        log.debug("%s " + fmt, self.address_string(), *args)

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _viewer_ok(self) -> bool:
        import base64 as b64

        auth = self.headers.get("Authorization", "")
        if auth.startswith("Basic "):
            try:
                user, _, pw = b64.b64decode(auth[6:]).decode().partition(":")
            except (binascii.Error, UnicodeDecodeError):
                user, pw = "", ""
            cfg = self.hub.cfg
            if hmac.compare_digest(user, cfg.username) and hmac.compare_digest(pw, cfg.password):
                return True
        self._send(401, b"Sign in required", "text/plain", {"WWW-Authenticate": 'Basic realm="PredatorAlert hub"'})
        return False

    def _site_for_key(self) -> str | None:
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        token = auth[7:].strip()
        for site, key in self.hub.cfg.keys.items():
            if hmac.compare_digest(token, key):
                return site
        return None

    def do_POST(self):
        if urlparse(self.path).path != "/api/ingest":
            return self._json({"error": "not found"}, 404)
        site = self._site_for_key()
        if not site:
            return self._json({"error": "bad api key"}, 401)
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            return self._json({"error": "body too large or empty"}, 413 if length > MAX_BODY else 400)
        try:
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise BadRequest("body must be a JSON object")
            kind = ingest(self.hub.store, site, body)
        except PermissionError as exc:
            return self._json({"error": str(exc)}, 403)
        except (BadRequest, json.JSONDecodeError) as exc:
            return self._json({"error": str(exc)}, 400)
        except Exception:
            log.exception("Store error")
            return self._json({"error": "store unavailable"}, 503)
        return self._json({"ok": True, "type": kind})

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/healthz":
            return self._send(200, b"ok", "text/plain")
        if not self._viewer_ok():
            return
        q = parse_qs(url.query)
        parts = [p for p in url.path.split("/") if p]
        try:
            if url.path == "/":
                return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            if url.path == "/api/sites":
                now = time.time()
                limit = self.hub.cfg.offline_minutes * 60
                sites = self.hub.store.sites()
                for s in sites:
                    s["online"] = bool(s.get("last_seen")) and now - s["last_seen"] < limit
                known = {s["site"] for s in sites}
                sites += [{"site": k, "online": False, "last_seen": None, "events_24h": 0} for k in self.hub.cfg.keys if k not in known]
                return self._json({"sites": sites, "now": now})
            if url.path == "/api/events":
                site = (q.get("site") or [None])[0] or None
                limit = max(1, min(int((q.get("limit") or ["50"])[0]), 200))
                return self._json({"events": self.hub.store.events(site, limit)})
            if len(parts) == 3 and parts[0] == "media" and parts[2].endswith(".jpg"):
                site, event_id = parts[1], int(parts[2][:-4])
                if site not in self.hub.cfg.keys:
                    return self._json({"error": "not found"}, 404)
                jpg = self.hub.store.snapshot(site, event_id)
                if not jpg:
                    return self._json({"error": "not found"}, 404)
                return self._send(200, jpg, "image/jpeg")
        except ValueError:
            return self._json({"error": "bad request"}, 400)
        except Exception:
            log.exception("Store error")
            return self._json({"error": "store unavailable"}, 503)
        return self._json({"error": "not found"}, 404)


class Hub:
    def __init__(self, cfg: HubConfig, store: HubStore | None = None, host: str = "0.0.0.0"):
        self.cfg = cfg
        self.store = store or build_store(cfg)
        handler = type("BoundHubHandler", (HubHandler,), {"hub": self})
        self.server = ThreadingHTTPServer((host, cfg.port), handler)
        self.server.daemon_threads = True
        self.thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self.server.server_address[1]

    def start(self) -> None:
        self.thread = threading.Thread(target=self.server.serve_forever, name="hub", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    cfg = HubConfig.from_env()
    hub = Hub(cfg)
    log.info("Hub on port %d, store=%s, %d site key(s)", hub.port, cfg.store, len(cfg.keys))
    try:
        hub.server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
