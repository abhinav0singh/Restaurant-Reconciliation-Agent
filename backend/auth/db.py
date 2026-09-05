"""SQLite storage for accounts, sessions and saved runs.

SQLite rather than Postgres: one restaurant closes one night at a time, so the
write pattern is a handful of rows a day per account. SQLite handles that with
no server to run, no connection pool to tune, and a database that is a single
file the owner could back up to a pen drive. The schema below is ordinary SQL
and moves to Postgres unchanged if that ever stops being true.

Two decisions worth reading twice:

* Session tokens are stored **hashed**. If this file leaked, an attacker would
  hold a list of useless digests rather than a set of live logins.
* Runs are keyed by user_id and every read is filtered by it. Isolation is
  enforced in the query, not in the handler, so forgetting a check in one
  route cannot expose another restaurant's books.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(os.getenv("DB_PATH", Path(__file__).resolve().parent.parent / "data" / "app.db"))

_local = threading.local()

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id               TEXT PRIMARY KEY,
    email            TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash    TEXT NOT NULL,
    restaurant_name  TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL,
    last_login_at    TEXT,
    failed_attempts  INTEGER NOT NULL DEFAULT 0,
    locked_until     TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash   TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf_token   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    user_agent   TEXT,
    ip           TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS runs (
    run_id        TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at    TEXT NOT NULL,
    label         TEXT NOT NULL DEFAULT '',
    match_rate    REAL,
    amount_at_risk REAL,
    exception_count INTEGER,
    payload       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_user ON runs(user_id, created_at DESC);

-- Append-only. Every authentication decision leaves a trace, successful or not.
CREATE TABLE IF NOT EXISTS auth_events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      TEXT NOT NULL,
    email   TEXT,
    user_id TEXT,
    event   TEXT NOT NULL,
    ip      TEXT,
    detail  TEXT
);
CREATE INDEX IF NOT EXISTS idx_auth_events_at ON auth_events(at DESC);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    """One connection per thread; SQLite connections are not thread-safe."""
    conn = getattr(_local, "conn", None)
    if conn is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        _local.conn = conn
    return conn


def init_db() -> None:
    conn = connect()
    conn.executescript(SCHEMA)


def log_event(event: str, *, email: str | None = None, user_id: str | None = None,
              ip: str | None = None, detail: str | None = None) -> None:
    connect().execute(
        "INSERT INTO auth_events (at, email, user_id, event, ip, detail) VALUES (?,?,?,?,?,?)",
        (now(), email, user_id, event, ip, detail),
    )
