import json, tempfile, unittest
from pathlib import Path
import autopilot, news, newsaudit
from test_newsaudit import FakeTeam, FakeDesk, T, EVE

MON = 1_800_000_000.0 + 3 * 86400


def fresh():
    a = newsaudit.Audit(Path(tempfile.mkdtemp()) / "a.db"); a.log = lambda *x, **k: None
    for c in a.get("changes", []): pass
    autopilot.EXTRA_WORDS.clear(); news.EXTRA_NAMES.clear(); news.KEEP = 8
    return a


class LearnTests(unittest.TestCase):
    def tearDown(self): autopilot.EXTRA_WORDS.clear(); news.EXTRA_NAMES.clear(); news.KEEP = 8

    def seed_move(self, a, sym, t, titles, sent=False):
        with a.lock: a.db.execute("INSERT INTO moves VALUES (?,?,?)", (sym, t, 0.05)); a.db.commit()
        a.saw(sym, [(t - 1800 - i, ti, "Decrypt") for i, ti in enumerate(titles)], {news.key_of(ti) for ti in titles} if sent else set(), t)

    def test_a_word_before_three_moves_joins_the_fast_list_and_can_be_undone(self):
        a = fresh()
        for k, sym in enumerate(["SOL/USD", "ETH/USD", "AVAX/USD"]):
            self.seed_move(a, sym, MON - 86400 * (k + 1), [f"{sym[:3]} airdrop announced for holders", "Developers meet in Lisbon"])
        for i in range(120): a.saw("BTC/USD", [(MON - 5000 - i, f"Ordinary headline number {i} about markets", "X")], set(), MON - 5000)
        for i in range(3): a.saw("BTC/USD", [(MON - 9000 - i, f"Developers meet in Lisbon, day {i}", "X")], set(), MON - 9000)   # everyday news, also away from moves
        added = a.learn(MON)
        self.assertIn("airdrop", added); self.assertNotIn("developers", added)
        self.assertTrue(autopilot.is_big("Big airdrop for ARB holders"))
        cid = next(c["id"] for c in a.get("changes", []) if c["value"] == "airdrop")
        self.assertEqual(a.undo(cid), ""); self.assertFalse(autopilot.is_big("Big airdrop for ARB holders"))
        self.assertFalse(a.change("word", "airdrop", "", "again"))            # undone by the person: never re-added
        self.assertIsNone(a.learn(MON + 60))                                  # once a week

    def test_cut_headlines_before_moves_raise_the_count_and_quiet_ones_lower_it(self):
        a = fresh()
        for k in range(3): self.seed_move(a, "SOL/USD", MON - 86400 * (k + 1), [f"story {k} a", f"story {k} b"])
        a.learn(MON); self.assertEqual(news.KEEP, 12)
        b = fresh(); b.change("keep", 12, "", "test", MON)
        for k in range(6): self.seed_move(b, "ETH/USD", MON + 8 * 86400 - 86400 * (k + 1), [f"tale {k} a", f"tale {k} b"], sent=True)
        b.learn(MON + 8 * 86400); self.assertEqual(news.KEEP, 8)

    def test_the_second_look_teaches_a_name(self):
        a = fresh()
        a.saw("SUI/USD", [(EVE - 900, "Sui network upgrade", "Decrypt")], set(), EVE)
        feeds = {"Decrypt": (EVE, [(EVE - 600, "Mysten chain halts block production", "Decrypt", "", "")])}
        team = FakeTeam(json.dumps({"flagged": [{"n": 2, "market": "SUI/USD", "why": "outage", "name": "Mysten chain"}]}))
        a.review(team, feeds, EVE)
        self.assertIn("mysten chain", news.EXTRA_NAMES.get("SUI", ()))
        self.assertTrue(news.mentions("SUI/USD", "The Mysten chain is back"))
        again = newsaudit.Audit(a.db and Path(a.db.execute("PRAGMA database_list").fetchone()[2]))   # a restart keeps what was learned
        self.assertIn("mysten chain", news.EXTRA_NAMES.get("SUI", ()))


class AnalyzeTests(unittest.TestCase):
    def tearDown(self): autopilot.EXTRA_WORDS.clear(); news.EXTRA_NAMES.clear(); news.KEEP = 8

    def test_finds_the_biggest_hour_reads_the_headlines_and_offers_suggestions(self):
        a = fresh()
        prices = [1.0] * 60 + [1.0, 1.2, 1.5, 1.71, 1.71] + [1.7] * 10
        m = {"bars": [(T - 900 * (len(prices) - i), p) for i, p in enumerate(prices)]}
        jump_t = m["bars"][63][0]
        def news_fn(sym, now): a.saw(sym, [(jump_t - 1200, "Pepe listed on Coinbase, frog coin soars", "Decrypt"), (jump_t - 50000, "Old story", "X")], set(), now)
        team = FakeTeam(json.dumps({"summary": "A Coinbase listing.", "cause": "news", "tradeable": "maybe", "words": ["listed", "frogs!"], "names": ["frog coin", "kermit"]}))
        out = a.analyze("pepe/usd", team, lambda s: m, news_fn, watched={"BTC/USD"}, now=T)
        self.assertAlmostEqual(out["move"], 71.0, places=1); self.assertEqual(out["heads"], 1)
        self.assertEqual(out["words"], ["listed"]); self.assertEqual(out["names"], ["frog coin"])       # bad word dropped; a name not in the headlines dropped
        self.assertIn("Not watched", team.asked[0]); self.assertIn("+71.0%", team.asked[0])
        self.assertEqual(a.adopt("name", "frog coin", "PEPE/USD"), ""); self.assertTrue(news.mentions("PEPE/USD", "frog coin rallies"))
        self.assertIn("error", a.analyze("not a symbol!", team, lambda s: m, news_fn, now=T))

    def test_no_price_history_still_answers(self):
        a = fresh(); team = FakeTeam(json.dumps({"summary": "No news.", "cause": "no news", "tradeable": "no", "words": [], "names": []}))
        def boom(s): raise KeyError(s)
        out = a.analyze("HYPE/USD", team, boom, lambda s, n: None, now=T)
        self.assertIsNone(out["move"]); self.assertIn("No price history", team.asked[0])


if __name__ == "__main__":
    unittest.main()
