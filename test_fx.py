import math, os, random, unittest
from datetime import datetime, timezone
from unittest import mock
import fx, fxrule, kalshi, desk, news, spike
from test_markets import RigBase, NOW

MON = datetime(2026, 12, 14, 15, tzinfo=timezone.utc).timestamp()


def oanda_candle(t, mid, spread=0.0001, complete=True, volume=100):
    b, a = mid - spread / 2, mid + spread / 2
    return {"time": f"{t:.9f}", "complete": complete, "volume": volume, "bid": {k: f"{b:.5f}" for k in "ohlc"}, "ask": {k: f"{a:.5f}" for k in "ohlc"}}


def walk(n=200, start=1.17, step=0.0004, seed=1):
    r, out, p = random.Random(seed), [], start
    for _ in range(n): p *= math.exp(r.gauss(0, step)); out.append(p)
    return out


class OandaTests(unittest.TestCase):
    def test_market_shape_matches_the_other_desks_and_only_closed_candles_count(self):
        seen = []
        def get(url, body=None, headers=None):
            seen.append((url, headers))
            if "granularity=S5" in url: return {"candles": [oanda_candle(MON - 3, 1.1702, complete=False)]}
            cs = [oanda_candle(MON - 900 * (200 - i), p) for i, p in enumerate(walk())]
            cs.append(oanda_candle(MON - 300, 1.1701, complete=False)); return {"candles": cs}
        with mock.patch.dict(os.environ, {"OANDA_API_TOKEN": "t0k"}):
            m = fx.fetch_market(get, "EUR_USD")
        self.assertEqual(len(m["bars"]), 200); self.assertEqual(len(m["vols"]), 200); self.assertAlmostEqual(m["bid"], 1.17015, places=5)
        self.assertLess(m["bid"], m["ask"]); self.assertEqual(m["time"], MON + 2); self.assertEqual(len(m["candles"]), 96)
        self.assertIn("api-fxpractice.oanda.com", seen[0][0]); self.assertEqual(seen[0][1]["Authorization"], "Bearer t0k")

    def test_trading_hours_are_sunday_5pm_to_friday_5pm_new_york(self):
        at = lambda d, h: datetime(2026, 12, d, h, tzinfo=timezone.utc).timestamp()     # December: New York is UTC-5
        self.assertFalse(fx.is_open(at(19, 15))); self.assertFalse(fx.is_open(at(20, 21))); self.assertTrue(fx.is_open(at(20, 23)))
        self.assertTrue(fx.is_open(at(18, 21))); self.assertFalse(fx.is_open(at(18, 23))); self.assertTrue(fx.is_open(MON))

    def test_the_desk_knows_currencies_apart_from_crypto_and_stocks(self):
        self.assertTrue(desk.SYMBOL_OK.match("EUR_USD")); self.assertFalse(desk.is_crypto("EUR_USD")); self.assertEqual(desk.fee_of("EUR_USD"), fx.FEE)
        self.assertFalse(desk.market_open("EUR_USD", datetime(2026, 12, 19, 15, tzinfo=timezone.utc).timestamp()))
        with mock.patch.dict(os.environ, {}, clear=True): self.assertFalse(desk.can_price("EUR_USD"))
        d = {"crypto": desk.Desk(":memory:", name="c"), "stocks": desk.Desk(":memory:", name="s"), "forex": desk.Desk(":memory:", name="f", symbols=["EUR_USD"])}
        with mock.patch.dict(os.environ, {}, clear=True): self.assertEqual(desk.add_market(d, "gbp_usd"), "")
        self.assertIn("GBP_USD", d["forex"].symbols); self.assertNotIn("GBP_USD", d["stocks"].symbols)

    def test_currency_news_is_the_market_and_the_fed_not_company_lookups(self):
        calls = []
        n = news.SymbolNews(lambda u, b=None, h=None: calls.append(u) or {"news": []}, {"FINNHUB_API_KEY": "x"}, {"k": "v"}, None, lambda *a: None)
        n("EUR_USD", MON); self.assertEqual(calls, [])

    def test_the_spike_rule_uses_a_currency_sized_floor(self):
        self.assertEqual(spike.kind_of("EUR_USD"), "fx"); self.assertEqual(spike.kind_of("BTC/USD"), "crypto"); self.assertEqual(spike.kind_of("SPY"), "stock")


def raw(ticker, stype, floor=None, cap=None, bid=.30, ask=.34, close="2026-12-15T15:00:00Z"):
    m = {"ticker": ticker, "strike_type": stype, "close_time": close, "yes_bid_dollars": f"{bid:.2f}", "yes_ask_dollars": f"{ask:.2f}", "status": "active"}
    if floor is not None: m["floor_strike"] = floor
    if cap is not None: m["cap_strike"] = cap
    return m


class KalshiFxTests(unittest.TestCase):
    def test_ranges_and_open_ends_parse_into_the_forex_group(self):
        r = kalshi.parse(raw("KXEURUSD-26DEC1510-B1.1700", "between", 1.17, 1.17199), "KXEURUSD", MON)
        self.assertEqual((r["group"], r["lo"], r["hi"], r["strike"]), ("forex", 1.17, 1.17199, None)); self.assertIn("between 1.17 and 1.17199 at 10 am", r["question"])
        top = kalshi.parse(raw("KXUSDJPY-26DEC1510-T158", "greater", 158.0), "KXUSDJPY", MON); self.assertEqual((top["lo"], top["hi"]), (158.0, None))
        low = kalshi.parse(raw("KXEURUSD-26DEC1510-T1.15", "less", cap=1.15), "KXEURUSD", MON); self.assertEqual((low["lo"], low["hi"]), (None, 1.15))
        self.assertIsNone(kalshi.parse(raw("KXEURUSD-26DEC1510-X", "between"), "KXEURUSD", MON))
        self.assertIn("5 pm", kalshi.parse(raw("KXEURUSDAW-26DEC18-T1.17", "greater", 1.17), "KXEURUSDAW", MON)["question"])


RAW = {"model_weight": 1.0, "min_price": 0.10}      # the formula alone: no leaning toward the market, the old price floor


class RuleTests(unittest.TestCase):
    def mk(self, lo, hi, bid, ask, left=6 * 3600): return {"lo": lo, "hi": hi, "bid": bid, "ask": ask, "yes": (bid + ask) / 2, "end": MON + left}

    def test_the_chances_of_every_range_add_up_to_one(self):
        closes = walk(); p = closes[-1]; edges = [p * (1 + k / 1000) for k in range(-10, 11)]
        ms = [self.mk(None, edges[0], .1, .1)] + [self.mk(a, b, .1, .1) for a, b in zip(edges, edges[1:])] + [self.mk(edges[-1], None, .1, .1)]
        self.assertAlmostEqual(sum(fxrule.chance(m, p, closes, MON) for m in ms), 1.0, places=6)

    def test_bets_a_clear_mispricing_and_leaves_fair_prices_alone(self):
        closes = walk(); p = closes[-1]
        near = self.mk(p * 0.999, p * 1.001, .10, .14)                       # the bucket around today's price
        fair = fxrule.chance(near, p, closes, MON)
        self.assertGreater(fair, 0.3)                                        # a 0.2% band around the price, 6 hours out
        cheap = self.mk(p * 0.999, p * 1.001, fair - 0.20, fair - 0.16)
        self.assertEqual(fxrule.decide(cheap, p, closes, MON, 0.035, RAW)[0], "YES")
        dear = self.mk(p * 0.999, p * 1.001, fair + 0.16, fair + 0.20)
        self.assertEqual(fxrule.decide(dear, p, closes, MON, 0.035, RAW)[0], "NO")
        mid = round(fair, 2); self.assertIsNone(fxrule.decide(self.mk(p * 0.999, p * 1.001, mid - .02, mid + .02), p, closes, MON, 0.035, RAW))

    def test_skips_markets_too_close_or_too_far_thin_history_and_longshots(self):
        closes = walk(); p = closes[-1]
        self.assertIsNone(fxrule.decide(self.mk(p, None, .1, .14, left=300), p, closes, MON, 0.035, RAW))
        self.assertIsNone(fxrule.decide(self.mk(p, None, .1, .14, left=40 * 3600), p, closes, MON, 0.035, RAW))
        self.assertIsNone(fxrule.decide(self.mk(p, None, .1, .14), p, closes[:30], MON, 0.035, RAW))
        self.assertIsNone(fxrule.decide(self.mk(p * 1.05, None, .01, .04), p, closes, MON, 0.035, RAW))


class PredictFxTests(RigBase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.p.book.put("params", {"fx": {**RAW, "max_book_spread": 0.15}})
        self.closes = walk(); self.px = self.closes[-1]
        self.p.prices = lambda s: (self.px, NOW) if s == "EUR_USD" else (600.0, NOW) if s == "SPY" else None
        self.p.fx_bars = lambda s: self.closes if s == "EUR_USD" else []
        p = self.px; close = datetime.fromtimestamp(NOW + 6 * 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.rows["KXEURUSD"] = [raw("KXEURUSD-26DEC1510-B1", "between", p * 0.999, p * 1.001, .05, .12, close), raw("KXEURUSD-26DEC1510-T2", "greater", p * 1.02, None, .40, .44, close)]

    def test_bets_from_the_desk_price_and_shows_status(self):
        self.p.quick_tick(); s = self.p.snapshot()
        mine = [b for b in s["open"] if b["why"].startswith("FX:")]
        self.assertTrue(mine); self.assertTrue(all(m["group"] == "forex" for m in s["quick"]))
        self.assertIn("EUR/USD", s["fx"]["prices"]); self.assertIn("Forex rule", [r["name"] for r in self.p.quick_score()["rows"]])

    def test_without_the_forex_desk_or_when_switched_off_nothing_happens(self):
        self.p.fx_bars = None; self.p.quick_tick(); self.assertFalse(self.p.snapshot()["open"]); self.assertEqual(self.p.snapshot()["fx"]["prices"], {})
        self.p.fx_bars = lambda s: self.closes; self.p.act({"a": "fx_on", "on": False}); self.p.quick_tick(); self.assertFalse(self.p.snapshot()["open"])




class PairCostTests(unittest.TestCase):
    def test_each_pair_has_its_own_cost(self):
        self.assertEqual(desk.fee_of("EUR_USD"), fx.FEE)
        self.assertEqual(desk.fee_of("USD_CAD"), 0.00015); self.assertEqual(desk.fee_of("AUD_USD"), 0.00015)
        self.assertEqual(desk.fee_of("XAU_USD"), 0.0002)
        self.assertTrue(fx.is_fx("XAU_USD")); self.assertTrue(set(fx.ADDED) <= set(fx.PAIRS))


if __name__ == "__main__":
    unittest.main()
