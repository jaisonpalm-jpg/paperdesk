import unittest

import accounts
import guards
from desk import Desk


def hold(c, h, symbol=None): return {"action": "HOLD", "usd": 0, "why": "-"}


class CardTests(unittest.TestCase):
    def acct(self, **kw):
        a = {"group": "AI team", "name": "AI team · crypto", "what": "Team.", "status": "Live", "start": 100_000, "cash": 99_000,
             "open": 1, "open_value": 1_500, "trips": [{"pnl": 30, "t1": 2}, {"pnl": -10, "t1": 3}, {"pnl": -5, "t1": 1}], "rules": ["Entry: team"]}
        a.update(kw); return a

    def test_balance_won_lost_and_unrealized(self):
        c = accounts.card(self.acct())
        self.assertEqual((c["equity"], c["change"], c["won"], c["lost"], c["net"]), (100_500, 500, 30, -15, 15))
        self.assertEqual((c["won_n"], c["lost_n"], c["unrealized"], c["last"], c["rules"]), (1, 2, 485, 3, ["Entry: team"]))
        self.assertAlmostEqual(c["win_rate"], 1 / 3); self.assertEqual((c["best"], c["worst"], c["avg_loss"]), (30, -10, -7.5))

    def test_no_trades(self):
        c = accounts.card(self.acct(trips=[], cash=100_000, open=0, open_value=0))
        self.assertEqual((c["trades"], c["win_rate"], c["best"], c["change"], c["last"]), (0, None, None, 0, None))

    def test_totals_and_a_broken_account(self):
        logs = []
        def broken(): raise OSError("gone")
        o = accounts.build([self.acct(), lambda: self.acct(name="Trend rule", cash=101_000, open_value=0, trips=[]), broken], log=logs.append)
        self.assertEqual((o["total"]["accounts"], o["total"]["equity"], o["total"]["ahead"], o["total"]["won"]), (2, 201_500, 2, 30))
        self.assertTrue(logs)

    def test_parts_by_rule(self):
        p = accounts.parts_of([{"pnl": 5, "why": "Rule: x"}, {"pnl": -2, "why": "Rule: y"}, {"pnl": 3, "why": "Weather: z"}], lambda t: t["why"].split(":")[0])
        self.assertEqual(p[0], {"name": "Rule", "trades": 2, "won_n": 1, "net": 3})


class RulesTests(unittest.TestCase):
    def test_rules_follow_the_live_settings_and_guards(self):
        d = Desk(":memory:", hold, "Agent team", ["BTC/USD"])
        plain = " | ".join(d.rules_list())
        self.assertIn("Stop-loss: sells a position 1.5% down", plain); self.assertNotIn("Time stop", plain); self.assertNotIn("Correlation", plain)
        d.put("stop_mode", "atr"); d.time_stop, d.guard_links, d.guard_kind = 12 * 3600, True, "crypto"
        d.regime = guards.Regime(lambda s, n: [])
        r = " | ".join(d.rules_list())
        for bit in ("Volatility stop", "Time stop: sells after 12 hours", "Market mood (Bitcoin", "Correlation cap", "Daily loss stop"): self.assertIn(bit, r)


if __name__ == "__main__":
    unittest.main()


class BucketTests(unittest.TestCase):
    def test_totals_are_split_by_live_testing_and_comparison(self):
        a = lambda name, status, cash: {"group": "g", "name": name, "status": status, "start": 100, "cash": cash, "open": 0, "open_value": 0,
                                        "trips": [{"pnl": cash - 100, "t1": 1}]}
        o = accounts.build([a("Team", "Live", 110), a("Book", "Live", 95), a("Twin", "Testing", 120), a("Scalp", "Ended", 90), a("Trend", "Comparison", 105)])
        b = {x["key"]: x for x in o["buckets"]}
        self.assertEqual([x["key"] for x in o["buckets"]], ["live", "testing", "comparison"])
        self.assertEqual((b["live"]["accounts"], b["live"]["change"], b["live"]["won"], b["live"]["lost"]), (2, 5, 10, -5))
        self.assertEqual((b["testing"]["accounts"], b["testing"]["change"]), (2, 10))      # paused and ended tests count as testing
        self.assertEqual(b["comparison"]["equity"], 105)

    def test_an_empty_bucket_is_left_out(self):
        o = accounts.build([{"group": "g", "name": "Team", "status": "Live", "start": 100, "cash": 100, "open": 0, "open_value": 0, "trips": []}])
        self.assertEqual([x["key"] for x in o["buckets"]], ["live"])
