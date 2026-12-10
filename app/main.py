import asyncio
import json
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .session import Session
from .validate import validate_shape, Invalid, MONEY

app = FastAPI(title="Night Watch")
SESSIONS: dict[str, Session] = {}
_create_lock = asyncio.Lock()
SESSION_TTL = 3 * 3600


def err(status, code):
    return JSONResponse({"error": code}, status_code=status)


@app.api_route("/health", methods=["GET", "HEAD"])  # HEAD for uptime monitors
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return err(400, "MALFORMED_JSON")
    try:
        validate_shape(ev)
    except Invalid as e:
        return err(400, e.code)

    sid = ev["session_id"]
    async with _create_lock:
        sess = SESSIONS.get(sid)
        if sess is None:
            if ev["type"] != "SESSION_START":
                return err(400, "UNKNOWN_SESSION")
            sess = SESSIONS[sid] = Session(sid, ev)

    if ev["type"] in MONEY and ev["account_id"] not in sess.balance:
        return err(400, "UNKNOWN_ACCOUNT")
    if (ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL"
            and ev["counterparty"]["account_id"] not in sess.balance):
        return err(400, "UNKNOWN_ACCOUNT")

    status, body = await sess.submit(ev)
    return JSONResponse(body, status_code=status)


@app.on_event("startup")
async def _janitor():
    from . import compiler
    asyncio.ensure_future(compiler.warmup())
    async def loop():
        while True:
            await asyncio.sleep(600)
            cutoff = time.time() - SESSION_TTL
            for sid in [s for s, v in SESSIONS.items() if v.last_touch < cutoff]:
                SESSIONS.pop(sid, None)
    asyncio.ensure_future(loop())


@app.get("/rules/{session_id}")
async def show_rules(session_id: str):
    """Transparency view (not used by the grader): the live ruleset of a night, each rule's
    English text side by side with the exact rule it was compiled to."""
    from . import compiler
    sess = SESSIONS.get(session_id)
    if sess is None or sess.rules is None:
        return err(404, "UNKNOWN_SESSION")
    slot = sess.rules
    raw = {r["id"]: r for r in slot.raw.get("rules", [])}
    out = {"version": slot.raw.get("version"), "default": slot.default,
           "compiler": {"provider": compiler.PROVIDER,
                        "model": compiler.MODEL or (compiler._gemini_models[0] if compiler._gemini_models else None)}}
    if not slot.task.done():
        out["status"] = "compiling"
    elif slot.task.exception() is not None:
        out["status"] = "compilation_failed"
    else:
        out["status"] = "compiled"
        out["rules"] = [{"id": r["id"], "priority": r["priority"], "text": raw[r["id"]]["text"],
                         "compiled": r["compiled"]} for r in slot.task.result()]
    return out
