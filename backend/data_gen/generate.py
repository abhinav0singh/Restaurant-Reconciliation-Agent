"""
Synthetic batch generator.

Produces three artifacts per batch:

    orders.csv        what the billing/KOT system believes happened
    settlements.csv   what the gateway/bank actually paid out
    ground_truth.json the true label for every entity

The pipeline never reads ground_truth.json. Only evaluation/evaluate.py does.
That separation is what makes the reported precision and recall real numbers
rather than self-assessed ones.

Usage:
    python -m data_gen.generate --seed 42   --out data/dev     --orders 260
    python -m data_gen.generate --seed 1337 --out data/holdout --orders 280
"""

from __future__ import annotations

import argparse
import json
import random
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from . import config as C

GST_ON_FOOD = 0.05


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _weighted(rng: random.Random, mix: dict) -> str:
    return rng.choices(list(mix.keys()), weights=list(mix.values()), k=1)[0]


def _ref(rng: random.Random) -> str:
    return "TXN" + uuid.UUID(int=rng.getrandbits(128)).hex[:12].upper()


def _money(x: float) -> float:
    return round(x + 1e-9, 2)


def _fee_for(rng: random.Random, mode: str, gross: float, inflate: float = 1.0):
    lo, hi = C.FEE_BANDS[mode]
    # An overcharge is modelled relative to the band ceiling. Inflating a
    # random in-band rate would sometimes land back inside the band, which
    # would be an anomaly no honest detector could ever find.
    rate = (hi * inflate) if inflate > 1.0 else rng.uniform(lo, hi)
    fee = _money(gross * rate)
    tax = _money(fee * C.GST_ON_FEE)
    return fee, tax


# ---------------------------------------------------------------------------
# orders
# ---------------------------------------------------------------------------
def _build_orders(rng: random.Random, n: int, business_date: datetime) -> list[dict]:
    orders = []
    for i in range(n):
        hour = rng.randint(C.SERVICE_START_HOUR, C.SERVICE_END_HOUR)
        ts = business_date.replace(
            hour=hour, minute=rng.randint(0, 59), second=rng.randint(0, 59)
        )

        order_type = _weighted(rng, C.ORDER_TYPE_MIX)
        mode = _weighted(rng, C.PAYMENT_MODE_MIX)
        # Aggregator money only ever arrives against delivery orders.
        if mode == "aggregator":
            order_type = C.AGGREGATOR_ONLY_ORDER_TYPE
        elif order_type == C.AGGREGATOR_ONLY_ORDER_TYPE and rng.random() < 0.35:
            mode = "aggregator"

        line_items, gross = [], 0.0
        for _ in range(rng.randint(1, 5)):
            name, price = rng.choice(C.MENU)
            qty = rng.randint(1, 3)
            line_items.append(f"{name} x{qty}")
            gross += price * qty

        discount = 0.0
        if rng.random() < C.DISCOUNT_PROB:
            discount = _money(gross * rng.uniform(*C.DISCOUNT_RANGE))

        taxable = gross - discount
        net = _money(taxable * (1 + GST_ON_FOOD))

        status, marked_paid = "completed", True
        if rng.random() < C.VOID_RATE:
            status = rng.choice(["voided", "cancelled"])
            marked_paid = False

        has_ref = mode != "cash" and rng.random() < C.TXN_REF_PRESENT_PROB.get(mode, 0.0)

        orders.append(
            {
                "order_id": f"ORD-{business_date:%Y%m%d}-{i + 1:04d}",
                "timestamp": ts.isoformat(timespec="seconds"),
                "order_type": order_type,
                "items": "|".join(line_items),
                "gross_amount": _money(gross),
                "discount": discount,
                "net_amount": net,
                "payment_mode": mode,
                "txn_ref": _ref(rng) if has_ref else "",
                "marked_paid": marked_paid,
                "status": status,
                "_dt": ts,
            }
        )

    orders.sort(key=lambda o: o["_dt"])
    return orders


def _inject_ambiguity(rng: random.Random, orders: list[dict]) -> int:
    """Force same-amount, same-mode collisions inside a short window.

    Two tables ordering the same combo within the hour is ordinary restaurant
    life. With no reference on either payment, no rule can tell the two
    settlements apart -- which is precisely the case Tier 4 exists to handle.
    """
    pool = [
        o for o in orders
        if o["payment_mode"] not in ("cash",) and o["status"] == "completed"
        and o["marked_paid"]
    ]
    made = 0
    target = int(len(pool) * C.AMBIGUOUS_PAIR_RATE)
    rng.shuffle(pool)

    for a in list(pool):
        if made >= target:
            break
        partners = [
            b for b in pool
            if b is not a
            and b["payment_mode"] == a["payment_mode"]
            and abs((b["_dt"] - a["_dt"]).total_seconds()) < 5400
            and b.get("_ambiguous") is None
            and a.get("_ambiguous") is None
        ]
        if not partners:
            continue
        b = rng.choice(partners)
        b["net_amount"] = a["net_amount"]
        a["txn_ref"] = b["txn_ref"] = ""
        a["_ambiguous"] = b["_ambiguous"] = True
        made += 1
    return made


# ---------------------------------------------------------------------------
# settlements
# ---------------------------------------------------------------------------
def _settle_time(rng: random.Random, order_dt: datetime, force_lag: int | None = None):
    """Place a settlement inside its gateway batch.

    Real settlement batches largely preserve the order in which the
    transactions were taken, but not perfectly. Modelling that is what gives
    Tier 4 a genuine signal to exploit -- and the jitter is what stops that
    signal from being a giveaway.
    """
    lag = force_lag if force_lag is not None else _weighted(
        rng, {str(k): v for k, v in C.SETTLEMENT_LAG_DIST.items()}
    )
    lag = int(lag)

    if lag == 0:
        return order_dt + timedelta(minutes=rng.randint(20, 240)), lag

    service_min = (order_dt.hour - C.SERVICE_START_HOUR) * 60 + order_dt.minute
    span = max((C.SERVICE_END_HOUR - C.SERVICE_START_HOUR) * 60, 1)
    frac = min(max(service_min / span, 0.0), 1.0)

    base = (order_dt + timedelta(days=lag)).replace(
        hour=C.SETTLEMENT_BATCH_HOUR, minute=0, second=0
    )
    offset = frac * C.SETTLEMENT_BATCH_SPAN_MIN + rng.gauss(0, C.SETTLEMENT_BATCH_JITTER_MIN)
    return base + timedelta(minutes=offset), lag


def _make_settlement(
    rng: random.Random, seq: int, order: dict, business_date: datetime,
    *, gross_override: float | None = None, fee_inflate: float = 1.0,
    force_lag: int | None = None, force_ref: bool | None = None,
) -> dict:
    gross = gross_override if gross_override is not None else order["net_amount"]
    mode = order["payment_mode"]
    fee, tax = _fee_for(rng, mode, gross, inflate=fee_inflate)
    net = _money(gross - fee - tax)
    settled_at, _ = _settle_time(rng, order["_dt"], force_lag)

    ref = order["txn_ref"]
    if force_ref is False:
        ref = ""
    elif ref and rng.random() < 0.10:
        ref = ""  # gateway export dropped the reference

    net_only = rng.random() < C.NET_ONLY_SETTLEMENT_PROB

    return {
        "settlement_id": f"STL-{business_date:%Y%m%d}-{seq:04d}",
        "txn_ref": ref,
        "settled_at": settled_at.isoformat(timespec="seconds"),
        "gross_amount": "" if net_only else _money(gross),
        "fee": "" if net_only else fee,
        "tax_on_fee": "" if net_only else tax,
        "net_settled": net,
        "payment_mode": mode,
        "status": "settled",
    }


# ---------------------------------------------------------------------------
# batch
# ---------------------------------------------------------------------------
def generate_batch(seed: int, n_orders: int, business_date: datetime | None = None):
    rng = random.Random(seed)
    business_date = business_date or datetime(2026, 8, 21, 12, 0, 0)

    orders = _build_orders(rng, n_orders, business_date)
    _inject_ambiguity(rng, orders)

    eligible = [
        o for o in orders
        if o["payment_mode"] != "cash" and o["status"] == "completed" and o["marked_paid"]
    ]

    n_anom = int(len(eligible) * C.ANOMALY_RATE)
    victims = rng.sample(eligible, k=min(n_anom, len(eligible)))
    plan: dict[str, str] = {}
    for o in victims:
        plan[o["order_id"]] = _weighted(rng, C.ANOMALY_MIX)

    # VOIDED_BUT_SETTLED must act on a void, so promote a few clean voids.
    # A cash void can never appear on a settlement file, so it is not a
    # candidate for this anomaly.
    voids = [o for o in orders
             if o["status"] in ("voided", "cancelled") and o["payment_mode"] != "cash"]
    n_void_settled = sum(1 for v in plan.values() if v == "VOIDED_BUT_SETTLED")
    plan = {k: v for k, v in plan.items() if v != "VOIDED_BUT_SETTLED"}
    for o in rng.sample(voids, k=min(n_void_settled, len(voids))):
        o["marked_paid"] = True
        plan[o["order_id"]] = "VOIDED_BUT_SETTLED"

    settlements: list[dict] = []
    truth: list[dict] = []
    seq = 0

    for o in orders:
        label = plan.get(o["order_id"])
        settle_universe = (
            o["payment_mode"] != "cash" and o["status"] == "completed" and o["marked_paid"]
        )

        if label == "FAILED_BUT_MARKED_PAID":
            truth.append(_t("order", o["order_id"], label, None, True))
            continue

        if label == "VOIDED_BUT_SETTLED":
            seq += 1
            s = _make_settlement(rng, seq, o, business_date)
            settlements.append(s)
            truth.append(_t("order", o["order_id"], label, s["settlement_id"], True))
            truth.append(_t("settlement", s["settlement_id"], label, o["order_id"], True))
            continue

        if not settle_universe:
            reason = "CASH_NOT_EXPECTED" if o["payment_mode"] == "cash" else "VOID_NOT_EXPECTED"
            truth.append(_t("order", o["order_id"], reason, None, False))
            continue

        if label == "DELAYED_SETTLEMENT":
            seq += 1
            s = _make_settlement(rng, seq, o, business_date, force_lag=rng.choice([3, 4, 5]))
        elif label == "FEE_VARIANCE":
            seq += 1
            s = _make_settlement(rng, seq, o, business_date, fee_inflate=rng.uniform(1.35, 1.9))
        elif label == "AMOUNT_MISMATCH":
            o["txn_ref"] = o["txn_ref"] or _ref(rng)
            seq += 1
            drift = rng.choice([rng.uniform(0.82, 0.94), rng.uniform(1.06, 1.18)])
            s = _make_settlement(rng, seq, o, business_date,
                                 gross_override=_money(o["net_amount"] * drift),
                                 force_ref=True)
            s["txn_ref"] = o["txn_ref"]
        elif label == "PARTIAL_PAYMENT":
            o["txn_ref"] = o["txn_ref"] or _ref(rng)
            seq += 1
            s = _make_settlement(rng, seq, o, business_date,
                                 gross_override=_money(o["net_amount"] * rng.uniform(0.40, 0.70)),
                                 force_ref=True)
            s["txn_ref"] = o["txn_ref"]
        elif label == "DUPLICATE_SETTLEMENT":
            seq += 1
            s = _make_settlement(rng, seq, o, business_date)
            settlements.append(s)
            # Which member of an identical pair is "the duplicate" is arbitrary:
            # both carry the same reference and the same amount, minutes apart.
            # The finding belongs to the ORDER, so the pair members are marked
            # as not individually scoreable.
            truth.append(_t("settlement", s["settlement_id"],
                            "DUPLICATE_PAIR_MEMBER", o["order_id"], False))
            seq += 1
            dup = _make_settlement(rng, seq, o, business_date)
            dup["txn_ref"] = s["txn_ref"]
            # A genuine double-charge lands in the same batch, minutes apart.
            dup["settled_at"] = (
                datetime.fromisoformat(s["settled_at"]) + timedelta(minutes=rng.randint(2, 25))
            ).isoformat(timespec="seconds")
            settlements.append(dup)
            truth.append(_t("order", o["order_id"], label, s["settlement_id"], True))
            truth.append(_t("settlement", dup["settlement_id"],
                            "DUPLICATE_PAIR_MEMBER", o["order_id"], True))
            continue
        else:
            seq += 1
            s = _make_settlement(rng, seq, o, business_date)

        settlements.append(s)
        truth.append(_t("order", o["order_id"], label or "MATCHED", s["settlement_id"], bool(label)))
        truth.append(_t("settlement", s["settlement_id"],
                        label if label in ("FEE_VARIANCE", "AMOUNT_MISMATCH",
                                           "PARTIAL_PAYMENT", "DELAYED_SETTLEMENT")
                        else "MATCHED", o["order_id"], bool(label)))

    # Settlements belonging to no order in this batch.
    for _ in range(int(len(orders) * C.ORPHAN_SETTLEMENT_RATE)):
        seq += 1
        ghost = {
            "_dt": business_date.replace(hour=rng.randint(11, 22), minute=rng.randint(0, 59)),
            "net_amount": _money(rng.uniform(180, 1400)),
            "payment_mode": _weighted(rng, {"upi": 0.6, "card": 0.25, "wallet": 0.15}),
            "txn_ref": "",
        }
        s = _make_settlement(rng, seq, ghost, business_date)
        settlements.append(s)
        truth.append(_t("settlement", s["settlement_id"], "ORPHAN_SETTLEMENT", None, True))

    rng.shuffle(settlements)
    for o in orders:
        o.pop("_dt", None)
        o.pop("_ambiguous", None)

    return orders, settlements, truth


def _t(entity_type, entity_id, label, counterpart, injected):
    return {
        "entity_type": entity_type,
        "entity_id": entity_id,
        "true_label": label,
        "true_counterpart_id": counterpart,
        "injected": injected,
    }


# ---------------------------------------------------------------------------
def write_batch(out_dir: Path, orders, settlements, truth):
    import csv

    out_dir.mkdir(parents=True, exist_ok=True)

    with open(out_dir / "orders.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(orders[0].keys()))
        w.writeheader()
        w.writerows(orders)

    with open(out_dir / "settlements.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(settlements[0].keys()))
        w.writeheader()
        w.writerows(settlements)

    (out_dir / "ground_truth.json").write_text(json.dumps(truth, indent=2))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--orders", type=int, default=260)
    p.add_argument("--out", type=str, required=True)
    p.add_argument("--date", type=str, default="2026-08-21")
    a = p.parse_args()

    bd = datetime.fromisoformat(a.date).replace(hour=12)
    orders, settlements, truth = generate_batch(a.seed, a.orders, bd)
    write_batch(Path(a.out), orders, settlements, truth)

    injected = sum(1 for t in truth if t["injected"])
    print(f"seed={a.seed}  orders={len(orders)}  settlements={len(settlements)}  "
          f"injected_anomalies={injected}  ->  {a.out}")


if __name__ == "__main__":
    main()
