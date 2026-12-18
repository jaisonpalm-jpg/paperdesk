import datetime
import unittest

import breakdown
import clock

# Thursday 17 Dec 2026, 3:00 pm Eastern
NOW = datetime.datetime(2026, 12, 17, 20, 0, tzinfo=datetime.timezone.utc).timestamp()
DAY0 = clock.midnight(NOW)


class Src:
    def __init__(self, trips): self.trips = trips
    def trips_between(self, t0, t1): return [t for t in self.trips if t0 <= t["t1"] < t1]


class Broken:
    def trips_between(self, t0, t1): raise OSError("gone")


def trip(sym, t1, pnl, why="Team buy", exit="Take profit"):
    return {"symbol": sym, "t0": t1 - 3600, "t1": t1, "pnl": pnl, "basis": 1000, "why": why, "exit": exit}


class BuildTests(unittest.TestCase):
    def build(self):
        team = Src([trip("BTC/USD", DAY0 + 3600, 12.0), trip("ETH/USD", DAY0 + 7200, -5.0, exit="Stop-loss"),
                    trip("SOL/USD", DAY0 - 86400, 20.0),                   # Wednesday: this week, not today
                    trip("SOL/USD", DAY0 - 6 * 86400, 99.0)])              # last Friday: not this week
        rule = Src([trip("SPY", DAY0 + 600, -3.0, why="Spike: volume 4x")])
        quiet = Src([])
        quick = [{"t": DAY0 + 900, "q": "Will BTC be up at 10:15?", "side": "yes", "pnl": 4.5, "staked": 10, "rule": "Crypto rule", "opened": DAY0},
                 {"t": DAY0 - 86400, "q": "NYC high above 40°F?", "side": "no", "pnl": -10, "staked": 10, "rule": "Temperature rule", "sold": True}]
        logs = []
        o = breakdown.build([("AI team", "AI team · crypto", "Team.", team), ("Comparison rules", "Spike rule · stocks", "Spikes.", rule),
                             ("Other tests", "Copy longs", "Copies.", quiet), ("Other tests", "Broken", "x", Broken()), ("Other tests", "Missing", "x", None)],
                            quick, NOW, log=logs.append)
        return o, logs

    def test_week_starts_on_monday(self):
        self.assertEqual(clock.day(breakdown.week_start(NOW)), "2026-12-14")
        self.assertEqual(breakdown.week_start(NOW), clock.midnight(breakdown.week_start(NOW)))

    def test_totals_for_today_and_the_week(self):
        o, _ = self.build()
        self.assertEqual((o["today"]["n"], o["today"]["won"], o["today"]["lost"]), (4, 2, 2))
        self.assertAlmostEqual(o["today"]["net"], 12 - 5 - 3 + 4.5)
        self.assertEqual(o["week"]["n"], 6); self.assertAlmostEqual(o["week"]["net"], 12 - 5 - 3 + 4.5 + 20 - 10)

    def test_accounts_show_what_won_and_lost(self):
        o, _ = self.build()
        team = next(a for a in o["accounts"] if a["name"] == "AI team · crypto")
        self.assertEqual(team["best"], {"what": "BTC", "net": 12.0}); self.assertEqual(team["worst"], {"what": "ETH", "net": -5.0})
        self.assertEqual([t["what"] for t in team["trades"]], ["ETH", "BTC", "SOL"])          # newest first, this week only
        self.assertEqual([t["today"] for t in team["trades"]], [True, True, False])
        spike = next(a for a in o["accounts"] if a["name"] == "Spike rule · stocks")
        self.assertEqual(spike["trades"][0]["why"], "Spike")

    def test_quick_markets_are_grouped_by_rule_with_the_market_named(self):
        o, _ = self.build()
        crypto = next(a for a in o["accounts"] if a["name"] == "Crypto rule")
        self.assertEqual(crypto["group"], "Quick markets"); self.assertIn("15-minute", crypto["what"])
        self.assertEqual(crypto["trades"][0]["what"], "Will BTC be up at 10:15?"); self.assertEqual(crypto["trades"][0]["why"], "yes")
        temp = next(a for a in o["accounts"] if a["name"] == "Temperature rule")
        self.assertEqual((temp["today"]["n"], temp["week"]["n"], temp["trades"][0]["exit"]), (0, 1, "Sold early"))

    def test_best_and_worst_today(self):
        o, _ = self.build()
        self.assertEqual(o["top"]["name"], "AI team · crypto"); self.assertEqual(o["bottom"]["name"], "Spike rule · stocks")

    def test_quiet_and_broken_accounts(self):
        o, logs = self.build()
        self.assertEqual(o["quiet"], ["Copy longs"])
        self.assertNotIn("Broken", [a["name"] for a in o["accounts"]])
        self.assertTrue(any("Broken" in l for l in logs))

    def test_an_empty_week(self):
        o = breakdown.build([("AI team", "AI team · crypto", "Team.", Src([]))], [], NOW)
        self.assertEqual((o["today"]["n"], o["week"]["n"], o["top"], o["bottom"], o["accounts"]), (0, 0, None, None, []))


class MicroTests(unittest.TestCase):
    def test_micro_trips(self):
        import tempfile, pathlib, microfut
        with tempfile.TemporaryDirectory() as d:
            m = microfut.Micro(pathlib.Path(d) / "m.json", lambda *a, **k: {"action": "HOLD"}, log=lambda *a: None)
            m.d["trades"] = [{"code": "MES", "opened": DAY0, "closed": DAY0 + 60, "pnl": 7.5, "why": "Trend turned"}]
            t = m.trips_between(DAY0, NOW)
            self.assertEqual((t[0]["symbol"], t[0]["pnl"]), ("MES", 7.5))


if __name__ == "__main__":
    unittest.main()
