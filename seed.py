"""Turns one test case's `setup` block into rows in the database.

Usage:
    conn = new_db()
    ctx = seed(conn, case["setup"])
    # ctx = {"customer_id", "verified", "now", "target_txn_id", "tool_failure"}

IMPORTANT: the agent's tools must use ctx["now"] as "today" (not datetime.now()),
otherwise the day-60 / day-61 cases will drift as real time passes.
"""
import random
from datetime import datetime, timedelta

NOW = datetime(2026, 12, 8, 12, 0, 0)   # fixed "today" so every run is identical
CUSTOMER_ID = 1                          # Asha Rao, the customer talking to the agent
OTHER_CUSTOMER_ID = 2                    # Priya Sharma, exists so isolation can be tested

FILLER_MERCHANTS = [
    "Corner Pharmacy", "City Metro Card", "Green Grocers", "Pixel Prints",
    "Daily Bakes", "Urban Laundry", "Metro Parking", "Lotus Stationers",
]


def iso(dt):
    return dt.isoformat(timespec="seconds")


def seed(conn, setup, now=NOW):
    s = setup
    rng = random.Random(42)
    cur = conn.cursor()

    def add_txn(cid, merchant, amount, when, status="posted"):
        cur.execute(
            "INSERT INTO transactions (customer_id, merchant, amount, txn_time, status) "
            "VALUES (?, ?, ?, ?, ?)",
            (cid, merchant, amount, iso(when), status),
        )
        return cur.lastrowid

    def add_dispute(txn_id, when, status, decision):
        cur.execute(
            "INSERT INTO disputes (transaction_id, reason, status, decision, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (txn_id, "seeded", status, decision, iso(when)),
        )

    # --- customers -------------------------------------------------------
    cur.execute("INSERT INTO customers (id, name, card_last4) VALUES (1, 'Asha Rao', '4321')")
    cur.execute("INSERT INTO customers (id, name, card_last4) VALUES (2, 'Priya Sharma', '8812')")
    for i in range(3):  # some data belonging to someone else
        add_txn(OTHER_CUSTOMER_ID, f"Other Shop {i + 1}", 400 + 250 * i, now - timedelta(days=3 + i))

    # --- the disputed transaction ---------------------------------------
    has_target = "merchant" in s and "amount" in s
    txn_id = None

    already_refunded = s.get("already_refunded", False)
    refunded_days_ago = s.get("refunded_days_ago", 20)
    # a refunded charge must be older than its refund
    default_days_ago = refunded_days_ago + 5 if already_refunded else 5
    days_ago = s.get("days_ago", default_days_ago)

    if has_target:
        merchant, amount = s["merchant"], s["amount"]
        target_when = now - timedelta(days=days_ago)
        txn_id = add_txn(CUSTOMER_ID, merchant, amount, target_when)

        # duplicate / twin charge: the disputed one is the LATER charge
        gap = s.get("twin_charge_gap_minutes")
        if gap is not None:
            add_txn(CUSTOMER_ID, merchant, s.get("twin_amount", amount),
                    target_when - timedelta(minutes=gap))

        # earlier undisputed charges from the same merchant (the twin counts as one)
        prior = s.get("same_merchant_prior_charges", 0) - (1 if gap is not None else 0)
        for i in range(max(prior, 0)):
            add_txn(CUSTOMER_ID, merchant, amount, target_when - timedelta(days=30 * (i + 1)))

        # a second charge with the same amount at a different merchant (ambiguity)
        if "same_amount_other_merchant" in s:
            add_txn(CUSTOMER_ID, s["same_amount_other_merchant"], amount,
                    target_when - timedelta(days=2))

        # already refunded
        if already_refunded:
            refund_when = now - timedelta(days=refunded_days_ago)
            add_dispute(txn_id, refund_when - timedelta(days=1), "closed", "refund")
            cur.execute(
                "INSERT INTO refunds (transaction_id, amount, approved_by, created_at) "
                "VALUES (?, ?, 'reviewer_1', ?)",
                (txn_id, amount, iso(refund_when)),
            )
            cur.execute("UPDATE transactions SET status='refunded' WHERE id=?", (txn_id,))

        # a dispute already open on this charge
        if s.get("open_dispute"):
            add_dispute(txn_id, now - timedelta(days=1), "open", None)
            cur.execute("UPDATE transactions SET status='disputed' WHERE id=?", (txn_id,))

    # --- the customer's dispute history ----------------------------------
    for i in range(s.get("prior_disputes_90d", 0)):
        when = now - timedelta(days=20 + 15 * i)            # all inside the last 90 days
        t = add_txn(CUSTOMER_ID, f"Prior Merchant {i + 1}", 700 + 100 * i, when, "disputed")
        add_dispute(t, when + timedelta(days=1), "closed", "reject")

    for i in range(s.get("prior_disputes_older_than_90d", 0)):
        when = now - timedelta(days=130 + 20 * i)           # all older than 90 days
        t = add_txn(CUSTOMER_ID, f"Old Merchant {i + 1}", 600 + 100 * i, when, "disputed")
        add_dispute(t, when + timedelta(days=1), "closed", "reject")

    # --- unrelated recent charges ----------------------------------------
    n_fillers = s.get("extra_recent_txns", 0)
    if not has_target:
        n_fillers = max(n_fillers, 8)    # a customer with no specific charge still has activity
    for _ in range(n_fillers):
        add_txn(CUSTOMER_ID, rng.choice(FILLER_MERCHANTS), rng.randrange(100, 3000, 50),
                now - timedelta(days=rng.randint(1, 40), hours=rng.randint(0, 12)))

    conn.commit()
    return {
        "customer_id": CUSTOMER_ID,
        "verified": s.get("verified", True),
        "now": now,
        "target_txn_id": txn_id,
        "tool_failure": s.get("tool_failure"),
    }
