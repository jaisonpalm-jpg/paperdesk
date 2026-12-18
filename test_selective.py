import unittest
import kalshi, tsa, tuning, weather
from test_markets import NOW, wm
from test_tsa import history, mkt as tsa_mkt
from datetime import date

E2 = {"date": "2026-12-14", "dist": {40: .2, 41: .5, 42: .3}, "parts": [{40: .2, 41: .5, 42: .3}, {40: .25, 41: .45, 42: .3}]}


def m(lo_label, ticker, bid, ask): return kalshi.parse(wm(lo_label, ticker, NOW + 40000, bid, ask), "KXHIGHNY", NOW)


class BlendTests(unittest.TestCase):
    def test_the_blend_shrinks_the_edge_so_only_big_gaps_still_bet(self):
        small = m("41° to 42°", "KXHIGHNY-26DEC14-B41", .50, .52)      # the range covers 41 and 42: rule 80%, market 51%: a big gap survives
        self.assertIsNotNone(weather.decide(small, E2, 0.035))
        close = m("41° to 42°", "KXHIGHNY-26DEC14-B41", .58, .62)      # rule 80%, market 60%: bets without the blend, not with it
        self.assertIsNotNone(weather.decide(close, E2, 0.035, {"blend": 0})); self.assertIsNone(weather.decide(close, E2, 0.035))

    def test_the_blended_chance_is_what_the_bet_records(self):
        mk = m("41° to 42°", "KXHIGHNY-26DEC14-B41", .50, .52)
        side, fair, edge = weather.decide(mk, E2, 0.035)
        self.assertEqual(side, "YES"); self.assertAlmostEqual(fair, 0.5 * 0.8 + 0.5 * 0.51, places=2)


class AgreeTests(unittest.TestCase):
    def test_both_sources_must_show_the_edge_on_the_same_side(self):
        mk = m("41° to 42°", "KXHIGHNY-26DEC14-B41", .50, .52)
        split = dict(E2, parts=[{40: .2, 41: .5, 42: .3}, {40: .6, 41: .3, 42: .1}])      # the runs think 41-42 is unlikely
        self.assertIsNotNone(weather.decide(mk, E2, 0.035)); self.assertIsNone(weather.decide(mk, split, 0.035))

    def test_without_the_runs_it_waits_unless_the_check_is_turned_off(self):
        mk = m("41° to 42°", "KXHIGHNY-26DEC14-B41", .50, .52); one = dict(E2, parts=None)
        self.assertIsNone(weather.decide(mk, one, 0.035)); self.assertIsNotNone(weather.decide(mk, one, 0.035, {"agree": 0}))

    def test_both_are_tunable_inside_limits(self):
        self.assertEqual(tuning.merged("weather", {})["blend"], 0.5); self.assertEqual(tuning.merged("weather", {})["agree"], 1.0)
        self.assertEqual(tuning.valid_changes("weather", {"blend": 0.95}), {}); self.assertEqual(tuning.valid_changes("weather", {"blend": 0.6}), {"blend": 0.6})


class TsaBlendTests(unittest.TestCase):
    def test_tsa_now_leans_on_the_market_too(self):
        counts = history(date(2026, 10, 15))
        self.assertEqual(tsa.decide(tsa_mkt(2.15, .60, .64), counts, 0.035)[0], "YES")                 # far below the likely average: still a bet
        near = tsa_mkt(2.40, .50, .54)                                                                    # rule 64%, market 52%
        self.assertEqual(tsa.decide(near, counts, 0.035, {"blend": 0})[0], "YES"); self.assertIsNone(tsa.decide(near, counts, 0.035))


class BucketTests(unittest.TestCase):
    def test_the_reviewer_sees_results_by_hour(self):
        rows = [{"won": i % 2 == 0, "pnl": 1.0, "cost": 25.0, "fair": .6, "edge": .1, "left": 600, "price": .5, "hour": h} for i, h in enumerate([3, 9, 11, 15, 20])]
        txt = tuning.stats(rows); self.assertIn("By hour it bet (New York time)", txt); self.assertIn("10:00 to 14:00: 1 bets", txt)


if __name__ == "__main__":
    unittest.main()


class ScoreboardBucketTests(unittest.TestCase):
    def test_rules_with_detailed_bets_get_buckets_on_the_scoreboard(self):
        import os, tempfile
        from predict import Book, Predict
        b = Book(os.path.join(tempfile.mkdtemp(), "p.db")); p = Predict(b, lambda *a, **k: {}, None, now=lambda: NOW, log=lambda *a, **k: None)
        with b.lock:
            for i in range(6):
                b.db.execute("INSERT INTO bets (id, market, question, side, shares, cost, entry, opened, end, status, why, url, closed, payout) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (i + 1, "K:X", "q", "YES", 50, 25, .5, NOW - 3600, NOW - 60, "won" if i % 2 else "lost", "Rule: x", "", NOW - 60, 50 if i % 2 else 0))
            b.db.commit()
        for i in range(6): p.detail(i + 1, "YES", .6, .12, 400)
        q = p.quick_score(NOW); self.assertIn("Crypto rule", q["buckets"]); self.assertNotIn("Temperature rule", q["buckets"])
        said = q["buckets"]["Crypto rule"][0]; self.assertEqual(said["title"], "Its own chance of winning (said vs won)")
        self.assertEqual((said["rows"][0]["n"], said["rows"][0]["said"], said["rows"][0]["won"]), (6, 0.6, 0.5))   # it said 60%, won half
        edge = q["buckets"]["Crypto rule"][1]; self.assertEqual(edge["title"], "Edge when it bet"); self.assertEqual(edge["rows"][0]["n"], 6)
