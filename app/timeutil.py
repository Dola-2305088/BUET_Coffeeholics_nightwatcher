"""Timestamp helpers. All event timestamps are YYYY-MM-DDTHH:MM:SS+06:00 (Dhaka)."""
import re
from datetime import datetime, timedelta, timezone, date

DHAKA = timezone(timedelta(hours=6))
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_ts(s):
    """Return an aware datetime, or None if s is not a valid timestamp string."""
    if not isinstance(s, str) or not TS_RE.match(s):
        return None
    try:
        return datetime.fromisoformat(s).astimezone(DHAKA)
    except ValueError:
        return None


def parse_date(s):
    if not isinstance(s, str) or not DATE_RE.match(s):
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def whole_minutes(earlier, later):
    return int((later - earlier).total_seconds() // 60)
