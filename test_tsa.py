import unittest
from datetime import date, datetime, timedelta, timezone
import tsa, kalshi

WEEKDAY_SHAPE = [2.3, 2.0, 2.1, 2.5, 2.7, 2.2, 2.6]          # millions, Monday first


def history(until, growth=1.03, start=date(2025, 1, 1)):
    """Two years of counts: last year's shape, this year the same times growth."""
    out, d = {}, start
    while d <= until:
        base = WEEKDAY_SHAPE[d.weekday()] * 1e6
        out[d] = int(base * (growth if d.year >= 2026 else 1.0))
        d += timedelta(days=1)
    return out


def html(counts):
    rows = "".join(f"<tr><td>{d.month}/{d.day}/{d.year}</td><td>{n:,}</td></tr>" for d, n in sorted(counts.items(), reverse=True))
    return f"<table><thead><tr><th>Date</th><th>Numbers</th></tr></thead><tbody>{rows}</tbody></table>".encode()


SUN = date(2026, 10, 18)                       # the week Mon Oct 12 - Sun Oct 18 (no holiday near)
WEEK_MEAN = sum(WEEKDAY_SHAPE) / 7 * 1e6 * 1.03


def mkt(strike_millions, bid, ask, expires=None):
    return {"id": f"K:KXTSAW-26OCT18-A{strike_millions:.2f}", "strike": strike_millions, "bid": bid, "ask": ask, "yes": (bid + ask) / 2, "expires": expires}


class ParseTests(unittest.TestCase):
    def test_reads_the_table_and_the_ticker(self):
        c = tsa.parse_html(html({date(2026, 10, 8): 2619267, date(2026, 10, 7): 2179140}))
        self.assertEqual(c, {date(2026, 10, 8): 2619267, date(2026, 10, 7): 2179140})
        self.assertEqual(tsa.week_end("K:KXTSAW-26OCT18-A2.35"), SUN); self.assertIsNone(tsa.week_end("K:KXBTC-26OCT18"[:5]))

    def test_publication_is_the_next_weekday_morning(self):
        fri = tsa.published(date(2026, 10, 15))                                   # Thursday's number comes out Friday
        self.assertEqual(datetime.fromtimestamp(fri, timezone.utc).date(), date(2026, 10, 16))
        self.assertEqual(datetime.fromtimestamp(tsa.published(date(2026, 10, 17)), timezone.utc).date(), date(2026, 10, 19))   # Saturday's: Monday

    def test_kalshi_lists_the_weekly_markets_in_their_own_group(self):
        raw = {"ticker": "KXTSAW-26OCT18-A2.35", "strike_type": "greater", "floor_strike": 2.35, "close_time": "2026-10-19T04:59:00Z",
               "expected_expiration_time": "2026-10-19T15:00:00Z", "yes_bid_dollars": "0.40", "yes_ask_dollars": "0.44", "status": "active"}
        m = kalshi.parse(raw, "KXTSAW", datetime(2026, 10, 14, tzinfo=timezone.utc).timestamp())
        self.assertEqual(m["group"], "weekly"); self.assertIn("2,350,000", m["question"]); self.assertIsNotNone(m["expires"])


class ForecastTests(unittest.TestCase):
    def test_known_days_count_as_they_are_and_the_rest_follow_last_year_times_growth(self):
        counts = history(date(2026, 10, 14))                                      # Mon-Wed published
        mean, sd, known = tsa.forecast(counts, [SUN - timedelta(days=6 - i) for i in range(7)])
        self.assertEqual(known, 3); self.assertAlmostEqual(mean / WEEK_MEAN, 1.0, delta=0.03); self.assertGreater(sd, 0)
        full = history(SUN); m2, sd2, k2 = tsa.forecast(full, [SUN - timedelta(days=6 - i) for i in range(7)])
        self.assertEqual(k2, 7); self.assertEqual(sd2, 0.0)

    def test_without_last_years_numbers_there_is_no_forecast(self):
        self.assertIsNone(tsa.forecast(history(date(2026, 10, 14), start=date(2026, 11, 1)), [SUN]))


class DecideTests(unittest.TestCase):
    def setUp(self): self.counts = history(date(2026, 10, 15))                  # Mon-Thu known

    def test_a_strike_far_below_the_likely_average_buys_yes_and_far_above_buys_no(self):
        low = tsa.decide(mkt(2.15, .60, .64), self.counts, 0.035); self.assertEqual(low[0], "YES"); self.assertEqual(low[3], 4)
        high = tsa.decide(mkt(2.70, .30, .34), self.counts, 0.035); self.assertEqual(high[0], "NO")

    def test_a_fair_price_is_left_alone_and_early_in_the_week_it_waits(self):
        p = 1 - tsa.phi(0)                                                       # strike at the likely average: about 50/50
        self.assertIsNone(tsa.decide(mkt(round(WEEK_MEAN / 1e6, 3), .48, .52), self.counts, 0.035))
        self.assertIsNone(tsa.decide(mkt(2.15, .60, .64), history(date(2026, 10, 12)), 0.035))   # only Monday known

    def test_both_readings_must_agree(self):
        # Weekend days are the busiest in this shape, so the Mon-Thu average sits well below the full-week one.
        mon_thu = sum(WEEKDAY_SHAPE[:4]) / 4 * 1.03; full = WEEK_MEAN / 1e6
        strike = (mon_thu + full) / 2
        exp = datetime(2026, 10, 19, 4, 59, tzinfo=timezone.utc).timestamp()     # expires before Friday's number is out
        self.assertIsNone(tsa.decide(mkt(strike, .45, .49, exp), history(SUN - timedelta(days=3)), 0.035))

    def test_the_price_floor_skips_longshots(self):
        # 2.90 million is far above anything likely: NO is right, but at 1 - 0.97 = 3 cents it is under the 10-cent floor
        self.assertIsNone(tsa.decide(mkt(2.90, .97, .99), self.counts, 0.035))
        self.assertEqual(tsa.decide(mkt(2.90, .80, .84), self.counts, 0.035)[0], "NO")


class DataTests(unittest.TestCase):
    def test_loads_this_year_and_last_and_keeps_the_last_good_copy(self):
        counts, calls = history(date(2026, 10, 11)), []
        this = {d: n for d, n in counts.items() if d.year == 2026}; last = {d: n for d, n in counts.items() if d.year == 2025}
        state = {"fail": False}
        def get(url):
            calls.append(url)
            if state["fail"]: raise OSError("blocked")
            return html(last) if url.endswith("/2025") else html({}) if url.endswith("/2024") else html(this)
        now = datetime(2026, 10, 12, 15, tzinfo=timezone.utc).timestamp()
        d = tsa.TsaData(get, lambda: now, log=lambda *a: None)
        self.assertTrue(d.refresh(now)); self.assertEqual(len(d.counts), len(counts)); self.assertEqual(d.latest()["date"], "2026-10-11")
        self.assertFalse(d.refresh(now + 60))                                    # fresh: not fetched again
        state["fail"] = True; self.assertFalse(d.refresh(now + 3 * 3600)); self.assertIn("blocked", d.error); self.assertEqual(len(d.counts), len(counts))


if __name__ == "__main__":
    unittest.main()


from test_markets import RigBase


def raw_tsa(strike, bid, ask):
    return {"ticker": f"KXTSAW-26OCT18-A{strike:.2f}", "strike_type": "greater", "floor_strike": strike, "close_time": "2026-10-19T04:59:00Z",
            "expected_expiration_time": "2026-10-19T15:00:00Z", "yes_bid_dollars": f"{bid:.2f}", "yes_ask_dollars": f"{ask:.2f}", "status": "active"}


class PredictTsaTests(RigBase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.t[0] = datetime(2026, 10, 16, 15, tzinfo=timezone.utc).timestamp()          # Friday: Mon-Thu published
        self.p.tsa = tsa.TsaData(lambda url: b"", lambda: self.t[0]); self.p.tsa.counts = history(date(2026, 10, 15))
        self.rows["KXTSAW"] = [raw_tsa(2.15, .60, .64), raw_tsa(round(WEEK_MEAN / 1e6, 2), .48, .52)]

    def test_bets_the_mispriced_strike_once_and_shows_in_the_weekly_group(self):
        self.p.quick_tick(); s = self.p.snapshot()
        mine = [b for b in s["open"] if b["why"].startswith("TSA:")]
        self.assertEqual(len(mine), 1); self.assertEqual(mine[0]["side"], "YES"); self.assertIn("4 of 7 days", mine[0]["why"])
        self.assertTrue(all(m["group"] == "weekly" for m in s["quick"])); self.assertEqual(s["tsa"]["n"], 1); self.assertTrue(s["tsa"]["ready"])
        self.p.quick_tick(); self.assertEqual(len([b for b in self.p.snapshot()["open"] if b["why"].startswith("TSA:")]), 1)

    def test_a_weeks_ladder_gets_one_bet_the_strongest_unless_the_setting_allows_more(self):
        self.rows["KXTSAW"] = [raw_tsa(2.10, .60, .64), raw_tsa(2.15, .60, .64), raw_tsa(round(WEEK_MEAN / 1e6, 2), .48, .52)]
        self.p.quick_tick(); mine = [b for b in self.p.snapshot()["open"] if b["why"].startswith("TSA:")]
        self.assertEqual(len(mine), 1)
        self.p.book.put("params", {"tsa": {"max_bets_per_event": 3}}); self.p.quick_tick()
        self.assertGreater(len([b for b in self.p.snapshot()["open"] if b["why"].startswith("TSA:")]), 1)
        self.assertIn("params", self.p.snapshot()["tsa"]); self.assertIn("max_bets_per_event", [x["name"] for x in self.p.snapshot()["tsa"]["params"]])

    def test_off_switch_and_no_data_mean_no_bets(self):
        self.p.act({"a": "tsa_on", "on": False}); self.p.quick_tick(); self.assertFalse(self.p.snapshot()["open"])
        self.p.act({"a": "tsa_on", "on": True}); self.p.tsa.counts = {}; self.p.quick_tick(); self.assertFalse(self.p.snapshot()["open"])
        self.assertIn("TSA rule", [r["name"] for r in self.p.quick_score()["rows"]])
