import json, tempfile, unittest
from pathlib import Path
import afd, weather, wxcard
from test_weather import NOW, api


class RunningTests(unittest.TestCase):
    def test_running_warm_lifts_the_expected_high(self):
        # forecast said 40 at 14:00 local; the station reads 43 at 14:05 -> running 3 warm
        base = api({14: 40, 15: 44, 16: 43}, [(9, 36), (14.08, 43)])
        flat = weather.NYTemp(base).expected(NOW + 600, carry=0.0)
        warm = weather.NYTemp(base).expected(NOW + 600)
        self.assertEqual(warm["running"], 3.0); self.assertAlmostEqual(warm["mu"] - flat["mu"], 1.5)
        self.assertIsNone(weather.NYTemp(api({14: 40, 15: 44}, [(9, 36)])).expected(NOW)["running"])     # no recent reading: no adjustment

    def test_a_huge_gap_is_capped(self):
        e = weather.NYTemp(api({14: 40, 15: 44}, [(14.08, 60)])).expected(NOW + 600)
        self.assertEqual(e["running"], weather.RUN_CAP)


class Team:
    def __init__(self, reply): self.reply, self.asked = reply, []
    def configured(self): return True
    def is_on(self, r): return True
    def paused(self, now=None): return False
    def ask(self, rid, user, now=None, system=None, **k): self.asked.append((user, system)); return self.reply


def nws_products(pid="AFD-OKX-1"):
    def get(url, body=None, headers=None):
        assert headers and "User-Agent" in headers
        if "/types/AFD/locations/OKX" in url: return {"@graph": [{"id": pid, "issuanceTime": "2026-12-13T15:20:00+00:00"}]}
        if url.endswith("/products/" + pid): return {"productText": "AREA FORECAST DISCUSSION ... clouds will clear by late morning, so highs should run a few degrees warmer than guidance. " * 4}
        raise AssertionError(url)
    return get


class VetoTests(unittest.TestCase):
    def make(self, lean="warmer"):
        t = Team(json.dumps({"lean": lean, "degrees": 2, "why": "clouds clear by late morning"}))
        return afd.Discussions(Path(tempfile.mkdtemp()) / "a.json", nws_products(), t, now=lambda: NOW, log=lambda *a, **k: None), t

    def test_which_way_a_bet_leans(self):
        self.assertEqual(afd.bet_leans(46, 47, "YES", 44), "warm"); self.assertEqual(afd.bet_leans(46, 47, "NO", 44), "cool")
        self.assertEqual(afd.bet_leans(None, 41, "YES", 44), "cool"); self.assertEqual(afd.bet_leans(44, 44, "YES", 44.2), "")

    def test_reads_once_per_issue_and_blocks_only_the_opposite_lean(self):
        d, t = self.make()
        self.assertTrue(d.refresh("NYC", "NYC", "KNYC", 44.0)); self.assertFalse(d.refresh("NYC", "NYC", "KNYC", 44.0))     # waits half an hour
        d.checked = {}; self.assertFalse(d.refresh("NYC", "NYC", "KNYC", 44.0)); self.assertEqual(len(t.asked), 1)       # same issue: not read again
        self.assertIn("Central Park", afd.READ.format(station="Central Park", city="NYC", mu=44)) ; self.assertIn("44°F", t.asked[0][1])
        cool_bet = {"id": "K:A", "range": (None, 41, "2026-12-13"), "ask": .3, "bid": .28}
        warm_bet = {"id": "K:B", "range": (46, 47, "2026-12-13"), "ask": .3, "bid": .28}
        self.assertIn("points warmer", d.check("NYC", cool_bet, "YES", 44.0)); self.assertEqual(d.check("NYC", warm_bet, "YES", 44.0), "")
        self.assertIn("points warmer", d.check("NYC", warm_bet, "NO", 44.0))
        self.assertEqual(len(d.d["vetoes"]), 2)

    def test_agree_or_unclear_never_blocks_and_old_reads_expire(self):
        d, _ = self.make("agree"); d.refresh("NYC", "NYC", "KNYC", 44.0)
        self.assertEqual(d.check("NYC", {"id": "x", "range": (None, 41, "2026-12-13"), "ask": .3, "bid": .28}, "YES", 44.0), "")
        w, _ = self.make(); w.refresh("NYC", "NYC", "KNYC", 44.0)
        self.assertEqual(w.check("NYC", {"id": "x", "range": (None, 41, "2026-12-13"), "ask": .3, "bid": .28}, "YES", 44.0, now=NOW + 11 * 3600), "")

    def test_the_record_settles_skipped_bets(self):
        d, _ = self.make(); d.refresh("NYC", "NYC", "KNYC", 44.0)
        d.check("NYC", {"id": "K:A", "range": (None, 41, "2026-12-13"), "ask": .25, "bid": .2}, "YES", 44.0)       # would have won only if the high <= 41
        d.check("NYC", {"id": "K:B", "range": (46, 47, "2026-12-13"), "ask": .3, "bid": .2}, "NO", 44.0)           # wins unless 46-47
        c = wxcard.Card(Path(tempfile.mkdtemp()) / "c.json"); c.observe("NYC", "2026-12-13", 46)
        r = d.record(c, lambda city: "2026-12-14")
        self.assertEqual((r["saved"], r["cost"]), (2, 0)); self.assertEqual(r["net"], 50.0)


if __name__ == "__main__":
    unittest.main()


class TrimTests(unittest.TestCase):
    def test_keeps_the_near_term_part(self):
        text = "SYNOPSIS... warm today. " * 30 + "\n.SHORT TERM...\nHighs near 70.\n\n.LONG TERM...\nNext week cooler.\n\n.AVIATION...\nVFR."
        out = afd.near_term(text)
        self.assertIn("Highs near 70", out); self.assertNotIn("Next week", out); self.assertNotIn("VFR", out)
        self.assertLessEqual(len(afd.near_term("x" * 9000)), afd.TEXT_MAX)
