import json, threading, time, unittest, urllib.request

import stats
from desk import Desk, serve, fee_of
from test_desk import market


def fresh(**kw):
    d = Desk(":memory:", lambda closes, held: {"action": "HOLD", "usd": 0, "why": "-"}, symbols=["BTC/USD", "ETH/USD"], **kw)
    m = market(); m["time"] = time.time()
    d.tick(m, now=m["time"])
    return d


class ManualTests(unittest.TestCase):
    def test_buy_fills_at_the_ask_with_the_fee_and_is_marked_manual(self):
        d = fresh()
        r = d.manual("BTC/USD", "buy", 1000)
        self.assertEqual((r["error"], r["verdict"]), ("", "Filled on paper")); self.assertEqual(r["price"], 100_010.0)
        self.assertAlmostEqual(d.snapshot()["cash"], 100_000 - 1000 * 1.0025)
        self.assertEqual(d.snapshot()["log"][0]["why"], "Manual order by you")

    def test_the_risk_gate_applies_to_people_too(self):
        d = fresh()
        self.assertIn("over max order size", d.manual("BTC/USD", "BUY", 9000)["verdict"])
        self.assertIn("bad order size", d.manual("BTC/USD", "BUY", float("nan"))["verdict"])
        self.assertIn("bad order size", d.manual("BTC/USD", "BUY", -5)["verdict"])
        d.set_halt(True)
        self.assertIn("halted", d.manual("BTC/USD", "BUY", 100)["verdict"])
        d.set_halt(False)
        self.assertIn("nothing to sell", d.manual("BTC/USD", "SELL", 100)["verdict"])
        self.assertEqual(d.snapshot()["cash"], 100_000)

    def test_stale_price_blocks(self):
        d = fresh()
        self.assertIn("stale", d.manual("BTC/USD", "BUY", 100, now=time.time() + 600)["verdict"])

    def test_sell_is_capped_to_what_is_held_and_sell_all_empties_the_position(self):
        d = fresh()
        d.manual("BTC/USD", "BUY", 1000)
        r = d.manual("BTC/USD", "SELL", 999_999)
        self.assertEqual(r["verdict"], "Filled on paper"); self.assertLess(r["usd"], 1000)
        self.assertAlmostEqual(d.qty("BTC/USD"), 0, places=9)
        self.assertAlmostEqual(d.get("cost", 0.0), 0, places=6)

    def test_bad_input_is_an_error_not_a_crash(self):
        d = fresh()
        for args in [("DOGE/USD", "BUY", 100), ("BTC/USD", "HOLD", 100), ("BTC/USD", "BUY", "lots"), ("BTC/USD", "BUY", None)]:
            self.assertNotEqual(d.manual(*args)["error"], "")
        self.assertEqual(Desk(":memory:", symbols=["BTC/USD"]).manual("BTC/USD", "BUY", 100)["error"], "No price for that market yet.")

    def test_manual_fills_send_no_alert_but_count_in_the_stats_as_manual(self):
        d = fresh(); got = []
        d.alert = lambda *a: got.append(a)
        d.manual("BTC/USD", "BUY", 1000); d.manual("BTC/USD", "SELL", 999_999)
        self.assertEqual(got, [])
        s = d.stats()
        self.assertEqual(s["summary"]["trades"], 1); self.assertEqual(s["summary"]["by_exit"].keys(), {"Manual"})

    def test_risk_numbers(self):
        d = fresh()
        r = d.risk("BTC/USD")
        self.assertEqual((r["total"]["used"], r["symbol"]["used"], r["loss"]["used"]), (0, 0, 0)); self.assertNotIn("stop", r)
        d.manual("BTC/USD", "BUY", 5000)
        r = d.risk("BTC/USD")
        self.assertAlmostEqual(r["total"]["used"], 5000 / d.account("BTC/USD")[2], places=3)
        self.assertEqual(r["total"]["limit"], d.limit("max_total")); self.assertEqual(r["symbol"]["limit"], d.limit("max_symbol"))
        self.assertIn("stop", r); self.assertEqual(r["stop"]["limit"], d.limit("stop_loss")); self.assertGreaterEqual(r["stop"]["used"], 0)
        self.assertEqual(d.risk("ETH/USD")["symbol"]["used"], 0)
        self.assertIn("risk", d.snapshot())

    def test_stats_reason_for_manual(self):
        self.assertEqual(stats.reason_of("Manual order by you"), "Manual")
        self.assertEqual(stats.reason_of("Stop-loss: x"), "Stop-loss")


class ApiTests(unittest.TestCase):
    def test_order_over_http_needs_the_header_and_reports_the_verdict(self):
        d = fresh()
        server = serve({"crypto": d}, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        post = lambda body, hdr={"X-Desk": "1"}: urllib.request.urlopen(urllib.request.Request(base + "/api/order", json.dumps(body).encode(), hdr, method="POST"))
        try:
            r = json.load(post({"d": "crypto", "s": "BTC/USD", "side": "BUY", "usd": 500}))
            self.assertEqual(r["verdict"], "Filled on paper")
            self.assertIn("over max order", json.load(post({"d": "crypto", "s": "BTC/USD", "side": "BUY", "usd": 9000}))["verdict"])
            with self.assertRaises(urllib.error.HTTPError) as e: post({"d": "crypto", "s": "BTC/USD", "side": "BUY", "usd": 5}, {})
            self.assertEqual(e.exception.code, 403)
            with self.assertRaises(urllib.error.HTTPError) as e: post({"d": "nope", "s": "BTC/USD", "side": "BUY", "usd": 5})
            self.assertEqual(e.exception.code, 400)
        finally:
            server.shutdown(); server.server_close()


if __name__ == "__main__":
    unittest.main()
