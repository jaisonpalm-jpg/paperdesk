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


class BookBase:
    def setUp(self):
        self.t = [NOW]; self.markets = [km("KXBTC15M-W-1", NOW + 600)]
        def get(url):
            if "kalshi" in url: return {"markets": [m for m in self.markets if ("tickers=" not in url) or m["ticker"] in url]} if "series_ticker=KXBTC15M" in url or "tickers=" in url else {"markets": []}
            return []
        self.p = Predict(Book(os.path.join(tempfile.mkdtemp(), "p.db")), get, None, now=lambda: self.t[0], log=lambda *a, **k: None); self.p.tick(); self.p.quick_tick()

class BookTests(BookBase, unittest.TestCase):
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

    def test_the_team_does_not_estimate_quick_markets_and_has_no_chart_without_a_price_source(self):
        self.assertIn("does not estimate", self.p.act({"a": "ask", "id": "K:KXBTC15M-W-1"})["error"])
        self.assertIn("No live price chart", self.p.history("K:KXBTC15M-W-1", "1d")["error"])


if __name__ == "__main__":
    unittest.main()


import quickrule


class RuleMathTests(unittest.TestCase):
    def walk(self, step, n=60, start=100000.0):
        return [(NOW - 15 * (n - i), start * (1 + step * (1 if i % 2 else -1))) for i in range(n)]

    def test_volatility_needs_enough_clean_samples(self):
        self.assertIsNone(quickrule.per_second_vol(self.walk(0.0005, 10)))
        v = quickrule.per_second_vol(self.walk(0.0005)); self.assertTrue(0 < v < 0.001)
        gappy = [(NOW + i * 600, 100.0 + i) for i in range(60)]; self.assertIsNone(quickrule.per_second_vol(gappy))   # every gap too long to use

    def test_fair_chance_moves_with_distance_and_time(self):
        v = 0.0002
        self.assertAlmostEqual(quickrule.fair_yes(100000, 100000, 600, v), 0.5, 2)
        self.assertGreater(quickrule.fair_yes(100500, 100000, 600, v), 0.8); self.assertLess(quickrule.fair_yes(99500, 100000, 600, v), 0.2)
        self.assertGreater(quickrule.fair_yes(100200, 100000, 60, v), quickrule.fair_yes(100200, 100000, 600, v))     # less time left, more certain
        self.assertIsNone(quickrule.fair_yes(100, 100, 0, v)); self.assertIsNone(quickrule.fair_yes(100, 100, 60, None))

    def mkt(self, **kw):
        m = {"end": NOW + 600, "strike": 100000.0, "yes": 0.50, "bid": 0.49, "ask": 0.51}; m.update(kw); return m

    def test_decide_bets_only_a_clear_gap_after_the_fee_and_ignores_wild_ones(self):
        s = self.walk(0.0002)
        call = quickrule.decide(self.mkt(), 100150, s, NOW, 0.035); self.assertEqual(call[0], "YES"); self.assertGreaterEqual(call[2], quickrule.MIN_EDGE)
        self.assertEqual(quickrule.decide(self.mkt(), 99850, s, NOW, 0.035)[0], "NO")
        self.assertIsNone(quickrule.decide(self.mkt(), 100000, s, NOW, 0.035))                         # a coin flip priced as one
        self.assertIsNone(quickrule.decide(self.mkt(yes=0.10, bid=0.09, ask=0.11), 100150, s, NOW, 0.035))   # too far from the market: skip
        self.assertIsNone(quickrule.decide(self.mkt(end=NOW + 60), 100150, s, NOW, 0.035))            # too close to the end
        self.assertIsNone(quickrule.decide(self.mkt(strike=None), 100150, s, NOW, 0.035))


class RuleBettorTests(BookBase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.price = [100000.0]
        self.markets = [km("KXBTC15M-W-1", NOW + 600, floor_strike=100000.0, bid=0.49, ask=0.51), km("KXBTC15M-W-2", NOW + 1500, floor_strike=100000.0, bid=0.49, ask=0.51)]
        self.p.prices = lambda sym: (self.price[0], self.t[0]) if sym == "BTC/USD" else None
        for i in range(60):                                            # a warm-up of 15 second samples
            self.t[0] = NOW - 900 + 15 * i; self.price[0] = 100000 * (1 + 0.0002 * (1 if i % 2 else -1)); self.p.sample(self.t[0])
        self.p.book.put("params", {"crypto": {"model_weight": 1.0, "min_price": 0.10, **({"max_edge": 0.40} if self.cap_off else {})}})   # the betting machinery alone: no leaning toward the market, the old price floor, the edge cap off when asked
        self.t[0] = NOW; self.price[0] = 100150.0; self.p.quick_tick()

    cap_off = True

    def test_it_bets_the_clear_gap_once_with_a_labelled_reason_and_the_higher_fee(self):
        s = self.p.snapshot(); bets = s["open"]
        self.assertTrue(len(bets) >= 1 and all(b["why"].startswith("Rule") for b in bets)); self.assertEqual(bets[0]["side"], "YES"); self.assertEqual(bets[0]["cost"], quickrule.STAKE)
        self.assertAlmostEqual(bets[0]["shares"], 25 * (1 - 0.035) / 0.51, 3)
        n = len(bets); self.p.quick_tick(); self.assertEqual(len(self.p.snapshot()["open"]), n)       # never the same market twice

    def test_off_switch_cap_and_no_samples(self):
        self.p.book.db.execute("DELETE FROM bets"); self.p.book.put("rule", {"on": False}); self.p.quick_tick(); self.assertEqual(self.p.snapshot()["open"], [])
        self.p.act({"a": "rule_on", "on": True}); self.p.samples.clear(); self.p.quick_tick(); self.assertEqual(self.p.snapshot()["open"], [])      # no live price history: no bets
        self.assertEqual(self.p.act({"a": "rule_on", "on": False})["on"], False)

    def test_record_counts_only_settled_rule_bets(self):
        self.t[0] = NOW + 1000; self.markets = [km("KXBTC15M-W-1", NOW + 600, result="yes", status="finalized", floor_strike=100000.0), km("KXBTC15M-W-2", NOW + 1500, result="yes", status="finalized", floor_strike=100000.0)]
        self.p.quick_tick(); r = self.p.snapshot()["rule"]; self.assertEqual((r["on"], r["record"]["n"], r["record"]["won"]), (True, 2, 2)); self.assertGreater(r["record"]["pnl"], 0); self.assertIn("Too early", r["record"]["verdict"])


class LadderTests(BookBase, unittest.TestCase):
    """Three strikes of one coin at one expiry all ride on the same price move: only the best edge is bet, unless the setting allows more."""
    def build(self, per=None):
        self.price = [100000.0]
        self.markets = [km(f"KXBTC15M-W-{k}", NOW + 600, floor_strike=s, bid=0.49, ask=0.51) for k, s in enumerate((99990.0, 100000.0, 100010.0))] + [km("KXBTC15M-W-L", NOW + 1500, floor_strike=100000.0, bid=0.49, ask=0.51)]
        self.p.prices = lambda sym: (self.price[0], self.t[0]) if sym == "BTC/USD" else None
        for i in range(60):
            self.t[0] = NOW - 900 + 15 * i; self.price[0] = 100000 * (1 + 0.0002 * (1 if i % 2 else -1)); self.p.sample(self.t[0])
        self.p.book.put("params", {"crypto": {"max_edge": 0.40, "model_weight": 1.0, "min_price": 0.10, **({"max_bets_per_event": per} if per else {})}})
        self.t[0] = NOW; self.price[0] = 100150.0; self.p.quick_tick()
        return [b for b in self.p.snapshot()["open"] if b["why"].startswith("Rule")]

    def test_one_bet_per_coin_and_expiry_and_it_is_the_strongest(self):
        mine = self.build()
        self.assertEqual([b["market"] for b in mine], ["K:KXBTC15M-W-0"])           # two strikes clear the bar at that expiry; the lowest has the biggest edge, so it alone is bet
        n = len(mine); self.p.quick_tick(); self.assertEqual(len([b for b in self.p.snapshot()["open"] if b["why"].startswith("Rule")]), n)
        self.assertEqual(self.p.params("crypto")["max_bets_per_event"], 1)

    def test_the_setting_can_allow_more_inside_its_limits(self):
        self.assertEqual(sorted(b["market"] for b in self.build(per=3)), ["K:KXBTC15M-W-0", "K:KXBTC15M-W-1"])      # both strikes that clear the bar
        import tuning
        self.assertEqual(tuning.merged("crypto", {"max_bets_per_event": 9})["max_bets_per_event"], 1)


class CoinChartTests(BookBase, unittest.TestCase):
    def test_chart_is_the_coins_last_hour_with_the_strike_and_a_live_point(self):
        self.p.candles = lambda sym: [[NOW - 3600 + 60 * i, 0, 0, 0, 73000 + i] for i in range(60)]
        self.p.prices = lambda sym: (73100.0, NOW)
        out = self.p.history("K:KXBTC15M-W-1", "1h")
        self.assertEqual((out["error"], out["asset"], out["strike"], len(out["points"])), ("", "Bitcoin", 73473.31, 61)); self.assertEqual(out["points"][-1], [int(NOW), 73100.0])
        self.p.candles = lambda sym: (_ for _ in ()).throw(OSError("down")); self.t[0] += 60
        self.assertIn("Could not load", self.p.history("K:KXBTC15M-W-1", "1h")["error"])
        self.p.candles = None; self.assertIn("No live price chart", self.p.history("K:KXBTC15M-W-1", "1h")["error"]); self.assertIn("not in the list", self.p.history("K:nope", "1h")["error"])


class EdgeCapTests(RuleBettorTests):
    """The crypto rule skips bets whose edge is over 15% and settles them on the side, to show whether the cap pays."""
    cap_off = False
    test_it_bets_the_clear_gap_once_with_a_labelled_reason_and_the_higher_fee = None
    test_off_switch_cap_and_no_samples = None
    test_record_counts_only_settled_rule_bets = None

    def test_a_too_good_edge_is_skipped_logged_and_settled(self):
        log = self.p.book.get("edgeskips", [])
        self.assertTrue(log, "expected a skipped bet"); x = log[0]
        self.assertGreater(x["edge"], 0.15); self.assertIsNone(x["won"])
        self.assertFalse(any(b["market"] == x["id"] for b in self.p.snapshot()["open"]))
        n = len(self.p.snapshot()["open"]); self.p.quick_tick(); self.assertEqual(len(self.p.book.get("edgeskips", [])), len(log))   # once per market
        self.t[0] = NOW + 2000
        self.assertEqual(x["side"], "YES")                                   # price above the strike, close to the end: the rule was sure of yes
        self.markets = [km(x["id"][len(kalshi.PREFIX):], NOW + 600, result="no", status="finalized", floor_strike=100000.0)]
        self.p.edge_at = 0; self.p.edge_resolve(self.t[0])
        x = self.p.book.get("edgeskips", [])[0]
        self.assertEqual((x["won"], x["pnl"]), (False, -25.0))
        st = self.p.snapshot()["edgecap"]
        self.assertEqual((st["cap"], st["n"], st["resolved"]), (0.15, len(log), 1))

    def test_the_cap_is_a_setting_inside_its_limits(self):
        import tuning
        self.assertEqual(tuning.merged("crypto", {})["max_edge"], 0.15)
        self.assertEqual(tuning.merged("crypto", {"max_edge": 0.9})["max_edge"], 0.15)
        self.assertNotIn("max_edge", tuning.merged("stocks", {}))
