import unittest
from datetime import date, datetime, timezone
import tsa
from test_markets import RigBase, NOW
from test_tsa import history, WEEKDAY_SHAPE


class FakeTsa:
    def __init__(self, counts, cal): self.counts, self.cal, self.error = counts, cal, ""
    def latest(self): d = max(self.counts); return {"date": d.isoformat(), "count": self.counts[d]}


def cal(min_known):
    rows = {str(k): {"n": 40, "bias": 0.0, "rms": 0.01} for k in range(1, 7)}
    return {"method": "holiday", "by_known": rows, "holiday_ok": {str(k): True for k in range(1, 7)}, "min_known": min_known, "weeks": 100, "holiday_rows": rows, "compare": {}}


class TsaStatusTests(RigBase, unittest.TestCase):
    def market(self, strike, bid, ask):
        return {"id": f"K:KXTSAW-26OCT18-A{strike:.2f}", "group": "weekly", "strike": strike, "bid": bid, "ask": ask, "yes": (bid + ask) / 2,
                "expires": None, "end": NOW + 86400, "closed": False, "accepting": True, "active": True, "question": "TSA?", "src": "kalshi", "kind": "weekly TSA", "url": "https://kalshi.com"}

    def run_step(self, known_until, min_known, markets):
        self.p.tsa = FakeTsa(history(known_until), cal(min_known))
        with self.p.lock: self.p.qfeed = markets
        self.p.qat["weekly"] = NOW
        self.p.tsa_step(NOW)
        return self.p.tsa_status()["note"]

    def test_reports_waiting_for_days(self):
        n = self.run_step(date(2026, 10, 13), 3, [self.market(2.15, .60, .64)])
        self.assertEqual(n["state"], "checked"); self.assertEqual(n["reasons"], {"days": 1}); self.assertEqual((n["known"], n["need"]), (2, 3))
        self.assertTrue(n["next"])

    def test_reports_the_best_edge_when_none_is_enough(self):
        n = self.run_step(date(2026, 10, 14), 3, [self.market(round(sum(WEEKDAY_SHAPE) / 7 * 1.03, 2), .48, .52), self.market(round(sum(WEEKDAY_SHAPE) / 7 * 1.03, 2) + 0.01, .40, .44)])
        self.assertEqual(n["reasons"].get("edge"), 2); self.assertLess(n["best"], n["need_edge"])

    def test_reports_off_and_no_markets(self):
        self.assertEqual(self.run_step(date(2026, 10, 14), 3, [])["state"], "nomarkets")
        self.p.act({"a": "tsa_on", "on": False})
        self.assertEqual(self.run_step(date(2026, 10, 14), 3, [self.market(2.15, .60, .64)])["state"], "off")


if __name__ == "__main__":
    unittest.main()
