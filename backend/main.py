"""HTTP surface for the reconciliation agent.

Every route that touches a restaurant's books requires a session, and every
query is filtered by the account that owns the data. The only unauthenticated
routes are the health check and the public sample night, which contains no
real data by construction.
"""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

import storage
from auth.db import init_db
from auth.passwords import purge_expired
from auth.routes import CurrentUser, router as auth_router
from pipeline.orchestrator import reconcile

MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", 8 * 1024 * 1024))
IS_PROD = os.getenv("ENV", "development").lower() == "production"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    purge_expired()
    yield


app = FastAPI(
    title="Restaurant Settlement Reconciliation Agent",
    description="Reconciles a billing/KOT order export against a gateway settlement "
                "export, and reports what did not add up.",
    version="2.0.0",
    lifespan=lifespan,
    # An interactive docs page that lets anyone poke authenticated routes is a
    # liability once real books sit behind them.
    docs_url=None if IS_PROD else "/docs",
    redoc_url=None,
)

# Credentials ride on a cookie, so the origin list must be explicit. A wildcard
# origin cannot be combined with credentials, and should not be.
ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:3000").split(",")
           if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["content-type", "x-csrf-token"],
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    response.headers["Cache-Control"] = "no-store"
    if IS_PROD:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


app.include_router(auth_router)


# ---------------------------------------------------------------------------
def _public(result: dict) -> dict:
    return {k: v for k, v in result.items() if not k.startswith("_")}


def _load_or_404(user, run_id: str) -> dict:
    run = storage.get_run(user["user_id"], run_id)
    if run is None:
        # 404 rather than 403: someone probing for another restaurant's run id
        # should not learn that it exists.
        raise HTTPException(404, f"No run named {run_id}.")
    return run


@app.get("/api/health")
def health():
    return {"status": "ok", "env": "production" if IS_PROD else "development",
            "ambiguity_resolver": "llm" if os.getenv("GEMINI_API_KEY") else "heuristic"}


@app.post("/api/reconcile")
async def run_reconcile(
    user: CurrentUser,
    orders: UploadFile = File(..., description="Billing/KOT order export (CSV)"),
    settlements: UploadFile = File(..., description="Gateway or bank settlement export (CSV)"),
    label: str = "",
):
    o_raw = await orders.read()
    s_raw = await settlements.read()

    for name, raw in (("orders", o_raw), ("settlements", s_raw)):
        if not raw:
            raise HTTPException(400, f"The {name} file is empty.")
        if len(raw) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"The {name} file is larger than "
                                     f"{MAX_UPLOAD_BYTES // (1024 * 1024)} MB. "
                                     f"Split it by business date and try again.")

    try:
        result = reconcile(o_raw, s_raw)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e

    storage.save_run(user["user_id"], result, label=label)
    return _public(result)


@app.get("/api/runs")
def list_runs(user: CurrentUser, limit: int = 30):
    return {"runs": storage.list_runs(user["user_id"], limit)}


@app.get("/api/runs/{run_id}")
def get_run(user: CurrentUser, run_id: str):
    r = _load_or_404(user, run_id)
    return {"run_id": run_id, "metrics": r["metrics"], "summary": r["summary"],
            "clean_count": r["clean_count"], "rejected_rows": r["rejected_rows"]}


@app.get("/api/runs/{run_id}/full")
def get_run_full(user: CurrentUser, run_id: str):
    return _load_or_404(user, run_id)


@app.get("/api/runs/{run_id}/exceptions")
def get_exceptions(user: CurrentUser, run_id: str, category: str | None = None):
    ex = _load_or_404(user, run_id)["exceptions"]
    if category:
        ex = [e for e in ex if e["category"] == category.upper()]
    return {"run_id": run_id, "count": len(ex), "exceptions": ex}


@app.get("/api/runs/{run_id}/matches")
def get_matches(user: CurrentUser, run_id: str, tier: int | None = None):
    m = _load_or_404(user, run_id)["matches"]
    if tier is not None:
        m = [x for x in m if x["tier"] == tier]
    return {"run_id": run_id, "count": len(m), "matches": m}


@app.get("/api/runs/{run_id}/audit/{order_id}")
def get_audit(user: CurrentUser, run_id: str, order_id: str):
    trail = _load_or_404(user, run_id)["audit"].get(order_id)
    if not trail:
        raise HTTPException(404, f"No decisions recorded for {order_id}.")
    return {"run_id": run_id, "order_id": order_id, "trail": trail}


@app.delete("/api/runs/{run_id}")
def remove_run(user: CurrentUser, run_id: str):
    if not storage.delete_run(user["user_id"], run_id):
        raise HTTPException(404, f"No run named {run_id}.")
    return {"ok": True}


# ---------------------------------------------------------------------------
class Question(BaseModel):
    question: str = Field(min_length=1, max_length=500)


QA_SYSTEM = """You answer questions about one night's payment reconciliation \
at a restaurant, for the owner.

Use only the run data provided. Never invent an order id, a settlement id or \
an amount. If the data does not answer the question, say so and name what \
would be needed. Amounts are Indian rupees.

Be brief and concrete: lead with the number, cite the specific orders behind \
it, and say what the owner should do next. No preamble."""


@app.post("/api/runs/{run_id}/ask")
def ask(user: CurrentUser, run_id: str, q: Question):
    run = _load_or_404(user, run_id)
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise HTTPException(503, "Questions need a Gemini API key. Set GEMINI_API_KEY "
                                 "and restart the server. The reconciliation itself runs "
                                 "without one.")

    top = run["exceptions"][:40]
    digest = {
        "metrics": run["metrics"],
        "daily_summary": run["summary"],
        "exceptions": [
            {k: e[k] for k in ("category", "order_id", "settlement_id", "order_amount",
                               "settled_amount", "amount_at_risk", "detail", "timing_only")}
            for e in top
        ],
    }

    import requests

    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    try:
        resp = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            params={"key": api_key},
            headers={"content-type": "application/json"},
            json={
                "system_instruction": {"parts": [{"text": QA_SYSTEM}]},
                "contents": [{"role": "user",
                              "parts": [{"text": f"RUN DATA\n{json.dumps(digest, default=str)}\n\n"
                                                  f"QUESTION\n{q.question}"}]}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": 700},
            },
            timeout=45,
        )
        resp.raise_for_status()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"The model could not be reached: {e}") from e

    parts = resp.json()["candidates"][0]["content"]["parts"]
    answer = "".join(p.get("text", "") for p in parts)
    return {"run_id": run_id, "question": q.question, "answer": answer.strip()}


# ---------------------------------------------------------------------------
@app.get("/api/sample")
def sample():
    """The bundled demo night. Deliberately public and never persisted: it is
    generated data, so there is nothing here to protect."""
    base = Path(__file__).parent / "data" / "dev"
    try:
        result = reconcile((base / "orders.csv").read_text(),
                           (base / "settlements.csv").read_text())
    except FileNotFoundError as e:
        raise HTTPException(404, "Sample batch not generated. Run: python -m data_gen.generate "
                                 "--seed 42 --orders 600 --out data/dev") from e
    return _public(result)
