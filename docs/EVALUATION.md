# Evaluation report

Batch: `data/holdout`  
Scored against generator ground truth the pipeline never reads.

## Headline

| Metric | Value |
|---|---|
| Records processed | 1089 |
| Orders / settlements | 640 / 449 |
| Settlement-eligible orders | 433 |
| **Match rate** | **97.7%** |
| Exception precision (micro) | 0.862 |
| Exception recall (micro) | 0.827 |
| Exception F1 (micro) | 0.844 |
| True anomalies present | 98 |
| Items flagged | 94 |
| False-positive cost | Rs 15,235.61 across 13 items |
| Amount at risk | Rs 44,091.00 |
| Amount delayed (timing only) | Rs 11,346.97 |
| Throughput | 66,215 records/sec (0.016s) |

## Where matches were made

| Tier | Rule | Matches |
|---|---|---|
| 1 | Reference equality | 220 |
| 2 | Exact gross amount | 107 |
| 3 | Fee reversal | 66 |
| 4 | Ambiguity resolution (heuristic) | 24 |

## Tier 4 -- ambiguity

- Resolved: 12, correct: 10, accuracy **0.833**
- Abstained and routed to a human: 4 (abstention rate 0.25)

## Per-category accuracy

| Category | Support | TP | FP | FN | Precision | Recall | F1 |
|---|---|---|---|---|---|---|---|
| AMOUNT_MISMATCH | 12 | 8 | 0 | 4 | 1.0 | 0.667 | 0.8 |
| DELAYED_SETTLEMENT | 18 | 17 | 1 | 1 | 0.944 | 0.944 | 0.944 |
| DUPLICATE_SETTLEMENT | 12 | 8 | 0 | 4 | 1.0 | 0.667 | 0.8 |
| FAILED_BUT_MARKED_PAID | 8 | 4 | 2 | 4 | 0.667 | 0.5 | 0.571 |
| FEE_VARIANCE | 12 | 12 | 4 | 0 | 0.75 | 1.0 | 0.857 |
| ORPHAN_SETTLEMENT | 12 | 10 | 2 | 2 | 0.833 | 0.833 | 0.833 |
| PARTIAL_PAYMENT | 12 | 10 | 4 | 2 | 0.714 | 0.833 | 0.769 |
| VOIDED_BUT_SETTLED | 12 | 12 | 0 | 0 | 1.0 | 1.0 | 1.0 |

## Confusion (actual -> predicted, mismatches only)

| Actual -> Predicted | Count |
|---|---|
| DUPLICATE_SETTLEMENT -> MATCHED | 3 |
| AMOUNT_MISMATCH -> FEE_VARIANCE | 2 |
| AMOUNT_MISMATCH -> MATCHED | 2 |
| FAILED_BUT_MARKED_PAID -> MATCHED | 2 |
| FAILED_BUT_MARKED_PAID -> PARTIAL_PAYMENT | 2 |
| MATCHED -> FAILED_BUT_MARKED_PAID | 2 |
| ORPHAN_SETTLEMENT -> PARTIAL_PAYMENT | 2 |
| PARTIAL_PAYMENT -> FEE_VARIANCE | 2 |
| DELAYED_SETTLEMENT -> MATCHED | 1 |
| DUPLICATE_SETTLEMENT -> ORPHAN_SETTLEMENT | 1 |
| MATCHED -> DELAYED_SETTLEMENT | 1 |
| MATCHED -> ORPHAN_SETTLEMENT | 1 |


## Development vs held-out

The pipeline was built and tuned entirely on the development batch (seed 42).
The held-out batch (seed 1337, different day, different menu mix, different
anomaly draw) was generated first and opened once, after the code was frozen.
Both columns are published because the gap between them is the only honest
evidence that the numbers are not tuned to the test.

| Metric | Dev (tuned on) | Held-out (scored once) |
|---|---|---|
| Match rate | 0.969 | 0.977 |
| Exception precision | 0.902 | 0.862 |
| Exception recall | 0.912 | 0.827 |
| Exception F1 | 0.907 | 0.844 |
| Tier 4 accuracy | 0.600 | 0.833 |

## Targets set before the run, and what actually happened

Targets were fixed in the PRD before any evaluation was run.

| Target | Set at | Held-out actual | Met |
|---|---|---|---|
| Match rate | >= 95% | 97.7% | yes |
| Exception precision | >= 0.90 | 0.862 | **no** |
| Exception recall | >= 0.85 | 0.827 | **no** |
| Ambiguity accuracy | >= 0.85 | 0.833 | **no** |
| Batch size | >= 250 records | 1089 | yes |

Three of five targets were missed on the held-out batch, by 0.02 to 0.04.
The numbers are published unchanged rather than re-tuned, because re-tuning
against the held-out batch would destroy the only unbiased measurement in
this report.

## Known weaknesses

- **FAILED_BUT_MARKED_PAID, recall 0.5.** The weakest
  category, and the one that matters most, since it is outright lost revenue.
  When a payment genuinely failed, the order has no settlement of its own, so
  it can still be captured by an unrelated settlement of the same value. The
  batch-position gate cuts this but does not eliminate it.
- **FEE_VARIANCE precision 0.75.** A bank-statement row that
  shows only a net credit is genuinely ambiguous between an inflated fee and a
  short payment. The pipeline currently favours reading it as a fee.
- **Cascading errors.** One wrong match produces up to three wrong labels: a
  false match, a false orphan, and a missed loss. Most residual errors trace
  back to a single bad assignment rather than to independent mistakes.
- **Synthetic data.** Every number here is measured against a generator whose
  assumptions are listed in `data_gen/config.py`. Real gateway exports will be
  messier. This measures the reasoning, not the world.
