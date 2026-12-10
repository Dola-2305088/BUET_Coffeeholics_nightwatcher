"""Built-in facts and history features (Rule Language §1.5, §1.6, §2).

History is the list of processed events of the night, in seq order; each item is
(event_dict, ts_datetime). Features are computed from it on demand.
"""
from datetime import timedelta
from .timeutil import parse_ts, parse_date, whole_minutes, DHAKA

OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
MISSING = None


def get_path(ev, path):
    """event.<path> lookup; returns None when absent or null."""
    cur = ev
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


# Keys: how a past event is matched with the current one.
KEYS = {
    "account": "account_id",
    "customer": "customer.id",
    "card": "card_id",
    "device": "device_id",
    "payee": "counterparty.account_id",
}


def _amount_at_least(n):
    return lambda e: isinstance(e.get("amount"), int) and e["amount"] >= n


def _amount_at_most(n):
    return lambda e: isinstance(e.get("amount"), int) and e["amount"] <= n


def _failed(e):
    return e.get("success") is False


def _succeeded(e):
    return e.get("success") is True


def _new_payee(e):
    return get_path(e, "counterparty.first_seen") is None


# name -> spec
# kind: count | distinct | sum | max | last | mins_since
FEATURES = {
    "f.agents_90m": dict(kind="distinct", field="agent_id", types=("MFS_CASHOUT",), key="account", window=90, inc=True),
    "f.bills_20m": dict(kind="count", types=("BILL_PAY",), key="account", window=20),
    "f.card_30m": dict(kind="count", types=("CARD_TXN",), key="card", window=30),
    "f.card_cnt_5m": dict(kind="count", types=("CARD_TXN",), key="card", window=5),
    "f.card_count_10m": dict(kind="count", types=("CARD_TXN",), key="card", window=10),
    "f.card_max_120m": dict(kind="max", types=("CARD_TXN",), key="card", window=120, inc=True),
    "f.card_max_30m": dict(kind="max", types=("CARD_TXN",), key="card", window=30),
    "f.card_txn_15m": dict(kind="count", types=("CARD_TXN",), key="card", window=15),
    "f.cash_count_60m": dict(kind="count", types=("MFS_CASHOUT",), key="customer", window=60),
    "f.cash_max_45m": dict(kind="max", types=("MFS_CASHOUT",), key="account", window=45),
    "f.cashouts_10m": dict(kind="count", types=("MFS_CASHOUT",), key="account", window=10),
    "f.cp_senders_30m": dict(kind="distinct", field="account_id", types=("TRANSFER",), key="payee", window=30, inc=True),
    "f.cust_amt_60m": dict(kind="sum", types=("TRANSFER", "LOGIN"), key="customer", window=60),
    "f.dev_big_60m": dict(kind="count", types=("TRANSFER", "MFS_CASHOUT"), key="device", window=60, filt=_amount_at_least(10000)),
    "f.dev_fail_30m": dict(kind="count", types=("LOGIN",), key="device", window=30, filt=_failed),
    "f.dev_people_60m": dict(kind="distinct", field="customer.id", types=("LOGIN", "TRANSFER"), key="device", window=60),
    "f.devices_60m": dict(kind="distinct", field="device_id", types=("LOGIN",), key="customer", window=60),
    "f.failed_25m": dict(kind="count", types=("LOGIN",), key="customer", window=25, filt=_failed),
    "f.last_memo": dict(kind="last", field="memo", types=("TRANSFER",), key="account"),
    "f.last_out_memo": dict(kind="last", field="memo", types=("TRANSFER", "MFS_CASHOUT"), key="account"),
    "f.last_reset_method": dict(kind="last", field="method", types=("PASSWORD_RESET",), key="customer"),
    "f.mins_since_device_change": dict(kind="mins_since", types=("DEVICE_CHANGE",), key="customer"),
    "f.mins_since_fail": dict(kind="mins_since", types=("LOGIN",), key="customer", filt=_failed),
    "f.mins_since_login": dict(kind="mins_since", types=("LOGIN",), key="customer", filt=_succeeded),
    "f.mins_since_out": dict(kind="mins_since", types=OUT_TYPES, key="account"),
    "f.mins_since_reset": dict(kind="mins_since", types=("PASSWORD_RESET",), key="customer"),
    "f.mins_since_sim_swap": dict(kind="mins_since", types=("SIM_SWAP",), key="customer"),
    "f.new_device": dict(kind="last", field="new_device_id", types=("DEVICE_CHANGE",), key="customer"),
    "f.out_cnt_60m": dict(kind="count", types=OUT_TYPES, key="account", window=60),
    "f.out_new_sum_90m": dict(kind="sum", types=("TRANSFER",), key="account", window=90, filt=_new_payee),
    "f.out_sum_30m_inc": dict(kind="sum", types=OUT_TYPES, key="account", window=30, inc=True),
    "f.payers_60m": dict(kind="distinct", field="account_id", types=("TRANSFER",), key="payee", window=60),
    "f.senders_15m": dict(kind="distinct", field="account_id", types=("TRANSFER",), key="payee", window=15, inc=True),
    "f.senders_to_cp_60m": dict(kind="distinct", field="account_id", types=("TRANSFER",), key="payee", window=60, inc=True),
    "f.small_card_10m": dict(kind="count", types=("CARD_TXN",), key="card", window=10, filt=_amount_at_most(100)),
    "f.tr_max_60m": dict(kind="max", types=("TRANSFER",), key="account", window=60),
}
for n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{n}m"] = dict(kind="count", types=("LOGIN",), key="customer", window=n, filt=_failed)
for n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{n}m"] = dict(kind="count", types=OUT_TYPES, key="account", window=n)
for n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{n}m"] = dict(kind="sum", types=OUT_TYPES, key="account", window=n)

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}

EVENT_FIELDS = {
    "event." + p for p in (
        "type amount account_id customer.id customer.segment customer.age_band "
        "customer.account_age_days customer.last_active_days customer.avg_monthly_out "
        "customer.home_geo geo device_id rail memo counterparty.account_id counterparty.bank "
        "counterparty.name counterparty.first_seen agent_id card_id merchant.id merchant.category "
        "merchant.country entry_mode biller_category source source_country success old_device_id "
        "new_device_id method beneficiary.account_id beneficiary.bank beneficiary.name ref_seq verdict"
    ).split()
}


def _jkey(v):
    """Distinct-count key: values of different JSON types differ."""
    return (type(v).__name__, v)


def compute_feature(name, ev, ts, history):
    spec = FEATURES[name]
    key_path = KEYS[spec["key"]]
    key_val = get_path(ev, key_path)
    if key_val is None:
        return MISSING
    types, filt = spec["types"], spec.get("filt")
    kind = spec["kind"]
    lo = ts - timedelta(minutes=spec["window"]) if "window" in spec else None

    def qualifies(e, ets):
        if e.get("type") not in types:
            return False
        if get_path(e, key_path) != key_val or get_path(e, key_path) is None:
            return False
        if filt and not filt(e):
            return False
        if lo is not None and not (lo <= ets <= ts):
            return False
        return True

    if kind in ("last", "mins_since"):
        for e, ets in reversed(history):
            if qualifies(e, ets):
                if kind == "last":
                    v = e.get(spec["field"])
                    return v if v is not None else MISSING
                return whole_minutes(ets, ts)
        return MISSING

    items = [e for e, ets in history if qualifies(e, ets)]
    if spec.get("inc") and qualifies(ev, ts):
        items.append(ev)
    if kind == "count":
        return len(items)
    if kind == "distinct":
        vals = {_jkey(get_path(e, spec["field"])) for e in items if get_path(e, spec["field"]) is not None}
        return len(vals)
    amounts = [e["amount"] for e in items if isinstance(e.get("amount"), int) and not isinstance(e.get("amount"), bool)]
    if kind == "sum":
        return sum(amounts)
    if kind == "max":
        return max(amounts) if amounts else MISSING
    raise ValueError(kind)


def compute_builtin(name, ev, ts, ctx):
    """ctx: dict with available balance, confirmed_fraud set, history."""
    t = ev.get("type")
    if t not in OUT_TYPES:
        return MISSING
    if name == "account.balance":
        return ctx["balance"]
    if name == "txn.hour":
        return ts.astimezone(DHAKA).hour
    if name == "txn.geo_is_home":
        if ev.get("geo") is None:
            return MISSING
        return ev["geo"] == get_path(ev, "customer.home_geo")
    if name == "txn.amount_pct_of_monthly_avg":
        avg = get_path(ev, "customer.avg_monthly_out") or 0
        return (ev["amount"] * 100) // max(1, avg)
    if t != "TRANSFER":
        return MISSING
    cp = ev.get("counterparty") or {}
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        d = parse_date(cp.get("first_seen"))
        if d is None:
            return MISSING
        return (ts.astimezone(DHAKA).date() - d).days
    if name == "counterparty.confirmed_fraud":
        return cp.get("account_id") in ctx["confirmed_fraud"]
    if name == "counterparty.mins_since_beneficiary_add":
        cust = get_path(ev, "customer.id")
        for e, ets in reversed(ctx["history"]):
            if (e.get("type") == "BENEFICIARY_ADD" and get_path(e, "customer.id") == cust
                    and get_path(e, "beneficiary.account_id") == cp.get("account_id")):
                return whole_minutes(ets, ts)
        return MISSING
    return MISSING


def lookup_fact(name, ev, ts, ctx):
    """Value of any keyword; None (missing) for undefined names."""
    if name in EVENT_FIELDS:
        return get_path(ev, name[len("event."):])
    if name in BUILTINS:
        return compute_builtin(name, ev, ts, ctx)
    if name in FEATURES:
        return compute_feature(name, ev, ts, ctx["history"])
    return MISSING


def is_reported_fact(name):
    """Facts echoed in the response: built-ins and features, never event.* or unknown names."""
    return name in BUILTINS or name in FEATURES
