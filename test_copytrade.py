import json, unittest
import copytrade, short, watch as watch_mod
from desk import Desk
from scoreboard import board, follow
from test_spike import mkt

T0 = 1_800_000_000.0
ADDR = "0x" + "a" * 40


class FakeWatch:
    def __init__(self): self.rows = []
    def wallets(self): return [{"address": ADDR, "label": "Whale"}]
    def block(self, key): return {"rows": list(self.rows), "at": T0, "error": ""}


def fill(t, d, coin="BTC", px=100.0, usd=50_000): return {"t": t, "coin": coin, "dir": d, "px": px, "usd": usd, "pnl": 0}


def market(sym, price, t):
    c = [price] * 40; times = [t - 900 * (40 - i) for i in range(40)]
    m = mkt(c, [1000.0] * 40, times, sym); m["time"] = t; m["candles"] = []; return m


class CopyTests(unittest.TestCase):
    def setUp(self):
        self.w, self.alerts = FakeWatch(), []
        self.longs = Desk(":memory:", copytrade.agent, "Copy longs", ["BTC/USD", "ETH/USD"])
        self.shorts = Desk(":memory:", copytrade.agent, "Copy shorts", ["BTC/USD", "ETH/USD"])
        for d in (self.longs, self.shorts): copytrade.fund(d)
        self.c = copytrade.Copier(self.w, self.longs, self.shorts, lambda *a: self.alerts.append(a))
        self.feed(100.0, T0)
        old, copytrade.SHORTS = copytrade.SHORTS, True        # the short-copy machinery is still tested; the switch is tested below
        self.addCleanup(setattr, copytrade, "SHORTS", old)

    def feed(self, price, t):
        for sym in ("BTC/USD", "ETH/USD"):
            m = market(sym, price, t); self.longs.markets[sym] = m; self.shorts.markets[sym] = short.flip(m)

    def test_accounts_start_with_ten_thousand_and_old_trades_are_not_copied(self):
        self.assertEqual(self.longs.get("cash", None), 10_000.0)
        self.w.rows = [fill(T0 - 600, "Open Long")]
        self.assertEqual(self.c.step(T0), 0); self.assertEqual(self.longs.qty("BTC/USD"), 0)          # first look: history is skipped

    def test_a_new_long_is_bought_and_closed_when_that_trader_closes(self):
        self.w.rows = [fill(T0 - 900, "Open Long")]; self.c.step(T0)
        self.w.rows.append(fill(T0 + 30, "Open Long")); self.assertEqual(self.c.step(T0 + 60), 1)
        self.assertGreater(self.longs.qty("BTC/USD"), 0); self.assertAlmostEqual(self.longs.get("cash", 0), 10_000 - 1_000 * 1.0025, places=2)
        self.assertTrue(self.alerts and self.alerts[0][0] == "watch")
        self.feed(102.0, T0 + 600); self.w.rows.append(fill(T0 + 600, "Close Long")); self.assertEqual(self.c.step(T0 + 620), 1)
        self.assertEqual(self.longs.qty("BTC/USD"), 0); self.assertGreater(self.longs.get("cash", 0), 10_000)

    def test_a_short_goes_to_the_flipped_account_and_gains_when_the_price_falls(self):
        self.w.rows = [fill(T0 - 900, "Open Long")]; self.c.step(T0)
        self.w.rows.append(fill(T0 + 30, "Open Short")); self.c.step(T0 + 60)
        self.assertGreater(self.shorts.qty("BTC/USD"), 0); self.assertEqual(self.longs.qty("BTC/USD"), 0)
        self.feed(97.0, T0 + 900); self.w.rows.append(fill(T0 + 900, "Close Short")); self.c.step(T0 + 920)
        self.assertEqual(self.shorts.qty("BTC/USD"), 0); self.assertGreater(self.shorts.get("cash", 0), 10_000)

    def test_late_trades_and_coins_off_the_desk_are_skipped_with_a_reason(self):
        self.w.rows = [fill(T0 - 900, "Open Long")]; self.c.step(T0)
        self.w.rows += [fill(T0 + 10, "Open Long", coin="SOL"), fill(T0 + 20, "Open Long", coin="ETH")]
        self.c.step(T0 + 25 * 60)
        texts = " ".join(e["text"] for e in self.c.view()["last"])
        self.assertIn("SOL is not on your Crypto desk", texts); self.assertIn("minutes late", texts); self.assertEqual(self.longs.qty("ETH/USD"), 0)

    def test_a_flip_closes_the_long_and_opens_a_short(self):
        self.w.rows = [fill(T0 - 900, "Open Long")]; self.c.step(T0)
        self.w.rows.append(fill(T0 + 30, "Open Long")); self.c.step(T0 + 60)
        self.feed(100.0, T0 + 300); self.w.rows.append(fill(T0 + 300, "Long > Short")); self.c.step(T0 + 320)
        self.assertEqual(self.longs.qty("BTC/USD"), 0); self.assertGreater(self.shorts.qty("BTC/USD"), 0)

    def test_the_twenty_four_hour_limit(self):
        self.assertEqual(copytrade.agent([100] * 40, 500, "BTC/USD", 25 * 3600)["action"], "SELL")
        self.assertEqual(copytrade.agent([100] * 40, 500, "BTC/USD", 3600)["action"], "HOLD")


class PositionTests(unittest.TestCase):
    def test_open_positions_are_read_from_hyperliquid(self):
        raw = json.dumps({"assetPositions": [
            {"position": {"coin": "BTC", "szi": "0.5", "entryPx": "90000", "positionValue": "46000", "unrealizedPnl": "1000", "leverage": {"value": 5}}},
            {"position": {"coin": "ETH", "szi": "-10", "entryPx": "3000", "positionValue": "29000", "unrealizedPnl": "1000", "leverage": {"value": 3}}},
            {"position": {"coin": "SOL", "szi": "0"}}, {"position": {"coin": "BAD"}}]})
        rows = watch_mod.position_rows(raw)
        self.assertEqual([(r["coin"], r["side"]) for r in rows], [("BTC", "long"), ("ETH", "short")]); self.assertEqual(rows[0]["lev"], 5)


class BoardTests(unittest.TestCase):
    def test_copy_rows_appear_before_just_hold(self):
        live, shadow = Desk(":memory:", lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, "t", ["BTC/USD"]), Desk(":memory:", name="Trend rule")
        cl = Desk(":memory:", copytrade.agent, "Copy longs", ["BTC/USD"]); copytrade.fund(cl)
        for k in range(3): follow(live, shadow, market("BTC/USD", 100.0, T0 + 400 * k), now=T0 + 400 * k)
        follow(live, cl, market("BTC/USD", 100.0, T0 + 900), now=T0 + 900)
        names = [r["name"] for r in board(live, shadow, T0 + 1000, more=[("Copy longs", cl)])["rows"]]
        self.assertEqual(names[-2:], ["Copy longs", "Just hold"])


if __name__ == "__main__":
    unittest.main()


class QuietTests(unittest.TestCase):
    def setUp(self):
        self.w = FakeWatch()
        self.longs = Desk(":memory:", copytrade.agent, "Copy longs", ["BTC/USD", "SOL/USD"]); self.shorts = Desk(":memory:", copytrade.agent, "Copy shorts", ["BTC/USD", "SOL/USD"])
        for d in (self.longs, self.shorts): copytrade.fund(d)
        self.c = copytrade.Copier(self.w, self.longs, self.shorts)
        m = market("BTC/USD", 100.0, T0); self.longs.markets["BTC/USD"] = m; self.shorts.markets["BTC/USD"] = short.flip(m)
        self.w.rows = [fill(T0 - 900, "Open Long")]; self.c.step(T0)

    def test_closing_what_was_never_copied_says_nothing(self):
        self.w.rows.append(fill(T0 + 30, "Close Long", coin="SOL")); self.w.rows.append(fill(T0 + 31, "Close Short", coin="BTC"))
        self.c.step(T0 + 60); self.assertEqual(self.c.view()["last"], [])

    def test_a_coin_the_desk_no_longer_prices_is_named_plainly(self):
        self.w.rows.append(fill(T0 + 30, "Open Long", coin="SOL")); self.c.step(T0 + 60)
        self.assertIn("SOL is not on your Crypto desk right now", self.c.view()["last"][0]["text"])


class OwnLimitsTests(unittest.TestCase):
    def test_the_short_account_keeps_its_stop(self):
        import teamshort
        live = Desk(":memory:", lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, "t", ["BTC/USD"]); live.put("limits", {"stop_loss": 0.03})
        ts = Desk(":memory:", symbols=["BTC/USD"]); teamshort.fund(ts)
        follow(live, ts, short.flip(market("BTC/USD", 100.0, T0)), now=T0, own_limits=True)
        self.assertEqual(ts.limit("stop_loss"), 0.015)
        follow(live, ts, short.flip(market("BTC/USD", 100.0, T0 + 60)), now=T0 + 60)
        self.assertEqual(ts.limit("stop_loss"), 0.03); teamshort.fund(ts); self.assertEqual(ts.limit("stop_loss"), 0.015)


class FairTestTests(unittest.TestCase):
    """The copy-longs fair test (12/18/2026): shorts paused, late copies skipped, volatility stop on copy longs."""
    setUp, feed = CopyTests.setUp, CopyTests.feed

    def tearDown(self): pass

    def test_new_shorts_are_not_copied_but_open_ones_still_close(self):
        copytrade.SHORTS = False
        self.w.rows = [fill(T0 - 900, "Open Long")]; self.c.step(T0)
        self.w.rows.append(fill(T0 + 30, "Open Short")); self.assertEqual(self.c.step(T0 + 60), 0)
        self.assertEqual(self.shorts.qty("BTC/USD"), 0)
        self.assertIn("copy shorts are paused", self.c.view()["last"][0]["text"])
        copytrade.SHORTS = True; self.w.rows.append(fill(T0 + 90, "Open Short")); self.c.step(T0 + 120)
        self.assertGreater(self.shorts.qty("BTC/USD"), 0); copytrade.SHORTS = False
        self.feed(99.0, T0 + 700); self.w.rows.append(fill(T0 + 700, "Close Short")); self.assertEqual(self.c.step(T0 + 720), 1)
        self.assertEqual(self.shorts.qty("BTC/USD"), 0)

    def test_a_copy_after_the_price_ran_is_skipped(self):
        self.w.rows = [fill(T0 - 900, "Open Long")]; self.c.step(T0)
        self.w.rows.append(fill(T0 + 30, "Open Long", px=99.0)); self.assertEqual(self.c.step(T0 + 60), 0)   # now 100: 1% past their fill
        self.assertIn("already 1.0% above their fill", self.c.view()["last"][0]["text"])
        self.w.rows.append(fill(T0 + 90, "Open Long", px=99.95)); self.assertEqual(self.c.step(T0 + 120), 1)  # 0.05%: copied

    def test_copy_longs_use_the_volatility_stop_from_hourly_candles(self):
        class P:
            def hourly(self, sym, now): return [(101.5, 98.5, 100.0)] * 20      # 3% hourly range
        self.longs.put("stop_mode", "atr")
        self.c.prices = None
        self.longs.markets["BTC/USD"]["hourly"] = P().hourly("BTC/USD", T0)
        self.w.rows = [fill(T0 - 900, "Open Long")]; self.c.step(T0)
        self.w.rows.append(fill(T0 + 30, "Open Long")); self.c.step(T0 + 60)
        why = self.longs.db.execute("SELECT why FROM log WHERE verdict='Filled on paper'").fetchone()[0]
        self.assertIn("Volatility stop 6.5%, size x0.25", why)   # 2 x 3% = 6%, plus 0.5% fees; sized so a stop-out costs what the fixed stop would
