"""Tiers 0-3: everything a rule can decide provably.

Design position: rules run before the model, always. A rule is free,
instant, deterministic and auditable. The model is invoked only where the
rules genuinely cannot separate two candidates -- see llm_reasoner.py.
"""

from __future__ import annotations

AMOUNT_TOL = 1.00          # rupees; covers rounding between systems
MAX_LAG_DAYS = 2           # gateway settlement window
EXTENDED_LAG_DAYS = 7      # how far the classifier looks for late money
Z_GATE = 3.0               # batch-position sanity gate for tiers 2-3
PARTIAL_MAX_RATIO = 0.75   # below this, an amount gap is a part-payment

FEE_BANDS = {
    "upi": (0.0000, 0.0020),
    "card": (0.0140, 0.0240),
    "wallet": (0.0160, 0.0260),
    "aggregator": (0.1600, 0.2500),
}
GST_ON_FEE = 0.18
FEE_DETECT_SLACK = 1.60    # widen the search band so overcharges still match


def expected_net_band(gross: float, mode: str) -> tuple[float, float]:
    """Rupees we expect to actually land, given the mode's fee band."""
    lo, hi = FEE_BANDS.get(mode, (0.0, 0.03))
    hi_eff = hi * FEE_DETECT_SLACK
    return (
        gross * (1 - hi_eff * (1 + GST_ON_FEE)) - AMOUNT_TOL,
        gross * (1 - lo * (1 + GST_ON_FEE)) + AMOUNT_TOL,
    )


def implied_fee_rate(order_net: float, s: dict) -> float | None:
    if not order_net:
        return None
    fee = s.get("fee")
    tax = s.get("tax_on_fee")
    if fee is not None:
        total = fee + (tax or 0.0)
    else:
        total = order_net - s["net_settled"]
    return (total / (1 + GST_ON_FEE)) / order_net


def lag_days(order, s) -> float:
    return (s["dt"] - order["dt"]).total_seconds() / 86400.0


def lag_calendar_days(order, s) -> int:
    """Settlement lag the way the industry counts it: T+1 means the next
    calendar day, not 24 hours later. A dinner order settling in the next
    afternoon's batch is 0.75 days apart on the clock but T+1 in every
    statement it will ever appear on."""
    return (s["dt"].date() - order["dt"].date()).days


# ---------------------------------------------------------------------------
# Tier 0 -- partition the universe
# ---------------------------------------------------------------------------
def partition(orders: list[dict]):
    """Split orders into what can settle, what must never settle, and voids.

    Cash is removed here on purpose. Cash never reaches a gateway, so counting
    cash orders as unmatched would inflate the exception list with rupees that
    were never missing. Getting this wrong is the single most common way a
    reconciliation report becomes dishonest.
    """
    eligible, not_expected, void_watch = [], [], []
    for o in orders:
        if o["payment_mode"] == "cash":
            not_expected.append((o, "CASH_NOT_EXPECTED"))
        elif o["status"] in ("voided", "cancelled"):
            # A void that was never marked paid is simply not expected to
            # settle. A void that WAS marked paid is suspicious: the customer
            # may have paid before the ticket was killed, so we keep watching
            # the settlement side for it.
            if o["marked_paid"]:
                void_watch.append(o)
            else:
                not_expected.append((o, "VOID_NOT_EXPECTED"))
        elif not o["marked_paid"]:
            not_expected.append((o, "UNPAID_NOT_EXPECTED"))
        else:
            eligible.append(o)
    return eligible, not_expected, void_watch


# ---------------------------------------------------------------------------
# candidate search
# ---------------------------------------------------------------------------
def _in_window(order, s, max_lag=MAX_LAG_DAYS) -> bool:
    return s["dt"] >= order["dt"] - __import__("datetime").timedelta(minutes=5) \
        and 0 <= lag_calendar_days(order, s) <= max_lag


def _position_ok(order, s, model, z_max=Z_GATE) -> bool:
    """Reject a candidate sitting implausibly far from where this gateway
    normally settles a payment taken at this time of day.

    Without this gate, an order whose payment genuinely failed will happily
    adopt some other order's settlement purely because the amounts collide --
    and that one bad match cascades into a false orphan and a missed loss."""
    if model is None or not getattr(model, "available", False):
        return True
    z = model.z_score(order, s)
    return z is None or z <= z_max


def candidates_by_gross(order, pool, max_lag=MAX_LAG_DAYS, model=None):
    """Tier 2: the settlement reports a gross equal to what we billed."""
    out = []
    for s in pool:
        if s["payment_mode"] != order["payment_mode"] or s["gross_amount"] is None:
            continue
        if abs(s["gross_amount"] - order["net_amount"]) > AMOUNT_TOL:
            continue
        if not _in_window(order, s, max_lag) or not _position_ok(order, s, model):
            continue
        out.append(s)
    return out


def candidates_by_fee_reversal(order, pool, max_lag=MAX_LAG_DAYS, model=None):
    """Tier 3: bank-statement rows -- only a net credit, no breakdown."""
    lo, hi = expected_net_band(order["net_amount"], order["payment_mode"])
    out = []
    for s in pool:
        if s["payment_mode"] != order["payment_mode"]:
            continue
        if not (lo <= s["net_settled"] <= hi):
            continue
        if not _in_window(order, s, max_lag) or not _position_ok(order, s, model):
            continue
        out.append(s)
    return out


# ---------------------------------------------------------------------------
# Tiers 1-3
# ---------------------------------------------------------------------------
def run_tier1(eligible: list[dict], settlements: list[dict], audit):
    """Reference equality. Independent of any model, so its output is the
    clean training signal the batch calibration is fitted on."""
    by_ref: dict[str, list[dict]] = {}
    for s in settlements:
        if s["txn_ref"]:
            by_ref.setdefault(s["txn_ref"], []).append(s)

    claimed: set[str] = set()
    matches, remaining, duplicates = [], [], []

    for o in eligible:
        hits = [s for s in by_ref.get(o["txn_ref"], []) if s["settlement_id"] not in claimed] \
            if o["txn_ref"] else []
        if hits:
            hits.sort(key=lambda h: h["dt"])
            s = hits[0]
            claimed.add(s["settlement_id"])
            matches.append({"order": o, "settlement": s, "tier": 1,
                            "rule": "reference_equality", "confidence": 1.0})
            audit.log(o["order_id"], tier=1, rule="reference_equality",
                      candidates=[h["settlement_id"] for h in hits],
                      outcome="matched", settlement_id=s["settlement_id"])

            # One payment reference cannot legitimately settle twice. Catching
            # it here is definitive, and it stops the second credit drifting
            # off to be adopted by an unrelated order of the same value.
            for extra in hits[1:]:
                claimed.add(extra["settlement_id"])
                duplicates.append({"order": o, "original": s, "duplicate": extra})
                audit.log(o["order_id"], tier=1, rule="repeated_reference",
                          candidates=[extra["settlement_id"]],
                          outcome="DUPLICATE_SETTLEMENT",
                          settlement_id=extra["settlement_id"])
        else:
            remaining.append(o)

    return matches, remaining, claimed, duplicates


def run_tiers_2_3(remaining, settlements, claimed, audit, model=None):
    """Amount-based matching, gated by the calibrated batch position.

    Returns (matches, ambiguous, unmatched).
    """
    matches, ambiguous, unmatched = [], [], []

    pool = [s for s in settlements if s["settlement_id"] not in claimed]
    still = []
    for o in remaining:
        cands = [s for s in candidates_by_gross(o, pool, model=model)
                 if s["settlement_id"] not in claimed]
        if len(cands) == 1:
            s = cands[0]
            claimed.add(s["settlement_id"])
            matches.append({"order": o, "settlement": s, "tier": 2,
                            "rule": "exact_gross_amount", "confidence": 0.98})
            audit.log(o["order_id"], tier=2, rule="exact_gross_amount",
                      candidates=[s["settlement_id"]], outcome="matched",
                      settlement_id=s["settlement_id"])
        elif len(cands) > 1:
            ambiguous.append({"order": o, "candidates": cands, "tier": 2})
        else:
            still.append(o)

    pool = [s for s in settlements if s["settlement_id"] not in claimed]
    for o in still:
        cands = [s for s in candidates_by_fee_reversal(o, pool, model=model)
                 if s["settlement_id"] not in claimed]
        if len(cands) == 1:
            s = cands[0]
            claimed.add(s["settlement_id"])
            matches.append({"order": o, "settlement": s, "tier": 3,
                            "rule": "fee_reversal", "confidence": 0.92})
            audit.log(o["order_id"], tier=3, rule="fee_reversal",
                      candidates=[s["settlement_id"]], outcome="matched",
                      settlement_id=s["settlement_id"])
        elif len(cands) > 1:
            ambiguous.append({"order": o, "candidates": cands, "tier": 3})
        else:
            unmatched.append(o)
            audit.log(o["order_id"], tier=3, rule="no_candidate",
                      candidates=[], outcome="unmatched")

    return matches, ambiguous, unmatched
