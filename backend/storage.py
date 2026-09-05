"""Saved runs, scoped to the account that created them.

Every function here takes a user_id and every query filters on it. Isolation
lives in the SQL, not in the route handler, so a forgotten check upstream
cannot leak one restaurant's books to another.
"""

from __future__ import annotations

import json

from auth.db import connect, now

MAX_RUNS_PER_USER = 60


def save_run(user_id: str, result: dict, label: str = "") -> None:
    public = {k: v for k, v in result.items() if not k.startswith("_")}
    m = result["metrics"]
    connect().execute(
        "INSERT INTO runs (run_id, user_id, created_at, label, match_rate,"
        " amount_at_risk, exception_count, payload) VALUES (?,?,?,?,?,?,?,?)",
        (result["run_id"], user_id, now(), label[:120], m["match_rate"],
         m["amount_at_risk"], m["exception_count"], json.dumps(public, default=str)),
    )
    # Keep history bounded without silently losing the newest work.
    connect().execute(
        "DELETE FROM runs WHERE user_id = ? AND run_id NOT IN ("
        "  SELECT run_id FROM runs WHERE user_id = ? ORDER BY created_at DESC LIMIT ?)",
        (user_id, user_id, MAX_RUNS_PER_USER),
    )


def get_run(user_id: str, run_id: str) -> dict | None:
    row = connect().execute(
        "SELECT payload FROM runs WHERE run_id = ? AND user_id = ?", (run_id, user_id)
    ).fetchone()
    return json.loads(row["payload"]) if row else None


def list_runs(user_id: str, limit: int = 30) -> list[dict]:
    rows = connect().execute(
        "SELECT run_id, created_at, label, match_rate, amount_at_risk, exception_count"
        "  FROM runs WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
        (user_id, min(max(limit, 1), 100)),
    ).fetchall()
    return [dict(r) for r in rows]


def delete_run(user_id: str, run_id: str) -> bool:
    cur = connect().execute(
        "DELETE FROM runs WHERE run_id = ? AND user_id = ?", (run_id, user_id))
    return cur.rowcount > 0
