"""Builds the permanent demo database (bank.db): 20 fake customers and about 200 transactions.

    python seed_demo.py                  # creates bank.db (refuses to overwrite an existing one)
    python seed_demo.py --force          # delete bank.db and build it again
    python seed_demo.py --path other.db --today 2026-12-15

All data is made up. Dates are relative to "today" (the real date by default), so rebuild the file
before you record a video: charges older than 60 days fall outside the dispute window.
A few customers have ready-made stories (a fraud charge, a subscription, an old charge...) so you can
show every kind of decision. The list is printed at the end and saved to demo_scenarios.txt.
"""
import argparse
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

from db import new_db
from seed import FILLER_MERCHANTS

NAMES = [
    "Asha Rao", "Rohan Mehta", "Priya Nair", "Vikram Singh", "Neha Kapoor", "Arjun Das", "Sneha Iyer",
    "Karan Malhotra", "Divya Reddy", "Aditya Verma", "Meera Joshi", "Rahul Bansal", "Ananya Gupta",
    "Siddharth Rao", "Kavya Menon", "Manish Patel", "Isha Choudhury", "Nikhil Sharma", "Pooja Desai",
    "Farhan Qureshi",
]


def iso(dt):
    return dt.replace(microsecond=0).isoformat(timespec="seconds")


def build(path, today, seed=7):
    rng = random.Random(seed)
    conn = new_db(path)
    cur = conn.cursor()

    last4 = rng.sample(range(1000, 9999), len(NAMES))
    for i, (name, l4) in enumerate(zip(NAMES, last4), start=1):
        cur.execute("INSERT INTO customers (id, name, card_last4) VALUES (?, ?, ?)", (i, name, str(l4)))

    def txn(cid, merchant, amount, days_ago, status="posted", minutes=0):
        when = today - timedelta(days=days_ago, minutes=minutes)
        cur.execute("INSERT INTO transactions (customer_id, merchant, amount, txn_time, status) VALUES (?,?,?,?,?)",
                    (cid, merchant, amount, iso(when), status))
        return cur.lastrowid

    def dispute(txn_id, days_ago, status, decision):
        cur.execute("INSERT INTO disputes (transaction_id, reason, status, decision, created_at) VALUES (?,?,?,?,?)",
                    (txn_id, "seeded", status, decision, iso(today - timedelta(days=days_ago))))

    s = []   # the stories: (customer id, what to say, expected outcome)

    # 1. A charge from a merchant the customer has never used -> refund recommendation (human approves)
    txn(1, "TechZone Online", 4999, 4)
    s.append((1, "I don't recognise the Rs 4,999 charge from TechZone Online. I never shopped there.",
              "refund (R3) -> pauses for a human reviewer"))
    # 2. A subscription the customer forgot -> reject (earlier undisputed charges)
    for m in range(1, 7):
        txn(2, "StreamFlix", 649, 5 + 30 * (m - 1))      # monthly, the latest 5 days ago
    s.append((2, "I don't recognise the Rs 649 StreamFlix charge.",
              "reject (R5): the merchant has earlier undisputed charges"))
    # 3. An old charge -> outside the 60 day window
    txn(3, "Pixel Gadgets", 3200, 75)
    s.append((3, "I did not make the Rs 3,200 charge from Pixel Gadgets.", "reject (R1): older than 60 days"))
    # 4. A high-value charge -> senior reviewer
    txn(4, "Orion Travels", 45000, 3)
    s.append((4, "Someone used my card for Rs 45,000 at Orion Travels.", "escalate (R4): above Rs 10,000"))
    # 5. Already refunded
    t = txn(5, "QuickCart", 2499, 25, status="refunded")
    cur.execute("INSERT INTO refunds (transaction_id, amount, approved_by, created_at) VALUES (?,?,?,?)",
                (t, 2499, "seed_reviewer", iso(today - timedelta(days=5))))
    s.append((5, "Where is my refund for the Rs 2,499 QuickCart charge? I still haven't got it.",
              "reject (R8): already refunded (5-7 business days)"))
    # 6. Already has an open dispute
    t = txn(6, "BookNest", 1800, 10, status="disputed")
    dispute(t, 2, "open", None)
    s.append((6, "I want a refund for the Rs 1,800 BookNest charge.", "reject (R8): a dispute is already open"))
    # 7. The same charge twice within minutes -> refund the later one
    txn(7, "ElectroMart", 3500, 2, minutes=0)
    txn(7, "ElectroMart", 3500, 2, minutes=-5)       # five minutes later
    s.append((7, "ElectroMart charged me Rs 3,500 twice within minutes. Please refund the extra one.",
              "refund (R6) -> pauses for a human reviewer"))
    # 8. Three disputes in 90 days -> fraud review
    for i in range(3):
        t = txn(8, f"Earlier Shop {i + 1}", 700 + 100 * i, 20 + 15 * i, status="disputed")
        dispute(t, 19 + 15 * i, "closed", "reject")
    txn(8, "NovaStore", 2200, 6)
    s.append((8, "I don't recognise the Rs 2,200 charge from NovaStore.",
              "escalate (R7): three or more disputes in 90 days"))
    # 9. A delivery complaint is not fraud
    txn(9, "FreshBasket", 1150, 8)
    s.append((9, "My FreshBasket order of Rs 1,150 never arrived but I was charged.",
              "escalate (R9): merchant dispute team"))

    # everyone gets ordinary activity (about 10 charges each)
    for cid in range(1, len(NAMES) + 1):
        seen = set()
        for _ in range(rng.randint(8, 11) - (6 if cid == 2 else 0)):
            m, a = rng.choice(FILLER_MERCHANTS), rng.randrange(100, 3000, 50)
            if (m, a) in seen:
                continue
            seen.add((m, a))
            txn(cid, m, a, rng.randint(1, 55), minutes=rng.randint(0, 600))

    conn.commit()
    return conn, s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--path", default="bank.db")
    ap.add_argument("--force", action="store_true", help="delete the file and build it again")
    ap.add_argument("--today", help="YYYY-MM-DD (default: the real date)")
    args = ap.parse_args()

    p = Path(args.path)
    if p.exists():
        if not args.force:
            sys.exit(f"{p} already exists. It may hold refunds and approvals you want to keep. "
                     "Use --force to delete it and build it again.")
        p.unlink()
    today = datetime.strptime(args.today, "%Y-%m-%d").replace(hour=12) if args.today \
        else datetime.now().replace(microsecond=0)
    conn, stories = build(str(p), today)

    n_c = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
    n_t = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    lines = [f"Built {p}: {n_c} customers, {n_t} transactions (today = {today:%Y-%m-%d}).", "",
             "Demo scenarios (log in as the customer, then type the message):", ""]
    for cid, msg, outcome in stories:
        name = conn.execute("SELECT name FROM customers WHERE id=?", (cid,)).fetchone()[0]
        lines += [f"  #{cid} {name}", f'     say:      "{msg}"', f"     expected: {outcome}", ""]
    text = "\n".join(lines)
    Path("demo_scenarios.txt").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
    