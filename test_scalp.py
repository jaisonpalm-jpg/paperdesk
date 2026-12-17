import os, tempfile, unittest
from datetime import datetime, timezone
import scalp

T0 = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc).timestamp()     # 10 am New York


def book(bid, ask, bid_usd=1e6, ask_usd=1e6):
    return {"levels": [[{"px": str(bid), "sz": str(bid_usd / bid)}], [{"px": str(ask), "sz": str(ask_usd / ask)}]]}


class ScalpTests(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "s.json")
        self.s = scalp.Scalp(self.path, log=lambda *a: None)

    def feed(self, t, price, share=0.5):
        b, a = price - 0.5, price + 0.5
        return self.s.step(t, b, a, share * 2e6, (1 - share) * 2e6)

    def warm(self, price=100000.0, secs=180, share=0.5):
        t = T0
        while t < T0 + secs: self.assertIsNone(self.feed(t, price + (5 if int(t) % 4 else -5), share if t >= T0 + secs - 30 else 0.5)); t += 2
        return t

    def test_reads_hyperliquids_book(self):
        bid, ask, bu, au = scalp.read(book(99999, 100001, 3e5, 1e5))
        self.assertEqual((bid, ask), (99999.0, 100001.0)); self.assertAlmostEqual(bu / (bu + au), 0.75, 2)
        self.assertIsNone(scalp.read({"levels": [[], []]}))

    def test_fees_three_ways(self):
        s = scalp.score("long", 100000, 100250)
        self.assertAlmostEqual(s["gross"], 2.5, 2); self.assertAlmostEqual(s["hl"], 2.5 - 0.00045 * 2002.5, 2); self.assertAlmostEqual(s["app"], 2.5 - 0.0025 * 2002.5, 2)
        self.assertLess(s["app"], 0)                                                     # a full +0.25% win still loses at the app's fee
        self.assertAlmostEqual(scalp.score("short", 100000, 99800)["gross"], 2.0, 2)

    def test_no_trade_before_three_minutes_of_history(self):
        self.assertIsNone(self.feed(T0, 100000)); self.assertIsNone(self.feed(T0 + 2, 100500, 0.9))

    def test_breakout_with_buyers_goes_long_and_takes_profit(self):
        t = self.warm()
        self.assertIsNone(self.feed(t, 100050, 0.9)); t += 2                            # a breakout without 30 seconds of buyers: no
        t = self.warm(share=0.9) + 2; self.s.hist.clear(); t = self.warm(share=0.9)
        self.assertEqual(self.feed(t, 100060, 0.9), "open"); t += 2
        self.assertEqual(self.s.d["pos"]["side"], "long"); self.assertEqual(self.s.d["pos"]["entry"], 100060.5)
        self.assertIsNone(self.feed(t, 100100)); t += 2
        self.assertEqual(self.feed(t, 100400), "close")
        x = self.s.d["trades"][-1]; self.assertEqual(x["why"], "Take profit"); self.assertGreater(x["gross"], 0)
        self.assertIsNone(self.feed(t + 2, 100500, 0.95))                                # the pause after a trade

    def test_breakdown_with_sellers_goes_short_and_stops_out(self):
        t = self.warm(share=0.1)
        self.assertEqual(self.feed(t, 99950, 0.1), "open"); self.assertEqual(self.s.d["pos"]["side"], "short")
        self.assertEqual(self.feed(t + 2, 100120), "close"); self.assertEqual(self.s.d["trades"][-1]["why"], "Stop-loss")

    def test_time_stop(self):
        t = self.warm(share=0.9); self.assertEqual(self.feed(t, 100060, 0.9), "open")
        self.assertIsNone(self.feed(t + 200, 100070)); self.assertEqual(self.feed(t + 301, 100070), "close")
        self.assertEqual(self.s.d["trades"][-1]["why"], "Time stop")

    def test_daily_loss_limit_and_off_switch_and_restart(self):
        t = self.warm(share=0.9); self.assertEqual(self.feed(t, 100060, 0.9), "open")
        self.s.d["day_app"] = -150; self.feed(t + 2, 99800)                              # stop out; already past the day's loss limit
        self.assertIsNone(self.feed(t + 200, 100500, 0.95))
        s2 = scalp.Scalp(self.path, log=lambda *a: None); self.assertEqual(len(s2.d["trades"]), 1)
        s2.set_on(False); self.assertFalse(scalp.Scalp(self.path).d["on"])

    def test_wide_spread_blocks_entry(self):
        t = self.warm(); self.assertIsNone(self.s.step(t, 100000, 100100, 1.8e6, 2e5))

    def test_view_and_journal_shape(self):
        t = self.warm(share=0.9); self.feed(t, 100060, 0.9); self.feed(t + 2, 100400)
        v = self.s.view(); self.assertEqual(v["totals"]["trades"], 1); self.assertIn("app", v["totals"])
        trips = self.s.trips_between(T0, t + 10); self.assertEqual(trips[0]["symbol"], "BTC/USD"); self.assertEqual(trips[0]["exit"], "Take profit")

    def test_poll_survives_a_failed_read(self):
        s = scalp.Scalp(self.path, get_json=lambda *a: (_ for _ in ()).throw(OSError("down")), log=lambda *a: None)
        self.assertIsNone(s.poll(T0)); self.assertEqual(s.fails, 1)


if __name__ == "__main__":
    unittest.main()
