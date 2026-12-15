import sqlite3
from db import new_db

conn = new_db()

# 1. All 5 tables exist
tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
assert tables == {"customers", "transactions", "disputes", "refunds", "audit_log"}, tables

# 2. A second refund for the same transaction is blocked
conn.execute("INSERT INTO customers VALUES (1, 'Asha Rao', '4321')")
conn.execute("INSERT INTO transactions VALUES (1, 1, 'Netflix', 649, '2026-12-01T10:00:00', 'posted')")
conn.execute("INSERT INTO refunds VALUES (1, 1, 649, 'reviewer_1', '2026-12-02T10:00:00')")
try:
    conn.execute("INSERT INTO refunds VALUES (2, 1, 649, 'reviewer_1', '2026-12-02T11:00:00')")
    raise SystemExit("FAIL: second refund was allowed")
except sqlite3.IntegrityError:
    pass

# 3. A transaction for a customer who doesn't exist is blocked
try:
    conn.execute("INSERT INTO transactions VALUES (2, 999, 'X', 1, '2026-12-01T10:00:00', 'posted')")
    raise SystemExit("FAIL: unknown customer was allowed")
except sqlite3.IntegrityError:
    pass

print("All checks passed")
