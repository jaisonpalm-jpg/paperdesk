"""The dip rule: buy a sharp drop in a market that was rising, when no headline explains it; sell on a partial bounce.

Plain code, no AI, paper money, its own account. Same 15-minute candles, fees and risk limits as the team, scored beside it.
The opposite bet to the spike rule: it bets a sudden move snaps partly back instead of carrying on.

Buy when the last half hour fell much more than usual, the price before the drop was above its average of the last 16 hours
(a pullback in an uptrend, not a collapse), and no headline from the last two hours names the market.
Exits (dip-v2, 12/19/2026): the desk's 2x hourly-ATR volatility stop with volatility sizing, the trailing take profit (arms at +2.0% after fees,
sells on a 0.5% pullback from the high; crypto and stocks), a sale at today's VWAP when that is above the arm level, and four hours
at most. The old fixed stop and half-dip bounce are gone: the agent no longer sells on price, only on the clock.
"""
import math
import statistics
import time

LOOK = 64                     # candles used to judge a normal move and the trend (16 hours)
DIP_X = 3.0                   # the 30-minute drop must be this many normal 15-minute moves...
MIN_DROP = {"crypto": 0.008, "stock": 0.005, "fx": 0.002}   # ...and at least this big
HOLD_MAX = 4 * 3600
RULE_VERSION = "dip-v2"       # v1: fixed 1.5% stop, exit at half a dip bounce
ARM, PULLBACK = 0.02, 0.005   # take profit arms at +2.0% after fees and trails 0.5% (crypto and stocks; forex keeps its own small exits)
GAP = 1200
STAKE = 2000
NEWS_FRESH = 7200


def kind_of(symbol): return "crypto" if "/" in symbol else "fx" if "_" in symbol else "stock"


def make_agent(news=None, now=None):
    now = now or time.time

    def dip_agent(closes, position_value, symbol="BTC/USD", age=None, times=None, entry=None):
        kind = kind_of(symbol)
        if len(closes) < LOOK + 3:
            return {"action": "HOLD", "usd": 0, "why": "Not enough candles yet."}
        moves = [abs(b / a - 1) for a, b in zip(closes[-LOOK - 3:-3], closes[-LOOK - 2:-2]) if a > 0]
        normal = statistics.median(moves) or 1e-6
        dip = max(DIP_X * normal * math.sqrt(2), MIN_DROP[kind])          # the size of a dip worth buying, for this market now
        price = closes[-1]

        if position_value > 0:
            if age is not None and age >= HOLD_MAX:
                return {"action": "SELL", "usd": position_value, "why": f"Dip rule: four hours without a bounce, out at {price / entry - 1:+.2%}." if entry else "Dip rule: four hours up, out."}
            return {"action": "HOLD", "usd": 0, "why": "Dip rule: waiting for the bounce; the desk's volatility stop and take profit are watching."}

        if times and len(times) >= 3 and kind != "crypto" and times[-1] - times[-3] > GAP + 900:
            return {"action": "HOLD", "usd": 0, "why": "Right after a market close: an overnight or weekend gap is not a dip."}
        drop = price / closes[-3] - 1
        if drop > -dip:
            return {"action": "HOLD", "usd": 0, "why": f"No dip: {drop:+.2%} over 30 minutes, needs {-dip:+.2%}."}
        before, avg = closes[-3], sum(closes[-LOOK - 2:-2]) / LOOK
        if before <= avg:
            return {"action": "HOLD", "usd": 0, "why": f"Fell {drop:+.2%}, but it was already below its 16-hour average: a falling market, not a dip."}
        if news:
            try:
                t = now()
                fresh = [r for r in news(symbol, t).get("items", []) if r.get("t") and t - r["t"] <= NEWS_FRESH]
                if fresh:
                    return {"action": "HOLD", "usd": 0, "why": f"Fell {drop:+.2%}, but there is news that may explain it: {fresh[0]['title'][:90]}."}
            except Exception:
                pass                                              # no news check is not a reason to skip
        return {"action": "BUY", "usd": STAKE, "why": f"Dip rule: {drop:+.2%} in 30 minutes ({abs(drop) / normal:.1f} normal moves) in a rising market, no headline behind it."}

    return dip_agent
