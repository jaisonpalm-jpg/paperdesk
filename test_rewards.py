import unittest
import agents, decisions
from test_agents import team, REPLIES, CLOSES
from test_decisions import lead

T0 = 1_800_000_000.0


def buys(good, bad, flat=0, conf=70):
    return [(conf, "good")] * good + [(conf, "bad")] * bad + [(conf, "flat")] * flat


HOLDS = {"missed": 3, "dodged": 2, "flat": 5}


class TrustTests(unittest.TestCase):
    def test_too_few_scored_buys_stays_new(self):
        t = decisions.trust(buys(10, 0), HOLDS); self.assertEqual((t["level"], t["mult"], t["boost"]), ("new", 1.0, False))

    def test_a_winning_record_earns_bigger_sizes_and_a_losing_one_halves_them(self):
        self.assertEqual(decisions.trust(buys(10, 6), HOLDS)["level"], "earned")
        self.assertEqual(decisions.trust(buys(5, 11), HOLDS)["level"], "cold")
        self.assertEqual(decisions.trust(buys(8, 8), HOLDS)["level"], "new")              # 50%: neither earned nor lost

    def test_flat_buys_count_for_neither_side(self):
        self.assertEqual(decisions.trust(buys(9, 6, flat=20), HOLDS)["level"], "earned")

    def test_proven_needs_a_long_record_and_high_confidence_calls_that_work(self):
        self.assertEqual(decisions.trust(buys(15, 5) + buys(8, 2, conf=85), HOLDS)["level"], "proven")
        self.assertEqual(decisions.trust(buys(20, 5) + buys(4, 6, conf=85), HOLDS)["level"], "earned")   # its 80+ calls are not working
        self.assertEqual(decisions.trust(buys(19, 6), HOLDS)["level"], "earned")                       # no 80+ calls at all

    def test_missed_moves_are_reported(self):
        t = decisions.trust(buys(10, 6), HOLDS); self.assertAlmostEqual(t["missed_rate"], 0.3)
        r = decisions.report(t); self.assertIn("Holds before a move you could have caught: 30% of 10", r); self.assertIn("Trust: earned", r)

    def test_confidence_is_read_back_from_both_reason_styles(self):
        self.assertEqual(decisions.confidence("Breakout (confidence 72)"), 72)
        self.assertEqual(decisions.confidence("Breakout (confidence 91, trust proven x3.75)"), 91)
        self.assertIsNone(decisions.confidence("No number"))


class SizingTests(unittest.TestCase):
    def go(self, conf, tr):
        t, log = team(replies=lead(f'{{"action":"BUY","confidence":{conf},"usd":1,"why":"Setup."}}')); t.trust = lambda s: tr
        return t.decide(CLOSES, 0), log

    def test_new_trust_leaves_sizes_alone(self):
        p, _ = self.go(80, decisions.trust(buys(3, 0), HOLDS)); self.assertAlmostEqual(p["usd"], 625.0); self.assertNotIn("trust", p["why"])

    def test_earned_trust_multiplies_and_very_high_confidence_boosts(self):
        tr = decisions.trust(buys(10, 6), HOLDS)
        p, _ = self.go(80, tr); self.assertAlmostEqual(p["usd"], 937.5); self.assertIn("trust earned x1.5", p["why"])
        p, _ = self.go(90, tr); self.assertAlmostEqual(p["usd"], (250 + 30 / 40 * 750) * 2.25, places=1)

    def test_proven_sizes_stop_at_the_order_cap_and_cold_trust_halves(self):
        p, _ = self.go(100, decisions.trust(buys(15, 5) + buys(8, 2, conf=85), HOLDS)); self.assertEqual(p["usd"], 3750.0)
        p, _ = self.go(60, decisions.trust(buys(5, 11), HOLDS)); self.assertEqual(p["usd"], 125.0)
        tr = dict(decisions.trust(buys(15, 5) + buys(8, 2, conf=85), HOLDS), mult=5.0)
        p, _ = self.go(100, tr); self.assertEqual(p["usd"], agents.SIZE_CAP)

    def test_the_lead_reads_its_report_card_and_a_broken_trust_source_changes_nothing(self):
        p, log = self.go(70, decisions.trust(buys(10, 6), HOLDS))
        prompt = [x for x in log if "Desk Lead" in x[1]][0][2]; self.assertIn("Your record on this desk", prompt)
        t, _ = team(replies=lead('{"action":"BUY","confidence":80,"usd":1,"why":"x"}')); t.trust = lambda s: 1 / 0
        self.assertAlmostEqual(t.decide(CLOSES, 0)["usd"], 625.0)

    def test_the_lead_is_told_how_it_is_scored(self):
        self.assertIn("holding through a move you could have caught counts against you", agents.BY_ID["lead"]["prompt"])


class CardTests(unittest.TestCase):
    def test_the_desk_card_carries_trust_from_scored_buys(self):
        rows = []
        for k in range(20):                                   # 20 buys, each followed by a 1% rise: all hits
            base = T0 + k * 6 * 3600
            rows += [(base + i * 900, "BUY" if i == 0 else "HOLD", 100.0 if i < 2 else 101.0, "Setup (confidence 82)" if i == 0 else "wait", "BTC/USD") for i in range(20)]
        c = decisions.score(rows, T0 + 200 * 3600, days=30)
        self.assertEqual(c["trust"]["good"], 20); self.assertEqual(c["trust"]["level"], "earned"); self.assertEqual(c["trust"]["high_n"], 20)


if __name__ == "__main__":
    unittest.main()
