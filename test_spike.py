import unittest
import spike
from desk import Desk, pos
from scoreboard import board, follow

T0 = 1_800_000_000.0


def series(n=70, jump=0.0, vol_x=1.0, wiggle=0.001):
    closes = [100 * (1 + wiggle * (1 if i % 2 else -1)) for i in range(n)]
    closes.append(closes[-1] * (1 + jump))
    vols = [1000.0] * n + [1000.0 * vol_x]
    times = [T0 - 900 * (n - i) for i in range(n + 1)]
    return closes, vols, times


def candles_of(c, t, lows=None):
    """15-minute candles [t, open, high, low, close, volume] for a close series: each opens at the last close."""
    out = []
    for i, (px, tt) in enumerate(zip(c, t)):
        o = c[i - 1] if i else px
        out.append([tt, o, max(o, px) * 1.0005, min(o, px) * 0.9995, px, 1000.0])
    return out


def series2(jump=0.0, vol_x=1.0, wiggle=0.001, low=0.998, close=0.999):
    """series() plus a retest candle after the jump: it opens at the jump close, its low is `low` x that and its close `close` x that."""
    c, v, t = series(jump=jump, vol_x=vol_x, wiggle=wiggle)
    cd = candles_of(c, t)
    top = c[-1]
    c.append(top * close); v.append(1000.0); t.append(t[-1] + 900)
    cd.append([t[-1], top, top, top * low, c[-1], 1000.0])
    return c, v, t, cd


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.heads = {"items": []}
        self.a = spike.make_agent(lambda s, t: self.heads, lambda: T0)

    def test_a_big_jump_on_heavy_volume_buys_and_notes_the_news(self):
        c, v, t, cd = series2(jump=0.012, vol_x=4)
        p = self.a(c, 0, "BTC/USD", v, None, t, cd); self.assertEqual(p["action"], "BUY"); self.assertIn("no headline found", p["why"]); self.assertIn("Retest held", p["why"])
        self.heads = {"items": [{"title": "ETF approved", "t": T0 - 600}]}
        self.assertIn("with news: ETF approved", self.a(c, 0, "BTC/USD", v, None, t, cd)["why"])
        self.heads = {"items": [{"title": "Old story", "t": T0 - 9000}]}
        self.assertIn("no headline found", self.a(c, 0, "BTC/USD", v, None, t, cd)["why"])

    def test_the_jump_candle_alone_is_not_bought_any_more(self):
        c, v, t = series(jump=0.012, vol_x=4); cd = candles_of(c, t)
        self.assertEqual(self.a(c, 0, "BTC/USD", v, None, t, cd)["action"], "HOLD")      # the newest candle is not a retest of anything
        self.assertIn("No candle data", self.a(c, 0, "BTC/USD", v, None, t, None)["why"])

    def test_the_retest_must_hold_a_higher_low_the_breakout_level_and_vwap(self):
        c, v, t, cd = series2(jump=0.012, vol_x=4, low=0.9)                                # dips under the jump candle's low
        self.assertIn("higher low", self.a(c, 0, "BTC/USD", v, None, t, cd)["why"])
        c, v, t, cd = series2(jump=0.012, vol_x=4, low=0.9999, close=0.9999)
        cd[-2][3] = c[-3] * 0.9; self.assertEqual(self.a(c, 0, "BTC/USD", v, None, t, cd)["action"], "BUY")   # a lower jump low still leaves this one higher
        c, v, t, cd = series2(jump=0.012, vol_x=4, low=0.985, close=0.99)                  # 1.2% jump, retest closes back under the breakout
        cd[-2][3] = c[-3] * 0.9
        self.assertIn("under the breakout level", self.a(c, 0, "BTC/USD", v, None, t, cd)["why"])
        c, v, t, cd = series2(jump=0.012, vol_x=4)
        for x in cd[:-2]: x[2], x[3], x[4], x[5] = 200.0, 200.0, 200.0, 9000.0             # today's VWAP sits far above
        self.assertIn("under today's VWAP", self.a(c, 0, "BTC/USD", v, None, t, cd)["why"])

    def test_forex_keeps_the_old_immediate_entry(self):
        c, v, t = series(jump=0.003, vol_x=4, wiggle=0.0002)
        self.assertEqual(self.a(c, 0, "EUR_USD", v, None, t, candles_of(c, t))["action"], "BUY")

    def test_no_buy_on_a_small_move_thin_volume_missing_volume_or_a_drop(self):
        for jump, vx, why in ((0.003, 4, "No spike"), (0.012, 1.5, "thin trading"), (-0.02, 5, "No spike")):
            c, v, t, cd = series2(jump=jump, vol_x=vx); p = self.a(c, 0, "BTC/USD", v, None, t, cd)
            self.assertEqual(p["action"], "HOLD"); self.assertIn(why, p["why"])
        c, v, t, cd = series2(jump=0.012, vol_x=4); self.assertIn("no volume data", self.a(c, 0, "BTC/USD", None, None, t, cd)["why"])
        v[-3] = None; self.assertIn("no volume data", self.a(c, 0, "BTC/USD", v, None, t, cd)["why"])
        self.assertIn("Not enough", self.a(c[:30], 0, "BTC/USD", v[:30], None, t[:30], cd[:30])["why"])

    def test_the_jump_must_beat_the_floor_even_in_a_quiet_market(self):
        c, v, t, cd = series2(jump=0.004, vol_x=5, wiggle=0.0002, close=1.0)   # 20 times the normal move, but under the 0.6% crypto floor
        self.assertEqual(self.a(c, 0, "BTC/USD", v, None, t, cd)["action"], "HOLD")
        self.assertEqual(self.a(c, 0, "SPY", v, None, t, cd)["action"], "BUY")   # stocks use a 0.4% floor

    def test_a_stock_jump_across_a_night_is_not_a_spike(self):
        c, v, t, cd = series2(jump=0.02, vol_x=5); t[-2] = t[-3] + 17 * 3600
        self.assertIn("gap is not a spike", self.a(c, 0, "SPY", v, None, t, cd)["why"]); self.assertEqual(self.a(c, 0, "BTC/USD", v, None, t, cd)["action"], "BUY")

    def test_out_after_an_hour_or_when_it_fades_otherwise_holds(self):
        c, v, t = series(jump=0.001)
        self.assertEqual(self.a(c, 500, "BTC/USD", v, 3600, t)["action"], "SELL")
        self.assertEqual(self.a(c, 500, "BTC/USD", v, 1800, t)["action"], "HOLD")
        c, v, t = series(jump=-0.004); p = self.a(c, 500, "BTC/USD", v, 900, t); self.assertEqual(p["action"], "SELL"); self.assertIn("fading", p["why"])

    def test_a_broken_news_source_never_stops_a_buy(self):
        a = spike.make_agent(lambda s, t: 1 / 0, lambda: T0); c, v, t, cd = series2(jump=0.012, vol_x=4)
        p = a(c, 0, "BTC/USD", v, None, t, cd); self.assertEqual(p["action"], "BUY"); self.assertIn("news check failed", p["why"])


def mkt(closes, vols, times, sym="BTC/USD"):
    px = closes[-1]
    return {"symbol": sym, "bid": px * .9999, "ask": px * 1.0001, "time": times[-1] + 60, "bars": list(zip(times, closes)), "vols": vols, "candles": candles_of(closes, times)}


class DeskTests(unittest.TestCase):
    def test_the_desk_hands_over_volumes_and_times_and_sells_after_an_hour(self):
        d = Desk(":memory:", spike.make_agent(None, lambda: T0), "Spike rule", ["BTC/USD"])
        c, v, t, cd = series2(jump=0.012, vol_x=4); d.tick(mkt(c, v, t), now=t[-1] + 60)
        self.assertGreater(d.qty("BTC/USD"), 0); self.assertEqual(d.get(pos("opened", "BTC/USD"), None), t[-1] + 60)
        for k in range(1, 5):                                          # flat candles every 15 minutes
            c.append(c[-1]); v.append(1000.0); t.append(t[-1] + 900); d.tick(mkt(c, v, t), now=t[-1] + 60)
            if d.qty("BTC/USD") == 0: break
        self.assertEqual(d.qty("BTC/USD"), 0); self.assertEqual(k, 4); self.assertIn("an hour is up", d.recent(1)[0]["why"])

    def test_other_agents_are_called_exactly_as_before(self):
        seen = []
        def old(closes, held, symbol=None): seen.append((len(closes), held)); return {"action": "HOLD", "usd": 0, "why": "-"}
        d = Desk(":memory:", old, "x", ["BTC/USD"]); c, v, t = series(); d.tick(mkt(c, v, t), now=t[-1] + 60); self.assertEqual(seen, [(71, 0.0)])


class BoardTests(unittest.TestCase):
    def test_the_spike_rule_gets_its_own_row_with_its_start_and_the_old_rows_keep_their_places(self):
        live, shadow = Desk(":memory:", lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, "t", ["BTC/USD"]), Desk(":memory:", name="Trend rule")
        sp = Desk(":memory:", spike.make_agent(), "Spike rule", ["BTC/USD"])
        c, v, t = series()
        for k in range(3): follow(live, shadow, mkt(c, v, [x + 400 * k for x in t]), now=T0 + 400 * k)
        follow(live, sp, mkt(c, v, t), now=T0 + 7200)
        b = board(live, shadow, T0 + 8000, sp); names = [r["name"] for r in b["rows"]]
        self.assertEqual(names, ["AI team", "Simple trend rule", "Spike rule", "Just hold"]); self.assertEqual(b["rows"][2]["since"], T0 + 7200)
        self.assertEqual([r["name"] for r in board(live, shadow, T0 + 8000)["rows"]], ["AI team", "Simple trend rule", "Just hold"])


if __name__ == "__main__":
    unittest.main()
