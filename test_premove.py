import tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path
import clock, discover, movers, premove

DAY = datetime(2026, 12, 15, tzinfo=timezone.utc)                 # Tuesday
OPEN = DAY.replace(hour=14, minute=30).timestamp()               # 9:30 am New York
CLOSE = OPEN + 6.5 * 3600


def iso(t): return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def bar(t, o, c, v, wick=0.01):
    return {"t": iso(t), "o": o, "h": max(o, c) + wick, "l": min(o, c) - wick, "c": c, "v": v}


def runner(start=10.0):
    """Flat and quiet 9:30-11:00, then volume builds with buyers 11:00-11:30, then it runs to 12.00 by 1 pm and holds."""
    out, p = [], start
    for i in range(78):
        t = OPEN + 300 * i
        if i < 18: o, c, v = p, p, 1000
        elif i < 24: o, c, v = p, p + 0.03, 6000            # 11:00-11:30: building, buyers in control
        elif i < 42: o, c, v = p, p + 0.10, 9000            # 11:30-1:00: the run
        else: o, c, v = p, p, 2000
        out.append(bar(t, o, c, v)); p = c
    return out


def flat(price=50.0, v=3000):
    return [bar(OPEN + 300 * i, price, price + (0.01 if i % 2 else -0.01), v) for i in range(78)]


def gapper():
    pre = [bar(OPEN - 3600 + 300 * i, 10.0 + 0.2 * i, 10.2 + 0.2 * i, 4000) for i in range(12)]     # pre-market 10 -> 12.4
    return pre + [bar(OPEN + 300 * i, 12.4, 12.4, 3000) for i in range(78)]


def daily(prev_close, vol=50000):
    return [{"t": iso(DAY.timestamp() - 86400 * k + 5 * 3600), "o": prev_close, "h": prev_close, "l": prev_close, "c": prev_close, "v": vol} for k in range(25, 0, -1)] + \
           [{"t": iso(DAY.timestamp() + 5 * 3600), "o": prev_close, "h": prev_close, "l": prev_close, "c": prev_close, "v": vol}]


class MeasureTests(unittest.TestCase):
    def test_numbers_before_the_run(self):
        b = premove.parse(runner())
        ig = premove.ignition(b, OPEN, CLOSE, 10.0)
        self.assertEqual(ig["kind"], "intraday"); self.assertTrue(OPEN + 2 * 3600 <= ig["t"] <= OPEN + 3 * 3600)
        self.assertGreater(ig["after"], 0.1)
        m = premove.measure(b, OPEN + 2 * 3600, OPEN, 50000, 10.0)     # 11:30, as the run begins
        self.assertGreater(m["cmf"], 0.5); self.assertEqual(m["upvol"], 1.0); self.assertGreater(m["rvol"], 0)
        quiet = premove.measure(b, OPEN + 1.5 * 3600, OPEN, 50000, 10.0)   # 11:00, before anything happened
        self.assertLess(quiet["upvol"], 0.5)

    def test_gap_ups_start_in_the_pre_market(self):
        ig = premove.ignition(premove.parse(gapper()), OPEN, CLOSE, 10.0)
        self.assertEqual(ig["kind"], "gap"); self.assertLess(ig["t"], OPEN)

    def test_early_test_reports_what_was_lacking(self):
        ok, lacked = premove.early({"rvol": 1.2, "cmf": 0.3, "upvol": 0.7, "accel": 0.002, "move_open": 0.02, "run_hour": 0.0})
        self.assertFalse(ok); self.assertEqual(len(lacked), 1); self.assertIn("1.2x", lacked[0])
        self.assertTrue(premove.early({"rvol": 3, "cmf": 0.3, "upvol": 0.7, "accel": 0.002, "move_open": 0.02})[0])
        self.assertIn("already up more than 6%", premove.early({"rvol": 3, "cmf": 0.3, "upvol": 0.7, "accel": 0.002, "move_open": 0.09})[1][0])

    def test_volume_curve(self):
        self.assertEqual(premove.curve(0), 0.0); self.assertEqual(premove.curve(390), 1.0); self.assertAlmostEqual(premove.curve(45), 0.18, 2)


class AutopsyTests(unittest.TestCase):
    def setUp(self):
        self.five = {"RUN": runner(), "GAP": gapper(), "FLAT": flat(), "BUSY": flat(80.0, 9000)}
        self.day = {"RUN": daily(10.0), "GAP": daily(10.0), "FLAT": daily(50.0), "BUSY": daily(80.0, 90000)}
        def get(url, body=None, headers=None):
            if "timeframe=5Min" in url: return {"bars": {s: b for s, b in self.five.items() if s in url}}
            if "timeframe=1Day" in url: return {"bars": {s: b for s, b in self.day.items() if s in url}}
            if "/news" in url: return {"news": [{"headline": "Run Corp wins contract", "symbols": ["RUN"]}] if "RUN" in url else []}
            return {}
        self.m = movers.Missed(Path(tempfile.mkdtemp()) / "m.json", get, {}, {}, log=lambda *a: None)
        self.m.disc = discover.Discovery(Path(tempfile.mkdtemp()) / "d.json", get, {}, self.m.bars, log=lambda *a: None)

    def test_autopsy_explains_each_mover_and_measures_the_control_group(self):
        now = CLOSE + 900
        self.m.disc.note_scout([{"symbol": "RUN", "kind": "stock"}], OPEN + 4 * 3600)        # the Scout saw it only at 1:30
        rows = [{"symbol": "RUN", "change": 0.2, "price": 12.0, "watched": False}, {"symbol": "GAP", "change": 0.24, "price": 12.4, "watched": False}]
        moves = [(0.2, "RUN", 12.0), (0.24, "GAP", 12.4), (0.0, "FLAT", 50.0), (0.005, "BUSY", 80.0)]
        ctrl = self.m.autopsy("2026-12-15", now, rows, moves, {s: b for s, b in self.day.items()}, {"rows": [{"symbol": "GAP"}]})
        run, gap = rows[0]["pre"], rows[1]["pre"]
        text = " ".join(run["why"])
        self.assertIn("Reached the Scout's list at 1:30 PM, after the run started", text)
        self.assertIn("One article before the run", text); self.assertIn("Not among yesterday's gainers", text)
        self.assertIn("live discovery's emerging test", text)
        self.assertEqual(gap["kind"], "gap"); self.assertIn("gap up", " ".join(gap["why"])); self.assertIn("Among yesterday's gainers", " ".join(gap["why"]))
        self.assertEqual(ctrl["symbols"], ["BUSY", "FLAT"]); self.assertEqual(ctrl["n"], 2)
        rec = {"date": "2026-12-15", "rows": rows, "trend": 0, "spike": 0, "control": ctrl}
        f = movers.fingerprint([rec])
        self.assertEqual((f["movers"]["n"], f["control"]["n"], f["gaps"]), (1, 2, 1))
        self.assertGreater(f["movers"]["cmf"], f["control"]["cmf"])


class EarlyScannerTests(unittest.TestCase):
    def test_flags_once_on_a_pass_and_scores_after_the_close(self):
        five = {"RUN": runner(), "FLAT": flat(), "CHEAP": [{**b, **{k: b[k] / 20 for k in "ohlc"}} for b in runner()]}
        def get(url, body=None, headers=None):
            if "movers" in url: return {"gainers": [{"symbol": "RUN", "price": 10.5}, {"symbol": "PENY", "price": 0.5}]}
            if "most-actives" in url: return {"most_actives": [{"symbol": "FLAT"}, {"symbol": "SPY"}, {"symbol": "CHEAP"}]}
            if "timeframe=1Day" in url: return {"bars": {"RUN": daily(10.0, 20000), "FLAT": daily(50.0), "CHEAP": daily(0.5, 20000)}}
            if "timeframe=5Min" in url:
                upto = datetime.fromisoformat(url.split("start=")[1].split("&")[0].replace("%3A", ":").replace("Z", "+00:00")).timestamp()
                return {"bars": {s: [b for b in v if datetime.fromisoformat(b["t"].replace("Z", "+00:00")).timestamp() + 300 <= self.now] for s, v in five.items()}}
            return {}
        bars = lambda syms, start, tf: movers.Missed.bars(type("M", (), {"get_json": staticmethod(get), "auth": {}})(), syms, start, tf)
        d = discover.Discovery(Path(tempfile.mkdtemp()) / "d.json", get, {}, bars, log=lambda *a: None)
        self.assertEqual(d.universe(), ["CHEAP", "FLAT", "RUN"])                         # no funds; the most-active list carries no price
        self.now = OPEN + 1800; self.assertEqual(d.step(self.now), 0)                    # 10:00, the first pass: nothing yet
        flagged = None
        for k in range(1, 20):
            self.now = OPEN + 1800 + 900 * k                                             # checked every 15 minutes here
            d.last = 0; d.step(self.now)
            if d.flags("2026-12-15"): flagged = d.flags("2026-12-15"); break
        self.assertIsNotNone(flagged); self.assertIn("RUN", flagged); self.assertNotIn("FLAT", flagged); self.assertNotIn("CHEAP", flagged)   # same pattern, under $5
        f = flagged["RUN"]; self.assertLess(f["t"], OPEN + 4 * 3600); self.assertEqual((f["kind"], f["added"], f["note"]), ("emerging", False, "log only"))
        d.score("2026-12-15", {"RUN": (12.0, 12.1)})
        s = d.summary(); self.assertEqual((s["n"], s["up"]), (1, 1)); self.assertGreater(s["avg"], 0)

    def test_weekends_and_outside_hours_do_nothing(self):
        d = discover.Discovery(Path(tempfile.mkdtemp()) / "d.json", lambda *a: {}, {}, lambda *a: {}, log=lambda *a: None)
        self.assertIsNone(d.step(OPEN + 1000 - 4 * 86400))                              # Friday? no: Saturday
        self.assertIsNone(d.step(OPEN + 600))                                            # 9:40, before the first pass


if __name__ == "__main__":
    unittest.main()
