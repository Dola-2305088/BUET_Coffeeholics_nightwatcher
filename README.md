# Night Watch — Byte City AI Hackathon (RUET CSE Fest 2K27)

A real-time fraud rule engine for the fictional Byte City Bank. It exposes `GET /health` and
`POST /decide`, keeps per-night state (balances, holds, freezes, history), puts events back in
order, answers duplicates idempotently, and compiles the risk desk's English rules into exact rules.

## Tech stack
- Python 3.12, FastAPI, Uvicorn (one worker; all state is in memory, keyed by `session_id`)
- asyncio: one lock per session plus an ordering buffer with the night's `gap_timeout_ms`
- Rule compiler: the Claude API (`anthropic` SDK), model from `NW_MODEL` (default `claude-opus-5-5`).
  Only rule texts are sent to the model, never customer memos or other event data. Results are cached by text.
- Hosting: Render web service (see `render.yaml`)

## Layout
| File | What it does |
|---|---|
| `app/main.py` | HTTP routes, JSON parsing, session lookup, account checks |
| `app/validate.py` | 400 validation (MISSING_FIELD, INVALID_FIELD, UNKNOWN_TYPE, …) |
| `app/session.py` | Ordering buffer, duplicates/409s, decision pipeline steps 1–7, holds, verdicts, freezes |
| `app/features.py` | Built-in facts and every `f.*` feature from the keyword table |
| `app/rules.py` | Condition evaluator (strict types, missing → false) and decision combination |
| `app/compiler.py` | English rule text → compiled rule JSON via Claude, with validation and caching |
| `app/rule_language.txt` | Rule Language reference used as the compiler's system prompt |
| `scripts/run_practice.py` | Replays a practice night against a URL and diffs every graded field |
| `scripts/check_compile.py` | Compiles Night 0 rule texts and compares with the official translations |

## Setup
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export ANTHROPIC_API_KEY=...        # needed for rule compilation
uvicorn app.main:app --port 8000 --workers 1
```
Test:
```bash
python scripts/check_compile.py Night_Watch_Night_0.json
python scripts/run_practice.py http://localhost:8000 Night_Watch_Night_0.json
python scripts/run_practice.py https://<deployed-url> Night_Watch_Night_0.json
```

## Deploy (Render)
New → Blueprint → this repo (uses `render.yaml`), set `ANTHROPIC_API_KEY`. Keep **one** instance
and one worker: state is in memory.

## Design notes / assumptions
- Duplicate detection compares the payload without `received_at`.
- When several non-stop rules match, the most severe decision wins (DECLINE > HOLD > APPROVE) and
  `reason_codes` lists the distinct reasons of the matched rules with that decision, in evaluation
  order. The spec does not state this; see `combine()` in `app/rules.py`.
- If a ruleset is still compiling after 6 s, the event is ACKed and later events wait for it.
  A failed compile answers 422 and keeps the previous ruleset (or the default with no rules).

## AI tools used
- Claude (Claude Code) helped read the problem pack, plan the work and draft code and test scripts.
- The deployed service calls the Claude API at runtime to translate rule texts.
