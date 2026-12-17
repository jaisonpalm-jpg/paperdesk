import json, tempfile, unittest
from pathlib import Path
import news, newsaudit
from autopilot import is_big

T = 1_800_000_000.0   # 08:00 UTC
EVE = T + 15 * 3600 + 60   # 23:01 UTC


class FakeDesk:
    def __init__(self, sym, prices, t=T):
        self.symbols = [sym]
        self.markets = {sym: {"bars": [(t - 900 * (len(prices) - 1 - i), p) for i, p in enumerate(prices)]}}


class FakeTeam:
    def __init__(self, reply): self.reply, self.asked = reply, []
    def configured(self): return True
    def is_on(self, r): return True
    def paused(self, now=None): return False
    def ask(self, rid, user, now=None, system=None, **k): self.asked.append(user); return self.reply


class AuditTests(unittest.TestCase):
    def setUp(self): self.a = newsaudit.Audit(Path(tempfile.mkdtemp()) / "a.db")

    def test_a_sharp_move_lists_the_headlines_before_it_with_their_marks(self):
        self.a.saw("SOL/USD", [(T - 1800, "Solana jumps after ETF filing", "Decrypt"), (T - 2400, "Quiet day for Solana devs", "Decrypt")],
                   {news.key_of("Solana jumps after ETF filing")}, T)
        self.assertEqual(self.a.check({"crypto": FakeDesk("SOL/USD", [100, 100, 100, 100, 101, 102, 103.5])}, T), 1)
        self.assertEqual(self.a.check({"crypto": FakeDesk("SOL/USD", [100, 100, 100, 100, 101, 102, 104])}, T + 60), 0)   # once per two hours
        r = self.a.report(T)
        self.assertEqual(r["catch"], {"moves": 1, "with_news": 1, "heads": 2, "sent": 1, "big": 1})
        m = r["moves"][0]; self.assertEqual(m["pct"], 3.5)
        self.assertEqual([(h["sent"], h["big"]) for h in m["heads"]], [(True, True), (False, False)])

    def test_small_moves_and_stale_prices_are_ignored(self):
        self.assertEqual(self.a.check({"crypto": FakeDesk("BTC/USD", [100, 100, 100, 100, 100, 100, 101])}, T), 0)
        self.assertEqual(self.a.check({"crypto": FakeDesk("BTC/USD", [100] * 6 + [110], t=T - 3600)}, T), 0)
        self.assertEqual(self.a.check({"fx": FakeDesk("EUR_USD", [1.0] * 6 + [1.006])}, T), 1)   # currencies count from 0.5%

    def test_the_daily_second_look_reads_cut_and_unmatched_headlines(self):
        self.a.saw("NVDA", [(EVE - 600, "Nvidia guidance cut", "Benzinga"), (EVE - 300, "Nvidia hosts event", "Benzinga")], {news.key_of("Nvidia hosts event")}, EVE)
        feeds = {"Decrypt": (EVE, [(EVE - 900, "Sui network halts after bug", "Decrypt", "", "")]), "MarketWatch": (EVE, [(EVE - 900, "Stocks mixed", "MarketWatch", "", "")])}
        team = FakeTeam(json.dumps({"flagged": [{"n": 1, "market": "NVDA", "why": "guidance"}, {"n": 2, "market": "SUI/USD", "why": "outage"}, {"n": 9}]}))
        self.assertIsNone(self.a.review(team, feeds, T))                         # before the hour
        out = self.a.review(team, feeds, EVE)
        self.assertEqual(out["read"], 2); self.assertIn("Nvidia guidance cut", team.asked[0]); self.assertNotIn("hosts event", team.asked[0]); self.assertNotIn("Stocks mixed", team.asked[0])
        self.assertEqual([f["reason"] for f in out["flagged"]], ["cut: not among the newest 8", "matched no market"])
        self.assertIsNone(self.a.review(team, feeds, EVE + 60))                  # once a day
        self.assertEqual(self.a.report(EVE)["review"]["read"], 2)

    def test_a_bad_answer_is_logged_not_saved(self):
        self.a.log = lambda m: None
        self.a.saw("NVDA", [(EVE - 600, "Nvidia guidance cut", "Benzinga")], set(), EVE)
        self.assertIsNone(self.a.review(FakeTeam("no json here"), {}, EVE)); self.assertIsNone(self.a.report(EVE)["review"])


class WordTests(unittest.TestCase):
    def test_plain_move_words_now_trigger_a_fast_decision(self):
        for t in ("Tesla drops 8% on deliveries", "Bitcoin jumps past $100k", "Ether slides as whales sell", "AMD shares sank", "Sell-off hits chip stocks"):
            self.assertTrue(is_big(t), t)
        self.assertFalse(is_big("Apple hosts developer conference in June"))

    def test_newer_coins_match_by_full_name(self):
        self.assertTrue(news.mentions("HYPE/USD", "Hyperliquid volume hits a record"))
        self.assertTrue(news.mentions("SUI/USD", "Sui network restarts"))
        self.assertFalse(news.mentions("NEAR/USD", "Bitcoin trades near record"))


class HookTests(unittest.TestCase):
    def test_symbol_news_records_cut_headlines(self):
        rows = [(T - 60 * i, f"Solana story number {i}", "Decrypt", "", "") for i in range(12)]
        n = news.SymbolNews(lambda *a, **k: {}, {}, None, get_raw=lambda url: b"")
        n.feed = lambda name, now: rows if name == "Decrypt" else []
        n.audit = newsaudit.Audit(Path(tempfile.mkdtemp()) / "a.db")
        self.assertEqual(len(n("SOL/USD", T)), 8)
        got = n.audit.db.execute("SELECT COUNT(*), SUM(sent) FROM heads").fetchone()
        self.assertEqual(got, (12, 8))


if __name__ == "__main__":
    unittest.main()
