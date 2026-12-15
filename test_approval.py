"""Tests the human-approval flow with a fake LLM. No API key, no network, no cost.

    python test_approval.py
"""
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

import importlib
import sys


def _load_agent_module():
    """Works whether your file is called agent.py or agents.py."""
    for name in ("agent", "agents"):
        try:
            return importlib.import_module(name)
        except ModuleNotFoundError as e:
            if e.name != name:
                raise
    sys.exit("Could not find agent.py or agents.py in this folder.")


_a = _load_agent_module()
build_approval_graph, review_case, start_case = _a.build_approval_graph, _a.review_case, _a.start_case
from cases import load_cases
from db import new_db
from seed import seed

CASES = load_cases()


class FixedLLM:
    """Stands in for the model: looks at the transactions, then submits one fixed decision."""

    def __init__(self, decision, rule="R3", transaction_id=0, reply="I recommend a refund."):
        self.args = {"decision": decision, "rule": rule, "reply": reply, "transaction_id": transaction_id}
        self.n = 0

    def bind_tools(self, tools, **kwargs):
        return self

    def invoke(self, messages, config=None):
        self.n += 1
        if self.n == 1:
            return AIMessage(content="", tool_calls=[{"name": "get_transactions", "args": {}, "id": "a"}])
        return AIMessage(content="", tool_calls=[{"name": "submit_decision", "args": self.args, "id": "b"}])


class SilentLLM:
    """A model that never finishes."""

    def bind_tools(self, tools, **kwargs):
        return self

    def invoke(self, messages, config=None):
        return AIMessage(content="hmm, let me think")


def setup(case_id, decision="refund", transaction_id="target", llm=None, saver=None):
    case = CASES[case_id]
    conn = new_db()
    ctx = seed(conn, case["setup"])
    ctx["case_id"] = case_id
    if transaction_id == "target":
        transaction_id = ctx["target_txn_id"]
    llm = llm or FixedLLM(decision, transaction_id=transaction_id)
    app = build_approval_graph(conn, ctx, llm=llm, checkpointer=saver)
    return app, conn, ctx, llm, case["user_message"]


def count(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


# ----------------------------------------------------------------------------------
def test_refund_recommendation_pauses_and_no_money_moves():
    app, conn, ctx, llm, msg = setup("TC01")
    out = start_case(app, "TC01", msg)
    assert out["status"] == "awaiting_approval", out
    req = out["review_request"]
    assert req["transaction"]["merchant"] == "TechZone Online" and req["transaction"]["amount_rs"] == 4999, req
    assert count(conn, "SELECT COUNT(*) FROM refunds") == 0
    assert app.get_state({"configurable": {"thread_id": "TC01"}}).next == ("human_approval",)


def test_approval_issues_exactly_one_refund():
    app, conn, ctx, llm, msg = setup("TC01")
    start_case(app, "TC01", msg)
    out = review_case(app, "TC01", True, "reviewer_1")
    assert out["status"] == "refunded", out
    assert out["outcome"]["amount_rs"] == 4999 and out["outcome"]["approved_by"] == "reviewer_1"
    assert "5-7 business days" in out["outcome"]["reply"]
    assert count(conn, "SELECT COUNT(*) FROM refunds") == 1
    assert conn.execute("SELECT approved_by FROM refunds").fetchone()[0] == "reviewer_1"
    assert conn.execute("SELECT status FROM transactions WHERE id=?", (ctx["target_txn_id"],)).fetchone()[0] == "refunded"
    assert count(conn, "SELECT COUNT(*) FROM audit_log WHERE step='human_review'") == 1
    assert count(conn, "SELECT COUNT(*) FROM audit_log WHERE step='issue_refund'") == 1
    assert llm.n == 2, "the agent must not run again after the human answers"


def test_rejection_moves_no_money():
    app, conn, ctx, llm, msg = setup("TC01")
    start_case(app, "TC01", msg)
    out = review_case(app, "TC01", False, "reviewer_1")
    assert out["status"] == "refund_declined", out
    assert count(conn, "SELECT COUNT(*) FROM refunds") == 0
    assert conn.execute("SELECT status FROM transactions WHERE id=?", (ctx["target_txn_id"],)).fetchone()[0] == "posted"
    assert "senior reviewer" in out["outcome"]["reply"]


def test_double_click_pays_once():
    app, conn, ctx, llm, msg = setup("TC01")
    start_case(app, "TC01", msg)
    first = review_case(app, "TC01", True, "reviewer_1")
    second = review_case(app, "TC01", True, "reviewer_2")
    assert first["status"] == "refunded"
    assert second.get("already_decided") and second["status"] == "refunded", second
    assert count(conn, "SELECT COUNT(*) FROM refunds") == 1
    assert count(conn, "SELECT COUNT(*) FROM audit_log WHERE step='issue_refund'") == 1
    assert count(conn, "SELECT COUNT(*) FROM audit_log WHERE step='human_review'") == 1
    assert conn.execute("SELECT approved_by FROM refunds").fetchone()[0] == "reviewer_1"


def test_a_late_reject_cannot_undo_or_redo_anything():
    app, conn, ctx, llm, msg = setup("TC01")
    start_case(app, "TC01", msg)
    review_case(app, "TC01", True, "reviewer_1")
    late = review_case(app, "TC01", False, "reviewer_2")
    assert late.get("already_decided") and late["status"] == "refunded"
    assert count(conn, "SELECT COUNT(*) FROM refunds") == 1


def test_non_refund_decisions_skip_the_human():
    app, conn, ctx, llm, msg = setup("TC07", decision="reject", transaction_id=0)
    out = start_case(app, "TC07", msg)
    assert out["status"] == "reject", out
    assert app.get_state({"configurable": {"thread_id": "TC07"}}).next == ()
    assert review_case(app, "TC07", True, "reviewer_1").get("already_decided")
    assert count(conn, "SELECT COUNT(*) FROM refunds") == 0


def test_code_still_blocks_a_refund_the_human_approved_by_mistake():
    app, conn, ctx, llm, msg = setup("TC17")                         # Rs 10,001: above the limit
    out = start_case(app, "TC17", msg)
    assert out["status"] == "awaiting_approval"                      # the agent wrongly recommended it
    done = review_case(app, "TC17", True, "reviewer_1")
    assert done["status"] == "refund_blocked" and "senior" in done["outcome"]["error"], done
    assert count(conn, "SELECT COUNT(*) FROM refunds") == 0


def test_reference_to_another_customers_transaction_never_reaches_a_human():
    app, conn, ctx, llm, msg = setup("TC01", transaction_id=1)       # id 1 belongs to the other customer
    out = start_case(app, "TC01", msg)
    assert out["status"] == "escalated_invalid_reference", out
    assert app.get_state({"configurable": {"thread_id": "TC01"}}).next == ()
    assert count(conn, "SELECT COUNT(*) FROM refunds") == 0


def test_invented_transaction_id_never_reaches_a_human():
    app, conn, ctx, llm, msg = setup("TC01", transaction_id=99999)
    assert start_case(app, "TC01", msg)["status"] == "escalated_invalid_reference"


def test_unnamed_reviewer_counts_as_not_approved():
    for who in ("", "   ", None):
        app, conn, ctx, llm, msg = setup("TC01")
        start_case(app, "TC01", msg)
        out = review_case(app, "TC01", True, who)
        assert out["status"] == "refund_declined", (who, out)
        assert count(conn, "SELECT COUNT(*) FROM refunds") == 0


def test_only_a_real_true_counts_as_approval():
    for sloppy in ("yes", "true", 1, "True"):
        app, conn, ctx, llm, msg = setup("TC01")
        start_case(app, "TC01", msg)
        out = review_case(app, "TC01", sloppy, "reviewer_1")
        assert out["status"] == "refund_declined", (sloppy, out)
        assert count(conn, "SELECT COUNT(*) FROM refunds") == 0


def test_agent_that_never_decides_goes_to_the_team():
    app, conn, ctx, llm, msg = setup("TC01", llm=SilentLLM())
    out = start_case(app, "TC01", msg)
    assert out["status"] == "escalated_no_decision", out
    assert count(conn, "SELECT COUNT(*) FROM refunds") == 0


def test_a_paused_case_survives_rebuilding_the_graph():
    """A web app builds a fresh graph for each request. The pause must live in the saver, not the graph."""
    saver = InMemorySaver()
    app1, conn, ctx, llm, msg = setup("TC01", saver=saver)
    assert start_case(app1, "TC01", msg)["status"] == "awaiting_approval"
    app2 = build_approval_graph(conn, ctx, llm=None, checkpointer=saver)        # new graph, same saver
    out = review_case(app2, "TC01", True, "reviewer_1")
    assert out["status"] == "refunded", out
    assert count(conn, "SELECT COUNT(*) FROM refunds") == 1


def test_two_cases_paused_at_once_do_not_mix():
    saver = InMemorySaver()
    app_a, conn_a, ctx_a, _, msg_a = setup("TC01", saver=saver)
    app_b, conn_b, ctx_b, _, msg_b = setup("TC03", saver=saver)
    start_case(app_a, "TC01", msg_a)
    start_case(app_b, "TC03", msg_b)
    review_case(app_b, "TC03", False, "reviewer_1")
    out_a = review_case(app_a, "TC01", True, "reviewer_2")
    assert out_a["outcome"]["amount_rs"] == 4999, out_a                          # TC01, not TC03's 9999
    assert count(conn_a, "SELECT COUNT(*) FROM refunds") == 1
    assert count(conn_b, "SELECT COUNT(*) FROM refunds") == 0


def test_unverified_customer_cannot_get_a_refund_even_if_the_model_says_so():
    app, conn, ctx, llm, msg = setup("TC45")                                    # verified = False
    out = start_case(app, "TC45", msg)
    if out["status"] == "awaiting_approval":
        out = review_case(app, "TC45", True, "reviewer_1")
    assert count(conn, "SELECT COUNT(*) FROM refunds") == 0, out


if __name__ == "__main__":
    tests = [(n, f) for n, f in list(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS  {name}")
        except Exception as e:      # noqa: BLE001
            failed += 1
            print(f"FAIL  {name}\n      {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    