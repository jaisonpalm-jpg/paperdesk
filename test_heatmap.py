import unittest
import clock, heatmap
from desk import Desk

T = 1_800_000_000.0   # 08:00 UTC = 03:00 Eastern


def snap(price, prev): return {"latestTrade": {"p": price}, "prevDailyBar": {"c": prev}, "dailyBar": {"c": price}}


class Fake:
    def __init__(self): self.calls = []
    def __call__(self, url, body=None, headers=None):
        self.calls.append(url)
        out = {s: snap(101, 100) for s, _ in heatmap.SECTORS}
        out["XLE"] = snap(97, 100); out["NVDA"] = snap(105, 100)
        return out


class HeatTests(unittest.TestCase):
    def setUp(self):
        self.f = Fake(); self.h = heatmap.Heat(self.f, lambda: {"k": "v"}, now=lambda: T)
        crypto = Desk(":memory:", symbols=["BTC/USD", "SOL/USD"]); stocks = Desk(":memory:", symbols=["SPY", "NVDA"])
        mid = clock.midnight(T)
        crypto.markets["BTC/USD"] = {"bid": 99.9, "ask": 100.1, "bars": [(mid - 900, 95.0), (mid + 900, 97.0), (T, 100.0)]}
        self.desks = {"crypto": crypto, "stocks": stocks}

    def test_tiles_stock_snapshot_coin_since_eastern_midnight(self):
        o = self.h.tiles(self.desks, {"NVDA"})
        t = {x["symbol"]: x for x in o["tiles"]}
        self.assertAlmostEqual(t["BTC/USD"]["change"], 100 / 95 - 1, places=4)
        self.assertAlmostEqual(t["NVDA"]["change"], 0.05); self.assertTrue(t["NVDA"]["team"]); self.assertIsNone(t["SPY"]["change"])
        self.assertIsNone(t["SOL/USD"]["change"])                                    # no prices yet
        self.assertEqual(len(o["sectors"]), 11); self.assertEqual(len(self.f.calls), 1)
        self.h.tiles(self.desks); self.assertEqual(len(self.f.calls), 1)              # cached two minutes
        self.assertIn("XLK", self.f.calls[0]) ; self.assertIn("feed=iex", self.f.calls[0])

    def test_mood_line(self):
        self.h.tiles(self.desks)
        m = self.h.mood()
        self.assertIn("10 of 11 S&P sectors up", m); self.assertIn("weakest Energy -3.0%", m)

    def test_no_keys_no_stock_data(self):
        h = heatmap.Heat(self.f, lambda: None, now=lambda: T)
        o = h.tiles(self.desks); self.assertEqual(o["sectors"], []); self.assertEqual(self.f.calls, []); self.assertEqual(h.mood(), "")


if __name__ == "__main__":
    unittest.main()
