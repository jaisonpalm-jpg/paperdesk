import json, time, unittest
import desk as desk_mod
from desk import Desk


def market(price=100_000.0, bar=1, age=0, rising=True):
    now = time.time()
    closes = [price - (32 - i) * (10 if rising else -10) for i in range(32)]
    return {"bid": price, "ask": price + 10, "time": now - age, "bars": [(bar * 900 + i, c) for i, c in enumerate(closes)]}


def buyer(usd):
    return lambda closes, held: {"action": "BUY", "usd": usd, "why": "test"}


class DeskTests(unittest.TestCase):
    def last(self, d):
        return d.snapshot()["log"][0]["verdict"]

    def test_buy_fills_once_per_candle(self):
        d = Desk(":memory:", buyer(2000)); m = market()
        d.tick(m); d.tick(m)
        self.assertEqual(len(d.snapshot()["log"]), 1)
        self.assertEqual(self.last(d), "Filled on paper")
        self.assertAlmostEqual(d.snapshot()["cash"], 100_000 - 2005)

    def test_blocks(self):
        for usd, age, why in [(9000, 0, "max order"), (2000, 999, "stale"), (float("nan"), 0, "bad order")]:
            d = Desk(":memory:", buyer(usd)); d.tick(market(age=age))
            self.assertIn(why, self.last(d))

    def test_exposure_limit(self):
        d = Desk(":memory:", buyer(5000))
        for i in range(12): d.tick(market(bar=i + 1))
        self.assertLessEqual(d.snapshot()["exposure"], 0.5)
        self.assertIn("max exposure", self.last(d))

    def test_daily_loss_stop(self):
        d = Desk(":memory:", buyer(5000))
        for i in range(6): d.tick(market(bar=i + 1))
        d.tick(market(price=90_000, bar=20))
        self.assertIn("daily loss stop", self.last(d))

    def test_halt(self):
        d = Desk(":memory:", buyer(2000)); d.set_halt(True); d.tick(market())
        self.assertEqual(d.snapshot()["log"], [])

    def test_halt_while_agent_is_thinking(self):
        d = Desk(":memory:")
        def slow(closes, held):
            d.set_halt(True)
            return {"action": "BUY", "usd": 2000, "why": "test"}
        d.agent = slow; d.tick(market())
        self.assertIn("halted", self.last(d))

    def test_momentum_round_trip(self):
        d = Desk(":memory:")
        d.tick(market(bar=1)); d.tick(market(bar=2, rising=False))
        s = d.snapshot()
        self.assertEqual(s["btc"], 0)
        self.assertEqual([e["action"] for e in s["log"]], ["SELL", "BUY"])

    def test_vs_holding(self):
        d = Desk(":memory:", lambda c, h: {"action": "HOLD", "usd": 0, "why": "wait"})
        d.tick(market(price=100_000, bar=1)); d.tick(market(price=110_000, bar=2))
        self.assertAlmostEqual(d.snapshot()["vs_hold"], -0.10)

    def held(self):
        d = Desk(":memory:", buyer(2000)); d.tick(market())  # bought at 100,010
        return d

    def price(self, d, p, **kw):
        d.tick(market(price=p, bar=1, **kw))  # same candle, so the agent stays out of it
        return d.snapshot()

    def test_stop_loss_sells_even_when_halted(self):
        d = self.held(); d.set_halt(True)
        self.assertGreater(self.price(d, 99_200)["btc"], 0)
        s = self.price(d, 98_900)
        self.assertEqual(s["btc"], 0)
        self.assertIn("Stop-loss", s["log"][0]["why"])

    def test_take_profit_waits_for_the_turn(self):
        d = self.held()
        for p in (101_500, 102_500, 102_300):  # up, higher, small dip
            self.assertGreater(self.price(d, p)["btc"], 0)
        s = self.price(d, 102_100)  # 0.39% off the high
        self.assertEqual(s["btc"], 0)
        self.assertIn("Take profit", s["log"][0]["why"])
        self.assertGreater(s["cash"], 100_000)

    def test_no_take_profit_before_target(self):
        d = self.held()
        self.price(d, 101_000)
        self.assertGreater(self.price(d, 100_500)["btc"], 0)

    def test_no_exit_on_stale_price_and_no_instant_rebuy(self):
        d = self.held()
        self.assertGreater(self.price(d, 90_000, age=999)["btc"], 0)
        self.price(d, 98_000)
        d.tick(market(price=98_000, bar=2))
        self.assertIn("cooling off", self.last(d))


class ConfigTests(unittest.TestCase):
    def test_price_feed_address_is_a_web_address(self):
        import desk
        self.assertTrue(desk.DATA.startswith("https://data.alpaca.markets/"))


if __name__ == "__main__":
    unittest.main()


class MultiMarketTests(unittest.TestCase):
    def stock(self, sym="QQQ", **kw):
        m = market(**kw); m["symbol"] = sym; return m

    def test_positions_are_kept_apart_per_symbol(self):
        d = Desk(":memory:", buyer(2000), symbols=["BTC/USD", "ETH/USD"])
        eth = market(price=3_000); eth["symbol"] = "ETH/USD"
        d.tick(market()); d.tick(eth)
        self.assertEqual({e["symbol"] for e in d.snapshot()["log"]}, {"BTC/USD", "ETH/USD"})
        self.assertGreater(d.qty("BTC/USD"), 0); self.assertGreater(d.qty("ETH/USD"), 0)
        self.assertEqual(d.snapshot("ETH/USD")["symbol"], "ETH/USD")
        self.assertAlmostEqual(d.snapshot()["cash"], 100_000 - 2005 * 2)

    def test_one_symbol_cannot_take_more_than_its_share(self):
        d = Desk(":memory:", buyer(5000))
        for i in range(8): d.tick(market(bar=i + 1))
        self.assertLessEqual(d.snapshot()["exposure"], desk_mod.MAX_SYMBOL_EXPOSURE + 1e-9)
        self.assertIn("max exposure", d.snapshot()["log"][0]["verdict"])

    def test_total_exposure_is_shared(self):
        d = Desk(":memory:", buyer(5000), symbols=["BTC/USD", "ETH/USD", "SOL/USD"])
        for sym in d.symbols:
            for i in range(6):
                m = market(price=1_000, bar=i + 1); m["symbol"] = sym; d.tick(m)
        self.assertLessEqual(d.snapshot()["exposure"], desk_mod.MAX_EXPOSURE + 1e-9)

    def test_an_exit_in_one_symbol_does_not_cool_off_another(self):
        d = Desk(":memory:", buyer(2000), symbols=["BTC/USD", "ETH/USD"])
        eth = market(price=3_000); eth["symbol"] = "ETH/USD"
        d.tick(market()); d.tick(eth)
        d.tick(market(price=97_000, bar=2))  # BTC drops enough to hit the stop-loss
        self.assertEqual(d.qty("BTC/USD"), 0)
        self.assertGreater(d.qty("ETH/USD"), 0)
        self.assertGreater(d.snapshot()["exits"]["cooling"], 0)
        self.assertEqual(d.snapshot("ETH/USD")["exits"]["cooling"], 0)

    def test_stock_orders_wait_for_the_market_to_open(self):
        d = Desk(":memory:", buyer(2000), symbols=["QQQ"])
        sat = 1_765_000_000  # a Saturday
        self.assertFalse(desk_mod.us_market_open(sat))
        m = self.stock(); m["time"] = sat
        d.tick(m, now=sat)
        self.assertIn("market is closed", d.snapshot()["log"][0]["verdict"])

    def test_market_hours_follow_new_york_time_including_daylight_saving(self):
        from datetime import datetime, timezone
        at = lambda y, mo, dd, h, mi: datetime(y, mo, dd, h, mi, tzinfo=timezone.utc).timestamp()
        self.assertTrue(desk_mod.us_market_open(at(2026, 12, 11, 14, 30)))    # Fri 9:30 EST
        self.assertFalse(desk_mod.us_market_open(at(2026, 12, 11, 14, 29)))
        self.assertFalse(desk_mod.us_market_open(at(2026, 12, 11, 21, 0)))    # Fri 4:00 pm EST
        self.assertTrue(desk_mod.us_market_open(at(2026, 7, 15, 13, 30)))     # Wed 9:30 EDT
        self.assertFalse(desk_mod.us_market_open(at(2026, 7, 15, 13, 29)))
        self.assertFalse(desk_mod.us_market_open(at(2026, 12, 12, 15, 0)))    # Saturday

    def test_stocks_use_the_smaller_cost(self):
        self.assertLess(desk_mod.fee_of("QQQ"), desk_mod.fee_of("BTC/USD"))

    def test_symbol_lists_are_cleaned_and_split(self):
        self.assertEqual(desk_mod.parse_symbols("eth/usd, spy, qqq, drop table; x, SPY"), (["BTC/USD", "ETH/USD"], ["SPY", "QQQ"]))
        self.assertEqual(desk_mod.parse_symbols(""), (["BTC/USD"], []))

    def test_old_saved_desks_keep_their_history(self):
        import sqlite3, tempfile, os
        path = os.path.join(tempfile.mkdtemp(), "old.db")
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE log (t REAL, action TEXT, usd REAL, price REAL, why TEXT, verdict TEXT)")
        db.execute("INSERT INTO log VALUES (1, 'BUY', 2000, 100000, 'old', 'Filled on paper')"); db.commit(); db.close()
        self.assertEqual(Desk(path).snapshot()["log"][0]["symbol"], "BTC/USD")

    def test_stock_prices_come_from_the_iex_feed_with_keys(self):
        import os
        calls = []
        def fake(url, body=None, headers=None):
            calls.append((url, headers))
            if "/v2/stocks/quotes/latest?" in url: return {"quotes": {"QQQ": {"bp": 640.0, "ap": 640.1, "t": "2026-12-11T15:00:00Z"}}}
            return {"bars": {"QQQ": [{"t": "2026-12-11T14:00:00Z", "o": 1, "h": 2, "l": 1, "c": 1.5}]}}
        os.environ.update(APCA_API_KEY_ID="id", APCA_API_SECRET_KEY="secret")
        real, desk_mod.get_json = desk_mod.get_json, fake
        try:
            m = desk_mod.fetch_market("QQQ")
        finally:
            desk_mod.get_json = real
            del os.environ["APCA_API_KEY_ID"], os.environ["APCA_API_SECRET_KEY"]
        self.assertEqual(m["symbol"], "QQQ")
        self.assertTrue(all(u.startswith("https://data.alpaca.markets/v2/stocks/") and "feed=iex" in u for u, _ in calls))
        self.assertTrue(all(h["APCA-API-KEY-ID"] == "id" for _, h in calls))


class LimitTests(unittest.TestCase):
    def test_limits_start_at_the_defaults_and_can_change(self):
        d = Desk(":memory:", buyer(2000))
        self.assertEqual(d.limit("max_order"), desk_mod.MAX_ORDER)
        self.assertEqual(d.set_limits({"max_order": 1000}), "")
        d.tick(market())
        self.assertIn("over max order", d.snapshot()["log"][0]["verdict"])

    def test_bad_values_are_refused_and_nothing_is_half_saved(self):
        d = Desk(":memory:")
        for bad in ({"max_order": 10}, {"max_order": 10**9}, {"stop_loss": "x"}, {"stop_loss": float("nan")}, {"nope": 1},
                    {"max_order": True}, {}, {"max_order": 2000, "stop_loss": 5}):
            self.assertTrue(d.set_limits(bad), bad)
        self.assertEqual(d.limit("max_order"), desk_mod.MAX_ORDER)

    def test_a_tighter_stop_loss_sells_sooner(self):
        d = Desk(":memory:", buyer(2000)); d.set_limits({"stop_loss": 0.005})
        d.tick(market()); d.tick(market(price=99_300, bar=2))  # about -0.7%, after fees
        self.assertEqual(d.qty("BTC/USD"), 0)

    def test_limits_survive_a_restart(self):
        import tempfile, os
        path = os.path.join(tempfile.mkdtemp(), "d.db")
        Desk(path).set_limits({"daily_loss_pct": 0.025})
        self.assertEqual(Desk(path).limit("daily_loss_pct"), 0.025)

    def test_corrupt_saved_values_fall_back_to_the_defaults(self):
        d = Desk(":memory:"); d.put("limits", {"max_order": "lots", "stop_loss": 99}); d.db.commit()
        self.assertEqual(d.limit("max_order"), desk_mod.MAX_ORDER); self.assertEqual(d.limit("stop_loss"), desk_mod.STOP_LOSS)

    def test_the_settings_api_updates_every_desk(self):
        import threading, urllib.request, urllib.error
        a, b = Desk(":memory:"), Desk(":memory:", symbols=["SPY"])
        srv = desk_mod.serve({"crypto": a, "stocks": b}, 0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            post = lambda body, h={"X-Desk": "1"}: urllib.request.urlopen(urllib.request.Request(base + "/api/limits", json.dumps(body).encode(), h))
            self.assertEqual(json.load(post({"max_order": 750}))["error"], "")
            self.assertEqual((a.limit("max_order"), b.limit("max_order")), (750, 750))
            self.assertTrue(json.load(post({"max_order": 1}))["error"])
            with self.assertRaises(urllib.error.HTTPError) as c: post({"max_order": 900}, {})
            self.assertEqual(c.exception.code, 403)
            got = json.load(urllib.request.urlopen(base + "/api/limits"))
            self.assertEqual(got["limits"]["max_order"]["value"], 750); self.assertEqual(got["symbols"]["stocks"], ["SPY"])
        finally:
            srv.shutdown(); srv.server_close()


class MarketListTests(unittest.TestCase):
    def setUp(self):
        self.crypto, self.stocks = Desk(":memory:", symbols=["BTC/USD", "ETH/USD"]), Desk(":memory:", symbols=["SPY", "QQQ"])
        self.desks = {"crypto": self.crypto, "stocks": self.stocks}
        self.real = desk_mod.get_json
        desk_mod.get_json = lambda url, body=None, headers=None: (_ for _ in ()).throw(RuntimeError("no network in tests"))

    def tearDown(self):
        desk_mod.get_json = self.real

    def good_feed(self):
        def fake(url, body=None, headers=None):
            sym = "SOL/USD" if "SOL" in url else "NVDA"
            if "/v2/stocks/quotes/latest?" in url or "/crypto/us/latest/quotes?" in url: return {"quotes": {sym: {"bp": 100.0, "ap": 100.1, "t": "2026-12-11T15:00:00Z"}}}
            return {"bars": {sym: [{"t": "2026-12-11T14:00:00Z", "o": 1, "h": 2, "l": 1, "c": 1.5}]}}
        desk_mod.get_json = fake

    def test_adding_a_crypto_pair_checks_it_has_prices(self):
        self.assertIn("Could not get prices", desk_mod.add_market(self.desks, "SOL/USD"))
        self.assertEqual(self.crypto.symbols, ["BTC/USD", "ETH/USD"])
        self.good_feed()
        self.assertEqual(desk_mod.add_market(self.desks, " sol/usd "), "")
        self.assertEqual(self.crypto.symbols, ["BTC/USD", "ETH/USD", "SOL/USD"])

    def test_stocks_go_to_the_stock_desk_and_wait_for_keys_when_there_are_none(self):
        self.assertEqual(desk_mod.add_market(self.desks, "nvda"), "")  # no keys, so it can't be checked yet
        self.assertEqual(self.stocks.symbols, ["SPY", "QQQ", "NVDA"])

    def test_stocks_are_checked_when_keys_exist(self):
        import os
        os.environ.update(APCA_API_KEY_ID="id", APCA_API_SECRET_KEY="s")
        try:
            self.assertIn("Could not get prices", desk_mod.add_market(self.desks, "NOPE"))
            self.good_feed()
            self.assertEqual(desk_mod.add_market(self.desks, "NVDA"), "")
        finally:
            del os.environ["APCA_API_KEY_ID"], os.environ["APCA_API_SECRET_KEY"]

    def test_odd_names_duplicates_and_too_many_are_refused(self):
        for bad in ("", "DROP TABLE", "../x", "nvda; x", "TOOLONGNAME", "BTC/EUR"):
            self.assertTrue(desk_mod.add_market(self.desks, bad), bad)
        self.assertIn("Already", desk_mod.add_market(self.desks, "SPY"))
        st = self.desks["stocks"]
        names = ["A" + chr(65 + i) + "A" for i in range(desk_mod.MAX_MARKETS - len(st.symbols))]
        for t in names: self.assertEqual(desk_mod.add_market(self.desks, t), "")
        self.assertEqual(len(st.symbols), desk_mod.MAX_MARKETS); self.assertIn("At most", desk_mod.add_market(self.desks, "EEE"))

    def test_removing_keeps_the_benchmark_and_open_positions(self):
        self.assertIn("benchmark", desk_mod.remove_market(self.desks, "BTC/USD"))
        self.crypto.put("btc|ETH/USD", 0.5); self.crypto.db.commit()
        self.assertIn("hold", desk_mod.remove_market(self.desks, "ETH/USD"))
        self.crypto.put("btc|ETH/USD", 0.0); self.crypto.db.commit()
        self.assertEqual(desk_mod.remove_market(self.desks, "ETH/USD"), "")
        self.assertEqual(self.crypto.symbols, ["BTC/USD"])
        self.assertTrue(desk_mod.remove_market(self.desks, "ETH/USD"))

    def test_picked_markets_survive_a_restart_and_beat_the_variable(self):
        import tempfile, os
        path = os.path.join(tempfile.mkdtemp(), "s.db")
        d = Desk(path, symbols=["SPY", "QQQ"]); d.add_symbol("IWM")
        self.assertEqual(Desk(path, symbols=["SPY"]).symbols, ["SPY", "QQQ", "IWM"])

    def test_the_markets_api(self):
        import threading, urllib.request, urllib.error
        srv = desk_mod.serve(self.desks, 0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        post = lambda body, h={"X-Desk": "1"}: urllib.request.urlopen(urllib.request.Request(base + "/api/markets", json.dumps(body).encode(), h))
        try:
            self.assertEqual(json.load(post({"add": "AMD"}))["error"], "")
            self.assertEqual(json.load(post({"remove": "AMD"}))["error"], "")
            self.assertTrue(json.load(post({"remove": "SPY"}))["error"])
            with self.assertRaises(urllib.error.HTTPError) as c: post({"add": "AMD"}, {})
            self.assertEqual(c.exception.code, 403)
            with self.assertRaises(urllib.error.HTTPError) as c: post({"nope": 1})
            self.assertEqual(c.exception.code, 400)
        finally:
            srv.shutdown(); srv.server_close()
