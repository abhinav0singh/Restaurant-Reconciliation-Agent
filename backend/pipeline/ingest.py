"""CSV ingest and normalisation.

Malformed input is a data problem, not a crash. Every row that cannot be
parsed is collected into `rejected` and surfaced in the run summary rather
than silently dropped -- a reconciliation tool that quietly discards rows is
worse than no tool at all.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime

ORDER_REQUIRED = ["order_id", "timestamp", "net_amount", "payment_mode"]
SETTLEMENT_REQUIRED = ["settlement_id", "settled_at", "net_settled", "payment_mode"]


def _f(v, default=None):
    if v is None:
        return default
    s = str(v).strip()
    if s == "" or s.lower() in ("none", "nan", "null"):
        return default
    try:
        return float(s)
    except ValueError:
        return default


def _b(v) -> bool:
    return str(v).strip().lower() in ("true", "1", "yes", "y", "paid")


def _dt(v):
    s = str(v).strip().replace("Z", "")
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M"):
        try:
            return datetime.fromisoformat(s) if fmt is None else datetime.strptime(s, fmt)
        except ValueError:
            continue
    raise ValueError(f"unparseable timestamp: {v!r}")


def _rows(raw: str | bytes):
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8-sig", errors="replace")
    return list(csv.DictReader(io.StringIO(raw)))


def load_orders(raw):
    out, rejected = [], []
    for i, r in enumerate(_rows(raw), start=2):
        try:
            missing = [c for c in ORDER_REQUIRED if not str(r.get(c, "")).strip()]
            if missing:
                raise ValueError(f"missing {', '.join(missing)}")
            out.append(
                {
                    "order_id": r["order_id"].strip(),
                    "dt": _dt(r["timestamp"]),
                    "order_type": (r.get("order_type") or "").strip() or "unknown",
                    "items": (r.get("items") or "").strip(),
                    "gross_amount": _f(r.get("gross_amount"), 0.0),
                    "discount": _f(r.get("discount"), 0.0),
                    "net_amount": _f(r["net_amount"], 0.0),
                    "payment_mode": r["payment_mode"].strip().lower(),
                    "txn_ref": (r.get("txn_ref") or "").strip(),
                    "marked_paid": _b(r.get("marked_paid", "true")),
                    "status": (r.get("status") or "completed").strip().lower(),
                }
            )
        except Exception as e:  # noqa: BLE001
            rejected.append({"line": i, "reason": str(e), "row": r})
    return out, rejected


def load_settlements(raw):
    out, rejected = [], []
    for i, r in enumerate(_rows(raw), start=2):
        try:
            missing = [c for c in SETTLEMENT_REQUIRED if not str(r.get(c, "")).strip()]
            if missing:
                raise ValueError(f"missing {', '.join(missing)}")
            out.append(
                {
                    "settlement_id": r["settlement_id"].strip(),
                    "txn_ref": (r.get("txn_ref") or "").strip(),
                    "dt": _dt(r["settled_at"]),
                    "gross_amount": _f(r.get("gross_amount")),  # None on bank-statement rows
                    "fee": _f(r.get("fee")),
                    "tax_on_fee": _f(r.get("tax_on_fee")),
                    "net_settled": _f(r["net_settled"], 0.0),
                    "payment_mode": r["payment_mode"].strip().lower(),
                    "status": (r.get("status") or "settled").strip().lower(),
                }
            )
        except Exception as e:  # noqa: BLE001
            rejected.append({"line": i, "reason": str(e), "row": r})
    return out, rejected
