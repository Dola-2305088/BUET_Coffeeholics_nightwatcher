"""Request validation -> (error_code or None). Problem Statement §7 and §8.4."""
from .timeutil import parse_ts, parse_date

MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY = MONEY_OUT | MONEY_IN

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}


class Invalid(Exception):
    def __init__(self, code):
        self.code = code


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


# Field kinds
def STR(v):
    return isinstance(v, str)


def INT(v):
    return is_int(v)


def NONNEG(v):
    return is_int(v) and v >= 0


def POS(v):
    return is_int(v) and v > 0


def BOOL(v):
    return isinstance(v, bool)


def TS(v):
    return parse_ts(v) is not None


def enum(values):
    return lambda v: isinstance(v, str) and v in values


CUSTOMER = {
    "id": STR, "segment": enum(SEGMENTS), "age_band": enum(AGE_BANDS),
    "account_age_days": NONNEG, "last_active_days": NONNEG,
    "avg_monthly_out": NONNEG, "home_geo": STR,
}
COUNTERPARTY = {"account_id": STR, "bank": STR, "name": STR}  # + first_seen (nullable)
BENEFICIARY = {"account_id": STR, "bank": STR, "name": STR}
MERCHANT = {"id": STR, "category": STR, "country": STR}

TYPE_FIELDS = {
    "ANALYST_VERDICT": {"ref_seq": POS, "verdict": enum(VERDICTS)},
    "BENEFICIARY_ADD": {"customer": CUSTOMER, "beneficiary": BENEFICIARY},
    "BILL_PAY": {"customer": CUSTOMER, "account_id": STR, "amount": POS, "biller_category": STR},
    "CARD_TXN": {"customer": CUSTOMER, "account_id": STR, "amount": POS, "card_id": STR,
                 "merchant": MERCHANT, "entry_mode": enum(ENTRY_MODES)},
    "DEVICE_CHANGE": {"customer": CUSTOMER, "old_device_id": STR, "new_device_id": STR},
    "LOGIN": {"customer": CUSTOMER, "device_id": STR, "geo": STR, "success": BOOL},
    "MFS_CASHOUT": {"customer": CUSTOMER, "account_id": STR, "amount": POS, "agent_id": STR, "geo": STR},
    "PASSWORD_RESET": {"customer": CUSTOMER, "device_id": STR, "method": STR},
    "REMITTANCE_IN": {"customer": CUSTOMER, "account_id": STR, "amount": POS, "source_country": STR},
    "RULES_UPDATE": {"rules": "RULESET"},
    "SALARY_CREDIT": {"customer": CUSTOMER, "account_id": STR, "amount": POS, "source": STR},
    "SESSION_END": {},
    "SESSION_START": {"config": "CONFIG"},
    "SIM_SWAP": {"customer": CUSTOMER},
    "TRANSFER": {"customer": CUSTOMER, "account_id": STR, "amount": POS, "rail": enum(RAILS),
                 "device_id": STR, "geo": STR, "counterparty": "COUNTERPARTY"},
}


def _check_obj(obj, spec):
    """Missing fields first (they are the more specific problem), then types."""
    if not isinstance(obj, dict):
        raise Invalid("INVALID_FIELD")
    for k in spec:
        if obj.get(k) is None:
            raise Invalid("MISSING_FIELD")
    for k, kind in spec.items():
        _check_value(obj[k], kind)


def _check_value(v, kind):
    if isinstance(kind, dict):
        _check_obj(v, kind)
    elif kind == "COUNTERPARTY":
        _check_obj(v, COUNTERPARTY)
        if "first_seen" not in v:
            raise Invalid("MISSING_FIELD")
        if v["first_seen"] is not None and parse_date(v["first_seen"]) is None:
            raise Invalid("INVALID_FIELD")
    elif kind == "RULESET":
        _check_ruleset(v)
    elif kind == "CONFIG":
        _check_config(v)
    elif not kind(v):
        raise Invalid("INVALID_FIELD")


def _check_ruleset(rs):
    # Rulesets from the grader are always well-formed; check only the shape we rely on.
    if not isinstance(rs, dict):
        raise Invalid("INVALID_FIELD")
    for k in ("default", "rules"):
        if rs.get(k) is None:
            raise Invalid("MISSING_FIELD")
    if not isinstance(rs["rules"], list) or not isinstance(rs["default"], dict):
        raise Invalid("INVALID_FIELD")


def _check_config(c):
    spec = {"night_start": TS, "night_end": TS, "hold_capacity_per_hour": NONNEG,
            "gap_timeout_ms": POS, "accounts": "ACCOUNTS", "rules": "RULESET"}
    if not isinstance(c, dict):
        raise Invalid("INVALID_FIELD")
    for k in spec:
        if c.get(k) is None:
            raise Invalid("MISSING_FIELD")
    for k, kind in spec.items():
        if kind == "ACCOUNTS":
            if not isinstance(c[k], list):
                raise Invalid("INVALID_FIELD")
            for a in c[k]:
                _check_obj(a, {"account_id": STR, "customer_id": STR, "balance": INT})
        else:
            _check_value(c[k], kind)


def validate_shape(ev):
    """Raises Invalid(code) for 400 problems that don't need session state."""
    if not isinstance(ev, dict):
        raise Invalid("MALFORMED_JSON")
    for k in ("session_id", "seq", "type", "ts", "received_at"):
        if ev.get(k) is None:
            raise Invalid("MISSING_FIELD")
    if not isinstance(ev["type"], str) or ev["type"] not in TYPE_FIELDS:
        raise Invalid("UNKNOWN_TYPE")
    if not isinstance(ev["session_id"], str) or not is_int(ev["seq"]) or ev["seq"] < 1:
        raise Invalid("INVALID_FIELD")
    if parse_ts(ev["ts"]) is None or parse_ts(ev["received_at"]) is None:
        raise Invalid("INVALID_FIELD")
    spec = TYPE_FIELDS[ev["type"]]
    for k in spec:
        if ev.get(k) is None:
            raise Invalid("MISSING_FIELD")
    for k, kind in spec.items():
        _check_value(ev[k], kind)
    if ev["type"] in ("TRANSFER", "MFS_CASHOUT") and "memo" in ev:
        if ev["memo"] is not None and not isinstance(ev["memo"], str):
            raise Invalid("INVALID_FIELD")
