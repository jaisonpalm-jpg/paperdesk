import unittest
import predict
from predict import Predict
from test_guard import BookBase, NOW


M = {"yes": 0.50, "id": "x"}


class AnchorTests(unittest.TestCase):
    def test_moving_off_the_market_price_needs_a_citation_or_the_price_stands(self):
        bare = Predict.parse_estimate('{"probability": 0.80, "confidence": "high", "reason": "gut"}', M, NOW)
        self.assertEqual((bare["p"], bare["conf"], bare["side"]), (0.5, "low", None)); self.assertIn("market price stands", bare["reason"])
        near = Predict.parse_estimate('{"probability": 0.51, "confidence": "medium", "reason": "close"}', M, NOW); self.assertEqual(near["p"], 0.51)      # inside the 2 point band
        cited = Predict.parse_estimate('{"probability": 0.80, "confidence": "high", "reason": "r", "cited": "CPI came in hot (BLS, 2026-12-14 13:30 UTC)"}', M, NOW)
        self.assertEqual((cited["p"], cited["side"]), (0.8, "YES")); self.assertIn("CPI", cited["cited"])

    def test_the_prompts_say_to_start_from_the_market_price(self):
        for s in (predict.FORECAST, predict.FORECAST_NEWS): self.assertIn("Start from the market price", s)
        self.assertIn("cited", predict.FORECAST_NEWS)


class GateTests(BookBase, unittest.TestCase):
    def fc(self, n, team, market, out=1):
        self.p.book.put("forecasts", {f"m{i}": {"q": "q", "t": NOW, "p": team, "yes": market, "conf": "medium", "side": None, "end": NOW, "out": out} for i in range(n)})

    def test_it_needs_thirty_resolved_and_a_better_brier_than_the_market(self):
        self.fc(29, 0.9, 0.6); self.assertFalse(self.p.team_gate()["open"])
        self.fc(30, 0.6, 0.9); self.assertFalse(self.p.team_gate()["open"])                   # team error 0.16 against the market's 0.01
        self.fc(30, 0.9, 0.6); g = self.p.team_gate(); self.assertTrue(g["open"]); self.assertLess(g["team_brier"], g["market_brier"])

    def test_a_bet_triggered_from_a_team_estimate_is_refused_until_then(self):
        self.fc(5, 0.9, 0.6)
        r = self.p.act({"a": "buy", "id": "K:KXBTC15M-W-1", "side": "YES", "stake": 25, "team": True}); self.assertIn("cannot trigger bets yet", r["verdict"])
        ok = self.p.act({"a": "buy", "id": "K:KXBTC15M-W-1", "side": "YES", "stake": 25}); self.assertEqual(ok["verdict"], "Filled on paper")           # your own bet is never gated
        self.fc(30, 0.9, 0.6)
        self.assertEqual(self.p.act({"a": "buy", "id": "K:KXBTC15M-W-1", "side": "NO", "stake": 25, "team": True})["verdict"], "Filled on paper")


if __name__ == "__main__": unittest.main()
