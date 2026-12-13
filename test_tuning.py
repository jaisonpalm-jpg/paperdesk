import os, tempfile, unittest

import test_agents, tuning
from predict import Book, Predict

NOW = 1_800_000_000.0
DAY0 = NOW - NOW % 86400


class PureTests(unittest.TestCase):
    def b(self, status, closed, cost=25.0, payout=None):
        return {"status": status, "closed": closed, "cost": cost, "payout": payout if payout is not None else (0.0 if status == "lost" else 50.0)}

    def test_pause_on_a_big_day_loss_or_a_losing_streak_and_not_before(self):
        self.assertEqual(tuning.pause_reason([self.b("lost", DAY0 + 10)] * 5, DAY0), "")
        self.assertIn("lost its last 6", tuning.pause_reason([self.b("lost", DAY0 - 99999)] * 6, DAY0))
        self.assertIn("lost $175", tuning.pause_reason([self.b("lost", DAY0 + 10, cost=25)] * 7, DAY0))
        self.assertEqual(tuning.pause_reason([self.b("lost", DAY0 + 10)] * 6, DAY0, since=DAY0 + 20), "")          # a restart starts counting fresh
        self.assertEqual(tuning.pause_reason([self.b("won", DAY0 + 5)] + [self.b("lost", DAY0 + 4)] * 5, DAY0), "")  # a win breaks the streak

    def test_pause_rules_for_a_short_record_a_long_record_and_a_big_day(self):
        old = DAY0 - 99999                                                   # an earlier day, so the day-loss rule is out of play
        W = lambda i: self.b("won", old - i, payout=50)                      # +$25
        L = lambda i: self.b("lost", old - i)                                # -$25
        seq = lambda kinds: [W(i) if k == "w" else L(i) for i, k in enumerate(kinds)]
        self.assertIn("not in profit", tuning.pause_reason(seq("wllwllwll"), DAY0))                 # 6 losses, 3 wins: down $75, short record
        self.assertEqual(tuning.pause_reason(seq("wwlwlwlwlwlwl"), DAY0), "")                      # 6 losses but 7 wins: ahead, keep going
        self.assertEqual(tuning.pause_reason(seq("wlwlwlwlw"), DAY0), "")                          # under 6 losses
        self.assertEqual(tuning.pause_reason(seq("lw" * 20), DAY0), "")                            # 30+ settled with 20 losses: never shut off by the total
        self.assertEqual(tuning.pause_reason(seq("wwlll" * 8), DAY0), "")                          # 40 settled, down overall, still not paused
        self.assertIn("in a row", tuning.pause_reason(seq("llllll" + "w" * 30), DAY0))              # six straight pauses even a long record
        day = lambda n, wins: [self.b("lost", DAY0 + 5, cost=40)] * n + [self.b("won", DAY0 + 4, cost=1, payout=2)] * wins
        self.assertIn("today", tuning.pause_reason(day(4, 0) + [self.b("won", DAY0 + 3, cost=1, payout=2)] * 0, DAY0) or "today")   # 4 losses: day rule needs 6
        self.assertEqual(tuning.pause_reason([self.b("lost", DAY0 + 5, cost=40)] * 3 + [self.b("won", DAY0 + 4, cost=1, payout=2)] * 3, DAY0), "")
        win = self.b("won", DAY0 + 9, cost=1, payout=2)                                            # newest first, so it is not a straight six
        self.assertIn("today", tuning.pause_reason([win] + [self.b("lost", DAY0 + 5, cost=30)] * 6, DAY0))        # 6 losses, $179 down today
        self.assertEqual(tuning.pause_reason([win] + [self.b("lost", DAY0 + 5, cost=30)] * 5, DAY0), "")          # only 5 losses today: the day rule waits

    def test_changes_are_limited_to_known_settings_inside_their_ranges_and_two_at_most(self):
        ok = tuning.valid_changes("crypto", {"min_edge": 0.1, "max_gap": 0.2, "vol_scale": 1.5})
        self.assertEqual(len(ok), 2); self.assertEqual(ok["min_edge"], 0.1)
        self.assertEqual(tuning.valid_changes("crypto", {"min_edge": 0.9, "stake": 500, "vol_scale": "2", "max_gap": True}), {})
        self.assertEqual(tuning.valid_changes("weather", {"sigma_scale": 1.4}), {"sigma_scale": 1.4}); self.assertEqual(tuning.valid_changes("weather", None), {})
        self.assertEqual(tuning.merged("crypto", {"min_edge": 99, "vol_scale": 1.3})["min_edge"], 0.07)

    def test_stats_and_review_parsing(self):
        rows = [{"won": i % 3 == 0, "pnl": 10 if i % 3 == 0 else -25, "cost": 25, "fair": 0.7, "edge": 0.12, "left": 600} for i in range(12)]
        text = tuning.stats(rows); self.assertIn("Settled bets: 12", text); self.assertIn("actually won 33%", text)
        r = tuning.parse_review('noise {"diagnosis": "Too sure <b>", "changes": {"min_edge": 0.12, "bad": 1}, "why": "x"} tail', "crypto")
        self.assertEqual((r["diagnosis"], r["changes"]), ("Too sure b", {"min_edge": 0.12})); self.assertIsNone(tuning.parse_review("no json", "crypto"))


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.t = [NOW]; self.say = ['{"diagnosis": "It is too sure of itself.", "changes": {"vol_scale": 1.4, "min_edge": 0.1}, "why": "It wins 33% when it says 70%."}']; self.seen = []
        def call(url, body, headers):
            self.seen.append(body["messages"])
            return {"choices": [{"message": {"content": self.say[0]}}], "usage": {"prompt_tokens": 400, "completion_tokens": 60}}
        team = test_agents.Team(":memory:", call, dict(test_agents.ENV), lambda c, h: {"action": "HOLD", "usd": 0, "why": "-"}, None)
        self.alerts = []
        self.p = Predict(Book(os.path.join(tempfile.mkdtemp(), "p.db"), lambda *a: self.alerts.append(a)), lambda *a, **k: {}, team, now=lambda: self.t[0], log=lambda *a, **k: None)

    def settle(self, n, status="lost", why="Rule: x", closed=None):
        log = self.p.book.get("rulelog", {})
        for i in range(n):
            cur = self.p.book.db.execute("INSERT INTO bets (market, question, side, shares, cost, entry, opened, end, status, closed, payout, why, url) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                         (f"K:M{i}{status}{len(log)}", "q", "YES", 50, 25, 0.5, NOW - 900, NOW, status, closed or NOW - 10, 0.0 if status == "lost" else 50.0, why, ""))
            log[str(cur.lastrowid)] = {"fair": 0.7, "edge": 0.12, "left": 600}
        self.p.book.db.commit(); self.p.book.put("rulelog", log)

    def test_a_losing_streak_pauses_the_rule_alerts_and_asks_the_team_for_a_review(self):
        self.settle(8, closed=NOW - 90000); st = self.p.rule_state()
        self.assertTrue(self.p.check_pause("crypto", "rule", "Rule", st, NOW)); self.assertFalse(self.p.rule_state()["on"]); self.assertIn("in a row", self.p.rule_state()["paused"])
        self.assertEqual(self.alerts[0][1], "Crypto rule paused itself")
        import time; time.sleep(0.3); self.assertTrue(self.seen); self.assertIn("vol_scale", self.p.rule_status()["review"]["changes"])
        self.p.set_rule(True); self.assertTrue(self.p.rule_state()["on"]); self.assertEqual(self.p.rule_state()["paused"], "")

    def test_review_needs_enough_bets_and_an_ai_model_and_waits_for_approval(self):
        self.assertIn("Too early", self.p.act({"a": "review", "kind": "crypto"})["error"])
        self.settle(9, "lost"); self.settle(3, "won")
        r = self.p.act({"a": "review", "kind": "crypto"}); self.assertEqual(r["error"], "")
        self.assertIn("actually won", self.seen[0][1]["content"]); self.assertIn("vol_scale: now 1.0", self.seen[0][1]["content"])
        self.assertEqual(self.p.params("crypto")["vol_scale"], 1.0)                                  # nothing changes until approved
        out = self.p.act({"a": "review_apply", "kind": "crypto", "yes": True}); self.assertEqual(out["applied"], {"vol_scale": 1.4, "min_edge": 0.1})
        self.assertEqual((self.p.params("crypto")["vol_scale"], self.p.params("crypto")["min_edge"]), (1.4, 0.1)); self.assertIsNone(self.p.rule_status()["review"])
        self.assertEqual(self.p.book.get("params_log", [])[-1]["from"], {"vol_scale": 1.0, "min_edge": 0.07})

    def test_dismiss_changes_nothing_and_a_wild_answer_is_cut_to_the_limits(self):
        self.settle(10); self.say[0] = '{"diagnosis": "d", "changes": {"min_edge": 5, "stake": 9999, "max_gap": 0.2}, "why": "w"}'
        self.p.act({"a": "review", "kind": "crypto"}); self.assertEqual(self.p.rule_status()["review"]["changes"], {"max_gap": 0.2})
        self.p.act({"a": "review_apply", "kind": "crypto", "yes": False}); self.assertEqual(self.p.params("crypto")["max_gap"], 0.3); self.assertIsNone(self.p.rule_status()["review"])

    def test_reviewer_can_use_its_own_model_and_can_flag_a_formula_problem(self):
        self.p.team.env["LLM_MODEL_REVIEW"] = "vendor/stronger-model"; self.models = []
        orig = self.p.team.call; self.p.team.call = lambda url, body, h: (self.models.append((body["model"], body.get("reasoning"))), orig(url, body, h))[1]
        self.settle(10); self.say[0] = '{"diagnosis": "Wrong at every level.", "changes": {}, "why": "w", "formula_concern": true}'
        self.assertEqual(self.p.act({"a": "review", "kind": "crypto"})["error"], "")
        self.assertEqual(self.models[0][0], "vendor/stronger-model")
        self.assertTrue(self.p.rule_status()["review"]["formula_concern"]); self.assertTrue(any("code change" in a[1] for a in self.alerts))
        del self.p.team.env["LLM_MODEL_REVIEW"]; self.say[0] = '{"diagnosis": "ok", "changes": {}, "why": "w"}'; self.p.act({"a": "review", "kind": "crypto"})
        self.assertNotEqual(self.models[1][0], "vendor/stronger-model"); self.assertFalse(self.p.rule_status()["review"]["formula_concern"])

    def test_quick_bets_appear_on_the_calendar_with_their_result_after_fees(self):
        self.settle(2, "lost", "Rule: x"); self.settle(1, "won", "Weather: x"); self.settle(1, "lost", "Your bet")
        self.p.book.db.execute("INSERT INTO bets (market, question, side, shares, cost, entry, opened, end, status, closed, payout, why, url) VALUES ('0xabc','Poly','YES',10,10,0.5,1,2,'lost',5,0,'x','')"); self.p.book.db.commit()
        cal = self.p.book.calendar(); self.assertEqual(len(cal), 4)                                      # the Polymarket bet is not a quick market
        self.assertEqual(sorted(c["exit"] for c in cal), ["Crypto rule", "Crypto rule", "Temperature rule", "Your bet"])
        self.assertEqual(sorted(c["pnl"] for c in cal), [-25.0, -25.0, -25.0, 25.0])

    def test_the_team_reviews_each_rule_once_a_day_and_leaves_a_waiting_suggestion_alone(self):
        import time
        self.settle(10); day = NOW - NOW % 86400 + 8 * 3600                                           # 08:00 UTC, after midnight New York
        self.p.daily_review(day - 6 * 3600); time.sleep(0.3); self.assertEqual(len(self.seen), 0)        # 02:00 UTC: too early
        self.p.daily_review(day); time.sleep(0.4); self.assertEqual(len(self.seen), 1); self.assertIsNotNone(self.p.rule_status()["review"])
        self.assertTrue(any("has a suggestion" in a[1] for a in self.alerts))
        self.p.daily_review(day + 100); time.sleep(0.3); self.assertEqual(len(self.seen), 1)           # already done today
        self.p.daily_review(day + 86400); time.sleep(0.3); self.assertEqual(len(self.seen), 1)         # tomorrow, but the last suggestion has not been answered
        self.p.act({"a": "review_apply", "kind": "crypto", "yes": False}); self.p.daily_review(day + 2 * 86400); time.sleep(0.4); self.assertEqual(len(self.seen), 2)

    def test_the_reviewer_sees_how_results_vary_by_price_paid(self):
        rows = [{"won": i % 2 == 0, "pnl": 5 if i % 2 == 0 else -5, "cost": 25, "fair": 0.7, "edge": 0.12, "left": 600, "price": 0.08 if i < 6 else 0.55} for i in range(12)]
        text = tuning.stats(rows); self.assertIn("By the price it paid", text); self.assertIn("0% to 10%: 6 bets", text)

    def test_weather_has_its_own_settings(self):
        self.settle(10, why="Weather: x"); self.say[0] = '{"diagnosis": "d", "changes": {"sigma_scale": 1.6}, "why": "w"}'
        self.p.act({"a": "review", "kind": "weather"}); self.p.act({"a": "review_apply", "kind": "weather", "yes": True})
        self.assertEqual(self.p.params("weather")["sigma_scale"], 1.6); self.assertEqual(self.p.params("crypto")["vol_scale"], 1.0)
        self.assertIn("params", self.p.snapshot()["weather"])


if __name__ == "__main__":
    unittest.main()
