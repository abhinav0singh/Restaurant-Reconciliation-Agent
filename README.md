# Restaurant Settlement Reconciliation Agent

**Razorpay AI Buildathon — Track 04, AI Finance Controller (multi-source reconciliation)**

Reconciles a restaurant's billing/KOT order export against what the payment
gateway actually settled, and names every rupee that did not add up.

**Built by Abhinav Singh · Python · reconciliation workflows · Razorpay settlement logic** · [Portfolio context ↗](https://abhinav-portfolio-drab.vercel.app/#archive)

### The workflow

This is an explanation-first finance controller: normalize the restaurant export, match by the evidence available, account for fees and settlement delays, and label each mismatch instead of hiding it inside a red number.

```mermaid
flowchart LR
  K[KOT / billing export] --> N[Normalize]
  P[Razorpay settlement] --> N
  N --> M[Match by amount + time + reference]
  M --> E[Explain matched / fee / delayed / missing]
```

---

## The problem

My father runs a small restaurant. Every night after closing he opens the
billing software, looks at two numbers — what was collected online, what was
collected in cash — glances down the day's order list, has a word with the
chef, and shuts the till.

Nothing cross-checks those numbers against what the bank actually paid out.
Nothing can, by hand:

- A UPI QR collection arrives with **no order reference attached**, so the only
  way to tie it to a bill is amount and time — and two tables ordering the same
  combo in the same hour is ordinary, not rare.
- Card and wallet payments arrive **net of a fee**. Delivery aggregators take
  16–25%. A ₹1,764 order settles as ₹1,341, and the gap is invisible.
- Settlements land **T+1 or T+2**, so "today's money" and "today's orders" are
  never the same set of rupees.
- A payment can show as **collected in the billing software and never actually
  settle**. Nobody finds out.

Each gap is small. Across a month it is real money, and there is no audit trail
to investigate any of it afterwards.

## What this does

Two CSVs in — the order export and the settlement export — and every order
comes back in exactly one of three states: **matched**, **flagged with a
reason**, or **never expected to settle**. Nothing is silently dropped.

It also produces the daily summary the owner currently reconstructs by eye:
sales, split by payment mode and order type, and what moved fastest.

---

## Results

Measured on a **held-out batch** (seed 1337) generated before the code was
frozen and scored exactly once. Development and tuning happened entirely on a
separate batch (seed 42). Both columns are published, because the gap between
them is the only honest evidence the numbers are not tuned to the test.

| Metric | Dev (tuned on) | Held-out (scored once) |
|---|---|---|
| Match rate | 96.9% | **97.7%** |
| Exception precision (micro) | 0.908 | **0.875** |
| Exception recall (micro) | 0.929 | **0.837** |
| Exception F1 | 0.919 | **0.856** |
| Tier 4 ambiguity accuracy | 0.600 | **0.833** |

Held-out batch: 640 orders, 449 settlements, 1,089 records, 98 injected
anomalies, processed in 0.016s (~66,000 records/sec). False-positive cost:
₹15,235.61 across 13 items — published because a tool that cries wolf costs the
owner time, and hiding that number would be the dishonest choice.

**Three of the five targets set in the PRD were missed**, by 0.01–0.03. They
are reported unchanged rather than re-tuned. Full breakdown, per-category
precision and recall, the confusion table and the known weaknesses are in
[`docs/EVALUATION.md`](docs/EVALUATION.md).

---

## How it decides

Rules run first, always. A rule is free, instant, deterministic and auditable.
The model is invoked only where the rules genuinely cannot decide.

| Tier | Rule | What it handles |
|---|---|---|
| 0 | Partition | Cash and unpaid voids are removed from the matching universe entirely |
| 1 | Reference equality | The settlement carries the transaction reference |
| 2 | Exact gross amount | Settlement gross equals the billed amount, inside the window |
| 3 | Fee reversal | Bank-statement rows showing only a net credit; the expected fee is reversed out |
| 4 | Ambiguity resolution | Two or more settlements fit equally well |
| 5 | Classification | Everything left is named and costed |

**Tier 0 matters more than it looks.** Cash never reaches a gateway. Counting
cash orders as unmatched would inflate the exception list with rupees that were
never missing — the most common way a reconciliation report becomes dishonest.

**Tier 4 calibrates on the batch it is reading.** Gateways largely settle in
the order the transactions were taken, so a dinner payment lands later in the
batch than a lunch one — but never exactly, so it cannot simply be a rule.
The pipeline fits that time-of-day-to-batch-position relationship on the
matches it is already certain about (the reference-matched ones), then uses it
two ways: as evidence for resolving collisions, and as a **sanity gate** on
tiers 2 and 3, so an order whose payment genuinely failed cannot quietly adopt
an unrelated settlement of the same value. On the held-out batch the fitted
residual was ~3.5 minutes against a true generator jitter of 4.0.

**Abstention is a correct outcome.** Below a confidence floor of 0.70, Tier 4
routes the case to a human as `AMBIGUOUS_UNRESOLVED` instead of guessing. The
model may only choose from the candidate set it was shown; an id outside that
set is discarded. In finance a flagged unknown beats a confident guess, so the
review queue is reported separately from loss claims rather than being buried
in the precision figure.

### The nine exception categories

| Category | Impact |
|---|---|
| `FAILED_BUT_MARKED_PAID` | Revenue lost |
| `PARTIAL_PAYMENT` | Under-collection |
| `AMOUNT_MISMATCH` | Under/over-collection |
| `VOIDED_BUT_SETTLED` | Refund owed |
| `FEE_VARIANCE` | Margin leak |
| `DUPLICATE_SETTLEMENT` | Reversal risk |
| `DELAYED_SETTLEMENT` | Timing, not loss — reported separately |
| `ORPHAN_SETTLEMENT` | Unexplained credit |
| `AMBIGUOUS_UNRESOLVED` | Needs human review |

Every order carries an append-only decision trail: which tier reached it, which
candidates were considered, which rule fired, and why. Visible in the UI under
any exception, and at `/api/runs/{run_id}/audit/{order_id}`.

---

## Accounts and security

Each restaurant signs up, signs in, and sees only its own nights. Every run is
stored against an account, and every query filters on it.

| Concern | How it is handled |
|---|---|
| Passwords | bcrypt, cost 12. Minimum 10 characters, common and email-derived passwords rejected |
| Sessions | Opaque random tokens, **stored as SHA-256 digests** — a stolen database yields no live logins |
| Cookies | httpOnly, SameSite=Lax, Secure in production, 72h sliding expiry |
| CSRF | Per-session token required on every state-changing request |
| Account enumeration | Login answers identically for unknown email and wrong password, with matched timing |
| Brute force | Per-IP and per-account rate limits; temporary lockout after 6 failures |
| Tenant isolation | Filtering happens in SQL, not the handler. Another account's run returns **404, not 403** |
| Password change | Revokes every other session |
| Audit | Append-only `auth_events` table; owners can read their own sign-in history |
| Headers | `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Cache-Control: no-store`, HSTS in production |

These are claims, so they are written as tests rather than asserted:

```bash
cd backend && python -m tests.test_security     # 38 checks
```

Storage is SQLite: one restaurant closes one night at a time, so the write
pattern is a few rows a day per account. The schema is ordinary SQL and moves
to Postgres unchanged if that stops being true.

**Known gap:** there is no email verification or password reset flow. Both need
an email provider, which is out of scope here — but an owner locked out today
has no self-service way back in, and that is a real limitation rather than an
oversight.

---

## Running it

### Backend

```bash
cd backend
pip install -r requirements.txt

# generate both batches
python -m data_gen.generate --seed 42   --orders 600 --out data/dev     --date 2026-08-21
python -m data_gen.generate --seed 1337 --orders 640 --out data/holdout --date 2026-08-22

uvicorn main:app --reload --port 8000
```

Open <http://localhost:8000/docs> for the generated OpenAPI page.

### Frontend

```bash
cd frontend
npm install
npm run dev            # http://localhost:3000
```

Set `NEXT_PUBLIC_API_BASE` if the API is not on `http://localhost:8000`.

### Reproduce the evaluation

```bash
cd backend
python -m evaluation.evaluate --batch data/holdout --out ../docs/EVALUATION.md
```

### Optional: the model

Everything above runs with **no API key**. Tier 4 falls back to a documented
deterministic resolver using the same calibration, which is also the baseline
the model is measured against.

```bash
export GEMINI_API_KEY=AI...
export GEMINI_MODEL=gemini-2.5-flash   # optional
```

With a key set, Tier 4 uses the model for ambiguity and the **Ask about
tonight** panel answers questions grounded in the run.

---

## API

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/api/auth/signup` | Create an account |
| `POST` | `/api/auth/login` | Sign in, receive a session cookie and CSRF token |
| `POST` | `/api/auth/logout` | End this session |
| `GET` | `/api/auth/me` | Current account |
| `POST` | `/api/auth/password` | Change password, revoking other sessions |
| `GET` | `/api/auth/events` | Your own sign-in history |
| `GET` | `/api/health` | Liveness, and which ambiguity resolver is active |
| `POST` | `/api/reconcile` | Two CSVs in, full report out (auth) |
| `GET` | `/api/runs` | Your saved nights (auth) |
| `GET` | `/api/sample` | Run the bundled demo night, no files needed |
| `GET` | `/api/runs/{id}` | Metrics and daily summary |
| `GET` | `/api/runs/{id}/exceptions` | Exception list, optionally by category |
| `GET` | `/api/runs/{id}/matches` | Matches, optionally by tier |
| `GET` | `/api/runs/{id}/audit/{order_id}` | Full decision trail for one order |
| `POST` | `/api/runs/{id}/ask` | Grounded question about the run |

Everything except `/api/health` and `/api/sample` requires a session. The
sample night is deliberately public: it is generated data, so there is nothing
in it to protect.

---

## Input format

**Orders** — `order_id`, `timestamp`, `net_amount`, `payment_mode` are
required; `order_type`, `items`, `gross_amount`, `discount`, `txn_ref`,
`marked_paid`, `status` are used when present.

**Settlements** — `settlement_id`, `settled_at`, `net_settled`,
`payment_mode` are required; `txn_ref`, `gross_amount`, `fee`, `tax_on_fee`,
`status` are used when present. Rows with only a net credit and no fee
breakdown are expected and handled by Tier 3.

Unparseable rows are collected and reported in the run summary, never silently
discarded.

---

## Honest limitations

- **The data is synthetic.** Every number here is measured against a generator
  whose assumptions are listed and commented in `backend/data_gen/config.py`.
  Real gateway exports will be messier. This measures the reasoning, not the
  world.
- **`FAILED_BUT_MARKED_PAID` is the weakest category** (recall 0.5 on held-out)
  and the one that matters most, since it is outright lost revenue. A failed
  payment leaves no settlement of its own, so it can still be captured by an
  unrelated settlement of the same value. The batch-position gate reduces this
  but does not eliminate it.
- **Errors cascade.** One wrong match can produce up to three wrong labels: a
  false match, a false orphan, and a missed loss. Most residual errors trace
  back to a single bad assignment.
- **Single day, single outlet.** No multi-day rollups, no multi-outlet views.
- **File upload, not integration.** In production the settlement side would come
  from Razorpay's settlement APIs and the order side from the billing system's
  export hook. The engine, taxonomy and audit trail would be unchanged; upload
  exists so a reviewer can reproduce every number without credentials.

---

## Repository

```
backend/
  data_gen/       synthetic batch generator + realism parameters
  pipeline/       ingest, tiers 0-5, calibration, metrics, audit
  evaluation/     scoring against ground truth (the only reader of it)
  auth/           accounts, sessions, rate limiting, SQLite schema
  tests/          security suite
  storage.py      per-account run persistence
  main.py         FastAPI surface
frontend/
  app/            dashboard, sign in, sign up
  public/         how-it-works page and the static demo
docs/
  PRD.md          product requirements, written before any code
  SSD.md          system design
  EVALUATION.md   held-out results, generated by the harness
```
