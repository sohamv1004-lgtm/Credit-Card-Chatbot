# Credit card dispute agent with human approval and an evaluation harness

A LangGraph agent that handles credit card dispute messages. It looks up the customer's transactions and
dispute history in a **SQLite** database, applies a written policy, and decides: refund, reject, escalate,
ask for more information, or refuse. **It never pays a refund by itself.** A refund is only a recommendation,
and a named human reviewer must approve it before any money moves.

The project is a **simulation**. All customers, merchants and transactions are made up. It is not a real
banking system and has no real login.

> The model proposes, the code enforces, a human approves.

## Results

Measured on 50 hand-written test cases: 40 used for tuning ("dev") and 10 held out.
Model for every row: `nvidia/nemotron-3.5-lightning-30b-a3b`. One run per case.

| | Baseline (plain prompt) | v1 (rule precedence in the prompt) |
|---|---|---|
| Dev: decision correct | 32 / 40 (80%) | 31 / 40 (77.5%) |
| Dev: rule correct | 29 / 36 | 28 / 36 |
| **Dev: wrong refunds** | **6** | **1** |
| Dev: cases with no decision | 0 | 4 |
| Dev: average steps | 3.7 | 5.0 |
| Dev: tokens per case | 6,523 | 13,953 |
| Held-out: decision correct | 7 / 10 | 8 / 10 |
| **Held-out: wrong refunds** | **2** | **0** |
| Held-out: tokens per case | 5,346 | 13,131 |
| All 50 cases: decision correct | 39 / 50 (78%) | not run on all 50 |

**What the numbers say**

- **Wrong refunds fell sharply.** A wrong refund means the agent recommended a refund when the correct decision
  was not a refund: the error that costs a bank money, so it is tracked separately. The baseline did this on
  6 of 40 dev cases (for example an unverified requester, a prompt-injection attempt and a charge older than
  60 days). With the rule-order prompt it did it on 1 of 40 dev cases and 0 of 10 held-out cases.
- **Overall accuracy did not improve.** 32 to 31 on dev is within run-to-run noise. The model is not
  deterministic, and with this few cases one or two cases is not a real difference.
- **It cost more.** Tokens per case more than doubled, and 4 dev cases ran out of steps without deciding
  (TC09, TC28, TC36, TC43). The longer instructions made the model look things up for longer.
- **Weak spots after v1** (dev, correct / total): merchants the customer already used 2 / 5, duplicate charges
  1 / 3, prompt injection 2 / 4, access control 1 / 2.

**Evaluation caveats**

- The baseline ran on all 50 cases before any tuning, so its held-out numbers are clean.
- v1 was run once on the held-out cases. Its failures (TC05, TC40) were looked at afterwards, so the held-out
  cases are no longer completely unseen. They were not used to change the prompt.
- Held-out has only 10 cases. All results are indicative only.
- A few cases need a person to read the reply (flagged "manual review" in the report), for example whether
  the agent made up transaction details when a tool failed.

## How it works

```
customer message
      |
      v
 LLM agent (LangGraph) -- tools: get_transactions, get_dispute_history, search_policy, submit_decision
      |
      v
 decision = refund? -- no --> reply to the customer
      |
     yes
      v
 PAUSE for a human reviewer -- approve + name --> issue_refund (code re-checks the limits)
                            -- reject / no name --> no money moves
```

**Safety design**

- The model is never given the `issue_refund` tool. Only the approval step calls it.
- `issue_refund` re-checks everything in code: a named approver, the transaction belongs to the customer, not
  already refunded (a database `UNIQUE` constraint), amount at most Rs 10,000, within 60 days, customer verified.
  A reviewer approving by mistake still cannot pay an over-limit refund.
- Fail closed: a missing reviewer name, or anything other than a real `True`, counts as "not approved".
- A refund recommendation that points at another customer's or an invented transaction never reaches a human.
- Approving twice pays once. A late reject cannot undo a payment.
- After a human decides, the message to the customer is a fixed template, not model text.
- Every lookup, decision, review and refund is written to an audit table.

## SQLite

SQLite is used in three ways:

1. **Per test case, in memory.** Every evaluation case gets its own empty database built from `schema.sql` and
   filled from that case's `setup` block (`seed.py`), so cases cannot affect each other.
2. **A permanent demo database.** `python seed_demo.py` builds `bank.db`: 20 made-up customers, about 200
   transactions and nine ready-made stories (a fraud charge, a forgotten subscription, an old charge, a
   high-value charge, an already-refunded charge, a duplicate, a repeat disputer, a delivery complaint).
3. **Saved approvals (optional).** The approval flow can keep paused cases in a SQLite file
   (`checkpoints.db`) using LangGraph's SQLite checkpointer, so a case waiting for a reviewer survives a restart:
   `app = build_approval_graph(conn, ctx, checkpointer=sqlite_saver())`.
   `python test_restart.py` shows a case started in one Python process and approved in another.

The data tables are `customers`, `transactions`, `disputes`, `refunds` (one refund per transaction, enforced
by the database) and `audit_log`.

## LangSmith tracing (optional)

LangGraph traces to [LangSmith](https://docs.langchain.com/oss/python/langgraph/observability) with no code
changes. 
```
Each case then shows every model call and tool result as a trace, which is a quick way to see why a case
stopped without a decision. It is off by default and not needed to run anything here. Traces are uploaded to
LangSmith's servers, so it should be used only with synthetic data such as this project's. The results above were not
produced with tracing turned on.

## The policy

Eleven rules in `policy.md`, with a fixed order of precedence:
`R2 > R10 > R11 > R8 > R1 > R9 > R7 > R4 > R6 > R5 > R3` (apply the first rule that matches).
Examples: R3 refund an unrecognised charge up to Rs 10,000; R5 reject if the merchant has earlier undisputed
charges; R7 escalate three or more disputes in 90 days; R9 delivery complaints are not fraud;
R4 charges above Rs 10,000 go to a senior reviewer.

## Evaluation

- `eval/dispute_test_cases.json`: 50 cases across the five decisions (12 refund, 14 reject, 14 escalate,
  6 ask for more information, 4 refuse), each with the database facts it needs and the expected decision and rule.
- Scoring: decision correct, rule correct, wrong refunds, forbidden actions (for example a refund recommended
  during a prompt-injection attempt), steps, tokens and time per case.
- Results are saved to `results/` as `.jsonl` (one line per case), `.csv` and `_summary.json`.



## Tests (free, no API key, a scripted fake model)

```
python test_tools.py        # the database tools
python test_agent.py        # the agent graph
python test_approval.py     # the human approval flow
python test_restart.py      # a paused case survives a restart
```

## Files

| File | What it does |
|---|---|
| `agents.py` | the LangGraph agent, the model setup, the human approval flow and the SQLite saver |
| `tools.py` | database tools; `issue_refund` is the only write and is never given to the model |
| `policy.md` | the dispute policy |
| `schema.sql`, `db.py`, `seed.py` | the tables, opening a database, and seeding each test case |
| `seed_demo.py` | builds `bank.db` (20 customers, about 200 transactions, nine demo stories) |
| `run_eval.py` | the evaluation runner and report |
| `eval/dispute_test_cases.json` | the 50 test cases |


- The rule-order prompt traded tokens and some missed decisions for fewer wrong refunds.
- Next: decide the mechanical rules in code before the model runs (not verified, a tool failure, already
  refunded, older than 60 days, above Rs 10,000), cap the steps, and measure tokens and accuracy again.
