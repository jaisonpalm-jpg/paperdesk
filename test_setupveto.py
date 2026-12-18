import unittest

import scoreboard
import setupveto
import setups
from desk import Desk

T0 = 1_800_000_000.0 - (1_800_000_000 % 86400) + 20 * 3600     # 8 pm UTC


def make(n=400, pull=16, last_up=True, trend=1.0012):
    c, p = [], 100.0
    for i in range(n):
        t, prev = T0 - (n - i) * 900, p
        if i < n - pull: p *= trend
        else: p *= 0.9990 if i % 2 else 1.0009
        if i == n - 1: p = prev * (1.0009 if last_up else 0.9990)
        c.append([t, prev, max(p, prev) * 1.0005, min(p, prev) * 0.9995, p, 1000.0])
    return c


class CheckTests(unittest.TestCase):
    def test_a_pullback_in_an_uptrend_is_a_setup(self):
        c = make(); ok, why = setupveto.check([x[4] for x in c], c, "BTC/USD", T0)
        self.assertTrue(ok, why); self.assertIn("RSI", why)

    def test_each_rule_can_say_no(self):
        c = make(last_up=False); self.assertEqual(setupveto.check([x[4] for x in c], c, "BTC/USD", T0)[1], "last candle did not close up")
        c = make(trend=0.9988); self.assertIn("trend", setupveto.check([x[4] for x in c], c, "BTC/USD", T0)[1])
        c = make(pull=0); self.assertIn("RSI", setupveto.check([x[4] for x in c], c, "BTC/USD", T0)[1])
        c = make(); self.assertEqual(setupveto.check([x[4] for x in c][:30], c, "BTC/USD", T0)[1], "not enough history")


class AgentTests(unittest.TestCase):
    def agent(self, reply):
        asked = []
        def ask(system, user, now): asked.append((system, user)); return reply
        a = setupveto.Agent(lambda s: make(), ask if reply != "off" else None, lambda s: "context line", now=lambda: T0)
        return a, asked

    def test_buys_when_the_skeptic_sees_no_reason(self):
        a, asked = self.agent('{"veto": false, "reason": "fine"}')
        p = a([x[4] for x in make()], 0, "BTC/USD")
        self.assertEqual((p["action"], p["usd"]), ("BUY", setupveto.STAKE)); self.assertIn("saw no reason", p["why"])
        self.assertIn("context line", asked[0][1]); self.assertIn("only veto", asked[0][0])

    def test_a_veto_holds_and_is_kept(self):
        a, _ = self.agent('{"veto": true, "reason": "earnings in two hours"}')
        p = a([x[4] for x in make()], 0, "BTC/USD")
        self.assertEqual(p["action"], "HOLD"); self.assertIn("earnings in two hours", p["why"])
        self.assertEqual(a.view()["vetoes"], 1)
        a.score_vetoes(lambda s: a.vetoes[0]["price"] * 0.98, T0 + 5 * 3600)
        self.assertAlmostEqual(a.view()["avg_after"], -0.02)

    def test_no_model_means_the_setup_is_taken_and_said_so(self):
        a, _ = self.agent("off")
        p = a([x[4] for x in make()], 0, "BTC/USD")
        self.assertEqual(p["action"], "BUY"); self.assertIn("could not be reached", p["why"])

    def test_the_same_market_is_not_asked_twice_in_fifteen_minutes(self):
        a, asked = self.agent('{"veto": true, "reason": "falling hard"}')
        a([x[4] for x in make()], 0, "BTC/USD"); a([x[4] for x in make()], 0, "BTC/USD")
        self.assertEqual((len(asked), a.view()["vetoes"]), (1, 1))

    def test_sells_when_the_trend_turns_down(self):
        a, _ = self.agent('{"veto": false}')
        down = [100 * 0.998 ** i for i in range(100)]
        self.assertEqual(a(down, 500, "BTC/USD")["action"], "SELL")

    def test_vetoes_survive_a_restart(self):
        d = Desk(":memory:", lambda *a, **k: None, "x", ["BTC/USD"])
        a, _ = self.agent('{"veto": true, "reason": "x"}'); a.store = d
        a([x[4] for x in make()], 0, "BTC/USD")
        b = setupveto.Agent(lambda s: [], None); b.store = d
        self.assertEqual(b.view()["vetoes"], 1)


class FeeFilterTests(unittest.TestCase):
    def test_a_market_too_quiet_for_the_fees_is_refused(self):
        from test_riskstops import market, T0 as R0
        for rng, ok in ((0.003, False), (0.008, True)):
            d = Desk(":memory:", lambda *a, **k: None, "x", ["BTC/USD"]); d.put("stop_mode", "fixed"); d.fee_filter = True
            d.markets["BTC/USD"] = market("BTC/USD", 100_000, R0, rng=rng)
            d.execute({"action": "BUY", "usd": 500, "why": "Team buy"}, R0, "BTC/USD")
            v = d.db.execute("SELECT verdict FROM log").fetchone()[0]
            self.assertEqual(v == "Filled on paper", ok, v)
            if not ok: self.assertIn("too quiet to beat the fees (typical hourly move 0.30%, fees 0.50%", v)


class ConfidenceTests(unittest.TestCase):
    def trips(self, spec):
        out = []
        for conf, wins, losses in spec:
            out += [{"why": f"Team buy (confidence {conf})", "pnl": 10.0, "basis": 500} for _ in range(wins)]
            out += [{"why": f"Team buy (confidence {conf}) · Volatility stop 2%", "pnl": -8.0, "basis": 500} for _ in range(losses)]
        return out

    def test_too_early_below_a_hundred(self):
        o = scoreboard.confidence(self.trips([(65, 5, 5)]))
        self.assertEqual(o["n"], 10); self.assertIn("Too early: 10 of 100", o["verdict"])
        self.assertEqual(o["rows"][0]["name"], "60-69")

    def test_confidence_that_pays(self):
        o = scoreboard.confidence(self.trips([(62, 20, 30), (85, 35, 15)]))
        self.assertIn("Confidence pays", o["verdict"])

    def test_confidence_that_does_not_separate_winners(self):
        o = scoreboard.confidence(self.trips([(62, 25, 25), (85, 26, 24)]))
        self.assertIn("does not separate winners", o["verdict"])

    def test_trades_without_a_confidence_are_left_out(self):
        o = scoreboard.confidence([{"why": "Copy rule", "pnl": 5, "basis": 100}])
        self.assertEqual((o["n"], o["rows"]), (0, []))


if __name__ == "__main__":
    unittest.main()
