"""The app's day: midnight to midnight New York time, so "today" matches the owner's day and the stock market's, not UTC."""
from datetime import datetime, timezone

import fx


def day(now):
    """'2026-12-16' for the New York date at this moment."""
    return fx.eastern(datetime.fromtimestamp(now, timezone.utc)).strftime("%Y-%m-%d")


def midnight(now):
    """The moment the current New York day began, in seconds since 1970."""
    utc = datetime.fromtimestamp(now, timezone.utc)
    et = fx.eastern(utc)
    return now - (et.hour * 3600 + et.minute * 60 + et.second + et.microsecond / 1e6)
