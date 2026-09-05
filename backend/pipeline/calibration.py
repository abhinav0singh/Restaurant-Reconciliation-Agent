"""Learn how this gateway lays out its settlement batches.

A settlement batch is not a random pile. Gateways largely settle in the order
the transactions were taken, so a payment from the dinner rush lands later in
the batch than one from lunch. That ordering is never exact, which is why it
cannot simply be a matching rule.

The useful move: the matches we are already certain about -- the ones tied by
reference -- tell us where in the batch a given time of day tends to land. We
fit that relationship on the certain matches, then use it as evidence on the
ambiguous ones. The batch teaches us how to read the batch.

Fitted per lag-day, because a T+1 batch and a T+2 batch behave differently.
"""

from __future__ import annotations

import statistics
from datetime import timedelta

MIN_POINTS = 8          # below this, the fit is noise
MIN_RESIDUAL_STD = 2.0  # minutes; never claim more precision than a batch has
BATCH_HOUR = 14


def _batch_base(order_dt, lag_days_int: int):
    return (order_dt + timedelta(days=lag_days_int)).replace(
        hour=BATCH_HOUR, minute=0, second=0, microsecond=0
    )


def _x(order) -> float:
    """Minutes into the trading day."""
    return order["dt"].hour * 60 + order["dt"].minute


def _y(order, settlement, lag_int: int) -> float:
    """Minutes into the settlement batch."""
    return (settlement["dt"] - _batch_base(order["dt"], lag_int)).total_seconds() / 60.0


class BatchModel:
    """Per-lag linear fit of batch position against time of day."""

    def __init__(self):
        self.fits: dict[int, tuple[float, float, float]] = {}  # lag -> (slope, intercept, resid_std)

    @property
    def available(self) -> bool:
        return bool(self.fits)

    def fit(self, matches: list[dict]) -> "BatchModel":
        buckets: dict[int, list[tuple[float, float]]] = {}
        for m in matches:
            if m.get("tier") not in (1, 2, 3):
                continue
            o, s = m["order"], m["settlement"]
            lag = (s["dt"] - o["dt"]).total_seconds() / 86400.0
            if lag < 0.2:            # same-day settlements follow no batch
                continue
            lag_int = int(round(lag))
            if lag_int < 1:
                continue
            buckets.setdefault(lag_int, []).append((_x(o), _y(o, s, lag_int)))

        for lag_int, pts in buckets.items():
            if len(pts) < MIN_POINTS:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            mx, my = statistics.fmean(xs), statistics.fmean(ys)
            den = sum((x - mx) ** 2 for x in xs)
            if den <= 0:
                continue
            slope = sum((x - mx) * (y - my) for x, y in pts) / den
            intercept = my - slope * mx
            resid = [y - (slope * x + intercept) for x, y in pts]
            std = statistics.pstdev(resid) if len(resid) > 1 else MIN_RESIDUAL_STD
            self.fits[lag_int] = (slope, intercept, max(std, MIN_RESIDUAL_STD))
        return self

    def z_score(self, order, settlement) -> float | None:
        """How many batch-standard-deviations away this settlement sits from
        where an order at this time of day is expected to land."""
        lag = (settlement["dt"] - order["dt"]).total_seconds() / 86400.0
        lag_int = int(round(lag))
        fit = self.fits.get(lag_int)
        if fit is None or lag < 0.2:
            return None
        slope, intercept, std = fit
        predicted = slope * _x(order) + intercept
        return abs(_y(order, settlement, lag_int) - predicted) / std

    def expected_window(self, order, lag_int: int) -> str:
        fit = self.fits.get(lag_int)
        if fit is None:
            return "unknown"
        slope, intercept, std = fit
        predicted = slope * _x(order) + intercept
        base = _batch_base(order["dt"], lag_int)
        lo = base + timedelta(minutes=predicted - std)
        hi = base + timedelta(minutes=predicted + std)
        return f"{lo:%H:%M}-{hi:%H:%M} on {lo:%Y-%m-%d}"

    def describe(self) -> dict:
        return {
            "fitted_lags": sorted(self.fits),
            "residual_std_minutes": {k: round(v[2], 2) for k, v in sorted(self.fits.items())},
        }
