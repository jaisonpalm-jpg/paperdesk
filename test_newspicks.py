import tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
import autopilot, newspicks
from autopilot import Autopilot
from desk import Desk, add_market, remove_market, pos
from test_autopilot import FakeTeam, FakeNews, market

MON = datetime(2026, 12, 14, 16, 0, tzinfo=timezone.utc).timestamp()     # a Monday, 11 am Eastern


def day_bars(rng, price=100.0, n=6, last_change=0.0):
    out = [{"h": price * (1 + rng / 2), "l": price * (1 - rng / 2), "c": price} for _ in range(n - 1)]
    out.append({"h": price * (1 + rng / 2), "l": price * (1 - rng / 2), "c": price * (1 + last_change)})
    return out


class FakeSource:
    def __init__(self, cands, ranges): self.cands, self.ranges, self.calls = cands, ranges, 0
    def ready(self): return True
    def candidates(self, watched, now): self.calls += 1; return [c for c in self.cands if c["symbol"] not in watched]
    def moves(self, syms, now): return {s: {"price": 100, "day": 0.0, "range5": self.ranges[s]} for s in syms if s in self.ranges}


def cand(sym, rng=0.04): return {"symbol": sym, "articles": 4, "headlines": [f"{sym} beats earnings"], "price": 120.0, "day": 0.05, "range5": rng}


def make(replies, cands, ranges, core_seed=True):
    stocks = Desk(":memory:", lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, "Agent team", ["SPY", "QQQ"])
    desks = {"crypto": Desk(":memory:", lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, "t", ["BTC/USD"]), "stocks": stocks}
    team = FakeTeam(replies); team.pickset = []
    src = FakeSource(cands, ranges)
    ap = Autopilot(Path(tempfile.mkdtemp()) / "ap.json", team, desks, FakeNews(), add_market, remove_market, stocks=src)
    if core_seed: ap.seed_core(MON - 86400 * 3)
    return ap, team, stocks, src


STILL_AAPL = {"NVDA": 0.04, "TSLA": 0.05, "AMD": 0.035, "AAPL": 0.011, "META": 0.025}


class CoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.p = mock.patch("desk.fetch_market", lambda sym: market(sym)); cls.p.start()
    @classmethod
    def tearDownClass(cls): cls.p.stop()

    def test_core_stocks_are_added_once_and_a_removed_one_stays_removed(self):
        ap, team, stocks, _ = make([], [], {})
        self.assertEqual(stocks.symbols, ["SPY", "QQQ"] + autopilot.CORE); self.assertEqual(ap.core(), autopilot.CORE)
        remove_market({"stocks": stocks}, "AMD"); self.assertEqual(ap.seed_core(MON), 0); self.assertNotIn("AMD", stocks.symbols)
        self.assertEqual(ap.snapshot(MON)["core"], ["NVDA", "TSLA", "AAPL", "META"])

    def test_a_better_news_stock_swaps_out_the_core_stock_that_is_not_moving(self):
        ap, team, stocks, _ = make(['{"pick": "LLY", "why": "Drug approval news"}'], [cand("LLY", 0.04)], STILL_AAPL)
        self.assertEqual(ap.news_pick(MON), "swap")
        self.assertNotIn("AAPL", stocks.symbols); self.assertIn("LLY", stocks.symbols); self.assertEqual(ap.core(), ["NVDA", "TSLA", "AMD", "LLY", "META"])
        self.assertIn("Swapped AAPL", ap.snapshot(MON)["events"][0]["text"]); self.assertIn("LLY beats earnings", team.asked[0][1])

    def test_only_once_a_weekday_after_the_open(self):
        ap, team, *_ = make(['{"pick": "LLY"}'] * 3, [cand("LLY")], STILL_AAPL)
        self.assertEqual(ap.news_pick(MON - 3 * 3600), "")                                  # 8 am Eastern: too early
        sat = datetime(2026, 12, 12, 16, tzinfo=timezone.utc).timestamp(); self.assertEqual(ap.news_pick(sat), "")
        self.assertEqual(ap.news_pick(MON), "swap"); self.assertEqual(ap.news_pick(MON + 600), ""); self.assertEqual(len(team.asked), 1)

    def test_no_swap_when_every_core_stock_is_moving_it_joins_as_a_team_market_instead(self):
        busy = dict(STILL_AAPL, AAPL=0.03)
        ap, team, stocks, _ = make(['{"pick": "LLY", "why": "news"}'], [cand("LLY")], busy)
        self.assertEqual(ap.news_pick(MON), "extra"); self.assertIn("AAPL", stocks.symbols); self.assertIn("LLY", stocks.symbols)
        self.assertEqual([m["symbol"] for m in ap.get("team_markets", [])], ["LLY"]); self.assertEqual(ap.core(), autopilot.CORE)

    def test_a_quiet_core_stock_with_a_position_or_changed_today_is_not_swapped(self):
        ap, team, stocks, _ = make(['{"pick": "LLY"}'], [cand("LLY")], STILL_AAPL)
        stocks.put(pos("btc", "AAPL"), 3.0)
        self.assertEqual(ap.news_pick(MON), "extra"); self.assertIn("AAPL", stocks.symbols)

    def test_a_stock_swapped_in_is_protected_for_24_hours(self):
        ranges = dict(STILL_AAPL, LLY=0.001, XOM=0.03, TSLA=0.012)          # LLY goes quiet right after joining
        ap, team, stocks, _ = make(['{"pick": "LLY"}', '{"pick": "XOM"}'], [cand("LLY"), cand("XOM", 0.03)], ranges)
        self.assertEqual(ap.news_pick(MON), "swap")                                      # AAPL out
        self.assertEqual(ap.news_pick(MON + 86400 - 600), "swap")                        # next day, under 24 hours: LLY is skipped, TSLA goes
        self.assertIn("LLY", ap.core()); self.assertNotIn("TSLA", stocks.symbols)

    def test_a_pick_that_moves_less_than_the_quiet_core_stock_swaps_nothing(self):
        ap, team, stocks, _ = make(['{"pick": "XOM"}'], [cand("XOM", 0.008)], STILL_AAPL)
        self.assertEqual(ap.news_pick(MON), "extra"); self.assertIn("AAPL", stocks.symbols)

    def test_an_open_slot_is_filled_first(self):
        ap, team, stocks, _ = make(['{"pick": "LLY"}'], [cand("LLY")], STILL_AAPL)
        remove_market({"stocks": stocks}, "META")
        self.assertEqual(ap.news_pick(MON), "fill"); self.assertIn("LLY", ap.core()); self.assertIn("AAPL", stocks.symbols)

    def test_passing_bad_replies_and_unknown_tickers_change_nothing(self):
        for reply in ('{"pick": null, "why": "nothing solid"}', '{"pick": "ZZZZ"}', "no json here", RuntimeError("down")):
            ap, team, stocks, _ = make([reply], [cand("LLY")], STILL_AAPL)
            before = list(stocks.symbols); self.assertIn(ap.news_pick(MON), ("none", "")); self.assertEqual(stocks.symbols, before)

    def test_off_without_the_switch_the_team_or_candidates(self):
        ap, team, *_ = make(['{"pick": "LLY"}'], [cand("LLY")], STILL_AAPL); ap.set_on("newspick", False); self.assertEqual(ap.news_pick(MON), "")
        ap, team, *_ = make(['{"pick": "LLY"}'], [cand("LLY")], STILL_AAPL); team.on = False; self.assertEqual(ap.news_pick(MON), "")
        ap, team, *_ = make(['{"pick": "LLY"}'], [], STILL_AAPL); self.assertEqual(ap.news_pick(MON), "none"); self.assertEqual(team.asked, [])


class SourceTests(unittest.TestCase):
    def test_tally_counts_tagged_tickers_and_skips_funds_round_ups_and_watched(self):
        items = [{"headline": "Nvidia beats", "symbols": ["NVDA"]}, {"headline": "Chips rally", "symbols": ["NVDA", "AMD", "SPY"]},
                 {"headline": "Everything moves", "symbols": list("ABCDEFG")}, {"headline": "AMD deal", "symbols": ["AMD"]}, {"headline": "x", "symbols": ["BRK.B"]}]
        t = newspicks.tally(items, {"AMD"}); self.assertEqual(list(t), ["NVDA"]); self.assertEqual(len(t["NVDA"]), 2)

    def test_movement_from_daily_bars(self):
        m = newspicks.movement(day_bars(0.03, last_change=0.02)); self.assertAlmostEqual(m["day"], 0.02); self.assertAlmostEqual(m["range5"], 0.03, places=2)
        self.assertIsNone(newspicks.movement([{"h": 1, "l": 1, "c": 1}]))

    def test_candidates_need_two_articles_a_price_floor_and_bars(self):
        def get(url, body=None, headers=None):
            if "news" in url: return {"news": [{"headline": f"h{i}", "symbols": [s]} for i, s in enumerate(["LLY", "LLY", "PENY", "PENY", "ONE", "NOB", "NOB"])]}
            return {"bars": {"LLY": day_bars(0.03, 800), "PENY": day_bars(0.2, 2.0)}}
        out = newspicks.Source(get, {"k": "v"}).candidates(["SPY"], MON)
        self.assertEqual([c["symbol"] for c in out], ["LLY"]); self.assertEqual(out[0]["articles"], 2)
        self.assertFalse(newspicks.Source(get, {}).ready())


if __name__ == "__main__":
    unittest.main()
