import tempfile, unittest
from pathlib import Path
import weather, wxcard
from test_weather import NOW, api
from test_visualcrossing import with_vc


def card_with(errors, city="NYC"):
    """errors: {source: forecast minus actual, the same every day} over 12 settled days."""
    c = wxcard.Card(Path(tempfile.mkdtemp()) / "c.json")
    for i in range(12):
        day = f"2026-12-{i + 1:02d}"
        c.observe(city, day, 50)
        c.forecast(city, day, {s: 50 + e for s, e in errors.items()}, 10)
    return c


class CardTests(unittest.TestCase):
    def test_records_first_forecast_after_nine_and_the_highest_reading(self):
        c = wxcard.Card(Path(tempfile.mkdtemp()) / "c.json")
        c.forecast("NYC", "2026-12-01", {"nws": 40}, 8)                         # before 9 am: not kept
        c.forecast("NYC", "2026-12-01", {"nws": 44, "vc": 45}, 9); c.forecast("NYC", "2026-12-01", {"nws": 47}, 14)
        c.observe("NYC", "2026-12-01", 42.4); c.observe("NYC", "2026-12-01", 41)
        self.assertEqual(c.stats("NYC", "nws", "2026-12-02"), {"n": 1, "bias": 2.0, "mae": 2.0})
        self.assertIsNone(c.stats("NYC", "nws", "2026-12-01"))                  # today does not count yet
        self.assertIsNone(c.ready("NYC", "nws", "2026-12-02"))                  # 1 day is not a record
        again = wxcard.Card(c.path); self.assertEqual(again.stats("NYC", "vc", "2026-12-02")["bias"], 3.0)

    def test_table_labels(self):
        c = card_with({"nws": 0.5, "vc": 3.0})
        row = c.table([("NYC", "NYC", "2026-12-13")])[0]["sources"]
        self.assertEqual(row["nws"]["use"], "weighted"); self.assertEqual(row["vc"]["use"], "dropped")


class ForecastWithCardTests(unittest.TestCase):
    def city(self, card, vc=44.0):
        w = weather.NYTemp(with_vc(api({14: 43, 15: 44, 16: 42}, [(9, 38), (13, 42)]), vc)); w.card = card; w.refresh_vc(NOW)
        return w

    def test_a_measured_lean_is_corrected(self):
        e = self.city(card_with({"nws": 2.0, "vc": 2.0})).expected(NOW)         # both have run 2 degrees warm in this city
        mean = sum(k * p for k, p in e["dist"].items())
        self.assertLess(mean, 43.0)

    def test_the_clearly_worse_source_is_dropped_and_the_better_weighted(self):
        e = self.city(card_with({"nws": 0.6, "vc": 4.0}), vc=45.0).expected(NOW)
        self.assertEqual(list(e["used"]), ["nws"]); self.assertIsNone(e["parts"])   # only one source left: the rule will not bet
        e2 = self.city(card_with({"nws": 1.0, "vc": 1.4})).expected(NOW)
        self.assertGreater(e2["used"]["nws"], e2["used"]["vc"]); self.assertEqual(len(e2["parts"]), 2)

    def test_without_a_record_the_old_weights_hold(self):
        e = self.city(None).expected(NOW)
        self.assertEqual(e["used"], {"nws": 0.67, "vc": 0.33})

    def test_it_feeds_the_card(self):
        c = wxcard.Card(Path(tempfile.mkdtemp()) / "c.json"); self.city(c).expected(NOW)
        self.assertEqual(c.d["pred"]["NYC"]["2026-12-13"], {"nws": 44.0, "vc": 44.0}); self.assertEqual(c.d["act"]["NYC"]["2026-12-13"], 42)


if __name__ == "__main__":
    unittest.main()
