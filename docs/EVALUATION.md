# Evaluation report

Batch: `data\holdout`  
Scored against generator ground truth the pipeline never reads.

## Headline

| Metric | Value |
|---|---|
| Records processed | 1089 |
| Orders / settlements | 640 / 449 |
| Settlement-eligible orders | 433 |
| **Match rate** | **97.7%** |
| Exception precision (micro) | 0.875 |
| Exception recall (micro) | 0.837 |
| Exception F1 (micro) | 0.856 |
| True anomalies present | 92 |
| Items flagged | 88 |
| False-positive cost | Rs 15,235.61 across 13 items |
| Amount at risk | Rs 44,091.00 |
| Amount delayed (timing only) | Rs 11,346.97 |
| Throughput | 56,428 records/sec (0.019s) |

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
| DUPLICATE_SETTLEMENT | 6 | 4 | 0 | 2 | 1.0 | 0.667 | 0.8 |
| FAILED_BUT_MARKED_PAID | 8 | 4 | 2 | 4 | 0.667 | 0.5 | 0.571 |
| FEE_VARIANCE | 12 | 12 | 4 | 0 | 0.75 | 1.0 | 0.857 |
| ORPHAN_SETTLEMENT | 12 | 10 | 0 | 2 | 1.0 | 0.833 | 0.909 |
| PARTIAL_PAYMENT | 12 | 10 | 4 | 2 | 0.714 | 0.833 | 0.769 |
| VOIDED_BUT_SETTLED | 12 | 12 | 0 | 0 | 1.0 | 1.0 | 1.0 |

## Confusion (actual -> predicted, mismatches only)

| Actual -> Predicted | Count |
|---|---|
| AMOUNT_MISMATCH -> FEE_VARIANCE | 2 |
| AMOUNT_MISMATCH -> MATCHED | 2 |
| DUPLICATE_SETTLEMENT -> MATCHED | 2 |
| FAILED_BUT_MARKED_PAID -> MATCHED | 2 |
| FAILED_BUT_MARKED_PAID -> PARTIAL_PAYMENT | 2 |
| MATCHED -> FAILED_BUT_MARKED_PAID | 2 |
| ORPHAN_SETTLEMENT -> PARTIAL_PAYMENT | 2 |
| PARTIAL_PAYMENT -> FEE_VARIANCE | 2 |
| DELAYED_SETTLEMENT -> MATCHED | 1 |
| MATCHED -> DELAYED_SETTLEMENT | 1 |
