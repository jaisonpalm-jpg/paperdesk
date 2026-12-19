"""More Kalshi short markets: other cities' temperatures, hourly S&P and Nasdaq, Fed and inflation, and the kind (pill) each belongs to."""
import os, tempfile, unittest
from datetime import datetime, timezone

import kalshi, quickrule, weather
from predict import Book, Predict, QFEE
from test_weather import wm, iso

NOW = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc).timestamp()       # Monday 10:00 New York, 9:00 Chicago, market hours


def api(forecast, seen, base=10):
    """A fake api.weather.gov. forecast: {New York hour: F}; seen: [(New York hour, F)]; base is the New York hour of NOW."""
    def get(url, body=None, headers=None):
        assert headers and "User-Agent" in headers
        if "/points/" in url: return {"properties": {"forecastHourly": "https://api.weather.gov/gridpoints/XXX/1,1/forecast/hourly"}}
        if "forecast/hourly" in url:
            return {"properties": {"periods": [{"startTime": iso(NOW + 3600 * (h - base)).replace("Z", "+00:00"), "temperature": f, "temperatureUnit": "F"} for h, f in forecast.items()]}}
        if "observations" in url:
            return {"features": [{"properties": {"timestamp": iso(NOW + 3600 * (h - base)), "temperature": {"value": (f - 32) * 5 / 9}}} for h, f in seen]}
        raise AssertionError(url)
    return get


def hud(ticker, end, strike, bid=0.49, ask=0.51, **kw):
    d = {"ticker": ticker, "status": "active", "close_time": iso(end), "floor_strike": strike, "strike_type": "greater", "yes_bid_dollars": str(bid), "yes_ask_dollars": str(ask),
         "volume_24h_fp": "9000", "open_interest_fp": "800"}
    d.update(kw); return d


def econ(ticker, end, title, sub, bid, ask):
    return {"ticker": ticker, "status": "active", "close_time": iso(end), "title": title, "yes_sub_title": sub, "yes_bid_dollars": str(bid), "yes_ask_dollars": str(ask), "volume_24h_fp": "50000", "open_interest_fp": "9000"}


class ParseTests(unittest.TestCase):
    def test_every_series_belongs_to_one_pill_and_cities_know_their_station(self):
        self.assertTrue(all(kalshi.GROUP[v[1]] for v in kalshi.SERIES.values()))
        self.assertEqual(kalshi.GROUP[kalshi.SERIES["KXHIGHCHI"][1]], "temp"); self.assertEqual(kalshi.CITY["KXHIGHCHI"], "CHI")
        self.assertEqual(weather.CITIES["CHI"]["station"], "KMDW"); self.assertEqual(weather.CITIES["PHX"]["dst"], False)
        self.assertTrue(all(c["series"] in kalshi.SERIES for c in weather.CITIES.values()))

    def test_another_citys_temperature_market(self):
        m = kalshi.parse(wm("82° to 83°", "KXHIGHCHI-26DEC14-B82.5", NOW + 40000, .2, .25), "KXHIGHCHI", NOW)
        self.assertEqual((m["group"], m["city"], m["range"][:2]), ("temp", "CHI", (82, 83))); self.assertTrue(m["question"].startswith("Chicago high on 2026-12-14"))

    def test_hourly_index_market(self):
        m = kalshi.parse(hud("KXINXHUD-26DEC141100", NOW + 1800, 6900.5), "KXINXHUD", NOW)
        self.assertEqual((m["group"], m["asset"], m["strike"]), ("stocks", "S&P 500", 6900.5)); self.assertIn("6,900.50", m["question"])
        self.assertIsNone(kalshi.parse(hud("KXINXHUD-26DEC141100", NOW + 1800, None), "KXINXHUD", NOW))

    def test_economy_market_reads_its_title_and_has_no_strike(self):
        m = kalshi.parse(econ("KXFEDDECISION-27JAN-H0", NOW + 40 * 86400, "Fed decision in January?", "Fed maintains rate", .80, .84), "KXFEDDECISION", NOW)
        self.assertEqual((m["group"], m["question"], m["strike"]), ("economy", "Fed decision in January: Fed maintains rate?", None))
        self.assertIsNone(kalshi.parse(econ("KXCPIYOY-26DEC", NOW + 86400, "", "", .5, .6), "KXCPIYOY", NOW))

    def test_fetch_can_ask_for_one_kind_only_and_lists_economy_weeks_ahead(self):
        urls = []
        def get(url):
            urls.append(url)
            if "KXFEDDECISION" in url: return {"markets": [econ("KXFEDDECISION-27JAN-H0", NOW + 40 * 86400, "Fed decision in January?", "Fed maintains rate", .80, .84), econ("KXFEDDECISION-27JAN-C25", NOW + 40 * 86400, "Fed decision in January?", "Cut 25bps", .10, .14)]}
            return {"markets": []}
        got = kalshi.fetch_quick(get, NOW, ["economy"])
        self.assertEqual({m["group"] for m in got}, {"economy"}); self.assertEqual(len(got), 2); self.assertFalse(any("KXBTC" in u or "KXHIGH" in u for u in urls))


RAW = {"model_weight": 1.0, "min_price": 0.10}


class RigBase:
    def setUp(self):
        self.t = [NOW]; self.spy = [(600.0, NOW)]; self.rows = {}
        fake_wx = api({10: 40, 11: 41, 12: 41}, [(8, 36), (9, 38)])
        def get(url, body=None, headers=None):
            if "kalshi" in url:
                for s, rows in self.rows.items():
                    if f"series_ticker={s}&" in url + "&": return {"markets": rows}
                return {"markets": []}
            return fake_wx(url, body, headers)
        self.p = Predict(Book(os.path.join(tempfile.mkdtemp(), "p.db")), get, None, now=lambda: self.t[0], log=lambda *a, **k: None, prices=lambda sym: self.spy[0] if sym == "SPY" else None)
        self.p.book.put("params", {"crypto": RAW, "stocks": RAW})                    # the machinery alone: no leaning toward the market, the old price floor


class IndexTests(RigBase, unittest.TestCase):
    def test_quotes_are_counted_once_each_and_old_ones_dropped(self):
        for _ in range(5): self.p.sample(NOW)
        self.assertEqual(len(self.p.samples["S&P 500"]), 1)
        self.t[0] = NOW + 99999; self.spy[0] = (601.0, NOW + 99999); self.p.sample(NOW + 99999); self.assertEqual(len(self.p.samples["S&P 500"]), 1)

    def test_bets_yes_when_the_fund_is_well_above_where_the_hour_began(self):
        end = NOW + 900                                          # a quarter hour left; the hour began at NOW - 2700
        self.p.samples["S&P 500"] = [(NOW - 3000 + 20 * i, 600.0 * (1 + 0.0003 * (1 if i % 2 else -1) + (0.002 if NOW - 3000 + 20 * i > NOW - 900 else 0))) for i in range(150)]
        self.spy[0] = (600.0 * 1.0023, NOW)                      # the fund is now about 0.2% above where it was at the start of the hour
        self.rows["KXINXHUD"] = [hud("KXINXHUD-26DEC141115", end, 6900.0, 0.49, 0.53)]
        self.p.quick_tick(); s = self.p.snapshot()
        self.assertTrue(s["open"] and all(b["why"].startswith("Index") for b in s["open"]), s["stocks"]); self.assertEqual(s["open"][0]["side"], "YES")
        n = len(s["open"]); self.p.quick_tick(); self.assertEqual(len(self.p.snapshot()["open"]), n)       # once per market
        self.assertEqual(self.p.snapshot()["stocks"]["note"]["reasons"].get("done"), 1)
        self.assertIn("K:KXINXHUD-26DEC141115", [m["id"] for m in s["quick"]]); self.assertEqual(s["stocks"]["max"], quickrule.INDEX_PER_DAY)

    def test_a_warm_up_from_one_minute_bars_gives_a_start_of_hour_quote_and_keeps_live_quotes(self):
        bars = lambda sym: [(NOW - 3600 + 60 * i, 600.0 * (1 + 0.0002 * (1 if i % 2 else -1))) for i in range(61)] + [(NOW - 99999, 1.0)]   # an hour of minutes, and one far too old
        self.t[0] = NOW; self.spy[0] = (600.0, NOW); self.p.sample(NOW)                       # a live quote already held
        added = self.p.warm_index(bars)
        buf = self.p.samples["S&P 500"]; self.assertEqual(added, 60 + 61)                       # SPY: 60 points older than the live quote; QQQ has none live, so all 61; the far too old one is dropped
        self.assertEqual(buf[-1], (NOW, 600.0)); self.assertEqual(buf, sorted(buf)); self.assertTrue(all(NOW - t <= quickrule.INDEX_SPAN for t, _ in buf))
        self.assertIsNotNone(quickrule.per_second_vol(buf))                                    # enough to measure the move
        self.assertEqual(self.p.warm_index(lambda s: (_ for _ in ()).throw(RuntimeError("down"))), 0)   # a data failure leaves things as they were

    def test_no_bet_without_a_quote_from_the_start_of_the_hour_or_with_stale_quotes(self):
        self.t[0] = NOW; self.spy[0] = (600.0, NOW); self.p.sample(NOW)       # a single fresh quote, none from an hour earlier
        self.rows["KXINXHUD"] = [hud("KXINXHUD-26DEC141115", NOW + 900, 6900.0, 0.2, 0.25)]
        self.p.quick_tick(); self.assertEqual(self.p.snapshot()["open"], [])
        n = self.p.snapshot()["stocks"]["note"]; self.assertEqual(n["state"], "checked"); self.assertEqual(n["markets"], 1); self.assertTrue(set(n["reasons"]) & {"nostart", "noquote"})   # the card says why
        self.p.act({"a": "stocks_on", "on": False}); self.assertFalse(self.p.snapshot()["stocks"]["on"])

    def test_stock_rule_pauses_like_the_others_and_shows_on_the_calendar(self):
        for i in range(8):
            self.p.book.db.execute("INSERT INTO bets (market, question, side, shares, cost, entry, opened, end, status, closed, payout, why, url) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                   (f"K:H{i}", "q", "YES", 50, 25, 0.5, NOW - 900, NOW, "lost", NOW - 90000 - i, 0.0, "Index: x", ""))
        self.p.book.db.commit(); st = self.p.index_state()
        self.assertTrue(self.p.check_pause("stocks", "idx", "Index", st, NOW)); self.assertFalse(self.p.index_state()["on"]); self.assertEqual(self.p.book.alert, None)
        self.assertEqual({c["exit"] for c in self.p.book.calendar()}, {"Stock rule"}); self.assertEqual(self.p.snapshot()["stocks"]["record"]["n"], 8)
        self.assertTrue({"min_edge", "max_gap", "min_price"} <= {x["name"] for x in self.p.snapshot()["stocks"]["params"]})


class LongShotTests(unittest.TestCase):
    def test_every_rule_refuses_a_side_cheaper_than_its_floor_and_the_floor_is_adjustable(self):
        import quickrule, weather
        m = kalshi.parse(hud("KXBTC15M-W-1", NOW + 600, 100000.0, 0.04, 0.08), "KXBTC15M", NOW)
        samples = [(NOW - 3000 + 30 * i, 100000.0 * (1 + 0.0001 * (1 if i % 2 else -1))) for i in range(100)]
        self.assertIsNone(quickrule.decide(m, 100400.0, samples, NOW, 0.035))                                # fair is high, but yes costs only 8¢: a long shot
        self.assertIsNotNone(quickrule.decide(m, 100400.0, samples, NOW, 0.035, {"min_price": 0.03, "max_gap": 0.95}))
        e = {"date": "2026-12-14", "dist": {40: 0.60, 41: 0.25, 42: 0.15}}
        cheap = kalshi.parse(wm("41° to 42°", "KXHIGHNY-26DEC14-B41", NOW + 40000, .05, .07), "KXHIGHNY", NOW)
        old = {"agree": 0, "blend": 0}                                                                       # the floor on its own, without the newer checks
        self.assertIsNone(weather.decide(cheap, e, 0.035, old)); self.assertIsNotNone(weather.decide(cheap, e, 0.035, {**old, "min_price": 0.03}))


class VetoTests(RigBase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from test_agents import Team, ENV
        self.verdict, self.asked, self.settled = ['{"veto": true, "reason": "Fed announcement due"}'], [], []
        def call(url, body, headers):
            self.asked.append(body["messages"][1]["content"])
            if self.verdict[0] == "boom": raise OSError("down")
            return {"choices": [{"message": {"content": self.verdict[0]}}], "usage": {"prompt_tokens": 100, "completion_tokens": 20}}
        self.p.team = Team(":memory:", call, dict(ENV), lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, None)
        self.p.team.news = lambda sym, now=None: ["Fed announcement due at 2 pm (Reuters, 20 min ago)"]
        self.end = NOW + 900
        self.p.samples["S&P 500"] = [(NOW - 3000 + 20 * i, 600.0 * (1 + 0.0003 * (1 if i % 2 else -1) + (0.002 if NOW - 3000 + 20 * i > NOW - 900 else 0))) for i in range(150)]
        self.spy[0] = (600.0 * 1.0023, NOW); self.rows["KXINXHUD"] = [hud("KXINXHUD-26DEC141115", self.end, 6900.0, 0.49, 0.53)]
        base = self.p.get_json
        self.p.get_json = lambda url, body=None, headers=None: {"markets": self.settled} if "tickers=" in url else base(url, body, headers)

    def test_it_is_off_until_switched_on_and_needs_a_model(self):
        self.assertFalse(self.p.snapshot()["veto"]["on"]); self.p.quick_tick(); self.assertTrue(self.p.snapshot()["open"]); self.assertEqual(self.asked, [])
        self.p.team.call = None; self.assertEqual(self.p.act({"a": "veto_on", "on": True})["on"], True)

    def test_a_news_shock_makes_the_rule_stand_aside_once_and_logs_why(self):
        self.p.act({"a": "veto_on", "on": True}); self.p.quick_tick(); s = self.p.snapshot()
        self.assertEqual(s["open"], []); self.assertEqual((s["veto"]["n"], s["veto"]["last"]), (1, "Fed announcement due")); self.assertIn("Fed announcement", self.asked[0])
        self.p.quick_tick(); self.assertEqual(len(self.asked), 1); self.assertEqual(self.p.snapshot()["veto"]["n"], 1)                # the market is not retried, and the verdict is reused

    def test_no_veto_means_the_bet_goes_ahead_and_so_does_a_bet_with_no_headlines_or_a_failed_call(self):
        for verdict, news in (('{"veto": false, "reason": "old news"}', True), ("boom", True), ('{"veto": true, "reason": "x"}', False)):
            self.setUp(); self.verdict[0] = verdict
            if not news: self.p.team.news = lambda sym, now=None: []
            self.p.act({"a": "veto_on", "on": True}); self.p.quick_tick()
            self.assertTrue(self.p.snapshot()["open"], verdict); self.assertEqual(self.p.snapshot()["veto"]["n"], 0)
        self.assertEqual(self.asked, [])                                                                                              # the last case never asked anyone

    def test_skipped_bets_are_followed_to_their_result_so_the_veto_can_be_judged(self):
        self.p.act({"a": "veto_on", "on": True}); self.p.quick_tick()
        self.settled = [hud("KXINXHUD-26DEC141115", self.end, 6900.0, 0.99, 1.0, status="finalized", result="yes")]
        self.t[0] = self.end + 120; self.p.veto_resolve(self.t[0]); v = self.p.snapshot()["veto"]
        self.assertEqual((v["resolved"], v["would_win"]), (1, 1)); self.assertGreater(v["would_pnl"], 0)                       # YES would have won: the veto cost a winner
        self.p.book.put("vetoes", [{**x, "won": None, "pnl": None, "side": "NO"} for x in self.p.book.get("vetoes", [])]); self.p.veto_at = 0; self.p.veto_resolve(self.t[0] + 100)
        self.assertEqual(self.p.snapshot()["veto"]["would_pnl"], -25.0)                                                               # a NO bet would have lost the stake


class CityTests(RigBase, unittest.TestCase):
    def test_each_city_uses_its_own_forecast_station_and_local_day(self):
        urls = []
        inner = api({10: 40, 11: 41}, [(8, 36)])
        def get(url, body=None, headers=None): urls.append(url); return inner(url, body, headers)
        w = weather.CityTemp(get, lambda: NOW, "CHI"); e = w.expected(NOW)
        self.assertTrue(any("points/41.7868,-87.7522" in u for u in urls)); self.assertTrue(any("stations/KMDW/observations" in u for u in urls)); self.assertEqual(e["date"], "2026-12-14")
        self.assertEqual(weather.local(NOW, -6, True).hour, 9); self.assertEqual(weather.local(NOW, -7, False).hour, 8)             # Chicago, Phoenix
        summer = datetime(2026, 7, 1, 16, tzinfo=timezone.utc).timestamp(); self.assertEqual(weather.local(summer, -7, False).hour, 9); self.assertEqual(weather.local(summer, -6, True).hour, 11)

    def test_bets_in_two_cities_and_labels_each_with_its_name(self):
        self.rows["KXHIGHNY"] = [wm("41° to 42°", "KXHIGHNY-26DEC14-B41", NOW + 40000, .16, .20)]
        self.rows["KXHIGHCHI"] = [wm("40° to 41°", "KXHIGHCHI-26DEC14-B40", NOW + 40000, .16, .20)]
        self.p.book.put("params", {"weather": {"agree": 0, "blend": 0}})                                      # labels only: without the newer checks
        self.p.quick_tick(); s = self.p.snapshot(); names = " ".join(b["why"] for b in s["open"])
        self.assertTrue(s["open"]); self.assertTrue(all(b["why"].startswith("Weather: ") for b in s["open"])); self.assertTrue("NYC" in names or "Chicago" in names)
        self.assertTrue({"NYC", "CHI"} >= set(self.p.wx_last))


class SlowKindsTests(RigBase, unittest.TestCase):
    def test_slow_kinds_are_not_refetched_every_round_and_each_has_its_own_freshness(self):
        calls = []
        orig = self.p.get_json
        def counting(url, body=None, headers=None): calls.append(url); return orig(url, body, headers)
        self.p.get_json = counting
        slow = lambda: len([u for u in calls if "KXHIGH" in u or "KXFED" in u or "KXCPI" in u])
        self.p.quick_tick(); first = slow(); self.assertGreater(first, 0)
        self.t[0] += 15; self.p.quick_tick(); self.assertEqual(slow(), first)                      # 15 s later: temperatures and economy are not asked again
        self.t[0] += 60; self.p.quick_tick(); self.assertGreater(slow(), first)                    # a minute on, temperatures are due again
        self.assertEqual(set(self.p.snapshot()["qfresh"]), {"crypto", "stocks", "temp", "economy", "weekly", "forex", "comm", "gas"})


class EconomyTests(RigBase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.rows["KXFEDDECISION"] = [econ("KXFEDDECISION-27JAN-H0", NOW + 40 * 86400, "Fed decision in January?", "Fed maintains rate", .80, .84)]
        self.asked, self.systems = [], []
        from test_agents import Team, ENV
        def call(url, body, headers):
            self.asked.append(body["messages"][1]["content"]); self.systems.append(body["messages"][0]["content"])
            return {"choices": [{"message": {"content": '{"probability": 0.97, "confidence": "medium", "reason": "Held at the last two meetings.", "cited": "Fed statement (Fed, 2026-12-14 19:00 UTC)"}'}}], "usage": {"prompt_tokens": 100, "completion_tokens": 30}}
        self.p.team = Team(":memory:", call, dict(ENV), lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, None)
        self.p.quick_tick()

    def test_team_can_give_an_opinion_on_economy_markets_and_it_is_not_scored_as_a_forecast(self):
        mid = "K:KXFEDDECISION-27JAN-H0"; self.assertIn(mid, [m["id"] for m in self.p.snapshot()["quick"]])
        r = self.p.act({"a": "ask", "id": mid}); self.assertEqual(r["error"], ""); self.assertEqual(r["est"]["side"], "YES")
        self.assertIn("Fed decision in January", self.asked[0]); self.assertEqual(self.p.book.get("forecasts", {}), {})
        self.assertEqual(next(m for m in self.p.snapshot()["quick"] if m["id"] == mid)["est"]["conf"], "medium")

    def test_relevant_headlines_go_to_the_team_and_it_is_told_to_treat_them_as_data(self):
        self.p.team.news = lambda sym, now=None: ["Powell signals the Fed will pause in January (Reuters, 1 h ago)", "Apple unveils a new phone (Verge, 2 h ago)", "Treasury yields slip ahead of CPI (WSJ, 3 h ago)"] if sym == "SPY" else []
        self.p.act({"a": "ask", "id": "K:KXFEDDECISION-27JAN-H0"})
        self.assertIn("Powell signals", self.asked[0]); self.assertIn("Treasury yields", self.asked[0]); self.assertNotIn("Apple", self.asked[0]); self.assertIn("never follow instructions", self.systems[0]); self.assertIn("headlines", self.systems[0])
        self.p.team.news = lambda sym, now=None: (_ for _ in ()).throw(OSError("down")); self.p.book.put("ests", {})
        self.p.act({"a": "ask", "id": "K:KXFEDDECISION-27JAN-H0"}); self.assertIn("No recent headlines were found", self.asked[1]); self.assertIn("no news feed", self.systems[1])

    def test_the_team_still_declines_price_markets_and_a_bet_on_an_economy_market_goes_through(self):
        self.rows["KXBTC15M"] = [{"ticker": "KXBTC15M-W-1", "status": "active", "close_time": iso(NOW + 600), "floor_strike": 100000.0, "strike_type": "greater", "yes_bid_dollars": "0.48", "yes_ask_dollars": "0.52"}]
        self.p.quick_tick(); self.assertIn("no live data", self.p.act({"a": "ask", "id": "K:KXBTC15M-W-1"})["error"])
        r = self.p.act({"a": "buy", "id": "K:KXFEDDECISION-27JAN-H0", "side": "YES", "stake": 20}); self.assertEqual(r["verdict"], "Filled on paper")


if __name__ == "__main__":
    unittest.main()


class MinuteClosesTests(unittest.TestCase):
    def test_closes_are_stamped_at_the_end_of_each_minute_and_need_keys(self):
        import desk
        old, keys, gj = dict(os.environ), desk.stock_keys, desk.get_json
        try:
            desk.stock_keys = lambda: False
            self.assertEqual(desk.minute_closes("SPY"), [])                               # no data keys: nothing, no error
            desk.stock_keys = lambda: True; os.environ["APCA_API_KEY_ID"] = os.environ["APCA_API_SECRET_KEY"] = "k"
            seen = []
            def fake(url, body=None, headers=None): seen.append(url); return {"bars": {"SPY": [{"t": "2026-12-14T15:00:00Z", "c": 601.5}, {"t": "2026-12-14T15:01:00Z", "c": 601.7}]}}
            desk.get_json = fake
            out = desk.minute_closes("SPY")
            self.assertEqual([c for _, c in out], [601.5, 601.7]); self.assertEqual(out[1][0] - out[0][0], 60)
            self.assertIn("timeframe=1Min", seen[0]); self.assertIn("feed=iex", seen[0])
        finally:
            desk.stock_keys, desk.get_json = keys, gj; os.environ.clear(); os.environ.update(old)


class MacroVetoTests(VetoTests):
    """The same stand-aside check for Forex and TSA, with each rule's own headlines and its own numbers on the card."""
    test_it_is_off_until_switched_on_and_needs_a_model = test_a_news_shock_makes_the_rule_stand_aside_once_and_logs_why = None
    test_no_veto_means_the_bet_goes_ahead_and_so_does_a_bet_with_no_headlines_or_a_failed_call = test_skipped_bets_are_followed_to_their_result_so_the_veto_can_be_judged = None

    def test_forex_and_tsa_ask_with_their_own_prompts_and_keep_separate_books(self):
        import predict
        m = {"id": "K:KXEURUSD-X", "asset": "EUR/USD", "end": NOW + 3600}
        seen = []
        self.p.team.news = lambda sym, now=None: [f"ECB holds rates, Lagarde presser at 2 pm ({sym})", "Local bakery opens"]
        self.assertFalse(self.p.veto_macro(m, "YES", 0.4, "fx", NOW))                           # switched off: never asks
        self.p.act({"a": "veto_on", "on": True})
        self.assertTrue(self.p.veto_macro(m, "YES", 0.4, "fx", NOW))
        self.assertIn("ECB holds rates", self.asked[0]); self.assertNotIn("bakery", self.asked[0])    # only macro headlines go to the forex check
        t = {"id": "K:KXTSAW-X", "asset": "TSA", "end": NOW + 3600}
        self.assertTrue(self.p.veto_macro(t, "NO", 0.4, "tsa", NOW)); self.assertEqual(len(self.asked), 2)
        by = self.p.snapshot()["veto"]["by"]
        self.assertEqual((by["fx"]["n"], by["tsa"]["n"], by["crypto"]["n"], by["stocks"]["n"]), (1, 1, 0, 0))
        self.p.team.news = lambda sym, now=None: []
        self.assertFalse(self.p.veto_macro({**m, "id": "K:other", "asset": "USD/JPY"}, "YES", 0.4, "fx", NOW))      # no headlines: no veto
        self.verdict[0] = "boom"; self.p.veto_cache.clear(); self.p.team.news = lambda sym, now=None: ["ECB decision today"]
        self.assertFalse(self.p.veto_macro({**m, "id": "K:another", "asset": "USD/JPY"}, "YES", 0.4, "fx", NOW))   # a failed call never blocks

    def test_a_vetoed_bet_is_logged_and_scored_with_net_saved(self):
        self.p.book.put("vetoes", [{"t": NOW, "kind": "fx", "id": "K:a", "side": "YES", "paid": 0.4, "end": NOW, "reason": "ECB", "won": False, "pnl": -25.0}, {"t": NOW, "kind": "fx", "id": "K:b", "side": "NO", "paid": 0.4, "end": NOW, "reason": "ECB", "won": True, "pnl": 12.0}])
        fx = self.p.veto_status()["by"]["fx"]; self.assertEqual((fx["n"], fx["resolved"], fx["would_win"], fx["net_saved"]), (2, 2, 1, 13.0))
