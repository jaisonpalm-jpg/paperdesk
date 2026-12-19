import unittest
import guards


class TimeStopTests(unittest.TestCase):
    def test_crypto_time_stop_is_six_hours_and_stocks_and_forex_stay_a_day(self):
        self.assertEqual(guards.HOLD, {"crypto": 6 * 3600, "stocks": 24 * 3600, "fx": 24 * 3600})


if __name__ == "__main__":
    unittest.main()
