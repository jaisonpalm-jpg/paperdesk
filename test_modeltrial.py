import json, tempfile, threading, time, unittest
from pathlib import Path
import modeltrial as mt

T0 = 1_800_000_000.0
ENV = {"LLM_API_KEY": "k", "LLM_BASE_URL": "https://openrouter.ai/api/v1", "TRIAL_MODELS": "cheap/a:3,pricey/b:5"}


def reply(action, conf, cost):
    return {"choices": [{"message": {"content": json.dumps({"action": action, "usd": 500, "why": "x", "confidence": conf})}}], "usage": {"cost": cost}}


class Fake:
    def __init__(self, answers): self.answers, self.calls = answers, []
    def __call__(self, url, body, headers):
        self.calls.append(body["model"]); return self.answers[body["model"]]


def make(answers, rand=0.0):
    f = Fake(answers)
    return mt.Trial(Path(tempfile.mkdtemp()) / "t.db", ENV, f, log=lambda *a, **k: None, now=lambda: T0, rand=lambda: rand), f


def wait_for(cond, s=2.0):
    end = time.time() + s
    while time.time() < end and not cond(): time.sleep(0.01)


class SampleTests(unittest.TestCase):
    def test_parse_models_and_replies(self):
        self.assertEqual(mt.parse_models("a/b:3,c/d:x,~e/f-latest:5"), [("a/b", 3.0), ("~e/f-latest", 5.0)])
        self.assertEqual(mt.read_call('ok {"action":"buy","confidence":72}'), ("BUY", 72.0)); self.assertIsNone(mt.read_call("no json"))

    def test_cheap_models_are_asked_more_and_the_cap_stops_them(self):
        t, f = make({"cheap/a": reply("BUY", 70, 0.0005), "pricey/b": reply("HOLD", 40, 0.01)}, rand=0.05)
        for i in range(60): t.save(T0 - 3600 - i, "X", 1, "cheap/a", "HOLD", 50, 0.0005); t.save(T0 - 3600 - i, "X", 1, "pricey/b", "HOLD", 50, 0.01)
        a, b = t.chance("cheap/a", 3, T0), t.chance("pricey/b", 5, T0)
        self.assertAlmostEqual(a, 0.1 / 0.75, places=3)                         # $3 a month is $0.10 a day; 1,500 calls at $0.0005 would be $0.75
        self.assertAlmostEqual(b, (5 / 30) / 15, places=3)                     # a cent a call: about 1 decision in 90
        n = t.offer("sys", "user", "BTC/USD", 100.0, {"action": "HOLD", "confidence": 40}, T0)
        self.assertEqual(n, 1); wait_for(lambda: f.calls); self.assertEqual(f.calls, ["cheap/a"])
        t.save(T0, "X", 1, "cheap/a", "HOLD", 50, 3.0); self.assertEqual(t.chance("cheap/a", 3, T0), 0.0)


class ScoreTests(unittest.TestCase):
    def test_grades_paper_and_the_paired_comparison(self):
        t, _ = make({})
        for k, (live, model, end) in enumerate([("HOLD", "BUY", 103.0), ("BUY", "HOLD", 97.0), ("HOLD", "HOLD", 100.0)]):
            at = T0 - 6 * 3600 + k * 60; sym = f"S{k}/USD"
            t.save(at, sym, 100.0, mt.LIVE, live, 50, 0); t.save(at, sym, 100.0, "cheap/a", model, 70, 0.001)
            with t.lock: t.db.execute("INSERT INTO prices VALUES (?,?,?)", (sym, at + 4 * 3600 + 60, end))
        r = t.records(T0)
        a, live = r["cheap/a"], r[mt.LIVE]
        self.assertEqual(a["buys"]["good"], 1); self.assertEqual(live["buys"]["bad"], 1)
        self.assertAlmostEqual(a["paper"], 1000 * (0.03 - 0.003), places=2)
        self.assertEqual(a["paired"], 3); self.assertEqual(a["agree"], 1); self.assertGreater(a["pair_self"], a["pair_live"])


class LadderTests(unittest.TestCase):
    def rec(self, **k):
        base = {"scored": 200, "buys": {"good": 30, "bad": 15, "flat": 5}, "weeks": 3, "weeks_up": 3, "paper": 400.0, "t": 1.8,
                "avg_win": 30.0, "avg_loss": 25.0, "drawdown": 80.0, "paired": 150, "pair_self": 400.0, "pair_live": 100.0}
        return {**base, **k}

    def test_rungs_need_more_evidence_and_a_win_over_the_live_lead(self):
        t, _ = make({}); live = {"drawdown": 100.0}
        self.assertTrue(t.qualifies(self.rec(), "co-lead", live)); self.assertFalse(t.qualifies(self.rec(), "lead", live))
        self.assertFalse(t.qualifies(self.rec(pair_self=50.0), "adviser", live))           # no better than DeepSeek on the same decisions
        self.assertFalse(t.qualifies(self.rec(t=0.4), "adviser", live))                    # profit that may be luck
        self.assertFalse(t.qualifies(self.rec(weeks_up=1), "adviser", live))               # not consistent
        self.assertFalse(t.qualifies(self.rec(drawdown=400.0), "adviser", live))           # riskier than DeepSeek
        self.assertFalse(t.qualifies(self.rec(avg_loss=60.0), "adviser", live))            # losers much bigger than winners

    def test_one_rung_a_week_up_and_straight_down(self):
        t, _ = make({}); good = self.rec(scored=400, buys={"good": 60, "bad": 25, "flat": 5}, weeks=4, weeks_up=4, t=2.5, paired=300)
        t.records = lambda now=None: {"cheap/a": good, mt.LIVE: {"drawdown": 100.0}}
        t.recent_loss = lambda m, now: 10.0
        day = 86400
        t.review(T0); self.assertEqual(t.level("cheap/a"), "adviser")
        t.review(T0 + day); self.assertEqual(t.level("cheap/a"), "adviser")                 # not before a week on the rung
        t.review(T0 + 8 * day); self.assertEqual(t.level("cheap/a"), "co-lead")
        t.review(T0 + 16 * day); self.assertEqual(t.level("cheap/a"), "lead")
        t.records = lambda now=None: {"cheap/a": {**good, "paper": -50.0}, mt.LIVE: {"drawdown": 100.0}}
        t.review(T0 + 17 * day); self.assertEqual(t.level("cheap/a"), "co-lead")             # down as soon as it fails
        t.recent_loss = lambda m, now: -500.0; t.buy_days = lambda m, now: 2
        t.review(T0 + 18 * day); self.assertEqual(t.level("cheap/a"), "observer")           # a bad week: straight down
        self.assertEqual(len(t.get("moves", [])), 5)


class VoteTests(unittest.TestCase):
    def test_blend_needs_a_majority_and_dissent_lowers_confidence(self):
        self.assertEqual(mt.blend("BUY", 80, 1.0, [("cheap/a", "BUY", 70, 1.0)])[:2], ("BUY", 75.0))
        a, c, text = mt.blend("BUY", 80, 1.0, [("cheap/a", "HOLD", 40, 0.5)])
        self.assertEqual(a, "BUY"); self.assertAlmostEqual(c, 80 / 1.5, places=1); self.assertIn("Vote:", text)   # 53: under 60, so the desk will not buy
        self.assertEqual(mt.blend("HOLD", 40, 1.0, [("cheap/a", "BUY", 90, 2.0)])[:2], ("BUY", 60.0))           # a proven lead can carry the call
        self.assertEqual(mt.blend("BUY", 90, 1.0, [("cheap/a", "SELL", 70, 1.0)])[0], "HOLD")

    def test_promoted_models_answer_the_live_decision(self):
        t, f = make({"cheap/a": reply("BUY", 70, 0.001), "pricey/b": reply("HOLD", 30, 0.01)})
        t.put("levels", {"cheap/a": "co-lead"})
        v = t.votes("sys", "user", "BTC/USD", 100.0, T0)
        self.assertEqual(v, [("cheap/a", "BUY", 70.0, 1.0)]); self.assertEqual(f.calls, ["cheap/a"])
        t.offer("sys", "user", "BTC/USD", 100.0, {"action": "HOLD", "confidence": 40}, T0, voted=True)
        with t.lock: models = [r[0] for r in t.db.execute("SELECT model FROM answers")]
        self.assertIn(mt.LIVE, models)


class TeamTests(unittest.TestCase):
    def test_the_vote_changes_the_desk_leads_call(self):
        import agents, pathlib
        def call(url, body, headers):
            sysmsg = body["messages"][0]["content"]
            txt = '{"action":"HOLD","usd":0,"why":"meh","confidence":40}' if "Desk Lead" in sysmsg else "Strength: 2"
            return {"choices": [{"message": {"content": txt}}]}
        team = agents.Team(pathlib.Path(tempfile.mkdtemp()) / "t.db", call, {"LLM_BASE_URL": "http://x", "LLM_API_KEY": "k", "LLM_MODEL": "m"}, lambda c, h: {"action": "HOLD", "usd": 0, "why": ""})
        t, _ = make({"cheap/a": reply("BUY", 95, 0.001)}); t.put("levels", {"cheap/a": "lead"})
        team.trial = t
        out = team.decide([100.0 + i * 0.1 for i in range(100)], 0, T0, "BTC/USD")
        self.assertEqual(out["action"], "BUY"); self.assertIn("vote", out["notes"]); self.assertGreater(out["usd"], 0)


if __name__ == "__main__":
    unittest.main()
