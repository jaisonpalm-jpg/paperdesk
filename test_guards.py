import math
import unittest

import guards
from desk import Desk, pos

T0 = 1_800_000_000.0


def hold_agent(closes, held, symbol=None):
    return {"action": "HOLD", "usd": 0, "why": "-"}


def walk(n, seed, drift=0.0, scale=0.004):
    """A repeatable wiggly price path from a seed."""
    p, out, x = 100.0, [], seed
    for _ in range(n):
        x = (x * 1103515245 + 12345) % 2 ** 31
        p *= 1 + drift + scale * ((x / 2 ** 31) - 0.5)
        out.append(p)
    return out


def market(sym, closes, t=T0):
    bars = [(t - 900 * (len(closes) - i), c) for i, c in enumerate(closes)]
    c = closes[-1]
    return {"symbol": sym, "bid": c * .9999, "ask": c * 1.0001, "time": t, "bars": bars, "candles": []}


def desk(syms):
    d = Desk(":memory:", hold_agent, "Agent team", list(syms))
    d.put("stop_mode", "fixed")
    return d


class FakeRegime:
    def __init__(self, label): self.label = label
    def get(self, kind): return {"label": self.label, "why": "SPY is below its 50-day average.", "t": T0} if self.label else None


class ClassifyTests(unittest.TestCase):
    def test_steady_rise_is_trending(self):
        self.assertEqual(guards.classify([100 * 1.003 ** i for i in range(120)])[0], "trending")

    def test_steady_fall_is_risk_off(self):
        self.assertEqual(guards.classify([100 * 0.997 ** i for i in range(120)])[0], "risk-off")

    def test_flat_wiggle_is_choppy(self):
        closes = [100 + (1 if i % 2 else -1) * 0.5 for i in range(119)] + [100.6]
        self.assertEqual(guards.classify(closes)[0], "choppy")

    def test_too_few_days_is_unknown(self):
        self.assertIsNone(guards.classify([100] * 30))

    def test_regime_keeps_the_last_good_reading_and_forgets_old_ones(self):
        now = [T0]; calls = []
        def fetch(sym, days):
            calls.append(sym)
            if len(calls) > 2: raise OSError("down")
            return [100 * 1.003 ** i for i in range(120)]
        r = guards.Regime(fetch, clock=lambda: now[0])
        r.refresh(); self.assertEqual(r.get("stocks")["label"], "trending")
        r.refresh(); self.assertEqual(r.get("crypto")["label"], "trending")    # a feed problem keeps the last reading
        now[0] += 2 * 86400; self.assertIsNone(r.get("stocks"))                # stale after a day


class SizingTests(unittest.TestCase):
    def buy(self, label, held=0):
        d = desk(["BTC/USD", "ETH/USD", "SOL/USD", "DOGE/USD"]); d.regime, d.guard_kind = FakeRegime(label), "crypto"
        for i, s in enumerate(["BTC/USD", "ETH/USD", "SOL/USD", "DOGE/USD"]): d.markets[s] = market(s, walk(120, i + 1))
        for s in ["ETH/USD", "SOL/USD"][:held]: d.execute({"action": "BUY", "usd": 500, "why": "Team buy"}, T0, s)
        d.execute({"action": "BUY", "usd": 1000, "why": "Team buy"}, T0, "BTC/USD")
        return d.db.execute("SELECT usd, verdict, why FROM log WHERE symbol='BTC/USD'").fetchone()

    def test_trending_keeps_full_size(self):
        self.assertAlmostEqual(self.buy("trending")[0], 1000)

    def test_choppy_and_risk_off_cut_the_size(self):
        self.assertAlmostEqual(self.buy("choppy")[0], 600); self.assertIn("Market choppy", self.buy("choppy")[2])
        self.assertAlmostEqual(self.buy("risk-off")[0], 350)

    def test_unknown_mood_changes_nothing(self):
        self.assertAlmostEqual(self.buy(None)[0], 1000)

    def test_risk_off_allows_at_most_two_open(self):
        usd, verdict, _ = self.buy("risk-off", held=2)
        self.assertTrue(verdict.startswith("Blocked: market is risk-off"), verdict)
        self.assertEqual(self.buy("risk-off", held=1)[1], "Filled on paper")


class LinkTests(unittest.TestCase):
    def setup(self, same):
        syms = ["BTC/USD", "ETH/USD", "SOL/USD", "DOGE/USD"]
        d = desk(syms); d.guard_links = True
        base = walk(120, 7)
        for i, s in enumerate(syms):
            d.markets[s] = market(s, [b * (1 + 0.0002 * ((j * (i + 3)) % 5 - 2)) for j, b in enumerate(base)] if same else walk(120, 100 + i * 37))
        return d

    def test_correlation_reads_shared_moves(self):
        a = market("A", walk(120, 7))["bars"]
        self.assertAlmostEqual(guards.correlation(a, a), 1.0)
        self.assertIsNone(guards.correlation(a[:10], a[:10]))

    def test_third_linked_position_is_refused(self):
        d = self.setup(True)
        for s in ("ETH/USD", "SOL/USD"): d.execute({"action": "BUY", "usd": 500, "why": "Team buy"}, T0, s)
        d.execute({"action": "BUY", "usd": 500, "why": "Team buy"}, T0, "BTC/USD")
        v = d.db.execute("SELECT verdict FROM log WHERE symbol='BTC/USD'").fetchone()[0]
        self.assertTrue(v.startswith("Blocked: moves with positions already held (ETH") or v.startswith("Blocked: moves with positions already held (SOL"), v)

    def test_unrelated_markets_and_adds_are_allowed(self):
        d = self.setup(False)
        for s in ("ETH/USD", "SOL/USD", "BTC/USD"): d.execute({"action": "BUY", "usd": 500, "why": "Team buy"}, T0, s)
        self.assertEqual(d.db.execute("SELECT COUNT(*) FROM log WHERE verdict='Filled on paper'").fetchone()[0], 3)
        d = self.setup(True)
        for s in ("ETH/USD", "SOL/USD", "ETH/USD"): d.execute({"action": "BUY", "usd": 500, "why": "Team buy"}, T0, s)
        self.assertEqual(d.db.execute("SELECT COUNT(*) FROM log WHERE verdict='Filled on paper'").fetchone()[0], 3)

    def test_off_by_default(self):
        d = self.setup(True); d.guard_links = False
        for s in ("ETH/USD", "SOL/USD", "BTC/USD"): d.execute({"action": "BUY", "usd": 500, "why": "Team buy"}, T0, s)
        self.assertEqual(d.db.execute("SELECT COUNT(*) FROM log WHERE verdict='Filled on paper'").fetchone()[0], 3)


class TimeStopTests(unittest.TestCase):
    def setup(self, on=True):
        d = desk(["BTC/USD"]); d.time_stop = 12 * 3600 if on else None
        d.markets["BTC/USD"] = market("BTC/USD", [100.0] * 50)
        d.execute({"action": "BUY", "usd": 1000, "why": "Team buy"}, T0, "BTC/USD")
        return d

    def at(self, d, t, price):
        d.markets["BTC/USD"] = market("BTC/USD", [price] * 50, t); d.check_exits(t, "BTC/USD")

    def test_a_stalled_trade_is_sold_after_the_limit(self):
        d = self.setup()
        self.at(d, T0 + 11 * 3600, 100.1); self.assertGreater(d.qty("BTC/USD"), 0)
        self.at(d, T0 + 12 * 3600, 100.1); self.assertEqual(d.qty("BTC/USD"), 0)
        why = d.db.execute("SELECT why FROM log ORDER BY rowid DESC").fetchone()[0]
        self.assertTrue(why.startswith("Time stop: held 12 hours"), why)
        import stats
        self.assertEqual(stats.reason_of(why), "Time stop")

    def test_a_trade_running_toward_profit_is_left_to_the_trailing_exit(self):
        d = self.setup()
        self.at(d, T0 + 3600, 101.5)                         # past the take-profit arm: trailing now
        self.at(d, T0 + 13 * 3600, 101.5); self.assertGreater(d.qty("BTC/USD"), 0)

    def test_off_by_default(self):
        d = self.setup(on=False)
        self.at(d, T0 + 48 * 3600, 100.1); self.assertGreater(d.qty("BTC/USD"), 0)


if __name__ == "__main__":
    unittest.main()


class OwnStrengthTests(unittest.TestCase):
    """B: in a risk-off market, a coin rising on its own (hourly trend up, above today's VWAP) is treated as choppy."""
    def candles(self, rising, end=T0):
        out, p = [], 100.0
        for i in range(48):                                     # 12 hours of 15-minute candles, today
            p *= 1.002 if rising else 0.998
            out.append([end - 900 * (48 - i), p, p * 1.001, p * 0.999, p, 1000.0])
        return out

    def desk(self, rising, held=2):
        syms = ["BTC/USD", "ETH/USD", "SOL/USD", "DOGE/USD", "ADA/USD"]
        d = desk(syms); d.regime, d.guard_kind = FakeRegime("risk-off"), "crypto"
        for i, s in enumerate(syms): d.markets[s] = market(s, walk(120, i + 1))
        c = self.candles(rising); d.markets["BTC/USD"]["candles"] = c
        d.markets["BTC/USD"]["ask"] = c[-1][4] * 1.0001; d.markets["BTC/USD"]["bid"] = c[-1][4] * 0.9999
        d.regime = None                                         # open the earlier positions before the mood turned
        for s in syms[1:1 + held]: d.execute({"action": "BUY", "usd": 500, "why": "Team buy"}, T0, s)
        d.regime = FakeRegime("risk-off")
        d.execute({"action": "BUY", "usd": 1000, "why": "Team buy"}, T0, "BTC/USD")
        return d.db.execute("SELECT usd, verdict, why FROM log WHERE symbol='BTC/USD'").fetchone()

    def test_a_coin_rising_on_its_own_gets_through_at_choppy_size(self):
        usd, verdict, why = self.desk(True)
        self.assertEqual(verdict, "Filled on paper"); self.assertAlmostEqual(usd, 600)
        self.assertIn("risk-off override", why); self.assertIn("own hourly trend is up", why)

    def test_a_weak_coin_is_still_blocked_and_sized_down(self):
        self.assertTrue(self.desk(False)[1].startswith("Blocked: market is risk-off and 2 positions"))
        self.assertAlmostEqual(self.desk(False, held=0)[0], 350)

    def test_even_a_strong_coin_stops_at_four_open(self):
        self.assertIn("even counting BTC's own strength", self.desk(True, held=4)[1])
