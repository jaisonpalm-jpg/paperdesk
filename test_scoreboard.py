import json, threading, unittest, urllib.request
import scoreboard
from scoreboard import board, follow, returns, verdict
from desk import Desk, momentum_agent, serve

DAY = 86400
T0 = 1_800_000_000.0


def hold_agent(closes, held, symbol=None):
    return {"action": "HOLD", "usd": 0, "why": "-"}


def market(sym, price, t, n=40):
    bars = [(t - 900 * (n - i), price * (1 + 0.0004 * (i - n))) for i in range(n)] + [(t, price)]   # a steady rise into `price`
    return {"symbol": sym, "bid": price * .9999, "ask": price * 1.0001, "time": t, "bars": bars, "candles": []}


def pair():
    live = Desk(":memory:", hold_agent, "Agent team", ["BTC/USD", "ETH/USD"])
    shadow = Desk(":memory:", momentum_agent, "Trend rule", ["BTC/USD"])
    return live, shadow


class FollowTests(unittest.TestCase):
    def test_shadow_gets_the_same_symbols_limits_and_ticks_and_is_born_once(self):
        live, shadow = pair(); live.set_limits({"max_order": 3000})
        follow(live, shadow, market("ETH/USD", 3000, T0), now=T0)
        self.assertEqual(shadow.symbols, ["BTC/USD", "ETH/USD"]); self.assertEqual(shadow.limit("max_order"), 3000)
        self.assertEqual(shadow.get("born", None), T0); self.assertIn("ETH/USD", shadow.markets)
        follow(live, shadow, market("BTC/USD", 100_000, T0 + 60), now=T0 + 60); self.assertEqual(shadow.get("born", None), T0)

    def test_a_market_the_shadow_does_not_trade_is_ignored_and_a_removed_one_is_left_alone(self):
        live, shadow = pair(); follow(live, shadow, market("BTC/USD", 100_000, T0), now=T0)
        live.remove_symbol("ETH/USD"); follow(live, shadow, market("BTC/USD", 100_000, T0 + 60), now=T0 + 60)
        self.assertEqual(shadow.symbols, ["BTC/USD", "ETH/USD"])
        follow(live, shadow, market("DOGE/USD", 1, T0 + 90), now=T0 + 90); self.assertNotIn("DOGE/USD", shadow.markets)


class MathTests(unittest.TestCase):
    def test_returns_and_drawdown(self):
        eq = [(1, 100.0, 100.0), (2, 120.0, 110.0), (3, 90.0, 100.0), (4, 110.0, 105.0)]
        r = returns(eq, 1); self.assertEqual((r["start"], r["end"]), (100.0, 110.0)); self.assertAlmostEqual(r["ret"], 0.10); self.assertAlmostEqual(r["dd"], 0.25)
        self.assertAlmostEqual(returns(eq, 2)["ret"], 0.05)
        self.assertIsNone(returns(eq[:1], 1)); self.assertIsNone(returns([(1, 5, None), (2, 6, None)], 2))

    def test_verdict_words(self):
        team, trend, hold = ({"ret": r} for r in (0.05, 0.02, 0.07))
        self.assertIn("Collecting", verdict(None, trend, hold, 0, 0, False))
        early = verdict(team, trend, hold, 3.2, 4, False)
        self.assertIn("Too early", early); self.assertIn("3 days and 4 closed team trades", early); self.assertNotIn("ahead", early)
        done = verdict(team, trend, hold, 20, 30, True)
        self.assertIn("3.0 points ahead of the trend rule", done); self.assertIn("2.0 points behind holding", done); self.assertIn("not proof", done)
        self.assertIn("level with the trend rule", verdict({"ret": 0.0201}, {"ret": 0.02}, None, 20, 30, True))
        self.assertIn("1 day and 1 closed team trade ", verdict(team, trend, hold, 1.0, 1, False) + " ")


class BoardTests(unittest.TestCase):
    def run_market(self, live, shadow, steps=60, start=100_000.0, drift=0.0006):
        price, t = start, T0
        for i in range(steps):
            price *= 1 + drift; t += 900
            for sym in ("BTC/USD",):
                m = market(sym, price, t); live.tick(m, now=t); follow(live, shadow, m, now=t)
        return price, t

    def test_not_started_until_the_shadow_has_ticked(self):
        live, shadow = pair(); self.assertEqual(board(live, shadow, T0), {"started": False})

    def test_rising_market_trend_rule_gains_idle_team_does_not_and_hold_is_scaled_to_the_team_start(self):
        live, shadow = pair(); price, t = self.run_market(live, shadow)
        b = board(live, shadow, t + 60); self.assertTrue(b["started"]); self.assertFalse(b["enough"])
        team, trend, hold = b["rows"]
        self.assertEqual((team["name"], trend["name"], hold["name"]), ("AI team", "Simple trend rule", "Just hold"))
        self.assertAlmostEqual(team["pnl"], 0.0, places=6); self.assertEqual(team["trades"], 0)            # an agent that never trades finishes level
        self.assertGreater(trend["pnl"], 0); self.assertGreater(trend["ret"], 0); self.assertIsNotNone(trend["fees"])
        self.assertGreater(hold["ret"], 0.02); self.assertAlmostEqual(hold["pnl"], 100_000 * hold["ret"], delta=1)
        self.assertIn("Too early", b["verdict"]); self.assertEqual(b["need"], {"days": 14, "trades": 20})

    def test_enough_needs_both_days_and_trades(self):
        live, shadow = pair(); self.run_market(live, shadow, steps=10)
        t0 = shadow.get("born", None)
        self.assertFalse(board(live, shadow, t0 + 30 * DAY)["enough"])       # long enough, too few trades
        live.window = lambda t: {"eq": live.db.execute("SELECT t, v, hold FROM equity WHERE t >= ?", (t,)).fetchall(), "summary": {"trades": 25, "win_rate": .5, "fees": 1.0}}
        self.assertFalse(board(live, shadow, t0 + 3 * DAY)["enough"])        # enough trades, too soon
        self.assertTrue(board(live, shadow, t0 + 15 * DAY)["enough"])

    def test_window_counts_only_trips_that_start_after_the_cut(self):
        d = Desk(":memory:", hold_agent, "x", ["BTC/USD"])
        d.log(100.0, "BUY", 1000, 100, "old", "Filled on paper", "BTC/USD"); d.log(150.0, "SELL", 1100, 110, "old", "Filled on paper", "BTC/USD")
        d.log(300.0, "BUY", 1000, 100, "new", "Filled on paper", "BTC/USD"); d.log(350.0, "SELL", 1200, 120, "new", "Filled on paper", "BTC/USD")
        d.log(250.0, "SELL", 500, 105, "orphan", "Filled on paper", "BTC/USD")
        self.assertEqual(d.window(200.0)["summary"]["trades"], 1); self.assertEqual(d.window(0.0)["summary"]["trades"], 2)


class ApiTests(unittest.TestCase):
    def test_scoreboard_route(self):
        live, shadow = pair(); BoardTests().run_market(live, shadow, steps=8)
        server = serve({"crypto": live}, 0, shadows={"crypto": shadow})
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            b = json.load(urllib.request.urlopen(base + "/api/scoreboard?d=crypto"))
            self.assertTrue(b["started"]); self.assertEqual(len(b["rows"]), 3)
            with self.assertRaises(urllib.error.HTTPError) as e: urllib.request.urlopen(base + "/api/scoreboard?d=nope")
            self.assertEqual(e.exception.code, 404)
        finally:
            server.shutdown(); server.server_close()


if __name__ == "__main__":
    unittest.main()
