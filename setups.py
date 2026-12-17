"""Numbers the team reads instead of working them out: indicators computed by plain code, and how the current setup has played out before.

Models make arithmetic mistakes, so every number here is computed in code from 15-minute closes and handed to the bots as data.
The setup record looks back through about three weeks of the market's own 15-minute history, finds every earlier bar with the same
setup (trend and RSI zone), and counts how often the price an hour later had moved past the fee bar up or down. It is a base rate,
not a forecast. Nothing here places or blocks a trade.
"""
import threading
import time
from datetime import datetime, timezone

import decisions
import fx

HISTORY_DAYS = 21
REFRESH = 3600          # the whole history is fetched again at most hourly per market
RECENT = 600            # ...and its newest part every 10 minutes, so today's numbers stay current
AHEAD = 4               # bars: one hour later
MIN_SAMPLES = 12


def rsi(closes, n=14):
    if len(closes) <= n: return None
    gains = losses = 0.0
    for a, b in zip(closes[-n - 1:-1], closes[-n:]):
        d = b - a
        if d > 0: gains += d
        else: losses -= d
    if losses == 0: return 100.0 if gains else 50.0
    return 100 - 100 / (1 + gains / losses)


def ema(closes, n):
    if len(closes) < n: return None
    k, e = 2 / (n + 1), sum(closes[:n]) / n
    for c in closes[n:]: e = c * k + e * (1 - k)
    return e


def change(closes, bars):
    return closes[-1] / closes[-1 - bars] - 1 if len(closes) > bars and closes[-1 - bars] > 0 else None


def trend(closes):
    fast, slow = ema(closes, 20), ema(closes, 50)
    if fast is None or slow is None or slow <= 0: return None
    gap = fast / slow - 1
    return "up" if gap > 0.002 else "down" if gap < -0.002 else "flat"


def zone(r):
    return None if r is None else "low" if r < 35 else "high" if r > 65 else "middle"


def tag(closes):
    """The setup at the last close: (trend, RSI zone), or None with too little data."""
    t, z = trend(closes), zone(rsi(closes))
    return (t, z) if t and z else None


def pct(x): return f"{x * 100:+.2f}%"


def line(closes):
    """One line of indicators for the bots, from 15-minute closes oldest first."""
    if len(closes) < 16: return ""
    c = [float(x) for x in closes]
    r, t = rsi(c), trend(c)
    moves = [abs(b / a - 1) for a, b in zip(c[-15:-1], c[-14:]) if a > 0]
    vol = sum(moves) / len(moves) if moves else 0
    day = c[-96:]
    hi, lo = max(day), min(day)
    parts = [f"RSI(14) {r:.0f}" + (" (oversold zone)" if r < 30 else " (overbought zone)" if r > 70 else "") if r is not None else "",
             f"trend {t} (20-bar vs 50-bar average)" if t else "",
             "last hour " + pct(change(c, 4)) if change(c, 4) is not None else "",
             "last 4 hours " + pct(change(c, 16)) if change(c, 16) is not None else "",
             "last 24 hours " + pct(change(c, 96)) if change(c, 96) is not None else "",
             f"typical 15-minute move {vol * 100:.2f}%",
             f"range of the last {len(day) // 4} hours {lo:.6g} to {hi:.6g}; price is {pct(c[-1] / hi - 1)} from the high and {pct(c[-1] / lo - 1)} from the low" if hi > lo > 0 else ""]
    return "Computed by code from 15-minute closes, trust these over your own arithmetic: " + "; ".join(p for p in parts if p) + "."


def record(history, now_closes, symbol):
    """How the current setup played out in the market's history. history: 15-minute closes oldest first."""
    now_tag = tag(now_closes)
    if not now_tag or len(history) < 80: return ""
    bar = decisions.BAR[decisions.kind_of(symbol)]
    ups = downs = n = 0; total = 0.0
    for i in range(60, len(history) - AHEAD):
        if tag(history[i - 59:i + 1]) != now_tag: continue
        move = history[i + AHEAD] / history[i] - 1
        n += 1; total += move; ups += move >= bar; downs += move <= -bar
    t, z = now_tag
    name = f"trend {t}, RSI in the {z} zone"
    if n < MIN_SAMPLES: return f"Setup record ({name}): only {n} earlier cases in {HISTORY_DAYS} days, too few to count."
    return (f"Setup record ({name}), from {n} earlier cases in the last {HISTORY_DAYS} days of this market: an hour later the price had risen past "
            f"the fee bar ({bar * 100:.2f}%) {ups / n:.0%} of the time, fallen past it {downs / n:.0%}, and moved {pct(total / n)} on average. "
            "A base rate, not a forecast.")


# --- the bigger picture: computed from 15-minute candles [t, o, h, l, c, (volume)] ---
def kind(sym): return "crypto" if "/" in sym else "fx" if "_" in sym else "stock"


def day_of(t, sym):
    """The trading day a candle belongs to: New York date for stocks (regular hours only), UTC date otherwise; None outside stock hours."""
    if kind(sym) == "stock":
        e = fx.eastern(datetime.fromtimestamp(t, timezone.utc))
        mins = e.hour * 60 + e.minute
        return e.strftime("%Y-%m-%d") if e.weekday() < 5 and 570 <= mins < 960 else None
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")


def sessions(candles, sym):
    """{day: [candles]} in order."""
    out = {}
    for c in candles:
        d = day_of(c[0], sym)
        if d: out.setdefault(d, []).append(c)
    return out


def hourly(candles):
    out, cur = [], None
    for c in candles:
        h = int(c[0] // 3600)
        if h != cur: out.append(c[4]); cur = h
        else: out[-1] = c[4]
    return out


def bigger(candles, sym, now):
    """Trend on the hourly and daily view, and yesterday's and this week's levels. '' with too little data."""
    days = sessions(candles, sym)
    keys = sorted(days)
    if len(keys) < 3: return ""
    today = day_of(now, sym) or keys[-1]
    past = [k for k in keys if k < today]
    if not past: return ""
    price = candles[-1][4]
    y = days[past[-1]]
    yh, yl, yc = max(c[2] for c in y), min(c[3] for c in y), y[-1][4]
    week = [c for k in past[-5:] for c in days[k]]
    wh, wl = max(c[2] for c in week), min(c[3] for c in week)
    closes = [days[k][-1][4] for k in past]
    h = hourly(candles)
    parts = []
    t1 = trend(h)
    if t1: parts.append(f"hourly trend {t1}")
    if len(closes) >= 10:
        avg = sum(closes[-10:]) / 10
        parts.append(f"daily: price {pct(price / avg - 1)} vs its 10-day average" + (f", {pct(price / closes[-5] - 1)} over 5 days" if len(closes) >= 5 else ""))
    where = lambda lvl: f"{lvl:.6g} ({pct(price / lvl - 1)} away)"
    parts.append(f"yesterday's high {where(yh)}, low {where(yl)}, close {yc:.6g}")
    parts.append(f"this week's high {where(wh)}, low {where(wl)}")
    if price > yh: parts.append("trading above yesterday's high")
    elif price < yl: parts.append("trading below yesterday's low")
    return "Bigger picture: " + "; ".join(parts) + "."


def today_line(candles, sym, now):
    """VWAP, relative volume and (stocks) the opening range, for the current session. '' outside one."""
    days = sessions(candles, sym)
    today = day_of(now, sym)
    if not today or today not in days: return ""
    t = days[today]
    price, parts = t[-1][4], []
    vols = [c[5] if len(c) > 5 else 0 for c in t]
    if sum(vols) > 0:
        vwap = sum((c[2] + c[3] + c[4]) / 3 * v for c, v in zip(t, vols)) / sum(vols)
        parts.append(f"VWAP {vwap:.6g}; price is {pct(price / vwap - 1)} {'above' if price >= vwap else 'below'} it")
        n = len(t)
        prior = [sum((c[5] if len(c) > 5 else 0) for c in days[k][:n]) for k in sorted(days) if k < today][-10:]
        prior = [x for x in prior if x > 0]
        if len(prior) >= 5:
            rv = sum(vols) / (sum(prior) / len(prior))
            parts.append(f"volume so far is {rv:.1f}x its usual for this point in the session")
    if kind(sym) == "stock" and len(t) >= 2:
        hi, lo = max(c[2] for c in t[:2]), min(c[3] for c in t[:2])
        if len(t) > 2:
            spot = "above the opening range (a breakout)" if price > hi else "below the opening range (a breakdown)" if price < lo else "inside the opening range"
            parts.append(f"opening range (first 30 minutes) {lo:.6g} to {hi:.6g}; price is {spot}")
        else:
            parts.append(f"opening range forming: {lo:.6g} to {hi:.6g} so far")
    return ("Today: " + "; ".join(parts) + ".") if parts else ""


def strength(candles, bench, sym, bname, now):
    """How the market did against its benchmark (SPY for stocks, Bitcoin for coins) today and over 5 days."""
    a, b = sessions(candles, sym), sessions(bench, sym)
    today = day_of(now, sym)
    keys = sorted(k for k in a if k in b)
    if len(keys) < 6: return ""
    out = []
    if today in a and today in b:
        ra, rb = a[today][-1][4] / a[today][0][1] - 1, b[today][-1][4] / b[today][0][1] - 1
        out.append(f"today {pct(ra)} vs {bname} {pct(rb)}, " + ("stronger than the market" if ra - rb > 0.002 else "weaker than the market" if ra - rb < -0.002 else "moving with the market"))
    past = [k for k in keys if k != today][-6:]
    if len(past) >= 6:
        ra, rb = a[past[-1]][-1][4] / a[past[0]][-1][4] - 1, b[past[-1]][-1][4] / b[past[0]][-1][4] - 1
        out.append(f"5 days {pct(ra)} vs {bname} {pct(rb)}")
    return ("Against the market: " + "; ".join(out) + ".") if out else ""


class Setups:
    """Caches each market's history and answers record(symbol, closes) and context(symbol)."""

    def __init__(self, fetch, now=time.time, log=print):
        self.fetch, self.now, self.log = fetch, now, log     # fetch(symbol, start, end) -> candles [t, o, h, l, c, (volume)]
        self.hist, self.lock = {}, threading.Lock()

    def candles(self, symbol):
        """The market's 15-minute candles for about three weeks: refetched hourly, topped up every 10 minutes."""
        now = self.now()
        with self.lock: hit = self.hist.get(symbol)
        try:
            if not hit or now - hit[0] >= REFRESH:
                got = list(self.fetch(symbol, now - HISTORY_DAYS * 86400, now - 120))   # OANDA refuses an end time in the future; a little slack
                with self.lock: self.hist[symbol] = (now, got, now)
                return got
            if now - hit[2] >= RECENT and hit[1]:
                new = list(self.fetch(symbol, hit[1][-1][0] + 1, now - 120))
                merged = hit[1] + [c for c in new if c[0] > hit[1][-1][0]]
                with self.lock: self.hist[symbol] = (hit[0], merged, now)
                return merged
        except Exception as e:
            self.log(f"Setup record problem: {symbol}: {type(e).__name__} {e}")
            with self.lock: self.hist[symbol] = (now if not hit else hit[0], hit[1] if hit else [], now)
        return hit[1] if hit else []

    def history(self, symbol):
        return [float(c[4]) for c in self.candles(symbol)]

    def __call__(self, symbol, closes):
        return record(self.history(symbol), closes, symbol)

    def context(self, symbol):
        """The bigger picture, today's VWAP, volume and opening range, and strength against the market, as lines for the bots."""
        now, c = self.now(), self.candles(symbol)
        if len(c) < 40: return ""
        lines = [bigger(c, symbol, now), today_line(c, symbol, now)]
        bench = {"stock": ("SPY", "the S&P 500 (SPY)"), "crypto": ("BTC/USD", "Bitcoin")}.get(kind(symbol))
        if bench and symbol != bench[0]:
            lines.append(strength(c, self.candles(bench[0]), symbol, bench[1], now))
        return " ".join(x for x in lines if x)
