from datetime import datetime, timezone


def utcnow():
    """Naive UTC timestamp, consistent with the existing database columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)
