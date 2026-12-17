import json, os, tempfile, unittest
from datetime import datetime, timezone
import journalrecap as jr

NOON = datetime(2026, 12, 16, 17, 0, tzinfo=timezone.utc).timestamp()      # Wed 12:00 New York
EVENING = datetime(2026, 12, 17, 2, 20, tzinfo=timezone.utc).timestamp()   # Wed 9:20 pm New York


def trip(sym, pnl, basis=100.0, hold=600, exit="Team call", why="Team: momentum", t1=NOON):
    return {"symbol": sym, "t0": t1 - hold, "t1": t1, "pnl": pnl, "basis": basis, "exit": exit, "why": why}


class FakeDesk:
    def __init__(self, trips): self.trips = trips
    def trips_between(self, t0, t1): return [t for t in self.trips if t0 <= t["t1"] < t1]


class FakeTeam:
    def __init__(self, reply): self.reply, self.asked = reply, []
    def configured(self): return True
    def is_on(self, rid): return rid == "lead"
    def paused(self, now=None): return False
    def ask(self, rid, user, now=None, system=None): self.asked.append(user); return self.reply


class RecapTests(unittest.TestCase):
    def setUp(self):
        self.trips = [trip("BTC/USD", 30), trip("BTC/USD", 25, hold=300),
                      trip("SOL/USD", -20, exit="Stop-loss", hold=4000), trip("SOL/USD", -22, exit="Stop-loss", hold=5000), trip("SOL/USD", -18, exit="Stop-loss", hold=3600)]
        self.quick = [{"t": NOON, "pnl": -10, "staked": 25, "rule": "TSA rule"} for _ in range(3)] + [{"t": NOON, "pnl": 12, "staked": 25, "rule": "TSA rule"}]
        self.path = os.path.join(tempfile.mkdtemp(), "r.json")

    def make(self, team=None):
        return jr.Recap(self.path, lambda: {"Crypto desk": FakeDesk(self.trips)}, lambda: self.quick, team, log=lambda *a: None)

    def test_numbers_include_the_amount_wagered(self):
        f = jr.facts({"Crypto desk": self.trips}, self.quick, NOON - 3600, NOON + 1)
        g = f["desks"]["Crypto desk"]
        self.assertEqual((g["n"], g["won"], g["stops"], g["staked"]), (5, 2, 3, 500.0))
        self.assertEqual(f["rules"]["TSA rule"]["staked"], 100.0)
        self.assertEqual((f["n"], f["net"], f["staked"]), (9, -23.0, 600.0))

    def test_rule_advice_names_the_problem_and_the_number(self):
        f = jr.facts({"Crypto desk": self.trips}, self.quick, NOON - 3600, NOON + 1)
        tips = jr.rule_advice(f); text = " ".join(t["do"] + " " + t["because"] for t in tips)
        self.assertLessEqual(len(tips), 3)
        self.assertIn("3 of 3 losing trades ended at the stop-loss", text)
        self.assertTrue("SOL/USD" in text or "TSA rule" in text or "held" in text)

    def test_without_ai_it_writes_from_the_numbers(self):
        r = self.make().write(NOON + 1)
        self.assertEqual(r["source"], "rules"); self.assertTrue(r["advice"]); self.assertIn("traded or bet", r["summary"]); self.assertTrue(r["partial"])

    def test_with_ai_it_uses_the_models_json_and_falls_back_on_junk(self):
        good = json.dumps({"summary": "Stops did the damage.", "advice": [{"do": "Wait for a second green candle on SOL", "because": "3 stop-outs"}]})
        t = FakeTeam("Sure:\n" + good); r = self.make(t).write(NOON + 1)
        self.assertEqual((r["source"], r["summary"], r["advice"][0]["because"]), ("ai", "Stops did the damage.", "3 stop-outs"))
        self.assertIn("Hints from the code", t.asked[0])
        r = self.make(FakeTeam("I cannot help")).write(NOON + 1); self.assertEqual(r["source"], "rules")

    def test_evening_once_and_a_manual_one_does_not_block_it(self):
        rc = self.make()
        self.assertFalse(rc.due(NOON)); rc.write(NOON + 1)
        self.assertTrue(rc.due(EVENING)); rc.step(EVENING)
        self.assertFalse(rc.due(EVENING + 60))
        v = rc.view(); self.assertEqual(len(v["recaps"]), 1); self.assertFalse(v["recaps"][0]["partial"])

    def test_a_quiet_day(self):
        self.trips, self.quick = [], []
        r = self.make(FakeTeam("{}")).write(NOON); self.assertEqual((r["n"], r["summary"]), (0, "Nothing closed today."))

    def test_entry_kind(self):
        self.assertEqual(jr.entry_kind("Spike: up 4% in 10 min"), "Spike"); self.assertEqual(jr.entry_kind("Momentum looks strong"), "Team call")


if __name__ == "__main__":
    unittest.main()
