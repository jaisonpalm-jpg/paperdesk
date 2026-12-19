import csv, io, json, os, tempfile, threading, unittest, urllib.request
import desk
from predict import Book, Predict, QFEE

NOW = 2_000_000_000.0     # 2033-05-18 03:33:20 UTC, daylight time in New York


class TradeLogTests(unittest.TestCase):
    def setUp(self):
        self.book = Book(os.path.join(tempfile.mkdtemp(), "p.db"))
        self.p = Predict(self.book, lambda *a, **k: {}, None, now=lambda: NOW, log=lambda *a, **k: None)

    def add(self, why, status, market="K:KXHIGHNY-26DEC17-B43.5", question="NYC high 43-44?", cost=25.0, entry=0.5, payout=None, opened=NOW - 7200):
        with self.book.lock:
            cur = self.book.db.execute("INSERT INTO bets (market, question, side, shares, cost, entry, opened, end, status, why, url, closed, payout) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                       (market, question, "NO", cost * (1 - QFEE) / entry, cost, entry, opened, NOW - 3600, status, why, "", None if status == "open" else NOW - 3600, payout))
            self.book.db.commit(); return cur.lastrowid

    def test_rows_carry_the_rules_own_numbers_and_new_york_times(self):
        a = self.add("Weather: NYC", "won", payout=40.0); self.book.put("rulelog", {str(a): {"fair": 0.62, "edge": 0.091, "left": 900}})
        self.add("Rule: 60%", "lost", payout=0.0, market="K:KXBTC15M-X", question="BTC up?"); self.add("Weather: NYC", "open")
        rows = self.p.trades("all"); self.assertEqual([r["id"] for r in rows], sorted(r["id"] for r in rows)); self.assertEqual(len(rows), 3)
        r = rows[0]
        self.assertEqual((r["rule"], r["ticker"], r["side"], r["stake"], r["model_prob"], r["edge_after_fee"], r["outcome"], r["pnl"]), ("Temperature rule", "KXHIGHNY-26DEC17-B43.5", "NO", 25.0, 0.62, 0.091, "won", 15.0))
        self.assertEqual(r["fee"], round(25 * QFEE, 2)); self.assertEqual(r["placed_at"], "2033-05-17T21:33:20-04:00"); self.assertEqual(r["settled_at"], "2033-05-17T22:33:20-04:00")
        self.assertEqual(rows[1]["pnl"], -25.0); self.assertEqual(rows[1]["model_prob"], "")                      # no log entry: left blank, not invented
        self.assertEqual((rows[2]["outcome"], rows[2]["pnl"], rows[2]["settled_at"]), ("open", "", ""))

    def test_winter_times_use_the_winter_offset_and_rules_filter(self):
        self.add("Index: 55%", "won", payout=45.0, opened=1_798_000_000.0)                                      # a December moment
        self.assertTrue(self.p.trades("stock")[0]["placed_at"].endswith("-05:00"))
        self.add("FX: EUR", "won", payout=45.0)
        self.assertEqual([r["rule"] for r in self.p.trades("forex")], ["Forex rule"]); self.assertEqual(self.p.trades("tsa"), []); self.assertEqual(len(self.p.trades("all")), 2)


class TradeRouteTests(unittest.TestCase):
    def setUp(self):
        self.book = Book(os.path.join(tempfile.mkdtemp(), "p.db"))
        self.p = Predict(self.book, lambda *a, **k: {}, None, now=lambda: NOW, log=lambda *a, **k: None)
        with self.book.lock:
            self.book.db.execute("INSERT INTO bets (market, question, side, shares, cost, entry, opened, end, status, why, url, closed, payout) VALUES ('K:T1','=HYPERLINK(\"x\")','YES',48,25,0.5,?,?,'lost','Rule: 60%','',?,0)", (NOW - 900, NOW, NOW)); self.book.db.commit()
        self.s = desk.serve(desk.Desk(":memory:"), 0, None, "correct horse battery", predict=self.p)
        threading.Thread(target=self.s.serve_forever, daemon=True).start(); self.base = f"http://127.0.0.1:{self.s.server_address[1]}"

    def tearDown(self):
        self.s.shutdown(); self.s.server_close()

    def get(self, path, cookie=None):
        req = urllib.request.Request(self.base + path, headers={"Cookie": cookie} if cookie else {})
        try: r = urllib.request.urlopen(req)
        except urllib.error.HTTPError as e: r = e
        return r.code, r.headers, r.read()

    def login(self):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k): return None
        try: r = urllib.request.build_opener(NoRedirect).open(urllib.request.Request(self.base + "/login", data=b"password=correct+horse+battery"))
        except urllib.error.HTTPError as e: r = e
        return r.headers["Set-Cookie"].split(";")[0]

    def test_needs_login_and_gives_json_or_a_csv_download(self):
        self.assertEqual(self.get("/api/predict/trades?format=csv")[0], 401)
        c = self.login()
        code, h, body = self.get("/api/predict/trades?format=json&rule=crypto", c); j = json.loads(body)
        self.assertEqual((code, j["timezone"], len(j["trades"]), j["trades"][0]["ticker"]), (200, "America/New_York", 1, "T1"))
        code, h, body = self.get("/api/predict/trades?format=csv", c)
        self.assertIn("attachment", h["Content-Disposition"]); self.assertIn("text/csv", h["Content-Type"])
        rows = list(csv.DictReader(io.StringIO(body.decode()))); self.assertEqual(list(rows[0]), list(Predict.TRADE_FIELDS))
        self.assertTrue(rows[0]["question"].startswith("'="))                                                  # never a live formula in a spreadsheet


if __name__ == "__main__":
    unittest.main()
