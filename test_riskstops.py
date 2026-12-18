import unittest

import riskstops
import scoreboard
from desk import Desk, pos

T0 = 1_800_000_000.0   # on the hour


def hold_agent(closes, held, symbol=None):
    return {"action": "HOLD", "usd": 0, "why": "-"}


def candles(price, rng, hours=20, end=T0):
    """15-minute candles whose every hour spans `rng` of the price, flat closes, ending at `end`."""
    out, t = [], end - hours * 3600
    while t < end:
        out.append([t, price, price * (1 + rng / 2), price * (1 - rng / 2), price])
        t += 900
    return out


def market(sym, price, t, rng=0.006):
    return {"symbol": sym, "bid": price * .9999, "ask": price * 1.0001, "time": t,
            "bars": [(t - 900 * (40 - i), price) for i in range(40)], "candles": candles(price, rng, end=t)}


def desk(mode="atr", syms=("BTC/USD",)):
    d = Desk(":memory:", hold_agent, "Agent team", list(syms))
    d.put("stop_mode", mode)
    return d


def buy(d, usd, t=T0, sym="BTC/USD", why="Team buy"):
    d.execute({"action": "BUY", "usd": usd, "why": why}, t, sym)


class MathTests(unittest.TestCase):
    def test_atr_reads_the_hourly_range(self):
        self.assertAlmostEqual(riskstops.atr_pct(candles(100, 0.006)), 0.006, places=6)

    def test_too_few_hours_gives_no_reading(self):
        self.assertIsNone(riskstops.atr_pct(candles(100, 0.006, hours=4)))
        self.assertIsNone(riskstops.atr_pct([]))

    def test_the_hour_still_forming_is_left_out(self):
        c = candles(100, 0.006) + [[T0, 100, 150, 50, 100]]   # one wild candle of a new hour
        self.assertAlmostEqual(riskstops.atr_pct(c), 0.006, places=6)

    def test_stop_is_two_atrs_plus_both_fees_and_stays_in_bounds(self):
        self.assertAlmostEqual(riskstops.stop_for(candles(100, 0.006), 0.0025), 0.012 + 0.005)
        self.assertAlmostEqual(riskstops.stop_for(candles(100, 0.0001), 0.0025), 0.004 + 0.005)
        self.assertAlmostEqual(riskstops.stop_for(candles(100, 0.2), 0.0025), 0.08 + 0.005)
        self.assertAlmostEqual(riskstops.stop_for(candles(1.1, 0.0001), 0.0001, is_fx=True), 0.001 + 0.0002)

    def test_scale_keeps_the_dollar_risk_of_the_fixed_stop_within_limits(self):
        self.assertAlmostEqual(riskstops.scale(0.03, 0.015), 0.5)
        self.assertEqual(riskstops.scale(0.001, 0.015), 3.0)
        self.assertEqual(riskstops.scale(0.5, 0.015), 0.25)
        self.assertEqual(riskstops.scale(None, 0.015), 1.0)


class DeskTests(unittest.TestCase):
    def test_a_buy_is_sized_to_its_volatility_stop(self):
        d = desk(); d.markets["BTC/USD"] = market("BTC/USD", 100_000, T0, rng=0.0125)   # stop 2.5% + 0.5% fees = 3%
        buy(d, 1000)
        row = d.db.execute("SELECT usd, why, verdict FROM log").fetchone()
        self.assertEqual(row[2], "Filled on paper"); self.assertAlmostEqual(row[0], 500.0)
        self.assertIn("Volatility stop 3.0%", row[1]); self.assertAlmostEqual(d.stop_pct("BTC/USD"), 0.03)

    def test_the_fixed_mode_is_unchanged(self):
        d = desk("fixed"); d.markets["BTC/USD"] = market("BTC/USD", 100_000, T0, rng=0.0125)
        buy(d, 1000)
        self.assertAlmostEqual(d.db.execute("SELECT usd FROM log").fetchone()[0], 1000.0)
        self.assertEqual(d.stop_pct("BTC/USD"), d.limit("stop_loss"))

    def test_without_enough_candles_the_fixed_stop_applies(self):
        d = desk(); m = market("BTC/USD", 100_000, T0); m["candles"] = []; d.markets["BTC/USD"] = m
        buy(d, 1000)
        self.assertAlmostEqual(d.db.execute("SELECT usd FROM log").fetchone()[0], 1000.0)
        self.assertEqual(d.stop_pct("BTC/USD"), d.limit("stop_loss"))

    def test_a_wide_stop_rides_out_a_dip_the_fixed_stop_would_sell(self):
        for mode, sold in (("atr", False), ("fixed", True)):
            d = desk(mode); d.markets["BTC/USD"] = market("BTC/USD", 100_000, T0, rng=0.0125)
            buy(d, 1000)
            d.markets["BTC/USD"] = market("BTC/USD", 98_500, T0 + 60, rng=0.0125)   # down 1.5% plus fees: past 1.5%, inside 3%
            d.check_exits(T0 + 60, "BTC/USD")
            self.assertEqual(d.qty("BTC/USD") == 0, sold, mode)

    def test_the_volatility_stop_sells_and_is_cleared(self):
        d = desk(); d.markets["BTC/USD"] = market("BTC/USD", 100_000, T0, rng=0.0125)
        buy(d, 1000)
        d.markets["BTC/USD"] = market("BTC/USD", 97_000, T0 + 60, rng=0.0125)
        d.check_exits(T0 + 60, "BTC/USD")
        self.assertEqual(d.qty("BTC/USD"), 0)
        why = d.db.execute("SELECT why FROM log ORDER BY rowid DESC").fetchone()[0]
        self.assertTrue(why.startswith("Stop-loss") and "volatility stop 3.0%" in why, why)
        self.assertIsNone(d.get(pos("stop", "BTC/USD"), None))

    def test_levels_and_risk_meter_use_the_stop_in_force(self):
        d = desk(); d.markets["BTC/USD"] = market("BTC/USD", 100_000, T0, rng=0.0125)
        buy(d, 1000)
        self.assertAlmostEqual(d.risk("BTC/USD")["stop"]["limit"], 0.03)
        lv = d.levels("BTC/USD")
        self.assertLess(lv["stop"], 100_000 * 0.975)

    def test_switching_back_to_fixed_covers_open_positions(self):
        d = desk(); d.markets["BTC/USD"] = market("BTC/USD", 100_000, T0, rng=0.0125)
        buy(d, 1000); d.put("stop_mode", "fixed")
        self.assertEqual(d.stop_pct("BTC/USD"), d.limit("stop_loss"))


class TwinTests(unittest.TestCase):
    def pair(self):
        live, twin = desk("atr"), desk("fixed"); live.mirror = twin
        live.markets["BTC/USD"] = market("BTC/USD", 100_000, T0, rng=0.0125)
        return live, twin

    def test_the_twin_takes_the_team_order_before_sizing(self):
        live, twin = self.pair(); buy(live, 1000)
        self.assertAlmostEqual(twin.db.execute("SELECT usd FROM log").fetchone()[0], 1000.0)
        self.assertAlmostEqual(live.db.execute("SELECT usd FROM log").fetchone()[0], 500.0)
        self.assertEqual(twin.get("born", None), T0)

    def test_sell_all_there_is_sell_all_here(self):
        live, twin = self.pair(); buy(live, 1000)
        held = live.qty("BTC/USD") * live.markets["BTC/USD"]["bid"]
        live.execute({"action": "SELL", "usd": held, "why": "Team sell"}, T0 + 60, "BTC/USD")
        self.assertEqual(live.qty("BTC/USD"), 0); self.assertEqual(twin.qty("BTC/USD"), 0)

    def test_half_a_sell_is_half_here_too(self):
        live, twin = self.pair(); buy(live, 1000)
        held = live.qty("BTC/USD") * live.markets["BTC/USD"]["bid"]; before = twin.qty("BTC/USD")
        live.execute({"action": "SELL", "usd": held / 2, "why": "Team trim"}, T0 + 60, "BTC/USD")
        self.assertAlmostEqual(twin.qty("BTC/USD"), before / 2, places=9)

    def test_manual_orders_and_holds_are_not_copied(self):
        live, twin = self.pair()
        buy(live, 1000, why="Manual order by you")
        live.execute({"action": "HOLD", "usd": 0, "why": "-"}, T0, "BTC/USD")
        self.assertEqual(twin.db.execute("SELECT COUNT(*) FROM log").fetchone()[0], 0)


class BoardTests(unittest.TestCase):
    def test_before_any_order_it_has_not_started(self):
        live, twin = desk("atr"), desk("fixed")
        self.assertEqual(scoreboard.stops_test(live, twin, T0), {"started": False, "mode": "atr"})

    def test_it_compares_only_trades_opened_since_the_start(self):
        live, twin = desk("atr"), desk("fixed")
        live.markets["BTC/USD"] = market("BTC/USD", 100_000, T0 - 3600, rng=0.0125)
        buy(live, 1000, t=T0 - 3600)                                   # opened before the twin existed
        live.mirror = twin
        live.markets["BTC/USD"] = market("BTC/USD", 100_000, T0, rng=0.0125)
        live.execute({"action": "SELL", "usd": 10_000, "why": "Team sell"}, T0, "BTC/USD")
        buy(live, 1000, t=T0 + 60)
        live.markets["BTC/USD"] = market("BTC/USD", 97_000, T0 + 120, rng=0.0125)
        live.check_exits(T0 + 120, "BTC/USD"); twin.markets["BTC/USD"] = live.markets["BTC/USD"]; twin.check_exits(T0 + 120, "BTC/USD")
        o = scoreboard.stops_test(live, twin, T0 + 200)
        self.assertTrue(o["started"]); self.assertEqual([r["trades"] for r in o["rows"]], [1, 1])
        a, b = o["rows"]
        self.assertEqual((a["stops"], b["stops"]), (1, 1))
        self.assertGreater(a["avg_loss"], b["avg_loss"])                # half the size, so a smaller loss (losses are negative)
        self.assertIn("Too early", o["verdict"])


class HourlyTests(unittest.TestCase):
    def test_ready_made_hourly_candles_give_the_same_reading(self):
        self.assertAlmostEqual(riskstops.atr_hourly([(101.5, 98.5, 100.0)] * 20), 0.03)
        self.assertIsNone(riskstops.atr_hourly([(101, 99, 100)] * 3))
        self.assertAlmostEqual(riskstops.stop_for([], 0.0025, hourly=[(101.5, 98.5, 100.0)] * 20), 0.065)
        self.assertIsNone(riskstops.stop_for([], 0.0025, hourly=[]))


if __name__ == "__main__":
    unittest.main()
