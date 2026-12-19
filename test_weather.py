import os, tempfile, unittest
from datetime import datetime, timezone

import kalshi, weather
from predict import Book, Predict

# 13 December 2026, 14:00 New York time (19:00 UTC)
NOW = datetime(2026, 12, 13, 19, 0, tzinfo=timezone.utc).timestamp()
iso = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def api(forecast, seen):
    """A fake get_json for api.weather.gov. forecast: {local hour: F} for today; seen: [(local hour, F)] observations."""
    def get(url, body=None, headers=None):
        assert headers and "User-Agent" in headers
        if "/points/" in url: return {"properties": {"forecastHourly": "https://api.weather.gov/gridpoints/OKX/33,37/forecast/hourly"}}
        if "forecast/hourly" in url:
            return {"properties": {"periods": [{"startTime": iso(NOW + 3600 * (h - 14)).replace("Z", "+00:00"), "temperature": f, "temperatureUnit": "F"} for h, f in forecast.items()]}}
        if "observations" in url:
            return {"features": [{"properties": {"timestamp": iso(NOW + 3600 * (h - 14)), "temperature": {"value": (f - 32) * 5 / 9}}} for h, f in seen]}
        raise AssertionError(url)
    return get


class MathTests(unittest.TestCase):
    def test_new_york_clock_follows_us_daylight_time(self):
        self.assertEqual(weather.local(NOW).hour, 14); self.assertFalse(weather.is_dst(NOW))
        summer = datetime(2026, 7, 1, 16, tzinfo=timezone.utc).timestamp(); self.assertTrue(weather.is_dst(summer)); self.assertEqual(weather.local(summer).hour, 12)
        self.assertFalse(weather.is_dst(datetime(2026, 3, 8, 6, tzinfo=timezone.utc).timestamp())); self.assertTrue(weather.is_dst(datetime(2026, 3, 8, 8, tzinfo=timezone.utc).timestamp()))

    def test_distribution_adds_to_one_and_never_goes_below_what_was_recorded(self):
        d = weather.distribution(44.0, 1.6, 43); self.assertAlmostEqual(sum(d.values()), 1.0, 6); self.assertEqual(min(d), 43)
        self.assertAlmostEqual(weather.bucket_prob(d, 40, 50), 1.0, 3); self.assertAlmostEqual(weather.bucket_prob(d, None, 42), 0.0, 6)
        self.assertGreater(weather.bucket_prob(d, 44, 45), weather.bucket_prob(d, 46, 47))


class ForecastTests(unittest.TestCase):
    def test_expected_high_uses_the_rest_of_today_and_what_has_been_recorded(self):
        w = weather.NYTemp(api({14: 43, 15: 44, 16: 42, 17: 40}, [(9, 38), (12, 41), (13, 42)]))
        e = w.expected(NOW); self.assertEqual((e["date"], e["mu"], round(e["seen"])), ("2026-12-13", 44.0, 42)); self.assertEqual(e["sigma"], 1.6)
        self.assertEqual(min(e["dist"]), 42)                                   # cannot end below what was already seen

    def test_a_peak_that_already_happened_pins_the_answer(self):
        w = weather.NYTemp(api({14: 41}, [(10, 40), (13, 47)]))
        e = w.expected(NOW); self.assertEqual(e["mu"], 41.0); self.assertGreater(weather.bucket_prob(e["dist"], 47, 47), 0.95)

    def test_failures_are_reported_not_raised(self):
        def boom(*a, **k): raise OSError("down")
        w = weather.NYTemp(boom); self.assertIsNone(w.expected(NOW)); self.assertIn("OSError", w.error)
        self.assertIsNone(weather.NYTemp(api({}, [])).expected(NOW))


def wm(label, ticker, end, bid, ask, **kw):
    d = {"ticker": ticker, "status": "active", "close_time": iso(end), "yes_sub_title": label, "yes_bid_dollars": str(bid), "yes_ask_dollars": str(ask), "volume_24h_fp": "5000", "open_interest_fp": "900"}
    d.update(kw); return d


class MarketTests(unittest.TestCase):
    def test_wording_becomes_a_range(self):
        for label, want in (("46° to 47°", (46, 47)), ("48° or above", (48, None)), ("44° or below", (None, 44)), ("-3° to -2°", (-3, -2))):
            m = kalshi.parse(wm(label, "KXHIGHNY-26DEC13-B1", NOW + 40000, 0.2, 0.25), "KXHIGHNY", NOW); self.assertEqual(m["range"][:2], want, label)
        self.assertEqual(m["range"][2], "2026-12-13"); self.assertIsNone(m["strike"])
        for bad in ("someday", "", None): self.assertIsNone(kalshi.parse(wm(bad, "KXHIGHNY-26DEC13-B1", NOW + 40000, 0.2, 0.25), "KXHIGHNY", NOW))
        self.assertIsNone(kalshi.parse(wm("46° to 47°", "KXHIGHNY-BAD", NOW + 40000, 0.2, 0.25), "KXHIGHNY", NOW))

    def test_all_of_a_days_buckets_are_listed_in_order(self):
        rows = [wm("48° or above", "KXHIGHNY-26DEC13-T47", NOW + 40000, .1, .15), wm("44° to 45°", "KXHIGHNY-26DEC13-B44", NOW + 40000, .3, .35), wm("42° or below", "KXHIGHNY-26DEC13-T43", NOW + 40000, .1, .15)]
        got = kalshi.fetch_quick(lambda url: {"markets": rows if "KXHIGHNY" in url else []}, NOW)
        self.assertEqual([m["range"][:2] for m in got], [(None, 42), (44, 45), (48, None)])


class WeatherBettorTests(unittest.TestCase):
    def setUp(self):
        self.t = [NOW]
        self.rows = [wm("42° or below", "KXHIGHNY-26DEC13-T43", NOW + 40000, .02, .06 + .0), wm("43° to 44°", "KXHIGHNY-26DEC13-B43", NOW + 40000, .20, .24),
                     wm("45° to 46°", "KXHIGHNY-26DEC13-B45", NOW + 40000, .15, .19), wm("47° or above", "KXHIGHNY-26DEC13-T46", NOW + 40000, .04, .08),
                     wm("44° to 45°", "KXHIGHNY-26DEC14-B44", NOW + 120000, .30, .34)]
        fake = api({14: 44, 15: 44, 16: 43}, [(12, 41), (13, 42)])
        def get(url, body=None, headers=None):
            if "kalshi" in url: return {"markets": self.rows if "series_ticker=KXHIGHNY" in url else []}
            return fake(url, body, headers)
        self.p = Predict(Book(os.path.join(tempfile.mkdtemp(), "p.db")), get, None, now=lambda: self.t[0], log=lambda *a, **k: None)
        self.p.book.put("params", {"weather": {"agree": 0, "blend": 0}})       # these tests cover the Weather Service maths alone
        self.p.quick_tick()

    def test_bets_a_cheap_bucket_the_forecast_likes_once_and_only_for_today(self):
        s = self.p.snapshot(); bets = s["open"]
        self.assertTrue(bets and all(b["why"].startswith("Weather") and "DEC13" in b["market"] for b in bets))
        self.assertTrue(any(b["market"].endswith("B43") or b["market"].endswith("B45") for b in bets) or any(b["side"] == "NO" for b in bets))
        n = len(bets); self.p.quick_tick(); self.assertEqual(len(self.p.snapshot()["open"]), n)
        self.assertIn("NYC: forecast high 44°F", s["weather"]["now"])

    def test_one_bet_per_city_per_day_and_it_is_the_strongest(self):
        bets = self.p.snapshot()["open"]; self.assertEqual(len(bets), 1)
        self.p.book.put("params", {"weather": {"agree": 0, "blend": 0, "min_edge": 0.0}})      # even with every range now qualifying, still one
        self.t[0] += 300; self.p.quick_tick(); self.p.quick_tick(); self.assertEqual(len(self.p.snapshot()["open"]), 1)
        self.p.book.db.execute("DELETE FROM bets"); self.t[0] += 300; self.p.quick_tick()
        self.assertEqual(self.p.snapshot()["open"], [])                                         # the day is spent even after the bet is gone
        self.assertIn("NYC|2026-12-13", self.p.weather_state()["days"])

    def test_the_one_bet_goes_on_the_range_with_the_biggest_edge(self):
        e = self.p.wx.expected(NOW); best = None
        for r in self.rows[:4]:
            m = kalshi.parse(r, "KXHIGHNY", NOW); c = weather.decide(m, e, 0.035, {"agree": 0, "blend": 0}) if m else None
            if c and (best is None or c[2] > best[1]): best = (r["ticker"], c[2])
        self.assertTrue(best); self.assertEqual(self.p.snapshot()["open"][0]["market"], "K:" + best[0])

    def test_off_switch_and_no_data(self):
        self.p.book.db.execute("DELETE FROM bets"); self.p.act({"a": "weather_on", "on": False}); self.p.quick_tick(); self.assertEqual(self.p.snapshot()["open"], [])
        self.p.act({"a": "weather_on", "on": True}); self.p.wx = weather.NYTemp(lambda *a, **k: (_ for _ in ()).throw(OSError("down")), lambda: NOW)
        self.p.wx.fc_at = 0; self.p.quick_tick(); self.assertEqual(self.p.snapshot()["open"], []); self.assertIn("could not be loaded", self.p.snapshot()["weather"]["now"])

    def test_decide_skips_other_days_and_wild_gaps(self):
        e = self.p.wx.expected(NOW)
        tomorrow = kalshi.parse(self.rows[4], "KXHIGHNY", NOW); self.assertIsNone(weather.decide(tomorrow, e, 0.035))
        wild = kalshi.parse(wm("43° to 44°", "KXHIGHNY-26DEC13-B43", NOW + 40000, .95, .97), "KXHIGHNY", NOW); self.assertIsNone(weather.decide(wild, e, 0.035))


if __name__ == "__main__":
    unittest.main()
