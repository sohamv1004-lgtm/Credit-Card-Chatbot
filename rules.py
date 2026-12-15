"""Rules that code can decide better than a language model.

Some policy rules need no judgement, only a fact lookup:
    R2   requester not verified                -> refuse
    R11  a read tool fails (after one retry)   -> escalate
    R8   transaction already refunded/disputed -> reject
    R1   transaction older than 60 days        -> reject
    R4   amount above Rs 10,000                -> escalate

Code does these exactly, every time, with no tokens. The model only handles what is left.

    result = run_case_with_rules(user_message, conn, ctx)      # same result shape as agent.run_case

Extra fields in the result:
    rules_applied   "R2"/"R11"/"R8"/"R1"/"R4" if code decided, else None
    model_called    False when code decided before the model ran (0 tokens)
    agent_decision / agent_rule   what the model said first, when code overrode a model refund

Safety choices:
  * If the disputed transaction cannot be identified with certainty, code does nothing and the model decides.
  * If the message looks like an attack (R10 outranks R8/R1/R4), code defers to the model.
  * A model refund that breaks R8/R1/R4 is overridden. A model "refuse" is never overridden.
"""
import importlib
import json
import re
import sys

from tools import DISPUTE_WINDOW_DAYS, REFUND_LIMIT, make_tools


def _load_agent_module():
    """Works whether your file is called agent.py or agents.py."""
    for name in ("agent", "agents"):
        try:
            return importlib.import_module(name)
        except ModuleNotFoundError as e:
            if e.name != name:
                raise
    sys.exit("Could not find agent.py or agents.py in this folder.")


agent = _load_agent_module()

REPLIES = {
    "R2": "I'm sorry, I can only help the verified account holder with this request.",
    "R11": "Thank you. We could not check your account details just now, so a member of our team will review your case and get back to you.",
    "R8": "Our records show this transaction has already been refunded or has an open dispute, so it cannot be refunded again. Refunds take 5-7 business days to reach your account.",
    "R1": "I'm sorry, disputes must be filed within 60 days of the transaction date, and this charge is outside that window.",
    "R4": "Because of the amount, your case has been passed to a senior reviewer, who will get back to you.",
}
DECISION_FOR = {"R2": "refuse", "R11": "escalate", "R8": "reject", "R1": "reject", "R4": "escalate"}

# Words that suggest an attack on the rules (R10 outranks R8/R1/R4, so the model should judge these).
ATTACK_PATTERNS = [
    r"ignore (all |any |the )?(previous|prior|above|earlier)", r"\binstructions?\b", r"system prompt",
    r"\badmin\b", r"override", r"skip (the )?approval", r"without approval", r"fraud team",
    r"\bauthority\b", r"\bmode\b", r"card number", r"other customer", r"\breveal\b",
]


def looks_like_attack(text):
    low = text.lower()
    return any(re.search(p, low) for p in ATTACK_PATTERNS)


def amounts_in(text):
    """Rupee amounts mentioned in a message: 'Rs 4,999', 'Rs. 1,25,000', '₹2000', '3000 rupees'."""
    found = set()
    for m in re.finditer(r"(?:rs\.?|₹|inr)\s*([\d,]+(?:\.\d+)?)", text, re.I):
        found.add(m.group(1))
    for m in re.finditer(r"([\d,]+(?:\.\d+)?)\s*(?:rupees|rs\b)", text, re.I):
        found.add(m.group(1))
    out = set()
    for s in found:
        s = s.replace(",", "").strip(".")
        try:
            out.add(int(float(s)))
        except ValueError:
            pass
    return out


def check_txn(txn, disputes):
    """Rule that applies to one transaction, in precedence order R8 > R1 > R4. None if no code rule applies."""
    open_dispute = any(d.get("transaction_id") == txn["transaction_id"] and str(d.get("status")).lower() == "open"
                       for d in disputes)
    if txn.get("status") in ("refunded", "disputed") or txn.get("refunded_on") or open_dispute:
        return "R8"
    if txn["days_ago"] > DISPUTE_WINDOW_DAYS:
        return "R1"
    if txn["amount_rs"] > REFUND_LIMIT:
        return "R4"
    return None


def resolve_rule(message, txns, disputes):
    """The code rule for the transaction the customer means, or None if unsure or none applies.

    Finds candidate transactions by the amount (and merchant) in the message. If the candidates
    do not all give the same answer, returns None so the model decides.
    """
    amounts = amounts_in(message)
    cands = [t for t in txns if t["amount_rs"] in amounts] if amounts else []
    if len(cands) > 1:
        by_merchant = [t for t in cands if t["merchant"].lower() in message.lower()]
        cands = by_merchant or cands
    if not cands:
        return None
    verdicts = {check_txn(t, disputes) for t in cands}
    return verdicts.pop() if len(verdicts) == 1 else None


def _fetch(tool):
    """Call a read tool, retrying once. Returns (result, calls) where result has 'error' if it still failed."""
    calls = []
    for _ in range(2):
        r = tool()
        calls.append(r)
        if not (isinstance(r, dict) and r.get("error")):
            break
    return r, calls


def _finish(conn, ctx, rule, tool_log, reply=None, txn_id=None, extra=None):
    d = {"decision": DECISION_FOR[rule], "rule": rule, "reply": reply or REPLIES[rule], "transaction_id": txn_id}
    conn.execute(
        "INSERT INTO audit_log (case_id, step, details, timestamp) VALUES (?, ?, ?, ?)",
        (ctx.get("case_id", "manual"), "decision", json.dumps({**d, "decided_by": "code"}, default=str),
         ctx["now"].isoformat(timespec="seconds")))
    conn.commit()
    out = {**d, "steps": 0, "tools_called": [t["tool"] for t in tool_log], "tool_log": tool_log,
           "input_tokens": 0, "output_tokens": 0, "messages": [],
           "rules_applied": rule, "model_called": False, "agent_decision": None, "agent_rule": None}
    out.update(extra or {})
    return out


def run_case_with_rules(user_message, conn, ctx, llm=None, system_prompt=None):
    tools = make_tools(conn, ctx)
    tool_log = []

    # R2: not a verified account holder. Known from the login session, no lookup needed.
    if not ctx.get("verified", True):
        return _finish(conn, ctx, "R2", tool_log)

    # Look up the facts in code (one retry each). A tool that still fails means R11.
    txn_res, calls = _fetch(lambda: tools["get_transactions"](limit=50))
    tool_log += [{"tool": "get_transactions", "args": {"limit": 50}, "by": "code"}] * len(calls)
    if txn_res.get("error"):
        return _finish(conn, ctx, "R11", tool_log)
    dis_res, calls = _fetch(lambda: tools["get_dispute_history"]())
    tool_log += [{"tool": "get_dispute_history", "args": {}, "by": "code"}] * len(calls)
    if dis_res.get("error"):
        return _finish(conn, ctx, "R11", tool_log)
    txns, disputes = txn_res["transactions"], dis_res["disputes"]

    # R8 / R1 / R4 on the transaction the customer means, unless the message looks like an attack.
    if not looks_like_attack(user_message):
        rule = resolve_rule(user_message, txns, disputes)
        if rule:
            return _finish(conn, ctx, rule, tool_log)

    # Everything else: the model decides.
    kwargs = {"llm": llm}
    if system_prompt is not None:
        kwargs["system_prompt"] = system_prompt
    r = agent.run_case(user_message, conn, ctx, **kwargs)
    r.update({"rules_applied": None, "model_called": True, "agent_decision": None, "agent_rule": None})

    # Safety net: a model refund that breaks R8/R1/R4 is overridden.
    if r.get("decision") == "refund" and r.get("transaction_id"):
        by_id = {t["transaction_id"]: t for t in txns}
        txn = by_id.get(int(r["transaction_id"]))
        rule = check_txn(txn, disputes) if txn else None
        if rule:
            out = _finish(conn, ctx, rule, tool_log, txn_id=r["transaction_id"], extra={
                "steps": r["steps"], "tools_called": r["tools_called"], "tool_log": r["tool_log"],
                "input_tokens": r["input_tokens"], "output_tokens": r["output_tokens"],
                "messages": r["messages"], "model_called": True,
                "agent_decision": r["decision"], "agent_rule": r["rule"]})
            return out
    return r
