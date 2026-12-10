"""Compile a rule's English text into the exact rule language with the Claude API.

Only rule texts from the ruleset are sent to the model, never customer memos or other
event data. Results are cached by text, so the same text is compiled once per process.
"""
import asyncio
import json
import os
import re
from pathlib import Path

import anthropic

from .features import FEATURES, BUILTINS, EVENT_FIELDS

MODEL = os.environ.get("NW_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("NW_EFFORT", "low")
CALL_TIMEOUT = float(os.environ.get("NW_LLM_TIMEOUT", "20"))

REFERENCE = (Path(__file__).parent / "rule_language.txt").read_text(encoding="utf-8")
KEYWORDS = sorted(EVENT_FIELDS) + sorted(BUILTINS) + sorted(FEATURES)

SYSTEM = f"""You translate one fraud rule, written in English by a bank's risk desk, into an exact
JSON rule. Follow the reference below exactly: its conventions (section 1.7) guarantee every
text has exactly one meaning, and the keyword table (section 2) is the only source of fact names.

Output ONLY one JSON object, no prose, no code fences:
{{"when": <condition>, "then": {{"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <reason>, "freeze": true|false}}, "stop": true|false}}
<condition> is {{"fact": <keyword>, "op": <op>, "value": <value>}} | {{"all": [...]}} | {{"any": [...]}} | {{"not": <condition>}}.
ops: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing (value null).
reasons: ACCOUNT_TAKEOVER, MULE_ACTIVITY, SOCIAL_ENGINEERING_SCAM, CARD_TESTING, DORMANT_REACTIVATION, NONE.

Rules of translation:
- "X or more"/"at least X" = gte; "X or less"/"no more than X" = lte; "more than X" = gt; "less than X" = lt.
- "N minutes ago or less" about the latest earlier event of a kind = the matching f.mins_since_* feature with lte N.
- Keep numbers, strings and their types exactly as said ("the number 1" is 1, "the string \\"7000\\"" is "7000").
  Quoted text values are copied exactly, with case, spacing and Bangla kept.
- Enum values said in plain words map to the exact enum (e.g. "elderly customers" -> "ELDERLY", "aged 60 or more" -> "60+", "sent by RTGS" -> "RTGS").
- "is one of"/"is none of" = in/not_in with every element in order; "contains any of these, ignoring case" = contains_any.
- "it is not the case that ..." = not over that group. "is missing or null" = is_missing.
- Event types: "it's a transfer" = {{"fact":"event.type","op":"eq","value":"TRANSFER"}}, and likewise for the other types.
- "a payee they have never paid before" = counterparty.is_new eq true.
- If the text mentions something the keyword table does not define (a score, a window the table lacks),
  still write a leaf for it with a fact name that is clearly not a keyword (e.g. "undefined.risk_score"). Never
  substitute a nearby keyword: e.g. failed logins in 40 minutes is NOT f.failed_logins_45m.
- freeze is true only if the text says to freeze the account. stop is true for "don't check any further rules",
  false for "keep checking the rest".
- Add nothing the text does not say.

Defined keywords: {", ".join(KEYWORDS)}

REFERENCE DOCUMENT:
{REFERENCE}
"""

_client = None
_cache: dict[str, dict] = {}
_inflight: dict[str, asyncio.Future] = {}

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}


class CompileError(Exception):
    pass


def client():
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(timeout=CALL_TIMEOUT, max_retries=1)
    return _client


def _check_cond(c, depth=0):
    if depth > 8 or not isinstance(c, dict):
        raise CompileError("bad condition")
    if "all" in c or "any" in c:
        kids = c.get("all", c.get("any"))
        if not isinstance(kids, list):
            raise CompileError("bad group")
        for k in kids:
            _check_cond(k, depth + 1)
    elif "not" in c:
        _check_cond(c["not"], depth + 1)
    else:
        if not isinstance(c.get("fact"), str) or c.get("op") not in OPS:
            raise CompileError("bad leaf")
        if c["op"] in ("in", "not_in", "contains_any") and not isinstance(c.get("value"), list):
            raise CompileError("list op without list")


def _validate(rule):
    if not isinstance(rule, dict) or "when" not in rule or "then" not in rule:
        raise CompileError("shape")
    _check_cond(rule["when"])
    th = rule["then"]
    if th.get("decision") not in DECISIONS or th.get("reason") not in REASONS:
        raise CompileError("then")
    th["freeze"] = bool(th.get("freeze")) and th["decision"] == "DECLINE"
    rule["stop"] = bool(rule.get("stop"))
    return rule


def _extract_json(text):
    text = text.strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise CompileError("no json")
    return json.loads(m.group(0))


async def _call(text):
    resp = await client().messages.create(
        model=MODEL,
        max_tokens=4000,
        system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral", "ttl": "1h"}}],
        output_config={"effort": EFFORT},
        messages=[{"role": "user", "content": f"Rule text:\n{text}"}],
    )
    if resp.stop_reason == "refusal":
        raise CompileError("refusal")
    out = "".join(b.text for b in resp.content if b.type == "text")
    return _validate(_extract_json(out))


async def compile_text(text):
    if text in _cache:
        return _cache[text]
    if text in _inflight:
        return await _inflight[text]
    fut = asyncio.get_running_loop().create_future()
    _inflight[text] = fut
    try:
        last = None
        for _ in range(2):
            try:
                rule = await _call(text)
                _cache[text] = rule
                fut.set_result(rule)
                return rule
            except (CompileError, json.JSONDecodeError, anthropic.APIError) as e:
                last = e
        raise CompileError(str(last))
    except Exception as e:
        if not fut.done():
            fut.set_exception(e)
            fut.exception()  # mark retrieved
        raise
    finally:
        _inflight.pop(text, None)


async def compile_ruleset(rs):
    """Returns list of {id, priority, enabled, compiled}. Raises CompileError on any failure.
    Disabled rules are not compiled (they are skipped completely)."""
    rules = rs.get("rules") or []
    enabled = [r for r in rules if r.get("enabled")]
    compiled = await asyncio.gather(*(compile_text(r["text"]) for r in enabled))
    return [dict(id=r["id"], priority=r["priority"], enabled=True, compiled=c)
            for r, c in zip(enabled, compiled)]
