import unittest
import copytrade, hlprices
from desk import Desk
from test_copytrade import FakeWatch, fill, T0
from test_hlcopy import FakeHL


class Flat(FakeHL):
    """Hourly candles that fall: the trend is down."""
    def __init__(self, shape, hi=1.2): super().__init__(); self.shape, self.hi = shape, hi

    def __call__(self, url, body, headers):
        if body.get("type") == "candleSnapshot":
            hr, p = int(body["req"]["endTime"] / 1000 // 3600), self.px.get(body["req"]["coin"], 100.0)
            f = self.shape
            return [{"t": (hr - 29 + i) * 3600 * 1000, "o": p, "h": p * self.hi, "l": p * 0.8, "c": p * f(i), "v": "10"} for i in range(30)]
        return super().__call__(url, body, headers)


def rig(shape=None, hi=1.2):
    hl = Flat(shape, hi) if shape else FakeHL()
    longs = Desk(":memory:", copytrade.agent, "Copy longs", ["BTC/USD"]); shorts = Desk(":memory:", copytrade.agent, "Copy shorts", ["BTC/USD"])
    for d in (longs, shorts): copytrade.fund(d)
    w = FakeWatch(); c = copytrade.Copier(w, longs, shorts); c.prices = hlprices.Mids(hl, now=lambda: T0)
    longs.rule_version = copytrade.RULE_VERSION
    w.rows = [fill(T0 - 900, "Open Long")]; c.step(T0)
    return c, w, longs


class CopyV2Tests(unittest.TestCase):
    def test_a_trade_seen_after_three_minutes_is_skipped(self):
        c, w, longs = rig()
        w.rows.append(fill(T0 - 200, "Open Long", px=100000.0)); self.assertEqual(c.step(T0), 0)
        self.assertIn("minutes late", c.view()["last"][0]["text"])
        w.rows.append(fill(T0 - 100, "Open Long", px=100000.0)); self.assertEqual(c.step(T0), 1)

    def test_the_chase_limit_is_a_tenth_of_a_percent(self):
        c, w, longs = rig()
        w.rows.append(fill(T0 + 10, "Open Long", px=99_800.0)); self.assertEqual(c.step(T0 + 30), 0)   # price 0.2% past their fill
        self.assertIn("above their fill", c.view()["last"][0]["text"])

    def test_a_falling_hourly_trend_is_not_copied(self):
        c, w, longs = rig(lambda i: 1.1 - 0.1 * i / 29)
        w.rows.append(fill(T0 + 10, "Open Long", px=100000.0)); self.assertEqual(c.step(T0 + 30), 0)
        self.assertIn("1-hour trend is not up", c.view()["last"][0]["text"])

    def test_a_price_under_todays_vwap_is_not_copied(self):
        c, w, longs = rig(lambda i: 0.8 + 0.2 * i / 29, hi=2.5)   # the hourly trend is up, but the day's highs put VWAP above the price
        w.rows.append(fill(T0 + 10, "Open Long", px=100000.0)); self.assertEqual(c.step(T0 + 30), 0)
        self.assertEqual(longs.qty("BTC/USD"), 0)

    def test_a_confirmed_copy_is_stamped_with_the_rule_version(self):
        c, w, longs = rig()
        w.rows.append(fill(T0 + 10, "Open Long", px=100000.0)); self.assertEqual(c.step(T0 + 30), 1)
        trips_row = longs.db.execute("SELECT notes FROM log WHERE action='BUY' AND verdict='Filled on paper'").fetchone()[0]
        self.assertIn("copylong-v2", trips_row)

    def test_thirty_bad_copies_pause_new_ones(self):
        c, w, longs = rig()
        bad = [{"pnl": -10.0 if i % 5 else 1.0, "t1": T0 - 1000 + i} for i in range(30)]    # 6 of 30 win: 20%, net negative
        longs.trips_between = lambda a, b: bad
        w.rows.append(fill(T0 + 10, "Open Long", px=100000.0)); self.assertEqual(c.step(T0 + 30), 0)
        self.assertIn("auto-paused", c.view()["last"][0]["text"])
        ok, _ = copytrade.paused(longs, T0); self.assertTrue(ok)
        longs.trips_between = lambda a, b: bad[:29]
        self.assertFalse(copytrade.paused(longs, T0)[0])
        longs.trips_between = lambda a, b: [{"pnl": 5.0, "t1": 1}] * 30
        self.assertFalse(copytrade.paused(longs, T0)[0])


if __name__ == "__main__":
    unittest.main()
