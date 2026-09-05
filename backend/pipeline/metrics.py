"""Run metrics and the owner-facing daily summary."""

from __future__ import annotations

from collections import Counter, defaultdict


def compute_metrics(*, orders, settlements, eligible, not_expected, matched_order_ids,
                    exceptions, claimed, elapsed_s, tier_counts, llm_info, rejected):
    eligible_ids = {o["order_id"] for o in eligible}
    matched_eligible = len(matched_order_ids & eligible_ids)
    denom = max(len(eligible_ids), 1)

    at_risk = sum(e["amount_at_risk"] for e in exceptions if not e["timing_only"])
    delayed = sum(e["amount_at_risk"] for e in exceptions if e["timing_only"])
    received = sum(s["net_settled"] for s in settlements if s["settlement_id"] in claimed)

    cash_orders = [o for o in orders if o["payment_mode"] == "cash"]
    cash_expected = sum(o["net_amount"] for o in cash_orders)
    digital_expected = sum(o["net_amount"] for o in eligible)

    by_cat = Counter(e["category"] for e in exceptions)
    value_by_cat = defaultdict(float)
    for e in exceptions:
        value_by_cat[e["category"]] += e["amount_at_risk"]

    records = len(orders) + len(settlements)
    return {
        "records_processed": records,
        "orders": len(orders),
        "settlements": len(settlements),
        "rows_rejected": len(rejected),

        "eligible_orders": len(eligible_ids),
        "matched_orders": matched_eligible,
        "match_rate": round(matched_eligible / denom, 4),
        "unmatched_orders": len(eligible_ids) - matched_eligible,
        "not_expected_to_settle": len(not_expected),

        "cash_expected": round(cash_expected, 2),
        "digital_expected": round(digital_expected, 2),
        "settled_received": round(received, 2),
        "amount_at_risk": round(at_risk, 2),
        "amount_delayed": round(delayed, 2),

        "exception_count": len(exceptions),
        "exceptions_by_category": dict(by_cat),
        "value_by_category": {k: round(v, 2) for k, v in value_by_cat.items()},

        "tier_counts": tier_counts,
        "ambiguity": llm_info,

        "elapsed_seconds": round(elapsed_s, 3),
        "records_per_second": round(records / elapsed_s, 1) if elapsed_s > 0 else None,
    }


def daily_summary(orders):
    """What the owner currently reconstructs by eye at closing time."""
    live = [o for o in orders if o["status"] == "completed"]
    total = sum(o["net_amount"] for o in live)

    by_mode = defaultdict(float)
    by_type = defaultdict(float)
    counts_by_type = Counter()
    items = Counter()
    item_value = defaultdict(float)

    for o in live:
        by_mode[o["payment_mode"]] += o["net_amount"]
        by_type[o["order_type"]] += o["net_amount"]
        counts_by_type[o["order_type"]] += 1
        n_lines = max(len([p for p in o["items"].split("|") if p.strip()]), 1)
        for part in o["items"].split("|"):
            part = part.strip()
            if not part:
                continue
            name, _, qty = part.rpartition(" x")
            try:
                q = int(qty)
            except ValueError:
                name, q = part, 1
            items[name] += q
            item_value[name] += o["net_amount"] / n_lines

    return {
        "orders_count": len(live),
        "voided_count": len(orders) - len(live),
        "total_sales": round(total, 2),
        "average_ticket": round(total / len(live), 2) if live else 0.0,
        "by_payment_mode": {k: round(v, 2) for k, v in sorted(by_mode.items(), key=lambda kv: -kv[1])},
        "by_order_type": {k: round(v, 2) for k, v in sorted(by_type.items(), key=lambda kv: -kv[1])},
        "orders_by_type": dict(counts_by_type),
        "top_items": [
            {"name": n, "qty": q, "approx_value": round(item_value[n], 2)}
            for n, q in items.most_common(8)
        ],
    }
