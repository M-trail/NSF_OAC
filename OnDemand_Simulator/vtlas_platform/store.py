"""SQLite store shared by the web server and the render worker.

Tables
------
videos  one row per finished simulation, keyed by the parameter cache key
jobs    render requests; state is queued -> running -> done | failed
meta    worker heartbeat and simulator status
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    key         TEXT PRIMARY KEY,
    params      TEXT NOT NULL,
    file        TEXT NOT NULL,
    source      TEXT NOT NULL,          -- 'library' | 'on_demand'
    simulated_at REAL NOT NULL,         -- when the simulation itself ran
    duration_s  REAL NOT NULL,
    render_s    REAL,                   -- wall time of the on-demand render
    metrics     TEXT,
    origin      TEXT                    -- library: original file path
);
CREATE TABLE IF NOT EXISTS jobs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    key         TEXT NOT NULL,
    params      TEXT NOT NULL,
    state       TEXT NOT NULL,
    phase       TEXT,
    progress    REAL DEFAULT 0,
    created_at  REAL NOT NULL,
    started_at  REAL,
    finished_at REAL,
    attempts    INTEGER DEFAULT 0,
    error       TEXT,
    client      TEXT
);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, id);
CREATE INDEX IF NOT EXISTS jobs_key ON jobs(key, state);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
"""

ACTIVE = ("queued", "running")


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    config.ensure_dirs()
    conn = sqlite3.connect(str(config.DB_PATH), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        yield conn
    finally:
        conn.close()


def init() -> None:
    with connect() as c:
        c.executescript(SCHEMA)


def _video(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    d = dict(row)
    d["params"] = json.loads(d["params"])
    d["metrics"] = json.loads(d["metrics"]) if d["metrics"] else None
    return d


def _job(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    d = dict(row)
    d["params"] = json.loads(d["params"])
    return d


# ---------------------------------------------------------------- videos
def get_video(key: str) -> Optional[Dict[str, Any]]:
    with connect() as c:
        return _video(c.execute("SELECT * FROM videos WHERE key=?", (key,)).fetchone())


def add_video(key: str, params: Dict[str, Any], file: str, source: str,
              simulated_at: float, duration_s: float,
              render_s: Optional[float] = None,
              metrics: Optional[Dict[str, Any]] = None,
              origin: Optional[str] = None) -> None:
    with connect() as c:
        c.execute(
            "INSERT OR REPLACE INTO videos VALUES (?,?,?,?,?,?,?,?,?)",
            (key, json.dumps(params, sort_keys=True), file, source, simulated_at,
             duration_s, render_s, json.dumps(metrics) if metrics else None, origin),
        )


def count_videos() -> Dict[str, int]:
    with connect() as c:
        rows = c.execute("SELECT source, COUNT(*) n FROM videos GROUP BY source").fetchall()
    return {r["source"]: r["n"] for r in rows}


# ------------------------------------------------------------------ jobs
def active_job_for_key(key: str) -> Optional[Dict[str, Any]]:
    with connect() as c:
        return _job(c.execute(
            "SELECT * FROM jobs WHERE key=? AND state IN ('queued','running') "
            "ORDER BY id LIMIT 1", (key,)).fetchone())


def get_job(job_id: int) -> Optional[Dict[str, Any]]:
    with connect() as c:
        return _job(c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())


def enqueue(key: str, params: Dict[str, Any], client: str) -> Dict[str, Any]:
    """Insert a job unless one for the same key is already active.

    Done inside one IMMEDIATE transaction so two identical requests arriving
    together cannot both create a job.
    """
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            row = c.execute(
                "SELECT * FROM jobs WHERE key=? AND state IN ('queued','running') "
                "ORDER BY id LIMIT 1", (key,)).fetchone()
            if row is None:
                cur = c.execute(
                    "INSERT INTO jobs (key, params, state, phase, created_at, client) "
                    "VALUES (?,?,?,?,?,?)",
                    (key, json.dumps(params, sort_keys=True), "queued", "queued",
                     time.time(), client))
                row = c.execute("SELECT * FROM jobs WHERE id=?", (cur.lastrowid,)).fetchone()
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
    return _job(row)


def active_counts(client: str) -> Dict[str, int]:
    with connect() as c:
        total = c.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0]
        mine = c.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('queued','running') "
                         "AND client=?", (client,)).fetchone()[0]
    return {"total": total, "client": mine}


def queue_position(job_id: int) -> int:
    """1 = next to run. 0 if the job is not queued."""
    with connect() as c:
        row = c.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None or row["state"] != "queued":
            return 0
        ahead = c.execute("SELECT COUNT(*) FROM jobs WHERE state='queued' AND id<?",
                          (job_id,)).fetchone()[0]
    return ahead + 1


def running_job() -> Optional[Dict[str, Any]]:
    with connect() as c:
        return _job(c.execute("SELECT * FROM jobs WHERE state='running' ORDER BY id LIMIT 1").fetchone())


def claim_next() -> Optional[Dict[str, Any]]:
    with connect() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            row = c.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY id LIMIT 1").fetchone()
            if row is not None:
                c.execute("UPDATE jobs SET state='running', phase='starting', progress=0, "
                          "started_at=?, attempts=attempts+1 WHERE id=?",
                          (time.time(), row["id"]))
                row = c.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
    return _job(row)


def update_progress(job_id: int, phase: str, progress: float) -> None:
    with connect() as c:
        c.execute("UPDATE jobs SET phase=?, progress=? WHERE id=? AND state='running'",
                  (phase, max(0.0, min(1.0, progress)), job_id))


def finish_job(job_id: int, ok: bool, error: Optional[str] = None) -> None:
    with connect() as c:
        c.execute("UPDATE jobs SET state=?, phase=?, progress=?, finished_at=?, error=? WHERE id=?",
                  ("done" if ok else "failed", "done" if ok else "failed",
                   1.0 if ok else 0.0, time.time(), error, job_id))


def requeue(job_id: int, error: Optional[str] = None) -> None:
    with connect() as c:
        c.execute("UPDATE jobs SET state='queued', phase='queued', progress=0, "
                  "started_at=NULL, error=? WHERE id=?", (error, job_id))


def requeue_orphans() -> int:
    """Jobs left 'running' by a worker that died go back to the queue."""
    with connect() as c:
        return c.execute("UPDATE jobs SET state='queued', phase='queued', progress=0, "
                         "started_at=NULL WHERE state='running'").rowcount


def recent_render_seconds(limit: int = 10) -> List[float]:
    with connect() as c:
        rows = c.execute("SELECT finished_at - started_at s FROM jobs WHERE state='done' "
                         "AND started_at IS NOT NULL ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [r["s"] for r in rows if r["s"] and r["s"] > 0]


# ------------------------------------------------------------------ meta
def set_meta(**kv: Any) -> None:
    with connect() as c:
        for k, v in kv.items():
            c.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, json.dumps(v)))


def get_meta() -> Dict[str, Any]:
    with connect() as c:
        return {r["k"]: json.loads(r["v"]) for r in c.execute("SELECT * FROM meta")}
