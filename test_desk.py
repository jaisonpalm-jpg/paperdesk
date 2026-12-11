import time, unittest
from desk import Desk


def market(price=100_000.0, bar=1, age=0, rising=True):
    now = time.time()
    closes = [price - (32 - i) * (10 if rising else -10) for i in range(32)]
    return {"bid": price, "ask": price + 10, "time": now - age, "bars": [(bar * 900 + i, c) for i, c in enumerate(closes)]}


def buyer(usd):
    return lambda closes, held: {"action": "BUY", "usd": usd, "why": "test"}


class DeskTests(unittest.TestCase):
    def last(self, d):
        return d.snapshot()["log"][0]["verdict"]

    def test_buy_fills_once_per_candle(self):
        d = Desk(":memory:", buyer(2000)); m = market()
        d.tick(m); d.tick(m)
        self.assertEqual(len(d.snapshot()["log"]), 1)
        self.assertEqual(self.last(d), "Filled on paper")
        self.assertAlmostEqual(d.snapshot()["cash"], 100_000 - 2005)

    def test_blocks(self):
        for usd, age, why in [(9000, 0, "max order"), (2000, 999, "stale"), (float("nan"), 0, "bad order")]:
            d = Desk(":memory:", buyer(usd)); d.tick(market(age=age))
            self.assertIn(why, self.last(d))

    def test_exposure_limit(self):
        d = Desk(":memory:", buyer(5000))
        for i in range(12): d.tick(market(bar=i + 1))
        self.assertLessEqual(d.snapshot()["exposure"], 0.5)
        self.assertIn("max exposure", self.last(d))

    def test_daily_loss_stop(self):
        d = Desk(":memory:", buyer(5000))
        for i in range(6): d.tick(market(bar=i + 1))
        d.tick(market(price=90_000, bar=20))
        self.assertIn("daily loss stop", self.last(d))

    def test_halt(self):
        d = Desk(":memory:", buyer(2000)); d.set_halt(True); d.tick(market())
        self.assertEqual(d.snapshot()["log"], [])

    def test_halt_while_agent_is_thinking(self):
        d = Desk(":memory:")
        def slow(closes, held):
            d.set_halt(True)
            return {"action": "BUY", "usd": 2000, "why": "test"}
        d.agent = slow; d.tick(market())
        self.assertIn("halted", self.last(d))

    def test_momentum_round_trip(self):
        d = Desk(":memory:")
        d.tick(market(bar=1)); d.tick(market(bar=2, rising=False))
        s = d.snapshot()
        self.assertEqual(s["btc"], 0)
        self.assertEqual([e["action"] for e in s["log"]], ["SELL", "BUY"])

    def test_vs_holding(self):
        d = Desk(":memory:", lambda c, h: {"action": "HOLD", "usd": 0, "why": "wait"})
        d.tick(market(price=100_000, bar=1)); d.tick(market(price=110_000, bar=2))
        self.assertAlmostEqual(d.snapshot()["vs_hold"], -0.10)


if __name__ == "__main__":
    unittest.main()
