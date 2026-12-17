import unittest, urllib.error
import catalysts

T = 1_800_000_000.0


class Fake:
    def __init__(self, grades_status=200): self.urls, self.grades_status = [], grades_status
    def __call__(self, url, body=None, headers=None):
        self.urls.append(url)
        if "company_tickers" in url: return {}
        if "calendar/earnings" in url: return {"earningsCalendar": []}
        if "/stock/recommendation" in url:
            return [{"period": "2027-01-01", "strongBuy": 12, "buy": 30, "hold": 8, "sell": 1, "strongSell": 0},
                    {"period": "2026-12-01", "strongBuy": 11, "buy": 29, "hold": 9, "sell": 1, "strongSell": 0}]
        if "/stock/upgrade-downgrade" in url:
            if self.grades_status == 403: raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
            return [{"symbol": "NVDA", "company": "Morgan Stanley", "fromGrade": "Equal-Weight", "toGrade": "Overweight", "action": "up", "gradeTime": T - 86400}]
        raise AssertionError(url)


class AnalystTests(unittest.TestCase):
    def test_counts_and_this_weeks_changes(self):
        c = catalysts.Catalysts(Fake(), {"FINNHUB_API_KEY": "k"}, now=lambda: T, log=lambda *a: None)
        note = c.analyst_note("NVDA")
        self.assertIn("Analysts (2027-01): 42 buy (12 strong), 8 hold, 1 sell; the month before 40 buy, 9 hold, 1 sell", note)
        self.assertIn("Morgan Stanley upgraded from Equal-Weight to Overweight", note)
        self.assertIn("Analysts", c.line("NVDA"))

    def test_a_paid_only_feature_is_dropped_once(self):
        f = Fake(403); logs = []
        c = catalysts.Catalysts(f, {"FINNHUB_API_KEY": "k"}, now=lambda: T, log=logs.append)
        self.assertIn("42 buy", c.analyst_note("NVDA")); self.assertTrue(c.grades_off)
        c.cache.clear(); c.analyst_note("NVDA")
        self.assertEqual(sum("upgrade-downgrade" in u for u in f.urls), 1); self.assertEqual(len(logs), 1)

    def test_nothing_without_a_key(self):
        self.assertEqual(catalysts.Catalysts(Fake(), {}, now=lambda: T).analyst_note("NVDA"), "")


if __name__ == "__main__":
    unittest.main()
