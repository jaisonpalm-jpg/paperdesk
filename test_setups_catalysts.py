import math, unittest
import setups, catalysts, agents

T = 1_800_000_000.0   # 2027-01-15


class IndicatorTests(unittest.TestCase):
    def test_rsi_extremes_and_trend(self):
        up = [100 + i for i in range(80)]
        self.assertEqual(setups.rsi(up), 100.0); self.assertEqual(setups.trend(up), "up")
        self.assertEqual(setups.trend(list(reversed(up))), "down"); self.assertEqual(setups.trend([100.0] * 80), "flat")
        mixed = [100, 101, 100, 102, 101, 103, 102, 104, 103, 105, 104, 106, 105, 107, 106]
        self.assertAlmostEqual(setups.rsi(mixed), 65.0, places=4)   # gains 13, losses 7 over 14 steps

    def test_line_has_the_computed_numbers(self):
        c = [100.0] * 100 + [101.0, 102.0, 103.0, 104.0]
        text = setups.line(c)
        for part in ("RSI(14)", "trend", "last hour +4.00%", "last 24 hours", "typical 15-minute move", "from the high"): self.assertIn(part, text)
        self.assertEqual(setups.line([1.0] * 5), "")


class RecordTests(unittest.TestCase):
    def test_counts_how_the_same_setup_played_out(self):
        hist = [100 * (1 + 0.03 * math.sin(i / 9)) for i in range(2000)]
        now = hist[:300]
        text = setups.record(hist, now, "BTC/USD")
        self.assertIn("earlier cases", text); self.assertIn("of the time", text); self.assertIn("base rate", text)

    def test_too_little_history_says_so(self):
        self.assertEqual(setups.record([100.0] * 50, [100.0] * 100, "BTC/USD"), "")
        self.assertIn("too few", setups.record([100.0 + i for i in range(120)], [100.0] * 100, "BTC/USD"))   # rising history, flat now: no matches

    def test_history_is_cached_and_a_failure_keeps_the_old_copy(self):
        calls, clock = [], [T]
        def fetch(sym, a, b):
            calls.append(sym)
            if len(calls) > 1: raise OSError("down")
            return [[0, 0, 0, 0, 100.0 + i % 7] for i in range(500)]
        s = setups.Setups(fetch, now=lambda: clock[0], log=lambda m: None)
        self.assertEqual(len(s.history("SPY")), 500); s.history("SPY"); self.assertEqual(len(calls), 1)
        clock[0] += 4000; self.assertEqual(len(s.history("SPY")), 500); self.assertEqual(len(calls), 2)


class FakeJSON:
    def __init__(self): self.urls = []
    def __call__(self, url, body=None, headers=None):
        self.urls.append((url, headers))
        if "company_tickers" in url: return {"0": {"cik_str": 1045810, "ticker": "NVDA", "title": "NVIDIA"}}
        if "submissions" in url:
            return {"filings": {"recent": {"form": ["8-K", "10-Q", "8-K"], "filingDate": ["2027-01-14", "2027-01-10", "2026-12-01"],
                                           "items": ["2.02,9.01", "", "5.02"]}}}
        if "calendar/earnings" in url: return {"earningsCalendar": [{"symbol": "NVDA", "date": "2027-01-16", "hour": "amc"}]}
        raise AssertionError(url)


class CatalystTests(unittest.TestCase):
    def test_earnings_and_recent_filings(self):
        g = FakeJSON()
        c = catalysts.Catalysts(g, {"FINNHUB_API_KEY": "k", "SEC_USER_AGENT": "Echelon 21 paperdesk me@example.com"}, now=lambda: T)
        text = c.line("NVDA")
        self.assertIn("reports tomorrow (Jan 16, after the close)", text); self.assertIn("holding through it is a gamble", text)
        self.assertIn("01-14: results of operations (earnings)", text); self.assertNotIn("director", text)   # the December filing is too old
        self.assertTrue(all(h.get("User-Agent", "").startswith("Echelon 21") for u, h in g.urls if "sec.gov" in u))
        n = len(g.urls); c.line("NVDA"); self.assertEqual(len(g.urls), n)   # cached

    def test_without_a_finnhub_key_only_filings_and_nothing_for_crypto_or_funds(self):
        c = catalysts.Catalysts(FakeJSON(), {}, now=lambda: T)
        self.assertNotIn("Earnings", c.line("NVDA")); self.assertIn("SEC 8-K", c.line("NVDA"))
        self.assertEqual(c.line("BTC/USD"), ""); self.assertEqual(c.line("SPY"), ""); self.assertEqual(c.line("EUR_USD"), "")

    def test_a_failing_source_is_logged_once_and_gives_nothing(self):
        logs = []
        def bad(*a, **k): raise OSError("403")
        c = catalysts.Catalysts(bad, {"FINNHUB_API_KEY": "k"}, now=lambda: T, log=logs.append)
        self.assertEqual(c.line("NVDA"), ""); self.assertEqual(len(logs), 5)   # earnings, peer earnings, ticker map, analyst counts, upgrades: one line each


class TeamTests(unittest.TestCase):
    def test_the_skeptic_and_lead_get_the_numbers_and_the_record(self):
        seen = []
        def call(url, body, headers):
            seen.append(body["messages"][1]["content"])
            text = '{"action":"HOLD","usd":0,"why":"x","confidence":40}' if "Desk Lead" in body["messages"][0]["content"] else "Strength: 2"
            return {"choices": [{"message": {"content": text}}]}
        import tempfile, pathlib
        t = agents.Team(pathlib.Path(tempfile.mkdtemp()) / "t.db", call, {"LLM_BASE_URL": "http://x", "LLM_API_KEY": "k", "LLM_MODEL": "m"}, lambda c, h: {"action": "HOLD", "usd": 0, "why": ""})
        t.setups = lambda sym, closes: "Setup record (trend up, RSI in the middle zone), from 40 earlier cases"
        out = t.decide([100.0 + i * 0.1 for i in range(100)], 0, T, "NVDA")
        self.assertTrue(any("Computed by code" in s and "Setup record" in s for s in seen)); self.assertIn("setup", out["notes"])


if __name__ == "__main__":
    unittest.main()
