"""Time-of-day entry windows (plain code). They only decide when a NEW position may open: exits, stops and profit locks run at every hour.

Stocks and micro futures: the first 15 minutes after the open are whipsaw and 11:30 to 2:00 is the lunchtime lull, so new entries wait for 9:45-11:30 and 2:00-3:45 pm Eastern.
Forex: new entries only in the busy hours, 8:00 am to 2:00 pm Eastern (the London/New York overlap and the main New York session). The London open (3:00-8:00 am) can be switched on with
FX_LONDON_OPEN; the late New York afternoon and the Asian hours are the thin ones and stay shut."""
from datetime import datetime, timezone

import fx

STOCK_WINDOWS = ((9 * 60 + 45, 11 * 60 + 30), (14 * 60, 15 * 60 + 45))      # minutes after midnight Eastern
FX_LONDON_OPEN = False
FX_WINDOWS = ((8 * 60, 14 * 60),)
FX_WINDOWS_WITH_LONDON = ((3 * 60, 14 * 60),)
PREFIX = "outside entry session"          # what a blocked buy's reason starts with (guards.RULES counts it)


def minutes(now):
    t = fx.eastern(datetime.fromtimestamp(now, timezone.utc))
    return t.hour * 60 + t.minute, t.weekday()


def _hm(m): return f"{m // 60 % 12 or 12}:{m % 60:02d} {'am' if m < 720 else 'pm'}"


def why_not(kind, now):
    """'' when a new entry may open at this time, else the reason in words. kind: 'stocks' (also micro futures) or 'fx'."""
    mins, wd = minutes(now)
    if kind == "stocks":
        if any(a <= mins < b for a, b in STOCK_WINDOWS): return ""
        if mins < STOCK_WINDOWS[0][0]: return f"{PREFIX}: the opening 15 minutes are whipsaw, entries open at 9:45 am ET"
        if mins < STOCK_WINDOWS[1][0]: return f"{PREFIX}: midday chop, entries resume at 2:00 pm ET"
        return f"{PREFIX}: after 3:45 pm ET no new entries"
    if kind == "fx":
        wins = FX_WINDOWS_WITH_LONDON if FX_LONDON_OPEN else FX_WINDOWS
        if any(a <= mins < b for a, b in wins): return ""
        return f"{PREFIX}: forex entries only {_hm(wins[0][0])} to {_hm(wins[0][1])} ET (active sessions), not the thin late-day and Asian hours"
    return ""


def describe(kind):
    if kind == "stocks": return "New entries only 9:45-11:30 am and 2:00-3:45 pm ET (not the opening 15 minutes or midday chop); exits and stops run at all hours"
    if kind == "fx": return "New entries only 8:00 am-2:00 pm ET (London/New York overlap and the main New York session); exits and stops run at all hours"
    return ""
