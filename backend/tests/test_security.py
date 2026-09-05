"""Security tests.

These are the claims the README makes about authentication, written as
assertions so they can be re-checked rather than trusted. Run with:

    cd backend && python -m tests.test_security
"""

from __future__ import annotations

import os
import sys
import tempfile
import uuid
from pathlib import Path

# A throwaway database, and a cheap bcrypt cost so the suite runs in seconds.
_TMP = Path(tempfile.mkdtemp()) / "test.db"
os.environ["DB_PATH"] = str(_TMP)
os.environ["BCRYPT_ROUNDS"] = "4"
# The suite creates many accounts from one address, so signup headroom is
# raised. Login limits stay at their defaults, because the suite asserts that
# rate limiting actually fires.
os.environ["SIGNUP_LIMIT_PER_IP"] = "200"
os.environ.setdefault("ALLOWED_ORIGINS", "http://localhost:3000")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from auth.db import connect  # noqa: E402
from auth.passwords import COOKIE_NAME  # noqa: E402

PASSES: list[str] = []
FAILS: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASSES if condition else FAILS).append(name if condition else f"{name} — {detail}")
    print(("  PASS  " if condition else "  FAIL  ") + name + ("" if condition else f"  ({detail})"))


def new_email() -> str:
    return f"owner-{uuid.uuid4().hex[:10]}@example.com"


GOOD_PASSWORD = "kitchen-close-2026"
ORDERS = Path(__file__).resolve().parent.parent / "data" / "dev" / "orders.csv"
SETTLEMENTS = Path(__file__).resolve().parent.parent / "data" / "dev" / "settlements.csv"


def signup(client: TestClient, email: str, password: str = GOOD_PASSWORD):
    return client.post("/api/auth/signup",
                       json={"email": email, "password": password, "restaurant_name": "Test Kitchen"})


def main_suite() -> int:
    with TestClient(main.app) as anon:

        print("\n-- password policy --")
        for bad, why in [("short1", "too short"), ("password", "common"),
                         ("aaaaaaaaaaaa", "too few distinct characters")]:
            r = signup(anon, new_email(), bad)
            check(f"rejects weak password ({why})", r.status_code == 422, r.text[:90])

        email = new_email()
        r = signup(anon, email, f"{email.split('@')[0]}-9999")
        check("rejects password containing the email", r.status_code == 422, r.text[:90])

        print("\n-- signup and session --")
        alice_email = new_email()
        with TestClient(main.app) as alice:
            r = signup(alice, alice_email)
            check("signup succeeds", r.status_code == 201, r.text[:120])
            alice_csrf = r.json().get("csrf_token", "")
            check("signup returns a csrf token", bool(alice_csrf))
            check("session cookie is set", COOKIE_NAME in alice.cookies)

            raw = r.headers.get("set-cookie", "")
            check("cookie is httponly", "httponly" in raw.lower(), raw[:90])
            check("cookie is samesite", "samesite" in raw.lower(), raw[:90])

            stored = connect().execute("SELECT token_hash FROM sessions").fetchall()
            live = alice.cookies.get(COOKIE_NAME)
            check("session token stored hashed, not raw",
                  all(row["token_hash"] != live for row in stored))

            pw = connect().execute("SELECT password_hash FROM users WHERE email = ?",
                                   (alice_email,)).fetchone()["password_hash"]
            check("password stored as bcrypt hash",
                  pw.startswith("$2") and GOOD_PASSWORD not in pw, pw[:20])

            print("\n-- account enumeration --")
            dup = signup(alice, alice_email)
            check("duplicate signup does not confirm the address exists",
                  dup.status_code == 409 and "already" not in dup.text.lower(), dup.text[:90])

            unknown = anon.post("/api/auth/login",
                                json={"email": new_email(), "password": GOOD_PASSWORD})
            wrong = anon.post("/api/auth/login",
                              json={"email": alice_email, "password": "definitely-wrong-pass"})
            check("unknown email and wrong password give identical replies",
                  unknown.status_code == wrong.status_code
                  and unknown.json().get("detail") == wrong.json().get("detail"),
                  f"{unknown.status_code}/{wrong.status_code}")

            print("\n-- authorisation --")
            r = anon.get("/api/runs")
            check("run list requires a session", r.status_code == 401, str(r.status_code))
            r = anon.post("/api/reconcile", files={
                "orders": ("o.csv", ORDERS.read_bytes()),
                "settlements": ("s.csv", SETTLEMENTS.read_bytes())})
            check("reconcile requires a session", r.status_code == 401, str(r.status_code))

            print("\n-- csrf --")
            r = alice.post("/api/reconcile", files={
                "orders": ("o.csv", ORDERS.read_bytes()),
                "settlements": ("s.csv", SETTLEMENTS.read_bytes())})
            check("state-changing request without csrf token is refused",
                  r.status_code == 403, str(r.status_code))

            r = alice.post("/api/reconcile",
                           headers={"x-csrf-token": "not-the-right-token"},
                           files={"orders": ("o.csv", ORDERS.read_bytes()),
                                  "settlements": ("s.csv", SETTLEMENTS.read_bytes())})
            check("wrong csrf token is refused", r.status_code == 403, str(r.status_code))

            print("\n-- a real run --")
            r = alice.post("/api/reconcile",
                           headers={"x-csrf-token": alice_csrf},
                           files={"orders": ("o.csv", ORDERS.read_bytes()),
                                  "settlements": ("s.csv", SETTLEMENTS.read_bytes())})
            check("reconcile succeeds with a valid session and csrf", r.status_code == 200,
                  r.text[:120])
            alice_run = r.json()["run_id"] if r.status_code == 200 else ""
            check("run is persisted to the account",
                  alice.get("/api/runs").json()["runs"][0]["run_id"] == alice_run)

            print("\n-- tenant isolation --")
            with TestClient(main.app) as mallory:
                m = signup(mallory, new_email())
                m_csrf = m.json()["csrf_token"]

                r = mallory.get(f"/api/runs/{alice_run}")
                check("another account cannot read the run", r.status_code == 404,
                      str(r.status_code))
                r = mallory.get(f"/api/runs/{alice_run}/exceptions")
                check("another account cannot read its exceptions", r.status_code == 404,
                      str(r.status_code))
                r = mallory.get(f"/api/runs/{alice_run}/audit/ORD-20260821-0350")
                check("another account cannot read its audit trail", r.status_code == 404,
                      str(r.status_code))
                r = mallory.delete(f"/api/runs/{alice_run}",
                                   headers={"x-csrf-token": m_csrf})
                check("another account cannot delete it", r.status_code == 404,
                      str(r.status_code))
                check("run still belongs to its owner",
                      alice.get(f"/api/runs/{alice_run}").status_code == 200)
                check("other account's run list is empty",
                      mallory.get("/api/runs").json()["runs"] == [])

            print("\n-- logout and revocation --")
            stolen = alice.cookies.get(COOKIE_NAME)
            alice.post("/api/auth/logout")
            with TestClient(main.app) as replay:
                replay.cookies.set(COOKIE_NAME, stolen)
                check("token stops working after logout",
                      replay.get("/api/runs").status_code == 401)

        print("\n-- lockout --")
        lock_email = new_email()
        with TestClient(main.app) as bob:
            signup(bob, lock_email)
        codes = [anon.post("/api/auth/login",
                           json={"email": lock_email, "password": "wrong-password-here"}).status_code
                 for _ in range(8)]
        check("account locks after repeated failures", 423 in codes, str(codes))
        r = anon.post("/api/auth/login", json={"email": lock_email, "password": GOOD_PASSWORD})
        check("correct password is refused while locked", r.status_code == 423, str(r.status_code))

        print("\n-- rate limiting --")
        codes = [anon.post("/api/auth/login",
                           json={"email": new_email(), "password": "some-wrong-password"}).status_code
                 for _ in range(30)]
        check("login is rate limited", 429 in codes, f"last={codes[-1]}")

        print("\n-- password change revokes sessions --")
        # The rate-limit test above deliberately exhausted this IP's login
        # budget. Clear it so the next section tests what it means to test.
        from auth.passwords import limiter as _limiter
        _limiter.reset("login-ip:")
        carol_email = new_email()
        with TestClient(main.app) as carol, TestClient(main.app) as carol_phone:
            r = signup(carol, carol_email)
            c_csrf = r.json()["csrf_token"]
            r2 = carol_phone.post("/api/auth/login",
                                  json={"email": carol_email, "password": GOOD_PASSWORD})
            check("second device can sign in", r2.status_code == 200, r2.text[:90])

            r = carol.post("/api/auth/password",
                           headers={"x-csrf-token": c_csrf},
                           json={"current_password": GOOD_PASSWORD,
                                 "new_password": "brand-new-secret-42"})
            check("password change succeeds", r.status_code == 200, r.text[:90])
            check("other device is signed out",
                  carol_phone.get("/api/runs").status_code == 401)

            r = carol.post("/api/auth/password",
                           headers={"x-csrf-token": c_csrf},
                           json={"current_password": "not-it", "new_password": "another-secret-42"})
            check("password change needs the current password", r.status_code in (401, 403),
                  str(r.status_code))

        print("\n-- security headers --")
        h = anon.get("/api/health").headers
        for header, expected in [("x-content-type-options", "nosniff"),
                                 ("x-frame-options", "DENY"),
                                 ("referrer-policy", "no-referrer"),
                                 ("cache-control", "no-store")]:
            check(f"sends {header}", h.get(header, "").lower() == expected.lower(),
                  h.get(header, "missing"))

        print("\n-- public sample stays public --")
        check("sample night needs no account", anon.get("/api/sample").status_code == 200)

    print(f"\n{len(PASSES)} passed, {len(FAILS)} failed")
    for f in FAILS:
        print("  FAILED:", f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main_suite())
