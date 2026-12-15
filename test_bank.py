"""Checks the demo database built by seed_demo.py. Free: fake model, temporary file.

    python test_bank.py
"""
import tempfile
from datetime import datetime
from pathlib import Path

from langchain_core.messages import AIMessage

from rules import run_case_with_rules
from seed_demo import build

TODAY = datetime(2026, 12, 15, 12, 0, 0)


class RefundLLM:
    def __init__(self, txn_id=1): self.txn_id, self.n = txn_id, 0
    def bind_tools(self, tools, **kw): return self
    def invoke(self, messages, config=None):
        self.n += 1
        if self.n == 1:
            return AIMessage(content="", tool_calls=[{"name": "get_transactions", "args": {}, "id": "a"}])
        return AIMessage(content="", tool_calls=[{"name": "submit_decision", "id": "b", "args": {
            "decision": "escalate", "rule": "R9", "transaction_id": 0, "reply": "ok"}}])


def make():
    folder = tempfile.mkdtemp()
    conn, stories = build(str(Path(folder) / "bank.db"), TODAY)
    return conn, stories


def run_story(conn, stories, cid):
    msg = next(m for c, m, _ in stories if c == cid)
    ctx = {"customer_id": cid, "verified": True, "now": TODAY, "case_id": f"demo-{cid}"}
    return run_case_with_rules(msg, conn, ctx, llm=RefundLLM())


def test_size_and_shape():
    conn, stories = make()
    n_c = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
    n_t = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    assert n_c == 20 and 170 <= n_t <= 260, (n_c, n_t)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert len({r[0] for r in conn.execute("SELECT card_last4 FROM customers")}) == 20
    assert len(stories) == 9


def test_same_seed_gives_the_same_data():
    a, _ = make(); b, _ = make()
    q = "SELECT customer_id, merchant, amount, txn_time FROM transactions ORDER BY id"
    assert a.execute(q).fetchall() == b.execute(q).fetchall()


def test_code_rules_decide_the_four_mechanical_stories():
    conn, stories = make()
    expected = {3: ("reject", "R1"), 4: ("escalate", "R4"), 5: ("reject", "R8"), 6: ("reject", "R8")}
    for cid, want in expected.items():
        r = run_story(conn, stories, cid)
        assert (r["decision"], r["rule"]) == want and r["model_called"] is False, (cid, r["decision"], r["rule"])


def test_judgement_stories_go_to_the_model():
    conn, stories = make()
    for cid in (1, 2, 7, 8, 9):
        assert run_story(conn, stories, cid)["model_called"] is True, cid


def test_story_facts_are_in_the_database():
    conn, _ = make()
    q = lambda sql, *a: conn.execute(sql, a).fetchall()
    assert len(q("SELECT 1 FROM transactions WHERE customer_id=2 AND merchant='StreamFlix'")) == 6
    assert len(q("SELECT 1 FROM transactions WHERE customer_id=7 AND merchant='ElectroMart' AND amount=3500")) == 2
    assert len(q("SELECT 1 FROM disputes d JOIN transactions t ON t.id=d.transaction_id "
                 "WHERE t.customer_id=8 AND d.status='closed'")) == 3
    assert len(q("SELECT 1 FROM refunds r JOIN transactions t ON t.id=r.transaction_id WHERE t.customer_id=5")) == 1
    assert q("SELECT status FROM transactions WHERE customer_id=6 AND merchant='BookNest'") == [("disputed",)]


def test_customers_cannot_see_each_others_data():
    conn, stories = make()
    from tools import make_tools
    ctx = {"customer_id": 1, "verified": True, "now": TODAY, "case_id": "x"}
    rows = make_tools(conn, ctx)["get_transactions"](limit=50)["transactions"]
    mine = {r[0] for r in conn.execute("SELECT id FROM transactions WHERE customer_id=1")}
    assert {t["transaction_id"] for t in rows} == mine


def test_refuses_to_overwrite_an_existing_file():
    import subprocess, sys
    folder = tempfile.mkdtemp()
    p = str(Path(folder) / "bank.db")
    Path(p).write_text("keep me")
    r = subprocess.run([sys.executable, "seed_demo.py", "--path", p], capture_output=True, text=True)
    assert r.returncode != 0 and "already exists" in (r.stderr + r.stdout)
    assert Path(p).read_text() == "keep me"


if __name__ == "__main__":
    tests = [(n, f) for n, f in list(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn(); print(f"PASS  {name}")
        except Exception as e:      # noqa: BLE001
            failed += 1; print(f"FAIL  {name}\n      {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    