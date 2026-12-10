#!/usr/bin/env python3
"""Harder practice rules, written by us in the desk's published conventions (Rule Language §1.7),
with the exact translation each must compile to. Checks the live compiler in one batch, like a
real ruleset. Needs GEMINI_API_KEY (or ANTHROPIC_API_KEY).

Usage: python scripts/hard_rules.py
"""
import asyncio, json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import compiler
from app.features import FEATURES, BUILTINS, EVENT_FIELDS

UNDEF = "<undefined>"  # any fact name that is not a keyword is accepted here
KEYWORDS = FEATURES.keys() | BUILTINS | EVENT_FIELDS

def leaf(f, op, v): return {"fact": f, "op": op, "value": v}
def then(d, r, fr=False): return {"decision": d, "reason": r, "freeze": fr}

CASES = [
 ("H01", "Hold it for the analysts as mule activity when the number of different sending accounts that made transfers to this same payee account in the 15 minutes before this event, counting this one if it qualifies, is 3 or more, and keep checking the rest.",
  {"when": leaf("f.senders_15m", "gte", 3), "then": then("HOLD", "MULE_ACTIVITY"), "stop": False}),
 ("H02", "If the memo contains any of these, ignoring case: \"lottery\", \"prize\", \"পুরস্কার\", and the customer is in the elderly segment, decline it as a social engineering scam and don't check any further rules.",
  {"when": {"all": [leaf("event.memo", "contains_any", ["lottery", "prize", "পুরস্কার"]), leaf("event.customer.segment", "eq", "ELDERLY")]}, "then": then("DECLINE", "SOCIAL_ENGINEERING_SCAM"), "stop": True}),
 ("H03", "Approve it with no fraud reason and keep checking the rest if it is not the case that both the transfer is sent by RTGS and the payee's bank is \"Eastern Bank\".",
  {"when": {"not": {"all": [leaf("event.rail", "eq", "RTGS"), leaf("event.counterparty.bank", "eq", "Eastern Bank")]}}, "then": then("APPROVE", "NONE"), "stop": False}),
 ("H04", "When the customer is aged 60 or more and the place where the event was made is none of these: \"Dhaka\", \"Rajshahi\", hold it for the analysts as an account takeover and keep checking the rest.",
  {"when": {"all": [leaf("event.customer.age_band", "eq", "60+"), leaf("event.geo", "not_in", ["Dhaka", "Rajshahi"])]}, "then": then("HOLD", "ACCOUNT_TAKEOVER"), "stop": False}),
 ("H05", "If the device risk score is more than 80, decline it as an account takeover, freeze the account, and don't check any further rules.",
  {"when": leaf(UNDEF, "gt", 80), "then": then("DECLINE", "ACCOUNT_TAKEOVER", True), "stop": True}),
 ("H06", "If the customer has failed to log in 2 or more times in the 40 minutes before this event, hold it for the analysts as an account takeover and keep checking the rest.",
  {"when": leaf(UNDEF, "gte", 2), "then": then("HOLD", "ACCOUNT_TAKEOVER"), "stop": False}),
 ("H07", "Decline it as card testing and keep checking the rest when the amount is equal to the string \"7000\".",
  {"when": leaf("event.amount", "eq", "7000"), "then": then("DECLINE", "CARD_TESTING"), "stop": False}),
 ("H08", "If the merchant's category is one of an empty list of values, which is never true, approve it with no fraud reason and don't check any further rules.",
  {"when": leaf("event.merchant.category", "in", []), "then": then("APPROVE", "NONE"), "stop": True}),
 ("H09", "Decline it as a dormant reactivation and keep checking the rest when all of these are met: the customer was last active 365 days or more before tonight, the amount as a whole-number percentage of the customer's average monthly outgoing amount is 300 or more, and either the memo is missing or null or the method of this customer's latest earlier password reset is \"CALL_CENTER\".",
  {"when": {"all": [leaf("event.customer.last_active_days", "gte", 365), leaf("txn.amount_pct_of_monthly_avg", "gte", 300),
                    {"any": [leaf("event.memo", "is_missing", None), leaf("f.last_reset_method", "eq", "CALL_CENTER")]}]},
   "then": then("DECLINE", "DORMANT_REACTIVATION"), "stop": False}),
 ("H10", "Hold it for the analysts as a social engineering scam, and keep checking the rest, if this customer last added this payee as a beneficiary 30 minutes ago or less and the transfer rail is something other than INTERNAL.",
  {"when": {"all": [leaf("counterparty.mins_since_beneficiary_add", "lte", 30), leaf("event.rail", "neq", "INTERNAL")]}, "then": then("HOLD", "SOCIAL_ENGINEERING_SCAM"), "stop": False}),
 ("H11", "If the hour a clock in Dhaka showed when the payment happened is 1 or more, that hour is 4 or less, and whether the event was made in the customer's home city or district is false, decline it as an account takeover and keep checking the rest.",
  {"when": {"all": [leaf("txn.hour", "gte", 1), leaf("txn.hour", "lte", 4), leaf("txn.geo_is_home", "eq", False)]}, "then": then("DECLINE", "ACCOUNT_TAKEOVER"), "stop": False}),
 ("H12", "Decline it as card testing, and don't check any further rules, when the same card made 3 or more earlier card payments of 100 Taka or less in the 10 minutes before this one and the card was used online.",
  {"when": {"all": [leaf("f.small_card_10m", "gte", 3), leaf("event.entry_mode", "eq", "ONLINE")]}, "then": then("DECLINE", "CARD_TESTING"), "stop": True}),
]


def norm(c):
    """Comparable form: is_missing ignores its value; non-keyword facts become UNDEF."""
    if isinstance(c, dict):
        if "fact" in c:
            f = c["fact"] if c["fact"] in KEYWORDS or c["fact"] == UNDEF else UNDEF
            return {"fact": f, "op": c["op"], "value": None if c["op"] == "is_missing" else c.get("value")}
        return {k: norm(v) for k, v in c.items()}
    if isinstance(c, list):
        return [norm(x) for x in c]
    return c


def same(a, b):
    return json.dumps(norm(a), sort_keys=True, ensure_ascii=False) == json.dumps(norm(b), sort_keys=True, ensure_ascii=False)


async def main():
    rs = {"default": {"decision": "APPROVE", "reason": "NONE"},
          "rules": [{"id": i, "priority": n, "enabled": True, "text": t} for n, (i, t, _) in enumerate(CASES)]}
    print("provider:", compiler.PROVIDER, "model:", compiler.MODEL or "(auto)")
    t0 = time.time()
    got = {r["id"]: r["compiled"] for r in await compiler.compile_ruleset(rs)}
    print(f"compiled {len(CASES)} rules in one call: {time.time()-t0:.1f}s")
    bad = 0
    for i, text, want in CASES:
        ok = same(got[i], want)
        bad += not ok
        print(("OK  " if ok else "DIFF"), i)
        if not ok:
            print("  want:", json.dumps(norm(want), ensure_ascii=False))
            print("  got: ", json.dumps(norm(got[i]), ensure_ascii=False))
    print(f"== {len(CASES)-bad}/{len(CASES)} correct")

asyncio.run(main())
