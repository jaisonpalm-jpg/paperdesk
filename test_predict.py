import json, os, tempfile, time, unittest
from urllib.parse import parse_qs, urlsplit

import predict
from predict import Book, Predict, parse_market, fetch_top, fetch_ids, LIMITS, START
import test_agents

NOW = 1_800_000_000.0


def raw(i, yes=0.60, **kw):
    d = {"id": str(i), "question": f"Will thing {i} happen?", "outcomes": '["Yes", "No"]', "outcomePrices": f'["{yes}", "{round(1 - yes, 4)}"]',
         "volume24hr": 50_000, "liquidityNum": 20_000, "endDate": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW + 10 * 86400)),
         "active": True, "closed": False, "acceptingOrders": True, "bestBid": yes - 0.01, "bestAsk": yes + 0.01, "events": [{"slug": f"event-{i}"}]}
    d.update(kw)
    return d


def mk(i=1, yes=0.60, **kw):
    return parse_market(raw(i, yes, **kw))


class ParseTests(unittest.TestCase):
    def test_reads_json_string_fields_and_builds_a_link(self):
        m = mk(7, 0.62)
        self.assertEqual((m["id"], m["yes"], m["bid"], m["ask"], m["volume24h"]), ("7", 0.62, 0.61, 0.63, 50000.0))
        self.assertEqual(m["url"], "https://polymarket.com/event/event-7"); self.assertAlmostEqual(m["end"], NOW + 864000, delta=1)

    def test_lists_work_too_and_missing_quotes_get_a_default_spread(self):
        m = parse_market(raw(1, 0.5, outcomes=["Yes", "No"], outcomePrices=["0.5", "0.5"], bestBid=None, bestAsk=None))
        self.assertEqual((round(m["bid"], 2), round(m["ask"], 2)), (0.49, 0.51))

    def test_only_simple_yes_no_markets(self):
        for bad in ({"outcomes": '["Up","Down"]'}, {"outcomes": "junk"}, {"outcomePrices": '["x","y"]'}, {"outcomePrices": '["0.5"]'}, {"id": None}):
            self.assertIsNone(parse_market(raw(1, **bad)), bad)
        self.assertIsNone(parse_market("nope"))

    def test_html_in_a_question_is_removed(self):
        self.assertEqual(mk(1, question="Will <b>X</b> win?")["question"], "Will bX/b win?")


class GateTests(unittest.TestCase):
    def setUp(self):
        self.b = Book(":memory:")

    def verdict(self, m, side="YES", stake=100, **kw):
        return self.b.buy(m, side, stake, NOW, **kw)["verdict"]

    def test_fill_arithmetic_yes_and_no(self):
        r = self.b.buy(mk(1, 0.60), "YES", 100, NOW)       # pays the ask, 0.61
        self.assertEqual(r["verdict"], "Filled on paper"); self.assertAlmostEqual(r["price"], 0.61); self.assertAlmostEqual(r["shares"], 100 * 0.99 / 0.61)
        self.assertAlmostEqual(self.b.get("cash", 0), START - 100)
        r = self.b.buy(mk(2, 0.60), "NO", 100, NOW)         # NO costs 1 - bid = 0.41
        self.assertAlmostEqual(r["price"], 0.41); self.assertAlmostEqual(r["shares"], 100 * 0.99 / 0.41)

    def test_each_rule_blocks(self):
        cases = [(dict(closed=True), "not open"), (dict(active=False), "not open"), (dict(acceptingOrders=False), "not open"),
                 (dict(volume24hr=100), "too little trading"), (dict(liquidityNum=10), "too little trading"),
                 (dict(endDate=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW + 600))), "within the hour")]
        for kw, text in cases:
            self.assertIn(text, self.verdict(mk(1, 0.6, **kw)), kw)
        self.assertIn("too close", self.verdict(mk(1, 0.97, bestBid=0.96, bestAsk=0.98)))
        self.assertIn("too close", self.verdict(mk(1, 0.03, bestBid=0.02, bestAsk=0.04)))
        self.assertIn("stale", self.verdict(mk(1), fresh=False))
        self.assertIn("over the max stake", self.verdict(mk(1), stake=LIMITS["max_stake"] + 1))
        for bad in (0, 0.5, -5, "x", None, float("nan")):
            self.assertIn("at least $1", self.verdict(mk(1), stake=bad))
        self.assertIn("pick YES or NO", self.verdict(mk(1), side="MAYBE"))
        self.assertEqual(self.b.get("cash", 0), START); self.assertEqual(self.b.bets("open"), [])  # nothing blocked ever costs money

    def test_per_market_and_total_caps_and_cash(self):
        for _ in range(2): self.assertEqual(self.verdict(mk(1), stake=250), "Filled on paper")
        self.assertIn("one market", self.verdict(mk(1), stake=100))                 # 500 is the cap for one market
        for i in range(2, 7): self.assertEqual(self.verdict(mk(i), stake=250), "Filled on paper")
        for i in range(7, 12): self.verdict(mk(i), stake=250)
        self.assertIn("open total", self.verdict(mk(99), stake=250))               # 3,000 open is the cap
        poor = Book(":memory:"); poor.put("cash", 50.0)
        self.assertIn("not enough cash", poor.buy(mk(1), "YES", 100, NOW)["verdict"])


class SettleTests(unittest.TestCase):
    def setUp(self):
        self.alerts = []
        self.b = Book(":memory:", alert=lambda *a: self.alerts.append(a))
        self.yes = self.b.buy(mk(1, 0.60), "YES", 100, NOW)
        self.no = self.b.buy(mk(1, 0.60), "NO", 100, NOW)
        self.other = self.b.buy(mk(2, 0.50), "YES", 100, NOW)

    def test_resolved_yes_pays_yes_and_not_no_and_leaves_other_markets_alone(self):
        n = self.b.settle(mk(1, 1.0, closed=True), NOW + 1)
        self.assertEqual(n, 2)
        by = {x["side"]: x for x in self.b.bets("done")}
        self.assertEqual((by["YES"]["status"], by["NO"]["status"]), ("won", "lost"))
        self.assertAlmostEqual(by["YES"]["payout"], self.yes["shares"]); self.assertEqual(by["NO"]["payout"], 0)
        self.assertAlmostEqual(self.b.get("cash", 0), START - 300 + self.yes["shares"])
        self.assertEqual(len(self.b.bets("open")), 1)
        self.assertEqual(sorted(a[1] for a in self.alerts), ["Prediction lost", "Prediction won"])

    def test_resolved_no_and_undecided_closed_markets(self):
        self.assertEqual(self.b.settle(mk(1, 0.0, closed=True), NOW), 2)
        self.assertEqual(self.b.settle(mk(2, 0.5, closed=True), NOW), 0)       # closed but not final: wait
        self.assertEqual(self.b.settle(mk(2, 1.0, closed=False), NOW), 0)      # final price but still open: wait
        self.assertEqual(len(self.b.bets("open")), 1)

    def test_settling_twice_pays_once(self):
        self.b.settle(mk(1, 1.0, closed=True), NOW); cash = self.b.get("cash", 0)
        self.assertEqual(self.b.settle(mk(1, 1.0, closed=True), NOW), 0); self.assertEqual(self.b.get("cash", 0), cash)

    def test_sell_pays_the_bid_less_the_fee_and_closes_the_bet(self):
        r = self.b.sell(self.yes["id"], mk(1, 0.70), NOW + 5)                # YES bid is 0.69
        self.assertAlmostEqual(r["price"], 0.69); self.assertAlmostEqual(r["payout"], self.yes["shares"] * 0.69 * 0.99)
        self.assertEqual(self.b.sell(self.yes["id"], mk(1, 0.70), NOW)["verdict"], "Blocked: that bet is not open.")
        r2 = self.b.sell(self.no["id"], mk(1, 0.70), NOW)                    # NO sells at 1 - ask = 0.29
        self.assertAlmostEqual(r2["price"], 0.29)

    def test_sell_refuses_stale_or_closed(self):
        self.assertIn("stale", self.b.sell(self.yes["id"], mk(1), NOW, fresh=False)["verdict"])
        self.assertIn("closed", self.b.sell(self.yes["id"], mk(1, 1.0, closed=True), NOW)["verdict"])


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.t = [NOW]; self.markets = [raw(i, 0.5 + i / 100, volume24hr=100_000 - i * 1000) for i in range(1, 6)]
        self.calls = []
        def get(url, body=None, headers=None):
            self.calls.append(url)
            if getattr(self, "down", False): raise OSError("offline")
            q = parse_qs(urlsplit(url).query)
            if "id" in q: return [m for m in self.markets if m["id"] in q["id"]] + getattr(self, "extra", [])
            return self.markets
        self.team, _ = test_agents.team()
        self.p = Predict(Book(":memory:"), get, self.team, now=lambda: self.t[0], log=lambda *a, **k: None)

    def test_feed_filters_sorts_and_caps(self):
        self.markets += [raw(50, 0.5, volume24hr=10), raw(51, 0.99, bestBid=.98, bestAsk=1), raw(52, 0.5, closed=True), raw(53, 0.5, outcomes='["A","B"]'),
                         raw(54, 0.5, endDate=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW + 60)))]
        self.p.tick(); ids = [m["id"] for m in self.p.snapshot()["markets"]]
        self.assertEqual(ids, ["1", "2", "3", "4", "5"])
        self.assertIn("volume_num_min", self.calls[0]); self.assertTrue(self.p.snapshot()["fresh"])

    def test_bet_through_the_service_then_settle_when_the_market_resolves(self):
        self.p.tick()
        r = self.p.act({"a": "buy", "id": "3", "side": "YES", "stake": 100}); self.assertEqual(r["verdict"], "Filled on paper")
        s = self.p.snapshot(); self.assertEqual(len(s["open"]), 1); self.assertEqual(s["markets"][2]["held"], "YES")
        self.assertAlmostEqual(s["cash"], START - 100); self.assertLess(s["equity"], START)  # marked at the bid, so slightly below cost
        self.markets[2] = raw(3, 1.0, closed=True); self.t[0] += 100; self.p.tick()
        s = self.p.snapshot(); self.assertEqual(s["open"], []); self.assertEqual(s["history"][0]["status"], "won"); self.assertGreater(s["pnl"], 0)

    def test_positions_outside_the_top_list_are_still_marked(self):
        self.p.tick(); self.p.act({"a": "buy", "id": "2", "side": "NO", "stake": 50})
        self.markets = [m for m in self.markets if m["id"] != "2"] + [raw(2, 0.30)]
        self.markets[-1]["volume24hr"] = 1                       # drops out of the list but the position still gets a quote by id
        self.t[0] += 100; self.p.tick(); s = self.p.snapshot()
        self.assertTrue(s["open"][0]["known"]); self.assertGreater(s["open"][0]["pnl"], 0)   # NO gained as YES fell

    def test_stale_odds_block_new_bets_and_the_failure_is_reported(self):
        self.p.tick(); self.down = True; self.t[0] += 700; self.p.tick()
        s = self.p.snapshot(); self.assertIn("Could not reach Polymarket", s["error"]); self.assertFalse(s["fresh"]); self.assertEqual(len(s["markets"]), 5)
        self.assertIn("stale", self.p.act({"a": "buy", "id": "1", "side": "YES", "stake": 10})["verdict"])
        self.down = False; self.t[0] += 10; self.p.tick(); self.assertEqual(self.p.snapshot()["error"], "")

    def test_unknown_market_and_actions(self):
        self.p.tick()
        self.assertIn("not in the list", self.p.act({"a": "buy", "id": "999", "side": "YES", "stake": 10})["error"])
        self.assertIn("Unknown", self.p.act({"a": "nope"})["error"]); self.assertIn("Unknown bet", self.p.act({"a": "sell", "bet": "x"})["error"])
        self.assertIn("not open", self.p.act({"a": "sell", "bet": 99})["verdict"])


class EstimateTests(unittest.TestCase):
    def setUp(self):
        self.t = [NOW]; self.say = ['{"probability": 0.62, "confidence": "medium", "reason": "Base rates favour yes.", "cited": "Fed holds rates (Reuters, 2026-12-14 14:00 UTC)"}']; self.seen = []
        def call(url, body, headers):
            self.seen.append(body["messages"])
            r = self.say[0]
            if isinstance(r, Exception): raise r
            return {"choices": [{"message": {"content": r}}], "usage": {"prompt_tokens": 500, "completion_tokens": 50}}
        self.team = test_agents.Team(":memory:", call, dict(test_agents.ENV), lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, None)
        self.p = Predict(Book(":memory:"), lambda *a, **k: [raw(1, 0.40)], self.team, now=lambda: self.t[0], log=lambda *a, **k: None); self.p.tick()

    def test_estimate_uses_the_forecast_prompt_costs_budget_and_is_remembered(self):
        r = self.p.act({"a": "ask", "id": "1"})
        self.assertEqual((r["error"], r["est"]["side"], r["est"]["p"]), ("", "YES", 0.62))
        system, user = self.seen[0][0]["content"], self.seen[0][1]["content"]
        self.assertIn("no internet access", system); self.assertNotIn("Desk Lead", system)
        self.assertIn("Market price of YES: 40%", user); self.assertIn("Will thing 1 happen?", user)
        self.assertGreater(self.team.spent(now=NOW), 0)
        again = self.p.act({"a": "ask", "id": "1"}); self.assertTrue(again["cached"]); self.assertEqual(len(self.seen), 1)  # tapping twice costs nothing
        self.assertEqual(self.p.snapshot()["markets"][0]["est"]["p"], 0.62)
        self.t[0] += 2000; self.p.act({"a": "ask", "id": "1"}); self.assertEqual(len(self.seen), 2)                          # asked again once it is old

    def test_refusals_cost_nothing(self):
        self.assertIn("not in the list", self.p.act({"a": "ask", "id": "9"})["error"])
        self.team.set_agent("lead", on=False); self.assertIn("Desk Lead", self.p.act({"a": "ask", "id": "1"})["error"])
        self.team.set_agent("lead", on=True); self.team.set_cap(0.0); self.assertIn("budget", self.p.act({"a": "ask", "id": "1"})["error"])
        off = Predict(Book(":memory:"), lambda *a, **k: [raw(1)], None, now=lambda: NOW, log=lambda *a, **k: None); off.tick()
        self.assertIn("Connect an AI model", off.act({"a": "ask", "id": "1"})["error"]); self.assertEqual(self.seen, [])

    def test_model_failures_and_garbage_are_reported_not_raised(self):
        self.say[0] = OSError("down"); self.assertIn("model call failed", self.p.act({"a": "ask", "id": "1"})["error"])
        self.say[0] = "I cannot say."; self.assertIn("could not be read", self.p.act({"a": "ask", "id": "1"})["error"])
        self.assertEqual(self.p.estimates(), {})

    def test_parse_suggests_a_side_only_with_real_edge_and_confidence(self):
        m = mk(1, 0.40)
        good = Predict.parse_estimate('Sure: {"probability": 0.62, "confidence": "medium", "reason": "<i>base rates</i>", "cited": "Jobs report beat forecasts (AP, 2026-12-14 13:30 UTC)"}', m, NOW)
        self.assertEqual((good["p"], good["side"], good["reason"]), (0.62, "YES", "ibase rates/i")); self.assertAlmostEqual(good["edge"], 0.22)
        self.assertEqual(Predict.parse_estimate('{"probability": 20, "confidence": "high", "reason": "x", "cited": "CPI release (BLS, 2026-12-14 13:30 UTC)"}', m, NOW)["side"], "NO")      # 20 means 20%
        self.assertIsNone(Predict.parse_estimate('{"probability": 0.45, "confidence": "high", "reason": "x", "cited": "CPI release (BLS, 2026-12-14 13:30 UTC)"}', m, NOW)["side"])         # inside the 10 point band
        self.assertIsNone(Predict.parse_estimate('{"probability": 0.9, "confidence": "low", "reason": "x", "cited": "CPI release (BLS, 2026-12-14 13:30 UTC)"}', m, NOW)["side"])           # low confidence never suggests
        self.assertEqual(Predict.parse_estimate('{"probability": 0.9, "confidence": "certain"}', m, NOW)["conf"], "low")
        for bad in ("no json", '{"probability": "x"}', '{"probability": 700}', "{"):
            self.assertIsNone(Predict.parse_estimate(bad, m, NOW), bad)


if __name__ == "__main__":
    unittest.main()



class ScanTests(EstimateTests):
    def setUp(self):
        super().setUp()
        self.p = Predict(Book(":memory:"), lambda *a, **k: [raw(i, 0.40, oneDayPriceChange=0.07 if i == 2 else 0) for i in range(1, 9)], self.team, now=lambda: self.t[0], log=lambda *a, **k: None); self.p.tick()

    def test_a_scan_estimates_a_few_busy_markets_once_then_waits(self):
        r = self.p.scan(); self.assertEqual((r["error"], r["done"]), ("", 5)); self.assertEqual(len(self.seen), 5)
        self.assertEqual(self.p.scan()["done"], 0)                                   # not due again yet
        self.t[0] += 3 * 3600 + 5; self.p.tick(); r = self.p.scan(); self.assertEqual(r["done"], 3)   # only the three it has not seen
        self.assertEqual(len(self.seen), 8)

    def test_daily_cap_off_switch_and_refusals(self):
        self.assertEqual(self.p.set_scan(False)["on"], False); self.assertEqual(self.p.scan()["done"], 0); self.assertEqual(self.seen, [])
        self.p.set_scan(True)
        import predict; old, predict.SCAN_DAY = predict.SCAN_DAY, 6
        try:
            self.p.scan(force=True); self.p.scan(force=True)
            self.assertEqual(len(self.seen), 6)                                      # stops at the daily cap
        finally: predict.SCAN_DAY = old
        self.team.set_agent("lead", on=False); self.assertIn("Desk Lead", self.p.scan(force=True)["error"])

    def test_snapshot_carries_scan_status_and_one_day_move(self):
        self.p.scan(); s = self.p.snapshot()
        self.assertEqual((s["scan"]["on"], s["scan"]["n"], s["scan"]["max"]), (True, 5, 20)); self.assertEqual(s["markets"][1]["move"], 0.07)

    def test_buttons_work_through_act(self):
        self.assertEqual(self.p.act({"a": "scan_now"})["done"], 5); self.assertEqual(self.p.act({"a": "scan_on", "on": False})["on"], False)



class RecordTests(EstimateTests):
    def setUp(self):
        super().setUp()
        self.mk_ = lambda i, yes, **kw: raw(i, yes, **kw)
        self.feed = [raw(i, 0.40, endDate="2033-06-01T00:00:00Z") for i in range(1, 5)]
        self.p = Predict(Book(":memory:"), lambda url, *a, **k: self.feed, self.team, now=lambda: self.t[0], log=lambda *a, **k: None); self.p.tick()

    def test_only_the_first_estimate_of_a_market_is_scored(self):
        self.p.act({"a": "ask", "id": "1"}); self.t[0] += 2000; self.say[0] = '{"probability": 0.10, "confidence": "high", "reason": "x", "cited": "CPI release (BLS, 2026-12-14 13:30 UTC)"}'; self.p.act({"a": "ask", "id": "1"})
        fc = self.p.book.get("forecasts", {}); self.assertEqual((len(fc), fc["1"]["p"], fc["1"]["yes"]), (1, 0.62, 0.40))

    def test_resolved_markets_are_scored_against_the_market_price(self):
        for i in (1, 2, 3, 4): self.p.act({"a": "ask", "id": str(i)})
        self.assertEqual(self.p.record()["verdict"], "Too early: 0 of 30 markets have resolved.")
        self.t[0] = 2_001_200_000   # an hour past every end date (1 June 2033)
        self.feed = [raw(1, 1.0, closed=True), raw(2, 0.0, closed=True), raw(3, 0.55, closed=True), raw(4, 0.4)]
        self.p.tick(); r = self.p.record()
        self.assertEqual((r["n"], r["pending"]), (2, 2))                              # 3 is closed but not final, 4 is still open
        self.assertAlmostEqual(r["team_err"], ((0.62 - 1) ** 2 + (0.62 - 0) ** 2) / 2, 3); self.assertAlmostEqual(r["market_err"], (0.6 ** 2 + 0.4 ** 2) / 2, 3)
        self.assertEqual((r["bets"], r["right"]), (2, 1)); self.assertLess(r["pnl"], 100)

    def test_verdict_needs_enough_results_and_a_real_edge(self):
        fc = {str(i): {"q": "q", "t": 1, "p": 0.8, "yes": 0.5, "conf": "high", "side": "YES", "end": 5, "out": 1} for i in range(30)}
        self.p.book.put("forecasts", fc); r = self.p.record(); self.assertIn("beaten the market", r["verdict"]); self.assertGreater(r["pnl"], 0)
        for f in fc.values(): f["out"] = 0
        self.p.book.put("forecasts", fc); self.assertIn("Not better", self.p.record()["verdict"])
        self.assertIn("record", self.p.snapshot())


class ApiTests(unittest.TestCase):
    def test_predict_and_news_routes_over_http(self):
        import threading, urllib.request, urllib.error
        import news as nm
        from desk import serve, Desk
        p = Predict(Book(":memory:"), lambda *a, **k: [raw(1, 0.5)], None, now=lambda: NOW, log=lambda *a, **k: None); p.tick()
        n = nm.SymbolNews(lambda *a, **k: {"news": []}, {}, {"k": "v"}, None, lambda *a, **k: None)
        feed = nm.Feed(n, lambda: ["SPY"])
        server = serve({"crypto": Desk(":memory:", symbols=["BTC/USD"])}, 0, feed=feed, predict=p)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        post = lambda body, hdr={"X-Desk": "1"}: urllib.request.urlopen(urllib.request.Request(base + "/api/predict", body if isinstance(body, bytes) else json.dumps(body).encode(), hdr, method="POST"))
        try:
            snap = json.load(urllib.request.urlopen(base + "/api/predict"))
            self.assertEqual((snap["cash"], len(snap["markets"]), snap["team_ready"]), (START, 1, False))
            r = json.load(post({"a": "buy", "id": "1", "side": "YES", "stake": 25}))
            self.assertEqual(r["verdict"], "Filled on paper")
            self.assertEqual(json.load(urllib.request.urlopen(base + "/api/predict"))["open"][0]["side"], "YES")
            self.assertEqual(json.load(post({"a": "ask", "id": "1"}))["error"][:7], "Connect")
            for bad in (b"nope", b"[]", b"", b"x" * 400):
                with self.assertRaises(urllib.error.HTTPError, msg=bad[:5]) as e: post(bad)
                self.assertEqual(e.exception.code, 400)
            with self.assertRaises(urllib.error.HTTPError) as e: post({"a": "buy"}, {})
            self.assertEqual(e.exception.code, 403)                                  # no X-Desk header, no bet
            news = json.load(urllib.request.urlopen(base + "/api/news"))
            self.assertEqual([m["symbol"] for m in news["markets"]], ["SPY"]); self.assertEqual(news["sources"], ["Alpaca"]); self.assertFalse(news["bot_on"])
        finally:
            server.shutdown(); server.server_close()


TOKEN = "71321045679252212594626385532706912750332728571942532289631379312455583992563"


class HistoryTests(unittest.TestCase):
    def build(self, history=None, fail=False, **kw):
        urls = []
        def get_json(url):
            urls.append(url)
            if fail: raise OSError("down")
            return {"data": [{"timestamp": r.get("t"), "price": r.get("p"), "resolution_seconds": 900} if isinstance(r, dict) else r for r in (history if history is not None else [{"t": NOW - 3600 * (50 - i), "p": 0.4 + i * 0.002} for i in range(50)])]}
        p = Predict(Book(os.path.join(tempfile.mkdtemp(), "p.db")), get_json, now=lambda: NOW, log=lambda *a: None)
        p.feed, p.feed_at = [mk(1, 0.5, **{"clobTokenIds": json.dumps([TOKEN, "999"]), **kw})], NOW
        return p, urls

    def test_parse_keeps_the_yes_token_only_when_it_looks_like_one(self):
        self.assertEqual(mk(1, clobTokenIds=json.dumps([TOKEN, "5"]))["token"], TOKEN)
        for bad in (None, "junk", "[]", json.dumps(["abc"]), json.dumps(["../../x"])): self.assertEqual(mk(1, clobTokenIds=bad)["token"], "", bad)

    def test_asks_polymarket_for_the_yes_token_with_the_range_settings_and_returns_clean_points(self):
        p, urls = self.build(); out = p.history("1", "1w")
        q = parse_qs(urlsplit(urls[0]).query); self.assertTrue(urls[0].startswith("https://data-api.polymarket.com/v2/prices-history?"))
        self.assertEqual((q["token_id"], q["interval"], q["bucket_seconds"]), ([TOKEN], ["1w"], ["3600"]))
        self.assertEqual(out["error"], ""); self.assertEqual(len(out["points"]), 50); self.assertEqual(out["points"], sorted(out["points"]))
        p.history("1", "all"); self.assertEqual(parse_qs(urlsplit(urls[-1]).query)["interval"], ["max"])

    def test_bad_points_are_dropped_long_series_are_thinned_and_the_last_point_is_kept(self):
        junk = [{"t": 1, "p": 2}, {"t": "x", "p": .5}, {"p": .5}, "z", {"t": 2, "p": True}, {"t": 3, "p": float("nan")}, {"t": 4, "p": -0.1}]
        p, _ = self.build(junk + [{"t": 10, "p": .3}, {"t": 5, "p": .2}]); self.assertEqual(p.history("1", "1d")["points"], [[5, .2], [10, .3]])
        p, _ = self.build([{"t": i, "p": (i % 100) / 100} for i in range(1, 1001)]); pts = p.history("1", "1m")["points"]
        self.assertLessEqual(len(pts), 151); self.assertEqual(pts[-1], [1000, 0.0])

    def test_cached_for_two_minutes_and_each_range_is_separate(self):
        p, urls = self.build(); p.history("1", "1d"); p.history("1", "1d"); self.assertEqual(len(urls), 1)
        p.history("1", "1w"); self.assertEqual(len(urls), 2); p.now = lambda: NOW + 130; p.history("1", "1d"); self.assertEqual(len(urls), 3)

    def test_errors_are_plain_words_and_never_raise(self):
        p, urls = self.build(); self.assertIn("Pick", p.history("1", "5y")["error"]); self.assertIn("not in the list", p.history("nope", "1d")["error"]); self.assertEqual(urls, [])
        p, _ = self.build(fail=True); out = p.history("1", "1d"); self.assertEqual(out["points"], []); self.assertIn("Could not load", out["error"])
        p, _ = self.build([]); self.assertIn("No price history", p.history("1", "1d")["error"])
        p, urls = self.build(clobTokenIds=None); self.assertIn("no price history", p.history("1", "1d")["error"]); self.assertEqual(urls, [])

    def test_works_for_a_market_only_known_from_an_open_bet(self):
        p, urls = self.build(); p.marks, p.marks_at, p.feed = {"9": mk(9, 0.5, clobTokenIds=json.dumps([TOKEN]))}, NOW, []
        self.assertEqual(p.history("9", "1d")["error"], ""); self.assertEqual(len(urls), 1)


class HistoryRouteTests(unittest.TestCase):
    def test_route_returns_points_and_rejects_nothing_dangerous(self):
        import threading, urllib.request
        from desk import Desk, serve
        p, _ = HistoryTests().build()
        d = Desk(":memory:", lambda *a, **k: {"action": "HOLD", "usd": 0, "why": "-"}, "x", ["BTC/USD"])
        server = serve({"crypto": d}, 0, predict=p); threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            o = json.load(urllib.request.urlopen(base + "/api/predict/history?id=1&r=1w")); self.assertEqual(len(o["points"]), 50)
            self.assertIn("Pick", json.load(urllib.request.urlopen(base + "/api/predict/history?id=1&r=%27%3Bdrop"))["error"])
            self.assertIn("not in the list", json.load(urllib.request.urlopen(base + "/api/predict/history"))["error"])
        finally:
            server.shutdown(); server.server_close()
