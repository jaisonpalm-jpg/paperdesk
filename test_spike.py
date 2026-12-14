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


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.heads = {"items": []}
        self.a = spike.make_agent(lambda s, t: self.heads, lambda: T0)

    def test_a_big_jump_on_heavy_volume_buys_and_notes_the_news(self):
        c, v, t = series(jump=0.012, vol_x=4)
        p = self.a(c, 0, "BTC/USD", v, None, t); self.assertEqual(p["action"], "BUY"); self.assertIn("no headline found", p["why"])
        self.heads = {"items": [{"title": "ETF approved", "t": T0 - 600}]}
        self.assertIn("with news: ETF approved", self.a(c, 0, "BTC/USD", v, None, t)["why"])
        self.heads = {"items": [{"title": "Old story", "t": T0 - 9000}]}
        self.assertIn("no headline found", self.a(c, 0, "BTC/USD", v, None, t)["why"])

    def test_no_buy_on_a_small_move_thin_volume_missing_volume_or_a_drop(self):
        for jump, vx, why in ((0.003, 4, "No spike"), (0.012, 1.5, "thin trading"), (-0.02, 5, "No spike")):
            c, v, t = series(jump=jump, vol_x=vx); p = self.a(c, 0, "BTC/USD", v, None, t)
            self.assertEqual(p["action"], "HOLD"); self.assertIn(why, p["why"])
        c, v, t = series(jump=0.012, vol_x=4); self.assertIn("no volume data", self.a(c, 0, "BTC/USD", None, None, t)["why"])
        v[-3] = None; self.assertIn("no volume data", self.a(c, 0, "BTC/USD", v, None, t)["why"])
        self.assertIn("Not enough", self.a(c[:30], 0, "BTC/USD", v[:30], None, t[:30])["why"])

    def test_the_jump_must_beat_the_floor_even_in_a_quiet_market(self):
        c, v, t = series(jump=0.004, vol_x=5, wiggle=0.0002)          # 20 times the normal move, but under the 0.6% crypto floor
        self.assertEqual(self.a(c, 0, "BTC/USD", v, None, t)["action"], "HOLD")
        self.assertEqual(self.a(c, 0, "SPY", v, None, t)["action"], "BUY")   # stocks use a 0.4% floor

    def test_a_stock_jump_across_a_night_is_not_a_spike(self):
        c, v, t = series(jump=0.02, vol_x=5); t[-1] = t[-2] + 17 * 3600
        self.assertIn("gap is not a spike", self.a(c, 0, "SPY", v, None, t)["why"]); self.assertEqual(self.a(c, 0, "BTC/USD", v, None, t)["action"], "BUY")

    def test_out_after_an_hour_or_when_it_fades_otherwise_holds(self):
        c, v, t = series(jump=0.001)
        self.assertEqual(self.a(c, 500, "BTC/USD", v, 3600, t)["action"], "SELL")
        self.assertEqual(self.a(c, 500, "BTC/USD", v, 1800, t)["action"], "HOLD")
        c, v, t = series(jump=-0.004); p = self.a(c, 500, "BTC/USD", v, 900, t); self.assertEqual(p["action"], "SELL"); self.assertIn("fading", p["why"])

    def test_a_broken_news_source_never_stops_a_buy(self):
        a = spike.make_agent(lambda s, t: 1 / 0, lambda: T0); c, v, t = series(jump=0.012, vol_x=4)
        p = a(c, 0, "BTC/USD", v, None, t); self.assertEqual(p["action"], "BUY"); self.assertIn("news check failed", p["why"])


def mkt(closes, vols, times, sym="BTC/USD"):
    px = closes[-1]
    return {"symbol": sym, "bid": px * .9999, "ask": px * 1.0001, "time": times[-1] + 60, "bars": list(zip(times, closes)), "vols": vols, "candles": []}


class DeskTests(unittest.TestCase):
    def test_the_desk_hands_over_volumes_and_times_and_sells_after_an_hour(self):
        d = Desk(":memory:", spike.make_agent(None, lambda: T0), "Spike rule", ["BTC/USD"])
        c, v, t = series(jump=0.012, vol_x=4); d.tick(mkt(c, v, t), now=t[-1] + 60)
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
