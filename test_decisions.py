import unittest
import agents, decisions
from desk import Desk
from test_agents import team, REPLIES, CLOSES

T0 = 1_800_000_000.0


def lead(reply): return dict(REPLIES, **{"Desk Lead": reply})


class ConfidenceTests(unittest.TestCase):
    def test_a_confident_buy_is_sized_by_code_not_by_the_model(self):
        t, _ = team(replies=lead('{"action":"BUY","confidence":80,"usd":9000,"why":"Breakout on volume."}'))
        p = t.decide(CLOSES, 0); self.assertEqual(p["action"], "BUY"); self.assertAlmostEqual(p["usd"], 625.0); self.assertIn("confidence 80", p["why"])
        t, _ = team(replies=lead('{"action":"BUY","confidence":100,"usd":1,"why":"x"}')); self.assertEqual(t.decide(CLOSES, 0)["usd"], 1000.0)
        t, _ = team(replies=lead('{"action":"BUY","confidence":60,"usd":1,"why":"x"}')); self.assertEqual(t.decide(CLOSES, 0)["usd"], 250.0)

    def test_a_buy_under_sixty_becomes_a_hold_and_says_why(self):
        t, _ = team(replies=lead('{"action":"BUY","confidence":55,"usd":500,"why":"Maybe."}'))
        p = t.decide(CLOSES, 0); self.assertEqual((p["action"], p["usd"]), ("HOLD", 0.0)); self.assertIn("under 60", p["why"]); self.assertEqual(p["confidence"], 55)

    def test_a_sell_with_no_amount_sells_the_position_and_odd_numbers_are_clamped(self):
        t, _ = team(replies=lead('{"action":"SELL","confidence":70,"usd":0,"why":"Breaking down."}'))
        self.assertEqual(t.decide(CLOSES, 800)["usd"], 800)
        t, _ = team(replies=lead('{"action":"BUY","confidence":400,"usd":1,"why":"x"}')); self.assertEqual(t.decide(CLOSES, 0)["usd"], 1000.0)

    def test_an_old_style_reply_without_confidence_still_works(self):
        t, _ = team(); p = t.decide(CLOSES, 0); self.assertEqual(p["action"], "BUY"); self.assertNotIn("confidence", p)

    def test_the_prompts_no_longer_tell_the_team_to_prefer_holding(self):
        lead_p, skeptic_p = agents.BY_ID["lead"]["prompt"], agents.BY_ID["skeptic"]["prompt"]
        self.assertNotIn("Prefer HOLD", lead_p); self.assertIn("confidence", lead_p); self.assertIn("Strength", skeptic_p)


def rows(sym, prices, actions=None, why="Team call", start=T0, step=900):
    actions = actions or ["HOLD"] * len(prices)
    return [(start + i * step, a, p, why, sym) for i, (p, a) in enumerate(zip(prices, actions))]


class ScoreTests(unittest.TestCase):
    def test_a_hold_before_a_rise_is_a_miss_and_before_a_drop_is_dodged(self):
        up = rows("BTC/USD", [100] + [100] * 3 + [101] * 30)                          # +1% an hour later and stays
        c = decisions.score(up, T0 + 86400)
        self.assertGreater(c["horizons"]["1h"]["HOLD"]["missed"], 0); self.assertEqual(c["misses"][0]["symbol"], "BTC/USD"); self.assertAlmostEqual(c["misses"][0]["move"], 0.01)
        down = decisions.score(rows("SPY", [100] * 4 + [99] * 30), T0 + 86400); self.assertGreater(down["horizons"]["1h"]["HOLD"]["dodged"], 0)

    def test_the_bar_depends_on_the_market(self):
        small = [100] * 4 + [100.4] * 30                                                # +0.4%: real for a stock, noise for crypto
        self.assertEqual(decisions.score(rows("BTC/USD", small), T0 + 86400)["horizons"]["1h"]["HOLD"]["missed"], 0)
        self.assertGreater(decisions.score(rows("SPY", small), T0 + 86400)["horizons"]["1h"]["HOLD"]["missed"], 0)
        self.assertGreater(decisions.score(rows("EUR_USD", [1.17] * 4 + [1.1725] * 30), T0 + 86400)["horizons"]["1h"]["HOLD"]["missed"], 0)

    def test_buys_and_sells_are_graded_the_other_way_round(self):
        acts = ["BUY"] + ["HOLD"] * 33
        c = decisions.score(rows("BTC/USD", [100] * 4 + [102] * 30, acts), T0 + 86400); self.assertEqual(c["horizons"]["1h"]["BUY"]["good"], 1)
        acts = ["SELL"] + ["HOLD"] * 33
        c = decisions.score(rows("BTC/USD", [100] * 4 + [102] * 30, acts), T0 + 86400); self.assertEqual(c["horizons"]["1h"]["SELL"]["bad"], 1)

    def test_manual_orders_failed_calls_and_unscorable_decisions_are_left_out(self):
        r = rows("BTC/USD", [100] * 3, why="Manual order") + rows("BTC/USD", [100] * 3, why="Desk Lead failed: x", start=T0 + 3000)
        c = decisions.score(r, T0 + 86400); self.assertEqual(c["n"], 0)
        recent = decisions.score(rows("BTC/USD", [100] * 3), T0 + 3000); self.assertEqual(c["n"], 0); self.assertEqual(recent["n"], 0)   # no prices four hours on yet
        self.assertIn("Not enough", recent["verdict"])

    def test_a_long_record_gets_a_plain_verdict(self):
        c = decisions.score(rows("BTC/USD", [100] * 10 + [102] * 60), T0 + 86400 * 2); self.assertIn("holds scored at four hours", c["verdict"])

    def test_reads_the_desk_log(self):
        d = Desk(":memory:", lambda c, h: {"action": "HOLD", "usd": 0, "why": "x"}, "t", ["BTC/USD"])
        with d.lock:
            d.db.executemany("INSERT INTO log (t, action, usd, price, why, verdict, symbol, notes) VALUES (?,?,?,?,?,?,?,?)",
                             [(t, a, 0, p, w, "", s, None) for t, a, p, w, s in rows("BTC/USD", [100] * 4 + [101] * 30)]); d.db.commit()
        self.assertGreater(decisions.card(d, T0 + 86400)["horizons"]["1h"]["HOLD"]["missed"], 0)


if __name__ == "__main__":
    unittest.main()
