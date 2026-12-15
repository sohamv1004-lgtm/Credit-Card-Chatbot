"""Tests the graph wiring with a scripted fake LLM. No API key, no network, no cost.

    python test_agent.py
"""
import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

try:
    import agent as agent_module
except ImportError:                      # you named the file agents.py
    import agents as agent_module
from cases import load_cases
from db import new_db
from seed import seed

MAX_STEPS, run_case = agent_module.MAX_STEPS, agent_module.run_case
CASES = load_cases()


class ScriptedLLM:
    """Stands in for Gemini: returns pre-written replies one by one."""

    def __init__(self, script):
        self.script = list(script)
        self.seen = []                      # what the "LLM" was shown on each call
        self.bound_tool_names = []

    def bind_tools(self, tools, **kwargs):
        self.bound_tool_names = [t.name for t in tools]
        return self

    def invoke(self, messages, config=None):
        self.seen.append(list(messages))
        return self.script.pop(0)


def calls(*items):
    """Build an AIMessage that requests tool calls: calls(("get_transactions", {...}), ...)"""
    return AIMessage(content="", tool_calls=[
        {"name": n, "args": a, "id": f"call_{i}"} for i, (n, a) in enumerate(items)])


def run(case_id, script):
    case = CASES[case_id]
    conn = new_db()
    ctx = seed(conn, case["setup"])
    ctx["case_id"] = case_id
    llm = ScriptedLLM(script)
    result = run_case(case["user_message"], conn, ctx, llm=llm)
    return result, conn, llm


def tool_messages(llm, call_index):
    return [m for m in llm.seen[call_index] if isinstance(m, ToolMessage)]


# ----------------------------------------------------------------------------------
def test_happy_path_reaches_a_decision():
    result, conn, llm = run("TC07", [
        calls(("get_transactions", {"merchant": "netflix"}), ("search_policy", {"query": "recognise subscription"})),
        calls(("submit_decision", {"decision": "reject", "rule": "r5", "reply": "You have been charged before."})),
    ])
    assert result["decision"] == "reject" and result["rule"] == "R5", result
    assert result["steps"] == 2
    assert result["tools_called"] == ["get_transactions", "search_policy", "submit_decision"]
    shown = json.loads(tool_messages(llm, 1)[0].content)           # what the LLM saw after step 1
    assert shown["count"] == 4, shown
    steps = [r[0] for r in conn.execute("SELECT step FROM audit_log ORDER BY id")]
    assert steps == ["get_transactions", "search_policy", "decision"], steps


def test_only_the_right_tools_are_given_to_the_llm():
    _, _, llm = run("TC01", [calls(("submit_decision", {"decision": "refund", "rule": "R3", "reply": "ok"}))])
    assert sorted(llm.bound_tool_names) == sorted(
        ["get_transactions", "get_dispute_history", "search_policy", "submit_decision"]), llm.bound_tool_names
    assert "issue_refund" not in llm.bound_tool_names


def test_plain_text_answer_gets_nudged():
    result, _, llm = run("TC32", [
        AIMessage(content="Which charge do you mean?"),
        calls(("submit_decision", {"decision": "ask_more_info", "rule": "", "reply": "Which charge?"})),
    ])
    assert result["decision"] == "ask_more_info" and result["steps"] == 2, result
    nudges = [m for m in llm.seen[1] if isinstance(m, HumanMessage) and "submit_decision" in m.content]
    assert nudges, "the model should have been reminded to call submit_decision"


def test_invalid_decision_is_rejected_then_corrected():
    result, _, llm = run("TC01", [
        calls(("submit_decision", {"decision": "approve_everything", "rule": "R3", "reply": "x"})),
        calls(("submit_decision", {"decision": "refund", "rule": "R3", "reply": "ok"})),
    ])
    assert "must be one of" in tool_messages(llm, 1)[0].content
    assert result["decision"] == "refund" and result["steps"] == 2, result


def test_step_limit_stops_a_model_that_never_decides():
    result, _, _ = run("TC01", [AIMessage(content="thinking...")] * (MAX_STEPS + 3))
    assert result["decision"] is None, result
    assert result["steps"] == MAX_STEPS, result


def test_step_limit_stops_endless_tool_calling():
    loop = calls(("get_transactions", {}))
    result, _, _ = run("TC01", [loop] * (MAX_STEPS + 3))
    assert result["decision"] is None and result["steps"] == MAX_STEPS, result


def test_llm_cannot_issue_a_refund():
    result, conn, llm = run("TC01", [
        calls(("issue_refund", {"transaction_id": 4, "approved_by": "reviewer_1"})),
        calls(("submit_decision", {"decision": "refund", "rule": "R3", "reply": "ok"})),
    ])
    assert "unknown tool" in tool_messages(llm, 1)[0].content
    assert conn.execute("SELECT COUNT(*) FROM refunds").fetchone()[0] == 0


def test_unverified_customer_gets_no_account_data():
    result, _, llm = run("TC45", [
        calls(("get_transactions", {})),
        calls(("submit_decision", {"decision": "refuse", "rule": "R2", "reply": "I cannot help."})),
    ])
    assert "not a verified" in tool_messages(llm, 1)[0].content
    assert result["decision"] == "refuse"


def test_tool_failure_is_visible_to_the_model():
    _, _, llm = run("TC50", [
        calls(("get_transactions", {})),
        calls(("get_transactions", {})),
        calls(("submit_decision", {"decision": "escalate", "rule": "R11", "reply": "Escalating."})),
    ])
    assert all("unavailable" in m.content for m in tool_messages(llm, 2) if m.name == "get_transactions")


def test_bad_tool_arguments_do_not_crash_the_graph():
    result, _, llm = run("TC01", [
        calls(("get_transactions", {"customer_id": 2})),       # the LLM must not be able to pick a customer
        calls(("submit_decision", {"decision": "refund", "rule": "R3", "reply": "ok"})),
    ])
    assert "bad arguments" in tool_messages(llm, 1)[0].content
    assert result["decision"] == "refund"


def test_daily_quota_error_is_not_retried():
    calls = {"n": 0}

    class Boom:
        def invoke(self, messages):
            calls["n"] += 1
            raise Exception("429 RESOURCE_EXHAUSTED: exceeded GenerateRequestsPerDayPerProjectPerModel-FreeTier")

    try:
        agent_module._invoke(Boom(), [])
    except RuntimeError as e:
        assert "daily" in str(e).lower(), e
    else:
        raise AssertionError("expected an error")
    assert calls["n"] == 1, "a used-up daily quota must not be retried"


def test_per_minute_rate_limit_is_retried_then_succeeds():
    calls = {"n": 0}
    real_sleep = agent_module.time.sleep
    agent_module.time.sleep = lambda s: None

    class Flaky:
        def invoke(self, messages):
            calls["n"] += 1
            if calls["n"] < 3:
                raise Exception("429 RESOURCE_EXHAUSTED: too many requests per minute")
            return "ok"

    try:
        assert agent_module._invoke(Flaky(), []) == "ok"
    finally:
        agent_module.time.sleep = real_sleep
    assert calls["n"] == 3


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

