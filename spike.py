"""The spike rule: buy a sudden jump that comes with heavy trading, get out fast.

Plain code, no AI, paper money, its own account. It sees the same 15-minute candles, fees and risk limits as the team and the trend rule,
and is scored beside them. It never sells short: a sudden drop is only a reason to leave.

Buy when a candle rose much more than usual AND traded far more than usual, and the NEXT candle confirms it with a retest (spike-v2, 12/19/2026,
crypto and stocks): it holds above the level the jump broke out from, keeps a higher low than the jump candle, and closes at or above today's VWAP.
A jump with no such follow-through is skipped. The desk's volatility stop and sizing apply. Forex keeps the old immediate entry.
Sell when the position is an hour old, or the next candle gives back a real part of the jump, or the desk's own stop-loss / take-profit fire.
Each buy notes whether a headline from the last two hours was behind it, so the record can later show which kind of spike paid.
"""
import statistics

LOOK = 64            # candles used to judge a "normal" move (16 hours)
VOL_LOOK = 32        # candles used to judge normal trading volume (8 hours)
MOVE_X = 3.0         # the jump must be this many times the normal 15-minute move...
MIN_MOVE = {"crypto": 0.006, "stock": 0.004, "fx": 0.0015}   # ...and at least this big (currencies move far less)
VOL_X = 2.5          # and trade this many times the normal volume
HOLD_MAX = 3600      # out after an hour whatever happens
FADE_X = 1.5         # out early if a candle falls this many normal moves
GAP = 1200           # stock candles further apart than this straddle a night or weekend: not a spike
STAKE = 2000
RULE_VERSION = "spike-v2"   # v1: bought the jump candle itself
NEWS_FRESH = 7200


def is_crypto(symbol): return "/" in symbol


def kind_of(symbol): return "crypto" if is_crypto(symbol) else "fx" if "_" in symbol else "stock"


def make_agent(news=None, now=None):
    """news(symbol, now) -> news.items()-style dict; now() -> current time. Both optional."""
    import time
    now = now or time.time

    def spike_agent(closes, position_value, symbol="BTC/USD", volumes=None, age=None, times=None, candles=None):
        kind = kind_of(symbol)
        if len(closes) < LOOK + 2:
            return {"action": "HOLD", "usd": 0, "why": "Not enough candles yet."}
        moves = [abs(b / a - 1) for a, b in zip(closes[-LOOK - 1:-2], closes[-LOOK:-1]) if a > 0]
        normal = statistics.median(moves) or 1e-6
        last = closes[-1] / closes[-2] - 1

        if position_value > 0:
            if age is not None and age >= HOLD_MAX:
                return {"action": "SELL", "usd": position_value, "why": f"Spike rule: an hour is up, taking whatever is there (last candle {last:+.2%})."}
            if last <= -FADE_X * normal:
                return {"action": "SELL", "usd": position_value, "why": f"Spike rule: the jump is fading, a {last:+.2%} candle is {abs(last) / normal:.1f} times the normal move."}
            return {"action": "HOLD", "usd": 0, "why": "Spike rule: holding, under an hour and not fading."}

        retest = kind != "fx"                                       # forex keeps the old immediate entry
        full = candles
        if retest:
            if not candles or len(candles) < 3: return {"action": "HOLD", "usd": 0, "why": "No candle data to confirm a retest."}
            closes, volumes, candles = closes[:-1], (volumes[:-1] if volumes else volumes), candles[:-1]    # judge the jump on the candle before the newest; the newest is the retest
            moves = [abs(b / a - 1) for a, b in zip(closes[-LOOK - 1:-2], closes[-LOOK:-1]) if a > 0]
            normal = statistics.median(moves) or 1e-6
            last = closes[-1] / closes[-2] - 1
            times = times[:-1] if times else times
        if times and len(times) >= 2 and kind != "crypto" and times[-1] - times[-2] > GAP:
            return {"action": "HOLD", "usd": 0, "why": "First candle after a market close: an overnight or weekend gap is not a spike."}
        need = max(MOVE_X * normal, MIN_MOVE[kind])
        if last < need:
            return {"action": "HOLD", "usd": 0, "why": f"No spike: last candle {last:+.2%}, needs {need:+.2%}."}
        if not volumes or len(volumes) < VOL_LOOK + 1 or any(v is None for v in volumes[-VOL_LOOK - 1:]):
            return {"action": "HOLD", "usd": 0, "why": f"Price jumped {last:+.2%} but there is no volume data to confirm it."}
        usual = statistics.median(volumes[-VOL_LOOK - 1:-1]) or 0
        ratio = volumes[-1] / usual if usual > 0 else 0
        if ratio < VOL_X:
            return {"action": "HOLD", "usd": 0, "why": f"Price jumped {last:+.2%} on thin trading ({ratio:.1f} times normal volume, needs {VOL_X:g}): likely to fade."}
        confirm = ""
        if retest:
            import setupveto
            jump, r = candles[-1], full[-1]
            level = closes[-2]                                      # where the jump broke out from: the close before it
            if r[3] <= jump[3]: return {"action": "HOLD", "usd": 0, "why": f"Spike of {last:+.2%}, but the next candle did not hold a higher low: no retest."}
            if r[3] < level or r[4] < level: return {"action": "HOLD", "usd": 0, "why": f"Spike of {last:+.2%}, but the next candle fell back under the breakout level: no retest."}
            if r[4] < closes[-1] - FADE_X * normal * closes[-1]: return {"action": "HOLD", "usd": 0, "why": f"Spike of {last:+.2%}, but the next candle gave back too much: fading."}
            vw = setupveto.vwap_today(full, symbol, r[0] + 900)
            if vw and r[4] < vw: return {"action": "HOLD", "usd": 0, "why": f"Spike of {last:+.2%}, but the retest closed {r[4] / vw - 1:+.2%} under today's VWAP."}
            confirm = " Retest held above the breakout with a higher low."
        tag = "no headline found"
        if news:
            try:
                t = now()
                fresh = [r for r in news(symbol, t).get("items", []) if r.get("t") and t - r["t"] <= NEWS_FRESH]
                if fresh: tag = f"with news: {fresh[0]['title'][:90]}"
            except Exception:
                tag = "news check failed"
        return {"action": "BUY", "usd": STAKE, "why": f"Spike rule: {last:+.2%} in 15 minutes ({last / normal:.1f} times normal) on {ratio:.1f} times normal volume, {tag}.{confirm}"}

    return spike_agent
