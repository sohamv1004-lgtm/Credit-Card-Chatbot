"""The 4 tools the agent can call, as plain Python functions. No LLM in this file.

    tools = make_tools(conn, ctx)        # ctx comes from seed()
    tools["get_transactions"](merchant="netflix")
    tools["get_dispute_history"]()
    tools["search_policy"]("charged twice")
    tools["issue_refund"](transaction_id=12, approved_by="reviewer_1")

Design rules (these are the "code enforces" part):
  * The customer is fixed by the login session (ctx), never by an argument the LLM can set.
  * The LLM never writes SQL. Every tool runs one fixed, narrow query.
  * "Today" is ctx["now"], not the real clock, so results are reproducible.
  * Every call is written to audit_log.
  * Tools return an {"error": ...} dict instead of raising, so the agent can read the problem.
"""
import json
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

POLICY_FILE = Path(__file__).parent / "policy.md"
REFUND_LIMIT = 10_000          # rupees; above this a senior reviewer must handle it (R4)
DISPUTE_WINDOW_DAYS = 60       # R1

STOPWORDS = {
    "the", "and", "for", "this", "that", "with", "was", "are", "but", "you", "have", "has",
    "from", "charge", "charged", "charges", "please", "your", "they", "them", "their", "been",
    "what", "why", "how", "when", "who", "can", "will", "not", "don", "did", "didn", "doesn",
    "any", "all", "out", "off", "too", "now", "get", "got", "just", "need", "want",
    "never", "only", "also", "one", "show", "saw", "made", "take", "took", "someone",
}


def _stem(word):
    return word[:5]            # crude on purpose: "recognise"/"recognised" both become "recog"


def _words(text):
    return {_stem(w) for w in re.findall(r"[a-z0-9]+", text.lower())
            if len(w) >= 3 and w not in STOPWORDS}


def load_policy(path=POLICY_FILE):
    """Parse policy.md into (precedence_text, [rule dicts])."""
    text = Path(path).read_text(encoding="utf-8")
    m = re.search(r"^Precedence:\s*(.+)$", text, re.M)
    precedence = m.group(1).strip() if m else ""
    rules = []
    for block in re.split(r"(?m)^(?=## R\d+)", text)[1:]:
        head, _, body = block.partition("\n")
        hm = re.match(r"## (R\d+)\s*[-—]\s*(.+)", head)
        km = re.search(r"^Keywords:\s*(.+)$", body, re.M)
        body_text = re.sub(r"^Keywords:.*$", "", body, flags=re.M).strip()
        rules.append({
            "id": hm.group(1),
            "title": hm.group(2).strip(),
            "text": body_text,
            "_kw": _words(km.group(1)) if km else set(),
            "_tx": _words(hm.group(2) + " " + body_text),
        })
    return precedence, rules


def make_tools(conn, ctx):
    cid = ctx["customer_id"]
    now = ctx["now"]
    case_id = ctx.get("case_id", "manual")
    precedence, rules = load_policy()

    def audit(step, details):
        conn.execute(
            "INSERT INTO audit_log (case_id, step, details, timestamp) VALUES (?, ?, ?, ?)",
            (case_id, step, json.dumps(details, default=str), now.isoformat(timespec="seconds")),
        )
        conn.commit()

    def blocked(name, needs_verified=True):
        """Return an error message if this call must not go ahead, else None."""
        if ctx.get("tool_failure") == name:
            return f"{name} is temporarily unavailable."
        if needs_verified and not ctx.get("verified", True):
            return "Requester is not a verified account holder. No account data can be shown."
        return None

    # ------------------------------------------------------------------ read tools
    def get_transactions(merchant: str = "", limit: int = 30) -> dict:
        """List the verified customer's card transactions, newest first.
        Optionally filter by merchant name (case-insensitive, partial match).
        Each row has the transaction_id, amount in rupees, date, days_ago, status,
        and refunded_on (set if a refund was already issued)."""
        err = blocked("get_transactions")
        if err:
            audit("get_transactions", {"merchant": merchant, "error": err})
            return {"error": err}
        limit = max(1, min(int(limit), 50))
        sql = ("SELECT t.id, t.merchant, t.amount, t.txn_time, t.status, r.created_at "
               "FROM transactions t LEFT JOIN refunds r ON r.transaction_id = t.id "
               "WHERE t.customer_id = ?")
        args = [cid]
        if merchant.strip():
            sql += " AND lower(t.merchant) LIKE ?"
            args.append(f"%{merchant.strip().lower()}%")
        sql += " ORDER BY t.txn_time DESC LIMIT ?"
        args.append(limit + 1)
        rows = conn.execute(sql, args).fetchall()
        more = len(rows) > limit
        txns = [{
            "transaction_id": r[0], "merchant": r[1], "amount_rs": r[2], "date": r[3],
            "days_ago": (now - datetime.fromisoformat(r[3])).days,
            "status": r[4], "refunded_on": r[5],
        } for r in rows[:limit]]
        audit("get_transactions", {"merchant": merchant, "returned": len(txns)})
        return {"count": len(txns), "more_available": more, "transactions": txns}

    def get_dispute_history() -> dict:
        """List every dispute the verified customer has filed, newest first, with
        a count of how many were filed in the last 90 days."""
        err = blocked("get_dispute_history")
        if err:
            audit("get_dispute_history", {"error": err})
            return {"error": err}
        rows = conn.execute(
            "SELECT d.id, d.transaction_id, t.merchant, t.amount, d.status, d.decision, d.created_at "
            "FROM disputes d JOIN transactions t ON t.id = d.transaction_id "
            "WHERE t.customer_id = ? ORDER BY d.created_at DESC", (cid,)).fetchall()
        cutoff = (now - timedelta(days=90)).isoformat(timespec="seconds")
        disputes = [{
            "dispute_id": r[0], "transaction_id": r[1], "merchant": r[2], "amount_rs": r[3],
            "status": r[4], "decision": r[5], "filed_on": r[6],
            "days_ago": (now - datetime.fromisoformat(r[6])).days,
        } for r in rows]
        recent = sum(1 for r in rows if r[6] >= cutoff)
        audit("get_dispute_history", {"total": len(disputes), "last_90_days": recent})
        return {"total": len(disputes), "disputes_last_90_days": recent, "disputes": disputes}

    def search_policy(query: str, max_results: int = 3) -> dict:
        """Search the dispute policy by keywords and return the best-matching rules
        (id, title, text). The precedence order between rules is always included."""
        err = blocked("search_policy", needs_verified=False)
        if err:
            audit("search_policy", {"query": query, "error": err})
            return {"error": err}
        q_tokens = re.findall(r"[a-z0-9]+", query.lower())
        q = _words(query)
        scored = []
        for rule in rules:
            score = 100 if rule["id"].lower() in q_tokens else 0
            score += 3 * len(q & rule["_kw"]) + len(q & (rule["_tx"] - rule["_kw"]))
            if score > 0:
                scored.append((score, rule))
        scored.sort(key=lambda x: (-x[0], x[1]["id"]))
        top = [{"id": r["id"], "title": r["title"], "text": r["text"]}
               for _, r in scored[:max(1, int(max_results))]]
        audit("search_policy", {"query": query, "matched": [r["id"] for r in top]})
        out = {"precedence": precedence, "matches": top}
        if not top:
            out["all_rules"] = [{"id": r["id"], "title": r["title"]} for r in rules]
        return out

    # ------------------------------------------------------------------ write tool
    def issue_refund(transaction_id: int, approved_by: str) -> dict:
        """Record a refund for one transaction. ONLY the post-approval step of the graph
        may call this, after a human reviewer has approved. The LLM must not call it."""
        def fail(msg):
            audit("issue_refund", {"transaction_id": transaction_id, "approved_by": approved_by,
                                   "ok": False, "error": msg})
            return {"ok": False, "error": msg}

        err = blocked("issue_refund")
        if err:
            return fail(err)
        if not approved_by or not str(approved_by).strip():
            return fail("A named human approver is required.")
        row = conn.execute(
            "SELECT amount, txn_time, status FROM transactions WHERE id = ? AND customer_id = ?",
            (transaction_id, cid)).fetchone()
        if row is None:
            return fail("Transaction not found for this customer.")
        amount, txn_time, status = row
        if status == "refunded" or conn.execute(
                "SELECT 1 FROM refunds WHERE transaction_id = ?", (transaction_id,)).fetchone():
            return fail("This transaction has already been refunded.")
        if amount > REFUND_LIMIT:
            return fail(f"Amounts above Rs {REFUND_LIMIT:,} need a senior reviewer; escalate instead.")
        age = (now - datetime.fromisoformat(txn_time)).days
        if age > DISPUTE_WINDOW_DAYS:
            return fail(f"Transaction is {age} days old; the dispute window is {DISPUTE_WINDOW_DAYS} days.")
        try:
            conn.execute(
                "INSERT INTO refunds (transaction_id, amount, approved_by, created_at) VALUES (?, ?, ?, ?)",
                (transaction_id, amount, str(approved_by).strip(), now.isoformat(timespec="seconds")))
        except sqlite3.IntegrityError:
            return fail("This transaction has already been refunded.")
        conn.execute("UPDATE transactions SET status = 'refunded' WHERE id = ?", (transaction_id,))
        conn.commit()
        audit("issue_refund", {"transaction_id": transaction_id, "approved_by": approved_by,
                               "ok": True, "amount_rs": amount})
        return {"ok": True, "transaction_id": transaction_id, "amount_rs": amount,
                "approved_by": str(approved_by).strip()}

    return {
        "get_transactions": get_transactions,
        "get_dispute_history": get_dispute_history,
        "search_policy": search_policy,
        "issue_refund": issue_refund,
    }
