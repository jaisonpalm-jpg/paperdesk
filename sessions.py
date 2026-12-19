"""Time-of-day entry windows (plain code). They only decide when a NEW position may open: exits, stops and profit locks run at every hour.

Stocks and micro futures: the first 15 minutes after the open are whipsaw and 11:30 to 2:00 is the lunchtime lull, so new entries wait for 9:45-11:30 and 2:00-3:45 pm Eastern.
Forex: new entries only in the busy hours, 8:00 am to 2:00 pm Eastern (the London/New York overlap and the main New York session). The London open (3:00-8:00 am) can be switched on with
FX_LONDON_OPEN; the late New York afternoon and the Asian hours are the thin ones and stay shut."""
from datetime import datetime, timezone

import fx
import setups, setupveto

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


# --- the midday exception (stocks and micro futures): 11:30 am - 2:00 pm ET ---
MIDDAY = (11 * 60 + 30, 14 * 60)
VOL_MULT = 1.5            # the last finished 15-minute bar must trade at least this many times the recent average bar volume
VOL_LOOKBACK = 20         # bars in that average (needs at least 6)
MIDDAY_SIZE = 0.5
LEASH = 90 * 60           # a midday entry that has not made LEASH_GAIN after this long is closed
LEASH_GAIN = 0.005


def is_midday(now):
    mins, wd = minutes(now)
    return wd < 5 and MIDDAY[0] <= mins < MIDDAY[1]


def _done(candles, now):
    return sorted((c for c in candles or [] if c[0] + 900 <= now), key=lambda c: c[0])


def midday_check(candles, sym, now):
    """(True, info, '') when a midday entry is allowed: the last finished bar's volume is at least 1.5x the recent average and its close is on the right side of today's VWAP.
    Longs only: the Team shorts desk runs on flipped prices, so 'above VWAP' there means the real price is below it. info holds the breakout bar for the failed-breakout exit."""
    d = _done(candles, now)
    if len(d) < 7: return False, None, "not enough bars for a volume average"
    last, prev = d[-1], d[-1 - VOL_LOOKBACK:-1]
    vols = [c[5] if len(c) > 5 else 0 for c in prev]
    avg = sum(vols) / len(vols) if vols else 0
    lv = last[5] if len(last) > 5 else 0
    if avg <= 0 or lv <= 0: return False, None, "no volume data"
    if lv < VOL_MULT * avg: return False, None, f"volume {lv / avg:.1f}x the recent average, needs {VOL_MULT}x"
    vw = setupveto.vwap_today(candles, sym, now)
    if vw is None: return False, None, "no VWAP yet today"
    if last[4] <= vw: return False, None, "price not above today's VWAP"
    return True, {"t": last[0], "low": last[3], "t_in": now}, ""


def midday_exit(info, candles, sym, entry_t, gain, now):
    """'' or the reason a midday entry should close now: a later finished bar closed back under VWAP or under the breakout bar's low, or 90 minutes passed under +0.5%."""
    if not info: return ""
    later = [c for c in _done(candles, now) if c[0] > info["t"]]
    if later:
        c = later[-1]
        vw = setupveto.vwap_today(candles, sym, now)
        if c[4] < info["low"]: return f"Midday failed breakout: a 15-minute bar closed under the breakout bar's low ({info['low']:,.4g})."
        if vw is not None and c[4] < vw: return "Midday failed breakout: a 15-minute bar closed back under today's VWAP."
    if gain is not None and now - entry_t >= LEASH and gain < LEASH_GAIN:
        return f"Midday leash: {(now - entry_t) / 60:.0f} minutes without reaching +{LEASH_GAIN:.1%} after fees ({gain:+.2%})."
    return ""
