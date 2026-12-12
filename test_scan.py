import json, threading, unittest, urllib.request, urllib.error

import desk as desk_mod
import scan
from agents import Team
from desk import Desk, serve
from test_agents import ENV, fake

MOVERS = {"gainers": [{"symbol": "NVDA", "percent_change": 6.2, "change": 8, "price": 140.0},
                      {"symbol": "PENNY", "percent_change": 90.0, "change": 1, "price": 0.4},
                      {"symbol": "ABC.WS", "percent_change": 40.0, "change": 1, "price": 9.0},
                      {"symbol": "SPY", "percent_change": 0.5, "change": 3, "price": 690.0}],
          "losers": [{"symbol": "TSLA", "percent_change": -4.1, "change": -10, "price": 240.0}]}
ACTIVES = {"most_actives": [{"symbol": "TSLA", "volume": 9e7, "trade_count": 1}, {"symbol": "NVDA", "volume": 5e7, "trade_count": 1}]}
CRYPTO = {"gainers": [{"symbol": "SOL/USD", "percent_change": 8.0, "change": 12, "price": 150.0}, {"symbol": "BTC/USD", "percent_change": 1.0, "change": 1, "price": 96000.0}],
          "losers": [{"symbol": "DOGE/USD", "percent_change": -9.0, "change": -1, "price": 0.2}, {"symbol": "weird", "percent_change": 3, "change": 1, "price": 1}]}


def feed(url, body=None, headers=None):
    if "/crypto/movers" in url: return CRYPTO
    if "/stocks/movers" in url: return MOVERS
    if "/most-actives" in url: return ACTIVES
    raise RuntimeError(url)


class UniverseTests(unittest.TestCase):
    def test_filters_out_penny_stocks_odd_symbols_and_what_is_already_watched(self):
        rows = scan.universe(feed, {}, {"SPY", "BTC/USD"})
        syms = [r["symbol"] for r in rows]
        self.assertEqual(sorted(syms), ["DOGE/USD", "NVDA", "SOL/USD", "TSLA"])
        self.assertNotIn("PENNY", syms); self.assertNotIn("ABC.WS", syms); self.assertNotIn("weird", syms)

    def test_most_active_stocks_come_first_and_crypto_is_ranked_by_size_of_move(self):
        rows = scan.universe(feed, {}, set())
        stocks = [r for r in rows if r["kind"] == "stock"]
        self.assertTrue(all(r["active"] for r in stocks[:2]))
        self.assertEqual([r["symbol"] for r in rows if r["kind"] == "crypto"][:2], ["DOGE/USD", "SOL/USD"])

    def test_stocks_can_be_left_out_when_the_market_is_closed(self):
        self.assertTrue(all(r["kind"] == "crypto" for r in scan.universe(feed, {}, set(), stocks=False)))


def team_with(reply):
    t = Team(":memory:", fake({"Market Scout": reply}, []), {**ENV}, lambda c, h: {"action": "HOLD", "usd": 0, "why": "rules"})
    t.set_agent("scout", True)
    return t


class ScanTests(unittest.TestCase):
    ROWS = scan.universe(feed, {}, set())

    def test_picks_wait_for_approval_and_only_use_symbols_from_the_list(self):
        t = team_with(json.dumps({"picks": [{"symbol": "NVDA", "why": "up 6% on heavy volume"}, {"symbol": "MADEUP", "why": "x"}]}))
        self.assertEqual(t.scan(self.ROWS, now=1000), 1)
        p = t.snapshot()["picks"]
        self.assertEqual([x["symbol"] for x in p], ["NVDA"])
        self.assertEqual(p[0]["status"], "new")

    def test_at_most_three_picks_and_no_repeats_within_a_day(self):
        every = json.dumps({"picks": [{"symbol": r["symbol"], "why": "w"} for r in self.ROWS]})
        t = team_with(every)
        self.assertEqual(t.scan(self.ROWS, now=1000), 3)
        t.set_pick(t.picks()[0]["symbol"], "dismissed")
        self.assertEqual(t.scan(self.ROWS, now=2000), 3)  # the three from before are not offered again
        self.assertEqual(t.scan(self.ROWS, now=2500), 0)  # and nothing is left to offer
        for q in t.snapshot()["picks"]: t.set_pick(q["symbol"], "dismissed")
        self.assertEqual(t.scan(self.ROWS, now=3000 + 86400), 3)  # a day later they can come back

    def test_a_scan_only_runs_when_due_and_the_scout_is_on(self):
        t = team_with("{}")
        self.assertTrue(t.scan_due(now=10000))
        t.scan(self.ROWS, now=10000)
        self.assertFalse(t.scan_due(now=10000 + 600))
        self.assertTrue(t.scan_due(now=10000 + 1800))
        t.set_agent("scout", False)
        self.assertFalse(t.scan_due(now=10 ** 9))

    def test_a_bad_reply_is_explained_and_stores_nothing(self):
        t = team_with("I like NVDA")
        self.assertEqual(t.scan(self.ROWS, now=1000), 0)
        self.assertIn("not JSON", {a["id"]: a["last"] for a in t.snapshot()["agents"]}["scout"]["error"])
        self.assertEqual(t.picks(), [])


class PicksApiTests(unittest.TestCase):
    def setUp(self):
        self.real = desk_mod.get_json
        def prices(url, body=None, headers=None):
            if "/crypto/us/latest/quotes?" in url: return {"quotes": {"SOL/USD": {"bp": 150.0, "ap": 150.1, "t": "2026-12-11T15:00:00Z"}}}
            return {"bars": {"SOL/USD": [{"t": "2026-12-11T14:00:00Z", "o": 1, "h": 2, "l": 1, "c": 1.5}]}}
        desk_mod.get_json = prices
        self.team = team_with(json.dumps({"picks": [{"symbol": "SOL/USD", "why": "up 8%"}, {"symbol": "DOGE/USD", "why": "down 9%"}]}))
        self.team.scan(scan.universe(feed, {}, set(), stocks=False), now=1000)
        self.desk = Desk(":memory:", symbols=["BTC/USD", "ETH/USD"])
        self.server = serve({"crypto": self.desk, "stocks": Desk(":memory:", symbols=["SPY"])}, 0, team=self.team)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        desk_mod.get_json = self.real
        self.server.shutdown(); self.server.server_close()

    def post(self, body, header=True):
        req = urllib.request.Request(self.base + "/api/picks", json.dumps(body).encode(), {"X-Desk": "1"} if header else {})
        try:
            with urllib.request.urlopen(req) as r: return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, {}

    def test_adding_a_pick_puts_it_on_the_desk_and_clears_it(self):
        self.assertEqual(self.post({"add": "SOL/USD"})[1], {"error": ""})
        self.assertIn("SOL/USD", self.desk.symbols)
        self.assertEqual([p["symbol"] for p in self.team.snapshot()["picks"]], ["DOGE/USD"])
        self.assertEqual(self.team.picks()[0]["by"], "you")

    def test_dismissing_leaves_the_desk_alone(self):
        self.assertEqual(self.post({"dismiss": "DOGE/USD"})[1], {"error": ""})
        self.assertNotIn("DOGE/USD", self.desk.symbols)
        self.assertEqual([p["symbol"] for p in self.team.snapshot()["picks"]], ["SOL/USD"])

    def test_only_waiting_picks_can_be_added_and_a_page_needs_the_header(self):
        self.assertTrue(self.post({"add": "NVDA"})[1]["error"])
        self.assertNotIn("NVDA", self.desk.symbols)
        self.assertEqual(self.post({"add": "SOL/USD"}, header=False)[0], 403)


if __name__ == "__main__":
    unittest.main()
