import unittest
from urllib.parse import parse_qs, urlsplit

from news import SymbolNews


class NewsTests(unittest.TestCase):
    def setUp(self):
        self.calls, self.logs = [], []

    def make(self, reply, auth={"k": "v"}, fallback=lambda: ["Fed holds rates"]):
        def get(url, body=None, headers=None):
            self.calls.append((url, headers))
            if isinstance(reply, Exception): raise reply
            return reply
        return SymbolNews(get, auth, fallback, self.logs.append)

    def test_asks_for_the_one_symbol_and_formats_headlines(self):
        n = self.make({"news": [{"headline": "NVDA beats", "source": "benzinga"}, {"headline": ""}, {"headline": "Chip rally"}]})
        self.assertEqual(n("SPY", now=1_000_000), ["NVDA beats (benzinga)", "Chip rally (news)"])
        q = parse_qs(urlsplit(self.calls[0][0]).query)
        self.assertEqual(q["symbols"], ["SPY"]); self.assertEqual(q["sort"], ["desc"])
        self.assertEqual(self.calls[0][1], {"k": "v"})

    def test_crypto_symbol_is_sent_url_encoded(self):
        n = self.make({"news": []}); n("BTC/USD", now=5)
        self.assertIn("symbols=BTC%2FUSD", self.calls[0][0])

    def test_cached_for_ten_minutes_per_symbol(self):
        n = self.make({"news": [{"headline": "A", "source": "s"}]})
        n("SPY", now=0); n("SPY", now=599); n("QQQ", now=599)
        self.assertEqual(len(self.calls), 2)
        n("SPY", now=601)
        self.assertEqual(len(self.calls), 3)

    def test_no_news_is_an_honest_empty_list_not_the_fallback(self):
        self.assertEqual(self.make({"news": []})("ETH/USD", now=0), [])

    def test_error_uses_fallback_logs_once_and_retries_soon(self):
        n = self.make(OSError("HTTP 403"))
        self.assertEqual(n("SPY", now=0), ["Fed holds rates"])
        n("SPY", now=100); n("SPY", now=200)
        self.assertEqual(len(self.logs), 1)
        self.assertIn("SPY", self.logs[0])
        self.assertEqual(len(self.calls), 3)  # a failure is only cached for a minute, so each of these asks Alpaca again
        n("SPY", now=210)
        self.assertEqual(len(self.calls), 3)

    def test_no_keys_never_calls_alpaca(self):
        n = self.make({"news": []}, auth={})
        self.assertEqual(n("SPY", now=0), ["Fed holds rates"])
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
