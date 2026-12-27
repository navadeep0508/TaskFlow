import json
import re
from datetime import date, datetime, time, timedelta

from models.base import utcnow


def clean_text(value, max_length=None, default=""):
    if value is None:
        return default
    text = str(value).strip()
    if max_length:
        return text[:max_length]
    return text


def to_int(value, default=None):
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def to_float(value, default=None):
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def parse_bool(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in ("1", "true", "on", "yes")


def parse_date(value):
    """Return a date or None. Raises ValueError for invalid input."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value).strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("Use the date format YYYY-MM-DD.")


def parse_due_datetime(value):
    """Due dates are stored as UTC datetimes; date-only input means end of that day."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time(23, 59, 59))
    text = str(value).strip()
    if len(text) <= 10:
        parsed = parse_date(text)
        return datetime.combine(parsed, time(23, 59, 59)) if parsed else None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        raise ValueError("Use the date format YYYY-MM-DD.")


def parse_start_datetime(value):
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time(0, 0, 0))
    text = str(value).strip()
    if len(text) <= 10:
        parsed = parse_date(text)
        return datetime.combine(parsed, time(0, 0, 0)) if parsed else None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        raise ValueError("Use the date format YYYY-MM-DD.")


def json_load(value, default=None):
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def json_dump(value):
    return json.dumps(value, separators=(",", ":"), default=str)


def slugify(value, max_length=60):
    text = re.sub(r"[^a-z0-9]+", "-", (value or "").strip().lower()).strip("-")
    return text[:max_length] or "item"


def valid_color(value, default="#2f6f5e"):
    if not value:
        return default
    text = str(value).strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}", text):
        return text.lower()
    return default


def iso(value):
    return value.isoformat() if value else None


def parse_date_range(args, default_days=30, max_days=366):
    """Read `start` and `end` from a mapping (request.args) with safe defaults."""
    today = utcnow().date()
    end_raw = args.get("end") or args.get("to")
    start_raw = args.get("start") or args.get("from")
    try:
        end = parse_date(end_raw) or today
    except ValueError:
        end = today
    try:
        start = parse_date(start_raw) or (end - timedelta(days=default_days))
    except ValueError:
        start = end - timedelta(days=default_days)
    if start > end:
        start, end = end, start
    if (end - start).days > max_days:
        start = end - timedelta(days=max_days)
    return start, end
