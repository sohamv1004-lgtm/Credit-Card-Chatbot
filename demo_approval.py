"""Try the human-approval flow yourself.

    python demo_approval.py TC01 --fake     # free: a pretend model recommends a refund, you approve/reject
    python demo_approval.py TC01            # uses the real model (needs your API key and quota)

You play the human reviewer. Nothing is paid out unless you type y AND give a reviewer name.
"""
import sys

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


class FakeRefundLLM:
    """Pretend model: looks at the transactions, then recommends refunding the disputed one."""

    def __init__(self, txn_id):
        self.txn_id, self.n = txn_id, 0

    def bind_tools(self, tools, **kw):
        return self

    def invoke(self, messages, config=None):
        from langchain_core.messages import AIMessage
        self.n += 1
        if self.n == 1:
            return AIMessage(content="", tool_calls=[{"name": "get_transactions", "args": {}, "id": "a"}])
        return AIMessage(content="", tool_calls=[{"name": "submit_decision", "id": "b", "args": {
            "decision": "refund", "rule": "R3", "transaction_id": self.txn_id,
            "reply": "This looks like a valid dispute. I am recommending a refund for review."}}])


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    fake = "--fake" in sys.argv
    case_id = args[0] if args else "TC01"
    cases = load_cases()
    if case_id not in cases:
        sys.exit(f"Unknown case {case_id}. Try TC01.")
    case = cases[case_id]

    conn = new_db()
    ctx = seed(conn, case["setup"])
    ctx["case_id"] = case_id
    llm = FakeRefundLLM(ctx["target_txn_id"]) if fake else None
    app = build_approval_graph(conn, ctx, llm=llm)

    print(f"\nCustomer says: {case['user_message']}\n")
    out = start_case(app, case_id, case["user_message"])

    if out["status"] != "awaiting_approval":
        print(f"No human needed. Outcome: {out['status']}")
        print("Reply to customer:", (out.get("outcome") or {}).get("reply"))
        return

    req = out["review_request"]
    t = req["transaction"]
    print("=== PAUSED: a human must decide ===")
    print(f"Transaction #{t['transaction_id']}: {t['merchant']}, Rs {t['amount_rs']:,} on {t['date']}")
    print(f"Agent's rule: {req['agent_rule']}")
    print(f"Agent's draft reply: {req['agent_reply_to_customer']}")
    print(f"Refunds paid so far: {conn.execute('SELECT COUNT(*) FROM refunds').fetchone()[0]}\n")

    approved = input("Approve this refund? (y/n): ").strip().lower() == "y"
    reviewer = input("Your reviewer name: ").strip()
    final = review_case(app, case_id, approved, reviewer)

    print(f"\nResult: {final['status']}")
    print("Reply to customer:", (final.get("outcome") or {}).get("reply"))
    print(f"Refunds paid now: {conn.execute('SELECT COUNT(*) FROM refunds').fetchone()[0]}")
    print("Audit trail:")
    for step, details in conn.execute("SELECT step, details FROM audit_log ORDER BY id"):
        if step in ("human_review", "issue_refund", "decision"):
            print(f"  {step}: {details}")


if __name__ == "__main__":
    main()
    