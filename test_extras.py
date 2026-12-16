import unittest
import positioning, tuning, weather
from test_markets import NOW, RigBase, api, wm
from test_agents import team, CLOSES


def ens_reply(highs, n_hours=50, names=("gfs_seamless", "ecmwf_ifs025")):
    """A fake Open-Meteo ensemble reply: one hourly column per run, flat at that run's high."""
    h = {"time": [int(NOW + 3600 * k) for k in range(-10, n_hours - 10)]}
    for i, x in enumerate(highs): h[f"temperature_2m_member{i:02d}_{names[i % 2]}"] = [x] * n_hours
    return {"hourly": h, "hourly_units": {"temperature_2m": "°F"}}


def spread(centre, n=80, half=2.0):
    return [centre - half + 2 * half * i / (n - 1) for i in range(n)]


def mean_of(d): return sum(k * v for k, v in d.items())


class ParseAndFetchTests(unittest.TestCase):
    def test_runs_are_the_hourly_temperature_columns_and_broken_ones_are_dropped(self):
        r = ens_reply([40, 41, 42]); r["hourly"]["temperature_2m_member09"] = [1, 2]          # wrong length
        r["hourly"]["wind_speed_10m_member01"] = [5] * 50; r["hourly"]["temperature_2m_member10"] = [None] * 50
        times, runs = weather.parse_ensemble(r); self.assertEqual((len(times), len(runs)), (50, 3))
        self.assertEqual(weather.parse_ensemble([ens_reply([40])])[1][0][0], 40.0); self.assertEqual(weather.parse_ensemble({}), ([], []))

    def test_fetch_asks_for_the_right_place_and_unit_and_remembers_failures_without_raising(self):
        urls, state = [], {"fail": False, "runs": spread(41)}
        def get(url, body=None, headers=None):
            urls.append(url)
            if state["fail"]: raise OSError("blocked")
            return ens_reply(state["runs"])
        w = weather.CityTemp(get, lambda: NOW, "CHI")
        self.assertTrue(w.refresh_ens(NOW)); u = urls[0]
        self.assertIn("ensemble-api.open-meteo.com", u); self.assertIn("latitude=41.7868", u); self.assertIn("temperature_unit=fahrenheit", u); self.assertIn("gfs_seamless%2Cecmwf_ifs025", u)
        self.assertFalse(w.refresh_ens(NOW + 60)); self.assertEqual(len(urls), 1)                      # fresh: not asked again
        state["fail"] = True; self.assertFalse(w.refresh_ens(NOW + 1900)); self.assertIn("blocked", w.ens_error)
        self.assertFalse(w.refresh_ens(NOW + 2000)); self.assertEqual(len(urls), 2)                    # waits before retrying
        state["fail"], state["runs"] = False, spread(41, n=5)
        self.assertFalse(w.refresh_ens(NOW + 2600)); self.assertIn("only 5 runs", w.ens_error)       # too few runs to trust
        self.assertTrue(w.ens)                                                                          # the older good runs are kept until they go stale


class BlendTests(unittest.TestCase):
    def city(self, runs, at=NOW):
        w = weather.CityTemp(api({10: 40, 11: 41, 12: 41}, [(8, 36), (9, 38)]), lambda: NOW, "NYC")
        if runs is not None: w.ens, w.ens_at = (ens_reply(runs)["hourly"]["time"], weather.parse_ensemble(ens_reply(runs))[1]), at
        return w

    def test_without_the_runs_nothing_changes_and_weight_zero_ignores_them(self):
        base = self.city(None).expected(NOW); self.assertIsNone(base["ens"])
        same = self.city(spread(41)).expected(NOW, 1.0, 0)
        self.assertEqual(base["dist"], same["dist"]); self.assertIsNone(same["ens"])

    def test_the_runs_pull_the_chances_toward_their_own_curve_and_report_their_range(self):
        base, e = self.city(None).expected(NOW), self.city(spread(41, half=1.0)).expected(NOW)
        self.assertAlmostEqual(sum(e["dist"].values()), 1.0); self.assertEqual(e["ens"]["n"], 80); self.assertLess(e["ens"]["lo"], e["ens"]["hi"])
        self.assertNotEqual(base["dist"], e["dist"])
        # tight runs make the blend more sure of the middle than the Weather Service curve alone
        self.assertGreater(e["dist"][41], base["dist"][41]); self.assertEqual(min(e["dist"]), 38)           # still never below the 38°F already recorded

    def test_a_biased_model_grid_is_mostly_corrected_toward_the_station_forecast(self):
        e = self.city(spread(45)).expected(NOW, 1.0, 1.0)                                                    # models run 4°F warm: pure ensemble curve
        raw = weather.mixture([h for h in spread(45)], 0.9, 38)
        self.assertLess(mean_of(e["dist"]), mean_of(raw) - 2.0); self.assertAlmostEqual(e["ens"]["mean"], 45 + 0.7 * (41 - 45), places=6)

    def test_nonsense_stale_or_thin_ensembles_are_ignored(self):
        base = self.city(None).expected(NOW)["dist"]
        for runs, at in ((spread(60), NOW), (spread(41), NOW - 5 * 3600), (spread(41, n=10), NOW)):
            e = self.city(runs, at).expected(NOW); self.assertIsNone(e["ens"]); self.assertEqual(e["dist"], base)

    def test_a_sigma_scale_widens_the_runs_curve_too(self):
        tight = self.city(spread(41, half=0.5)).expected(NOW, 0.7, 1.0)["dist"]; wide = self.city(spread(41, half=0.5)).expected(NOW, 2.5, 1.0)["dist"]
        self.assertGreater(tight[41], wide[41])


class PredictWiringTests(RigBase, unittest.TestCase):
    def setUp(self):
        super().setUp(); self.ens_urls, self.fail = [], False
        base = self.p.get_json
        def get(url, body=None, headers=None):
            if "ensemble-api" in url:
                self.ens_urls.append(url)
                if self.fail: raise OSError("no route")
                return ens_reply(spread(41, half=1.0))
            return base(url, body, headers)
        self.p.get_json = get
        for c in (self.p.wx, *self.p.wxs.values()): c.get_json = get
        self.rows["KXHIGHNY"] = [wm("41° to 42°", "KXHIGHNY-26DEC14-B41", NOW + 40000, .16, .20)]

    def test_one_tick_loads_every_city_once_and_the_bets_say_when_the_runs_were_used(self):
        self.assertEqual(self.p.ens_tick(NOW), 8); self.assertEqual(self.p.ens_tick(NOW + 30), 0); self.assertEqual(len(self.ens_urls), 8)
        self.p.book.put("params", {"weather": {"blend": 0}})       # both sources must still agree; the market blend is tested on its own
        self.p.quick_tick(); s = self.p.snapshot()
        self.assertTrue(s["open"]); self.assertIn("forecast-model runs", s["open"][0]["why"])
        w = s["weather"]; self.assertEqual(w["ens_live"], 1); self.assertIn("model runs", w["now"]); self.assertIn("ens_weight", {x["name"] for x in w["params"]})

    def test_when_the_runs_cannot_be_had_the_rule_waits_instead_of_betting_on_one_source(self):
        self.fail = True; self.assertEqual(self.p.ens_tick(NOW), 0); self.p.quick_tick(); s = self.p.snapshot()
        self.assertFalse(s["open"]); self.assertEqual(s["weather"]["ens_live"], 0); self.assertIn("no route", s["weather"]["ens_error"])
        self.p.book.put("params", {"weather": {"agree": 0}}); self.p.quick_tick()                          # with the check turned off it may bet on one
        self.assertNotIn("forecast-model", (self.p.snapshot()["open"] or [{"why": ""}])[0]["why"])

    def test_the_weight_is_a_tunable_setting_inside_its_limits(self):
        self.assertEqual(tuning.merged("weather", {"ens_weight": 0.0})["ens_weight"], 0.0)
        self.assertEqual(tuning.merged("weather", {"ens_weight": 3})["ens_weight"], 0.5); self.assertEqual(tuning.valid_changes("weather", {"ens_weight": 1.5}), {})


def hl(btc=("BTC", 0.0000125, 1000.0, 90000.0, 88000.0)):
    names = [btc, ("ETH", -0.00002, 20000.0, 3000.0, 3100.0), ("DOGE", 0.0001, 5.0, 0.1, 0.1)]
    return [{"universe": [{"name": n} for n, *_ in names]}, [{"funding": str(f), "openInterest": str(o), "markPx": str(m), "prevDayPx": str(p)} for _, f, o, m, p in names]]


class PositioningTests(unittest.TestCase):
    def setUp(self):
        self.t, self.reply, self.calls = [NOW], hl(), []
        def get(url, body=None, headers=None):
            self.calls.append((url, body))
            if isinstance(self.reply, Exception): raise self.reply
            return self.reply
        self.pos = positioning.Positioning(get, lambda: self.t[0])

    def test_reads_only_bitcoin_and_ether_and_turns_funding_into_a_yearly_figure(self):
        self.assertTrue(self.pos.refresh(NOW)); self.assertEqual(self.calls[0][1], {"type": "metaAndAssetCtxs"})
        v = self.pos.view(); self.assertTrue(v["ok"]); self.assertEqual(set(v["rows"]), {"BTC/USD", "ETH/USD"})
        b = v["rows"]["BTC/USD"]; self.assertAlmostEqual(b["funding_year"], 0.0000125 * 8760 * 100, places=6); self.assertEqual(b["read"], "normal")
        self.assertAlmostEqual(b["oi_usd"], 90_000_000); self.assertAlmostEqual(b["day"], 90000 / 88000 - 1)
        self.assertIn("short-heavy", v["rows"]["ETH/USD"]["read"]); self.assertIsNone(b["oi_1h"])

    def test_waits_between_fetches_and_keeps_the_last_numbers_when_a_fetch_fails(self):
        self.pos.refresh(NOW); self.assertFalse(self.pos.refresh(NOW + 30)); self.assertEqual(len(self.calls), 1)
        self.reply = OSError("blocked"); self.t[0] = NOW + 200; self.assertFalse(self.pos.refresh(NOW + 200))
        v = self.pos.view(); self.assertTrue(v["ok"]); self.assertIn("blocked", v["error"])
        self.t[0] = NOW + 5000; self.assertFalse(self.pos.view()["ok"]); self.assertEqual(self.pos.line("BTC/USD"), "")                  # too old to hand to the team
        self.reply = [{"universe": []}, []]; self.assertFalse(self.pos.refresh(NOW + 5200)); self.assertIn("no Bitcoin", self.pos.view()["error"])

    def test_open_interest_change_appears_once_there_is_history(self):
        for i in range(0, 80):
            self.t[0] = NOW + 60 * i; self.reply = hl(("BTC", 0.0000125, 1000.0 * (1 + i / 400), 90000.0, 88000.0)); self.pos.refresh(self.t[0] + 0); self.pos.try_at = 0
        now = self.t[0]; b = self.pos.view()["rows"]["BTC/USD"]
        self.assertIsNotNone(b["oi_1h"]); self.assertGreater(b["oi_1h"], 0); self.assertIsNone(b["oi_24h"])                       # an hour of history, not a day

    def test_the_team_line_is_plain_and_says_it_is_context_only(self):
        self.pos.refresh(NOW); line = self.pos.line("BTC/USD")
        self.assertIn("context only", line); self.assertIn("BTC", line); self.assertIn("$90 million", line); self.assertEqual(self.pos.line("SOL/USD"), "")
        self.reply = hl(("BTC", 0.0001, 1000.0, 90000.0, 88000.0)); self.pos.try_at = 0; self.pos.refresh(NOW + 10); self.assertIn("long-heavy", self.pos.line("BTC/USD"))

    def test_the_lead_sees_the_line_and_a_broken_source_never_stops_a_decision(self):
        t, log = team(); t.extra = lambda s: f"Positioning for {s}: funding high."
        t.decide(CLOSES, 0, NOW, "BTC/USD"); lead = [x for x in log if "Desk Lead" in x[1]][0]; self.assertIn("Positioning for BTC/USD: funding high.", lead[2])
        t2, log2 = team(); t2.extra = lambda s: 1 / 0
        self.assertEqual(t2.decide(CLOSES, 0, NOW, "BTC/USD")["action"], "BUY")
        t3, log3 = team(); t3.decide(CLOSES, 0, NOW, "BTC/USD"); self.assertNotIn("Positioning", [x for x in log3 if "Desk Lead" in x[1]][0][2])       # nothing set: the prompt is unchanged


if __name__ == "__main__":
    unittest.main()
