"""
Realism parameters for synthetic batch generation.

Every number here is a modelling decision, not an arbitrary constant. They are
grouped and commented so a reviewer can challenge any single assumption.
"""

# ---------------------------------------------------------------------------
# Payment economics (Indian restaurant reality, 2026)
# ---------------------------------------------------------------------------
# UPI P2M carries zero MDR, which is exactly why UPI reconciliation is hard:
# the amount arrives whole, with no order reference, so it can only be matched
# by amount + time. Cards and wallets carry a real MDR. Delivery aggregators
# take a large commission, which is where fee-reversal matching earns its keep.
FEE_BANDS = {
    "upi": (0.0000, 0.0020),
    "card": (0.0140, 0.0240),
    "wallet": (0.0160, 0.0260),
    "aggregator": (0.1600, 0.2500),
}

GST_ON_FEE = 0.18  # GST is levied on the gateway fee, not the order value

# Share of orders by payment mode. Cash is deliberately large: it never
# settles, and mishandling that fact is the most common way a naive
# reconciliation tool produces a dishonest exception list.
PAYMENT_MODE_MIX = {
    "cash": 0.32,
    "upi": 0.38,
    "card": 0.14,
    "wallet": 0.05,
    "aggregator": 0.11,
}

ORDER_TYPE_MIX = {"dine_in": 0.55, "takeaway": 0.22, "delivery": 0.23}

# Aggregator payments only ever arrive on delivery orders.
AGGREGATOR_ONLY_ORDER_TYPE = "delivery"

# ---------------------------------------------------------------------------
# Reference availability
# ---------------------------------------------------------------------------
# The core difficulty of the domain. A card settlement usually carries a
# reference back to the transaction; a UPI QR collection usually does not.
TXN_REF_PRESENT_PROB = {
    "upi": 0.40,
    "card": 0.90,
    "wallet": 0.75,
    "aggregator": 0.95,
}

# Share of settlement rows that arrive bank-statement style: net credit only,
# no gross and no fee breakdown. These can only be matched by reversing the
# expected fee, which is what Tier 3 exists for.
NET_ONLY_SETTLEMENT_PROB = 0.30

# ---------------------------------------------------------------------------
# Settlement timing
# ---------------------------------------------------------------------------
SETTLEMENT_LAG_DIST = {0: 0.15, 1: 0.70, 2: 0.15}  # days
SETTLEMENT_BATCH_HOUR = 14  # gateways settle in an afternoon batch
MAX_ACCEPTABLE_LAG_DAYS = 2  # beyond this, the money is late enough to flag

# ---------------------------------------------------------------------------
# Anomaly injection
# ---------------------------------------------------------------------------
# Share of settlement-eligible orders that carry an injected anomaly.
ANOMALY_RATE = 0.11

ANOMALY_MIX = {
    "FAILED_BUT_MARKED_PAID": 0.20,
    "DELAYED_SETTLEMENT": 0.18,
    "FEE_VARIANCE": 0.16,
    "DUPLICATE_SETTLEMENT": 0.11,
    "AMOUNT_MISMATCH": 0.13,
    "VOIDED_BUT_SETTLED": 0.08,
    "PARTIAL_PAYMENT": 0.14,
}

# Settlements belonging to no order in this batch (prior-day spillover or a
# manual bank credit). Expressed as a share of total orders.
ORPHAN_SETTLEMENT_RATE = 0.02

# Deliberately manufactured collisions: two orders, same amount, same mode,
# minutes apart, neither carrying a reference. Routine in a restaurant (two
# tables order the same combo) and unsolvable by rules alone.
AMBIGUOUS_PAIR_RATE = 0.06

# Share of orders voided or cancelled after being punched in.
VOID_RATE = 0.03

# ---------------------------------------------------------------------------
# Menu
# ---------------------------------------------------------------------------
MENU = [
    ("Paneer Butter Masala", 320), ("Dal Makhani", 260), ("Butter Naan", 60),
    ("Tandoori Roti", 35), ("Veg Biryani", 280), ("Chicken Biryani", 360),
    ("Paneer Tikka", 340), ("Chicken Tikka", 380), ("Masala Papad", 80),
    ("Jeera Rice", 180), ("Mixed Raita", 120), ("Gulab Jamun", 110),
    ("Fresh Lime Soda", 90), ("Masala Chai", 40), ("Cold Coffee", 150),
    ("Veg Manchurian", 240), ("Hakka Noodles", 220), ("Chilli Paneer", 290),
]

SERVICE_START_HOUR = 11
SERVICE_END_HOUR = 23

DISCOUNT_PROB = 0.18
DISCOUNT_RANGE = (0.05, 0.20)

# Settlement batches largely preserve transaction order. SPAN is how wide the
# batch is in wall-clock minutes; JITTER is how much that ordering is scrambled.
# Together they decide whether Tier 4 has a real signal or is guessing.
SETTLEMENT_BATCH_SPAN_MIN = 120
SETTLEMENT_BATCH_JITTER_MIN = 4.0
