import unittest
from desk import Desk


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.d = Desk(":memory:", symbols=["BTC/USD", "ETH/USD"])

    def test_chat_is_per_market_newest_first_and_carries_the_agent_notes(self):
        self.d.log(1000.0, "BUY", 2000, 100, "Trend up", "Filled on paper", "BTC/USD", {"chart": "Uptrend", "skeptic": "Fake breakout?"})
        self.d.log(1100.0, "HOLD", 0, 100, "Waiting", "No order", "BTC/USD")
        self.d.log(1200.0, "SELL", 5, 1, "Stop-loss", "Filled on paper", "ETH/USD")
        btc = self.d.snapshot("BTC/USD")["chat"]
        self.assertEqual([x["action"] for x in btc], ["HOLD", "BUY"])
        self.assertEqual(btc[1]["notes"], {"chart": "Uptrend", "skeptic": "Fake breakout?"}); self.assertIsNone(btc[0]["notes"])
        self.assertEqual([x["why"] for x in self.d.snapshot("ETH/USD")["chat"]], ["Stop-loss"])

    def test_only_the_latest_eight_and_bad_notes_do_not_break_it(self):
        for i in range(12): self.d.log(1000.0 + i, "HOLD", 0, 100, f"w{i}", "No order", "BTC/USD")
        self.d.db.execute("UPDATE log SET notes='{not json' WHERE why='w11'"); self.d.db.execute("UPDATE log SET notes='[1,2]' WHERE why='w10'")
        chat = self.d.snapshot("BTC/USD")["chat"]
        self.assertEqual(len(chat), 8); self.assertEqual(chat[0]["why"], "w11")
        self.assertIsNone(chat[0]["notes"]); self.assertIsNone(chat[1]["notes"])

    def test_the_original_log_columns_are_unchanged(self):
        self.d.log(1000.0, "HOLD", 0, 100, "w", "No order", "BTC/USD")
        self.assertEqual(set(self.d.snapshot()["log"][0]), set(Desk.COLUMNS))


if __name__ == "__main__":
    unittest.main()
