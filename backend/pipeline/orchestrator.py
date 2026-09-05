"""Runs one reconciliation end to end.

    ingest -> partition -> tiers 1-3 -> tier 4 -> checks -> classify -> metrics

Every order leaves with exactly one outcome: matched, an exception category,
or explicitly not expected to settle. Nothing is dropped.
"""

from __future__ import annotations

import time
import uuid
from collections import Counter

from . import ingest
from .classifier import (
    AuditTrail, classify_leftover_settlements, classify_unmatched, inspect_matches,
)
from .calibration import BatchModel
from .deterministic import partition, run_tier1, run_tiers_2_3
from .llm_reasoner import resolve_ambiguous
from .metrics import compute_metrics, daily_summary


def _void_exception(order, settlement, audit):
    from .classifier import _ex
    audit.log(order["order_id"], tier=1, rule="void_reference_match",
              outcome="VOIDED_BUT_SETTLED", settlement_id=settlement["settlement_id"])
    return _ex("VOIDED_BUT_SETTLED", order=order, settlement=settlement,
               amount=settlement["net_settled"],
               detail=f"Ticket {order['status']} but the reference on it still "
                      f"settled {settlement['net_settled']:.2f}.")


def reconcile(orders_raw, settlements_raw, *, run_id: str | None = None) -> dict:
    started = time.perf_counter()
    run_id = run_id or uuid.uuid4().hex[:12]

    orders, rej_o = ingest.load_orders(orders_raw)
    settlements, rej_s = ingest.load_settlements(settlements_raw)
    rejected = rej_o + rej_s

    if not orders:
        raise ValueError("No readable orders. Check that the file has a header row "
                         "with order_id, timestamp, net_amount and payment_mode.")

    audit = AuditTrail()

    # Tier 0
    eligible, not_expected, void_watch = partition(orders)
    for o, reason in not_expected:
        audit.log(o["order_id"], tier=0, rule="partition", outcome=reason)

    # Tier 1 -- reference equality. Model-free, so it is safe to learn from.
    # Cancelled tickets that were marked paid go through this pass too: a
    # reference match against a void is definitive evidence the customer's
    # money still moved, and catching it here stops another order from
    # quietly absorbing that settlement later.
    void_ids = {o["order_id"] for o in void_watch}
    tier1, remaining_all, claimed, ref_duplicates = run_tier1(
        eligible + void_watch, settlements, audit)

    void_matches = [m for m in tier1 if m["order"]["order_id"] in void_ids]
    matches = [m for m in tier1 if m["order"]["order_id"] not in void_ids]
    remaining = [o for o in remaining_all if o["order_id"] not in void_ids]

    # Calibrate the gateway's batch layout on those certain matches, then use
    # it both as a sanity gate for tiers 2-3 and as evidence in tier 4.
    model = BatchModel().fit(tier1)

    # Tiers 2-3
    m23, ambiguous, unmatched = run_tiers_2_3(remaining, settlements, claimed, audit, model)
    matches.extend(m23)

    # Tier 4
    resolved, unresolved, llm_info = resolve_ambiguous(ambiguous, claimed, audit, model)
    matches.extend(resolved)

    # Post-match integrity checks
    clean, match_exceptions = inspect_matches(matches, audit)

    # Tier 5
    unmatched_exceptions = classify_unmatched(unmatched, unresolved, settlements,
                                              claimed, audit, model)
    reserved = {
        c["settlement_id"] for case in unresolved for c in case.get("candidates", [])
    }
    settlement_exceptions = classify_leftover_settlements(
        settlements, claimed, matches, void_watch, audit, reserved=reserved
    )

    void_exceptions = [
        _void_exception(m["order"], m["settlement"], audit) for m in void_matches
    ]
    from .classifier import _ex as _mk
    dup_exceptions = [
        _mk("DUPLICATE_SETTLEMENT", order=d["order"], settlement=d["duplicate"],
            amount=d["duplicate"]["net_settled"],
            detail=f"Reference {d['duplicate']['txn_ref'] or 'n/a'} settled twice; "
                   f"already paid via {d['original']['settlement_id']}.")
        for d in ref_duplicates
    ]
    void_exceptions += dup_exceptions
    exceptions = match_exceptions + unmatched_exceptions + settlement_exceptions + void_exceptions
    exceptions.sort(key=lambda e: -e["amount_at_risk"])

    # An order counts as matched if it ended bound to a settlement, even if a
    # check later flagged it. Delayed money is still money that arrived.
    matched_order_ids = {m["order"]["order_id"] for m in matches}
    matched_order_ids |= {
        e["order_id"] for e in unmatched_exceptions
        if e["settlement_id"] and e["category"] in ("DELAYED_SETTLEMENT", "PARTIAL_PAYMENT")
    }

    tier_counts = Counter(m["tier"] for m in matches)
    elapsed = time.perf_counter() - started

    metrics = compute_metrics(
        orders=orders, settlements=settlements, eligible=eligible,
        not_expected=not_expected, matched_order_ids=matched_order_ids,
        exceptions=exceptions, claimed=claimed, elapsed_s=elapsed,
        tier_counts={f"tier_{k}": v for k, v in sorted(tier_counts.items())},
        llm_info=llm_info, rejected=rejected,
    )

    return {
        "run_id": run_id,
        "metrics": metrics,
        "summary": daily_summary(orders),
        "exceptions": exceptions,
        "matches": [
            {
                "order_id": m["order"]["order_id"],
                "settlement_id": m["settlement"]["settlement_id"],
                "tier": m["tier"],
                "rule": m["rule"],
                "confidence": m.get("confidence"),
                "order_amount": round(m["order"]["net_amount"], 2),
                "settled_amount": round(m["settlement"]["net_settled"], 2),
                "reasoning": m.get("reasoning", ""),
            }
            for m in matches
        ],
        "clean_count": len(clean),
        "rejected_rows": rejected[:25],
        "audit": audit.all(),
        "_orders": orders,
        "_settlements": settlements,
    }
