"""Three plain-code guards around the team's trades: the market's mood, positions that are really one bet, and trades that stall.

Market regime: once every half hour, the daily chart of SPY (for the stock desk) and of Bitcoin (for the crypto desk) is read
and labelled trending, choppy or risk-off. In chop new buys are cut in size; in risk-off they are cut harder and the desk holds
at most a couple of positions. Most losing streaks come from a fine setup in the wrong market, and this needs no model.

Correlation cap: a new position is refused when the desk already holds MAX_LINKED positions that have moved with it (15-minute
returns, correlation at or above LINK) over the candles both have. Long BTC, ETH and SOL together is one bet made three times.

Time stop: a position that has gone nowhere for a set time (never reached the take-profit arm) is sold. Stalled trades tend to
end as losses and tie up money meanwhile.

Each guard is switched on per desk (the team's desks and their stops-test twin), so the comparison accounts keep their rules.
"""

import math
import threading
import time

# --- market regime ---
EVERY = 1800              # read the daily charts every half hour
FAST, SLOW, SLOPE = 20, 50, 5   # 20- and 50-day averages; the 20-day's slope over 5 days
MIN_SLOPE = 0.003        # the 20-day average must move at least 0.3% over those 5 days to count as rising or falling
HIGH_VOL = 1.5            # last 20 days' swings this many times the 60 days before: a stormy market
SIZE = {"trending": 1.0, "choppy": 0.6, "risk-off": 0.35}
SIZE_SHORT = {"trending": 0.5, "choppy": 1.0, "risk-off": 1.0}   # a short account: SPY in a strong uptrend (trending) is the dangerous mood, so it is cut in half there
RISK_OFF_MAX = 2          # in risk-off, at most this many positions open on a desk
LEADER = {"stocks": "SPY", "crypto": "BTC/USD"}
NAME = {"stocks": "SPY", "crypto": "Bitcoin"}

STRONG_EXTRA = 2          # a coin showing its own strength may open up to this many positions past the risk-off limit


def own_strength(sym, candles, price, now):
    """(True, why) when a market is rising on its own in a weak market: its last complete hourly close is above the close 3 hours
    before and above the average of the last 6, and the price is at or above today's VWAP. (False, why not) otherwise."""
    import riskstops
    import setupveto
    hours = riskstops.hourly(candles or [])
    if len(hours) < 6 or not price: return False, "not enough hourly history"
    closes = [c for _, _, c in hours]
    if not (closes[-1] > closes[-4] and closes[-1] > sum(closes[-6:]) / 6): return False, "its own hourly trend is not up"
    vw = setupveto.vwap_today(candles, sym, now)
    if vw is None: return False, "no VWAP today"
    if price < vw: return False, f"{price / vw - 1:+.2%} under today's VWAP"
    return True, f"{sym.replace('/USD', '')}'s own hourly trend is up and it is {price / vw - 1:+.2%} vs today's VWAP"

# --- correlation cap ---
LINK = 0.7                # moves together this closely or more...
MAX_LINKED = 2            # ...and a desk holds at most this many such positions before a third is refused
MIN_POINTS = 30           # fewer shared 15-minute returns than this: unknown, allowed

# --- fee filter ---
FEE_MOVE = 1.0            # a market's typical hourly move must be at least this many times the round-trip fees for a new position

# --- what a block cost or saved ---
FOLLOW = 4 * 3600        # a blocked buy is checked this long after
RULES = [("market is risk-off", "Market mood (risk-off)"), ("moves with positions already held", "Correlation cap"),
         ("too quiet to beat the fees", "Fee filter"), ("outside entry session", "Session filter")]


def rule_of(reason):
    return next((name for key, name in RULES if str(reason).startswith(key)), None)


def block_report(log):
    """Per guard: how many buys it blocked, how many are checked, and how the price moved over the next 4 hours on average.
    A rise means the guard kept the desk out of a gain; a fall, out of a loss."""
    out = []
    for _, name in RULES:
        g = [x for x in log if x["rule"] == name]
        done = [x for x in g if x.get("after") is not None]
        avg = sum(x["after"] for x in done) / len(done) if done else None
        out.append({"rule": name, "blocked": len(g), "checked": len(done), "avg_after": avg,
                    "rose": sum(1 for x in done if x["after"] > 0.005), "fell": sum(1 for x in done if x["after"] < -0.005),
                    "verdict": (None if len(done) < 10 else
                                f"costing gains: blocked buys rose {avg:+.2%} on average in the next 4 hours" if avg > 0.005 else
                                f"saving losses: blocked buys fell {avg:+.2%} on average in the next 4 hours" if avg < -0.005 else
                                "roughly neutral so far")})
    return out

# --- time stop ---
HOLD = {"crypto": 6 * 3600, "stocks": 24 * 3600, "fx": 24 * 3600}   # crypto 12h -> 6h on 12/19/2026 (AI team and Setup rule: team-crypto-v2, setup-crypto-v2)


def sma(xs, n):
    return sum(xs[-n:]) / n


def stdev(xs):
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / max(1, len(xs) - 1))


def classify(closes):
    """Daily closes, oldest first -> (label, why) or None when there are too few days."""
    closes = [c for c in closes if isinstance(c, (int, float)) and c > 0]
    if len(closes) < SLOW + SLOPE + 1: return None
    last, s50 = closes[-1], sma(closes, SLOW)
    s20, s20_then = sma(closes, FAST), sma(closes[:-SLOPE], FAST)
    rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    v20 = stdev(rets[-20:])
    v60 = stdev(rets[-80:-20]) if len(rets) >= 80 else stdev(rets[:-20]) if len(rets) > 30 else v20
    stormy = v60 > 0 and v20 > HIGH_VOL * v60
    above = last > s50
    rising, falling = s20 > s20_then * (1 + MIN_SLOPE), s20 < s20_then * (1 - MIN_SLOPE)
    where = (f"{'above' if above else 'below'} its 50-day average, 20-day average {'rising' if rising else 'falling' if falling else 'flat'}"
             + (", swings unusually wide" if stormy else ""))
    if not above and (falling or stormy): return "risk-off", where
    if above and rising and not stormy: return "trending", where
    return "choppy", where


class Regime:
    """Holds the latest label for each desk kind. fetch(sym, days) returns daily closes, oldest first."""

    def __init__(self, fetch, clock=time.time):
        self.fetch, self.clock, self.lock = fetch, clock, threading.Lock()
        self.state = {}    # kind -> {"label", "why", "t"}

    def refresh(self):
        for kind, sym in LEADER.items():
            try:
                got = classify(self.fetch(sym, 120))
            except Exception as e:
                print("Market regime problem:", kind, type(e).__name__, e)
                continue
            if got:
                with self.lock: self.state[kind] = {"label": got[0], "why": f"{NAME[kind]} is {got[1]}.", "t": self.clock()}

    def loop(self):
        while True:
            self.refresh()
            time.sleep(EVERY)

    def get(self, kind):
        """The label for a desk kind, or None when unknown (fresh start, a feed problem, or more than a day old)."""
        with self.lock: s = self.state.get(kind)
        return s if s and self.clock() - s["t"] < 86400 else None

    def view(self):
        with self.lock: return {k: dict(v, size=SIZE[v["label"]]) for k, v in self.state.items()}


def returns(bars):
    """[(t, close), ...] -> {t: return since the candle before}."""
    out = {}
    for (t0, c0), (t1, c1) in zip(bars, bars[1:]):
        if c0 > 0: out[t1] = c1 / c0 - 1
    return out


def correlation(a, b):
    """Correlation of two markets' 15-minute returns over the candles both have; None when there are too few."""
    ra, rb = returns(a or []), returns(b or [])
    keys = sorted(set(ra) & set(rb))[-200:]
    if len(keys) < MIN_POINTS: return None
    x, y = [ra[k] for k in keys], [rb[k] for k in keys]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sx, sy = math.sqrt(sum((v - mx) ** 2 for v in x)), math.sqrt(sum((v - my) ** 2 for v in y))
    if sx == 0 or sy == 0: return None
    return sum((p - mx) * (q - my) for p, q in zip(x, y)) / (sx * sy)


def linked(sym, held, markets):
    """The held markets (not sym itself) that move with sym: [(market, correlation)], closest first."""
    bars = (markets.get(sym) or {}).get("bars")
    out = []
    for h in held:
        if h == sym: continue
        c = correlation(bars, (markets.get(h) or {}).get("bars"))
        if c is not None and c >= LINK: out.append((h, c))
    return sorted(out, key=lambda x: -x[1])
