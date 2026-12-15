import json
import sys
from pathlib import Path


def find_json(argv_index=None):
    """Find dispute_test_cases.json in eval/ or the current folder."""
    if argv_index is not None and len(sys.argv) > argv_index:
        return Path(sys.argv[argv_index])
    for p in ("eval/dispute_test_cases.json", "dispute_test_cases.json"):
        if Path(p).exists():
            return Path(p)
    sys.exit("Could not find dispute_test_cases.json (put it in eval/ or this folder)")


def load_cases(path=None):
    """Return {case_id: case_dict}."""
    data = json.load(open(path or find_json()))
    return {c["id"]: c for c in data["cases"]}