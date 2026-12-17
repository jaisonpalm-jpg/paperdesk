import json, tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
import movers
from autopilot import Autopilot
from desk import Desk, add_market, remove_market, pos
from test_autopilot import FakeTeam, FakeNews, market

MON = datetime(2026, 12, 14, tzinfo=timezone.utc)
TUE = datetime(2026, 12, 15, tzinfo=timezone.utc)
PRE = TUE.replace(hour=14, minute=5).timestamp()          # 9:05 am Eastern on Tuesday
OPEN = TUE.replace(hour=14, minute=30).timestamp()


def iso(t): return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def missed(path, rows, five=None, fifteen=None):
    def get(url, body=None, headers=None):
        if "timeframe=15Min" in url: return {"bars": fifteen or {}}
        if "timeframe=5Min" in url: return {"bars": five or {}}
        return {}
    m = movers.Missed(path, get, {"k": "v"}, {}, log=lambda *a: None)
    m.save({"days": [{"date": "2026-12-14", "rows": rows, "trend": 0, "spike": 0}], "last": "2026-12-14"})
    return m


ROWS = [{"symbol": "LLY", "change": 0.10, "price": 880.0}, {"symbol": "ACME", "change": 0.25, "price": 20.0}]
FIVE = {"LLY": [{"t": iso(PRE - 300 * i), "c": 875.0, "v": 9000} for i in range(10)], "ACME": [{"t": iso(PRE), "c": 22.0, "v": 300}]}


class PremarketTests(unittest.TestCase):
    def test_reads_where_yesterdays_gainers_trade_and_flags_thin_prices(self):
        m = missed(Path(tempfile.mkdtemp()) / "m.json", ROWS, FIVE)
        out = {r["symbol"]: r for r in m.premarket(PRE)}
        self.assertAlmostEqual(out["LLY"]["pm_change"], 875 / 880 - 1, places=4); self.assertFalse(out["LLY"]["thin"])
        self.assertTrue(out["ACME"]["thin"]); self.assertEqual(out["ACME"]["volume"], 300)
        self.assertEqual(m.premarket(MON.replace(hour=22).timestamp()), [])        # same evening: nothing to look ahead to


class MorningTests(unittest.TestCase):
    def make(self, reply):
        stocks = Desk(":memory:", lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, "t", ["SPY"])
        team = FakeTeam([reply]); news = FakeNews(); news.data["LLY"] = {"items": [{"title": "Lilly raises guidance"}]}
        ap = Autopilot(Path(tempfile.mkdtemp()) / "ap.json", team, {"stocks": stocks}, news, add_market, remove_market)
        ap.movers = missed(Path(tempfile.mkdtemp()) / "m.json", ROWS, FIVE); ap.context = lambda s: "SEC 8-K filings in the last 3 days: 12-14: results of operations (earnings)"
        return ap, team, stocks

    def test_picks_are_watched_with_no_buys_before_ten(self):
        ap, team, stocks = self.make(json.dumps({"picks": [{"symbol": "LLY", "why": "guidance raised"}, {"symbol": "ZZZ", "why": "not offered"}]}))
        with mock.patch("desk.fetch_market", lambda sym: market(sym)):
            self.assertIsNone(ap.morning(PRE - 3600))                   # 8:05 is too early
            self.assertEqual(ap.morning(PRE), 1)
        self.assertIn("LLY", stocks.symbols); self.assertNotIn("ZZZ", stocks.symbols)
        sent = team.asked[0][1]
        self.assertIn("pre-market 875.00 (-0.6% from yesterday's close)", sent); self.assertIn("ACME", sent); self.assertIn(", thin", sent)
        self.assertIn("Lilly raises guidance", sent); self.assertIn("results of operations", sent)
        self.assertEqual(stocks.get(pos("wait_until", "LLY"), 0), OPEN + 1800)
        self.assertEqual(ap.movers.load()["morning"]["2026-12-15"], ["LLY"])
        self.assertIsNone(ap.morning(PRE + 60))                          # once a day

    def test_choosing_none_is_recorded_and_the_setting_turns_it_off(self):
        ap, team, stocks = self.make(json.dumps({"picks": []}))
        self.assertEqual(ap.morning(PRE), 0); self.assertIn("picked none", ap.get("events", [])[-1]["text"])
        ap2, _, _ = self.make("{}"); ap2.set_on("morning", False); self.assertIsNone(ap2.morning(PRE))

    def test_weekends_do_nothing(self):
        ap, _, _ = self.make("{}"); self.assertIsNone(ap.morning(PRE - 3 * 86400))   # Saturday


class WaitTests(unittest.TestCase):
    def test_the_gate_blocks_buys_until_ten_but_never_sells(self):
        d = Desk(":memory:", symbols=["SPY", "LLY"]); m = market("LLY", t=OPEN + 600); d.markets["LLY"] = m
        d.put(pos("wait_until", "LLY"), OPEN + 1800)
        self.assertIn("opening half hour", d.risk_check("BUY", 500, OPEN + 600, "LLY"))
        self.assertEqual(d.risk_check("SELL", 500, OPEN + 600, "LLY"), "nothing to sell")
        d.markets["LLY"] = market("LLY", t=OPEN + 1900); self.assertIsNone(d.risk_check("BUY", 500, OPEN + 1900, "LLY"))


class DayTwoTests(unittest.TestCase):
    def test_next_session_record_with_picked_marks(self):
        sess = [OPEN + 900 * i for i in range(26)]
        bars = {"LLY": [{"t": iso(t), "o": 890.0 if i == 0 else 900.0, "c": 900.0 if i < 2 else 918.0} for i, t in enumerate(sess)],
                "ACME": [{"t": iso(t), "o": 19.0, "c": 19.0 if i < 2 else 18.05} for i, t in enumerate(sess)]}
        m = missed(Path(tempfile.mkdtemp()) / "m.json", ROWS, fifteen=bars); m.mark_picked("2026-12-15", ["LLY"])
        prev = m.load()["days"][0]; m.day_two(prev, "2026-12-15", TUE.replace(hour=21, minute=30).timestamp())
        r = {x["symbol"]: x for x in prev["day2"]["rows"]}
        self.assertAlmostEqual(r["LLY"]["gap"], 890 / 880 - 1, places=4); self.assertAlmostEqual(r["LLY"]["after30"], 0.02, places=4); self.assertTrue(r["LLY"]["picked"])
        self.assertAlmostEqual(r["ACME"]["after30"], -0.05, places=4); self.assertFalse(r["ACME"]["picked"])
        d = m.load(); d["days"][0] = prev; m.save(d)
        v = m.view()["day2"]
        self.assertEqual(v["n"], 2); self.assertEqual(v["up"], 0.5); self.assertEqual(v["picked"], {"n": 1, "after30": 0.02}); self.assertEqual(v["rest"]["after30"], -0.05)


if __name__ == "__main__":
    unittest.main()
