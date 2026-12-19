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


class GzipTests(unittest.TestCase):
    def test_the_request_asks_for_gzip_and_the_fetcher_unpacks_it(self):
        import gzip, json, threading, http.server, desk
        seen = {}
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen["enc"] = self.headers.get("Accept-Encoding"); body = gzip.compress(json.dumps({"days": [{"datetime": "2026-12-13", "tempmax": 44.0}]}).encode())
                self.send_response(200); self.send_header("Content-Encoding", "gzip"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            def log_message(self, *a): pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            got = desk.get_json(f"http://127.0.0.1:{srv.server_port}/x", None, {"Accept-Encoding": "gzip"})
        finally:
            srv.shutdown(); srv.server_close()
        self.assertEqual(seen["enc"], "gzip"); self.assertEqual(got["days"][0]["tempmax"], 44.0)

    def test_visual_crossing_requests_carry_the_gzip_header(self):
        heads = []
        def get(url, body=None, headers=None):
            if "visualcrossing" in url: heads.append(headers); return {"days": [{"datetime": "2026-12-13", "tempmax": 44.0}]}
            return api({14: 43}, [(13, 42)])(url, body, headers)
        weather.NYTemp(get).refresh_vc(NOW); self.assertEqual(heads[0].get("Accept-Encoding"), "gzip")


class SpreadTests(unittest.TestCase):
    def test_sources_too_far_apart_means_no_bet_before_any_price_is_looked_at(self):
        mk = lambda vc: weather.NYTemp(with_vc(api({14: 43, 15: 44, 16: 42}, [(9, 38), (13, 42)]), vc))
        near = mk(44.4); near.refresh_vc(NOW); e = near.expected(NOW)
        self.assertLessEqual(e["spread"], 3.0); self.assertEqual(set(e["raw"]), {"nws", "vc"})
        far = mk(40.0); far.refresh_vc(NOW); f = far.expected(NOW)
        self.assertAlmostEqual(f["spread"], 4.0, 1)
        m = market(44, 45, 0.20, 0.18, 0.22)
        self.assertIsNone(weather.decide(m, f, 0.035, {"blend": 0.5}))
        self.assertEqual(weather.decide(m, f, 0.035, {"blend": 0.5, "max_spread": 8.0}) is None, weather.decide(m, {**f, "spread": 0.0}, 0.035, {"blend": 0.5}) is None)   # the setting lifts only this check

    def test_one_source_alone_has_no_spread(self):
        w = weather.NYTemp(api({14: 43, 15: 44}, [(13, 42)])); self.assertEqual(w.expected(NOW)["spread"], 0.0)


class ErrorReasonTests(unittest.TestCase):
    def bad_request(self, text):
        import io
        return urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(text.encode()))

    def test_a_refusal_says_why_and_a_plainer_request_is_tried_after_a_400(self):
        calls = []
        def get(url, body=None, headers=None):
            if "visualcrossing" in url:
                calls.append(url)
                if "elements=" in url: raise self.bad_request("Bad API Request:Invalid elements parameter")
                return {"days": [{"datetime": "2026-12-13", "tempmax": 44.0}]}
            return api({14: 43}, [(13, 42)])(url, body, headers)
        w = weather.NYTemp(get)
        self.assertTrue(w.refresh_vc(NOW)); self.assertEqual(len(calls), 2); self.assertEqual(w.vc, ("2026-12-13", 44.0)); self.assertEqual(w.vc_error, "")
        self.assertNotIn("/today", calls[1]); self.assertNotIn("key=", calls[1])

    def test_when_both_requests_fail_the_card_gets_the_servers_reason(self):
        def get(url, body=None, headers=None):
            if "visualcrossing" in url: raise self.bad_request("Bad API Request:Invalid location parameter value.")
            return api({14: 43}, [(13, 42)])(url, body, headers)
        w = weather.NYTemp(get)
        self.assertFalse(w.refresh_vc(NOW)); self.assertIn("400", w.vc_error); self.assertIn("Invalid location", w.vc_error)


class DayHighWordsTests(unittest.TestCase):
    def test_evening_forecast_below_the_record_is_not_called_the_forecast_high(self):
        w = weather.NYTemp(api({20: 52, 21: 50}, [(13, 70), (15, 69)]))
        e = w.expected(NOW + 6 * 3600)                              # 20:00 local: the rest of today is cooler than what was already recorded
        self.assertEqual(e["high"], e["seen"]); self.assertGreater(e["seen"], e["mu"])
        text = weather.high_words(e); self.assertIn("high so far 70", text); self.assertIn("52", text); self.assertNotIn("forecast high", text)

    def test_morning_still_says_forecast_high(self):
        w = weather.NYTemp(api({14: 43, 15: 44}, [(12, 41)]))
        e = w.expected(NOW); self.assertEqual(e["high"], e["mu"]); self.assertIn("forecast high 44", weather.high_words(e))


if __name__ == "__main__":
    unittest.main()


class AuditTests(unittest.TestCase):
    """The probability model never puts any chance below the high already recorded, and sources are not 'apart' just because the day's peak is behind us."""
    def test_no_probability_below_the_recorded_high_in_any_part_of_the_model(self):
        import random
        rnd = random.Random(7)
        for _ in range(400):
            mu, sg, fl = rnd.uniform(20, 95), rnd.uniform(0.5, 3.5), rnd.randint(15, 100)
            for d in (weather.distribution(mu, sg, fl), weather.mixture([mu + rnd.uniform(-5, 5) for _ in range(12)], rnd.uniform(0.4, 2), fl)):
                self.assertTrue(d and min(d) >= fl and abs(sum(d.values()) - 1) < 1e-6)
            both = weather.blend(weather.distribution(mu, sg, fl), weather.distribution(mu + 3, sg, fl), 0.3)
            self.assertGreaterEqual(min(both), fl); self.assertAlmostEqual(sum(both.values()), 1.0, 6)

    def test_an_evening_forecast_far_below_the_high_so_far_pins_the_answer_and_is_not_a_spread(self):
        w = weather.NYTemp(with_vc(api({14: 52, 15: 50}, [(10, 60), (12, 70), (13, 66)]), 70.0)); w.refresh_vc(NOW)
        e = w.expected(NOW)
        self.assertEqual(round(e["seen"]), 70); self.assertGreaterEqual(min(e["dist"]), 70); self.assertGreater(weather.bucket_prob(e["dist"], 70, 70), 0.9)
        self.assertEqual(e["spread"], 0.0)

    def test_sources_that_differ_about_a_high_still_to_come_do_count(self):
        w = weather.NYTemp(with_vc(api({14: 46, 15: 44}, [(9, 38), (13, 42)]), 41.0)); w.refresh_vc(NOW)
        self.assertGreater(w.expected(NOW)["spread"], 3.0)
