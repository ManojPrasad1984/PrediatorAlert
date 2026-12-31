"""Small document store: JSON documents in partitions, in SQLite or in Azure Cosmos DB (free tier).

A document has an "id", and for lists a "kind" and a "ts". The server runs as one process, which
takes a lock per account before it changes anything (see service.py), so no transactions are needed.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Protocol


class Exists(Exception):
    pass


class Store(Protocol):
    def get(self, pk: str, id: str) -> dict | None: ...
    def put(self, pk: str, doc: dict, ttl: int | None = None) -> None: ...
    def create(self, pk: str, doc: dict, ttl: int | None = None) -> None: ...
    def delete(self, pk: str, id: str) -> None: ...
    def list(self, pk: str, kind: str, limit: int = 1000, before: float | None = None, since: float | None = None) -> list[dict]: ...
    def drop(self, pk: str) -> None: ...


class SqliteStore:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.lock = threading.Lock()
        self.db.executescript(
            "PRAGMA journal_mode=WAL;"
            "CREATE TABLE IF NOT EXISTS docs (pk TEXT, id TEXT, kind TEXT, ts REAL, expires REAL, body TEXT, PRIMARY KEY (pk, id));"
            "CREATE INDEX IF NOT EXISTS docs_list ON docs (pk, kind, ts);"
            "CREATE INDEX IF NOT EXISTS docs_expires ON docs (expires) WHERE expires IS NOT NULL;"
        )

    def _run(self, sql: str, args: tuple = ()) -> list:
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def get(self, pk, id):
        rows = self._run("SELECT body FROM docs WHERE pk=? AND id=? AND (expires IS NULL OR expires>?)", (pk, id, time.time()))
        return json.loads(rows[0][0]) if rows else None

    def _row(self, pk, doc, ttl):
        return pk, doc["id"], doc.get("kind"), doc.get("ts"), time.time() + ttl if ttl else None, json.dumps(doc)

    def put(self, pk, doc, ttl=None):
        self._run("INSERT OR REPLACE INTO docs VALUES (?,?,?,?,?,?)", self._row(pk, doc, ttl))

    def create(self, pk, doc, ttl=None):
        self._run("DELETE FROM docs WHERE expires<=?", (time.time(),))
        try:
            self._run("INSERT INTO docs VALUES (?,?,?,?,?,?)", self._row(pk, doc, ttl))
        except sqlite3.IntegrityError as exc:
            raise Exists from exc

    def delete(self, pk, id):
        self._run("DELETE FROM docs WHERE pk=? AND id=?", (pk, id))

    def list(self, pk, kind, limit=1000, before=None, since=None):
        rows = self._run(
            "SELECT body FROM docs WHERE pk=? AND kind=? AND (expires IS NULL OR expires>?) AND ts<? AND ts>=? ORDER BY ts DESC LIMIT ?",
            (pk, kind, time.time(), before if before is not None else 1e18, since if since is not None else -1e18, limit),
        )
        return [json.loads(r[0]) for r in rows]

    def drop(self, pk):
        self._run("DELETE FROM docs WHERE pk=?", (pk,))


class CosmosStore:
    """One container, partition key /pk. It shares the database's throughput, so it adds no cost."""

    def __init__(self, endpoint: str, key: str, database: str, container: str, client=None):
        if client is None:
            from azure.cosmos import CosmosClient, PartitionKey

            db = CosmosClient(endpoint, credential=key).create_database_if_not_exists(database, offer_throughput=400)
            client = db.create_container_if_not_exists(
                container,
                partition_key=PartitionKey(path="/pk"),
                default_ttl=-1,  # documents expire only when they carry their own ttl
                indexing_policy={
                    "indexingMode": "consistent",
                    "includedPaths": [{"path": "/kind/?"}, {"path": "/ts/?"}],
                    "excludedPaths": [{"path": "/*"}],
                },
            )
        self.c = client

    @staticmethod
    def _missing(exc: Exception) -> bool:
        return getattr(exc, "status_code", None) == 404

    @staticmethod
    def _clean(item: dict) -> dict:
        return {k: v for k, v in item.items() if not k.startswith("_") and k not in ("pk", "ttl")}

    def get(self, pk, id):
        try:
            return self._clean(self.c.read_item(id, partition_key=pk))
        except Exception as exc:
            if self._missing(exc):
                return None
            raise

    @staticmethod
    def _item(pk, doc, ttl):
        return {**doc, "pk": pk, **({"ttl": int(ttl)} if ttl else {})}

    def put(self, pk, doc, ttl=None):
        self.c.upsert_item(self._item(pk, doc, ttl))

    def create(self, pk, doc, ttl=None):
        try:
            self.c.create_item(self._item(pk, doc, ttl))
        except Exception as exc:
            if getattr(exc, "status_code", None) == 409:
                raise Exists from exc
            raise

    def delete(self, pk, id):
        try:
            self.c.delete_item(id, partition_key=pk)
        except Exception as exc:
            if not self._missing(exc):
                raise

    def list(self, pk, kind, limit=1000, before=None, since=None):
        rows = self.c.query_items(
            "SELECT TOP @n * FROM c WHERE c.kind=@k AND c.ts<@b AND c.ts>=@s ORDER BY c.ts DESC",
            parameters=[
                {"name": "@n", "value": int(limit)},
                {"name": "@k", "value": kind},
                {"name": "@b", "value": before if before is not None else 1e15},
                {"name": "@s", "value": since if since is not None else 0},
            ],
            partition_key=pk,
        )
        return [self._clean(r) for r in rows]

    def drop(self, pk):
        for row in list_all(self.c, pk):
            self.delete(pk, row["id"])


def list_all(container, pk: str) -> list[dict]:
    return list(container.query_items("SELECT c.id FROM c", partition_key=pk))


def build_store(cfg) -> Store:
    if cfg.store == "cosmos":
        return CosmosStore(cfg.cosmos_endpoint, cfg.cosmos_key, cfg.cosmos_database, cfg.cosmos_container)
    return SqliteStore(cfg.sqlite_path)
