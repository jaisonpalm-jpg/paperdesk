"""Numbers the team reads instead of working them out: indicators computed by plain code, and how the current setup has played out before.

Models make arithmetic mistakes, so every number here is computed in code from 15-minute closes and handed to the bots as data.
The setup record looks back through about three weeks of the market's own 15-minute history, finds every earlier bar with the same
setup (trend and RSI zone), and counts how often the price an hour later had moved past the fee bar up or down. It is a base rate,
not a forecast. Nothing here places or blocks a trade.
"""
import threading
import time

import decisions

HISTORY_DAYS = 21
REFRESH = 3600          # history is fetched again at most hourly per market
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


class Setups:
    """Caches each market's history and answers record(symbol, closes)."""

    def __init__(self, fetch, now=time.time, log=print):
        self.fetch, self.now, self.log = fetch, now, log     # fetch(symbol, start, end) -> candles [t, o, h, l, c]
        self.hist, self.lock = {}, threading.Lock()

    def history(self, symbol):
        now = self.now()
        with self.lock: hit = self.hist.get(symbol)
        if hit and now - hit[0] < REFRESH: return hit[1]
        try: closes = [float(c[4]) for c in self.fetch(symbol, now - HISTORY_DAYS * 86400, now - 120)]   # OANDA refuses an end time in the future; a little slack
        except Exception as e:
            self.log(f"Setup record problem: {symbol}: {type(e).__name__} {e}"); closes = hit[1] if hit else []
        with self.lock: self.hist[symbol] = (now, closes)
        return closes

    def __call__(self, symbol, closes):
        return record(self.history(symbol), closes, symbol)
