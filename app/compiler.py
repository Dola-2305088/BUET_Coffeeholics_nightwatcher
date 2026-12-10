"""Compile a rule's English text into the exact rule language with the Claude API.

Only rule texts from the ruleset are sent to the model, never customer memos or other
event data. Results are cached by text, so the same text is compiled once per process.
"""
import asyncio
import time
import json
import os
import re
from pathlib import Path

from .features import FEATURES, BUILTINS, EVENT_FIELDS

# Import the SDKs at startup, not inside a request: on a small instance (0.1 CPU) importing google.genai
# takes seconds and would block the event loop, so the 8 s response deadline timers could not fire.
try:
    from google import genai as _genai
    from google.genai import types as _gtypes
except ImportError:  # only needed for the Gemini provider
    _genai = _gtypes = None
try:
    import anthropic as _anthropic
except ImportError:
    _anthropic = None

# Provider: "gemini" (free tier available) or "anthropic". Picked from whichever key is set.
PROVIDER = os.environ.get("NW_PROVIDER") or ("anthropic" if os.environ.get("ANTHROPIC_API_KEY") and not os.environ.get("GEMINI_API_KEY") else "gemini")
# Gemini: if NW_MODEL is not set, the newest available "flash" model is picked at first use.
MODEL = os.environ.get("NW_MODEL") or ("" if PROVIDER == "gemini" else "claude-opus-5-5")
EFFORT = os.environ.get("NW_EFFORT", "low")
CALL_TIMEOUT = float(os.environ.get("NW_LLM_TIMEOUT", "20"))
THINKING = os.environ.get("NW_THINKING", "LOW")
CHUNK = int(os.environ.get("NW_CHUNK", "10"))  # rules per compile call
HEDGE_AFTER = float(os.environ.get("NW_HEDGE_AFTER", "60"))  # seconds before also asking the next model  # Gemini 3.x thinking level: MINIMAL, LOW, MEDIUM, HIGH

REFERENCE = (Path(__file__).parent / "rule_language.txt").read_text(encoding="utf-8")
KEYWORDS = sorted(EVENT_FIELDS) + sorted(BUILTINS) + sorted(FEATURES)

SYSTEM = f"""You translate one fraud rule, written in English by a bank's risk desk, into an exact
JSON rule. Follow the reference below exactly: its conventions (section 1.7) guarantee every
text has exactly one meaning, and the keyword table (section 2) is the only source of fact names.

You receive one or more rules, each with an id. Translate each rule on its own.
Output ONLY one JSON object, no prose, no code fences:
{{"rules": [{{"id": <id>, "when": <condition>, "then": {{"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <reason>, "freeze": true|false}}, "stop": true|false}}, ...]}}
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

_clients = {}
_cache: dict[str, dict] = {}

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}


class CompileError(Exception):
    pass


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
    return {"when": rule["when"], "then": {"decision": th["decision"], "reason": th["reason"],
                                           "freeze": th["freeze"]}, "stop": rule["stop"]}


def _extract_json(text):
    text = text.strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise CompileError("no json")
    return json.loads(m.group(0))


def _version_key(name):
    nums = [int(x) for x in re.findall(r"\d+", name.split("/")[-1])]
    return nums


_gemini_models: list[str] = []


_discover_lock = None
_cooldown: dict[str, float] = {}  # model -> time until which it is skipped (rate-limited / gone)


async def _gemini_candidates(client):
    """Models to try, best first: NW_MODEL if set, then available Flash models, newest stable first.
    Discovered once per process (concurrent callers wait for the same discovery)."""
    global _discover_lock
    if _gemini_models:
        return _gemini_models
    if _discover_lock is None:
        _discover_lock = asyncio.Lock()
    async with _discover_lock:
        if _gemini_models:
            return _gemini_models
        return await _discover(client)


async def _discover(client):
    names = []
    try:
        async for m in await client.aio.models.list():
            actions = getattr(m, "supported_actions", None) or []
            short = (m.name or "").split("/")[-1]
            if "generateContent" in actions and "flash" in short and not re.search(
                    r"image|tts|audio|live|embed|thinking|exp|omni", short):
                names.append(short)
    except Exception as e:
        print("model list failed:", repr(e)[:200])
    # Each model has its own free daily quota, so every Flash model is a fallback. Full Flash first
    # (most accurate), then previews, then Flash-Lite as a last resort.
    full = [n for n in names if "lite" not in n]
    lite = [n for n in names if "lite" in n]
    stable = sorted((n for n in full if "preview" not in n), key=_version_key, reverse=True)
    preview = sorted((n for n in full if "preview" in n), key=_version_key, reverse=True)
    lite = sorted(lite, key=lambda n: ("preview" in n, [-x for x in _version_key(n)]))
    order = ([MODEL] if MODEL else []) + stable + preview + lite
    if not order:
        order = ["gemini-3.6-flash", "gemini-3.5-flash"]
    seen = []
    for n in order:
        if n not in seen:
            seen.append(n)
    _gemini_models.extend(seen)
    print("Gemini model order:", _gemini_models)
    return _gemini_models


def _gemini_client():
    if "g" not in _clients:
        _clients["g"] = _genai.Client(api_key=os.environ.get("GEMINI_API_KEY"))
    return _clients["g"]


async def warmup():
    """Called at server start: create the client and discover models before the first night arrives."""
    if PROVIDER == "gemini" and _genai is not None and os.environ.get("GEMINI_API_KEY"):
        try:
            await _gemini_candidates(_gemini_client())
        except Exception as e:
            print("warmup failed:", repr(e)[:200])


async def _call_gemini(name, user):
    types = _gtypes
    client = _gemini_client()
    cfg = dict(system_instruction=SYSTEM, temperature=0, response_mime_type="application/json")
    if not name.startswith("gemini-2"):
        cfg["thinking_config"] = types.ThinkingConfig(thinking_level=THINKING)  # less thinking = faster
    try:
        resp = await asyncio.wait_for(client.aio.models.generate_content(
            model=name, contents=user, config=types.GenerateContentConfig(**cfg)), CALL_TIMEOUT)
    except Exception as e:
        if "thinking" not in str(e).lower() or "thinking_config" not in cfg:
            raise
        cfg.pop("thinking_config")  # model doesn't accept a thinking level: retry plainly
        resp = await asyncio.wait_for(client.aio.models.generate_content(
            model=name, contents=user, config=types.GenerateContentConfig(**cfg)), CALL_TIMEOUT)
    text = resp.text or ""
    _extract_json(text)  # a reply that isn't JSON counts as a failure of this model
    return text


async def _ask_gemini(user):
    """Hedged call: start on the best model; if it has not answered within HEDGE_AFTER seconds, or it
    fails (overloaded, rate-limited, bad output), also start the next model. First good answer wins,
    and its model moves to the front of the list."""
    all_models = await _gemini_candidates(_gemini_client())
    now = time.monotonic()
    models = [m for m in all_models if _cooldown.get(m, 0) <= now] or list(all_models)
    tasks, errors, idx = {}, [], 0

    def launch():
        nonlocal idx
        name = models[idx]
        idx += 1
        tasks[asyncio.ensure_future(_call_gemini(name, user))] = name

    launch()
    try:
        while tasks:
            can_hedge = idx < len(models)
            done, _ = await asyncio.wait(list(tasks), timeout=HEDGE_AFTER if can_hedge else None,
                                         return_when=asyncio.FIRST_COMPLETED)
            if not done:
                launch()  # slow: hedge with the next model
                continue
            for t in done:
                name = tasks.pop(t)
                if t.exception() is None:
                    if name in all_models and all_models[0] != name:
                        all_models.remove(name)
                        all_models.insert(0, name)
                    print("compiled with", name)
                    return t.result()
                msg = str(t.exception())
                if "PerDay" in msg or "per day" in msg:
                    _cooldown[name] = time.monotonic() + 3600  # daily quota used up: skip for an hour
                elif "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                    _cooldown[name] = time.monotonic() + 60   # rate-limited: rest this model for a minute
                elif "404" in msg or "NOT_FOUND" in msg:
                    _cooldown[name] = time.monotonic() + 3600  # not available to this key
                errors.append(f"{name}: {t.exception()!r}"[:200])
                print("model failed:", errors[-1])
            if idx < len(models):
                launch()  # a model failed: try the next one right away
        raise CompileError(("all Gemini models failed: " + " | ".join(errors))[:600])
    finally:
        for t in tasks:
            t.cancel()


async def _ask_anthropic(user):
    if "a" not in _clients:
        _clients["a"] = _anthropic.AsyncAnthropic(timeout=CALL_TIMEOUT, max_retries=1)
    resp = await _clients["a"].messages.create(
        model=MODEL, max_tokens=8000,
        system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral", "ttl": "1h"}}],
        output_config={"effort": EFFORT},
        messages=[{"role": "user", "content": user}])
    if resp.stop_reason == "refusal":
        raise CompileError("refusal")
    return "".join(b.text for b in resp.content if b.type == "text")


async def _compile_batch(items):
    """items: list of (id, text). One model call for the whole batch (keeps free-tier request counts low)."""
    user = "Rules:\n" + json.dumps([{"id": i, "text": t} for i, t in items], ensure_ascii=False, indent=1)
    ask = _ask_gemini if PROVIDER == "gemini" else _ask_anthropic
    last = None
    for attempt in range(2):
        try:
            out = _extract_json(await ask(user))
            by_id = {r.get("id"): r for r in out.get("rules", []) if isinstance(r, dict)}
            result = {}
            for i, t in items:
                if i not in by_id:
                    raise CompileError(f"missing rule {i}")
                result[t] = _validate(by_id[i])
            return result
        except Exception as e:  # bad JSON, rate limit, timeout: retry with backoff
            last = e
            print("compile attempt failed:", repr(e)[:300])
            await asyncio.sleep(1.0 * (attempt + 1))
    raise CompileError(str(last))


async def compile_text(text):
    if text not in _cache:
        _cache.update(await _compile_batch([("R", text)]))
    return _cache[text]


async def compile_ruleset(rs):
    """Returns list of {id, priority, enabled, compiled}. Raises CompileError on any failure.
    Disabled rules are not compiled (they are skipped completely)."""
    enabled = [r for r in (rs.get("rules") or []) if r.get("enabled")]
    todo = list(dict.fromkeys(r["text"] for r in enabled if r["text"] not in _cache))
    if todo:
        # Small calls in parallel (up to CHUNK rules each): much lower latency than one big call, while
        # big rulesets still use few requests (free-tier per-minute limits). Rate-limited calls fall over
        # to the next model and are retried with backoff in _compile_batch.
        chunks = [todo[i:i + CHUNK] for i in range(0, len(todo), CHUNK)]
        results = await asyncio.gather(*(_compile_batch([(f"R{j}", t) for j, t in enumerate(c)]) for c in chunks))
        for res in results:
            _cache.update(res)
    return [dict(id=r["id"], priority=r["priority"], enabled=True, compiled=_cache[r["text"]])
            for r in enabled]
