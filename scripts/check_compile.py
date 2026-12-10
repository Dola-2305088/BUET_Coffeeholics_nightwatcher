#!/usr/bin/env python3
"""Compile the Night 0 rule texts with the live LLM compiler and compare with the
official translations in Rule Language §1.7. Needs GEMINI_API_KEY (free) or ANTHROPIC_API_KEY.

Usage: python scripts/check_compile.py path/to/Night_Watch_Night_0.json
"""
import asyncio, json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import compiler

EXPECTED = {
    "R-ATO-02": {"when": {"all": [
        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        {"fact": "counterparty.is_new", "op": "eq", "value": True},
        {"any": [{"fact": "event.amount", "op": "gte", "value": 50000},
                 {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]},
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True},
    "R-ATO-03": {"when": {"all": [
        {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False},
}


async def main(path):
    night = json.load(open(path))
    texts = []
    for d in night["deliveries"]:
        e = d["event"]
        rs = e.get("rules") or (e.get("config") or {}).get("rules")
        if rs:
            texts += [(r["id"], r["text"]) for r in rs["rules"]]
    bad = 0
    print("provider:", compiler.PROVIDER, "model:", compiler.MODEL or "(auto)")
    for rid, text in texts:
        t0 = time.time()
        got = await compiler.compile_text(text)
        same = json.dumps(got, sort_keys=True) == json.dumps(EXPECTED.get(rid), sort_keys=True)
        bad += not same
        print(f"{'OK  ' if same else 'DIFF'} {rid} {time.time()-t0:.1f}s")
        if not same:
            print("  got:", json.dumps(got))
    sys.exit(1 if bad else 0)

asyncio.run(main(sys.argv[1]))
