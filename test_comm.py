import os, tempfile, unittest
from datetime import datetime, timezone
import commrule, gasrule, kalshi, predict
from predict import Predict, Book

NOW = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc).timestamp()      # Tue 9 am Eastern


class FF:
    """A stand-in for feeds.Feeds with only what the rules read."""
    def __init__(self, price=None, gas=None): self.price, self.gasv = price, gas
    def pyth_price(self, asset, now=None): return (NOW - 1, self.price) if self.price and asset == "Gold" else None
    def gas_view(self, now=None): return self.gasv
    def vol_floor(self, *a): return None
    def macro_block(self, kind, window, now): return getattr(self, "block", None)
    def macro_next(self, kind, now): return None
    def wire_heads(self, *a, **k): return []
    def faa_lines(self, now=None): return []
    def health(self): return []


def mk(ticker, strike, end, asset="Gold", group="comm", yes=0.5, spread=0.02, kind="15 min comm"):
    return {"id": "K:" + ticker, "src": "kalshi", "kind": kind, "group": group, "asset": asset, "strike": strike, "yes": yes, "bid": yes - spread / 2, "ask": yes + spread / 2, "end": end, "closed": False,
            "question": f"{asset} above {strike}", "volume24h": 1e5, "liquidity": 1e4, "active": True, "accepting": True, "move": 0.0, "range": None, "lo": None, "hi": None, "city": "", "expires": end, "token": "", "url": "u"}


def rig(now=NOW, feeds=None):
    t = [now]
    p = Predict(Book(os.path.join(tempfile.mkdtemp(), "p.db")), lambda url, *a, **k: [], None, now=lambda: t[0], log=lambda *a, **k: None)
    p.feeds = feeds
    return p, t


def walk(price, n=60, step=0.5, end=NOW - 1):
    return [(end - (n - i) * 5, price + (step if i % 2 else -step)) for i in range(n)]       # 5-second prices wobbling around `price`


class ParseTests(unittest.TestCase):
    def test_commodity_and_gas_markets_parse_into_their_own_groups(self):
        raw = {"ticker": "KXGOLD15M-26DEC150915-15", "status": "active", "close_time": datetime.fromtimestamp(NOW + 600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "floor_strike": 4012.5, "strike_type": "greater",
               "yes_bid_dollars": "0.48", "yes_ask_dollars": "0.52", "volume_24h_fp": "1000"}
        m = kalshi.parse(raw, "KXGOLD15M", NOW)
        self.assertEqual((m["group"], m["asset"], m["strike"]), ("comm", "Gold", 4012.5)); self.assertIn("Gold above $4,012.50 when this 15 min market closes", m["question"])
        g = kalshi.parse({**raw, "ticker": "KXAAAGASW-26DEC22-3.15", "floor_strike": 3.15}, "KXAAAGASW", NOW)
        self.assertEqual((g["group"], g["kind"]), ("gas", "gas")); self.assertIn("$3.150", g["question"])
        self.assertEqual(kalshi.GROUP["15 min comm"], "comm")
        for s in ("KXSILVER15M", "KXWTI15M", "KXAAAGASM", "KXRATECUTCOUNT", "KXCPI", "KXGDP", "KXPAYROLLS", "KXU3"): self.assertIn(s, kalshi.SERIES)

    def test_trading_hours(self):
        at = lambda d, h: datetime(2026, 12, d, h, 0, tzinfo=timezone.utc).timestamp()           # December: Eastern = UTC-5
        self.assertTrue(commrule.hours(at(15, 14))[0])                                             # Tue 9 am
        self.assertEqual(commrule.hours(at(15, 22))[1], "Daily break: markets reopen at 6 PM ET")   # Tue 5 pm
        self.assertEqual(commrule.hours(at(19, 14))[1], "Markets closed until Sun 6 PM ET")         # Sat
        self.assertFalse(commrule.hours(at(18, 22))[0])                                            # Fri 5 pm
        self.assertFalse(commrule.hours(at(20, 22))[0]); self.assertTrue(commrule.hours(at(20, 23))[0])   # Sun 5 pm shut, 6 pm open


class CommStepTests(unittest.TestCase):
    def setUp(self):
        self.p, self.t = rig(feeds=FF(4000.0))
        self.p.params("comm")
        self.p.qfeed, self.p.qat = [mk("KXGOLD15M-A", 3990.0, NOW + 400, yes=0.62, spread=0.02)], {"comm": NOW}
        self.p.samples["Gold"] = walk(4000.0)

    def test_off_by_default_then_bets_when_the_maths_and_the_book_agree(self):
        self.assertEqual(self.p.comm_step(NOW), 0); self.assertEqual(self.p.comm_note["state"], "off")
        self.p.set_comm(True)
        self.assertFalse(self.p.comm_state()["paused"])
        self.p.samples["Gold"] = walk(4000.0, n=80)                                                   # 400 seconds of prices: enough to measure speed
        self.p.qfeed = [mk("KXGOLD15M-A", 3997.5, NOW + 400, yes=0.50, spread=0.02)]
        self.p.book.put("params", {"comm": {"min_edge": 0.05}})                                       # the shipped 7 to 12 point window is narrow: widen it for the test
        self.assertEqual(self.p.comm_step(NOW), 1)
        bet = self.p.book.bets("open")[0]
        self.assertTrue(bet["why"].startswith("Comm: Gold at 4,000.50 on Pyth"))
        self.assertEqual(self.p.book.get("rulelog", {})[str(bet["id"])]["rule_version"], "comm-v1")
        self.assertEqual(self.p.comm_step(NOW), 0)                                                    # one bet per market, and one per event
        self.assertEqual(self.p.rule_record("Comm:")["n"], 0)

    def test_closed_hours_and_macro_hold(self):
        self.p.set_comm(True)
        sat = datetime(2026, 12, 19, 14, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(self.p.comm_step(sat), 0); self.assertEqual((self.p.comm_note["state"], self.p.comm_note["text"]), ("closed", "Markets closed until Sun 6 PM ET"))
        self.p.feeds.block = {"name": "CPI"}
        self.assertEqual(self.p.comm_step(NOW), 0); self.assertEqual((self.p.comm_note["state"], self.p.comm_note["event"]), ("macro", "CPI"))

    def test_a_stale_pyth_price_means_no_quote(self):
        self.p.set_comm(True); self.p.samples["Gold"] = walk(4000.0, end=NOW - 300)
        self.p.comm_step(NOW); self.assertEqual(self.p.comm_note["reasons"], {"noquote": 1})

    def test_defaults_are_the_tight_ones_and_status_reports_the_closed_state(self):
        d = self.p.params("comm")
        self.assertEqual((d["min_price"], d["max_edge"], d["max_gap"]), (0.45, 0.12, 0.15)); self.assertEqual(commrule.STAKE, 25.0)
        s = self.p.comm_status(); self.assertFalse(s["on"]); self.assertTrue(s["open"]); self.assertEqual(s["prices"], {"Gold": 4000.0}); self.assertEqual(s["record"]["n"], 0)
        self.assertEqual(predict.RULE_VERSION["comm"], "comm-v1"); self.assertEqual(predict.PREFIX_OF["comm"], "Comm:")

    def test_pyth_prices_are_sampled_once_per_publish_time(self):
        self.p.samples = {}; self.p.sample_pyth(NOW); self.p.sample_pyth(NOW)
        self.assertEqual(len(self.p.samples["Gold"]), 1)


class GasTests(unittest.TestCase):
    VIEW = {"now": 3.125, "week": 3.09, "drift": 0.005, "yesterday": 3.121, "month": 3.2}

    def test_fair_chance_follows_the_strike_and_the_drift(self):
        left = 3 * 86400
        hi, lo = gasrule.fair_above(self.VIEW, 3.05, left), gasrule.fair_above(self.VIEW, 3.25, left)
        self.assertGreater(hi, 0.95); self.assertLess(lo, 0.05)
        up = gasrule.fair_above(self.VIEW, 3.14, left); flat = gasrule.fair_above({**self.VIEW, "drift": 0.0}, 3.14, left)
        self.assertGreater(up, flat)                                                              # a rising average makes a higher strike likelier
        self.assertIsNone(gasrule.fair_above(None, 3.1, left)); self.assertIsNone(gasrule.fair_above(self.VIEW, 3.1, 0))

    def test_telemetry_is_recorded_while_off_and_bets_only_when_on(self):
        p, t = rig(feeds=FF(gas=self.VIEW))
        p.qfeed, p.qat = [mk("KXAAAGASW-1", 3.14, NOW + 3 * 86400, "AAA gas (week)", "gas", yes=0.45, kind="gas"), mk("KXAAAGASW-2", 3.30, NOW + 3 * 86400, "AAA gas (week)", "gas", yes=0.10, kind="gas")], {"gas": NOW}
        self.assertEqual(p.gas_step(NOW), 0); self.assertEqual(p.gas_note["state"], "off"); self.assertEqual(len(p.gas_rows), 2)       # worked out, nothing bet
        self.assertEqual({"model", "fair", "edge", "result"} <= set(p.gas_rows[0]), True)
        self.assertEqual(p.gas_status()["on"], False); self.assertEqual(p.gas_status()["view"]["now"], 3.125)
        p.set_gas(True); p.gas_step(NOW); self.assertEqual(p.gas_note["state"], "checked")

    def test_no_reading_or_no_markets_is_a_clean_state(self):
        p, t = rig(feeds=FF(gas=None)); p.qfeed, p.qat = [mk("KXAAAGASW-1", 3.14, NOW + 86400, "AAA gas (week)", "gas", kind="gas")], {"gas": NOW}
        p.gas_step(NOW); self.assertEqual(p.gas_note["state"], "nodata")
        p2, _ = rig(feeds=FF(gas=self.VIEW)); p2.gas_step(NOW); self.assertEqual(p2.gas_note["state"], "nomarkets")


class EconGateTests(unittest.TestCase):
    def m(self, bid, ask): return {"bid": bid, "ask": ask, "yes": (bid + ask) / 2}

    def test_wide_books_are_flagged_and_thin_edges_dropped(self):
        wide = Predict.econ_gate({"p": 0.70, "side": "YES"}, self.m(0.40, 0.49))
        self.assertIsNone(wide["side"]); self.assertIn("wider than 4", wide["gate"]); self.assertEqual(wide["ver"], "econ-v2")
        thin = Predict.econ_gate({"p": 0.53, "side": "YES"}, self.m(0.47, 0.49))                    # 4 points over the ask: under 5
        self.assertIsNone(thin["side"]); self.assertIn("under the 5", thin["gate"])
        ok = Predict.econ_gate({"p": 0.60, "side": "YES"}, self.m(0.47, 0.49)); self.assertEqual(ok["side"], "YES"); self.assertAlmostEqual(ok["edge_after_spread"], 0.11)
        no = Predict.econ_gate({"p": 0.30, "side": "NO"}, self.m(0.47, 0.49)); self.assertEqual(no["side"], "NO")
        self.assertIsNone(Predict.econ_gate({"p": 0.5, "side": None}, self.m(0.47, 0.49))["side"])


if __name__ == "__main__": unittest.main()
