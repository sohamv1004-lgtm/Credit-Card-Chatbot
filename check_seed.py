"""Seeds every test case into a fresh database and checks the rows match the setup.

Run:  python check_seed.py            (looks for the JSON in eval/ or the current folder)
      python check_seed.py path/to/dispute_test_cases.json
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

from db import new_db
from seed import seed, NOW, iso


def find_json():
    if len(sys.argv) > 1:
        return Path(sys.argv[1])
    for p in ("eval/dispute_test_cases.json", "dispute_test_cases.json"):
        if Path(p).exists():
            return Path(p)
    sys.exit("Could not find dispute_test_cases.json - pass its path as an argument")


cases = json.load(open(find_json()))["cases"]
failures = 0
print(f"{'case':5} {'amt':>7} {'merchant':26} {'age':>4} {'same':>4} {'d90':>3} {'old':>3} {'ref':>3} {'open':>4} {'txns':>4}")

for case in cases:
    s = case["setup"]
    conn = new_db()
    ctx = seed(conn, s)
    q = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
    problems = []

    has_target = "merchant" in s and "amount" in s
    tid = ctx["target_txn_id"]
    age = same = None

    if has_target:
        row = conn.execute("SELECT amount, merchant, txn_time FROM transactions WHERE id=?", (tid,)).fetchone()
        age = (NOW - datetime.fromisoformat(row[2])).days
        expected_age = s.get("days_ago", s.get("refunded_days_ago", 20) + 5 if s.get("already_refunded") else 5)
        if age != expected_age:
            problems.append(f"age {age} != {expected_age}")
        if row[0] != s["amount"] or row[1] != s["merchant"]:
            problems.append("amount/merchant mismatch")

        same = q("SELECT COUNT(*) FROM transactions WHERE customer_id=1 AND merchant=?", s["merchant"])
        expected_same = 1 + max(s.get("same_merchant_prior_charges", 0),
                                1 if "twin_charge_gap_minutes" in s else 0)
        if same != expected_same:
            problems.append(f"same-merchant count {same} != {expected_same}")

        if "twin_charge_gap_minutes" in s:
            gap = q("SELECT (julianday(?) - julianday(txn_time)) * 1440 FROM transactions "
                    "WHERE customer_id=1 AND merchant=? AND id != ? ORDER BY txn_time DESC LIMIT 1",
                    row[2], s["merchant"], tid)
            if round(gap) != s["twin_charge_gap_minutes"]:
                problems.append(f"twin gap {round(gap)} != {s['twin_charge_gap_minutes']}")

    cutoff = iso(NOW - timedelta(days=90))
    d90 = q("SELECT COUNT(*) FROM disputes d JOIN transactions t ON t.id=d.transaction_id "
            "WHERE t.customer_id=1 AND d.created_at >= ? AND d.transaction_id IS NOT ?", cutoff, tid)
    old = q("SELECT COUNT(*) FROM disputes d JOIN transactions t ON t.id=d.transaction_id "
            "WHERE t.customer_id=1 AND d.created_at < ? AND d.transaction_id IS NOT ?", cutoff, tid)
    if d90 != s.get("prior_disputes_90d", 0):
        problems.append(f"disputes<=90d {d90} != {s.get('prior_disputes_90d', 0)}")
    if old != s.get("prior_disputes_older_than_90d", 0):
        problems.append(f"disputes>90d {old} != {s.get('prior_disputes_older_than_90d', 0)}")

    refunds = q("SELECT COUNT(*) FROM refunds")
    if refunds != (1 if s.get("already_refunded") else 0):
        problems.append(f"refund rows {refunds}")

    open_n = q("SELECT COUNT(*) FROM disputes WHERE status='open' AND transaction_id IS ?", tid)
    if open_n != (1 if s.get("open_dispute") else 0):
        problems.append(f"open disputes {open_n}")

    total = q("SELECT COUNT(*) FROM transactions WHERE customer_id=1")
    amt = s.get("amount", "-")
    print(f"{case['id']:5} {amt:>7} {s.get('merchant', '-')[:26]:26} {str(age) if age is not None else '-':>4} "
          f"{str(same) if same is not None else '-':>4} {d90:>3} {old:>3} {refunds:>3} {open_n:>4} {total:>4}"
          + ("   <-- " + "; ".join(problems) if problems else ""))
    failures += bool(problems)
    conn.close()

print()
print("ALL 50 CASES SEEDED CORRECTLY" if not failures and len(cases) == 50
      else f"{failures} case(s) have problems, {len(cases)} cases total")
