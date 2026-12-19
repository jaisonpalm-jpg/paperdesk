import unittest
import guard, kalshi, predict, quickrule
from test_kalshi import BookBase, NOW, km


def fp(yes, no): return {"orderbook_fp": {"yes_dollars": [[f"{p:.4f}", f"{q:.2f}"] for p, q in yes], "no_dollars": [[f"{p:.4f}", f"{q:.2f}"] for p, q in no]}}


class AssessTests(unittest.TestCase):
    def test_reads_dollars_and_old_cents_and_rejects_non_books(self):
        self.assertEqual(guard.parse_book(fp([(0.48, 100)], [(0.50, 40)])), {"yes": [(0.48, 100.0)], "no": [(0.5, 40.0)]})
        old = guard.parse_book({"orderbook": {"yes": [[48, 100]], "no": [[50, 40]]}}); self.assertAlmostEqual(old["yes"][0][0], 0.48)
        self.assertIsNone(guard.parse_book({"markets": []})); self.assertEqual(guard.parse_book(fp([], [])), {"yes": [], "no": []})

    def test_buying_yes_lifts_asks_made_from_no_bids_and_averages_the_levels(self):
        b = guard.parse_book(fp([(0.48, 500)], [(0.50, 60), (0.49, 500)]))        # yes asks: 0.50 for 60, 0.51 for 500; best bid 0.48
        a = guard.assess(b, "YES", 25.0)
        self.assertTrue(a["ok"]); self.assertAlmostEqual(a["spread"], 0.02); self.assertAlmostEqual(a["price"], 0.50, 3)
        self.assertGreater(a["depth_usd"], 25)
        big = guard.assess(b, "YES", 40.0)                                         # 60 contracts at 0.50 is $30; the rest at 0.51
        self.assertTrue(big["ok"]); self.assertGreater(big["price"], 0.50); self.assertLess(big["price"], 0.51)

    def test_no_side_uses_yes_bids_as_asks(self):
        b = guard.parse_book(fp([(0.48, 200)], [(0.50, 200)]))
        a = guard.assess(b, "NO", 25.0); self.assertTrue(a["ok"]); self.assertAlmostEqual(a["price"], 0.52, 3); self.assertAlmostEqual(a["spread"], 0.02)

    def test_a_wide_spread_a_thin_top_of_book_and_an_empty_book_are_skipped(self):
        self.assertEqual(guard.assess(guard.parse_book(fp([(0.40, 500)], [(0.50, 500)])), "YES", 25.0)["reason"], "spread")      # ask 0.50, bid 0.40
        thin = guard.parse_book(fp([(0.49, 500)], [(0.50, 20), (0.45, 5000)]))                                                   # only $10 within a cent of the best ask
        self.assertEqual(guard.assess(thin, "YES", 25.0, max_spread=0.2)["reason"], "depth")
        self.assertEqual(guard.assess(guard.parse_book(fp([], [])), "YES", 25.0)["reason"], "empty")
        self.assertEqual(guard.assess(guard.parse_book(fp([], [(0.5, 500)])), "YES", 25.0)["reason"], "spread")                  # no bid at all

    def test_shrink_and_price_range(self):
        self.assertAlmostEqual(guard.shrink(0.80, 0.50, 0.65), 0.695); self.assertEqual(guard.shrink(0.8, 0.5, 1.0), 0.8); self.assertEqual(guard.shrink(0.8, 0.5, 0.0), 0.5)
        self.assertTrue(guard.price_ok(0.20, {})); self.assertTrue(guard.price_ok(1 - 0.80, {})); self.assertFalse(guard.price_ok(0.90, {})); self.assertFalse(guard.price_ok(0.15, {}))
        self.assertTrue(guard.price_ok(0.90, {"max_price": 0.95}))


class PlacementTests(BookBase, unittest.TestCase):
    """A crypto bet through the real guard: the fill price, the log fields, and the skips."""
    def setUp(self):
        super().setUp()
        self.p.book.db.execute("DELETE FROM bets"); self.p.book.put("rule", {"on": True}); self.p.book.put("rulelog", {})
        self.p.book.put("params", {"crypto": {"model_weight": 1.0, "min_price": 0.10, "max_edge": 0.40}})
        self.price = [100000.0]; self.book = fp([(0.50, 400)], [(0.48, 100), (0.40, 900)])              # yes ask 0.52, bid 0.50
        self.markets = [km("KXBTC15M-W-1", NOW + 600, floor_strike=100000.0, bid=0.49, ask=0.51)]
        inner = self.p.get_json
        self.p.get_json = lambda url, *a, **k: self.book if "/orderbook" in url else inner(url, *a, **k)
        self.p.prices = lambda sym: (self.price[0], self.t[0]) if sym == "BTC/USD" else None
        for i in range(60):
            self.t[0] = NOW - 900 + 15 * i; self.price[0] = 100000 * (1 + 0.0002 * (1 if i % 2 else -1)); self.p.sample(self.t[0])
        self.t[0] = NOW; self.price[0] = 100150.0

    def test_the_fill_is_the_books_price_and_the_log_says_what_it_saw(self):
        self.p.quick_tick(); bets = self.p.snapshot()["open"]
        self.assertEqual(len(bets), 1); b = bets[0]
        self.assertAlmostEqual(b["entry"], 0.52, 3)                                # the book's ask, not the feed's 0.51
        d = self.p.book.get("rulelog", {})[str(b["id"])]
        self.assertEqual(d["book_src"], "book"); self.assertAlmostEqual(d["spread_at_entry"], 0.02); self.assertGreater(d["book_depth_usd"], 25)
        self.assertEqual(d["fair"], d["p_adj"]); self.assertIn("p_model", d); self.assertIn("p_market", d)

    def test_a_wide_book_is_skipped_counted_and_looked_at_again_later(self):
        self.book = fp([(0.30, 400)], [(0.48, 400)])                               # bid 0.30, ask 0.52
        self.p.quick_tick(); self.assertEqual(self.p.snapshot()["open"], []); self.assertEqual(self.p.guard_skips["Rule"]["spread"], 1)
        self.book = fp([(0.50, 400)], [(0.48, 400)]); self.p.quick_tick(); self.assertEqual(self.p.snapshot()["open"], [])      # inside the one-minute wait
        self.t[0] = NOW + 61; self.p.quick_tick(); self.assertTrue(self.p.snapshot()["open"] or self.p.guard_skips["Rule"].get("wait") is None)

    def test_a_thin_book_is_skipped_and_an_unreadable_book_falls_back_to_the_feed_and_says_so(self):
        self.book = fp([(0.50, 400)], [(0.48, 10)])                                # $5 for sale
        self.p.quick_tick(); self.assertEqual(self.p.snapshot()["open"], []); self.assertEqual(self.p.guard_skips["Rule"]["depth"], 1)
        self.book = {"error": "nope"}; self.t[0] = NOW + 61; self.p.quick_tick()
        for b in self.p.snapshot()["open"]:
            self.assertEqual(self.p.book.get("rulelog", {})[str(b["id"])]["book_src"], "feed")


class ModelWeightTests(unittest.TestCase):
    def test_a_big_claimed_edge_shrinks_toward_the_market(self):
        m = kalshi.parse(km("KXBTC15M-W-1", NOW + 600, floor_strike=100000.0, bid=0.49, ask=0.51), "KXBTC15M", NOW)
        buf = [(NOW - 900 + 15 * i, 100000 * (1 + 0.0002 * (1 if i % 2 else -1))) for i in range(60)]
        full, mild = {}, {}
        a = quickrule.decide(m, 100150.0, buf, NOW, 0.035, {"model_weight": 1.0, "min_price": 0.1, "max_edge": 1.0, "min_edge": 0.0}, info=full)
        b = quickrule.decide(m, 100150.0, buf, NOW, 0.035, {"model_weight": 0.65, "min_price": 0.1, "max_edge": 1.0, "min_edge": 0.0}, info=mild)
        self.assertLess(b[2], a[2]); self.assertAlmostEqual(mild["p_adj"], 0.65 * full["p_model"] + 0.35 * m["yes"], 3); self.assertEqual(mild["p_model"], full["p_model"])

    def test_extreme_prices_are_outside_the_default_range(self):
        m = kalshi.parse(km("KXBTC15M-W-1", NOW + 600, floor_strike=100000.0, bid=0.89, ask=0.91), "KXBTC15M", NOW)
        buf = [(NOW - 900 + 15 * i, 100000 * (1 + 0.0002 * (1 if i % 2 else -1))) for i in range(60)]
        w = {}
        self.assertIsNone(quickrule.decide(m, 100150.0, buf, NOW, 0.035, {"model_weight": 1.0, "max_edge": 1.0, "min_edge": 0.0}, why=w)); self.assertEqual(w["reason"], "price")


def row(won, p_model, p_market, pnl=None, **k):
    return {"won": won, "fair": p_model, "p_model": p_model, "p_market": p_market, "pnl": (10.0 if won else -25.0) if pnl is None else pnl, **k}


class BrierTests(unittest.TestCase):
    def test_scores_use_the_raw_model_and_the_markets_price_at_entry(self):
        rows = [row(True, 0.9, 0.6), row(False, 0.9, 0.6)]
        s = guard.scores(rows)
        self.assertEqual(s["n"], 2); self.assertAlmostEqual(s["rule"], (0.01 + 0.81) / 2, 4); self.assertAlmostEqual(s["market"], (0.16 + 0.36) / 2, 4)
        old = guard.scores([{"won": True, "fair": 0.7, "price": 0.5, "pnl": 1}]); self.assertAlmostEqual(old["rule"], 0.09); self.assertAlmostEqual(old["market"], 0.25)   # an older bet: the price it paid stands in for the market
        self.assertIsNone(guard.scores([])["rule"])

    def test_the_breaker_needs_twenty_and_trips_on_calibration_or_on_a_drawdown(self):
        good = [row(i % 2 == 0, 0.5, 0.5, pnl=10.0 if i % 2 == 0 else -10.0) for i in range(20)]
        self.assertEqual(guard.breaker(good[:19], 25.0), "")
        self.assertEqual(guard.breaker(good, 25.0), "")
        over = [row(i % 4 == 0, 0.9, 0.3, pnl=0.0) for i in range(20)]                    # sure of itself and wrong, while the market was nearer
        self.assertIn("Brier", guard.breaker(over, 25.0))
        slide = [row(True, 0.5, 0.5, pnl=10.0)] * 10 + [row(False, 0.5, 0.5, pnl=-14.0)] * 10      # up 100, then down 140 from the peak: over 5 bets (125)
        self.assertIn("fell $140", guard.breaker(slide, 25.0))
        mild = [row(True, 0.5, 0.5, pnl=10.0)] * 10 + [row(False, 0.5, 0.5, pnl=-10.0)] * 10
        self.assertEqual(guard.breaker(mild, 25.0), "")


class PauseTests(BookBase, unittest.TestCase):
    def add(self, n, p_model, p_market, win_every, base=3 * 86400, pad=True, version=predict.RULE_VERSION["crypto"]):
        log = self.p.book.get("rulelog", {})
        if pad: self.add(12, 0.5, 0.5, 1, base=5 * 86400, pad=False, version=version)                 # a long, fine record behind it: the older pause rules only look at short or same-day trouble
        for i in range(n):
            won = i % win_every == 0
            cur = self.p.book.db.execute("INSERT INTO bets (market, question, side, shares, cost, entry, opened, end, status, closed, payout, why, url) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                         (f"K:KXBTC15M-X-{i}", "q", "YES", 50.0, 25.0, 0.5, NOW - 5000 + i, NOW - 4000 + i, "won" if won else "lost", NOW - base + i, 50.0 if won else 0.0, "Rule: x", ""))
            log[str(cur.lastrowid)] = {"fair": p_model, "p_model": p_model, "p_market": p_market, "edge": 0.1, "left": 600, **({"rule_version": version} if version else {})}
        self.p.book.db.commit(); self.p.book.put("rulelog", log)

    def test_twenty_overconfident_bets_pause_the_rule_and_a_switch_back_on_starts_fresh(self):
        self.add(20, 0.95, 0.4, 4)                                  # one in four won: the rule said 95%, the market said 40%
        st = self.p.rule_state()
        self.assertTrue(self.p.check_pause("crypto", "rule", "Rule", st, NOW)); self.assertFalse(self.p.rule_state()["on"]); self.assertIn("Brier", self.p.rule_state()["paused"])
        self.p.set_rule(True); self.assertFalse(self.p.check_pause("crypto", "rule", "Rule", self.p.rule_state(), NOW + 1))      # only bets settled after the switch count
        r = self.p.rule_record("Rule"); self.assertEqual(r["brier"]["n"], 20); self.assertGreater(r["brier"]["rule"], r["brier"]["market"])

    def test_a_well_calibrated_rule_is_not_paused_and_under_ten_shows_no_score(self):
        self.add(20, 0.5, 0.5, 2)
        self.assertFalse(self.p.check_pause("crypto", "rule", "Rule", self.p.rule_state(), NOW)); self.assertEqual(self.p.rule_record("Rule")["brier"]["n"], 20)
        self.p.book.db.execute("DELETE FROM bets"); self.add(9, 0.5, 0.5, 2, pad=False); self.assertIsNone(self.p.rule_record("Rule")["brier"])

    def test_older_bets_count_as_version_one_and_stay_out_of_the_current_scores(self):
        self.add(20, 0.95, 0.4, 4, version=None)                      # placed before bets were stamped
        self.assertFalse(self.p.check_pause("crypto", "rule", "Rule", self.p.rule_state(), NOW))
        r = self.p.rule_record("Rule"); self.assertEqual(set(r["versions"]), {"crypto-v1"}); self.assertIsNone(r["brier"])
        self.add(12, 0.6, 0.5, 1, pad=False)
        r = self.p.rule_record("Rule"); self.assertEqual(r["versions"][predict.RULE_VERSION["crypto"]]["n"], 12); self.assertEqual(r["versions"]["crypto-v1"]["n"], 32)
        self.assertEqual({t["rule_version"] for t in self.p.trades("crypto")}, {"crypto-v1", predict.RULE_VERSION["crypto"]})


class ReviewStatsTests(unittest.TestCase):
    def test_the_review_text_carries_brier_spread_expiry_and_stacking(self):
        import tuning
        rows = [row(i % 3 == 0, 0.7, 0.55, closed=i, cost=25.0, price=0.55, edge=0.12, left=300 + 60 * i, spread_at_entry=0.02 + 0.01 * (i % 3), event=f"BTC|{i // 2}") for i in range(12)]
        text = tuning.stats(rows)
        for want in ("Overall Brier score", "the market's own price at entry", "Average order-book spread at entry", "Same-event stacking: 6 of 6 events had more than one bet", "time to expiry", "Brier rule"): self.assertIn(want, text)
        self.assertIn("structural leak", tuning.REVIEW)


if __name__ == "__main__": unittest.main()
