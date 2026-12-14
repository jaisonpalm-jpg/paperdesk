import unittest
import news
from news import SymbolNews

NOW = 2_000_000_000.0
def rfc(t): return __import__("email.utils").utils.formatdate(t, usegmt=True)
def rss(*items):
    body = "".join(f"<item><title>{t}</title><link>https://x.test/{i}</link><pubDate>{rfc(w)}</pubDate><description>{d}</description></item>" for i, (t, w, d) in enumerate(items))
    return f"<?xml version='1.0'?><rss version='2.0'><channel><title>f</title>{body}</channel></rss>".encode()

CRYPTO1 = rss(("Strategy buys 500 BTC", NOW - 600, ""), ("Solana fees drop", NOW - 700, ""), ("Ether staking &amp; rewards", NOW - 800, "<p>ETH</p>"))
CRYPTO2 = rss(("Bitcoin ETFs draw $571M inflows", NOW - 900, ""))
MARKET = rss(("Jobless claims fall", NOW - 300, ""), ("Apple shares slip", NOW - 400, "AAPL fell"), ("Oil rises", NOW - 500, ""))
FED = rss(("Federal Reserve issues FOMC statement", NOW - 3600, ""), ("Old statement", NOW - 10 * 86400, ""))


class FreeFeedTests(unittest.TestCase):
    def make(self, fail=(), fallback=None):
        self.calls, self.logs = [], []
        replies = {"decrypt": CRYPTO1, "cointelegraph": CRYPTO2, "dowjones": MARKET, "federalreserve": FED}
        def raw(url):
            self.calls.append(url)
            for k, v in replies.items():
                if k in url:
                    if k in fail: raise OSError("blocked")
                    return v
            raise AssertionError(url)
        return SymbolNews(lambda *a, **k: 1 / 0, {}, None, fallback, self.logs.append, get_raw=raw)

    def test_off_without_a_fetcher_and_listed_as_sources_with_one(self):
        self.assertEqual(SymbolNews(None, {}, None).sources(), [])
        self.assertIn("Decrypt", self.make().sources())

    def test_a_coin_gets_only_stories_about_it_plus_fed_policy(self):
        heads = self.make()("BTC/USD", NOW)
        self.assertTrue(any("Strategy buys 500 BTC (Decrypt" in h for h in heads)); self.assertTrue(any("Bitcoin ETFs" in h for h in heads))
        self.assertTrue(any("FOMC statement" in h for h in heads)); self.assertFalse(any("Solana" in h or "Jobless" in h or "Old statement" in h for h in heads))
        self.assertTrue(any("Ether staking & rewards" in h for h in self.make()("ETH/USD", NOW)))

    def test_index_funds_get_the_latest_market_news_and_single_stocks_only_their_own(self):
        spy = self.make()("SPY", NOW); self.assertTrue(any("Jobless claims fall (MarketWatch" in h for h in spy)); self.assertFalse(any("Decrypt" in h for h in spy))
        aapl = self.make()("AAPL", NOW); self.assertTrue(any("Apple shares slip" in h for h in aapl)); self.assertFalse(any("Oil rises" in h for h in aapl))

    def test_feeds_are_shared_between_markets_and_fetched_every_ten_minutes(self):
        n = self.make(); n("BTC/USD", NOW); n("ETH/USD", NOW); first = len(self.calls)
        self.assertEqual(first, 4)                                    # every feed once (MarketWatch filtered to the coin)
        n("BTC/USD", NOW + 700); self.assertEqual(len(self.calls), 8)

    def test_rows_have_times_and_links_for_the_news_tab_and_the_veto(self):
        rows = self.make().items("BTC/USD", NOW)["items"]
        self.assertTrue(all(r["t"] and r["url"].startswith("https://") for r in rows))

    def test_a_broken_feed_is_logged_once_and_the_others_carry_on(self):
        n = self.make(fail=("decrypt",)); heads = n("BTC/USD", NOW)
        self.assertTrue(any("Bitcoin ETFs" in h for h in heads)); self.assertEqual(sum("Decrypt" in l for l in self.logs), 1)
        n("BTC/USD", NOW + 700); self.assertEqual(sum("Decrypt" in l for l in self.logs), 1)

    def test_when_every_feed_is_empty_or_broken_the_fed_sec_fallback_still_shows(self):
        n = self.make(fail=("decrypt", "cointelegraph", "federalreserve"), fallback=lambda: ["SEC charges someone"])
        self.assertEqual(n("BTC/USD", NOW), ["SEC charges someone"])

    def test_bad_xml_is_a_logged_failure_not_a_crash(self):
        n = self.make(); n.get_raw = lambda url: b"<html>not a feed"
        self.assertEqual(n.free("BTC/USD", NOW), []); self.assertTrue(self.logs)


if __name__ == "__main__":
    unittest.main()
