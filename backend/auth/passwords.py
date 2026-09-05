"""Passwords, sessions and rate limiting.

Threat model, stated plainly so the choices can be argued with:

1. *Someone steals the database file.* Passwords are bcrypt at cost 12, so they
   are not recoverable in bulk. Session tokens are stored as SHA-256 digests,
   so the thief cannot resume anyone's login.
2. *Someone guesses passwords over the network.* Attempts are rate limited per
   IP and per account, and an account locks temporarily after repeated
   failures. Login answers identically whether the email exists or not, so the
   endpoint cannot be used to enumerate customers.
3. *Someone steals a token from the browser.* Cookies are httpOnly, so script
   on the page cannot read them, SameSite=Lax so they are not sent from other
   sites, and Secure in production. State-changing requests additionally carry
   a CSRF token that must match the session.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

import bcrypt

from .db import connect, log_event, now

BCRYPT_ROUNDS = int(os.getenv("BCRYPT_ROUNDS", "12"))
SESSION_TTL_HOURS = int(os.getenv("SESSION_TTL_HOURS", "72"))
MIN_PASSWORD_LEN = 10
MAX_PASSWORD_LEN = 200          # bcrypt truncates past 72 bytes; reject long input outright
MAX_FAILED_ATTEMPTS = int(os.getenv("MAX_FAILED_ATTEMPTS", "6"))
LOCKOUT_MINUTES = int(os.getenv("LOCKOUT_MINUTES", "15"))

# Limits are environment-tunable because the right number depends on the
# deployment: a single restaurant behind one office IP needs different
# headroom from a public instance behind a shared NAT.
SIGNUP_LIMIT_PER_IP = int(os.getenv("SIGNUP_LIMIT_PER_IP", "5"))
SIGNUP_WINDOW_SECONDS = int(os.getenv("SIGNUP_WINDOW_SECONDS", "3600"))
LOGIN_LIMIT_PER_IP = int(os.getenv("LOGIN_LIMIT_PER_IP", "20"))
LOGIN_LIMIT_PER_ACCOUNT = int(os.getenv("LOGIN_LIMIT_PER_ACCOUNT", "10"))
LOGIN_WINDOW_SECONDS = int(os.getenv("LOGIN_WINDOW_SECONDS", "900"))

COOKIE_NAME = "rra_session"
CSRF_HEADER = "x-csrf-token"


# ---------------------------------------------------------------------------
# passwords
# ---------------------------------------------------------------------------
COMMON = {
    "password", "password1", "passw0rd", "12345678", "123456789", "1234567890",
    "qwertyuiop", "letmein123", "iloveyou1", "restaurant", "admin12345",
}


def password_problem(password: str, email: str = "") -> str | None:
    """Return a human reason the password is unusable, or None if it is fine."""
    if len(password) < MIN_PASSWORD_LEN:
        return f"Use at least {MIN_PASSWORD_LEN} characters."
    if len(password.encode()) > MAX_PASSWORD_LEN:
        return "That password is too long."
    if password.lower() in COMMON:
        return "That password is one of the most commonly used ones. Pick another."
    if email and email.split("@")[0].lower() in password.lower():
        return "Do not put your email address in your password."
    if len(set(password)) < 5:
        return "Use a few more different characters."
    return None


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode()[:72], bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode()


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode()[:72], stored_hash.encode())
    except (ValueError, TypeError):
        return False


# A real hash to compare against when the account does not exist, so a missing
# account costs the same time as a wrong password and cannot be detected by
# timing the response.
_DUMMY_HASH = bcrypt.hashpw(b"not-a-real-password", bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode()


def waste_time_like_a_real_check() -> None:
    bcrypt.checkpw(b"not-a-real-password", _DUMMY_HASH.encode())


# ---------------------------------------------------------------------------
# sessions
# ---------------------------------------------------------------------------
def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(user_id: str, *, ip: str | None, user_agent: str | None) -> tuple[str, str]:
    """Returns (session_token, csrf_token). Only the digest is persisted."""
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    expires = datetime.now(timezone.utc) + timedelta(hours=SESSION_TTL_HOURS)
    connect().execute(
        "INSERT INTO sessions (token_hash, user_id, csrf_token, created_at, expires_at,"
        " last_seen_at, user_agent, ip) VALUES (?,?,?,?,?,?,?,?)",
        (_digest(token), user_id, csrf, now(), expires.isoformat(timespec="seconds"),
         now(), (user_agent or "")[:300], ip),
    )
    return token, csrf


def load_session(token: str | None):
    if not token:
        return None
    row = connect().execute(
        "SELECT s.token_hash, s.user_id, s.csrf_token, s.expires_at,"
        "       u.email, u.restaurant_name"
        "  FROM sessions s JOIN users u ON u.id = s.user_id"
        " WHERE s.token_hash = ?",
        (_digest(token),),
    ).fetchone()
    if row is None:
        return None

    if datetime.fromisoformat(row["expires_at"]) <= datetime.now(timezone.utc):
        connect().execute("DELETE FROM sessions WHERE token_hash = ?", (row["token_hash"],))
        return None

    # Sliding window: an account in daily use is not logged out mid-week.
    connect().execute(
        "UPDATE sessions SET last_seen_at = ?, expires_at = ? WHERE token_hash = ?",
        (now(),
         (datetime.now(timezone.utc) + timedelta(hours=SESSION_TTL_HOURS)).isoformat(timespec="seconds"),
         row["token_hash"]),
    )
    return row


def revoke_session(token: str | None) -> None:
    if token:
        connect().execute("DELETE FROM sessions WHERE token_hash = ?", (_digest(token),))


def revoke_all_for_user(user_id: str) -> int:
    cur = connect().execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    return cur.rowcount


def csrf_ok(session_row, supplied: str | None) -> bool:
    return bool(supplied) and hmac.compare_digest(session_row["csrf_token"], supplied)


def purge_expired() -> int:
    cur = connect().execute("DELETE FROM sessions WHERE expires_at <= ?", (now(),))
    return cur.rowcount


# ---------------------------------------------------------------------------
# account lockout
# ---------------------------------------------------------------------------
def note_failure(user_row) -> None:
    attempts = (user_row["failed_attempts"] or 0) + 1
    locked_until = None
    if attempts >= MAX_FAILED_ATTEMPTS:
        locked_until = (datetime.now(timezone.utc)
                        + timedelta(minutes=LOCKOUT_MINUTES)).isoformat(timespec="seconds")
        attempts = 0
        log_event("account_locked", email=user_row["email"], user_id=user_row["id"],
                  detail=f"{LOCKOUT_MINUTES} minutes")
    connect().execute(
        "UPDATE users SET failed_attempts = ?, locked_until = ? WHERE id = ?",
        (attempts, locked_until, user_row["id"]),
    )


def clear_failures(user_id: str) -> None:
    connect().execute(
        "UPDATE users SET failed_attempts = 0, locked_until = NULL, last_login_at = ?"
        " WHERE id = ?", (now(), user_id))


def lock_remaining_seconds(user_row) -> int:
    if not user_row["locked_until"]:
        return 0
    delta = datetime.fromisoformat(user_row["locked_until"]) - datetime.now(timezone.utc)
    return max(int(delta.total_seconds()), 0)


# ---------------------------------------------------------------------------
# rate limiting
# ---------------------------------------------------------------------------
class SlidingWindow:
    """In-process limiter. Adequate for a single instance; behind more than one
    process this belongs in Redis, and the interface would not change."""

    def __init__(self):
        self._hits: dict[str, deque] = defaultdict(deque)

    def check(self, key: str, limit: int, per_seconds: int) -> tuple[bool, int]:
        q = self._hits[key]
        cutoff = time.monotonic() - per_seconds
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= limit:
            return False, int(q[0] + per_seconds - time.monotonic()) + 1
        q.append(time.monotonic())
        if len(self._hits) > 10_000:          # crude ceiling, prevents unbounded growth
            for k in list(self._hits)[:2_000]:
                if not self._hits[k]:
                    del self._hits[k]
        return True, 0

    def reset(self, prefix: str = "") -> None:
        for k in [k for k in self._hits if k.startswith(prefix)]:
            del self._hits[k]


limiter = SlidingWindow()


def new_id() -> str:
    return uuid.uuid4().hex
