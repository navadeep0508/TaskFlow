from datetime import datetime, timedelta


def humanize_datetime(value):
    if not value:
        return ""
    delta = datetime.utcnow() - value
    seconds = delta.total_seconds()
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        minutes = int(seconds // 60)
        return f"{minutes}m ago"
    if seconds < 86400:
        hours = int(seconds // 3600)
        return f"{hours}h ago"
    if seconds < 86400 * 30:
        days = int(seconds // 86400)
        return f"{days}d ago"
    return value.strftime("%d %b %Y")


def format_hours(hours):
    if hours in (None, ""):
        return "—"
    value = float(hours)
    if value < 1:
        return f"{int(round(value * 60))}m"
    return f"{value:.1f}h"
