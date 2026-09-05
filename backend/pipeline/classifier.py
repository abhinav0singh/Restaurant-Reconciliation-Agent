"""Tier 5: name every rupee that did not cleanly reconcile.

The rule this file exists to enforce: nothing is dropped. Every order and
every settlement leaves the pipeline with a label and a dated reason. An
exception list is only useful if the owner can act on it, so each category
carries what happened, how much it is worth, and what to do about it.
"""

from __future__ import annotations

from .deterministic import (
    AMOUNT_TOL, EXTENDED_LAG_DAYS, FEE_BANDS, GST_ON_FEE, MAX_LAG_DAYS,
    PARTIAL_MAX_RATIO, _position_ok, expected_net_band, implied_fee_rate,
    lag_calendar_days, lag_days,
)

CATEGORY_META = {
    "FAILED_BUT_MARKED_PAID": ("Revenue lost", "Payment shows as collected but no money arrived. Check the terminal or QR log for this order."),
    "DELAYED_SETTLEMENT":     ("Timing", "Money arrived later than the usual settlement window. Cash-flow timing, not a loss."),
    "FEE_VARIANCE":           ("Margin leak", "Charges exceeded the usual band for this payment mode. Worth raising with the provider."),
    "DUPLICATE_SETTLEMENT":   ("Reversal risk", "The same order settled more than once. Expect a reversal, or a refund is owed."),
    "ORPHAN_SETTLEMENT":      ("Unexplained credit", "Money arrived with no matching order today. Usually a prior-day payment."),
    "AMOUNT_MISMATCH":        ("Under/over-collection", "The reference matched but the amount did not."),
    "VOIDED_BUT_SETTLED":     ("Refund owed", "The ticket was cancelled but the customer's payment still went through."),
    "PARTIAL_PAYMENT":        ("Under-collection", "Only part of the bill was collected online. Confirm the rest was taken in cash."),
    "AMBIGUOUS_UNRESOLVED":   ("Needs review", "Two or more payments fit this order equally well. A person should confirm which."),
}

# Categories that represent timing rather than money at risk of being lost.
TIMING_ONLY = {"DELAYED_SETTLEMENT"}


class AuditTrail:
    """Append-only decision log. One entry per decision, per order."""

    def __init__(self):
        self._events: dict[str, list[dict]] = {}

    def log(self, order_id, **kw):
        self._events.setdefault(order_id, []).append(kw)

    def for_order(self, order_id):
        return self._events.get(order_id, [])

    def all(self):
        return self._events

    def count(self):
        return sum(len(v) for v in self._events.values())


def _ex(code, *, order=None, settlement=None, amount=0.0, detail=""):
    impact, action = CATEGORY_META[code]
    return {
        "category": code,
        "impact": impact,
        "recommended_action": action,
        "order_id": order["order_id"] if order else None,
        "settlement_id": settlement["settlement_id"] if settlement else None,
        "order_amount": round(order["net_amount"], 2) if order else None,
        "settled_amount": round(settlement["net_settled"], 2) if settlement else None,
        "amount_at_risk": round(amount, 2),
        "timing_only": code in TIMING_ONLY,
        "detail": detail,
        "timestamp": (order or settlement)["dt"].isoformat(),
    }


# ---------------------------------------------------------------------------
def inspect_matches(matches: list[dict], audit: AuditTrail):
    """A match is not automatically clean. Check what actually landed."""
    exceptions, clean = [], []

    for m in matches:
        o, s = m["order"], m["settlement"]
        lag = lag_days(o, s)

        if s["gross_amount"] is not None:
            delta = s["gross_amount"] - o["net_amount"]
        else:
            lo, hi = expected_net_band(o["net_amount"], o["payment_mode"])
            delta = 0.0 if lo <= s["net_settled"] <= hi else s["net_settled"] - o["net_amount"]

        # Reference matched but the amounts disagree.
        if abs(delta) > AMOUNT_TOL:
            ratio = (s["gross_amount"] if s["gross_amount"] is not None else s["net_settled"]) / o["net_amount"]
            _, band_hi = FEE_BANDS.get(o["payment_mode"], (0.0, 0.03))
            rate_now = implied_fee_rate(o["net_amount"], s) or 0.0
            if s["gross_amount"] is None and 0 < rate_now <= band_hi * 2.0:
                # A bank-statement row short by a plausible-but-inflated fee is
                # an overcharge, not a customer who paid half the bill. An
                # aggregator billing 40% against a 25% ceiling looks identical
                # to a part-payment unless the fee is read as a fee.
                excess = (rate_now - band_hi) * o["net_amount"] * (1 + GST_ON_FEE)
                exceptions.append(_ex("FEE_VARIANCE", order=o, settlement=s,
                                      amount=max(excess, 0.0),
                                      detail=f"Net credit implies a {rate_now * 100:.1f}% charge "
                                             f"against a {band_hi * 100:.1f}% ceiling for "
                                             f"{o['payment_mode']}."))
                audit.log(o["order_id"], tier=5, rule="fee_vs_partial",
                          outcome="FEE_VARIANCE", settlement_id=s["settlement_id"])
                continue
            code = "PARTIAL_PAYMENT" if ratio < PARTIAL_MAX_RATIO else "AMOUNT_MISMATCH"
            exceptions.append(_ex(code, order=o, settlement=s, amount=abs(delta),
                                  detail=f"Billed {o['net_amount']:.2f}, settled against "
                                         f"{ratio * 100:.0f}% of the bill."))
            audit.log(o["order_id"], tier=5, rule="amount_check", outcome=code,
                      settlement_id=s["settlement_id"], delta=round(delta, 2))
            continue

        # Money arrived, just late.
        if lag_calendar_days(o, s) > MAX_LAG_DAYS:
            exceptions.append(_ex("DELAYED_SETTLEMENT", order=o, settlement=s,
                                  amount=o["net_amount"],
                                  detail=f"Settled {lag:.1f} days after the order, against a "
                                         f"{MAX_LAG_DAYS}-day window."))
            audit.log(o["order_id"], tier=5, rule="lag_check", outcome="DELAYED_SETTLEMENT",
                      settlement_id=s["settlement_id"], lag_days=round(lag, 2))
            continue

        # Fee above the band this mode normally charges.
        rate = implied_fee_rate(o["net_amount"], s)
        _, hi = FEE_BANDS.get(o["payment_mode"], (0.0, 0.03))
        if rate is not None and rate > hi * 1.05 and o["net_amount"] > 0:
            excess = (rate - hi) * o["net_amount"] * (1 + GST_ON_FEE)
            exceptions.append(_ex("FEE_VARIANCE", order=o, settlement=s, amount=excess,
                                  detail=f"Charged {rate * 100:.2f}% against an expected maximum "
                                         f"of {hi * 100:.2f}% for {o['payment_mode']}."))
            audit.log(o["order_id"], tier=5, rule="fee_check", outcome="FEE_VARIANCE",
                      settlement_id=s["settlement_id"], implied_rate=round(rate, 4))
            continue

        clean.append(m)
        audit.log(o["order_id"], tier=5, rule="checks_passed", outcome="MATCHED",
                  settlement_id=s["settlement_id"])

    return clean, exceptions


# ---------------------------------------------------------------------------
def classify_unmatched(unmatched, unresolved, settlements, claimed, audit, model=None):
    """Orders with no settlement inside the window, and ambiguity we declined."""
    exceptions = []
    pool = [s for s in settlements if s["settlement_id"] not in claimed]

    for o in unmatched:
        late = [
            s for s in pool
            if s["settlement_id"] not in claimed
            and s["payment_mode"] == o["payment_mode"]
            and MAX_LAG_DAYS < lag_calendar_days(o, s) <= EXTENDED_LAG_DAYS
            and (
                (s["gross_amount"] is not None and abs(s["gross_amount"] - o["net_amount"]) <= AMOUNT_TOL)
                or expected_net_band(o["net_amount"], o["payment_mode"])[0]
                <= s["net_settled"]
                <= expected_net_band(o["net_amount"], o["payment_mode"])[1]
            )
        ]
        if late:
            s = late[0]
            claimed.add(s["settlement_id"])
            lag = lag_days(o, s)
            exceptions.append(_ex("DELAYED_SETTLEMENT", order=o, settlement=s,
                                  amount=o["net_amount"],
                                  detail=f"Found {lag:.1f} days out, beyond the "
                                         f"{MAX_LAG_DAYS}-day window."))
            audit.log(o["order_id"], tier=5, rule="extended_window_search",
                      outcome="DELAYED_SETTLEMENT", settlement_id=s["settlement_id"])
            continue

        partial = [
            s for s in pool
            if s["settlement_id"] not in claimed
            and s["payment_mode"] == o["payment_mode"]
            and 0 <= lag_calendar_days(o, s) <= MAX_LAG_DAYS
            and _position_ok(o, s, model, z_max=2.0)
            and 0.35 * o["net_amount"] <= s["net_settled"] <= 0.70 * o["net_amount"]
        ]
        if len(partial) == 1:
            s = partial[0]
            claimed.add(s["settlement_id"])
            gap = o["net_amount"] - s["net_settled"]
            exceptions.append(_ex("PARTIAL_PAYMENT", order=o, settlement=s, amount=gap,
                                  detail=f"Only {s['net_settled']:.2f} of {o['net_amount']:.2f} "
                                         f"was collected online."))
            audit.log(o["order_id"], tier=5, rule="partial_search",
                      outcome="PARTIAL_PAYMENT", settlement_id=s["settlement_id"])
            continue

        exceptions.append(_ex("FAILED_BUT_MARKED_PAID", order=o, amount=o["net_amount"],
                              detail="No settlement found in the batch or the extended window."))
        audit.log(o["order_id"], tier=5, rule="no_settlement_anywhere",
                  outcome="FAILED_BUT_MARKED_PAID")

    for case in unresolved:
        o = case["order"]
        cand_ids = [c["settlement_id"] for c in case.get("candidates", [])]
        ex = _ex("AMBIGUOUS_UNRESOLVED", order=o, amount=o["net_amount"],
                 detail=(f"{len(cand_ids)} settlements fit this order equally well."
                         if cand_ids else
                         "Every settlement that fitted this order was taken by another order."))
        ex["candidate_settlement_ids"] = cand_ids
        exceptions.append(ex)
        audit.log(o["order_id"], tier=5, rule="routed_to_human",
                  outcome="AMBIGUOUS_UNRESOLVED", candidates=cand_ids)

    return exceptions


# ---------------------------------------------------------------------------
def classify_leftover_settlements(settlements, claimed, matches, void_watch, audit,
                                  reserved: set | None = None):
    """Money that arrived and has not been accounted for by any order."""
    exceptions = []
    matched_orders = {m["order"]["order_id"]: m for m in matches}
    by_ref = {}
    for m in matches:
        if m["settlement"]["txn_ref"]:
            by_ref[m["settlement"]["txn_ref"]] = m

    reserved = reserved or set()

    for s in settlements:
        if s["settlement_id"] in claimed:
            continue
        # Held by an ambiguity we declined to guess at. Already reported once
        # against the order; reporting it again as an orphan would double-count
        # a single problem and inflate the exception list.
        if s["settlement_id"] in reserved:
            audit.log(s["settlement_id"], tier=5, rule="reserved_by_ambiguity",
                      outcome="AMBIGUOUS_UNRESOLVED")
            continue

        # Did a cancelled ticket still take the customer's money?
        hit = None
        for o in void_watch:
            same_ref = o["txn_ref"] and o["txn_ref"] == s["txn_ref"]
            same_amt = (
                s["payment_mode"] == o["payment_mode"]
                and -0.05 <= lag_days(o, s) <= MAX_LAG_DAYS + 0.75
                and (
                    (s["gross_amount"] is not None
                     and abs(s["gross_amount"] - o["net_amount"]) <= AMOUNT_TOL)
                    or expected_net_band(o["net_amount"], o["payment_mode"])[0]
                    <= s["net_settled"]
                    <= expected_net_band(o["net_amount"], o["payment_mode"])[1]
                )
            )
            if same_ref or same_amt:
                hit = o
                break
        if hit:
            claimed.add(s["settlement_id"])
            exceptions.append(_ex("VOIDED_BUT_SETTLED", order=hit, settlement=s,
                                  amount=s["net_settled"],
                                  detail=f"Ticket {hit['status']} but "
                                         f"{s['net_settled']:.2f} still settled."))
            audit.log(hit["order_id"], tier=5, rule="void_watch",
                      outcome="VOIDED_BUT_SETTLED", settlement_id=s["settlement_id"])
            continue

        # Second payment against an order that already settled.
        dup = by_ref.get(s["txn_ref"]) if s["txn_ref"] else None
        if dup is None:
            for m in matches:
                o = m["order"]
                gap_min = abs((s["dt"] - m["settlement"]["dt"]).total_seconds()) / 60.0
                # A genuine double-charge rides the same batch as the original,
                # minutes apart. Same amount days later is a different order's
                # money, not a duplicate.
                if (s["payment_mode"] == o["payment_mode"]
                        and gap_min <= 45
                        and abs(s["net_settled"] - m["settlement"]["net_settled"]) <= 0.50):
                    dup = m
                    break
        if dup is not None:
            claimed.add(s["settlement_id"])
            exceptions.append(_ex("DUPLICATE_SETTLEMENT", order=dup["order"], settlement=s,
                                  amount=s["net_settled"],
                                  detail=f"Order already settled via "
                                         f"{dup['settlement']['settlement_id']}."))
            audit.log(dup["order"]["order_id"], tier=5, rule="duplicate_scan",
                      outcome="DUPLICATE_SETTLEMENT", settlement_id=s["settlement_id"])
            continue

        exceptions.append(_ex("ORPHAN_SETTLEMENT", settlement=s, amount=s["net_settled"],
                              detail="No order in this batch explains this credit."))

    _ = matched_orders  # kept for readability of the duplicate scan above
    return exceptions
