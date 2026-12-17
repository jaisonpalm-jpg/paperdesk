import tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path
import microfut
from desk import momentum_agent

OPEN = datetime(2026, 12, 15, 14, 30, tzinfo=timezone.utc).timestamp()     # Tuesday 9:30 am Eastern


def mkt(price, t, bars_up=True, n=40):
    step = 0.1 if bars_up else -0.1
    closes = [price - step * (n - i) for i in range(n)]
    return {"bid": price - 0.01, "ask": price + 0.01, "time": t, "bars": [(t - 900 * (n - i), c) for i, c in enumerate(closes)]}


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
