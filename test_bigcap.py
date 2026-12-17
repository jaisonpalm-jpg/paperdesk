import unittest
from datetime import datetime, timezone
import discover

DAY = datetime(2026, 12, 15, tzinfo=timezone.utc)
OPEN = DAY.replace(hour=14, minute=30).timestamp()
NOW = OPEN + 3 * 3600                      # 12:30 pm New York


def bars(path, v=20000):
    out = []
    for i in range(36):
        c = path(i); o = path(max(0, i - 1))
        out.append({"t": OPEN + 300 * i, "o": o, "h": max(o, c) + 0.05, "l": min(o, c) - 0.05, "c": c, "v": v})
    return out


ST = {"prev": 100.0, "adv": 100000, "move": 0.015}     # usually moves 1.5% a day


class BigCapTests(unittest.TestCase):
    def day(self, path, v=20000, st=ST):
        return discover.Discovery.big_day(bars(path, v), OPEN, st, NOW)

    def test_a_big_holding_day_counts(self):
        d = self.day(lambda i: 103 + i * 0.05)                         # +3% at the open, climbing to +4.75%
        self.assertEqual(d["side"], "up"); self.assertGreater(d["change"], 0.04); self.assertEqual(discover.Discovery.big_ok(d), "")

    def test_a_normal_day_or_a_fade_or_thin_volume_does_not(self):
        self.assertIn("needs 3.0%", discover.Discovery.big_ok(self.day(lambda i: 101 + i * 0.02)))               # +1.7%: under 2x its usual move
        self.assertNotEqual(discover.Discovery.big_ok(self.day(lambda i: 106 - i * 0.1)), "")                  # gapped +6%, faded all day
        self.assertIn("volume", discover.Discovery.big_ok(self.day(lambda i: 103 + i * 0.05, v=1000)))
        self.assertEqual(discover.Discovery.big_ok(None), "no bars yet")

    def test_falling_hard_counts_too(self):
        d = self.day(lambda i: 96 - i * 0.03)
        self.assertEqual((d["side"], discover.Discovery.big_ok(d)), ("down", ""))

    def test_the_bar_rises_for_a_stock_that_usually_moves_a_lot(self):
        d = self.day(lambda i: 103 + i * 0.05, st={**ST, "move": 0.03})  # a 3%-a-day stock needs 6%
        self.assertIn("needs 6.0%", discover.Discovery.big_ok(d))

    def test_googl_is_on_the_list(self):
        self.assertIn("GOOGL", discover.BIGCAPS)


if __name__ == "__main__":
    unittest.main()
