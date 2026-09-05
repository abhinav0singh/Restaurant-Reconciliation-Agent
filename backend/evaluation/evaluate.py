"""Scores a run against the generator's ground truth.

This is the only module permitted to read ground_truth.json. The pipeline
never sees it. That separation is what makes the numbers in EVALUATION.md
measurements rather than self-assessments.

Usage:
    python -m evaluation.evaluate --batch data/holdout --out ../docs/EVALUATION.md
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from pipeline.orchestrator import reconcile

# Labels the generator uses for entities that were never anomalies.
CLEAN = {"MATCHED", "CASH_NOT_EXPECTED", "VOID_NOT_EXPECTED", "UNPAID_NOT_EXPECTED"}

# Entities whose individual label carries no information: either member of an
# identical settlement pair could be called "the duplicate". The finding is
# scored once, on the order.
NOT_SCOREABLE = {"DUPLICATE_PAIR_MEMBER"}

# Not a loss claim -- an explicit "a person should look at this". Scored and
# reported separately so that honest abstention is not mistaken for a wrong
# accusation, and so its real review cost stays visible.
REVIEW_QUEUE = "AMBIGUOUS_UNRESOLVED"


def predicted_labels(result) -> dict[tuple[str, str], str]:
    """One predicted label per entity, keyed by (entity_type, id)."""
    pred: dict[tuple[str, str], str] = {}

    for o in result["_orders"]:
        pred[("order", o["order_id"])] = "MATCHED"
    for s in result["_settlements"]:
        pred[("settlement", s["settlement_id"])] = "MATCHED"

    for e in result["exceptions"]:
        cat = e["category"]
        if cat in ("ORPHAN_SETTLEMENT",):
            pred[("settlement", e["settlement_id"])] = cat
        else:
            if e["order_id"]:
                pred[("order", e["order_id"])] = cat
            if e["settlement_id"]:
                pred[("settlement", e["settlement_id"])] = cat
    return pred


def score(truth: list[dict], pred: dict[tuple[str, str], str]):
    """Per-category precision, recall and F1, treating MATCHED as the negative class."""
    tp = defaultdict(int)
    fp = defaultdict(int)
    fn = defaultdict(int)
    confusion = defaultdict(int)

    truth_map = {(t["entity_type"], t["entity_id"]): t["true_label"] for t in truth
                 if t["true_label"] not in NOT_SCOREABLE}

    review_flagged = 0
    for key, actual in truth_map.items():
        if pred.get(key) == REVIEW_QUEUE:
            review_flagged += 1
        guess = pred.get(key, "MATCHED")
        if guess == REVIEW_QUEUE:
            continue  # scored separately, see review_queue in the totals
        actual_n = "MATCHED" if actual in CLEAN else actual
        guess_n = "MATCHED" if guess in CLEAN else guess
        confusion[(actual_n, guess_n)] += 1

        if actual_n == guess_n:
            if actual_n != "MATCHED":
                tp[actual_n] += 1
        else:
            if actual_n != "MATCHED":
                fn[actual_n] += 1
            if guess_n != "MATCHED":
                fp[guess_n] += 1

    cats = sorted(set(tp) | set(fp) | set(fn))
    rows = []
    for c in cats:
        p = tp[c] / (tp[c] + fp[c]) if (tp[c] + fp[c]) else 0.0
        r = tp[c] / (tp[c] + fn[c]) if (tp[c] + fn[c]) else 0.0
        f = 2 * p * r / (p + r) if (p + r) else 0.0
        rows.append({"category": c, "tp": tp[c], "fp": fp[c], "fn": fn[c],
                     "precision": round(p, 3), "recall": round(r, 3), "f1": round(f, 3),
                     "support": tp[c] + fn[c]})

    total_tp = sum(tp.values())
    total_fp = sum(fp.values())
    total_fn = sum(fn.values())
    micro_p = total_tp / (total_tp + total_fp) if (total_tp + total_fp) else 0.0
    micro_r = total_tp / (total_tp + total_fn) if (total_tp + total_fn) else 0.0

    return rows, {
        "micro_precision": round(micro_p, 3),
        "micro_recall": round(micro_r, 3),
        "micro_f1": round(2 * micro_p * micro_r / (micro_p + micro_r), 3)
        if (micro_p + micro_r) else 0.0,
        "macro_precision": round(sum(r["precision"] for r in rows) / len(rows), 3) if rows else 0.0,
        "macro_recall": round(sum(r["recall"] for r in rows) / len(rows), 3) if rows else 0.0,
        "true_anomalies": total_tp + total_fn,
        "flagged": total_tp + total_fp,
        "review_queue_size": review_flagged,
    }, confusion


def false_positive_cost(result, truth):
    """Rupees wrongly flagged. Published because a tool that cries wolf costs
    the owner time, and hiding that number would be the dishonest choice."""
    truth_map = {(t["entity_type"], t["entity_id"]): t["true_label"] for t in truth}
    cost, n = 0.0, 0
    for e in result["exceptions"]:
        key = ("settlement", e["settlement_id"]) if e["category"] == "ORPHAN_SETTLEMENT" \
            else ("order", e["order_id"])
        actual = truth_map.get(key, "MATCHED")
        if (actual in CLEAN) or (actual != e["category"]):
            cost += e["amount_at_risk"]
            n += 1
    return round(cost, 2), n


def ambiguity_accuracy(result, truth):
    """How often Tier 4 picked the settlement the generator actually paired."""
    pairs = {(t["entity_type"], t["entity_id"]): t["true_counterpart_id"] for t in truth}
    tot = right = 0
    for m in result["matches"]:
        if m["tier"] != 4 or m["rule"].endswith("elimination"):
            continue
        tot += 1
        if pairs.get(("order", m["order_id"])) == m["settlement_id"]:
            right += 1
    abstained = sum(1 for e in result["exceptions"] if e["category"] == "AMBIGUOUS_UNRESOLVED")
    return {
        "resolved": tot,
        "correct": right,
        "accuracy": round(right / tot, 3) if tot else None,
        "abstained": abstained,
        "abstention_rate": round(abstained / (tot + abstained), 3) if (tot + abstained) else None,
    }


# ---------------------------------------------------------------------------
def run(batch: Path):
    orders = (batch / "orders.csv").read_text()
    settlements = (batch / "settlements.csv").read_text()
    truth = json.loads((batch / "ground_truth.json").read_text())

    result = reconcile(orders, settlements)
    rows, totals, confusion = score(truth, predicted_labels(result))
    fp_cost, fp_n = false_positive_cost(result, truth)

    return {
        "batch": str(batch),
        "metrics": result["metrics"],
        "per_category": rows,
        "totals": totals,
        "false_positive_cost": fp_cost,
        "false_positive_count": fp_n,
        "ambiguity": ambiguity_accuracy(result, truth),
        "confusion": {f"{a} -> {b}": n for (a, b), n in sorted(confusion.items()) if a != b},
    }


def to_markdown(rep: dict) -> str:
    m = rep["metrics"]
    t = rep["totals"]
    a = rep["ambiguity"]

    L = [
        "# Evaluation report",
        "",
        f"Batch: `{rep['batch']}`  ",
        "Scored against generator ground truth the pipeline never reads.",
        "",
        "## Headline",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Records processed | {m['records_processed']} |",
        f"| Orders / settlements | {m['orders']} / {m['settlements']} |",
        f"| Settlement-eligible orders | {m['eligible_orders']} |",
        f"| **Match rate** | **{m['match_rate'] * 100:.1f}%** |",
        f"| Exception precision (micro) | {t['micro_precision']} |",
        f"| Exception recall (micro) | {t['micro_recall']} |",
        f"| Exception F1 (micro) | {t['micro_f1']} |",
        f"| True anomalies present | {t['true_anomalies']} |",
        f"| Items flagged | {t['flagged']} |",
        f"| False-positive cost | Rs {rep['false_positive_cost']:,.2f} across {rep['false_positive_count']} items |",
        f"| Amount at risk | Rs {m['amount_at_risk']:,.2f} |",
        f"| Amount delayed (timing only) | Rs {m['amount_delayed']:,.2f} |",
        f"| Throughput | {m['records_per_second']:,.0f} records/sec ({m['elapsed_seconds']}s) |",
        "",
        "## Where matches were made",
        "",
        "| Tier | Rule | Matches |",
        "|---|---|---|",
        f"| 1 | Reference equality | {m['tier_counts'].get('tier_1', 0)} |",
        f"| 2 | Exact gross amount | {m['tier_counts'].get('tier_2', 0)} |",
        f"| 3 | Fee reversal | {m['tier_counts'].get('tier_3', 0)} |",
        f"| 4 | Ambiguity resolution ({m['ambiguity']['mode']}) | {m['tier_counts'].get('tier_4', 0)} |",
        "",
        "## Tier 4 -- ambiguity",
        "",
        f"- Resolved: {a['resolved']}, correct: {a['correct']}"
        + (f", accuracy **{a['accuracy']}**" if a["accuracy"] is not None else ""),
        f"- Abstained and routed to a human: {a['abstained']}"
        + (f" (abstention rate {a['abstention_rate']})" if a["abstention_rate"] is not None else ""),
        "",
        "## Per-category accuracy",
        "",
        "| Category | Support | TP | FP | FN | Precision | Recall | F1 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rep["per_category"]:
        L.append(f"| {r['category']} | {r['support']} | {r['tp']} | {r['fp']} | {r['fn']} "
                 f"| {r['precision']} | {r['recall']} | {r['f1']} |")

    L += ["", "## Confusion (actual -> predicted, mismatches only)", ""]
    if rep["confusion"]:
        L += ["| Actual -> Predicted | Count |", "|---|---|"]
        L += [f"| {k} | {v} |" for k, v in sorted(rep["confusion"].items(), key=lambda kv: -kv[1])]
    else:
        L.append("None.")

    return "\n".join(L) + "\n"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--batch", required=True)
    p.add_argument("--out", default=None)
    p.add_argument("--json", default=None)
    a = p.parse_args()

    rep = run(Path(a.batch))
    md = to_markdown(rep)
    print(md)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(md)
    if a.json:
        Path(a.json).write_text(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
