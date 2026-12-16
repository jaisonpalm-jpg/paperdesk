"""The short rule: bet on a fall. Paper only; nothing here can borrow or sell anything real.

How the paper short works: the desk code only buys and later sells, so the short rule's account is fed every market with the price
flipped (1 / price). Buying the flipped price gains when the real price falls, which is a short. For the moves a short is held through
here (a few percent over at most two hours) the result matches a true short to within a few hundredths of a percent; it slightly
understates both gains and losses on big moves. Fees, stop-loss and take-profit apply as on every desk (on the flipped price, so the
stop fires when the real price rises).

When it shorts (in real prices): the market was already below its 16-hour average (a downtrend), the last half hour fell much more than
usual, and the last candle traded at least twice its normal volume (real selling, not drift). It never shorts the first candle after
a close. It covers when the price falls a full drop further (the target), rises back half a drop (the stop: the trend may be turning),
or after two hours. Real shorting needs a margin account for stocks and futures for crypto; this only tests whether the idea would pay.
"""
import math
import statistics

LOOK, DROP_X, VOL_X = 64, 3.0, 2.0
MIN_DROP = {"crypto": 0.008, "stock": 0.005, "fx": 0.002}
HOLD_MAX, GAP, STAKE = 2 * 3600, 1200, 2000


def kind_of(symbol): return "crypto" if "/" in symbol else "fx" if "_" in symbol else "stock"


def flip(m):
    """The market as the short account sees it: every price p becomes 1/p (so bid and ask swap, and highs become lows)."""
    inv = lambda x: 1.0 / x if x else x
    return {**m, "bid": inv(m["ask"]), "ask": inv(m["bid"]), "bars": [(t, inv(c)) for t, c in m.get("bars", [])],
            "candles": [[c[0], inv(c[1]), inv(c[3]), inv(c[2]), inv(c[4])] for c in m.get("candles", [])]}


def make_agent():
    def short_agent(closes, position_value, symbol="BTC/USD", volumes=None, age=None, times=None, entry=None):
        p = [1.0 / c for c in closes if c]                      # back to real prices
        kind = kind_of(symbol)
        if len(p) < LOOK + 3: return {"action": "HOLD", "usd": 0, "why": "Not enough candles yet."}
        moves = [abs(b / a - 1) for a, b in zip(p[-LOOK - 3:-3], p[-LOOK - 2:-2]) if a > 0]
        drop = max(DROP_X * (statistics.median(moves) or 1e-6) * math.sqrt(2), MIN_DROP[kind])
        price = p[-1]
        if position_value > 0:                                  # holding a short
            start = 1.0 / entry if entry else None              # the real price it shorted at (fees make this a touch low)
            if start and price <= start * (1 - drop):
                return {"action": "SELL", "usd": position_value, "why": f"Short rule: fell {price / start - 1:+.2%} after the short, covering for the gain."}
            if start and price >= start * (1 + drop / 2):
                return {"action": "SELL", "usd": position_value, "why": f"Short rule: rose {price / start - 1:+.2%} against the short, covering."}
            if age is not None and age >= HOLD_MAX:
                return {"action": "SELL", "usd": position_value, "why": "Short rule: two hours up, covering."}
            return {"action": "HOLD", "usd": 0, "why": "Short rule: holding the short."}
        if times and len(times) >= 3 and kind != "crypto" and times[-1] - times[-3] > GAP + 900:
            return {"action": "HOLD", "usd": 0, "why": "Right after a market close: a gap is not a breakdown."}
        fell = price / p[-3] - 1
        if fell > -drop: return {"action": "HOLD", "usd": 0, "why": f"No breakdown: {fell:+.2%} over 30 minutes, needs {-drop:+.2%}."}
        if p[-3] >= sum(p[-LOOK - 2:-2]) / LOOK:
            return {"action": "HOLD", "usd": 0, "why": f"Fell {fell:+.2%}, but the market was rising before it: that is a dip, not a downtrend."}
        if not volumes or len(volumes) < 33 or any(v is None for v in volumes[-33:]):
            return {"action": "HOLD", "usd": 0, "why": f"Fell {fell:+.2%} but there is no volume data to confirm real selling."}
        usual = statistics.median(volumes[-33:-1]) or 0
        if not usual or volumes[-1] < VOL_X * usual:
            return {"action": "HOLD", "usd": 0, "why": f"Fell {fell:+.2%} on light trading: likely to drift back."}
        return {"action": "BUY", "usd": STAKE, "why": f"Short rule: shorting a {fell:+.2%} breakdown in a downtrend on {volumes[-1] / usual:.1f} times normal volume."}
    return short_agent
