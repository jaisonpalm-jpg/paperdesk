import json, tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path
import shortscout, teamshort, short
from desk import Desk
from test_chartcontext import stock_days, OPEN

T10 = OPEN + 35 * 60          # Tuesday 10:05 am Eastern


def weak_day():
    """A stock that gapped below yesterday's low and keeps sliding on heavy volume."""
    c = stock_days(12, last_day_bars=3)
    y_low = min(x[3] for x in c if x[0] < OPEN)
    for k, x in enumerate(c[-3:]):
        p = y_low - 1.0 - 0.6 * k
        x[1], x[2], x[3], x[4], x[5] = p + 0.3, p + 0.4, p - 0.1, p, 5000.0
    return c


class Team:
    def __init__(self, reply): self.reply, self.asked = reply, []
    def configured(self): return True
    def is_on(self, r): return True
    def paused(self, now=None): return False
    def ask(self, rid, user, now=None, system=None, **k): self.asked.append(user); return self.reply


class SignTests(unittest.TestCase):
    def test_a_weak_stock_shows_its_signs(self):
        sg = shortscout.signs(weak_day(), stock_days(12, last_day_bars=3), "ACME", T10, "Morgan Stanley downgraded from Buy to Hold")
        text = " ".join(sg)
        for want in ("below VWAP", "below the opening range", "gapped down", "weaker than SPY", "bad catalyst: downgraded"): self.assertIn(want, text)
        self.assertEqual(shortscout.signs(stock_days(12, last_day_bars=3), stock_days(12, last_day_bars=3), "ACME", T10), [])


class ScoutTests(unittest.TestCase):
    def make(self, reply, admit_err=""):
        def get(url, body=None, headers=None):
            assert url.endswith("/screener/stocks/movers?top=25")
            return {"losers": [{"symbol": "ACME", "percent_change": -6.5, "price": 40}, {"symbol": "PENNY", "percent_change": -30, "price": 1.2},
                               {"symbol": "FLAT", "percent_change": -2.5, "price": 50}]}
        candles = lambda sym: weak_day() if sym == "ACME" else stock_days(12, last_day_bars=3)
        added = []
        sc = shortscout.ShortScout(Path(tempfile.mkdtemp()) / "s.json", get, lambda: {"k": "v"}, candles, lambda s: "", Team(reply),
                                   lambda sym, why, now: (added.append(sym) or admit_err), log=lambda *a: None)
        return sc, added

    def test_ten_oh_five_pass_picks_and_lists(self):
        sc, added = self.make(json.dumps({"picks": [{"symbol": "ACME", "why": "gap down on a downgrade"}, {"symbol": "FLAT", "why": "x"}]}))
        self.assertIsNone(sc.step(OPEN + 600))                                       # 9:40: not yet
        self.assertEqual(sc.step(T10), 1); self.assertEqual(added, ["ACME"])      # FLAT showed too few signs, so it was never offered
        self.assertEqual(sc.short_list(T10), {"ACME"}); self.assertIn("ACME", sc.team.asked[0]); self.assertNotIn("PENNY", sc.team.asked[0])
        self.assertIsNone(sc.step(T10 + 60))                                          # one pass per slot
        self.assertEqual(sc.short_list(T10 + 6 * 86400), set())                       # entries last 5 days

    def test_a_refused_add_stays_off_the_list(self):
        sc, _ = self.make(json.dumps({"picks": [{"symbol": "ACME", "why": "x"}]}), admit_err="every team-added market holds a position")
        sc.step(T10); self.assertEqual(sc.short_list(T10), set())


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        class T:
            def decide(s, closes, held, now, symbol, side="long"):
                self.calls.append((closes[-1], side)); return {"action": "BUY", "usd": 4000, "why": "weak"}
        self.agent = teamshort.make_agent(T(), lambda: {"ACME", "EARN"}, lambda s: s == "EARN", now=lambda: self.now)
        self.now = T10

    def test_only_the_short_list_and_real_prices_reach_the_team(self):
        self.assertEqual(self.agent([1 / 40.0] * 40, 0, "OTHER")["action"], "HOLD"); self.assertEqual(self.calls, [])
        p = self.agent([1 / 40.0] * 40, 0, "ACME")
        self.assertEqual(self.calls, [(40.0, "short")]); self.assertEqual(p["usd"], teamshort.MAX_USD)

    def test_earnings_late_day_and_overnight_guards(self):
        self.assertIn("earnings", self.agent([1 / 40.0] * 40, 0, "EARN")["why"])
        self.now = OPEN + 6 * 3600 + 10 * 60                                          # 3:40 pm
        self.assertIn("too late", self.agent([1 / 40.0] * 40, 0, "ACME")["why"])
        self.now = OPEN + 6 * 3600 + 21 * 60                                          # 3:51 pm
        self.assertEqual(self.agent([1 / 40.0] * 40, 300, "ACME")["action"], "SELL")

    def test_funding_and_stop(self):
        d = Desk(":memory:", symbols=["SPY"]); teamshort.fund(d)
        self.assertEqual(d.get("cash", 0), 10_000.0); self.assertEqual(d.limit("stop_loss"), 0.015)


class ShortModeTests(unittest.TestCase):
    def test_the_team_is_told_and_short_cover_map_to_the_flipped_account(self):
        import agents
        seen = []
        def call(url, body, headers):
            sysmsg, user = body["messages"][0]["content"], body["messages"][1]["content"]; seen.append(user)
            txt = '{"action":"SHORT","usd":400,"why":"breakdown","confidence":72}' if "Desk Lead" in sysmsg else "Strength: 2"
            return {"choices": [{"message": {"content": txt}}]}
        team = agents.Team(Path(tempfile.mkdtemp()) / "t.db", call, {"LLM_BASE_URL": "http://x", "LLM_API_KEY": "k", "LLM_MODEL": "m"}, lambda c, h: {"action": "HOLD", "usd": 0, "why": ""})
        out = team.decide([40.0 - i * 0.05 for i in range(100)], 0, T10, "ACME", side="short")
        self.assertEqual(out["action"], "BUY"); self.assertTrue(any("SHORT ACCOUNT" in u for u in seen))
        plain = team.decide([40.0] * 100, 0, T10, "ACME", side="short")
        self.assertEqual(plain["action"], "BUY")


if __name__ == "__main__":
    unittest.main()
