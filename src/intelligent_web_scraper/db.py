"""SQLite storage: cached schemas, scrape jobs and their rows."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .config import db_path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schemas (
    key TEXT PRIMARY KEY,          -- host + page-type signature
    schema_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_ok_at REAL,
    fail_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    status TEXT NOT NULL,          -- queued | running | done | error
    method TEXT,                   -- structured | schema | schema-new
    options_json TEXT NOT NULL,
    log_json TEXT NOT NULL DEFAULT '[]',
    error TEXT,
    created_at REAL NOT NULL,
    finished_at REAL
);
CREATE TABLE IF NOT EXISTS items (
    job_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    row_json TEXT NOT NULL,
    PRIMARY KEY (job_id, idx)
);
"""


class Database:
    """Small thread-safe wrapper (one connection, guarded by a lock)."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = str(path or db_path())
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(SCHEMA_SQL)
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "usage_json" not in cols:
                self._conn.execute("ALTER TABLE jobs ADD COLUMN usage_json TEXT NOT NULL DEFAULT '{}'")
            self._conn.commit()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- schemas -------------------------------------------------------
    def get_schema(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT schema_json FROM schemas WHERE key = ?", (key,)
            ).fetchone()
        return json.loads(row["schema_json"]) if row else None

    def save_schema(self, key: str, schema: dict[str, Any]) -> None:
        now = time.time()
        with self._tx() as c:
            c.execute(
                "INSERT INTO schemas(key, schema_json, created_at, last_ok_at, fail_count) "
                "VALUES(?,?,?,?,0) ON CONFLICT(key) DO UPDATE SET "
                "schema_json=excluded.schema_json, created_at=excluded.created_at, "
                "last_ok_at=excluded.last_ok_at, fail_count=0",
                (key, json.dumps(schema, ensure_ascii=False), now, now),
            )

    def mark_schema_ok(self, key: str) -> None:
        with self._tx() as c:
            c.execute(
                "UPDATE schemas SET last_ok_at=?, fail_count=0 WHERE key=?", (time.time(), key)
            )

    def mark_schema_failed(self, key: str) -> None:
        with self._tx() as c:
            c.execute("UPDATE schemas SET fail_count=fail_count+1 WHERE key=?", (key,))

    def list_schemas(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, created_at, last_ok_at, fail_count FROM schemas ORDER BY key"
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_schema(self, key: str) -> bool:
        with self._tx() as c:
            cur = c.execute("DELETE FROM schemas WHERE key=?", (key,))
            return cur.rowcount > 0

    def clear_schemas(self) -> int:
        with self._tx() as c:
            cur = c.execute("DELETE FROM schemas")
            return cur.rowcount

    # ---- jobs ----------------------------------------------------------
    def create_job(self, url: str, options: dict[str, Any]) -> str:
        job_id = uuid.uuid4().hex[:12]
        with self._tx() as c:
            c.execute(
                "INSERT INTO jobs(id, url, status, options_json, created_at) VALUES(?,?,?,?,?)",
                (job_id, url, "queued", json.dumps(options), time.time()),
            )
        return job_id

    def update_job(self, job_id: str, **fields: Any) -> None:
        allowed = {"status", "method", "error", "finished_at", "usage_json"}
        sets = {k: v for k, v in fields.items() if k in allowed}
        if not sets:
            return
        cols = ", ".join(f"{k}=?" for k in sets)
        with self._tx() as c:
            c.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*sets.values(), job_id))

    def append_log(self, job_id: str, message: str) -> None:
        with self._tx() as c:
            row = c.execute("SELECT log_json FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                return
            log = json.loads(row["log_json"])
            log.append({"t": round(time.time(), 1), "msg": message})
            c.execute("UPDATE jobs SET log_json=? WHERE id=?", (json.dumps(log[-200:]), job_id))

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                return None
            count = self._conn.execute(
                "SELECT COUNT(*) AS n FROM items WHERE job_id=?", (job_id,)
            ).fetchone()["n"]
        job = dict(row)
        job["options"] = json.loads(job.pop("options_json"))
        job["log"] = json.loads(job.pop("log_json"))
        raw_usage = job.pop("usage_json", "{}")
        job["usage"] = json.loads(raw_usage) if raw_usage else {}
        job["item_count"] = count
        return job

    def list_jobs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT j.id, j.url, j.status, j.method, j.created_at, j.finished_at, j.usage_json, "
                "(SELECT COUNT(*) FROM items i WHERE i.job_id = j.id) AS item_count "
                "FROM jobs j ORDER BY j.created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            raw_usage = item.pop("usage_json", "{}")
            item["usage"] = json.loads(raw_usage) if raw_usage else {}
            out.append(item)
        return out

    def fail_stale_jobs(self) -> None:
        """Jobs left 'running' by a crashed process can never finish; mark them."""
        with self._tx() as c:
            c.execute(
                "UPDATE jobs SET status='error', error='Interrupted (app was closed)', "
                "finished_at=? WHERE status IN ('queued','running')",
                (time.time(),),
            )

    def cancel_queued_job(self, job_id: str) -> bool:
        """Atomically mark a queued job as cancelled so a just-finished job is never overwritten."""
        with self._tx() as c:
            cur = c.execute(
                "UPDATE jobs SET status='cancelled', error='Cancelled by user', finished_at=? "
                "WHERE id=? AND status='queued'",
                (time.time(), job_id),
            )
            return cur.rowcount > 0

    def delete_job(self, job_id: str) -> bool:
        """Delete a job and all of its collected items in one transaction."""
        with self._tx() as c:
            c.execute("DELETE FROM items WHERE job_id=?", (job_id,))
            cur = c.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            return cur.rowcount > 0

    def delete_finished_job(self, job_id: str) -> str:
        """Atomically delete a finished job; returns 'deleted', 'not_found', or 'active'."""
        with self._tx() as c:
            row = c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                return "not_found"
            if row["status"] in ("queued", "running"):
                return "active"
            c.execute("DELETE FROM items WHERE job_id=?", (job_id,))
            c.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            return "deleted"

    # ---- items ---------------------------------------------------------
    def add_items(self, job_id: str, rows: list[dict[str, Any]]) -> None:
        with self._tx() as c:
            start = c.execute(
                "SELECT COALESCE(MAX(idx), -1) + 1 AS n FROM items WHERE job_id=?", (job_id,)
            ).fetchone()["n"]
            c.executemany(
                "INSERT INTO items(job_id, idx, row_json) VALUES(?,?,?)",
                [(job_id, start + i, json.dumps(r, ensure_ascii=False)) for i, r in enumerate(rows)],
            )

    def clear_items(self, job_id: str) -> None:
        with self._tx() as c:
            c.execute("DELETE FROM items WHERE job_id=?", (job_id,))

    def get_items(self, job_id: str, limit: int | None = None) -> list[dict[str, Any]]:
        sql = "SELECT row_json FROM items WHERE job_id=? ORDER BY idx"
        args: tuple[Any, ...] = (job_id,)
        if limit:
            sql += " LIMIT ?"
            args = (job_id, limit)
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [json.loads(r["row_json"]) for r in rows]
