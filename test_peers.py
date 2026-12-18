import unittest
from datetime import datetime, timezone
import catalysts

NOW = datetime(2026, 12, 17, 14, 0, tzinfo=timezone.utc).timestamp()      # Thu 9 am New York


class PeerTests(unittest.TestCase):
    def make(self, rows, key="k"):
        self.calls = []
        def get(url, body=None, headers=None):
            self.calls.append(url)
            if "calendar/earnings" in url and "symbol=" not in url: return {"earningsCalendar": rows}
            if "calendar/earnings" in url: return {"earningsCalendar": []}
            raise OSError("not faked")
        return catalysts.Catalysts(get, {"FINNHUB_API_KEY": key} if key else {}, now=lambda: NOW, log=lambda *a: None)

    def test_a_chip_leader_reporting_tonight_is_flagged_for_its_peers(self):
        c = self.make([{"symbol": "MU", "date": "2026-12-17", "hour": "amc"}, {"symbol": "ZZZZ", "date": "2026-12-17", "hour": "bmo"}])
        note = c.peer_note("NVDA")
        self.assertIn("MU (chips) reports today after the close", note); self.assertIn("NVDA", note)
        self.assertEqual(c.peer_note("MU"), "")                                     # its own report is the earnings line's job
        self.assertEqual(c.peer_note("JPM"), "")                                    # a bank hears nothing about chips
        self.assertEqual(c.peer_note("VNQ"), "")                                    # not in any group
        self.assertIn("Peer earnings: MU", c.line("NVDA"))

    def test_one_call_for_the_whole_market_cached(self):
        c = self.make([{"symbol": "JPM", "date": "2026-12-18", "hour": "bmo"}])
        self.assertIn("JPM (banks) reports tomorrow before the open", c.peer_note("BAC")); c.peer_note("GS"); c.peer_note("WFC")
        self.assertEqual(sum(1 for u in self.calls if "symbol=" not in u), 1)

    def at(self, rows, when):
        c = self.make(rows); c.now = lambda: when
        return c

    def test_a_report_after_yesterdays_close_shows_on_the_reaction_day(self):
        fri = datetime(2026, 12, 18, 14, 0, tzinfo=timezone.utc).timestamp()          # Fri 9 am, the day after MU's report
        c = self.at([{"symbol": "MU", "date": "2026-12-17", "hour": "amc"}], fri)
        self.assertIn("MU (chips) reported after the close yesterday, so today is the reaction day", c.peer_note("NVDA"))
        self.assertIn("from=2026-12-14", self.calls[0])                                # looks back far enough for a weekend
        self.assertEqual(self.at([{"symbol": "MU", "date": "2026-12-17", "hour": "bmo"}], fri).peer_note("NVDA"), "")   # yesterday morning: old news
        self.assertEqual(self.at([{"symbol": "MU", "date": "2026-12-16", "hour": "amc"}], fri).peer_note("NVDA"), "")   # two days ago

    def test_a_friday_report_after_the_close_shows_on_monday(self):
        mon = datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc).timestamp()
        self.assertIn("reported after the close on Friday", self.at([{"symbol": "MU", "date": "2026-12-18", "hour": "amc"}], mon).peer_note("AMD"))

    def test_without_a_key_nothing(self):
        self.assertEqual(self.make([{"symbol": "MU", "date": "2026-12-17"}], key=None).peer_note("NVDA"), "")


if __name__ == "__main__":
    unittest.main()
