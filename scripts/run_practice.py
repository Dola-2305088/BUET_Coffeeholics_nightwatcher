#!/usr/bin/env python3
"""Replay a practice night (e.g. Night_Watch_Night_0.json) against a live Night Watch URL.

Usage: python run_practice.py https://your-app.onrender.com Night_Watch_Night_0.json [more nights...]

Deliveries in an "ooo" wave are sent concurrently (with small stagger, like the grader);
"seq" deliveries are sent one by one. Each response is compared field by field
(status, error, decision, reason_codes, matched_rules, actions, balance_after, each fact).
A fresh session_id is used per run so repeated runs don't collide.
"""
import json, sys, time, uuid, threading, urllib.request, urllib.error

GRADED = ["decision", "reason_codes", "matched_rules", "actions", "balance_after"]

def post(base, event):
    data = json.dumps(event).encode()
    req = urllib.request.Request(base.rstrip("/") + "/decide", data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            status, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read()
    except Exception as e:
        return None, {"_exception": str(e)}, time.time() - t0
    try:
        return status, json.loads(body), time.time() - t0
    except Exception:
        return status, {"_not_json": body[:200].decode(errors="replace")}, time.time() - t0

def compare(exp_status, exp, status, got):
    errs = []
    if status != exp_status:
        errs.append(f"status {status} != {exp_status}")
    if "error" in exp:
        if got.get("error") != exp["error"]:
            errs.append(f"error {got.get('error')!r} != {exp['error']!r}")
        return errs
    for k in GRADED:
        if k in exp and got.get(k) != exp[k]:
            errs.append(f"{k}: got {got.get(k)!r} want {exp[k]!r}")
    for fk, fv in (exp.get("facts") or {}).items():
        gv = (got.get("facts") or {}).get(fk)
        if gv != fv or type(gv) is not type(fv):
            errs.append(f"facts[{fk}]: got {gv!r} want {fv!r}")
    return errs

def run_night(base, path):
    night = json.load(open(path))
    sid = f"{night.get('night','N')}-{uuid.uuid4().hex[:8]}"
    print("session_id:", sid)
    dels = night["deliveries"]
    ooo_orders = [w.get("order") for w in night.get("waves", []) if w.get("kind") == "ooo"]
    passed = failed = 0
    i = 0
    while i < len(dels):
        wave = dels[i].get("wave", "seq")
        group = [dels[i]]
        if wave != "seq":
            j = i + 1
            while j < len(dels) and dels[j].get("wave") == wave:
                group.append(dels[j]); j += 1
        if wave != "seq" and ooo_orders:
            order = ooo_orders.pop(0) or []
            rank = {sq: k for k, sq in enumerate(order)}
            group.sort(key=lambda d: rank.get(d["event"].get("seq"), 1e9))
        results = [None] * len(group)
        def send(k, d):
            ev = dict(d["event"]); ev["session_id"] = sid
            results[k] = post(base, ev)
        threads = []
        for k, d in enumerate(group):
            t = threading.Thread(target=send, args=(k, d)); t.start(); threads.append(t)
            if len(group) > 1: time.sleep(0.05)
        for t in threads: t.join()
        for d, (status, got, dt) in zip(group, results):
            errs = compare(d["status"], d["body"], status, got)
            seq = d["event"].get("seq")
            tag = "PASS" if not errs else "FAIL"
            print(f"[{tag}] seq={seq} {d['event'].get('type')} wave={wave} {dt*1000:.0f}ms")
            for e in errs: print("       ", e)
            passed += not errs; failed += bool(errs)
        i += len(group)
    print(f"== {path}: {passed} passed, {failed} failed")
    return failed == 0

if __name__ == "__main__":
    base = sys.argv[1]
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/health", timeout=90) as r:
            print("health:", r.status, r.read().decode())
    except Exception as e:
        print("health FAILED:", e)
    ok = all([run_night(base, p) for p in sys.argv[2:]])
    sys.exit(0 if ok else 1)
