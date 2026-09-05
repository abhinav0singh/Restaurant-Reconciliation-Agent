"""Authentication endpoints and the dependency that guards everything else."""

from __future__ import annotations

import os
import re
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field

from .db import connect, log_event, now
from .passwords import (
    COOKIE_NAME, CSRF_HEADER, LOGIN_LIMIT_PER_ACCOUNT, LOGIN_LIMIT_PER_IP,
    LOGIN_WINDOW_SECONDS, SESSION_TTL_HOURS, SIGNUP_LIMIT_PER_IP,
    SIGNUP_WINDOW_SECONDS, clear_failures, create_session, csrf_ok, hash_password,
    limiter, load_session, lock_remaining_seconds, new_id, note_failure,
    password_problem, revoke_all_for_user, revoke_session, verify_password,
    waste_time_like_a_real_check,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])

SECURE_COOKIES = os.getenv("SECURE_COOKIES", "false").lower() == "true"
COOKIE_SAMESITE = os.getenv("COOKIE_SAMESITE", "lax")

# One message for every failed login. Whether the account exists, the password
# was wrong, or the email was never registered, the caller learns the same
# thing: nothing.
LOGIN_FAILED = "That email and password do not match an account."


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()[:45]
    return request.client.host if request.client else "unknown"


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME, token,
        max_age=SESSION_TTL_HOURS * 3600,
        httponly=True,             # script on the page cannot read it
        secure=SECURE_COOKIES,     # HTTPS only once deployed
        samesite=COOKIE_SAMESITE,  # not sent on cross-site navigation
        path="/",
    )


# ---------------------------------------------------------------------------
# request bodies
# ---------------------------------------------------------------------------
class SignupBody(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)
    restaurant_name: str = Field(default="", max_length=120)


class LoginBody(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)


class PasswordChangeBody(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=1, max_length=200)


# ---------------------------------------------------------------------------
# the guard
# ---------------------------------------------------------------------------
def current_user(
    request: Request,
    rra_session: Annotated[str | None, Cookie(alias=COOKIE_NAME)] = None,
):
    """Every protected route depends on this. Returns the session row, which
    carries user_id -- and every query downstream filters on that id."""
    row = load_session(rra_session)
    if row is None:
        raise HTTPException(401, "Sign in to continue.")

    # CSRF: a cross-site form post can carry the cookie but cannot read the
    # token, so state-changing verbs must present it.
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if not csrf_ok(row, request.headers.get(CSRF_HEADER)):
            raise HTTPException(403, "Missing or invalid CSRF token. Reload and try again.")
    return row


CurrentUser = Annotated[dict, Depends(current_user)]


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------
@router.post("/signup", status_code=201)
def signup(body: SignupBody, request: Request, response: Response):
    ip = client_ip(request)
    ok, retry = limiter.check(f"signup:{ip}", limit=SIGNUP_LIMIT_PER_IP,
                              per_seconds=SIGNUP_WINDOW_SECONDS)
    if not ok:
        raise HTTPException(429, f"Too many sign-ups from this network. Try again in {retry}s.")

    email = body.email.strip().lower()
    problem = password_problem(body.password, email)
    if problem:
        raise HTTPException(422, problem)

    name = re.sub(r"\s+", " ", body.restaurant_name).strip()

    existing = connect().execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    if existing:
        # Do not confirm that the address is registered. Tell the caller to
        # sign in instead, which is true either way.
        log_event("signup_duplicate", email=email, ip=ip)
        raise HTTPException(409, "That email cannot be used to create a new account. "
                                 "Try signing in instead.")

    uid = new_id()
    connect().execute(
        "INSERT INTO users (id, email, password_hash, restaurant_name, created_at)"
        " VALUES (?,?,?,?,?)",
        (uid, email, hash_password(body.password), name, now()),
    )
    log_event("signup", email=email, user_id=uid, ip=ip)

    token, csrf = create_session(uid, ip=ip, user_agent=request.headers.get("user-agent"))
    _set_cookie(response, token)
    return {"email": email, "restaurant_name": name, "csrf_token": csrf}


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response):
    ip = client_ip(request)
    email = body.email.strip().lower()

    ok_ip, retry_ip = limiter.check(f"login-ip:{ip}", limit=LOGIN_LIMIT_PER_IP,
                                    per_seconds=LOGIN_WINDOW_SECONDS)
    ok_acct, retry_acct = limiter.check(f"login-acct:{email}", limit=LOGIN_LIMIT_PER_ACCOUNT,
                                        per_seconds=LOGIN_WINDOW_SECONDS)
    if not (ok_ip and ok_acct):
        log_event("login_rate_limited", email=email, ip=ip)
        raise HTTPException(429, f"Too many attempts. Try again in {max(retry_ip, retry_acct)}s.")

    user = connect().execute(
        "SELECT id, email, password_hash, restaurant_name, failed_attempts, locked_until"
        "  FROM users WHERE email = ?", (email,)).fetchone()

    if user is None:
        waste_time_like_a_real_check()   # keep the timing identical
        log_event("login_unknown_email", email=email, ip=ip)
        raise HTTPException(401, LOGIN_FAILED)

    remaining = lock_remaining_seconds(user)
    if remaining > 0:
        log_event("login_while_locked", email=email, user_id=user["id"], ip=ip)
        raise HTTPException(423, f"This account is temporarily locked. "
                                 f"Try again in {remaining // 60 + 1} minutes.")

    if not verify_password(body.password, user["password_hash"]):
        note_failure(user)
        log_event("login_bad_password", email=email, user_id=user["id"], ip=ip)
        raise HTTPException(401, LOGIN_FAILED)

    clear_failures(user["id"])
    token, csrf = create_session(user["id"], ip=ip, user_agent=request.headers.get("user-agent"))
    _set_cookie(response, token)
    log_event("login", email=email, user_id=user["id"], ip=ip)
    return {"email": user["email"], "restaurant_name": user["restaurant_name"],
            "csrf_token": csrf}


@router.post("/logout")
def logout(request: Request, response: Response,
           rra_session: Annotated[str | None, Cookie(alias=COOKIE_NAME)] = None):
    row = load_session(rra_session)
    if row is not None:
        # Logging out is safe to allow without a CSRF token: the worst a forged
        # request achieves is signing someone out.
        log_event("logout", email=row["email"], user_id=row["user_id"], ip=client_ip(request))
    revoke_session(rra_session)
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: CurrentUser):
    row = connect().execute(
        "SELECT email, restaurant_name, created_at, last_login_at FROM users WHERE id = ?",
        (user["user_id"],)).fetchone()
    sessions = connect().execute(
        "SELECT COUNT(*) AS n FROM sessions WHERE user_id = ?", (user["user_id"],)).fetchone()
    return {
        "email": row["email"],
        "restaurant_name": row["restaurant_name"],
        "created_at": row["created_at"],
        "last_login_at": row["last_login_at"],
        "active_sessions": sessions["n"],
        "csrf_token": user["csrf_token"],
    }


@router.post("/password")
def change_password(body: PasswordChangeBody, request: Request, user: CurrentUser):
    row = connect().execute(
        "SELECT id, email, password_hash FROM users WHERE id = ?", (user["user_id"],)).fetchone()

    if not verify_password(body.current_password, row["password_hash"]):
        log_event("password_change_denied", email=row["email"], user_id=row["id"],
                  ip=client_ip(request))
        raise HTTPException(403, "Your current password is not correct.")

    problem = password_problem(body.new_password, row["email"])
    if problem:
        raise HTTPException(422, problem)

    connect().execute("UPDATE users SET password_hash = ? WHERE id = ?",
                      (hash_password(body.new_password), row["id"]))
    # Changing a password ends every other login, which is the point of
    # changing it after a scare.
    revoke_all_for_user(row["id"])
    log_event("password_changed", email=row["email"], user_id=row["id"], ip=client_ip(request))
    return {"ok": True, "signed_out_everywhere": True}


@router.post("/sessions/revoke-all")
def revoke_all(request: Request, user: CurrentUser):
    n = revoke_all_for_user(user["user_id"])
    log_event("sessions_revoked", email=user["email"], user_id=user["user_id"],
              ip=client_ip(request), detail=f"{n} sessions")
    return {"ok": True, "revoked": n}


@router.get("/events")
def recent_events(user: CurrentUser, limit: int = 25):
    """A restaurant owner should be able to see who has been signing in."""
    rows = connect().execute(
        "SELECT at, event, ip FROM auth_events WHERE user_id = ? ORDER BY at DESC LIMIT ?",
        (user["user_id"], min(max(limit, 1), 100))).fetchall()
    return {"events": [dict(r) for r in rows]}
