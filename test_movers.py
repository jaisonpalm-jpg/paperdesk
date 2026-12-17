import json, tempfile, unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
import movers
from desk import Desk

DAY = datetime(2026, 12, 14, tzinfo=timezone.utc)
OPEN = DAY.replace(hour=14, minute=30).timestamp()           # 9:30 New York
AFTER = DAY.replace(hour=21, minute=30).timestamp()


def session_bars(days=5, jump_at=None, jump=0.0, vol_x=1.0, drift=0.0):
    """15-minute bars for `days` sessions ending on DAY: 26 a session, flat wiggle, optional jump on the last day."""
    out, price = [], 100.0
    for k in range(days, -1, -1):
        start = OPEN - k * 86400
        if datetime.fromtimestamp(start, timezone.utc).weekday() >= 5: continue
        for i in range(26):
            t = start + 900 * i
            price *= 1 + drift + 0.001 * (1 if i % 2 else -1)
            v = 1000.0
            if k == 0 and jump_at is not None and i == jump_at: price *= 1 + jump; v *= vol_x
            out.append((t, price, v))
    return out


class SimulateTests(unittest.TestCase):
    def test_no_trades_on_a_quiet_day(self):
        self.assertEqual(movers.simulate(movers.momentum_agent, session_bars(), "2026-12-14")["trades"], 0)

    def test_the_spike_rule_buys_a_jump_on_volume_and_is_out_by_the_close(self):
        r = movers.simulate(movers.spike.make_agent(), session_bars(jump_at=10, jump=0.02, vol_x=5), "2026-12-14", extras=True)
        self.assertEqual(r["trades"], 1)

    def test_a_steady_climb_makes_the_trend_rule_money(self):
        r = movers.simulate(movers.momentum_agent, session_bars(drift=0.002), "2026-12-14")
        self.assertGreaterEqual(r["trades"], 1); self.assertGreater(r["pnl"], 0)

    def test_only_the_named_sessions_candles_can_trade(self):
        self.assertEqual(movers.simulate(movers.momentum_agent, session_bars(drift=0.002), "2026-12-20"), {"pnl": 0.0, "trades": 0})


def iso(t): return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RunTests(unittest.TestCase):
    def make(self):
        self.calls = []
        def get(url, body=None, headers=None):
            self.calls.append(url)
            if "/movers" in url: return {"gainers": [{"symbol": s} for s in ("LLY", "PENY", "SPY", "BRK.B")]}
            if "most-actives" in url: return {"most_actives": [{"symbol": "NVDA"}]}
            if "1Day" in url:
                d = lambda c0, c1: [{"t": iso(OPEN - 86400), "c": c0}, {"t": iso(OPEN), "c": c1}]
                return {"bars": {"LLY": d(800, 880), "PENY": d(2, 4), "NVDA": d(150, 147)}}
            return {"bars": {"LLY": [{"t": iso(t), "o": c, "h": c, "l": c, "c": c, "v": v} for t, c, v in session_bars(jump_at=8, jump=0.03, vol_x=6)]}}
        desks = {"stocks": Desk(":memory:", lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, "t", ["SPY", "NVDA"])}
        return movers.Missed(Path(tempfile.mkdtemp()) / "m.json", get, {"k": "v"}, desks, log=lambda *a: None)

    def test_scores_only_real_gainers_at_five_dollars_and_up_once_a_day_after_the_close(self):
        m = self.make()
        self.assertIsNone(m.step(OPEN + 3600))                                              # still trading
        rec = m.step(AFTER); self.assertEqual([r["symbol"] for r in rec["rows"]], ["LLY"])   # PENY is under $5, NVDA fell, funds are skipped
        r = rec["rows"][0]; self.assertAlmostEqual(r["change"], 0.1); self.assertIn(r["dir"], ("rising", "fading")); self.assertFalse(r["watched"]); self.assertEqual(r["spike"]["trades"], 1)
        n = len(self.calls); self.assertIsNone(m.step(AFTER + 600)); self.assertEqual(len(self.calls), n)
        v = m.view(); self.assertEqual(v["latest"]["date"], "2026-12-14"); self.assertEqual(v["ten"]["days"], 1)

    def test_a_failure_is_logged_and_not_retried_all_evening(self):
        m = self.make(); m.get_json = lambda *a, **k: 1 / 0
        self.assertIsNone(m.step(AFTER)); self.assertEqual(m.load()["last"], "2026-12-14")

    def test_weekends_and_missing_keys_do_nothing(self):
        m = self.make(); self.assertIsNone(m.step(AFTER - 2 * 86400))                       # Saturday
        m.auth = {}; self.assertIsNone(m.step(AFTER))


class TrendTests(unittest.TestCase):
    def bars(self, path):
        return [{"t": iso(OPEN + 900 * i), "o": path(max(0, i - 1)), "h": path(i) + 0.1, "l": path(i) - 0.1, "c": path(i), "v": 1000} for i in range(26)]

    def test_rising_and_fading(self):
        self.assertEqual(movers.trend(self.bars(lambda i: 100 + i), "2026-12-14"), "rising")
        self.assertEqual(movers.trend(self.bars(lambda i: 110 - i * 0.5), "2026-12-14"), "fading")      # opened strong, slid all day
        self.assertIsNone(movers.trend([], "2026-12-14"))

    def test_the_record_keeps_big_risers_and_any_fader(self):
        rows = {"BIG": (0.15, lambda i: 100 + i), "SMALLUP": (0.04, lambda i: 100 + i * 0.2), "FADE": (0.03, lambda i: 110 - i * 0.5), "BIGFADE": (0.2, lambda i: 120 - i)}
        def get(url, body=None, headers=None):
            if "/movers" in url: return {"gainers": [{"symbol": s} for s in rows]}
            if "most-actives" in url: return {"most_actives": []}
            if "1Day" in url: return {"bars": {s: [{"t": iso(OPEN - 86400), "c": 100.0}, {"t": iso(OPEN), "c": 100 * (1 + ch)}] for s, (ch, _) in rows.items()}}
            if "15Min" in url: return {"bars": {s: self.bars(p) for s, (_, p) in rows.items()}}
            return {"bars": {}}
        m = movers.Missed(Path(tempfile.mkdtemp()) / "m.json", get, {"k": "v"}, {}, log=lambda *a: None)
        rec = m.run(AFTER)
        got = {r["symbol"]: r["dir"] for r in rec["rows"]}
        self.assertEqual(got, {"BIGFADE": "fading", "BIG": "rising", "FADE": "fading"})          # SMALLUP: rising but under 10%


if __name__ == "__main__":
    unittest.main()
