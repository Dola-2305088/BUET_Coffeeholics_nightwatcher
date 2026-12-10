"""Per-night state, ordering, idempotency and the decision pipeline (Problem Statement §6, §10)."""
import asyncio
import json
import time

from . import compiler
from .features import OUT_TYPES, lookup_fact, is_reported_fact
from .rules import order_rules, run_rules, facts_read
from .timeutil import parse_ts, DHAKA
from .validate import MONEY_IN, MONEY_OUT

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
# Every /decide must answer within 8 s of arrival. Deadlines are measured from when the request arrived.
ACK_DEADLINE = 5.5    # SESSION_START / RULES_UPDATE: ACK by then even if compilation is still running
MONEY_DEADLINE = 5.8  # money events: wait for a still-compiling ruleset at most until then


def canon(ev):
    """Payload identity for duplicate detection. received_at is network metadata, so ignore it."""
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"}, sort_keys=True, ensure_ascii=False)


class RulesetSlot:
    """A ruleset being compiled (or compiled). `task` resolves to the compiled rules list or raises."""

    def __init__(self, raw, previous):
        self.raw = raw
        self.default = raw.get("default") or {"decision": "APPROVE", "reason": "NONE"}
        self.previous = previous
        self.task = asyncio.ensure_future(compiler.compile_ruleset(raw))

    async def resolve(self, deadline):
        """Rules to use: this ruleset once compiled; if compilation failed, or is still running at the
        deadline, the previous ruleset (or no rules with this ruleset's default at night start)."""
        try:
            rules = await asyncio.wait_for(asyncio.shield(self.task), max(0.0, deadline - time.monotonic()))
            return order_rules(rules), self.default
        except asyncio.TimeoutError:
            print("ruleset still compiling at deadline; using previous ruleset")
        except Exception:
            pass
        if self.previous is None:
            return [], self.default
        return await self.previous.resolve(deadline)


class Session:
    def __init__(self, sid, start_event):
        self.sid = sid
        cfg = start_event["config"]
        self.cfg = cfg
        self.gap = cfg["gap_timeout_ms"] / 1000.0
        self.hold_cap = cfg["hold_capacity_per_hour"]
        self.balance = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
        self.frozen = set()
        self.rules = None  # RulesetSlot
        self.responses = {}  # seq -> (canon, status, body)
        self.next_seq = 1
        self.given_up = set()
        self.pending = {}  # seq -> (canon, event, future)
        self.history = []  # (event, ts)
        self.events_by_seq = {}
        self.holds = {}  # seq -> dict(amount, account, internal_to, open)
        self.hold_used = {}
        self.confirmed_fraud = set()
        self.lock = asyncio.Lock()
        self.gap_task = None
        self.last_touch = time.time()

    # ---------- ordering ----------
    async def submit(self, ev):
        """Returns (status, body) for a validated event of this session."""
        self.last_touch = time.time()
        seq, c = ev["seq"], canon(ev)
        async with self.lock:
            if seq in self.responses:
                stored_c, st, body = self.responses[seq]
                return (st, body) if stored_c == c else (409, {"error": "PAYLOAD_MISMATCH"})
            if seq in self.given_up or seq < self.next_seq:
                return 409, {"error": "STALE_SEQ"}
            if seq in self.pending:
                pc, _, fut, _ = self.pending[seq]
                if pc != c:
                    return 409, {"error": "PAYLOAD_MISMATCH"}
            else:
                fut = asyncio.get_running_loop().create_future()
                self.pending[seq] = (c, ev, fut, time.monotonic())
                await self._pump()
        return await fut

    async def _pump(self):
        """Process every event that is next in line. Caller holds the lock."""
        while self.next_seq in self.pending:
            c, ev, fut, arrived = self.pending.pop(self.next_seq)
            try:
                st, body = await self._process(ev, arrived)
            except Exception as e:  # never let one event kill the night
                st, body = 200, dict(ACK)
                print("process error", self.sid, ev.get("seq"), repr(e))
            self.responses[ev["seq"]] = (c, st, body)
            self.next_seq += 1
            if not fut.done():
                fut.set_result((st, body))
        if self.pending and self.gap_task is None:
            self.gap_task = asyncio.ensure_future(self._gap_wait(self.next_seq))

    async def _gap_wait(self, waiting_for):
        await asyncio.sleep(self.gap)
        async with self.lock:
            self.gap_task = None
            if self.next_seq == waiting_for and waiting_for not in self.pending and self.pending:
                self.given_up.add(waiting_for)
                self.next_seq += 1
            await self._pump()

    # ---------- processing ----------
    async def _process(self, ev, arrived):
        t = ev["type"]
        ts = parse_ts(ev["ts"])
        if t == "SESSION_START":
            self.rules = RulesetSlot(ev["config"]["rules"], None)
            res = await self._ack_after_compile(arrived + ACK_DEADLINE)
        elif t == "RULES_UPDATE":
            self.rules = RulesetSlot(ev["rules"], self.rules)
            res = await self._ack_after_compile(arrived + ACK_DEADLINE)
        elif t in MONEY_IN:
            res = self._money_in(ev)
        elif t in MONEY_OUT:
            res = await self._money_out(ev, ts, arrived + MONEY_DEADLINE)
        elif t == "ANALYST_VERDICT":
            self._verdict(ev)
            res = (200, dict(ACK))
        else:
            res = (200, dict(ACK))
        self.history.append((ev, ts))
        self.events_by_seq[ev["seq"]] = ev
        return res

    async def _ack_after_compile(self, deadline):
        slot = self.rules
        try:
            await asyncio.wait_for(asyncio.shield(slot.task), max(0.0, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            return 200, dict(ACK)  # still compiling: later events wait for it
        except Exception as e:
            print("compile failed", self.sid, repr(e))
            return 422, {"error": "COMPILATION_FAILED"}
        return 200, dict(ACK)

    def _money_in(self, ev):
        acct = ev["account_id"]
        self.balance[acct] += ev["amount"]
        return 200, {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                     "balance_after": self.balance[acct], "facts": {},
                     "explanation": f"Credit of {ev['amount']} Taka; money coming in is always approved."}

    async def _money_out(self, ev, ts, deadline):
        acct, amt = ev["account_id"], ev["amount"]
        avail = self.balance[acct]

        def sys_decline(code, why):
            return 200, {"decision": "DECLINE", "reason_codes": [code], "matched_rules": [], "actions": [],
                         "balance_after": avail, "facts": {}, "explanation": why}

        if acct in self.frozen:
            return sys_decline("ACCOUNT_FROZEN", f"Account {acct} is frozen.")
        if avail < amt:
            return sys_decline("INSUFFICIENT_FUNDS", f"Available balance {avail} is less than {amt}.")

        ordered, default = await self.rules.resolve(deadline)
        ctx = {"balance": avail, "confirmed_fraud": self.confirmed_fraud, "history": self.history}
        cache = {}

        def get(name):
            if name not in cache:
                cache[name] = lookup_fact(name, ev, ts, ctx)
            return cache[name]

        decision, reasons, matched = run_rules(ordered, default, get)

        facts = {}
        for r in ordered:
            for name in facts_read(r["compiled"]["when"], []):
                if is_reported_fact(name) and name not in facts:
                    facts[name] = get(name)

        matched_ids = [r["id"] for r in matched]
        if decision == "HOLD":
            hour = ts.astimezone(DHAKA).strftime("%Y-%m-%dT%H")
            if self.hold_used.get(hour, 0) >= self.hold_cap:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.hold_used[hour] = self.hold_used.get(hour, 0) + 1

        actions = []
        if decision == "DECLINE" and any(
                r["compiled"]["then"]["decision"] == "DECLINE" and r["compiled"]["then"].get("freeze") for r in matched):
            actions = [{"type": "FREEZE", "account_id": acct}]
            self.frozen.add(acct)

        internal_to = None
        if ev["type"] == "TRANSFER" and ev.get("rail") == "INTERNAL":
            internal_to = ev["counterparty"]["account_id"]
        if decision == "APPROVE":
            self.balance[acct] -= amt
            if internal_to:
                self.balance[internal_to] += amt
        elif decision == "HOLD":
            self.balance[acct] -= amt
            self.holds[ev["seq"]] = dict(amount=amt, account=acct, internal_to=internal_to, open=True)

        fact_txt = ", ".join(f"{k}={json.dumps(v)}" for k, v in facts.items())
        if matched_ids:
            expl = f"{decision} by {', '.join(matched_ids)} ({', '.join(reasons)}); facts: {fact_txt}."
        else:
            expl = f"{decision}: no rule matched, ruleset default ({', '.join(reasons)}); facts: {fact_txt}."
        return 200, {"decision": decision, "reason_codes": reasons, "matched_rules": matched_ids,
                     "actions": actions, "balance_after": self.balance[acct], "facts": facts,
                     "explanation": expl}

    def _verdict(self, ev):
        ref = ev["ref_seq"]
        verdict = ev["verdict"]
        hold = self.holds.get(ref)
        if hold and hold["open"]:
            hold["open"] = False
            if verdict == "FRAUD":
                self.balance[hold["account"]] += hold["amount"]
            elif hold["internal_to"]:
                self.balance[hold["internal_to"]] += hold["amount"]
        ref_ev = self.events_by_seq.get(ref)
        if verdict == "FRAUD" and ref_ev and ref_ev.get("type") == "TRANSFER":
            self.confirmed_fraud.add(ref_ev["counterparty"]["account_id"])
