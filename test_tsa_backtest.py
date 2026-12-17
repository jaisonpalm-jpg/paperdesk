import random, time, unittest
from datetime import date, timedelta
import tsa
from test_tsa import history, mkt, WEEKDAY_SHAPE


def noisy(until, start=date(2023, 1, 1), holiday_lift=0.0, seed=1):
    """Counts with a little day-to-day noise and, optionally, a lift on days near Christmas that a same-weekday lookup misses."""
    r, out, d = random.Random(seed), {}, start
    while d <= until:
        v = WEEKDAY_SHAPE[d.weekday()] * 1e6 * (1.03 ** (d.year - 2024)) * (1 + r.gauss(0, 0.01))
        h = tsa.holiday_of(d)
        if h and h[0] == "Thanksgiving": v *= 1 + holiday_lift * (1 - abs((d - h[1]).days) / 8)
        out[d] = int(v); d += timedelta(days=1)
    return out


class HolidayTests(unittest.TestCase):
    def test_dates(self):
        h = tsa.holidays(2026)
        self.assertEqual(h["Thanksgiving"], date(2026, 11, 26)); self.assertEqual(h["Memorial Day"], date(2026, 5, 25)); self.assertEqual(h["Labor Day"], date(2026, 9, 7))
        self.assertEqual(tsa.holidays(2025)["Thanksgiving"], date(2025, 11, 27))

    def test_reference_days(self):
        self.assertEqual(tsa.reference(date(2026, 10, 14)), date(2025, 10, 15))              # ordinary: same weekday 52 weeks back
        self.assertEqual(tsa.reference(date(2026, 11, 29)), date(2025, 11, 30))              # Sunday after Thanksgiving -> Sunday after last year's
        self.assertEqual(tsa.reference(date(2026, 12, 23)), date(2025, 12, 23))              # near Christmas: the same date
        self.assertEqual(tsa.reference(date(2027, 1, 2)), date(2026, 1, 2))                  # near New Year
        self.assertEqual(tsa.reference(date(2026, 12, 23), "weekday"), date(2025, 12, 24))
        self.assertIsNone(tsa.holiday_of(date(2026, 10, 14))); self.assertTrue(tsa.is_holiday_week(date(2026, 12, 20)))


class BacktestTests(unittest.TestCase):
    def test_a_clean_history_is_reliable_from_day_three_and_holiday_aware_wins_when_holidays_move(self):
        c = noisy(date(2026, 12, 13), holiday_lift=0.25)
        cal = tsa.calibrate(c)
        self.assertNotEqual(cal["method"], "weekday"); self.assertEqual(cal["min_known"], 3)   # Thanksgiving jumped a week in 2024; self.assertGreater(cal["weeks"], 50)
        r3 = cal["by_known"]["3"]; self.assertLess(r3["rms"], 0.02); self.assertLess(abs(r3["bias"]), 0.01)
        self.assertGreater(cal["by_known"]["1"]["rms"], cal["by_known"]["6"]["rms"])         # more days known, smaller misses
        self.assertLess(cal["compare"]["floating"]["3"], cal["compare"]["weekday"]["3"])

    def test_a_noisy_history_finds_no_reliable_point_and_the_rule_stops(self):
        r, c = random.Random(3), noisy(date(2026, 10, 11))
        c = {d: int(v * (1 + r.gauss(0, 0.12))) for d, v in c.items()}
        cal = tsa.calibrate(c)
        self.assertIsNone(cal["min_known"])
        self.assertIsNone(tsa.decide(mkt(1.5, .60, .64), history(date(2026, 10, 15)), 0.035, cal=cal))

    def test_the_backtest_is_quick_enough_to_run_daily(self):
        c = noisy(date(2026, 12, 13)); t = time.time(); tsa.calibrate(c); self.assertLess(time.time() - t, 20)


class CalibratedDecideTests(unittest.TestCase):
    def cal(self, min_known=3, rms=0.01, bias=0.0, hol_ok=False):
        rows = {str(k): {"n": 40, "bias": bias, "rms": rms} for k in range(1, 7)}
        return {"method": "holiday", "by_known": rows, "holiday_ok": {str(k): hol_ok for k in range(1, 7)}, "min_known": min_known}

    def test_waits_for_the_backtests_day_count(self):
        counts = history(date(2026, 10, 14))                                                # Mon-Wed known
        self.assertIsNotNone(tsa.decide(mkt(2.15, .60, .64), counts, 0.035, cal=self.cal(3)))
        self.assertIsNone(tsa.decide(mkt(2.15, .60, .64), counts, 0.035, cal=self.cal(4)))

    def test_a_measured_wide_miss_removes_an_edge_the_model_alone_would_take(self):
        counts = history(date(2026, 10, 14)); mean = sum(WEEKDAY_SHAPE) / 7 * 1.03
        near = mkt(round(mean - 0.08, 2), .55, .59)
        self.assertIsNotNone(tsa.decide(near, counts, 0.035, cal=self.cal(rms=0.002)))
        self.assertIsNone(tsa.decide(near, counts, 0.035, cal=self.cal(rms=0.05)))

    def test_holiday_weeks_wait_unless_they_tested_well(self):
        sun = date(2026, 12, 20); counts = history(date(2026, 12, 17))
        m = {**mkt(2.15, .60, .64), "id": "K:KXTSAW-26DEC20-A2.15"}
        self.assertIsNone(tsa.decide(m, counts, 0.035))                                     # no backtest: holiday weeks are skipped
        self.assertIsNone(tsa.decide(m, counts, 0.035, cal=self.cal()))
        self.assertIsNotNone(tsa.decide(m, counts, 0.035, cal=self.cal(hol_ok=True)))

    def test_says_why_it_passed(self):
        counts = history(date(2026, 10, 13))                                                # Mon-Tue known
        why = {}; self.assertIsNone(tsa.decide(mkt(2.15, .60, .64), counts, 0.035, cal=self.cal(3), why=why))
        self.assertEqual((why["reason"], why["known"], why["need"]), ("days", 2, 3))
        self.assertEqual(why["next"], tsa.published(date(2026, 10, 14)))                   # Wednesday's number comes next
        counts = history(date(2026, 10, 14)); mean = sum(WEEKDAY_SHAPE) / 7 * 1.03
        why = {}; self.assertIsNone(tsa.decide(mkt(round(mean, 2), .48, .52), counts, 0.035, cal=self.cal(3), why=why))
        self.assertEqual(why["reason"], "edge"); self.assertLess(why["edge"], why["need_edge"])
        sun = date(2026, 12, 20); m = {**mkt(2.15, .60, .64), "id": "K:KXTSAW-26DEC20-A2.15"}
        why = {}; tsa.decide(m, history(date(2026, 12, 17)), 0.035, cal=self.cal(), why=why)
        self.assertEqual(why["reason"], "holiday"); self.assertTrue(why["holiday"])


if __name__ == "__main__":
    unittest.main()
