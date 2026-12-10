"""Rule evaluation (Rule Language §1.1-1.4) and decision combination."""
import unicodedata

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def jtype(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "list"
    if isinstance(v, dict):
        return "obj"
    return "other"


def _num(v):
    return jtype(v) in ("int", "float")


def _same(a, b):
    return jtype(a) == jtype(b) and a == b


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(op, fact, value):
    if op == "is_missing":
        return fact is None
    if fact is None:
        return False
    if op == "eq":
        return _same(fact, value)
    if op == "neq":
        return jtype(fact) == jtype(value) and fact != value
    if op in ("gt", "gte", "lt", "lte"):
        if not (_num(fact) and _num(value)):
            return False
        return {"gt": fact > value, "gte": fact >= value, "lt": fact < value, "lte": fact <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(_same(fact, x) for x in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fact, str) or not isinstance(value, list):
            return False
        f = _norm(fact)
        return any(isinstance(x, str) and _norm(x) in f for x in value)
    return False


def eval_cond(cond, get):
    if "all" in cond:
        return all(eval_cond(c, get) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, get) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], get)
    return eval_leaf(cond.get("op"), get(cond.get("fact")), cond.get("value"))


def facts_read(cond, out):
    """Collect every fact name a condition reads, in first-seen order."""
    if "all" in cond or "any" in cond:
        for c in cond.get("all", cond.get("any", [])):
            facts_read(c, out)
    elif "not" in cond:
        facts_read(cond["not"], out)
    elif "fact" in cond and cond["fact"] not in out:
        out.append(cond["fact"])
    return out


def order_rules(rules):
    """rules: list of dicts with id, priority, enabled, compiled. Enabled only, in evaluation order."""
    return sorted((r for r in rules if r["enabled"]), key=lambda r: (r["priority"], r["id"]))


def run_rules(ordered, default, get):
    """Returns (decision, reason_codes, matched_rule_dicts)."""
    matched = []
    for r in ordered:
        c = r["compiled"]
        if eval_cond(c["when"], get):
            matched.append(r)
            if c.get("stop"):
                break
    if not matched:
        return default.get("decision", "APPROVE"), [default.get("reason", "NONE")], []
    return combine(matched) + (matched,)


def combine(matched):
    """ASSUMPTION (the spec does not say): the most severe decision among matched rules wins;
    reason_codes are the distinct reasons of matched rules with that decision, in evaluation
    order, ignoring NONE unless nothing else is left. Change here if the organizers clarify."""
    decision = max((r["compiled"]["then"]["decision"] for r in matched), key=lambda d: SEVERITY[d])
    reasons = []
    for r in matched:
        th = r["compiled"]["then"]
        if th["decision"] == decision and th["reason"] not in reasons:
            reasons.append(th["reason"])
    non_none = [x for x in reasons if x != "NONE"]
    return decision, (non_none or ["NONE"])
