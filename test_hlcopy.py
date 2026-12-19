import tempfile, unittest
from pathlib import Path
import copytrade, hlprices
from desk import Desk
from test_copytrade import FakeWatch, fill, T0


class FakeHL:
    def __init__(self): self.px, self.calls = {"BTC": 100000.0, "HYPE": 30.0, "@107": 5.0}, []
    def __call__(self, url, body, headers):
        self.calls.append(body)
        if body.get("type") == "candleSnapshot":          # a steady climb for 30 hours: the hourly trend is up and the price sits above VWAP
            coin, hr = body["req"]["coin"], int(body["req"]["endTime"] / 1000 // 3600)
            p = self.px.get(coin, 100.0)
            return [{"t": (hr - 29 + i) * 3600 * 1000, "o": p, "h": p, "l": p * 0.9, "c": p * (0.9 + 0.1 * i / 29), "v": "10"} for i in range(30)]
        if body.get("dex") == "xyz": return {"xyz:AVGO": 360.0, "ANT": 131.0}
        return dict(self.px)


class HLCopyTests(unittest.TestCase):
    def make(self, path=None):
        self.hl = getattr(self, "hl", None) or FakeHL()
        path = path or Path(tempfile.mkdtemp())
        longs = Desk(str(path / "l.db"), copytrade.agent, "Copy longs", ["BTC/USD"]); shorts = Desk(str(path / "s.db"), copytrade.agent, "Copy shorts", ["BTC/USD"])
        for d in (longs, shorts): copytrade.fund(d)
        w = FakeWatch(); c = copytrade.Copier(w, longs, shorts); c.prices = hlprices.Mids(self.hl, now=lambda: self.now)
        c.save_path = path
        return c, w, longs, shorts

    def setUp(self):
        self.now = T0
        old, copytrade.SHORTS = copytrade.SHORTS, True
        self.addCleanup(setattr, copytrade, "SHORTS", old)

    def test_prices_include_other_exchanges_and_skip_spot(self):
        m = hlprices.Mids(FakeHL(), now=lambda: T0); m.want("xyz:AVGO"); m.refresh(T0)
        self.assertEqual(m.market("HYPE/USD")["bid"], 30.0 * (1 - hlprices.SPREAD)); self.assertIsNotNone(m.market("xyz:AVGO/USD"))
        self.assertIsNotNone(m.market("xyz:ANT/USD")); self.assertIsNone(m.market("@107/USD")); self.assertIsNone(m.market("NOPE/USD"))

    def test_a_coin_the_desk_does_not_watch_is_copied_and_closed(self):
        c, w, longs, shorts = self.make()
        w.rows = [fill(T0 - 900, "Open Long")]; c.step(T0)
        w.rows.append(fill(T0 + 30, "Open Long", coin="HYPE")); self.assertEqual(c.step(T0 + 60), 1)
        self.assertGreater(longs.qty("HYPE/USD"), 0); self.assertIn("HYPE/USD", shorts.symbols)
        self.hl.px["HYPE"] = 33.0; self.now = T0 + 100; c.feed(T0 + 100)
        w.rows.append(fill(T0 + 120, "Close Long", coin="HYPE")); c.step(T0 + 130)
        self.assertEqual(longs.qty("HYPE/USD"), 0); self.assertGreater(longs.get("cash", 0), 10_000)

    def test_an_xyz_stock_short_goes_to_the_short_account(self):
        c, w, longs, shorts = self.make()
        w.rows = [fill(T0 - 900, "Open Long")]; c.step(T0)
        w.rows.append(fill(T0 + 30, "Open Short", coin="xyz:AVGO")); c.step(T0 + 60)
        self.assertGreater(shorts.qty("xyz:AVGO/USD"), 0); self.assertTrue(any(b.get("dex") == "xyz" for b in self.hl.calls))

    def test_a_restart_brings_back_markets_still_held(self):
        path = Path(tempfile.mkdtemp())
        c, w, longs, _ = self.make(path)
        w.rows = [fill(T0 - 900, "Open Long")]; c.step(T0)
        w.rows.append(fill(T0 + 30, "Open Long", coin="HYPE")); c.step(T0 + 60)
        c2, _, longs2, _ = self.make(path)                         # a new process: the saved market list did not keep HYPE
        c2.watch = c.watch; self.assertNotIn("HYPE/USD", [s for s in longs2.symbols if s != "HYPE/USD"])
        self.now = T0 + 200; c2.feed(T0 + 200)
        self.assertIn("HYPE/USD", longs2.symbols); self.assertIn("HYPE/USD", longs2.markets); self.assertGreater(longs2.qty("HYPE/USD"), 0)


if __name__ == "__main__":
    unittest.main()
