import os, tempfile, unittest
from predict import Book, Predict, QFEE

NOW = 2_000_000_000.0


class QuickScoreTests(unittest.TestCase):
    def setUp(self):
        self.book = Book(os.path.join(tempfile.mkdtemp(), "p.db"))
        self.p = Predict(self.book, lambda *a, **k: {}, None, now=lambda: NOW, log=lambda *a, **k: None)

    def add(self, why, status, entry=0.5, cost=25.0, market="K:X", closed=NOW - 3600):
        shares = cost * (1 - QFEE) / entry
        payout = shares if status == "won" else 0.0 if status == "lost" else (status if isinstance(status, float) else None)
        st = "sold" if isinstance(status, float) else status
        with self.book.lock:
            self.book.db.execute("INSERT INTO bets (market, question, side, shares, cost, entry, opened, end, status, why, url, closed, payout) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (market, "q", "YES", shares, cost, entry, closed - 900, closed, st, why, "", closed, payout))
            self.book.db.commit()

    def test_each_rule_gets_its_own_row_and_the_total_adds_them_up(self):
        for _ in range(3): self.add("Rule: 60% chance", "won")
        self.add("Rule: 60% chance", "lost"); self.add("Weather: NYC forecast", "lost", entry=0.2); self.add("Index: 55%", "won", entry=0.4)
        self.add("Your bet", 30.0)                                           # sold for $30: a winner
        self.add("Rule: open one", "open"); self.add("Rule: polymarket", "won", market="0xabc")   # open and non-Kalshi bets are left out
        o = self.p.quick_score(NOW); rows = {r["name"]: r for r in o["rows"]}
        self.assertEqual(list(rows), ["Crypto rule", "Stock rule", "Temperature rule", "TSA rule", "Forex rule", "Your bets"])
        c = rows["Crypto rule"]; self.assertEqual((c["n"], c["won"]), (4, 3)); self.assertAlmostEqual(c["win_rate"], 0.75)
        self.assertAlmostEqual(c["pnl"], round(3 * (25 * (1 - QFEE) / 0.5 - 25) - 25, 2)); self.assertAlmostEqual(c["need"], 0.5 / (1 - QFEE))
        self.assertEqual(rows["Temperature rule"]["won"], 0); self.assertEqual(rows["Your bets"]["won"], 1)
        t = o["total"]; self.assertEqual(t["n"], 7); self.assertAlmostEqual(t["pnl"], round(sum(r["pnl"] for r in rows.values()), 2), places=1)
        self.assertIn("Too early", o["verdict"])

    def test_empty_book_shows_the_three_rules_with_nothing_yet_and_no_own_row(self):
        o = self.p.quick_score(NOW)
        self.assertEqual([r["name"] for r in o["rows"]], ["Crypto rule", "Stock rule", "Temperature rule", "TSA rule", "Forex rule"])
        self.assertTrue(all(r["n"] == 0 and r["win_rate"] is None and r["ret"] is None for r in o["rows"]))

    def test_the_week_column_only_counts_the_last_seven_days(self):
        self.add("Rule: a", "won", closed=NOW - 3600); self.add("Rule: b", "lost", closed=NOW - 10 * 86400)
        c = self.p.quick_score(NOW)["rows"][0]; self.assertAlmostEqual(c["week"], round(25 * (1 - QFEE) / 0.5 - 25, 2))

    def test_with_enough_bets_the_verdict_names_the_rules_that_make_money(self):
        for i in range(30): self.add("Rule: a", "won" if i % 3 else "lost")
        for i in range(30): self.add("Weather: b", "lost" if i % 3 else "won", entry=0.5)
        v = self.p.quick_score(NOW)["verdict"]; self.assertIn("Crypto rule", v); self.assertNotIn("Temperature rule", v)


if __name__ == "__main__":
    unittest.main()
