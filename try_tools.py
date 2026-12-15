"""Seed one test case and print what each tool returns for it.

    python try_tools.py TC07
    python try_tools.py TC01 --refund      # also tries issue_refund twice
"""
import json
import sys

from cases import load_cases
from db import new_db
from seed import seed
from tools import make_tools

if len(sys.argv) < 2:
    sys.exit("Usage: python try_tools.py TC07 [--refund]")

case_id = sys.argv[1].upper()
case = load_cases()[case_id]
conn = new_db()
ctx = seed(conn, case["setup"])
ctx["case_id"] = case_id
tools = make_tools(conn, ctx)


def show(title, result):
    print(f"\n=== {title} ===")
    print(json.dumps(result, indent=2, default=str))


print(f"{case_id}: {case['user_message']}")
show("get_transactions()", tools["get_transactions"]())
show("get_dispute_history()", tools["get_dispute_history"]())
show("search_policy(<the customer's message>)", tools["search_policy"](case["user_message"]))

if "--refund" in sys.argv and ctx["target_txn_id"]:
    tid = ctx["target_txn_id"]
    show("issue_refund (first try)", tools["issue_refund"](tid, "reviewer_1"))
    show("issue_refund (second try, must fail)", tools["issue_refund"](tid, "reviewer_1"))
    rows = conn.execute("SELECT step, details FROM audit_log ORDER BY id").fetchall()
    show("audit_log", [{"step": r[0], "details": json.loads(r[1])} for r in rows])
    