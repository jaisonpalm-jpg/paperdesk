import tempfile, unittest
from pathlib import Path
from unittest import mock
from autopilot import Autopilot
from desk import Desk, add_market, remove_market
from test_autopilot import FakeTeam, FakeNews, market
from test_morning import missed, iso, OPEN, TUE

T1030 = TUE.replace(hour=15, minute=31).timestamp()     # 10:31 am Eastern on Tuesday
ROWS = [{"symbol": "RUN", "change": 0.20, "price": 12.0},      # up 20% yesterday from 10.00
        {"symbol": "FADE", "change": 0.20, "price": 12.0},
        {"symbol": "THIN", "change": 0.20, "price": 12.0},
        {"symbol": "LLY", "change": 0.10, "price": 880.0}]


def bars(path, vol=30000):
    """5-minute bars from 9:30 to 10:30: path(i) is the close of bar i."""
    out = []
    for i in range(13):
        c = path(i); out.append({"t": iso(OPEN + 300 * i), "o": path(max(0, i - 1)), "h": c + 0.02, "l": c - 0.02, "c": c, "v": vol})
    return out


FIVE = {"RUN": bars(lambda i: 12.0 + 0.05 * i),            # climbing from 12.00 to 12.60 all morning
        "FADE": bars(lambda i: 12.0 - 0.10 * i),           # sliding from the open
        "THIN": bars(lambda i: 12.0 + 0.05 * i, vol=500),  # climbing, but hardly any shares
        "LLY": bars(lambda i: 900.0 + i)}                  # climbing, but already watched


class ContinuationTests(unittest.TestCase):
    def make(self):
        stocks = Desk(":memory:", lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, "t", ["SPY", "LLY"])
        ap = Autopilot(Path(tempfile.mkdtemp()) / "ap.json", FakeTeam([]), {"stocks": stocks}, FakeNews(), add_market, remove_market)
        ap.movers = missed(Path(tempfile.mkdtemp()) / "m.json", ROWS, FIVE)
        return ap, stocks

    def test_measures_todays_session(self):
        ap, _ = self.make()
        r = {x["symbol"]: x for x in ap.movers.continuation(T1030)}
        self.assertEqual(r["RUN"]["open"], 12.0); self.assertAlmostEqual(r["RUN"]["last"], 12.6, 4)
        self.assertGreater(r["RUN"]["above"], 0.9); self.assertAlmostEqual(r["RUN"]["held"], 1.3, 2)     # 12.60 vs a 10.00 -> 12.00 gain
        self.assertLess(r["FADE"]["held"], 0.6); self.assertEqual(r["THIN"]["volume"], 6500)

    def test_adds_only_the_one_still_climbing_on_real_volume(self):
        ap, stocks = self.make()
        with mock.patch("desk.fetch_market", lambda sym: market(sym)):
            self.assertIsNone(ap.continuation(T1030 - 3600))      # 9:31 is too early
            self.assertEqual(ap.continuation(T1030), 1)
            self.assertIsNone(ap.continuation(T1030 + 60))        # once a day
        self.assertIn("RUN", stocks.symbols); self.assertNotIn("FADE", stocks.symbols); self.assertNotIn("THIN", stocks.symbols)
        self.assertEqual(ap.movers.load()["cont"]["2026-12-15"], ["RUN"])
        self.assertIn("still climbing", " ".join(e["text"] for e in ap.get("events", [])))

    def test_none_climbing_says_why_and_the_setting_turns_it_off(self):
        ap, stocks = self.make(); ap.movers.save({**ap.movers.load(), "days": [{**ap.movers.load()["days"][0], "rows": ROWS[1:3]}]})
        self.assertEqual(ap.continuation(T1030), 0)
        last = ap.get("events", [])[-1]["text"]; self.assertIn("none still climbing", last); self.assertIn("thin trading", last)
        ap2, _ = self.make(); ap2.set_on("continue", False); self.assertIsNone(ap2.continuation(T1030))

    def test_day_two_scores_the_1030_adds_from_1030(self):
        sess = [OPEN + 900 * i for i in range(26)]
        fifteen = {"RUN": [{"t": iso(t), "o": 12.0, "c": 12.0 if i < 4 else 12.6} for i, t in enumerate(sess)]}
        m = missed(Path(tempfile.mkdtemp()) / "m.json", ROWS[:1], fifteen=fifteen); m.mark_cont("2026-12-15", ["RUN"])
        prev = m.load()["days"][0]; m.day_two(prev, "2026-12-15", TUE.replace(hour=21, minute=30).timestamp())
        r = prev["day2"]["rows"][0]; self.assertTrue(r["cont"]); self.assertAlmostEqual(r["after60"], 0.05, 4)
        d = m.load(); d["days"][0] = prev; m.save(d)
        self.assertEqual(m.view()["day2"]["cont"], {"n": 1, "after60": 0.05})


if __name__ == "__main__":
    unittest.main()
