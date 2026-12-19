"""Currency prices from OANDA's practice (demo) server. Read only: this app never places an order with OANDA.

Needs OANDA_API_TOKEN, a personal access token from a free OANDA demo account (set in Railway by the owner, never in code).
Pairs use OANDA's own spelling, EUR_USD, so nothing in the app mistakes them for crypto pairs like BTC/USD.
Currencies trade from Sunday 5 pm to Friday 5 pm New York time.
"""
import os
import time
import re
import urllib.parse
from datetime import datetime, timedelta, timezone

BASE = "https://api-fxpractice.oanda.com/v3"
PAIRS = ["EUR_USD", "GBP_USD", "USD_JPY", "USD_CAD", "AUD_USD", "XAU_USD"]
ADDED = ["USD_CAD", "AUD_USD", "XAU_USD"]   # added 12/18/2026: oil-linked, risk-linked, and gold
FX_OK = re.compile(r"^[A-Z]{3}_[A-Z]{3}$")
FEE = 0.0001                      # assumed cost per fill: about one pip of spread on the big pairs
FEES = {"USD_CAD": 0.00015, "AUD_USD": 0.00015,   # a little wider than the euro, pound and yen
        "XAU_USD": 0.0002}                          # gold: about 40-50 cents of spread on an ounce near $2,500, half of it on each fill


def fee(sym): return FEES.get(sym, FEE)


def is_fx(sym): return bool(FX_OK.match(str(sym)))


def ready(): return bool(os.environ.get("OANDA_API_TOKEN"))


def headers():
    return {"Authorization": "Bearer " + os.environ.get("OANDA_API_TOKEN", ""), "Accept-Datetime-Format": "UNIX"}


LINK = {"ok": 0.0, "tick": 0.0, "rejected": False, "error": ""}      # what the last OANDA calls said: when one worked, the time of the newest quote, whether the token was refused


def note_reply(ok, code=0, tick=0.0, error=""):
    """Remember how an OANDA call went, so the banner can tell a refused token from closed markets."""
    if ok:
        LINK["ok"], LINK["rejected"], LINK["error"] = time.time(), False, ""
        if tick: LINK["tick"] = max(LINK["tick"], tick)
    elif code in (401, 403): LINK["rejected"], LINK["error"] = True, f"HTTP {code}"
    else: LINK["error"] = error[:80]


def link(now):
    """The forex banner, split into token problems, closed markets and live prices: {state, text}."""
    if not ready() or LINK["rejected"]: return {"state": "auth", "text": "OANDA_API_TOKEN missing or rejected"}
    if not is_open(now): return {"state": "closed", "text": "OANDA connected · FX markets closed until Sunday 5:00 PM ET"} if LINK["ok"] else {"state": "closed", "text": "FX markets closed until Sunday 5:00 PM ET"}
    if not LINK["tick"] or now - LINK["tick"] > 600:
        return {"state": "stale", "text": "OANDA: no recent price" + (f" ({LINK['error']})" if LINK["error"] else "") if LINK["ok"] or LINK["error"] else "OANDA: waiting for the first price"}
    return {"state": "live", "text": f"OANDA live · last tick {max(0, int(now - LINK['tick']))}s ago"}


def eastern(t):
    """New York wall-clock time for a UTC datetime."""
    def sunday(month, n):
        d = datetime(t.year, month, 1, tzinfo=timezone.utc)
        return d + timedelta(days=(6 - d.weekday()) % 7 + 7 * (n - 1))
    summer = sunday(3, 2).replace(hour=7) <= t < sunday(11, 1).replace(hour=6)
    return t - timedelta(hours=4 if summer else 5)


def is_open(now):
    """Sunday 5 pm to Friday 5 pm New York time."""
    et = eastern(datetime.fromtimestamp(now, timezone.utc))
    wd, h = et.weekday(), et.hour
    if wd == 5: return False
    if wd == 6: return h >= 17
    if wd == 4: return h < 17
    return True


def mid(c, k): return (float(c["bid"][k]) + float(c["ask"][k])) / 2


def candles(get_json, sym, granularity="M15", count=None, start=None, end=None):
    """OANDA candles with bid and ask, oldest first, complete or not."""
    q = {"granularity": granularity, "price": "BA"}
    if count: q["count"] = count
    if start: q["from"] = f"{start:.0f}"
    if end: q["to"] = f"{end:.0f}"
    try: reply = get_json(f"{BASE}/instruments/{sym}/candles?{urllib.parse.urlencode(q)}", None, headers()) or {}
    except Exception as e:
        note_reply(False, getattr(e, "code", 0), error=f"{type(e).__name__}"); raise
    note_reply(True)
    return [c for c in reply.get("candles") or [] if "bid" in c and "ask" in c]


def as_candle(c): return [float(c["time"]), mid(c, "o"), mid(c, "h"), mid(c, "l"), mid(c, "c")]


def fetch_market(get_json, sym):
    """The same shape the desk uses for crypto and stocks: quote, closed 15-minute bars with volume, and recent candles."""
    hist = candles(get_json, sym, "M15", count=200)
    last = (candles(get_json, sym, "S5", count=1) or hist[-1:])[-1]
    done = [c for c in hist if c.get("complete")]
    note_reply(True, tick=float(last["time"]) + 5)
    return {"symbol": sym, "bid": float(last["bid"]["c"]), "ask": float(last["ask"]["c"]), "time": float(last["time"]) + 5,
            "bars": [(float(c["time"]), mid(c, "c")) for c in done], "vols": [float(c.get("volume") or 0) for c in done],
            "candles": [as_candle(c) for c in hist][-96:]}


def fetch_range(get_json, sym, granularity, start, count):
    return [as_candle(c) for c in candles(get_json, sym, granularity, start=start)][-count:]


def fetch_bars(get_json, sym, start_ts, end_ts):
    """Every 15-minute candle between two times, for a replay. OANDA gives at most 5,000 per request."""
    out, t = [], start_ts
    for _ in range(10):
        got = candles(get_json, sym, "M15", start=t, end=end_ts)
        got = [c for c in got if c.get("complete")]
        if not got: break
        out += [as_candle(c) for c in got]
        t = float(got[-1]["time"]) + 900
        if len(got) < 4900 or t >= end_ts: break
    return out
