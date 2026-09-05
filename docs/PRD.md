# Product Requirements Document (PRD)

**Project:** Restaurant Settlement Reconciliation Agent
**Submission:** Razorpay AI Buildathon — Track 04, AI Finance Controller
**Direction:** Multi-source reconciliation
**Owner:** (your name)
**Version:** 1.0 — 23 Aug 2026

---

## 1. Problem

Small and mid-size restaurants run a billing/KOT system that records every order — dine-in, takeaway, delivery — along with the payment mode and whether it was marked paid. That system knows what *should* have been collected.

Separately, money actually arrives: UPI and card payments settle into the bank, usually net of gateway fees, often on a delay, and frequently **without an order ID attached**. Cash never settles at all — it sits in a drawer and is counted by hand.

Nobody reconciles these two sides. The owner glances at two totals at closing time and moves on. The result is quiet, invisible leakage:

- A UPI payment shows as "paid" in the billing software but actually failed
- Gateway fees shave amounts, so ₹500 becomes ₹487.50 and nobody tracks the delta
- Settlements land T+1 or T+2 and get mentally written off
- An order gets voided after the customer already paid
- A payment settles twice, or settles with no matching order at all

Each individual gap is small. Across a month, it is real money — and there is no audit trail to investigate it after the fact.

**Primary research source:** direct observation of a family-run restaurant's nightly closing routine — billing software export, glance at online vs offline totals, verbal check with the chef, no cross-verification.

---

## 2. Target user

**Primary persona — "the closing-time owner"**
Owner or manager of a single-location restaurant doing ₹1–10L/month. Runs billing/KOT software. Financially literate but not an accountant. Has ~15 minutes at closing and zero tolerance for a tool that adds steps.

**Explicit design constraint:** this user does not want complexity. If the tool requires more than *upload two files and read one screen*, it will not be used. Every feature in scope must survive that test.

**Secondary persona — the accountant/CA** who receives the month's data and currently has no exception list to work from.

**Non-users (out of scope):** enterprise chains with ERP integration, marketplace-only cloud kitchens, businesses without a billing system.

---

## 3. Goals & non-goals

### Goals
1. Reconcile a day's orders against a day's settlements, automatically
2. Report an **honest match rate** and a **categorized exception list** — every rupee accounted for as matched, at-risk, or explicitly not-expected
3. Produce an **auditable decision trail** for every single order — what rule fired, what candidates were considered, why
4. Handle the genuinely hard cases (ambiguous matches) with reasoning, not by silently dropping them
5. Give the owner the daily summary they currently reconstruct by eye

### Non-goals (v1)
- Live bank or gateway API integration (production path noted in §8; demo uses file upload)
- Multi-day/multi-outlet rollups
- Accounting-software export (Tally/Zoho)
- Fraud detection or staff-theft analysis — that is Track 02 territory and is explicitly not this product
- Any offense-capable capability whatsoever

---

## 4. Scope — v1 feature list

| # | Feature | Priority | Rubric tie-in |
|---|---------|----------|---------------|
| F1 | Upload two files (orders export, settlement export) | P0 | Working product |
| F2 | Tiered matching engine (exact → fee-adjusted → ambiguous) | P0 | Core loop |
| F3 | Exception classifier with 9 categories | P0 | "Honest exception list" |
| F4 | Metrics dashboard: match rate, ₹ reconciled, ₹ at risk, throughput | P0 | "Throughput plus measured accuracy" |
| F5 | Per-order audit trail | P0 | Explainability |
| F6 | LLM reasoning on ambiguous candidates only | P0 | "Meaningful use of AI" |
| F7 | Held-out evaluation report (precision/recall vs ground truth) | P0 | "One cherry-picked match proves nothing" |
| F8 | Daily summary: income, top items, dine-in/takeaway/delivery split | P1 | Real-user empathy |
| F9 | Settlement Q&A ("why is there a ₹450 gap today?") | P1 | Named in track's own example directions |
| F10 | Deployed live demo URL | P1 | Polish signal |

**Cut order if time runs short:** F9 → F8 → reduce F3 categories.
**Never cut:** F7. It is the single most explicitly graded item in the track description.

---

## 5. Success metrics

These are the numbers reported in the README and pitch video. They are computed on a **held-out batch generated with a different seed and never inspected during development.**

| Metric | Definition | Target |
|--------|------------|--------|
| Match rate | matched orders ÷ orders eligible for settlement | ≥ 95% |
| Exception precision | correctly flagged ÷ total flagged | ≥ 0.90 |
| Exception recall | correctly flagged ÷ true anomalies present | ≥ 0.85 |
| False-positive cost | ₹ value of orders wrongly flagged | reported, not hidden |
| Ambiguity resolution accuracy | LLM-resolved matches that are correct | ≥ 0.85 |
| Throughput | records processed per second | reported |
| Batch size | records per run | ≥ 250 (track floor is 50) |

**Reporting rule:** if a target is missed, the actual number is published unchanged, with an explanation of the failure mode. The track explicitly rewards honesty over a clean-looking number — a tuned-to-100% result reads as cherry-picked and is a *negative* signal.

---

## 6. Explicit rubric mapping (Track 04)

The track states its bar as: *throughput plus measured accuracy plus an honest exception list; one cherry-picked match proves nothing*, over a 50+ record batch of synthetic data, reporting match rate and unresolved exceptions.

| Track requirement | How this product satisfies it |
|---|---|
| Closes one finance-ops loop | Order → settlement → matched/exception → owner action |
| 50+ record synthetic batch | 250+ records per batch, two independent batches |
| Reports match rate | Headline dashboard metric, computed not estimated |
| Reports unresolved exceptions | 9-category classifier, every unresolved item listed with reason |
| Throughput | Timed and reported per run |
| Measured accuracy | Ground-truth labels emitted by the generator enable true precision/recall |
| Not cherry-picked | Dev batch and held-out batch are separate seeds; final numbers come only from held-out |

---

## 7. User workflow

1. **Export** — owner exports the day's order list and the settlement/bank statement from existing tools
2. **Upload** — drops both files into the web app
3. **Reconcile** — one click; agent runs in seconds
4. **Read one screen** — matched ₹, at-risk ₹, exception count, daily summary
5. **Drill down** — tap any exception to see the audit trail and why it was flagged
6. **Ask** (P1) — type a plain-language question about the day's gap
7. **Act** — chase the gateway, correct the entry, or accept and move on

Design constraint check: steps 1–4 are the whole mandatory path. Everything else is optional depth.

---

## 8. Production path (stated in the pitch, not built in v1)

In production, step 1 disappears entirely: the settlement side comes from Razorpay's own settlement/payments APIs, and the order side from the billing system's API or a nightly export hook. The reconciliation engine, exception taxonomy, and audit trail are unchanged. File upload exists in v1 purely to keep the demo self-contained and reproducible by a reviewer.

---

## 9. Risks

| Risk | Mitigation |
|---|---|
| Synthetic data looks unrealistic to a payments reviewer | Fee bands, settlement lags, and anomaly rates modeled on real Indian gateway behaviour; documented in SSD §3 |
| Reviewer sees it as a spreadsheet macro with an LLM bolted on | LLM is confined to genuinely ambiguous cases; rule-first design is stated as a deliberate choice, not a limitation |
| Metrics look suspiciously perfect | Held-out batch, published false-positive cost, published failure modes |
| Time overrun before deadline | Strict cut order (§4); MVP complete and tested by 26 Aug, remaining days for refinement only |
| Panel interview depth | Every design decision documented here and in the SSD so the reasoning can be defended verbally |

---

## 10. Timeline

| Date | Milestone |
|------|-----------|
| 23 Aug | PRD + SSD complete |
| 24 Aug | Repo scaffold, synthetic data generator (dev + held-out), deterministic matcher |
| 25 Aug | Exception classifier, LLM reasoner, FastAPI endpoints |
| 26 Aug | Frontend dashboard, integration, first held-out evaluation run — **MVP testable** |
| 27 Aug → deadline | Accuracy tuning, workflow polish, F8/F9, README, deployment, pitch video |
