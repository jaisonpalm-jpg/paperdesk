import json, math, os, tempfile, time, unittest

import backtest
import agents
from backtest import Replays, replay
from desk import Desk, momentum_agent, new_replay_desk, fee_of
import test_agents

START = 1_700_000_000 - (1_700_000_000 % 900)


def candles(n, f):
    """n 15-minute candles whose close follows f(i); wicks 0.1% either side."""
    out = []
    for i in range(n):
        o, c = f(i - 1) if i else f(0), f(i)
        out.append([START + i * 900, o, max(o, c) * 1.001, min(o, c) * .999, c])
    return out


def make(agent, sym="BTC/USD", limits=None):
    return new_replay_desk(agent, sym, limits)


class EngineTests(unittest.TestCase):
    def test_rising_market_trend_rule_trades_and_hold_gains(self):
        data = candles(160, lambda i: 100_000 * (1 + 0.0004 * i))
        r = replay(lambda a: make(a), "BTC/USD", data, START + 40 * 900, momentum_agent)
        self.assertGreater(r["bars"], 100)
        self.assertGreater(r["decisions"], 100)           # it was asked on (nearly) every candle
        self.assertGreater(r["pnl"], 0)                   # bought into a steady rise, so it ends ahead
        self.assertGreater(r["hold_pnl"], 0)
        self.assertEqual(len(r["curve"]), min(100, r["bars"])); self.assertFalse(r["stopped"])

    def test_hold_baseline_matches_hand_arithmetic(self):
        flat = candles(120, lambda i: 100_000.0)
        r = replay(lambda a: make(a), "BTC/USD", flat, START + 40 * 900, lambda c, h, symbol=None: {"action": "HOLD", "usd": 0, "why": "-"})
        # bought $5,000 at the ask (0.01% over) and valued at the bid: down by the spread and the fee only
        expected = -(5000 * 0.0025) - 5000 * 0.0002
        self.assertAlmostEqual(r["hold_pnl"], expected, delta=0.2)
        self.assertEqual(r["pnl"], 0)  # an agent that never trades finishes where it started

    def test_a_crash_inside_one_candle_hits_the_stop_at_the_low(self):
        def f(i): return 100_000.0
        data = candles(100, f)
        t0 = data[60][0]
        data[60] = [t0, 100_000, 100_100, 90_000, 100_000]  # wicks down 10% and back
        buy_once = {"done": False}

        def agent(closes, held, symbol=None):
            if not buy_once["done"] and held == 0:
                buy_once["done"] = True
                return {"action": "BUY", "usd": 4000, "why": "go"}
            return {"action": "HOLD", "usd": 0, "why": "-"}
        r = replay(lambda a: make(a), "BTC/USD", data, data[40][0], agent)
        self.assertEqual([t["exit"] for t in r["trips"]], ["Stop-loss"]); self.assertLess(r["pnl"], 0)

    def test_the_team_step_only_lets_every_nth_candle_through(self):
        asked = []
        def agent(closes, held, symbol=None):
            asked.append(1); return {"action": "HOLD", "usd": 0, "why": "-"}
        data = candles(100, lambda i: 100_000.0)
        r = replay(lambda a: make(a), "BTC/USD", data, data[40][0], agent, step=4)
        self.assertEqual(len(asked), -(-r["decisions"] // 4))

    def test_cancel_stops_early_and_progress_is_reported(self):
        data = candles(100, lambda i: 100_000.0); seen = []
        r = replay(lambda a: make(a), "BTC/USD", data, data[40][0], momentum_agent, progress=lambda d, t: seen.append((d, t)),
                   cancelled=lambda: len(seen) >= 5)
        self.assertTrue(r["stopped"]); self.assertEqual(r["bars"], 5); self.assertEqual(seen[-1][0], 5)

    def test_replay_desk_is_isolated_and_uses_live_limits(self):
        d = new_replay_desk(momentum_agent, "BTC/USD", {"max_order": 1000})
        self.assertEqual(d.limit("max_order"), 1000); self.assertEqual(d.snapshot()["cash"], 100_000)


class PlanAndRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.team, _ = test_agents.team(); self.team.set_cap(5.0)
        self.live = Desk(":memory:", symbols=["BTC/USD"])
        self.data = candles(400, lambda i: 100_000 * (1 + 0.0003 * math.sin(i / 9) + 0.0002 * i / 100))
        self.fetched = []
        def fetch(sym, a, b):
            self.fetched.append((sym, a, b)); return self.data
        now = START + 399 * 900
        self.r = Replays(os.path.join(self.tmp, "r.json"), {"crypto": self.live}, self.team, fetch, make, fee_of, now=lambda: now)

    def wait(self):
        for _ in range(400):
            if not self.r.job["running"]: return
            time.sleep(0.05)
        self.fail("replay did not finish")

    def test_rules_replay_runs_saves_and_charges_nothing(self):
        spent = self.team.spent()
        out = self.r.start("crypto", "BTC/USD", 1, "rules", 1, False)
        self.assertEqual((out["error"], out["started"]), ("", True)); self.wait()
        snap = self.r.snapshot(); res = snap["results"][0]
        self.assertEqual(res["symbol"], "BTC/USD"); self.assertEqual([x["name"] for x in res["runs"]], ["Simple trend rule"])
        self.assertIn("pnl", res["hold"]); self.assertEqual(self.team.spent(), spent); self.assertEqual(snap["job"]["error"], "")
        self.assertEqual(self.fetched[0][0], "BTC/USD"); self.assertLess(self.fetched[0][1], self.fetched[0][2] - 86400)  # asked for warm-up history too

    def test_team_replay_needs_confirmation_then_runs_and_charges_the_real_team(self):
        out = self.r.start("crypto", "BTC/USD", 1, "team", 4, False)
        self.assertTrue(out["needs_confirm"]); self.assertGreater(out["plan"]["calls"], 0); self.assertFalse(self.r.job["running"])
        before = self.team.spent()
        out = self.r.start("crypto", "BTC/USD", 1, "team", 4, True); self.assertTrue(out["started"]); self.wait()
        res = self.r.snapshot()["results"][0]
        self.assertEqual([x["name"] for x in res["runs"]], ["Simple trend rule", "AI team"])
        team_run = res["runs"][1]; self.assertGreater(team_run["calls"], 0)
        self.assertAlmostEqual(self.team.spent() - before, team_run["cost"], places=3); self.assertGreater(self.team.spent(), before)

    def test_refusals(self):
        s = lambda *a: self.r.start(*a)["error"]
        self.assertEqual(self.r.job["running"], False)
        self.assertIn("not on this desk", s("crypto", "ETH/USD", 1, "rules", 1, False))
        self.assertIn("1, 3, 7 or 14", s("crypto", "BTC/USD", 2, "rules", 1, False))
        self.assertIn("limit is", s("crypto", "BTC/USD", 14, "team", 1, False))
        self.team.set_cap(0.0001); self.team.charge(1)
        self.assertIn("budget", s("crypto", "BTC/USD", 1, "team", 4, True))
        t2, _ = test_agents.team(); t2.set_agent("lead", on=False)
        r2 = Replays(os.path.join(self.tmp, "x.json"), {"crypto": self.live}, t2, None, make, fee_of)
        self.assertIn("Desk Lead", r2.start("crypto", "BTC/USD", 1, "team", 4, True)["error"])

    def test_one_at_a_time_and_fetch_failure_is_reported_not_raised(self):
        def boom(sym, a, b): raise OSError("no network")
        r = Replays(os.path.join(self.tmp, "b.json"), {"crypto": self.live}, self.team, boom, make, fee_of, now=lambda: START)
        r.start("crypto", "BTC/USD", 1, "rules", 1, False)
        for _ in range(100):
            if not r.job["running"]: break
            time.sleep(0.05)
        self.assertIn("stopped", r.job["error"]); self.assertEqual(r.snapshot()["results"], [])
        r.job["running"] = True
        self.assertIn("already running", r.start("crypto", "BTC/USD", 1, "rules", 1, False)["error"])

    def test_only_the_last_three_results_are_kept(self):
        for _ in range(4):
            self.r.start("crypto", "BTC/USD", 1, "rules", 1, False); self.wait()
        self.assertEqual(len(self.r.snapshot()["results"]), 3)


class ReplicaTests(unittest.TestCase):
    def test_replica_copies_switches_and_models_but_not_spend_and_keeps_helpers_off(self):
        t, _ = test_agents.team(); t.set_agent("scout", on=True); t.set_agent("skeptic", model="other/model")
        c = t.replica(1.5)
        self.assertEqual(c.cap(), 1.5); self.assertEqual(c.spent(), 0)
        self.assertEqual(c.model("skeptic"), "other/model")
        self.assertFalse(c.is_on("scout")); self.assertTrue(c.is_on("lead"))
        self.assertTrue(c.is_on("gate"))
        c.charge(0.2); t.charge(0.1)
        self.assertAlmostEqual(c.spent(), 0.2); self.assertAlmostEqual(t.spent(), 0.1)

    def test_call_cost_guess_and_average(self):
        t, _ = test_agents.team()
        self.assertGreater(t.call_cost(), 0)
        t.put("calls:lead", 40); t.charge(0.4)
        self.assertAlmostEqual(t.call_cost(), 0.01)


if __name__ == "__main__":
    unittest.main()
