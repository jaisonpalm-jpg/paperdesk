import unittest
import urllib.error
import weather
from test_weather import NOW, api


def with_vc(base, high, date="2026-12-13", calls=None, fail=None):
    def get(url, body=None, headers=None):
        if "visualcrossing" in url:
            if calls is not None: calls.append(url)
            if fail: raise fail
            assert "key=" not in url and "include=days" in url
            return {"days": [{"datetime": date, "tempmax": high}]}
        return base(url, body, headers)
    return get


def market(lo, hi, yes, bid, ask):
    return {"range": (lo, hi, "2026-12-13"), "yes": yes, "bid": bid, "ask": ask}


class VisualCrossingTests(unittest.TestCase):
    def test_a_third_source_joins_and_must_agree(self):
        w = weather.NYTemp(with_vc(api({14: 43, 15: 44, 16: 42}, [(9, 38), (13, 42)]), 44.4))
        self.assertTrue(w.refresh_vc(NOW)); self.assertFalse(w.refresh_vc(NOW + 60))           # once an hour
        e = w.expected(NOW)
        self.assertEqual(e["vc"]["high"], 44.4); self.assertEqual(len(e["parts"]), 2)              # Weather Service + Visual Crossing, no model runs loaded
        self.assertIsNotNone(weather.decide(market(44, 45, 0.20, 0.18, 0.22), e, 0.035, {"blend": 0.5}))
        far = weather.NYTemp(with_vc(api({14: 43, 15: 44, 16: 42}, [(9, 38), (13, 42)]), 53.0)); far.refresh_vc(NOW)
        self.assertIsNone(far.expected(NOW)["vc"])                                                  # more than 8 degrees off: ignored as broken

    def test_disagreement_blocks_a_bet(self):
        w = weather.NYTemp(with_vc(api({14: 43, 15: 44, 16: 42}, [(9, 38), (13, 42)]), 38.5 + 4)); w.refresh_vc(NOW)
        w.vc = ("2026-12-13", 40.0)                                   # Visual Crossing points lower than the Weather Service
        e = w.expected(NOW)
        self.assertIsNone(weather.decide(market(44, 45, 0.20, 0.18, 0.22), e, 0.035, {"blend": 0.5}))

    def test_wrong_day_stale_and_refusals(self):
        calls = []
        w = weather.NYTemp(with_vc(api({14: 43}, [(13, 42)]), 44.0, date="2026-12-12", calls=calls)); w.refresh_vc(NOW)
        self.assertIsNone(w.expected(NOW)["vc"])
        busy = urllib.error.HTTPError("u", 429, "Too Many Requests", {}, None)
        r = weather.NYTemp(with_vc(api({14: 43}, [(13, 42)]), 44.0, fail=busy)); self.assertFalse(r.refresh_vc(NOW))
        self.assertEqual(r.vc_wait, 2 * weather.VC_RETRY); self.assertIn("429", r.vc_error)
        self.assertFalse(r.refresh_vc(NOW + weather.VC_RETRY + 1))                                   # waits the longer time now


if __name__ == "__main__":
    unittest.main()
