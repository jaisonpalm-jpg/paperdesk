import tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path
import microfut
from desk import momentum_agent

OPEN = datetime(2026, 12, 15, 14, 30, tzinfo=timezone.utc).timestamp()     # Tuesday 9:30 am Eastern


def mkt(price, t, bars_up=True, n=40, half=0.2):
    """half: half of each 15-minute candle's range in dollars, which sets the hourly ATR (the default is small enough that the stop sits at the 0.4% floor)."""
    step = 0.1 if bars_up else -0.1
    closes = [price - step * (n - i) for i in range(n)]
    return {"bid": price - 0.01, "ask": price + 0.01, "time": t, "bars": [(t - 900 * (n - i), c) for i, c in enumerate(closes)],
            "candles": [[t - 900 * (n - i), c, c + half, c - half, c] for i, c in enumerate(closes)]}


class MicroTests(unittest.TestCase):
    def setUp(self): self.m = microfut.Micro(Path(tempfile.mkdtemp()) / "m.json", momentum_agent, log=lambda *a: None)

    def test_one_contract_on_a_buy_signal_and_dollars_per_point(self):
        t = OPEN + 3600
        self.assertEqual(self.m.tick("SPY", mkt(600.0, t), t), "buy")
        self.assertEqual(self.m.tick("SPY", mkt(600.5, t + 60), t + 60), "")          # same bar: no new decision
        self.assertAlmostEqual(microfut.per_point("MES"), 50.0)                          # SPY $1 = 10 S&P points = $50 on MES
        self.assertAlmostEqual(self.m.open_pnl("MES"), (600.5 - 600.01) * 50, places=2)
        v = self.m.view(t + 60); r = next(x for x in v["rows"] if x["code"] == "MES")
        self.assertEqual(r["index"], 6005.0); self.assertEqual(v["margin_used"], 2500)

    def test_exit_on_the_trend_turning_scores_both_ways(self):
        t = OPEN + 3600
        self.m.tick("SPY", mkt(600.0, t), t)
        down = mkt(603.0, t + 900, bars_up=False); down["bars"][-1] = (t + 900, 603.0)
        self.assertEqual(self.m.tick("SPY", down, t + 900), "sell")
        tr = self.m.d["trades"][0]
        self.assertAlmostEqual(tr["pnl"], (602.99 - 600.01) * 50 - 3.0, places=2)      # about $149 on a 0.5% move, less $3 of fees
        self.assertAlmostEqual(tr["fund"], 2000 * (602.99 / 600.01 - 1) - 2.0, places=2)
        self.assertAlmostEqual(self.m.d["cash"], microfut.START + tr["pnl"], places=2)

    def test_stop_and_flat_by_355(self):
        t = OPEN + 3600
        self.m.tick("QQQ", mkt(500.0, t), t)
        self.assertEqual(self.m.tick("QQQ", mkt(494.0, t + 60), t + 60), "stop")
        late = datetime(2026, 12, 15, 20, 30, tzinfo=timezone.utc).timestamp()         # 3:30 pm
        self.m.d["day_start"] = self.m.equity()                                        # the stop-out above was over 2% of the account: start a fresh day so this test is about the flat-by rule
        self.m.tick("DIA", mkt(450.0, late), late)
        self.assertIn("MYM", self.m.d["pos"])
        self.assertEqual(self.m.tick("DIA", mkt(451.0, late + 1500), late + 1500), "flat")  # 3:55 pm

    def test_margin_and_daily_loss_limits(self):
        t = OPEN + 3600
        self.assertEqual(self.m.tick("SPY", mkt(500.0, t), t), "buy")                     # $2,500 of margin
        self.assertEqual(self.m.tick("QQQ", mkt(500.0, t), t), "blocked: margin")         # +$3,500 would pass half of $10,000
        self.assertEqual(self.m.tick("DIA", mkt(450.0, t), t), "buy")                     # +$1,700 still fits
        self.assertEqual(self.m.tick("GLD", mkt(250.0, t), t), "blocked: margin")       # +$2,500 more would not
        m2 = microfut.Micro(Path(tempfile.mkdtemp()) / "m.json", momentum_agent)
        m2.tick("SPY", mkt(500.0, t), t); m2.d["day_start"] = 12_000
        self.assertEqual(m2.tick("QQQ", mkt(500.0, t), t), "blocked: daily loss")

    def test_nothing_outside_stock_hours_or_on_stale_prices(self):
        night = OPEN - 4 * 3600
        self.assertEqual(self.m.tick("SPY", mkt(600.0, night), night), "")
        self.assertEqual(self.m.tick("SPY", mkt(600.0, OPEN), OPEN + 3600), "")

    def test_saved_and_reloaded(self):
        t = OPEN + 3600; self.m.tick("SPY", mkt(600.0, t), t)
        again = microfut.Micro(self.m.path, momentum_agent); self.assertIn("MES", again.d["pos"])


if __name__ == "__main__":
    unittest.main()


class ProfitLockTests(unittest.TestCase):
    def setUp(self):
        self.m = microfut.Micro(Path(tempfile.mkdtemp()) / "m.json", momentum_agent, log=lambda *a: None)
        self.t = OPEN + 3600
        self.assertEqual(self.m.tick("SPY", mkt(600.0, self.t), self.t), "buy")

    def go(self, price, k):
        return self.m.tick("SPY", mkt(price, self.t + 60 * k), self.t + 60 * k)

    def test_a_win_under_one_percent_is_not_locked(self):
        self.assertEqual(self.go(604.0, 1), ""); self.assertFalse(self.m.d["pos"]["MES"]["locked"])
        self.assertEqual(self.go(600.5, 2), "")                       # gives it all back: no lock to stop it, the trend rule or the 1% stop decide
        self.assertIn("MES", self.m.d["pos"])

    def test_one_percent_after_fees_arms_the_lock_and_a_half_percent_pullback_sells(self):
        self.assertEqual(self.go(606.2, 1), "armed"); p = self.m.d["pos"]["MES"]
        self.assertTrue(p["locked"]); self.assertAlmostEqual(self.m.lock_floor("MES", p), 606.19 * 0.995, places=2)
        self.assertEqual(self.go(610.0, 2), "peak")                   # the peak moves up and is saved
        self.assertEqual(self.go(607.5, 3), "")                       # still above 0.5% under the 610 peak
        self.assertEqual(self.go(606.9, 4), "lock")
        tr = self.m.d["trades"][0]
        self.assertGreater(tr["pnl"], 0); self.assertIn("Profit lock", tr["why"]); self.assertEqual(tr["v"], "micro-v3")
        self.assertEqual(self.m.trips_between(0, self.t + 9999)[0]["notes"]["rule_version"], "micro-v3")

    def test_the_lock_never_sells_below_break_even_and_old_positions_still_work(self):
        self.go(606.2, 1)
        p = self.m.d["pos"]["MES"]
        self.assertGreaterEqual(self.m.lock_floor("MES", p), p["entry"] * (1 + self.m.fee_move("MES", p["entry"])))
        del p["peak"], p["locked"], p["v"]                             # a position saved before this change
        self.assertEqual(self.go(601.0, 2), "")
        self.m.d["trades"].append({"code": "MES", "opened": 1, "closed": 2, "pnl": 1.0, "fund": 0, "entry": 1, "exit": 2, "move": 0, "why": "x"})
        self.assertEqual(self.m.trips_between(0, 9e12)[-1]["notes"]["rule_version"], "micro-v1")
