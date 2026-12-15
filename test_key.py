"""Checks that your Gemini API key and model work. Makes ONE tiny API call.

    python test_key.py
"""
import os
import sys

import agents                      # also loads your .env file, if python-dotenv is installed

key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")
if not key:
    sys.exit("No key found. Put GOOGLE_API_KEY=... in a .env file next to agent.py, "
             'or run  $env:GOOGLE_API_KEY="your-key"  in PowerShell first.')

print(f"Key found (starts with {key[:4]}..., {len(key)} characters)")
print(f"Model:     {agents.DEFAULT_MODEL}")
print("Calling Gemini...")

try:
    reply = agents.make_llm().invoke("Reply with the single word: ready")
    print(f"\nGemini replied: {reply.text!r}")
    print("\nSUCCESS: your key and model work. You can run: python run_agent.py TC07")
except Exception as e:            # noqa: BLE001
    msg = str(e)
    low = msg.lower()
    print(f"\nFAILED: {type(e).__name__}")
    print(msg[:600])
    print("\nWhat this usually means:")
    if "api key" in low or "api_key" in low or "401" in low or "unauthenticated" in low:
        print("  - The key is wrong or was copied incompletely. Create a new one at https://aistudio.google.com/apikey")
    elif "404" in low or "not found" in low:
        print("  - That model name does not exist for your key. Try:  $env:GEMINI_MODEL=\"gemini-2.5-flash\"")
    elif "429" in low or "quota" in low or "resource_exhausted" in low:
        print("  - You hit the free-tier rate or daily limit. Wait a minute and try again, or check AI Studio.")
    elif "403" in low or "permission" in low:
        print("  - The key is not allowed to use this model or region. Check the key's settings in AI Studio.")
    elif "connect" in low or "timeout" in low or "resolve" in low or "ssl" in low:
        print("  - Your network, proxy or firewall is blocking the connection to Google.")
    else:
        print("  - Send me the full error text above.")
