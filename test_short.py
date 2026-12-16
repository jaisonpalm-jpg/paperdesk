import unittest
import short
from desk import Desk, FEE
from scoreboard import board, follow
from test_spike import mkt

T0 = 1_800_000_000.0


def series(n=70, trend=-0.0005, drop=0.0, wiggle=0.001):
    c = [100 * (1 + trend) ** i * (1 + wiggle * (1 if i % 2 else -1)) for i in range(n)]
    c += [c[-1] * (1 + drop / 2), c[-1] * (1 + drop)]
    t = [T0 - 900 * (len(c) - i) for i in range(len(c))]
    return c, t


def flipped(c): return [1 / x for x in c]


class FlipTests(unittest.TestCase):
    def test_flip_swaps_bid_and_ask_and_turns_highs_into_lows(self):
        m = short.flip({"symbol": "X", "bid": 99.0, "ask": 101.0, "time": 1, "bars": [(1, 100.0)], "candles": [[1, 100.0, 110.0, 90.0, 100.0]]})
        self.assertAlmostEqual(m["bid"], 1 / 101); self.assertAlmostEqual(m["ask"], 1 / 99); self.assertEqual(m["bars"], [(1, 0.01)])
        self.assertAlmostEqual(m["candles"][0][2], 1 / 90); self.assertAlmostEqual(m["candles"][0][3], 1 / 110)

    def test_a_flipped_long_earns_what_a_real_short_would_within_a_hair(self):
        for move in (-0.02, -0.005, 0.005, 0.02):
            real = -move                                  # a short's return on the money put up
            synth = 1 / (1 + move) - 1                    # holding 1/price
            self.assertAlmostEqual(synth, real, delta=0.0005)


class AgentTests(unittest.TestCase):
    def setUp(self): self.a = short.make_agent()

    def test_shorts_a_heavy_breakdown_in_a_downtrend(self):
        c, t = series(drop=-0.015); v = [1000.0] * (len(c) - 1) + [3000.0]
        p = self.a(flipped(c), 0, "BTC/USD", v, None, t); self.assertEqual(p["action"], "BUY"); self.assertIn("shorting", p["why"])

    def test_no_short_in_a_rising_market_on_light_volume_or_a_small_move(self):
        c, t = series(trend=0.002, drop=-0.015); v = [1000.0] * (len(c) - 1) + [3000.0]
        self.assertIn("that is a dip", self.a(flipped(c), 0, "BTC/USD", v, None, t)["why"])
        c, t = series(drop=-0.015); self.assertIn("light trading", self.a(flipped(c), 0, "BTC/USD", [1000.0] * len(c), None, t)["why"])
        self.assertIn("no volume data", self.a(flipped(c), 0, "BTC/USD", None, None, t)["why"])
        c, t = series(drop=-0.003); self.assertIn("No breakdown", self.a(flipped(c), 0, "BTC/USD", [1000.0] * len(c), None, t)["why"])

    def test_a_stock_gap_is_not_a_breakdown(self):
        c, t = series(drop=-0.02); t[-1] = t[-2] + 17 * 3600; v = [1000.0] * (len(c) - 1) + [5000.0]
        self.assertIn("gap is not a breakdown", self.a(flipped(c), 0, "SPY", v, None, t)["why"])

    def test_covers_on_the_target_the_stop_or_after_two_hours(self):
        c, t = series(); e = c[-1]; entry = 1 / e
        self.assertIn("covering for the gain", self.a(flipped(c[:-1] + [e * 0.98]), 500, "BTC/USD", None, 900, t, entry)["why"])
        self.assertIn("against the short", self.a(flipped(c[:-1] + [e * 1.01]), 500, "BTC/USD", None, 900, t, entry)["why"])
        self.assertIn("two hours", self.a(flipped(c), 500, "BTC/USD", None, 7200, t, entry)["why"])
        self.assertEqual(self.a(flipped(c), 500, "BTC/USD", None, 1800, t, entry)["action"], "HOLD")


class DeskTests(unittest.TestCase):
    def test_the_short_account_makes_money_when_the_real_price_falls(self):
        d = Desk(":memory:", short.make_agent(), "Short rule", ["BTC/USD"])
        c, t = series(drop=-0.015); v = [1000.0] * (len(c) - 1) + [3000.0]
        d.tick(short.flip(mkt(c, v, t)), now=t[-1] + 60); self.assertGreater(d.qty("BTC/USD"), 0)
        c.append(c[-1] * 0.97); t.append(t[-1] + 900); v.append(1000.0)                    # the real price falls 3% more
        d.tick(short.flip(mkt(c, v, t)), now=t[-1] + 60)
        self.assertEqual(d.qty("BTC/USD"), 0); last = d.recent(1)[0]; self.assertIn("covering for the gain", last["why"])
        self.assertGreater(d.get("cash", 0), 10_000)                                         # started with $10,000, ended up after fees


class BoardTests(unittest.TestCase):
    def test_the_short_rule_gets_a_row_before_just_hold(self):
        live, shadow = Desk(":memory:", lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, "t", ["BTC/USD"]), Desk(":memory:", name="Trend rule")
        sh = Desk(":memory:", short.make_agent(), "Short rule", ["BTC/USD"]); c, t = series(); v = [1000.0] * len(c)
        for k in range(3): follow(live, shadow, mkt(c, v, [x + 400 * k for x in t]), now=T0 + 400 * k)
        follow(live, sh, short.flip(mkt(c, v, t)), now=T0 + 7200)
        self.assertEqual([r["name"] for r in board(live, shadow, T0 + 8000, None, None, sh)["rows"]], ["AI team", "Simple trend rule", "Short rule", "Just hold"])


if __name__ == "__main__":
    unittest.main()
