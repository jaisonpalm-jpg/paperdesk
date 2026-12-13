import os, tempfile, unittest

import kalshi
from predict import Book, Predict, QMIN_LEFT

NOW = 1_800_000_000.0
ISO = lambda t: __import__("datetime").datetime.fromtimestamp(t, __import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def km(ticker, end, bid=0.48, ask=0.52, **kw):
    d = {"ticker": ticker, "status": "active", "close_time": ISO(end), "floor_strike": 73473.31, "strike_type": "greater",
         "yes_bid_dollars": str(bid), "yes_ask_dollars": str(ask), "last_price_dollars": "0.50", "volume_24h_fp": "120000.00", "open_interest_fp": "9000.00", "result": ""}
    d.update(kw)
    return d


class ParseTests(unittest.TestCase):
    def test_a_15_minute_market_becomes_a_plain_market(self):
        m = kalshi.parse(km("KXBTC15M-26DEC131545-45", NOW + 600), "KXBTC15M", NOW)
        self.assertEqual((m["id"], m["src"], m["kind"], m["closed"]), ("K:KXBTC15M-26DEC131545-45", "kalshi", "15 min", False))
        self.assertAlmostEqual(m["yes"], 0.5); self.assertEqual((m["bid"], m["ask"]), (0.48, 0.52)); self.assertIn("Bitcoin above $73,473.31", m["question"])

    def test_old_cent_fields_and_missing_quotes(self):
        raw = km("KXETH15M-X-1", NOW + 600); [raw.pop(k) for k in ("yes_bid_dollars", "yes_ask_dollars", "last_price_dollars")]
        raw.update(yes_bid=40, yes_ask=44); m = kalshi.parse(raw, "KXETH15M", NOW); self.assertAlmostEqual(m["yes"], 0.42)
        raw.pop("yes_bid"); raw.pop("yes_ask"); self.assertIsNone(kalshi.parse(raw, "KXETH15M", NOW))

    def test_results_closed_and_unusable_markets(self):
        won = kalshi.parse(km("KXBTC15M-A-1", NOW - 5, result="yes", status="finalized"), "KXBTC15M", NOW); self.assertEqual((won["closed"], won["yes"]), (True, 1.0))
        lost = kalshi.parse(km("KXBTC15M-A-2", NOW - 5, result="no", status="finalized"), "KXBTC15M", NOW); self.assertEqual((lost["closed"], lost["yes"]), (True, 0.0))
        waiting = kalshi.parse(km("KXBTC15M-A-3", NOW - 5), "KXBTC15M", NOW); self.assertTrue(waiting["closed"])
        for bad in (km("KXBTC15M-A-4", NOW + 9, strike_type="between"), km("KXBTC15M-A-5", NOW + 9, floor_strike=None), km("bad ticker!", NOW + 9), "x", None):
            self.assertIsNone(kalshi.parse(bad, "KXBTC15M", NOW))
        self.assertIsNone(kalshi.parse(km("KXOTHER-1", NOW + 9), "KXOTHER", NOW))

    def test_fetch_quick_keeps_the_nearest_windows_and_survives_a_down_series(self):
        seen = []
        def get(url):
            seen.append(url)
            if "KXETH15M" in url: raise OSError("down")
            if "series_ticker=KXBTC15M" in url: return {"markets": [km(f"KXBTC15M-W-{i}", NOW + 900 * i) for i in (3, 1, 2)]}
            if "series_ticker=KXBTCD" in url: return {"markets": [km("KXBTCD-D-A", NOW + 7200, bid=0.1, ask=0.12), km("KXBTCD-D-B", NOW + 7200, bid=0.49, ask=0.51), km("KXBTCD-D-C", NOW + 90000, bid=0.5, ask=0.52)]}
            return {"markets": []}
        got = kalshi.fetch_quick(get, NOW); ids = [m["id"] for m in got]
        self.assertEqual(ids[:2], ["K:KXBTC15M-W-1", "K:KXBTC15M-W-2"]); self.assertIn("K:KXBTCD-D-B", ids); self.assertNotIn("K:KXBTCD-D-C", ids)   # soonest event only, closest to 50% first
        self.assertEqual(ids.index("K:KXBTCD-D-B") < ids.index("K:KXBTCD-D-A"), True)

    def test_fetch_by_ticker_only_asks_for_kalshi_ids(self):
        urls = []
        def get(url): urls.append(url); return {"markets": [km("KXBTC15M-W-1", NOW - 5, result="yes", status="finalized")]}
        out = kalshi.fetch_tickers(get, ["K:KXBTC15M-W-1", "123456"], NOW)
        self.assertEqual(list(out), ["K:KXBTC15M-W-1"]); self.assertEqual(len(urls), 1); self.assertIn("tickers=KXBTC15M-W-1", urls[0]); self.assertEqual(kalshi.fetch_tickers(get, ["123"], NOW), {})


class BookTests(unittest.TestCase):
    def setUp(self):
        self.t = [NOW]; self.markets = [km("KXBTC15M-W-1", NOW + 600)]
        def get(url):
            if "kalshi" in url: return {"markets": [m for m in self.markets if ("tickers=" not in url) or m["ticker"] in url]} if "series_ticker=KXBTC15M" in url or "tickers=" in url else {"markets": []}
            return []
        self.p = Predict(Book(os.path.join(tempfile.mkdtemp(), "p.db")), get, None, now=lambda: self.t[0], log=lambda *a, **k: None); self.p.tick(); self.p.quick_tick()

    def test_quick_market_is_listed_and_can_be_bought_with_a_short_clock(self):
        s = self.p.snapshot(); self.assertEqual([m["id"] for m in s["quick"]], ["K:KXBTC15M-W-1"]); self.assertTrue(s["quick_fresh"])
        r = self.p.act({"a": "buy", "id": "K:KXBTC15M-W-1", "side": "YES", "stake": 50}); self.assertEqual((r["error"], r["verdict"]), ("", "Filled on paper"))
        self.t[0] += 70; self.assertIn("stale", self.p.act({"a": "buy", "id": "K:KXBTC15M-W-1", "side": "NO", "stake": 50})["verdict"])   # older than a minute: no new bets
        self.p.quick_tick(); self.t[0] = NOW + 600 - QMIN_LEFT + 5
        self.p.quick_tick(); self.assertIn("about to close", self.p.act({"a": "buy", "id": "K:KXBTC15M-W-1", "side": "NO", "stake": 50})["verdict"])

    def test_bet_settles_when_kalshi_posts_the_result_and_other_markets_are_untouched(self):
        self.p.act({"a": "buy", "id": "K:KXBTC15M-W-1", "side": "YES", "stake": 50}); cash = self.p.book.get("cash", 0)
        self.t[0] = NOW + 1000; self.markets = [km("KXBTC15M-W-1", NOW + 600, result="yes", status="finalized")]; self.p.quick_tick()
        s = self.p.snapshot(); self.assertEqual((s["open"], s["history"][0]["status"]), ([], "won")); self.assertGreater(self.p.book.get("cash", 0), cash)

    def test_the_team_does_not_estimate_quick_markets_and_there_is_no_chart(self):
        self.assertIn("does not estimate", self.p.act({"a": "ask", "id": "K:KXBTC15M-W-1"})["error"])
        self.assertIn("no price history", self.p.history("K:KXBTC15M-W-1", "1d")["error"])


if __name__ == "__main__":
    unittest.main()
