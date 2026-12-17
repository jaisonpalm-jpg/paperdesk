import json, threading, unittest, urllib.request
from desk import Desk, serve

def hold(*a, **k): return {"action": "HOLD", "usd": 0, "why": "-"}

class CalendarTests(unittest.TestCase):
    def desk(self):
        d = Desk(":memory:", hold, "x", ["BTC/USD", "ETH/USD"])
        d.log(100.0, "BUY", 1000, 100, "a", "Filled on paper", "BTC/USD"); d.log(200.0, "SELL", 1100, 110, "Take-profit: arm", "Filled on paper", "BTC/USD")
        d.log(300.0, "BUY", 1000, 100, "b", "Filled on paper", "ETH/USD"); d.log(400.0, "SELL", 900, 90, "Stop-loss", "Filled on paper", "ETH/USD")
        d.log(500.0, "BUY", 1000, 100, "open", "Filled on paper", "BTC/USD")
        return d

    def test_closed_trips_only_with_close_time_market_exit_and_net_pnl(self):
        c = self.desk().calendar()
        self.assertEqual([(t["t"], t["symbol"]) for t in c], [(200.0, "BTC/USD"), (400.0, "ETH/USD")])
        self.assertGreater(c[0]["pnl"], 0); self.assertLess(c[1]["pnl"], 0); self.assertEqual(set(c[0]), {"t", "symbol", "pnl", "ret", "exit", "staked", "opened"}); self.assertGreater(c[0]["staked"], 0)

    def test_route(self):
        d = self.desk(); server = serve({"crypto": d}, 0); threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            self.assertEqual(len(json.load(urllib.request.urlopen(base + "/api/calendar?d=crypto"))["trips"]), 2)
            self.assertEqual(len(json.load(urllib.request.urlopen(base + "/api/calendar"))["trips"]), 2)
            with self.assertRaises(Exception): urllib.request.urlopen(base + "/api/calendar?d=nope")
        finally:
            server.shutdown(); server.server_close()

if __name__ == "__main__": unittest.main()
