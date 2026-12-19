import unittest
import predict, quickrule, tuning


class FakeFeeds:
    def __init__(self, **k): self.k = k
    def vol_floor(self, kind, asset, now): return self.k.get("floor", {}).get((kind, asset))
    def macro_block(self, kind, window, now): return self.k.get("block") if window else None
    def macro_next(self, kind, now): return self.k.get("next")
    def poly_mid(self, m, now): return self.k.get("poly")
    def station(self, city, now=None): return self.k.get("station")
    def faa_lines(self, now=None): return self.k.get("faa", [])
    def health(self): return [{"key": "vix", "label": "VIX", "state": "live", "at": 1, "note": ""}]
    def economy_anchors(self, now=None): return "CPI nowcast 3.1%"


def rig(**k):
    p = predict.Predict.__new__(predict.Predict); p.feeds = FakeFeeds(**k); p.now = lambda: 1000.0
    return p


class WireTests(unittest.TestCase):
    def test_no_feeds_means_nothing_changes(self):
        p = rig(); p.feeds = None
        self.assertEqual(p.with_floors({"a": 1}, "crypto", 0), {"a": 1}); self.assertIsNone(p.macro_hold("fx", {"macro_window": 15}, 0))
        self.assertEqual(p.poly_check({"bid": .4, "ask": .5}, "YES", .2, 0), ({}, "")); self.assertEqual(p.nws_check("NYC", {"range": (70, 71, "d")}, {"seen": 70}, 0), "")

    def test_floors_and_macro_window(self):
        p = rig(floor={("crypto", "Bitcoin"): 0.001}, block={"name": "CPI"})
        self.assertEqual(p.with_floors({}, "crypto", 0)["vol_floors"], {"Bitcoin": 0.001})
        self.assertEqual(p.macro_hold("stocks", {"macro_window": 15}, 0)["name"], "CPI")
        self.assertIsNone(p.macro_hold("stocks", {"macro_window": 0}, 0))                    # 0 turns the blackout off
        self.assertTrue(p.macro_card("fx", {"macro_window": 15})["hold"] == "CPI")

    def test_next_release_line(self):
        p = rig(next={"t": 1000 + 3 * 3600 + 600, "name": "CPI", "ccy": "US"})
        self.assertEqual(p.macro_line("stocks", 1000), "Next big release: CPI (US) in 3h 10m.")

    def test_polymarket_agreement_skips_a_big_claimed_edge_only(self):
        m = {"bid": 0.48, "ask": 0.52}
        p = rig(poly=(0.51, 5000)); info, why = p.poly_check(m, "YES", 0.15, 0)
        self.assertEqual(why, "polyagree"); self.assertEqual(info["poly_mid"], 0.51)
        self.assertEqual(p.poly_check(m, "YES", 0.05, 0)[1], "")                           # small edge: just logged
        self.assertEqual(rig(poly=(0.60, 5000)).poly_check(m, "YES", 0.15, 0)[1], "")       # they disagree: the rule may be right
        self.assertEqual(rig(poly=(0.51, 50)).poly_check(m, "YES", 0.15, 0), ({}, ""))      # no money behind it

    def test_station_check(self):
        m = {"range": (70, 71, "2026-12-19")}; exp = {"date": "2026-12-19", "seen": 68}
        ok = rig(station={"high_f": 68, "day": "2026-12-19", "cli_high": None, "cli_date": None})
        self.assertEqual(ok.nws_check("NYC", m, exp, 0), "")                                # sources agree, bracket is two above
        near = rig(station={"high_f": 70, "day": "2026-12-19"})
        self.assertIn("disagree", near.nws_check("NYC", m, exp, 0))                         # station reads 70, model 68, bracket starts at 70
        over = rig(station={"high_f": 74, "day": "2026-12-19"})
        self.assertIn("above", over.nws_check("NYC", m, exp, 0))
        old = rig(station={"high_f": 70, "day": "2026-12-18"})
        self.assertEqual(old.nws_check("NYC", m, exp, 0), "")                               # yesterday's reading is ignored

    def test_status_carries_faa_and_macro(self):
        self.assertEqual(rig(faa=["ATL ground stop"]).feeds.faa_lines(), ["ATL ground stop"])


if __name__ == "__main__": unittest.main()
