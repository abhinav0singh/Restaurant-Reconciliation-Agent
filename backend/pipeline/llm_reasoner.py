"""Tier 4: resolve genuinely ambiguous matches.

Reached only when tiers 1-3 produced more than one plausible settlement for
one order -- typically two tables paying the same amount within the same hour
with no reference on either payment. No rule can separate those. A human
would weigh how close each payment is in time, whether the fee looks right
for the mode, and whether one of the candidates is better explained by some
other order. That is the judgement this tier makes.

Two guarantees matter more than accuracy here:

1. The model may only choose from the candidate set it was given. Its answer
   is validated against that set; a hallucinated id is discarded.
2. Abstention is a correct outcome, not a failure. Below the confidence
   floor the case is routed to a human as AMBIGUOUS_UNRESOLVED. In finance,
   a flagged unknown beats a confident guess.

With no API key present the tier still runs, using the documented heuristic
below, so the pipeline is reproducible by a reviewer who has no key.
"""

from __future__ import annotations

import json
import os

from .calibration import BatchModel
from .deterministic import GST_ON_FEE, FEE_BANDS, implied_fee_rate, lag_days

CONFIDENCE_FLOOR = 0.70
MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
API_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"

SYSTEM = """You reconcile restaurant payments. You are given one order and \
several candidate settlements that a rule engine could not separate.

Choose the single settlement most likely to correspond to the order, or \
abstain. Weigh: closeness in time (a payment normally settles in the next \
gateway batch), whether the implied fee matches the payment mode's usual \
band, and whether a candidate is better explained by a different order.

Reply with JSON only, no prose, no markdown fence:
{"chosen_settlement_id": "<id or null>", "confidence": <0.0-1.0>, \
"reasoning": "<one sentence>", "abstain": <true|false>}

Abstain when the candidates are genuinely indistinguishable. An honest \
abstention is better than a confident guess."""


# ---------------------------------------------------------------------------
def _context(order: dict, candidates: list[dict], model: BatchModel | None = None) -> str:
    lo, hi = FEE_BANDS.get(order["payment_mode"], (0.0, 0.03))
    lines = [
        "ORDER",
        f"  id={order['order_id']} time={order['dt'].isoformat()} "
        f"amount={order['net_amount']:.2f} mode={order['payment_mode']} "
        f"type={order['order_type']}",
        f"  usual fee band for this mode: {lo * 100:.2f}%-{hi * 100:.2f}% "
        f"(plus {GST_ON_FEE * 100:.0f}% GST on the fee)",
        "",
    ]
    if model is not None and model.available:
        lag_int = int(round(lag_days(order, candidates[0]))) if candidates else 1
        lines += [
            "BATCH CALIBRATION (fitted on this batch's certain, reference-matched pairs)",
            f"  a payment taken at this time of day usually settles around "
            f"{model.expected_window(order, max(lag_int, 1))}",
            "  batch_z below = distance from that expectation, in batch standard deviations",
            "",
        ]
    lines.append("CANDIDATE SETTLEMENTS")
    for s in candidates:
        rate = implied_fee_rate(order["net_amount"], s)
        gross_txt = "n/a" if s["gross_amount"] is None else format(s["gross_amount"], ".2f")
        fee_txt = "n/a" if rate is None else format(rate * 100, ".2f") + "%"
        z = model.z_score(order, s) if model is not None else None
        z_txt = "n/a" if z is None else format(z, ".2f")
        lines.append(
            f"  id={s['settlement_id']} settled={s['dt'].isoformat()} "
            f"net={s['net_settled']:.2f} gross={gross_txt} "
            f"mode={s['payment_mode']} lag={lag_days(order, s):.2f}d "
            f"implied_fee={fee_txt} batch_z={z_txt}"
        )
    return "\n".join(lines)


def _call_api(order, candidates, api_key, model=None):
    import requests

    r = requests.post(
        API_URL,
        params={"key": api_key},
        headers={"content-type": "application/json"},
        json={
            "system_instruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": _context(order, candidates, model)}]}],
            "generationConfig": {
                "temperature": 0,
                "maxOutputTokens": 300,
                "responseMimeType": "application/json",
            },
        },
        timeout=30,
    )
    r.raise_for_status()
    parts = r.json()["candidates"][0]["content"]["parts"]
    text = "".join(p.get("text", "") for p in parts)
    text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    return json.loads(text)


# ---------------------------------------------------------------------------
def _heuristic(order, candidates, model: BatchModel | None = None):
    """Deterministic resolver, and the baseline the model is measured against.

    Cost per candidate combines how far it sits from the calibrated batch
    position and how far its implied fee sits outside the mode's band. If the
    best two candidates are not clearly separated, abstain.
    """
    lo, hi = FEE_BANDS.get(order["payment_mode"], (0.0, 0.03))
    scored, used_calibration = [], False

    for s in candidates:
        z = model.z_score(order, s) if model is not None else None
        if z is not None:
            used_calibration = True
            pos_pen = min(z / 3.0, 1.0)
        else:
            pos_pen = min(max(lag_days(order, s), 0.0) / 3.0, 1.0)

        rate = implied_fee_rate(order["net_amount"], s) or 0.0
        fee_pen = 0.0
        if rate > hi:
            fee_pen = min((rate - hi) / max(hi, 0.01), 1.0)
        elif rate < lo:
            fee_pen = min((lo - rate) / max(lo, 0.01), 1.0)

        scored.append((0.80 * pos_pen + 0.20 * fee_pen, s, z))

    scored.sort(key=lambda t: t[0])
    best = scored[0]
    second = scored[1] if len(scored) > 1 else None
    margin = (second[0] - best[0]) if second else 1.0

    if margin < 0.08:
        return {
            "chosen_settlement_id": None,
            "confidence": round(min(0.4 + margin * 2, 0.69), 2),
            "reasoning": "Candidates sit equally close to the expected batch position; "
                         "nothing separates them.",
            "abstain": True,
        }

    confidence = round(min(0.70 + margin * 1.2, 0.96), 2)
    if used_calibration and best[2] is not None:
        why = (f"Sits {best[2]:.1f} batch standard deviations from where a payment taken at "
               f"{order['dt']:%H:%M} normally settles, against {second[2]:.1f} for the next "
               f"best candidate." if second and second[2] is not None else
               f"Sits {best[2]:.1f} batch standard deviations from the expected position.")
    else:
        why = (f"Closest settlement ({lag_days(order, best[1]):.2f}d) with a fee inside the "
               f"expected band for {order['payment_mode']}.")

    return {
        "chosen_settlement_id": best[1]["settlement_id"],
        "confidence": confidence,
        "reasoning": why,
        "abstain": False,
    }


# ---------------------------------------------------------------------------
def resolve_ambiguous(cases: list[dict], claimed: set[str], audit,
                      model: BatchModel | None = None):
    """Resolve each ambiguous case, or route it to human review."""
    api_key = os.getenv("GEMINI_API_KEY")
    matches, unresolved = [], []
    llm_calls = 0

    for case in cases:
        o = case["order"]
        cands = [s for s in case["candidates"] if s["settlement_id"] not in claimed]

        if not cands:
            unresolved.append({"order": o, "candidates": []})
            audit.log(o["order_id"], tier=4, rule="candidates_taken",
                      candidates=[], outcome="unresolved")
            continue

        if len(cands) == 1:  # the collision dissolved as others were claimed
            s = cands[0]
            claimed.add(s["settlement_id"])
            matches.append({"order": o, "settlement": s, "tier": 4,
                            "rule": "collision_resolved_by_elimination",
                            "confidence": 0.90, "llm": False})
            audit.log(o["order_id"], tier=4, rule="collision_resolved_by_elimination",
                      candidates=[s["settlement_id"]], outcome="matched",
                      settlement_id=s["settlement_id"])
            continue

        verdict, source = None, "heuristic"
        if api_key:
            try:
                verdict = _call_api(o, cands, api_key, model)
                source = "llm"
                llm_calls += 1
            except Exception as e:  # noqa: BLE001
                audit.log(o["order_id"], tier=4, rule="llm_error",
                          candidates=[c["settlement_id"] for c in cands],
                          outcome="fallback", note=str(e)[:160])
        if verdict is None:
            verdict = _heuristic(o, cands, model)

        chosen = verdict.get("chosen_settlement_id")
        valid_ids = {c["settlement_id"] for c in cands}

        # The model may only pick from what it was shown.
        if chosen and chosen not in valid_ids:
            audit.log(o["order_id"], tier=4, rule="invalid_selection_discarded",
                      candidates=list(valid_ids), outcome="unresolved", note=str(chosen))
            chosen = None
            verdict["abstain"] = True

        conf = float(verdict.get("confidence") or 0.0)

        if verdict.get("abstain") or not chosen or conf < CONFIDENCE_FLOOR:
            unresolved.append({"order": o, "candidates": cands})
            audit.log(o["order_id"], tier=4, rule=f"{source}_abstained",
                      candidates=list(valid_ids), outcome="unresolved",
                      confidence=conf, note=verdict.get("reasoning", "")[:200])
            continue

        s = next(c for c in cands if c["settlement_id"] == chosen)
        claimed.add(s["settlement_id"])
        matches.append({"order": o, "settlement": s, "tier": 4,
                        "rule": f"{source}_resolution", "confidence": conf,
                        "llm": source == "llm",
                        "reasoning": verdict.get("reasoning", "")})
        audit.log(o["order_id"], tier=4, rule=f"{source}_resolution",
                  candidates=list(valid_ids), outcome="matched",
                  settlement_id=s["settlement_id"], confidence=conf,
                  note=verdict.get("reasoning", "")[:200])

    return matches, unresolved, {
        "llm_calls": llm_calls,
        "mode": "llm" if api_key else "heuristic",
        "cases": len(cases),
        "calibration": model.describe() if model is not None and model.available
        else {"fitted_lags": [], "residual_std_minutes": {}},
    }
