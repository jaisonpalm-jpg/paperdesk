import unittest
import guards


class TimeStopTests(unittest.TestCase):
    def test_crypto_time_stop_is_six_hours_and_stocks_and_forex_stay_a_day(self):
        self.assertEqual(guards.HOLD, {"crypto": 6 * 3600, "stocks": 24 * 3600, "fx": 24 * 3600})


class TrendFilterTests(unittest.TestCase):
    NOW = 1_800_000_000.0

    def market(self, step=0.3, wiggle=0.4):
        import test_spike as T
        c = [100 + step * i + (wiggle if i % 2 else -wiggle) for i in range(70)]
        t = [self.NOW - 900 * (70 - i) for i in range(70)]
        return T.mkt(c, [1000.0] * 70, t)

    class Mood:
        def __init__(s, label): s.label = label
        def get(s, kind): return {"label": s.label} if s.label else None

    def test_a_choppy_or_risk_off_mood_blocks_a_long(self):
        import trendfilter
        m = self.market()
        for label in ("choppy", "risk-off"):
            self.assertIn(label, trendfilter.make(self.Mood(label), "crypto")("BTC/USD", m, self.NOW))
        self.assertEqual(trendfilter.make(self.Mood("trending"), "crypto")("BTC/USD", m, self.NOW), "")
        self.assertEqual(trendfilter.make(None, "fx")("EUR_USD", m, self.NOW), "")      # forex has no mood reading: that check is skipped

    def test_price_under_vwap_blocks(self):
        import trendfilter
        m = self.market(); m["ask"] = 50.0
        self.assertIn("under today's VWAP", trendfilter.make(None, "crypto")("BTC/USD", m, self.NOW))

    def test_a_whisker_cross_is_a_whipsaw_and_a_clear_trend_passes(self):
        import trendfilter
        f = trendfilter.make(None, "crypto")
        flat = self.market(step=0.0); flat["ask"] = 101.0
        self.assertIn("whipsaw", f("BTC/USD", flat, self.NOW))
        up = self.market(); self.assertEqual(f("BTC/USD", up, self.NOW), "")

    def test_a_desk_with_the_filter_blocks_the_buy_and_says_why(self):
        import desk
        m = self.market(); d = desk.Desk(":memory:", lambda c, h, symbol=None: {"action": "BUY", "usd": 500, "why": "t"}, "Trend rule", ["BTC/USD"])
        d.entry_filter = lambda sym, mk, now: "Trend filter: test"
        d.tick(m, now=m["time"])
        self.assertEqual(d.qty("BTC/USD"), 0); self.assertIn("Trend filter: test", d.db.execute("SELECT verdict FROM log WHERE action='BUY'").fetchone()[0])
        d2 = desk.Desk(":memory:", lambda c, h, symbol=None: {"action": "BUY", "usd": 500, "why": "t"}, "Trend rule", ["BTC/USD"])
        d2.tick(m, now=m["time"]); self.assertGreater(d2.qty("BTC/USD"), 0)


if __name__ == "__main__":
    unittest.main()


class VersionSplitTests(unittest.TestCase):
    def trip(self, pnl, t1, v=None): return {"pnl": pnl, "t1": t1, "notes": {"rule_version": v} if v else None}

    def test_results_split_by_rule_version_with_old_trades_kept_apart(self):
        import accounts
        trips = [self.trip(-5, 1), self.trip(-5, 2), self.trip(10, 3, "dip-v2"), self.trip(-2, 4, "dip-v2"), self.trip(4, 5, "dip-v2")]
        v = accounts.versions_of(trips)
        self.assertEqual([x["name"] for x in v], ["dip-v2", "before versions"])
        self.assertEqual((v[0]["trades"], v[0]["won_n"], v[0]["net"]), (3, 2, 12.0)); self.assertAlmostEqual(v[0]["pf"], 7.0)
        self.assertEqual(v[1]["net"], -10.0)
        self.assertEqual(accounts.versions_of([self.trip(1, 1)]), [])        # nothing stamped: no split to show

    def test_the_setup_milestone_counts_trades_and_checks_profit_factor(self):
        import accounts
        few = [self.trip(5, i) for i in range(10)]
        self.assertIn("10 of 25 closed trades", accounts.milestone(few))
        good = [self.trip(20, i) for i in range(20)] + [self.trip(-10, 20 + i) for i in range(5)]          # PF 8
        self.assertIn("UNLOCKED", accounts.milestone(good))
        bad = [self.trip(10, i) for i in range(10)] + [self.trip(-10, 10 + i) for i in range(15)]            # PF 0.67
        self.assertIn("not unlocked", accounts.milestone(bad))

    def test_a_card_carries_the_note_and_versions(self):
        import accounts
        c = accounts.card({"group": "g", "name": "Setup", "start": 100, "cash": 100, "trips": [self.trip(5, 1, "setup-crypto-v2")], "note": "n"})
        self.assertEqual(c["note"], "n"); self.assertEqual(c["versions"][0]["name"], "setup-crypto-v2")

    def test_a_desk_stamps_the_version_on_a_filled_buy_and_the_trip_carries_it(self):
        import desk, test_spike as T
        d = desk.Desk(":memory:", lambda c, h, symbol=None: {"action": "BUY", "usd": 500, "why": "t"}, "Setup", ["BTC/USD"]); d.rule_version = "setup-crypto-v2"
        c = [100 + i * 0.01 for i in range(70)]; t = [1_800_000_000.0 - 900 * (70 - i) for i in range(70)]
        m = T.mkt(c, [1.0] * 70, t); d.tick(m, now=m["time"])
        self.assertGreater(d.qty("BTC/USD"), 0)
        d.execute({"action": "SELL", "usd": 1e9, "why": "x"}, m["time"] + 1, "BTC/USD")
        self.assertEqual(d.trips_between(0, m["time"] + 100)[0]["notes"]["rule_version"], "setup-crypto-v2")


class BookSplitTests(unittest.TestCase):
    def test_rules_and_manual_profit_are_kept_apart(self):
        import predict
        class B:
            def bets(self, status=None, limit=None):
                return [{"status": "won", "why": "Rule: BTC edge", "payout": 12.0, "cost": 10.0}, {"status": "lost", "why": "Weather: x", "payout": 0, "cost": 5.0},
                        {"status": "won", "why": "Your bet", "payout": 30.0, "cost": 20.0}, {"status": "lost", "why": "Team estimate", "payout": 0, "cost": 4.0},
                        {"status": "won", "why": "FX: y", "payout": 9.0, "cost": 6.0}, {"status": "open", "why": "Rule: z", "payout": None, "cost": 3.0}]
        p = predict.Predict.__new__(predict.Predict); p.book = B()
        s = p.split()
        self.assertEqual(s["rules"], {"n": 3, "pnl": 0.0}); self.assertEqual(s["manual"], {"n": 2, "pnl": 6.0})
