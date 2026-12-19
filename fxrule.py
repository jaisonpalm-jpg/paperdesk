"""The forex rule: Kalshi's currency markets (EUR/USD and USD/JPY price ranges at 10 am Eastern, EUR/USD above-a-price at 5 pm).

Plain math, no AI, paper money. The live price comes from the forex desk (OANDA). How far the pair tends to move comes from the last two
days of 15-minute candles, widened a little because currencies jump more often than a bell curve allows. That gives a chance for
each range or threshold, which is compared with Kalshi's price after the fee.
"""
import math
import statistics

import guard

PAIR = {"EUR/USD": "EUR_USD", "USD/JPY": "USD_JPY"}
STAKE, PER_DAY, MAX_OPEN = 25.0, 8, 4
MIN_EDGE, MIN_PRICE, MAX_GAP = 0.08, 0.20, 0.30
MIN_LEFT, MAX_LEFT = 600, 30 * 3600
LOOK, MIN_BARS, TAIL = 192, 60, 1.2      # two days of candles; at least 15 hours; widen the spread by 20%
MAX_AGE = 120


def cdf(x): return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def sigma_per_second(closes):
    c = [x for x in closes[-LOOK - 1:] if x and x > 0]
    if len(c) < MIN_BARS: return None
    r = [math.log(b / a) for a, b in zip(c, c[1:])]
    return statistics.pstdev(r) / math.sqrt(900) if len(r) > 2 else None


def chance(m, price, closes, now, tail=TAIL):
    """Chance of YES: the price ends inside [lo, hi) (either end may be open), assuming a random walk with no drift."""
    s = sigma_per_second(closes)
    left = m["end"] - now
    if not s or left <= 0 or price <= 0: return None
    spread = s * tail * math.sqrt(left)
    if spread < 1e-12: return None
    up = 1.0 if m.get("hi") is None else cdf(math.log(m["hi"] / price) / spread)
    down = 0.0 if m.get("lo") is None else cdf(math.log(m["lo"] / price) / spread)
    return max(0.0, min(1.0, up - down))


def decide(m, price, closes, now, fee, p=None, info=None):
    """(side, fair chance of yes, edge) or None."""
    p = p or {}
    left = m["end"] - now
    if not MIN_LEFT <= left <= MAX_LEFT or (m.get("lo") is None and m.get("hi") is None): return None
    fair = chance(m, price, closes, now, p.get("tail", TAIL))
    if fair is None or abs(fair - m["yes"]) > p.get("max_gap", MAX_GAP): return None
    raw = fair
    fair = guard.shrink(raw, m["yes"], p.get("model_weight", guard.MODEL_WEIGHT))
    if info is not None: info.update(p_model=round(raw, 4), p_adj=round(fair, 4), p_market=round(m["yes"], 4))
    yes_cost, no_cost = m["ask"] / (1 - fee), (1 - m["bid"]) / (1 - fee)
    ey, en = fair - yes_cost, (1 - fair) - no_cost
    side, edge = ("YES", ey) if ey >= en else ("NO", en)
    paid = m["ask"] if side == "YES" else 1 - m["bid"]
    if not guard.price_ok(paid, {"min_price": p.get("min_price", MIN_PRICE), "max_price": p.get("max_price", guard.MAX_PRICE)}): return None
    return (side, fair, edge) if edge >= p.get("min_edge", MIN_EDGE) else None
