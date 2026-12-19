import unittest
import dip
from desk import Desk, pos
from scoreboard import board, follow
from test_spike import mkt

T0 = 1_800_000_000.0


def series(n=70, trend=0.0005, drop=0.0, wiggle=0.001):
    """A gently rising market with a small wiggle; the last two candles fall by `drop` in total."""
    c = [100 * (1 + trend) ** i * (1 + wiggle * (1 if i % 2 else -1)) for i in range(n)]
    c += [c[-1] * (1 + drop / 2), c[-1] * (1 + drop)]
    t = [T0 - 900 * (len(c) - i) for i in range(len(c))]
    return c, t


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.heads = {"items": []}
        self.a = dip.make_agent(lambda s, t: self.heads, lambda: T0)

    def test_a_sharp_drop_in_a_rising_market_with_no_news_buys(self):
        c, t = series(drop=-0.015); p = self.a(c, 0, "BTC/USD", None, t)
        self.assertEqual(p["action"], "BUY"); self.assertIn("no headline", p["why"])

    def test_news_a_falling_market_or_a_small_move_means_no_buy(self):
        c, t = series(drop=-0.015)
        self.heads = {"items": [{"title": "Exchange hacked", "t": T0 - 600}]}
        self.assertIn("news that may explain", self.a(c, 0, "BTC/USD", None, t)["why"])
        c2, t2 = series(trend=-0.002, drop=-0.015); self.heads = {"items": []}
        self.assertIn("falling market", self.a(c2, 0, "BTC/USD", None, t2)["why"])
        c3, t3 = series(drop=-0.004); self.assertIn("No dip", self.a(c3, 0, "BTC/USD", None, t3)["why"])
        self.assertIn("Not enough", self.a(c[:20], 0, "BTC/USD")["why"])

    def test_each_kind_of_market_has_its_own_floor(self):
        c, t = series(drop=-0.006, wiggle=0.0002)                 # 0.6%: a real dip for a stock, not for crypto
        self.assertEqual(self.a(c, 0, "SPY", None, t)["action"], "BUY"); self.assertEqual(self.a(c, 0, "BTC/USD", None, t)["action"], "HOLD")
        c, t = series(drop=-0.0025, wiggle=0.0001); self.assertEqual(self.a(c, 0, "EUR_USD", None, t)["action"], "BUY")

    def test_a_stock_drop_across_a_night_is_skipped(self):
        c, t = series(drop=-0.02); t[-1] = t[-2] + 17 * 3600
        self.assertIn("gap is not a dip", self.a(c, 0, "SPY", None, t)["why"]); self.assertEqual(self.a(c, 0, "BTC/USD", None, t)["action"], "BUY")

    def test_the_rule_only_sells_on_the_clock_the_desk_owns_the_price_exits(self):
        c, t = series(); e = c[-1]
        self.assertEqual(self.a(c[:-1] + [e * 1.02], 500, "BTC/USD", 900, t, e)["action"], "HOLD")    # no half-dip bounce exit any more
        self.assertEqual(self.a(c[:-1] + [e * 0.97], 500, "BTC/USD", 900, t, e)["action"], "HOLD")    # no fixed dip stop either: the volatility stop handles it
        self.assertIn("four hours", self.a(c, 500, "BTC/USD", 4 * 3600, t, e)["why"])
        self.assertEqual(self.a(c, 500, "BTC/USD", 1800, t, e)["action"], "HOLD")

    def test_a_broken_news_source_does_not_stop_a_buy(self):
        a = dip.make_agent(lambda s, t: 1 / 0, lambda: T0); c, t = series(drop=-0.015)
        self.assertEqual(a(c, 0, "BTC/USD", None, t)["action"], "BUY")


class DeskTests(unittest.TestCase):
    def make(self):
        d = Desk(":memory:", dip.make_agent(None, lambda: T0), "Dip rule", ["BTC/USD"])
        d.rule_version = dip.RULE_VERSION; d.put("limits", {"take_arm": dip.ARM, "pullback": dip.PULLBACK})
        return d

    def test_a_bounce_arms_the_two_percent_take_profit_and_it_sells_on_a_half_percent_pullback(self):
        d = self.make(); c, t = series(drop=-0.015); v = [1000.0] * len(c)
        d.tick(mkt(c, v, t), now=t[-1] + 60); self.assertGreater(d.qty("BTC/USD"), 0)
        self.assertIn("dip-v2", d.db.execute("SELECT notes FROM log WHERE action='BUY'").fetchone()[0])
        e = c[-1]
        for k, f in enumerate((1.01, 1.03)):     # +1% does nothing (not armed); +3% arms it
            c.append(e * f); t.append(t[-1] + 900); v.append(1000.0); d.tick(mkt(c, v, t), now=t[-1] + 60)
            self.assertGreater(d.qty("BTC/USD"), 0)
        c.append(e * 1.03 * 0.99); t.append(t[-1] + 900); v.append(1000.0); d.tick(mkt(c, v, t), now=t[-1] + 60)
        self.assertEqual(d.qty("BTC/USD"), 0); self.assertIn("Take profit", d.recent(1)[0]["why"])

    def test_it_sells_at_todays_vwap_when_that_is_above_the_arm_level(self):
        d = self.make(); d.vwap_exit = True; c, t = series(drop=-0.015); v = [1000.0] * len(c)
        d.tick(mkt(c, v, t), now=t[-1] + 60)
        m = d.markets["BTC/USD"]; lv = d.levels("BTC/USD")
        x = lv["arm"] * 1.01; m["candles"] = [[t[-1], x, x, x, x, 5.0]]       # today's VWAP sits a little above the arm level
        m = dict(m, bid=lv["arm"] * 1.02, ask=lv["arm"] * 1.0205, time=t[-1] + 60)
        self.assertTrue(d.at_vwap("BTC/USD", m, t[-1] + 60))
        m2 = dict(m, bid=lv["arm"] * 1.005, ask=lv["arm"] * 1.0055); self.assertFalse(d.at_vwap("BTC/USD", m2, t[-1] + 60))


class BoardTests(unittest.TestCase):
    def test_the_dip_rule_sits_just_before_just_hold(self):
        live, shadow = Desk(":memory:", lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, "t", ["BTC/USD"]), Desk(":memory:", name="Trend rule")
        dp = Desk(":memory:", dip.make_agent(), "Dip rule", ["BTC/USD"]); c, t = series(); v = [1000.0] * len(c)
        for k in range(3): follow(live, shadow, mkt(c, v, [x + 400 * k for x in t]), now=T0 + 400 * k)
        follow(live, dp, mkt(c, v, t), now=T0 + 7200)
        self.assertEqual([r["name"] for r in board(live, shadow, T0 + 8000, None, dp)["rows"]], ["AI team", "Simple trend rule", "Dip rule", "Just hold"])


if __name__ == "__main__":
    unittest.main()
