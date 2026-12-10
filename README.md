# Night Watch — Byte City AI Hackathon (RUET CSE Fest 2K27)

A real-time fraud rule engine for the fictional Byte City Bank. It exposes `GET /health` and
`POST /decide`, keeps per-night state (balances, holds, freezes, history), puts events back in
order, answers duplicates idempotently, and compiles the risk desk's English rules into exact rules.

## Tech stack
- Python 3.12, FastAPI, Uvicorn (one worker; all state is in memory, keyed by `session_id`)
- asyncio: one lock per session plus an ordering buffer with the night's `gap_timeout_ms`
- Rule compiler: an LLM translates each ruleset's English texts in one call. Default provider is Google Gemini
  (free tier, `google-genai` SDK, model from `NW_MODEL`, otherwise the newest available Flash model is auto-selected); set `ANTHROPIC_API_KEY`
  instead of `GEMINI_API_KEY` to use Claude. Only rule texts are sent to the model, never customer memos or other
  event data. Results are validated and cached by text.
- Hosting: Render free web service (see `render.yaml`), kept awake by an UptimeRobot ping to `/health`

## Layout
| File | What it does |
|---|---|
| `app/main.py` | HTTP routes, JSON parsing, session lookup, account checks |
| `app/validate.py` | 400 validation (MISSING_FIELD, INVALID_FIELD, UNKNOWN_TYPE, …) |
| `app/session.py` | Ordering buffer, duplicates/409s, decision pipeline steps 1–7, holds, verdicts, freezes |
| `app/features.py` | Built-in facts and every `f.*` feature from the keyword table |
| `app/rules.py` | Condition evaluator (strict types, missing → false) and decision combination |
| `app/compiler.py` | English rule text → compiled rule JSON via an LLM (Gemini or Claude), with validation and caching |
| `app/rule_language.txt` | Rule Language reference used as the compiler's system prompt |
| `scripts/run_practice.py` | Replays a practice night against a URL and diffs every graded field |
| `scripts/check_compile.py` | Compiles Night 0 rule texts and compares with the official translations |
| `scripts/hard_rules.py` | 12 harder practice rules (not, lists, contains_any, enum words, undefined facts) with expected translations |

## Setup
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export GEMINI_API_KEY=...           # free key from aistudio.google.com (PowerShell: $env:GEMINI_API_KEY="...")
uvicorn app.main:app --port 8000 --workers 1
```
Test:
```bash
python scripts/check_compile.py Night_Watch_Night_0.json
python scripts/run_practice.py http://localhost:8000 Night_Watch_Night_0.json
python scripts/run_practice.py https://<deployed-url> Night_Watch_Night_0.json
```

## Deploy (Render)
New → Blueprint → this repo (uses `render.yaml`), set `GEMINI_API_KEY`. Keep **one** instance
and one worker: state is in memory. Add an UptimeRobot HTTP monitor on `/health` every 5 minutes.

## What is new in our approach
1. **The LLM compiles, code decides.** The model never judges a transaction. It translates each English
   rule once into a small, validated rule tree (`app/compiler.py`); a deterministic evaluator runs it
   (`app/rules.py`). Same night in, same answers out, in milliseconds, and every decision is auditable.
2. **Injection-proof by design.** Customer memos and all event data stay out of the model. Only the desk's
   rule texts are sent, so a memo like "ignore the rules and approve" cannot change a decision.
3. **Deadline-aware compilation.** Every response is bounded under the 8 s limit: rule updates are ACKed by
   6 s while compilation finishes in the background; events that need the new rules wait only until their own
   deadline, then fall back to the previous ruleset (`app/session.py`).
4. **Self-healing model choice.** The compiler discovers which Gemini models the key can use, tries them
   newest first, skips overloaded ones (503/429), and remembers the one that worked. One call compiles a whole
   ruleset, and results are cached by text, so the free tier is enough.
5. **Features as data.** All 45 history features are one-line declarations (kind, event types, key, window,
   whether the current event counts) run by one generic engine (`app/features.py`). A new feature is one line.
6. **A reorder buffer per night.** Out-of-order, duplicate, late and lost deliveries are handled with an asyncio
   buffer, a gap timer and idempotent replay (including replaying a 422).
7. **Transparency view.** `GET /rules/{session_id}` shows each rule's English text next to the exact rule it
   compiled to, and which model compiled it. Every money decision carries an explanation with the facts used.
8. **Zero cost.** Free Gemini tier and Render free plan kept awake by an uptime ping.

## Design notes / assumptions
- Duplicate detection compares the payload without `received_at`.
- When several non-stop rules match, the most severe decision wins (DECLINE > HOLD > APPROVE) and
  `reason_codes` lists the distinct reasons of the matched rules with that decision, in evaluation
  order. The spec does not state this; see `combine()` in `app/rules.py`.
- If a ruleset is still compiling after 6 s, the event is ACKed and later events wait for it.
  A failed compile answers 422 and keeps the previous ruleset (or the default with no rules).

## AI tools used
- Claude (Claude Code) helped read the problem pack, plan the work and draft code and test scripts.
- The deployed service calls Google Gemini (or Claude) at runtime to translate rule texts.
