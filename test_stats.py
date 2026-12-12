import json, threading, time, unittest, urllib.request

import stats
from desk import Desk, serve, fee_of
from test_desk import market


def row(t, action, usd, price, why="x", verdict="Filled on paper", symbol="BTC/USD", notes=None):
    return {"t": t, "action": action, "usd": usd, "price": price, "why": why, "verdict": verdict, "symbol": symbol, "notes": notes}


class RoundTripTests(unittest.TestCase):
    def test_one_round_trip_with_fees(self):
        trips = stats.round_trips([row(0, "BUY", 1000, 100), row(60, "SELL", 1100, 110)], fee_of)
        self.assertEqual(len(trips), 1)
        # cost 1000 * 1.0025; proceeds 1100 * 0.9975
        self.assertAlmostEqual(trips[0]["pnl"], 1100 * 0.9975 - 1000 * 1.0025)
        self.assertAlmostEqual(trips[0]["fees"], 1000 * 0.0025 + 1100 * 0.0025)
        self.assertEqual(trips[0]["exit"], "Team call")

    def test_two_buys_and_a_partial_sell_make_one_trip_only_when_flat(self):
        rows = [row(0, "BUY", 500, 100), row(10, "BUY", 500, 100), row(20, "SELL", 600, 120), row(30, "SELL", 600, 120)]
        trips = stats.round_trips(rows[:3], fee_of)
        self.assertEqual(trips, [])  # still holding half
        trips = stats.round_trips(rows, fee_of)
        self.assertEqual(len(trips), 1)
        self.assertAlmostEqual(trips[0]["pnl"], 1200 * 0.9975 - 1000 * 1.0025)

    def test_blocked_and_hold_rows_are_ignored_and_exit_reasons_are_named(self):
        rows = [row(0, "HOLD", 0, 0, verdict="No order"), row(1, "BUY", 1000, 100, verdict="Blocked: stale"), row(2, "BUY", 1000, 100),
                row(3, "SELL", 980, 98, why="Stop-loss: position down 2.00% after fees."),
                row(4, "BUY", 1000, 100), row(5, "SELL", 1020, 102, why="Take profit: price turned down")]
        trips = stats.round_trips(rows, fee_of)
        self.assertEqual([t["exit"] for t in trips], ["Stop-loss", "Take profit"])

    def test_stocks_use_the_stock_fee_and_markets_are_kept_apart(self):
        rows = [row(0, "BUY", 1000, 100, symbol="SPY"), row(1, "BUY", 1000, 50, symbol="BTC/USD"), row(2, "SELL", 1000, 100, symbol="SPY")]
        trips = stats.round_trips(rows, fee_of)
        self.assertEqual([t["symbol"] for t in trips], ["SPY"])
        self.assertAlmostEqual(trips[0]["pnl"], 1000 * (1 - 0.0005) - 1000 * (1 + 0.0005))

    def test_summary_numbers(self):
        trips = [{"pnl": 30.0, "fees": 1, "exit": "Take profit", "t0": 0, "t1": 600}, {"pnl": -10.0, "fees": 1, "exit": "Stop-loss", "t0": 0, "t1": 1200},
                 {"pnl": 10.0, "fees": 1, "exit": "Team call", "t0": 0, "t1": 1800}]
        s = stats.summary(trips)
        self.assertEqual((s["trades"], s["wins"]), (3, 2))
        self.assertAlmostEqual(s["win_rate"], 2 / 3)
        self.assertAlmostEqual(s["avg_win"], 20.0); self.assertAlmostEqual(s["avg_loss"], -10.0)
        self.assertAlmostEqual(s["profit_factor"], 4.0); self.assertAlmostEqual(s["expectancy"], 10.0)
        self.assertAlmostEqual(s["minutes"], 20.0)
        self.assertEqual(s["by_exit"]["Stop-loss"], {"n": 1, "pnl": -10.0})

    def test_no_trades_gives_empty_numbers_not_errors(self):
        s = stats.summary([])
        self.assertEqual((s["trades"], s["win_rate"], s["profit_factor"], s["best"]), (0, None, None, None))

    def test_drawdown_and_thinning(self):
        self.assertAlmostEqual(stats.drawdown([(0, 100), (1, 120), (2, 90), (3, 110)]), 0.25)
        self.assertEqual(stats.drawdown([]), 0.0)
        self.assertEqual(len(stats.thin([(i, i) for i in range(1000)], 100)), 100)
        self.assertEqual(stats.thin([(1, 2)]), [[1, 2]])


class DeskStatsTests(unittest.TestCase):
    def test_equity_is_recorded_at_most_every_five_minutes(self):
        d = Desk(":memory:", symbols=["BTC/USD"])
        for t in (1000, 1100, 1299, 1301, 1700):
            m = market(); m["time"] = t
            d.tick(m, now=t)
        self.assertEqual(len(d.stats()["curve"]), 3)
        self.assertEqual(d.stats()["since"], 1000)

    def test_a_filled_round_trip_shows_up_with_the_agents_notes(self):
        calls = iter([{"action": "BUY", "usd": 2000, "why": "buy", "notes": {"chart": "uptrend", "skeptic": "late"}},
                      {"action": "SELL", "usd": 3000, "why": "sell"}])
        d = Desk(":memory:", lambda closes, held: next(calls), symbols=["BTC/USD"])
        now = time.time()
        first, second = market(bar=1), market(price=101_000.0, bar=2)
        first["time"], second["time"] = now, now + 900
        d.tick(first, now=now)
        d.tick(second, now=now + 900)
        s = d.stats()
        self.assertEqual(s["summary"]["trades"], 1)
        self.assertEqual(s["trips"][0]["notes"], {"chart": "uptrend", "skeptic": "late"})
        self.assertGreater(s["summary"]["total"], 0)
        self.assertEqual(d.stats("ETH/USD")["summary"]["trades"], 0)

    def test_stats_over_http(self):
        d = Desk(":memory:", symbols=["BTC/USD"])
        server = serve({"crypto": d}, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/api/stats?d=crypto") as r:
                body = json.load(r)
            self.assertEqual(body["summary"]["trades"], 0)
            self.assertEqual(body["curve"], [])
        finally:
            server.shutdown(); server.server_close()


if __name__ == "__main__":
    unittest.main()


class LevelsTests(unittest.TestCase):
    def held(self):
        d = Desk(":memory:", lambda closes, held: {"action": "BUY", "usd": 2000, "why": "go"}, symbols=["BTC/USD", "ETH/USD"])
        m = market(); m["time"] = time.time()
        d.tick(m, now=m["time"])
        return d, m

    def test_flat_desk_has_no_levels(self):
        d = Desk(":memory:", symbols=["BTC/USD"])
        self.assertIsNone(d.levels()); self.assertIsNone(d.snapshot()["levels"])

    def test_levels_match_the_exit_rules(self):
        d, m = self.held()
        lv = d.levels()
        self.assertLess(lv["stop"], lv["even"]); self.assertLess(lv["even"], lv["arm"]); self.assertNotIn("exit", lv)
        # at the stop price the position's gain, after fees, is exactly the stop-loss limit
        d.markets["BTC/USD"]["bid"] = lv["stop"]
        self.assertAlmostEqual(d.gain(), -d.limit("stop_loss"), places=6)
        d.markets["BTC/USD"]["bid"] = lv["even"]
        self.assertAlmostEqual(d.gain(), 0, places=6)
        d.markets["BTC/USD"]["bid"] = lv["arm"]
        self.assertAlmostEqual(d.gain(), d.limit("take_arm"), places=6)

    def test_trailing_exit_appears_once_watching_and_never_sits_below_break_even(self):
        d, m = self.held()
        d.put(pos_key("peak"), m["bid"] * 1.05)
        lv = d.levels()
        self.assertAlmostEqual(lv["exit"], m["bid"] * 1.05 * (1 - d.limit("pullback")))
        d.put(pos_key("peak"), lv["even"] * 1.0001)
        self.assertAlmostEqual(d.levels()["exit"], lv["even"])

    def test_snapshot_lists_fills_for_the_chosen_market_only(self):
        d, m = self.held()
        s = d.snapshot()
        self.assertEqual([f["side"] for f in s["fills"]], ["BUY"])
        self.assertEqual(d.snapshot("ETH/USD")["fills"], [])


def pos_key(name):
    from desk import pos
    return pos(name, "BTC/USD")
