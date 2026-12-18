import pathlib
import tempfile
import unittest

import cryptomiss
import guards
from desk import Desk

T0 = 1_800_000_000.0


def hold(c, h, symbol=None): return {"action": "HOLD", "usd": 0, "why": "-"}


def market(sym, closes, t):
    bars = [(t - 900 * (len(closes) - 1 - i), c) for i, c in enumerate(closes)]
    c = closes[-1]
    return {"symbol": sym, "bid": c * .9999, "ask": c * 1.0001, "time": t, "bars": bars, "candles": []}


class MoveTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.addCleanup(self.dir.cleanup)
        self.d = Desk(":memory:", hold, "Agent team", ["BTC/USD", "ETH/USD"])
        self.w = cryptomiss.Watch(pathlib.Path(self.dir.name) / "m.json", self.d, log=lambda *a: None)

    def play(self, path, log=None):
        """Feed a price path one 15-minute close at a time; log(i, t) may write desk decisions."""
        closes = [100.0] * 30
        for i, p in enumerate(path):
            closes.append(p); t = T0 + 900 * i
            self.d.markets["BTC/USD"] = market("BTC/USD", closes[-200:], t)
            if log: log(i, t)
            self.w.step(t)

    def write(self, t, action, verdict, why="x"):
        self.d.db.execute("INSERT INTO log (t, action, usd, price, why, verdict, symbol) VALUES (?,?,?,?,?,?,?)", (t, action, 500, 100, why, verdict, "BTC/USD"))

    def rise(self): return [100, 99, 98, 99, 100.5, 101.5, 102.5, 103, 103.2, 101.9]   # a 5% rise from 98, then 1.3% back

    def test_a_rise_the_risk_gate_blocked_is_recorded_with_the_rule(self):
        self.play(self.rise(), lambda i, t: self.write(t, "BUY", "Blocked: market is risk-off and 2 positions are already open") if i in (4, 5) else None)
        x = self.w.view()["moves"][0]
        self.assertEqual((x["side"], x["outcome"]), ("up", "blocked")); self.assertAlmostEqual(x["move"], 103.2 / 98 - 1, places=4)
        self.assertEqual(x["detail"], "market is risk-off and 2 positions are already open (2 times)")
        self.assertEqual(self.w.view()["rules"][0], ("market is risk-off and 2 positions are already open", 1))

    def test_caught_late_held_and_not_asked(self):
        for log, want in ((lambda i, t: self.write(t, "BUY", "Filled on paper") if i == 4 else None, "caught"),
                          (lambda i, t: self.write(t, "BUY", "Filled on paper") if i == 8 else None, "late"),
                          (lambda i, t: self.write(t, "HOLD", "No order", "Wait for confirmation.") if i == 5 else None, "held"),
                          (None, "not asked")):
            self.setUp(); self.play(self.rise(), log)
            self.assertEqual(self.w.view()["moves"][0]["outcome"], want, want)

    def test_falls_count_as_avoided_or_stopped_out(self):
        self.play([100, 101, 102, 100, 99, 98, 97.5, 98.8])
        x = self.w.view()["moves"][0]; self.assertEqual((x["side"], x["outcome"]), ("down", "avoided"))

    def test_small_moves_are_ignored_and_state_survives_a_restart(self):
        self.play([100, 100.5, 101, 101.5, 101, 100.5])
        self.assertEqual(self.w.view()["moves"], [])
        self.play([100, 98, 101.5])                                   # a rise still going
        w2 = cryptomiss.Watch(self.w.path, self.d, log=lambda *a: None)
        self.assertEqual(len(w2.view()["open"]), 1)


class GuardFollowTests(unittest.TestCase):
    def test_blocks_are_remembered_once_an_hour_and_scored_after_four_hours(self):
        d = Desk(":memory:", hold, "Agent team", ["BTC/USD", "ETH/USD", "SOL/USD"]); d.put("stop_mode", "fixed"); d.guard_kind = "crypto"
        class R:
            def get(self, kind): return {"label": "risk-off", "why": "", "t": T0}
        d.regime = R()
        for s, p in (("ETH/USD", 100), ("SOL/USD", 50), ("BTC/USD", 100)): d.markets[s] = market(s, [p] * 40, T0)
        for s in ("ETH/USD", "SOL/USD"): d.execute({"action": "BUY", "usd": 500, "why": "Team buy"}, T0, s)
        d.execute({"action": "BUY", "usd": 500, "why": "Team buy"}, T0, "BTC/USD")
        d.execute({"action": "BUY", "usd": 500, "why": "Team buy"}, T0 + 900, "BTC/USD")       # the same block again within the hour
        gl = d.get("guardlog", []); self.assertEqual(len(gl), 1); self.assertEqual(gl[0]["rule"], "Market mood (risk-off)")
        d.markets["BTC/USD"] = market("BTC/USD", [104.0] * 40, T0 + 5 * 3600)
        d.score_guards(T0 + 5 * 3600)
        self.assertAlmostEqual(d.get("guardlog", [])[0]["after"], 104 * .9999 / (100 * 1.0001) - 1, places=6)

    def test_report_gives_a_verdict_after_ten(self):
        log = [{"rule": "Market mood (risk-off)", "after": 0.02} for _ in range(10)] + [{"rule": "Correlation cap", "after": -0.01} for _ in range(4)]
        r = {x["rule"]: x for x in guards.block_report(log)}
        self.assertTrue(r["Market mood (risk-off)"]["verdict"].startswith("costing gains")); self.assertEqual(r["Market mood (risk-off)"]["rose"], 10)
        self.assertIsNone(r["Correlation cap"]["verdict"]); self.assertEqual(r["Fee filter"]["blocked"], 0)


if __name__ == "__main__":
    unittest.main()
