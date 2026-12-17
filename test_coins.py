import unittest
from unittest import mock
import coins, copytrade, short
from autopilot import Autopilot
from desk import Desk
from test_autopilot import make, market, T
from test_copytrade import FakeWatch, fill

DAY_LATE = T + 7 * 3600   # 15:00 UTC, after the daily volume check hour


def hl_reply(rows):
    return [{"universe": [{"name": n, **({"isDelisted": True} if d else {})} for n, v, d in rows]}, [{"dayNtlVlm": str(v)} for n, v, d in rows]]


def priced(*ok):
    def fetch(sym):
        if sym.split("/")[0] not in ok and "/" in sym: raise ValueError("no such coin")
        return market(sym)
    return mock.patch("desk.fetch_market", fetch)


class RankTests(unittest.TestCase):
    def test_busiest_first_and_odd_or_delisted_names_skipped(self):
        r = hl_reply([("ETH", 5e9, False), ("BTC", 9e9, False), ("kPEPE", 8e9, False), ("OLD", 7e9, True), ("SOL", 1e9, False), ("ZERO", 0, False)])
        self.assertEqual(coins.ranked(r), ["BTC", "ETH", "SOL"])


class AddCoinTests(unittest.TestCase):
    def setUp(self):
        self.ap = make()[0]
        self.crypto = self.ap.desks["crypto"]

    def test_adds_a_coin_the_feed_carries_and_remembers_one_it_does_not(self):
        with priced("SOL"):
            self.assertEqual(self.ap.add_coin("SOL/USD", "Whale traded it", T), "added")
            self.assertIn("SOL/USD", self.crypto.symbols)
            self.assertEqual(self.ap.add_coin("HYPE/USD", "Whale traded it", T), "the price feed does not carry it")
        self.assertIn("HYPE/USD", self.ap.get("no_price", {}))
        self.assertIn("SOL/USD", [m["symbol"] for m in self.ap.snapshot(T)["team_markets"]])

    def test_the_setting_turns_it_off(self):
        self.ap.set_on("coins", False)
        with priced("SOL"): self.assertEqual(self.ap.add_coin("SOL/USD", "x", T), "the coin setting is off")

    def test_when_full_the_oldest_idle_coin_makes_room_but_a_held_one_stays(self):
        with priced("SOL", "DOGE", "XRP", "AVAX", "LINK", "LTC"):
            for i, c in enumerate(["SOL", "DOGE", "XRP", "AVAX"]): self.ap.add_coin(c + "/USD", "x", T + i)
            cl = Desk(":memory:", copytrade.agent, "Copy longs", list(self.crypto.symbols)); self.ap.copy_desks = [cl]
            with mock.patch.object(cl, "qty", lambda s: 1.0 if s == "SOL/USD" else 0):
                self.assertEqual(self.ap.add_coin("LINK/USD", "x", T + 10), "added")
        self.assertIn("SOL/USD", self.crypto.symbols); self.assertNotIn("DOGE/USD", self.crypto.symbols); self.assertIn("LINK/USD", self.crypto.symbols)

    def test_idle_coins_go_after_a_week(self):
        with priced("SOL"): self.ap.add_coin("SOL/USD", "x", T)
        self.assertEqual(self.ap.prune_coins(T + 8 * 86400), 1); self.assertNotIn("SOL/USD", self.crypto.symbols)


class PopularTests(unittest.TestCase):
    def test_once_a_day_the_busiest_carried_coins_are_added(self):
        ap = make()[0]; ap.popular = lambda: ["BTC", "HYPE", "ETH", "SOL", "XRP", "DOGE"]
        with priced("BTC", "ETH", "SOL", "XRP", "DOGE"):
            self.assertEqual(ap.popular_coins(T), 0)                       # before the hour
            self.assertEqual(ap.popular_coins(DAY_LATE), 2)
            self.assertEqual(ap.popular_coins(DAY_LATE + 60), 0)            # once a day
        watched = ap.desks["crypto"].symbols
        self.assertEqual([s for s in watched if s != "BTC/USD"], ["ETH/USD", "SOL/USD"])


class CopyAddsTests(unittest.TestCase):
    def test_a_followed_traders_new_coin_goes_on_the_desk_for_next_time(self):
        ap = make()[0]; crypto = ap.desks["crypto"]
        longs = Desk(":memory:", copytrade.agent, "Copy longs", list(crypto.symbols)); shorts = Desk(":memory:", copytrade.agent, "Copy shorts", list(crypto.symbols))
        for d in (longs, shorts): copytrade.fund(d)
        w = FakeWatch(); c = copytrade.Copier(w, longs, shorts); c.adder = ap.add_coin
        w.rows = [fill(T - 900, "Open Long")]; c.step(T)
        w.rows.append(fill(T + 30, "Open Long", coin="SOL")); w.rows.append(fill(T + 40, "Open Long", coin="HYPE"))
        with priced("SOL"): c.step(T + 60)
        self.assertIn("SOL/USD", crypto.symbols); self.assertNotIn("HYPE/USD", crypto.symbols)
        text = " ".join(e["text"] for e in c.view()["last"])
        self.assertIn("SOL is not on your Crypto desk", text); self.assertIn("HYPE is not on your Crypto desk", text)   # without Hyperliquid prices; the coin is still offered to the desk


if __name__ == "__main__":
    unittest.main()
