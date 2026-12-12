import time
import unittest
from urllib.parse import parse_qs, urlsplit

import news
from news import SymbolNews

NOW = 2_000_000_000.0


def iso(t):
    return __import__("time").strftime("%Y-%m-%dT%H:%M:%SZ", __import__("time").gmtime(t))


class Fake:
    """Answers each source's address with a canned reply (or raises it, if it is an exception)."""
    def __init__(self, **replies):
        self.replies, self.calls = replies, []

    def __call__(self, url, body=None, headers=None):
        self.calls.append((url, headers))
        for key, reply in self.replies.items():
            if key in url:
                if isinstance(reply, Exception): raise reply
                return reply
        raise AssertionError("unexpected address " + url)

    def hits(self, key):
        return [c for c in self.calls if key in c[0]]


ALP = {"news": [{"headline": "NVDA beats", "source": "benzinga", "created_at": iso(NOW - 3600)}, {"headline": ""}]}
FIN_CO = [{"headline": "Apple unveils chip", "source": "Reuters", "datetime": NOW - 7200, "summary": ""}] * 3
FIN_GEN = [{"headline": "Fed holds rates", "source": "CNBC", "datetime": NOW - 600}, {"headline": "Oil slips", "source": "MarketWatch", "datetime": NOW - 900}]
FIN_CRYPTO = [{"headline": "Bitcoin ETF inflows jump", "source": "CoinDesk", "datetime": NOW - 1200, "summary": ""},
              {"headline": "Solana upgrade ships", "source": "CoinDesk", "datetime": NOW - 1300, "summary": ""}]
PANIC = {"results": [{"title": "BTC tops 100k", "published_at": iso(NOW - 300), "source": {"title": "The Block"}}]}


class NewsTests(unittest.TestCase):
    def setUp(self):
        self.logs = []

    def make(self, fake, env=None, alpaca={"k": "v"}, fallback=lambda: ["Fed/SEC item"]):
        return SymbolNews(fake, env or {}, alpaca, fallback, self.logs.append)

    def test_alpaca_only_formats_with_source_and_age(self):
        n = self.make(Fake(**{"v1beta1/news": ALP}))
        self.assertEqual(n("SPY", now=NOW), ["NVDA beats (benzinga, 60 min ago)"])

    def test_sources_listed_by_what_has_a_key(self):
        self.assertEqual(self.make(Fake(), {"FINNHUB_API_KEY": "x", "CRYPTOPANIC_API_KEY": "y"}).sources(), ["Alpaca", "Finnhub", "CryptoPanic"])
        self.assertEqual(self.make(Fake(), {}, alpaca={}).sources(), [])

    def test_merges_sources_newest_first_and_drops_duplicates(self):
        dup = {"news": [{"headline": "Bitcoin ETF inflows jump!", "source": "benzinga", "created_at": iso(NOW - 1000)}]}
        f = Fake(**{"v1beta1/news": dup, "finnhub.io/api/v1/news": FIN_CRYPTO, "api/developer/v2": PANIC})
        n = self.make(f, {"FINNHUB_API_KEY": "fk", "CRYPTOPANIC_API_KEY": "pk"})
        out = n("BTC/USD", now=NOW)
        self.assertEqual(out, ["BTC tops 100k (The Block, 5 min ago)", "Bitcoin ETF inflows jump! (benzinga, 17 min ago)"])  # duplicate from Finnhub (older copy) dropped, Solana filtered out

    def test_finnhub_sends_its_key_in_a_header_not_the_address(self):
        f = Fake(**{"company-news": FIN_CO})
        self.make(f, {"FINNHUB_API_KEY": "SECRET"}, alpaca={})("AAPL", now=NOW)
        url, headers = f.hits("company-news")[0]
        self.assertNotIn("SECRET", url); self.assertEqual(headers, {"X-Finnhub-Token": "SECRET"})
        self.assertEqual(parse_qs(urlsplit(url).query)["symbol"], ["AAPL"])

    def test_index_funds_get_general_market_news_added_when_company_news_is_thin(self):
        f = Fake(**{"company-news": [], "finnhub.io/api/v1/news": FIN_GEN})
        out = self.make(f, {"FINNHUB_API_KEY": "k"}, alpaca={})("SPY", now=NOW)
        self.assertEqual(out[0], "Fed holds rates (CNBC, 10 min ago)")
        out = self.make(Fake(**{"company-news": FIN_CO * 2}), {"FINNHUB_API_KEY": "k"}, alpaca={})("AAPL", now=NOW)
        self.assertEqual(out, ["Apple unveils chip (Reuters, 2 h ago)"])  # enough company news: no general top-up, repeats removed

    def test_crypto_news_is_filtered_to_the_coin(self):
        f = Fake(**{"finnhub.io/api/v1/news": FIN_CRYPTO})
        n = self.make(f, {"FINNHUB_API_KEY": "k"}, alpaca={})
        self.assertEqual(n("ETH/USD", now=NOW), [])  # nothing about Ethereum in this batch, and that is an honest empty answer
        self.assertEqual(n("SOL/USD", now=NOW), ["Solana upgrade ships (CoinDesk, 22 min ago)"])

    def test_cryptopanic_only_for_crypto_and_falls_back_to_the_old_address(self):
        f = Fake(**{"api/developer/v2": OSError("HTTP 404"), "api/v1/posts": PANIC})
        n = self.make(f, {"CRYPTOPANIC_API_KEY": "pk"}, alpaca={})
        self.assertEqual(n("BTC/USD", now=NOW), ["BTC tops 100k (The Block, 5 min ago)"])
        self.assertEqual(len(f.hits("developer/v2")), 1); self.assertEqual(len(f.hits("api/v1/posts")), 1)
        f2 = Fake()
        self.make(f2, {"CRYPTOPANIC_API_KEY": "pk"}, alpaca={})("SPY", now=NOW)
        self.assertEqual(f2.calls, [])

    def test_one_source_failing_keeps_the_others_and_logs_once_without_the_key(self):
        f = Fake(**{"v1beta1/news": OSError("HTTP 403"), "finnhub.io/api/v1/news": FIN_CRYPTO})
        n = self.make(f, {"FINNHUB_API_KEY": "SECRET"})
        self.assertEqual(n("SOL/USD", now=NOW), ["Solana upgrade ships (CoinDesk, 22 min ago)"])
        n("SOL/USD", now=NOW + 700)
        self.assertEqual(len(self.logs), 1)
        self.assertIn("Alpaca", self.logs[0]); self.assertNotIn("SECRET", self.logs[0])

    def test_all_sources_failing_uses_the_general_feeds_and_retries_soon(self):
        f = Fake(**{"v1beta1/news": OSError("HTTP 403")})
        n = self.make(f)
        self.assertEqual(n("SPY", now=NOW), ["Fed/SEC item"])
        n("SPY", now=NOW + 30)
        self.assertEqual(len(f.calls), 1)
        n("SPY", now=NOW + 61)
        self.assertEqual(len(f.calls), 2)

    def test_no_keys_at_all_uses_the_general_feeds(self):
        f = Fake()
        self.assertEqual(self.make(f, alpaca={})("SPY", now=NOW), ["Fed/SEC item"]); self.assertEqual(f.calls, [])

    def test_no_news_is_an_honest_empty_list_not_the_fallback(self):
        self.assertEqual(self.make(Fake(**{"v1beta1/news": {"news": []}}))("SPY", now=NOW), [])

    def test_cached_for_ten_minutes_per_symbol(self):
        f = Fake(**{"v1beta1/news": ALP})
        n = self.make(f)
        n("SPY", now=NOW); n("SPY", now=NOW + 599); n("QQQ", now=NOW + 599)
        self.assertEqual(len(f.calls), 2)
        n("SPY", now=NOW + 601)
        self.assertEqual(len(f.calls), 3)

    def test_old_items_are_dropped_and_at_most_eight_kept(self):
        old = {"news": [{"headline": "Ancient", "source": "x", "created_at": iso(NOW - 5 * 86400)}]
               + [{"headline": f"Story {i}", "source": "x", "created_at": iso(NOW - 60 * i)} for i in range(1, 12)]}
        out = self.make(Fake(**{"v1beta1/news": old}))("SPY", now=NOW)
        self.assertEqual(len(out), 8); self.assertNotIn("Ancient", " ".join(out)); self.assertTrue(out[0].startswith("Story 1 "))

    def test_helpers(self):
        self.assertEqual(news.age(30), "1 min ago"); self.assertEqual(news.age(7200), "2 h ago"); self.assertEqual(news.age(3 * 86400), "3 d ago")
        self.assertIsNone(news.when("garbage")); self.assertEqual(news.when(5), 5.0)
        self.assertTrue(news.mentions("BTC/USD", "Bitcoin jumps")); self.assertFalse(news.mentions("ETH/USD", "Bitcoin jumps"))
        self.assertFalse(news.mentions("SOL/USD", "Console update"))  # word boundaries: "sol" inside another word does not count


if __name__ == "__main__":
    unittest.main()


class StructuredTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        iso = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - ago))
        self.rows = [{"created_at": iso(600), "headline": "Fed signals <b>patience</b> &amp; calm", "source": "benzinga", "url": "https://example.com/a"},
                     {"created_at": iso(7200), "headline": "Chip stocks rally", "source": "benzinga", "url": "javascript:alert(1)"}]
        self.n = news.SymbolNews(lambda url, body=None, headers=None: {"news": self.rows}, {}, {"k": "v"}, lambda: ["Fed holds rates"], lambda *a, **k: None)

    def test_items_are_structured_and_clean_and_match_what_the_bot_reads(self):
        got = self.n.items("SPY", self.now)
        self.assertFalse(got["fallback"])
        a, b = got["items"]
        self.assertEqual((a["title"], a["source"], a["url"]), ("Fed signals patience & calm", "benzinga", "https://example.com/a"))
        self.assertEqual(b["url"], "")  # only web links survive
        self.assertEqual(len(self.n("SPY", self.now)), 2)  # the bot's text list comes from the same fetch

    def test_fallback_items_say_where_they_came_from(self):
        n = news.SymbolNews(lambda *a, **k: 1 / 0, {}, {}, lambda: ["Fed holds rates"], lambda *a, **k: None)
        got = n.items("SPY", self.now)
        self.assertTrue(got["fallback"]); self.assertEqual(got["items"][0]["source"], "Fed / SEC feed")

    def test_feed_refreshes_in_the_background_and_serves_what_it_has(self):
        feed = news.Feed(self.n, lambda: ["SPY", "QQQ"], now=lambda: self.now)
        first = feed.snapshot()
        self.assertEqual([m["symbol"] for m in first["markets"]], ["SPY", "QQQ"])
        for _ in range(100):
            if not feed.running: break
            time.sleep(0.02)
        second = feed.snapshot()
        self.assertEqual(len(second["markets"][0]["items"]), 2); self.assertEqual(second["sources"], ["Alpaca"]); self.assertFalse(second["busy"])
