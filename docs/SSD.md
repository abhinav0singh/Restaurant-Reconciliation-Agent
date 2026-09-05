# System Design Document (SSD)

**Project:** Restaurant Settlement Reconciliation Agent
**Companion to:** PRD v1.0
**Version:** 1.0 — 23 Aug 2026

---

## 1. Architecture overview

```
┌──────────────────────────────────────────────────┐
│  Frontend — Next.js + TypeScript + Tailwind      │
│  Upload · Dashboard · Exception drill-down · Q&A │
└───────────────────────┬──────────────────────────┘
                        │ REST / JSON
┌───────────────────────▼──────────────────────────┐
│  Backend — FastAPI (Python 3.11)                 │
│                                                  │
│  ingest → normalize → MATCHING ENGINE            │
│                          ├─ T1 reference match   │
│                          ├─ T2 exact amount      │
│                          ├─ T3 fee-adjusted      │
│                          ├─ T4 ambiguous → LLM   │
│                          └─ T5 unmatched         │
│                              ↓                   │
│                    EXCEPTION CLASSIFIER          │
│                              ↓                   │
│                  METRICS + AUDIT TRAIL           │
└───────────────────────┬──────────────────────────┘
                        │ ambiguous cases only
              ┌─────────▼─────────┐
              │  Anthropic API    │
              │  structured JSON  │
              └───────────────────┘
```

**Key architectural decision:** the LLM sits *inside* one tier of the pipeline, not in front of it. Rules run first because rules are provably correct and free. The model is invoked only where a rule genuinely cannot decide. This is a deliberate design position, and it is the answer to "is this just an LLM wrapper?"

---

## 2. Repository structure

```
restaurant-reconciliation-agent/
├── README.md
├── docs/
│   ├── PRD.md
│   ├── SSD.md
│   └── EVALUATION.md          # generated from held-out run
├── backend/
│   ├── main.py                # FastAPI app + routes
│   ├── models.py              # pydantic schemas
│   ├── data_gen/
│   │   ├── generate.py        # synthetic batch generator
│   │   └── config.py          # fee bands, anomaly rates, menu
│   ├── pipeline/
│   │   ├── ingest.py          # CSV parse + normalize
│   │   ├── deterministic.py   # tiers 1–3
│   │   ├── llm_reasoner.py    # tier 4
│   │   ├── classifier.py      # tier 5 exception taxonomy
│   │   ├── metrics.py         # match rate, throughput, ₹ splits
│   │   └── audit.py           # decision log
│   ├── evaluation/
│   │   └── evaluate.py        # precision/recall vs ground truth
│   ├── data/
│   │   ├── dev/               # seed 42
│   │   └── holdout/           # seed 1337 — not inspected during dev
│   └── requirements.txt
└── frontend/
    ├── app/
    ├── components/
    └── lib/api.ts
```

---

## 3. Data model

### 3.1 Orders export (billing/KOT system)

| Field | Type | Notes |
|---|---|---|
| order_id | str | `ORD-20260823-0142` |
| timestamp | ISO8601 | order close time |
| order_type | enum | dine_in \| takeaway \| delivery |
| items | str | `Paneer Tikka x2\|Butter Naan x3` |
| gross_amount | float | before discount |
| discount | float | |
| net_amount | float | expected collection |
| payment_mode | enum | upi \| card \| cash \| wallet \| aggregator |
| txn_ref | str \| null | **null ~60% of UPI rows** — the core difficulty |
| marked_paid | bool | what the software believes |
| status | enum | completed \| voided \| cancelled |

### 3.2 Settlement export (gateway/bank)

| Field | Type | Notes |
|---|---|---|
| settlement_id | str | |
| txn_ref | str \| null | often absent or reformatted |
| settled_at | ISO8601 | may be T+0, T+1, T+2 |
| gross_amount | float | |
| fee | float | |
| tax_on_fee | float | GST on fee |
| net_settled | float | gross − fee − tax |
| payment_mode | enum | |
| status | enum | settled \| pending \| failed \| refunded |

### 3.3 Ground truth (generator only — never fed to the pipeline)

```json
{ "order_id": "ORD-...", "true_label": "FAILED_BUT_MARKED_PAID",
  "true_settlement_id": null, "injected": true }
```

This file is the reason honest precision/recall is computable rather than estimated. It is written at generation time and read **only** by `evaluation/evaluate.py`.

### 3.4 Realism parameters (`data_gen/config.py`)

Modeled to resemble Indian gateway behaviour rather than arbitrary noise:

- UPI fee band ~0–0.4%, card ~1.6–2.2%, wallet ~1.8–2.4%, plus 18% GST on fee
- Settlement lag distribution: T+0 ~15%, T+1 ~70%, T+2 ~15%
- `txn_ref` present on ~40% of UPI rows, ~90% of card rows
- Cash ≈ 30–40% of orders — **never settles, by design**
- Injected anomaly rate ~8–12% of eligible orders, distributed across all 9 categories

---

## 4. Matching engine

### Tier 0 — universe partition
Cash and voided-with-no-payment orders are removed from the matching universe and reported separately as *not-expected-to-settle*. Counting them as failures would inflate the exception list dishonestly. Cash is reconciled against a declared cash total instead.

### Tier 1 — reference match
Exact `txn_ref` equality. Highest confidence. If amounts disagree beyond ₹1 tolerance → `AMOUNT_MISMATCH`.

### Tier 2 — exact amount match
`net_amount == gross_amount` on the settlement side, same payment_mode, `settled_at` within the allowed lag window. Accepted only if the candidate set has exactly one member.

### Tier 3 — fee-adjusted match
Reverse the expected fee: `expected_net = gross − fee(mode) − gst(fee)`. Match against `net_settled` within a tolerance band. Accepted only if unique.

### Tier 4 — ambiguous resolution (LLM)
Triggered when tiers 1–3 return **multiple** plausible candidates — most commonly two orders of the same amount in the same time window, which is routine in a restaurant (two customers, same combo, same hour).

The model receives a compact structured context: the order, each candidate settlement, time deltas, fee deltas, and mode agreement. It returns strict JSON:

```json
{ "chosen_settlement_id": "STL-...", "confidence": 0.0-1.0,
  "reasoning": "one sentence", "abstain": false }
```

Guardrails:
- Temperature 0, JSON-only response, schema-validated
- `abstain: true` or confidence < 0.7 → routed to exceptions as `AMBIGUOUS_UNRESOLVED` rather than guessed. **Abstention is treated as correct behaviour, not failure.**
- Every invocation and response is written to the audit trail
- The model never invents a settlement ID; responses are validated against the actual candidate set

### Tier 5 — unmatched
Falls through to the classifier.

---

## 5. Exception taxonomy

| Code | Meaning | Money impact |
|---|---|---|
| `FAILED_BUT_MARKED_PAID` | marked paid, non-cash, no settlement in window | Revenue lost |
| `DELAYED_SETTLEMENT` | matched but outside expected lag | Cash-flow timing |
| `FEE_VARIANCE` | matched, net below expected fee band | Margin leak |
| `DUPLICATE_SETTLEMENT` | two settlements → one order | Reversal risk |
| `ORPHAN_SETTLEMENT` | settlement with no order | Prior-day or manual entry |
| `AMOUNT_MISMATCH` | ref matches, amounts do not | Under/over-collection |
| `VOIDED_BUT_SETTLED` | order voided, money still arrived | Refund owed |
| `PARTIAL_PAYMENT` | split cash+online mismatch | Under-collection |
| `AMBIGUOUS_UNRESOLVED` | LLM abstained | Needs human review |

Every exception carries: order/settlement refs, ₹ delta, category, plain-language reason, and confidence.

---

## 6. Audit trail

One record per order, appended at every tier:

```json
{ "order_id": "ORD-...", "tier_reached": 4,
  "candidates_considered": ["STL-A","STL-B"],
  "rule_fired": "fee_adjusted_ambiguous",
  "llm_invoked": true, "llm_confidence": 0.82,
  "outcome": "matched", "delta": -12.50,
  "timestamp": "..." }
```

This makes every rupee traceable to a decision — the difference between a dashboard and a finance tool a reviewer would trust.

---

## 7. API contract

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/health` | liveness |
| POST | `/api/reconcile` | multipart: orders + settlements → `run_id` |
| GET | `/api/runs/{run_id}` | summary metrics + daily summary |
| GET | `/api/runs/{run_id}/exceptions` | categorized exception list |
| GET | `/api/runs/{run_id}/audit/{order_id}` | full decision trail |
| POST | `/api/runs/{run_id}/ask` | grounded Q&A (P1) |

Runs are held in memory / on disk per session. **No database in v1** — the workload is a single-batch, stateless computation, and adding Postgres would be complexity with no demo value. This is a defensible simplicity choice, and stated as such.

---

## 8. Evaluation methodology

1. Generate **dev batch** (seed 42). All development and tuning happens here.
2. Generate **held-out batch** (seed 1337, different menu mix, different anomaly distribution). Not opened, not inspected, not tuned against.
3. Freeze the code.
4. Run once against held-out. Compute:
   - match rate over eligible orders
   - per-category precision, recall, F1 vs ground truth
   - false-positive cost in ₹
   - LLM ambiguity resolution accuracy and abstention rate
   - throughput (records/sec) and wall-clock
5. Write results verbatim to `docs/EVALUATION.md`, including every category where the target was missed.

If a number is bad, it ships as-is with an explanation. A published weak spot is a credibility signal; a suspiciously perfect table is not.

---

## 9. Tech stack and rationale

| Layer | Choice | Why |
|---|---|---|
| Backend | Python 3.11 + FastAPI | Fastest path from script to API; auto-generated OpenAPI docs are a free polish signal |
| Data | pandas | Batch tabular joins are exactly its job |
| Validation | pydantic | Schema enforcement at the boundary; catches malformed CSVs as data errors, not crashes |
| LLM | Anthropic API, temperature 0, JSON-only | Reliable structured output; scoped to Tier 4 only, keeping cost and latency near zero |
| Frontend | Next.js + TypeScript + Tailwind | One deploy target, fast to build, credible dashboard UI |
| Deploy | Vercel (frontend) + Render/Railway (backend) | Live URL a reviewer can open without cloning |
| Storage | Filesystem per run | No DB needed for stateless batch work |

**Rejected alternatives, and why** — worth being able to say out loud in the interview:
- *Train an ML matching model* — no real labeled data exists; a rules + reasoning hybrid is honest, explainable, and auditable, which matters more in finance than a model score
- *Send everything to the LLM* — slower, costlier, non-deterministic, and unauditable for cases a rule decides perfectly
- *Add a database* — no multi-session requirement in v1; complexity without demo value

---

## 10. Build sequence

| Day | Deliverable | Verifiable when |
|---|---|---|
| 24 Aug | Repo, generator, tiers 1–3 | Dev batch generates; deterministic match rate prints |
| 25 Aug | Classifier, LLM tier, API | `/api/reconcile` returns full JSON for an uploaded batch |
| 26 Aug | Frontend, integration, first held-out run | End-to-end upload → dashboard works; real numbers exist |
| 27 Aug+ | Q&A, daily summary, tuning, README, video, deploy | Live URL + published evaluation |
