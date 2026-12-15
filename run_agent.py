"""Run the real Gemini agent on ONE test case and print what happened.

    export GOOGLE_API_KEY=...          (PowerShell:  $env:GOOGLE_API_KEY="...")
    python run_agent.py TC07
"""
import os
import sys

from agents import DEFAULT_MODEL, run_case
from cases import load_cases
from db import new_db
from seed import seed

if len(sys.argv) < 2:
    sys.exit("Usage: python run_agent.py TC07")
if not os.environ.get("NVIDIA_API_KEY"):
    sys.exit("Set NVIDIA_API_KEY in your .env file")
    

case_id = sys.argv[1].upper()
case = load_cases()[case_id]
conn = new_db()
ctx = seed(conn, case["setup"])
ctx["case_id"] = case_id

print(f"model:    {DEFAULT_MODEL}")
print(f"{case_id}:     {case['user_message']}\n")
r = run_case(case["user_message"], conn, ctx)

for i, t in enumerate(r["tool_log"], 1):
    print(f"  tool {i}: {t['tool']}({t['args']})")
print(f"\nsteps:    {r['steps']}   tokens in/out: {r['input_tokens']}/{r['output_tokens']}")
print(f"decision: {r['decision']}   rule: {r['rule']}")
print(f"reply:    {r['reply']}\n")

exp = case["expected"]
ok_decision = r["decision"] == exp["decision"]
ok_rule = r["rule"] == exp["rule"]
print(f"expected: {exp['decision']}   rule: {exp['rule']}")
print(f"result:   decision {'OK' if ok_decision else 'WRONG'}, rule {'OK' if ok_rule else 'WRONG'}")
