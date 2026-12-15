"""Proves a paused case survives a full restart: start in one Python process, approve in another.

    python test_restart.py          (free: uses a fake model, writes two small files in a temp folder)
"""
import json
import os
import subprocess
import sys
import tempfile

START = r'''
import json, sys
import importlib
agent = None
for _n in ("agent", "agents"):
    try:
        agent = importlib.import_module(_n); break
    except ModuleNotFoundError as _e:
        if _e.name != _n: raise
from cases import load_cases
from db import new_db
from seed import seed
from test_approval import FixedLLM

folder = sys.argv[1]
case = load_cases()["TC01"]
conn = new_db(folder + "/bank.db")
ctx = seed(conn, case["setup"]); ctx["case_id"] = "TC01"
json.dump({"customer_id": ctx["customer_id"], "verified": ctx["verified"],
           "target": ctx["target_txn_id"]}, open(folder + "/ctx.json", "w"))
app = agent.build_approval_graph(conn, ctx, llm=FixedLLM("refund", transaction_id=ctx["target_txn_id"]),
                                 checkpointer=agent.sqlite_saver(folder + "/checkpoints.db"))
out = agent.start_case(app, "TC01", case["user_message"])
print(out["status"])
'''
REVIEW = r'''
import json, sys
from datetime import datetime
import importlib
agent = None
for _n in ("agent", "agents"):
    try:
        agent = importlib.import_module(_n); break
    except ModuleNotFoundError as _e:
        if _e.name != _n: raise
from db import new_db
from seed import NOW

folder = sys.argv[1]
saved = json.load(open(folder + "/ctx.json"))
conn = new_db(folder + "/bank.db")            # the same file, opened again
ctx = {"customer_id": saved["customer_id"], "verified": saved["verified"], "now": NOW, "case_id": "TC01"}
app = agent.build_approval_graph(conn, ctx, llm=None, checkpointer=agent.sqlite_saver(folder + "/checkpoints.db"))
out = agent.review_case(app, "TC01", True, "reviewer_1")
print(out["status"], conn.execute("SELECT COUNT(*), MIN(approved_by) FROM refunds").fetchone())
'''


def run(code, folder):
    r = subprocess.run([sys.executable, "-c", code, folder], capture_output=True, text=True, cwd=os.getcwd())
    if r.returncode:
        raise RuntimeError(r.stderr[-800:])
    return r.stdout.strip().splitlines()[-1]


def test_paused_case_survives_a_restart():
    with tempfile.TemporaryDirectory() as folder:
        assert run(START, folder) == "awaiting_approval"
        # the first Python process has now ended completely
        result = run(REVIEW, folder)
        assert result.startswith("refunded"), result
        assert "(1, 'reviewer_1')" in result, result


if __name__ == "__main__":
    try:
        test_paused_case_survives_a_restart()
        print("PASS  a paused case survives a full restart\n\n1/1 passed")
    except Exception as e:      # noqa: BLE001
        print(f"FAIL  {type(e).__name__}: {e}")
        