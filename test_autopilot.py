import json, tempfile, unittest
from datetime import datetime, timezone
from pathlib import Path
import autopilot
from autopilot import Autopilot, is_big
from desk import Desk, add_market, remove_market, pos as autopilot_pos

T = 1_800_000_000.0   # 2027-01-15 08:00 UTC

_patch = None


def setUpModule():   # add_market checks that prices can be fetched; give it prices, and put the real function back afterwards
    global _patch
    from unittest import mock
    _patch = mock.patch("desk.fetch_market", lambda sym: market(sym)); _patch.start()


def tearDownModule():
    _patch.stop()


class FakeTeam:
    def __init__(self, replies=None):
        self.replies, self.asked, self.pickset, self.status = list(replies or []), [], [], {}
        self.on = True

    def configured(self): return self.on
    def is_on(self, r): return self.on
    def paused(self, now=None): return False
    def spent(self, now=None): return 0.5
    def cap(self): return 5.0
    def picks(self): return [{**p, "status": self.status.get(p["symbol"], p["status"])} for p in self.pickset]
    def set_pick(self, sym, status, by="you"): self.status[sym] = status; self.by = by
    def ask(self, rid, user, now=None, task="", system=None):
        self.asked.append((rid, user, system))
        r = self.replies.pop(0) if self.replies else None
        if isinstance(r, Exception): raise r
        return r


class FakeNews:
    def __init__(self): self.data = {}
    def items(self, sym, now=None): return self.data.get(sym, {"fallback": False, "items": []})


def bars(n=40, price=100.0, t=T):
    return [(t - 900 * (n - i), price) for i in range(n)] + [(t, price)]


def market(sym, t=T, price=100.0): return {"symbol": sym, "bid": price, "ask": price, "time": t, "bars": bars(price=price, t=t), "candles": []}


def talker(calls):
    def agent(closes, held, symbol=None, trigger=None):
        calls.append((symbol, trigger)); return {"action": "BUY", "usd": 500, "why": "headline looks good"}
    return agent


def make(replies=None, picks=None):
    calls = []
    crypto = Desk(":memory:", talker(calls), "Agent team", ["BTC/USD"])
    desks = {"crypto": crypto}
    team = FakeTeam(replies); team.pickset = picks or []
    news = FakeNews()
    ap = Autopilot(Path(tempfile.mkdtemp()) / "ap.json", team, desks, news, add_market, remove_market)
    return ap, team, news, crypto, calls


def pick(sym="SOL/USD", t=T - 60): return {"symbol": sym, "kind": "crypto", "price": 150, "pct": 9.0, "why": "real volume", "t": t, "status": "new"}


class KeywordTests(unittest.TestCase):
    def test_big_headlines_match_and_routine_ones_do_not(self):
        for t in ("Exchange hacked, $40M stolen", "SEC approves spot ETF", "Fed holds rates, CPI hotter", "Token to be delisted by major exchange", "Bitcoin surges past record high"):
            self.assertTrue(is_big(t), t)
        for t in ("Five things to know about staking", "Analyst updates price chart", "Weekly newsletter: markets in review", "Shiba fans celebrate holiday"):
            self.assertFalse(is_big(t), t)


class PickTests(unittest.TestCase):
    def test_lead_approves_and_the_market_is_added_and_recorded(self):
        ap, team, news, crypto, _ = make(['{"approve": true, "why": "Real volume."}'], [pick()])
        self.assertEqual(ap.review_picks(T), 1)
        self.assertIn("SOL/USD", crypto.symbols); self.assertEqual(team.status["SOL/USD"], "added"); self.assertEqual(team.by, "Team")
        self.assertEqual(ap.snapshot(T)["team_markets"][0]["symbol"], "SOL/USD"); self.assertIn("Added SOL/USD", ap.snapshot(T)["events"][0]["text"])
        self.assertIn("Already watching: BTC/USD", team.asked[0][1])

    def test_lead_turns_one_down(self):
        ap, team, *_ , crypto, _c = make(['{"approve": false, "why": "Looks like hype."}'], [pick()])
        self.assertEqual(ap.review_picks(T), 0); self.assertEqual(team.status["SOL/USD"], "dismissed"); self.assertEqual(crypto.symbols, ["BTC/USD"])

    def test_off_switch_no_model_stale_pick_and_bad_reply_leave_the_pick_for_the_person(self):
        ap, team, *_ = make(['{"approve": true}'], [pick()]); ap.set_on("add", False); self.assertEqual(ap.review_picks(T), 0); self.assertEqual(team.asked, [])
        ap, team, *_ = make(['{"approve": true}'], [pick()]); team.on = False; self.assertEqual(ap.review_picks(T), 0); self.assertEqual(team.asked, [])
        ap, team, *_ = make(['{"approve": true}'], [pick(t=T - 7 * 3600)]); self.assertEqual(ap.review_picks(T), 0); self.assertEqual(team.asked, [])
        ap, team, *_ , crypto, _c = make(["sure, go ahead"], [pick()]); self.assertEqual(ap.review_picks(T), 0); self.assertEqual(team.status, {}); self.assertEqual(crypto.symbols, ["BTC/USD"])
        self.assertEqual(ap.review_picks(T + 60), 0); self.assertEqual(len(team.asked), 1)       # not asked again for half an hour
        ap2, t2, *_ = make([RuntimeError("model down")], [pick()]); self.assertEqual(ap2.review_picks(T), 0)

    def test_only_a_string_true_counts_as_approval(self):
        ap, team, *_ = make(['{"approve": "yes"}'], [pick()]); self.assertEqual(ap.review_picks(T), 0); self.assertEqual(team.status["SOL/USD"], "dismissed")

    def test_daily_and_total_caps(self):
        n = autopilot.MAX_ADDS_DAY
        picks = [pick(f"A{chr(65 + i)}A/USD") for i in range(n + 1)]
        ap, team, *_ , crypto, _c = make(['{"approve": true}'] * (n + 1), picks)
        self.assertEqual(ap.review_picks(T), n); self.assertEqual(len(team.asked), n); self.assertNotIn(picks[-1]["symbol"], crypto.symbols)
        ap, team, *_ = make(['{"approve": true}'] * 12, [pick(f"X{chr(65 + i)}X/USD") for i in range(12)])
        for day in range(4): ap.review_picks(T + day * 90000)
        self.assertLessEqual(len([m for m in ap.get("team_markets", []) if ap.watching(m["symbol"])]), autopilot.MAX_TEAM_MARKETS)

    def test_a_market_the_desk_cannot_add_is_skipped_and_the_pick_is_not_marked_added(self):
        ap, team, *_ = make(['{"approve": true}'], [pick("BAD!!")]); self.assertEqual(ap.review_picks(T), 0); self.assertEqual(team.status["BAD!!"], "dismissed"); self.assertIn("Could not add", ap.snapshot(T)["events"][0]["text"])

    def test_prune_drops_idle_team_markets_after_a_week_but_keeps_ones_with_a_position(self):
        ap, team, news, crypto, _ = make(['{"approve": true}'] * 2, [pick("AAA/USD"), pick("BBB/USD")]); ap.review_picks(T)
        self.assertEqual(ap.prune(T + 6 * 86400), 0)
        crypto.put(autopilot_pos("btc", "BBB/USD"), 1.0)                          # a position is open in one of them
        self.assertEqual(ap.prune(T + 8 * 86400), 1); self.assertEqual(crypto.symbols, ["BTC/USD", "BBB/USD"])
        crypto.put(autopilot_pos("btc", "BBB/USD"), 0.0)
        self.assertEqual(ap.prune(T + 9 * 86400), 1); self.assertEqual(crypto.symbols, ["BTC/USD"]); self.assertEqual(ap.snapshot(T)["team_markets"], [])


class ReactTests(unittest.TestCase):
    def feed(self, news, sym, titles, t=T):
        news.data[sym] = {"fallback": False, "items": [{"title": x, "source": "s", "t": t - 60, "url": ""} for x in titles]}

    def test_first_look_never_reacts_then_a_big_new_headline_triggers_one_decision_with_the_headline(self):
        ap, team, news, crypto, calls = make(); crypto.tick(market("BTC/USD"), now=T); calls.clear()
        self.feed(news, "BTC/USD", ["Old: SEC approves ETF"]); self.assertEqual(ap.react(T), 0); self.assertEqual(calls, [])
        self.feed(news, "BTC/USD", ["Exchange hacked, funds stolen", "Old: SEC approves ETF"]); self.assertEqual(ap.react(T + 30), 1)
        self.assertEqual(calls[-1], ("BTC/USD", "Exchange hacked, funds stolen"))
        row = crypto.db.execute("SELECT why FROM log ORDER BY t DESC LIMIT 1").fetchone()[0]; self.assertTrue(row.startswith("Breaking news: Exchange hacked"))
        self.assertEqual(crypto.counts(0, T + 100)["news"], 1)
        self.assertEqual(ap.react(T + 60), 0)                                    # the same headline is not new twice

    def test_routine_old_fallback_halted_closed_and_off_cases_do_not_trigger(self):
        ap, team, news, crypto, calls = make(); crypto.tick(market("BTC/USD"), now=T); self.feed(news, "BTC/USD", ["x"]); ap.react(T); n0 = len(calls)
        self.feed(news, "BTC/USD", ["Five things to know"]); self.assertEqual(ap.react(T + 10), 0)
        news.data["BTC/USD"] = {"fallback": True, "items": [{"title": "Fed holds rates", "source": "f", "t": 0, "url": ""}]}; self.assertEqual(ap.react(T + 20), 0)
        news.data["BTC/USD"] = {"fallback": False, "items": [{"title": "SEC sues exchange", "source": "s", "t": T - 5 * 3600, "url": ""}]}; self.assertEqual(ap.react(T + 30), 0)   # five hours old
        self.feed(news, "BTC/USD", ["Token delisted"], T + 40); crypto.set_halt(True); self.assertEqual(ap.react(T + 40), 0)
        crypto.set_halt(False); ap.set_on("react", False); self.feed(news, "BTC/USD", ["Exchange hacked"], T + 50); self.assertEqual(ap.react(T + 50), 0); self.assertEqual(len(calls), n0)

    def test_half_hour_gap_and_daily_cap(self):
        ap, team, news, crypto, calls = make(); crypto.tick(market("BTC/USD"), now=T); self.feed(news, "BTC/USD", ["x"]); ap.react(T)
        self.feed(news, "BTC/USD", ["Hack one", "x"]); self.assertEqual(ap.react(T + 10), 1)
        self.feed(news, "BTC/USD", ["Hack two", "Hack one", "x"], T + 20); self.assertEqual(ap.react(T + 20), 0)           # too soon
        crypto.REACT_GAP = 0
        for i in range(10):
            crypto.tick(market("BTC/USD", t=T + 100 + i), now=T + 100 + i)
            self.feed(news, "BTC/USD", [f"Crash number {i}", "x"], T + 100 + i); ap.react(T + 100 + i)
        self.assertEqual(crypto.counts(0, T + 1000)["news"], crypto.REACT_DAY)

    def test_react_blocks_while_a_decision_is_running_and_respects_the_risk_gate(self):
        ap, team, news, crypto, calls = make(); crypto.tick(market("BTC/USD"), now=T)
        crypto.decide_lock.acquire(); self.assertFalse(crypto.react("BTC/USD", "Hack", T + 5)); crypto.decide_lock.release()
        crypto.set_limits({"max_order": 100}); self.assertTrue(crypto.react("BTC/USD", "Exchange hacked", T + 5))
        self.assertIn("Blocked", crypto.db.execute("SELECT verdict FROM log ORDER BY t DESC LIMIT 1").fetchone()[0])


class RecapTests(unittest.TestCase):
    def test_due_once_a_day_after_the_hour_and_off_switch(self):
        ap, team, *_ = make()
        early = datetime(2027, 1, 15, 1, 0, tzinfo=timezone.utc).timestamp(); late = datetime(2027, 1, 15, 3, 0, tzinfo=timezone.utc).timestamp()
        self.assertFalse(ap.recap_due(early)); self.assertTrue(ap.recap_due(late))
        ap.recap(late); self.assertFalse(ap.recap_due(late + 60)); self.assertTrue(ap.recap_due(late + 86400)); ap.set_on("recap", False); self.assertFalse(ap.recap_due(late + 86400))

    def test_recap_has_numbers_with_or_without_a_model_and_survives_a_failing_one(self):
        ap, team, news, crypto, _ = make(["A quiet day. Nothing to learn from three trades."])
        crypto.tick(market("BTC/USD"), now=T)
        crypto.log(T + 5, "BUY", 1000, 100, "x", "Filled on paper", "BTC/USD"); crypto.log(T + 9, "SELL", 1650, 110, "Take-profit", "Filled on paper", "BTC/USD")
        r = ap.recap(T + 100, force=True)
        self.assertEqual(r["comment"], "A quiet day. Nothing to learn from three trades."); self.assertIn("Crypto desk", r["lines"][0]); self.assertIn("1 trades closed (1 won", r["lines"][0]); self.assertIn("AI spend", r["lines"][-1])
        self.assertEqual(team.asked[-1][2], autopilot.RECAP); self.assertEqual(len(ap.snapshot(T)["recaps"]), 1)
        team.replies = [RuntimeError("down")]; r2 = ap.recap(T + 200, force=True); self.assertEqual(r2["comment"], ""); self.assertTrue(r2["lines"])
        team.on = False; self.assertTrue(ap.recap(T + 300, force=True)["lines"])

    def test_state_survives_a_restart_and_bad_files(self):
        ap, *_ = make(); ap.set_on("react", False); ap.event("add", "x")
        ap2 = Autopilot(ap.path, ap.team, ap.desks, ap.news, add_market, remove_market); self.assertFalse(ap2.on("react")); self.assertTrue(ap2.on("add")); self.assertEqual(len(ap2.get("events", [])), 1)
        ap.path.write_text("[1]"); self.assertTrue(Autopilot(ap.path, ap.team, ap.desks, ap.news, add_market, remove_market).on("react"))
        self.assertTrue(ap.set_on("nope", True)); self.assertTrue(ap.set_on("add", "yes"))

    def test_step_runs_every_part_even_if_one_fails(self):
        ap, team, news, crypto, calls = make(); logs = []; ap.log = logs.append
        ap.review_picks = lambda now=None: 1 / 0
        ap.step(T); self.assertTrue(any("ZeroDivisionError" in l for l in logs))


if __name__ == "__main__":
    unittest.main()


class HandsFreeTests(unittest.TestCase):

    def test_a_stale_pick_is_closed_by_the_team_not_left_for_the_person(self):
        ap, team, *_ = make([], [pick(t=T - autopilot.PICK_FRESH - 60)])
        self.assertEqual(ap.review_picks(T), 0); self.assertEqual(team.status["SOL/USD"], "dismissed"); self.assertEqual(team.by, "Team")
        self.assertIn("hours old", ap.snapshot(T)["events"][0]["text"]); self.assertEqual(team.asked, [])

    def test_past_the_daily_limit_picks_are_let_go_with_a_reason(self):
        ap, team, *_ = make([], [pick("NEW/USD")])
        ap.put("team_markets", [{"symbol": f"X{i}/USD", "t": T - 60, "why": ""} for i in range(autopilot.MAX_ADDS_DAY)])
        ap.review_picks(T); self.assertEqual(team.status["NEW/USD"], "dismissed"); self.assertIn("already added", ap.snapshot(T)["events"][0]["text"])

    def test_a_full_list_makes_room_by_dropping_the_oldest_idle_market(self):
        ap, team, news, crypto, _ = make(['{"approve": true, "why": "Strong."}'], [pick("NEW/USD")])
        olds = [f"O{chr(65 + i)}O/USD" for i in range(autopilot.MAX_TEAM_MARKETS)]
        for i, s in enumerate(olds): crypto.add_symbol(s)
        ap.put("team_markets", [{"symbol": s, "t": T - 3 * 86400 + i, "why": ""} for i, s in enumerate(olds)])
        crypto.put("btc|OAO/USD", 1.0)                                         # the oldest holds a position, so it stays
        self.assertEqual(ap.review_picks(T), 1)
        self.assertIn("OAO/USD", crypto.symbols); self.assertNotIn("OBO/USD", crypto.symbols); self.assertIn("NEW/USD", crypto.symbols)
        self.assertTrue(any("make room" in e["text"] for e in ap.snapshot(T)["events"]))

    def test_when_every_team_market_holds_a_position_the_pick_is_let_go(self):
        ap, team, news, crypto, _ = make(['{"approve": true}'], [pick("NEW/USD")])
        olds = [f"O{chr(65 + i)}O/USD" for i in range(autopilot.MAX_TEAM_MARKETS)]
        for s in olds: crypto.add_symbol(s); crypto.put("btc|" + s, 1.0)
        ap.put("team_markets", [{"symbol": s, "t": T - 3 * 86400, "why": ""} for s in olds])
        self.assertEqual(ap.review_picks(T), 0); self.assertEqual(team.status["NEW/USD"], "dismissed"); self.assertNotIn("NEW/USD", crypto.symbols)

    def test_an_added_market_gets_a_decision_as_soon_as_it_can(self):
        ap, team, news, crypto, _ = make(['{"approve": true, "why": "Strong."}'], [pick()])
        ap.review_picks(T); self.assertIn("SOL/USD", ap.get("first_look", {}))
        calls = []
        crypto.react = lambda sym, headline, now: calls.append((sym, headline)) or False   # no candles yet
        self.assertEqual(ap.first_look(T + 60), 0); self.assertIn("SOL/USD", ap.get("first_look", {}))
        crypto.react = lambda sym, headline, now: calls.append((sym, headline)) or True
        self.assertEqual(ap.first_look(T + 120), 1); self.assertNotIn("SOL/USD", ap.get("first_look", {})); self.assertIn("just added", calls[-1][1])
        ap.put("first_look", {"SOL/USD": {"t": T, "why": ""}}); crypto.react = lambda *a: False
        ap.first_look(T + 4000); self.assertEqual(ap.get("first_look", {}), {})          # gives up after an hour

    def test_a_market_added_by_hand_gets_a_first_look_and_the_verdict_as_an_alert(self):
        ap, team, news, crypto, _ = make([], [])
        said = []; ap.alert = lambda kind, title, body, now=None: said.append((title, body))
        crypto.add_symbol("JUN/USD"); ap.look_soon("JUN/USD", "You added it by hand.", now=T)
        asks = []
        def react(sym, headline, now):
            asks.append(headline)
            crypto.db.execute("INSERT INTO log (t, action, usd, price, why, verdict, symbol) VALUES (?,?,?,?,?,?,?)",
                              (now, "HOLD", 0, 1.0, "Breaking news: You just added this market · The spike is extended and volume is fading.", "No order", sym))
            return True
        crypto.react = react
        self.assertEqual(ap.first_look(T + 60), 1)
        self.assertIn("by hand", asks[0])
        self.assertEqual(said[-1], ("JUN/USD: the team holds", "The spike is extended and volume is fading."))

    def test_a_hand_added_stock_waits_for_the_open_and_a_blocked_buy_says_why(self):
        ap, team, news, crypto, _ = make([], [])
        crypto.add_symbol("JUN/USD"); ap.look_soon("JUN/USD", "x", now=T); crypto.react = lambda *a: False
        ap.first_look(T + 4000); self.assertIn("JUN/USD", ap.get("first_look", {}))        # still waiting after an hour
        ap.first_look(T + 19 * 3600); self.assertEqual(ap.get("first_look", {}), {})
        crypto.db.execute("INSERT INTO log (t, action, usd, price, why, verdict, symbol) VALUES (?,?,?,?,?,?,?)",
                          (T, "BUY", 500, 1.0, "Momentum.", "Blocked: too quiet to beat the fees", "JUN/USD"))
        self.assertEqual(ap.verdict_of(crypto, "JUN/USD")[0], "wanted to buy, but the risk gate blocked it: too quiet to beat the fees")
