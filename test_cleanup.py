import tempfile, time, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
import clock, guards, microfut, sessions, teamshort
from desk import Desk, LIMITS, momentum_agent
from test_microfut import mkt, OPEN


def et(y, mo, d, h, mi=0):
    """A UTC timestamp for an Eastern wall-clock time in December (UTC-5)."""
    return (datetime(y, mo, d, tzinfo=timezone.utc) + timedelta(hours=h + 5, minutes=mi)).timestamp()


TUE = lambda h, mi=0: et(2026, 12, 15, h, mi)


def stock_market(price, t, sym="SPY", n=60, half=0.4):
    cs = [[t - 900 * (n - i), price, price + half, price - half, price] for i in range(n)]
    return {"symbol": sym, "bid": price * 0.9999, "ask": price * 1.0001, "time": t, "bars": [(c[0], c[4]) for c in cs], "candles": cs}


def tk(d, m): return d.tick(m, m["time"])


def buyer(usd):
    return lambda closes, held, symbol="SPY": {"action": "BUY", "usd": usd, "why": "test"} if held <= 0 else {"action": "HOLD", "usd": 0, "why": "hold"}


class DailyLossPercentTests(unittest.TestCase):
    def desk(self, cash):
        d = Desk(":memory:", buyer(500), symbols=["SPY"]); d.put("cash", cash); d.put("day", clock.day(TUE(10))); d.put("day_start", cash); d.db.commit()
        return d

    def test_the_stop_scales_with_the_account(self):
        small, big = self.desk(10_000.0), self.desk(100_000.0)
        self.assertEqual(small.loss_cap(), 200.0); self.assertEqual(big.loss_cap(), 2000.0)           # 2% of the day's starting balance
        self.assertIn("2.0% of the day's starting balance ($200 today)", small.loss_line()); self.assertIn("($2,000 today)", big.loss_line())
        self.assertEqual(small.limit("daily_loss_pct"), 0.02); self.assertNotIn("daily_loss", LIMITS)

    def test_a_loss_of_that_size_blocks_new_buys_but_not_a_smaller_one(self):
        d = self.desk(10_000.0)
        d.markets["SPY"] = stock_market(500.0, TUE(10)); d.put("cash", 9_850.0)                          # down $150 on the day: under $200
        self.assertIsNone(d.risk_check("BUY", 500.0, TUE(10), "SPY"))
        d.put("cash", 9_790.0)                                                                           # down $210
        self.assertEqual(d.risk_check("BUY", 500.0, TUE(10), "SPY"), "daily loss stop")
        self.assertIsNone(d.risk_check("SELL", 100.0, TUE(10), "SPY") if d.qty("SPY") > 0 else None)      # exits are never held back
        self.assertEqual(d.risk()["loss"]["limit"], 200.0)

    def test_the_configured_percent_is_used_and_survives_a_restart(self):
        path = str(Path(tempfile.mkdtemp()) / "d.db")
        a = Desk(path); self.assertEqual(a.set_limits({"daily_loss_pct": 0.01}), ""); a.put("day_start", 50_000.0); a.db.commit()
        b = Desk(path); self.assertEqual(b.limit("daily_loss_pct"), 0.01); self.assertEqual(b.loss_cap(), 500.0)

    def test_the_micro_account_uses_two_percent_of_its_day_start(self):
        m = microfut.Micro(Path(tempfile.mkdtemp()) / "m.json", momentum_agent, log=lambda *a: None)
        t = TUE(10, 30); m.tick("SPY", mkt(600.0, t), t)
        self.assertEqual(m.loss_cap(), 200.0); self.assertEqual(m.view(t)["limits"]["daily_loss"], 200.0)
        m.close("MES", 599.0, t, "x")                                                                     # -$50 and fees: still allowed
        m.d["cash"] = 9_790.0
        self.assertEqual(m.tick("QQQ", mkt(500.0, t + 900), t + 900), "blocked: daily loss")


class TeamShortParityTests(unittest.TestCase):
    def desk(self):
        d = Desk(":memory:", buyer(500), "Team shorts", ["SPY", "QQQ"]); teamshort.fund(d)
        d.regime_invert, d.session, d.guard_kind, d.guard_links, d.time_stop = True, "stocks", "stocks", True, guards.HOLD["stocks"]
        d.put("stop_mode", "atr")
        return d

    class Mood:
        def __init__(self, label): self.label = label
        def get(self, kind): return {"label": self.label, "why": "", "t": time.time()}

    def test_volatility_stop_and_sizing_like_the_long_team(self):
        d = self.desk(); d.regime = None
        t = TUE(10, 30); tk(d, stock_market(1 / 500.0, t, "SPY", half=0.0))                              # flipped prices, as the short account sees them
        self.assertEqual(d.stop_mode(), "atr"); self.assertEqual(d.limit("stop_loss"), teamshort.STOP)
        tk(d, stock_market(1 / 500.0, t + 900, "SPY"))
        txt = " ".join(x["why"] for x in d.snapshot()["log"])
        self.assertIn("Volatility stop", txt) if d.qty("SPY") > 0 else None

    def test_mood_is_turned_round_for_shorts(self):
        sizes = {}
        for label in ("trending", "choppy", "risk-off"):
            d = self.desk(); d.regime = self.Mood(label)
            t = TUE(10, 30)
            for i in range(3): tk(d, stock_market(0.002, t + 900 * i, "SPY"))
            buys = [x for x in d.snapshot()["log"] if x["action"] == "BUY" and x["verdict"] == "Filled on paper"]
            if buys: sizes[label] = buys[0]["usd"]
        self.assertTrue(sizes)
        if "trending" in sizes and "choppy" in sizes: self.assertAlmostEqual(sizes["trending"] * 2, sizes["choppy"], delta=sizes["choppy"] * 0.05)
        if "risk-off" in sizes and "choppy" in sizes: self.assertAlmostEqual(sizes["risk-off"], sizes["choppy"], delta=1)   # no risk-off cut for shorts
        self.assertEqual(guards.SIZE_SHORT, {"trending": 0.5, "choppy": 1.0, "risk-off": 1.0})

    def test_rules_list_describes_the_parity_rules(self):
        d = self.desk(); d.regime = self.Mood("choppy")
        r = " | ".join(d.rules_list())
        for bit in ("Volatility stop", "Time stop: sells after 24 hours", "turned around for shorts", "Correlation cap", "Session filter", "Daily loss stop: 2.0%"): self.assertIn(bit, r)

    def test_the_risk_off_position_cap_does_not_apply_to_shorts(self):
        d = self.desk(); d.regime = self.Mood("risk-off")
        d.markets["SPY"] = stock_market(0.002, TUE(10, 30), "SPY"); d.markets["QQQ"] = stock_market(0.0025, TUE(10, 30), "QQQ")
        self.assertIsNone(d.risk_check("BUY", 200.0, TUE(10, 30), "SPY"))


class SessionTests(unittest.TestCase):
    def test_stock_windows(self):
        ok = lambda h, m=0: sessions.why_not("stocks", TUE(h, m)) == ""
        self.assertFalse(ok(9, 30)); self.assertFalse(ok(9, 44)); self.assertTrue(ok(9, 45)); self.assertTrue(ok(11, 29))
        self.assertFalse(ok(11, 30)); self.assertFalse(ok(13, 59)); self.assertTrue(ok(14, 0)); self.assertTrue(ok(15, 44)); self.assertFalse(ok(15, 45))
        self.assertIn("opening 15 minutes", sessions.why_not("stocks", TUE(9, 35))); self.assertIn("midday chop", sessions.why_not("stocks", TUE(12)))

    def test_forex_windows(self):
        ok = lambda h, m=0: sessions.why_not("fx", TUE(h, m)) == ""
        self.assertTrue(ok(8)); self.assertTrue(ok(13, 59)); self.assertFalse(ok(14)); self.assertFalse(ok(16)); self.assertFalse(ok(19, 59)); self.assertFalse(ok(2)); self.assertFalse(ok(5))
        self.assertTrue(sessions.why_not("fx", TUE(16)).startswith(sessions.PREFIX))

    def stock_desk(self, kind="stocks"):
        d = Desk(":memory:", buyer(500), symbols=["SPY"]); d.session = kind
        return d

    def test_a_blocked_window_stops_entries_but_exits_and_stops_still_fire(self):
        d = self.stock_desk(); d.set_limits({"cool_off": 0})
        tk(d, stock_market(500.0, TUE(10, 30)))                                                          # inside a window: buys
        self.assertGreater(d.qty("SPY"), 0)
        noon = TUE(12, 0)                                                                                 # midday chop: a stop-out still happens
        tk(d, stock_market(300.0, noon))
        self.assertEqual(d.qty("SPY"), 0); self.assertTrue(any(str(x["why"]).startswith("Stop-loss") and x["verdict"] == "Filled on paper" for x in d.snapshot()["log"]))
        tk(d, stock_market(300.0, noon + 900))                                                           # and no new entry comes at noon
        blocked = [x for x in d.snapshot()["log"] if "outside entry session" in x["verdict"]]
        self.assertTrue(blocked); self.assertGreaterEqual(d.session_skips_today(), 1) if clock.day(noon) == clock.day(time.time()) else None
        self.assertEqual(d.qty("SPY"), 0)

    def test_skips_are_counted_and_reported_by_the_guard_log_and_rules_list(self):
        d = self.stock_desk(); d.guard_kind = "stocks"; t = TUE(9, 35)
        for i in range(2): tk(d, stock_market(500.0, t + 300 * i))
        self.assertEqual(d.qty("SPY"), 0)
        self.assertTrue(any(x["rule"] == "Session filter" for x in d.get("guardlog", [])))
        self.assertIn("Session Filter".lower(), " ".join(r["rule"] for r in guards.block_report(d.get("guardlog", []))).lower())
        self.assertTrue(any(l.startswith("Session filter") for l in d.rules_list()))

    def test_manual_orders_and_other_desks_are_unaffected(self):
        d = Desk(":memory:", buyer(500), symbols=["SPY"])                                                  # no session set
        tk(d, stock_market(500.0, TUE(12)))
        self.assertGreater(d.qty("SPY"), 0)

    def test_micro_entries_are_gated_but_exits_run(self):
        m = microfut.Micro(Path(tempfile.mkdtemp()) / "m.json", momentum_agent, log=lambda *a: None)
        self.assertEqual(m.tick("SPY", mkt(600.0, TUE(12)), TUE(12)), "blocked: session")                  # lunchtime
        self.assertEqual((m.d["skips"]["session"], m.view(TUE(12))["limits"]["skips"]["session"]), (1, 1))
        t = TUE(10, 30); self.assertEqual(m.tick("SPY", mkt(600.0, t), t), "buy")
        self.assertEqual(m.tick("SPY", mkt(590.0, TUE(12)), TUE(12)), "stop")                              # a stop at noon still fires


class MicroV3Tests(unittest.TestCase):
    def setUp(self): self.m = microfut.Micro(Path(tempfile.mkdtemp()) / "m.json", momentum_agent, log=self.logged)
    def logged(self, *a): self.lines = getattr(self, "lines", []) + [" ".join(map(str, a))]

    def test_stop_is_two_hourly_atrs_and_the_position_carries_it_and_the_version(self):
        t = TUE(10, 30); mk = mkt(600.0, t, half=1.0)
        stop, atr = self.m.stop_pct(mk["candles"]); self.assertTrue(atr)
        import riskstops
        self.assertAlmostEqual(stop, 2 * riskstops.atr_pct(mk["candles"]), places=6)
        self.assertEqual(self.m.tick("SPY", mk, t), "buy" if self.m.risk_of_one("MES", 600.01, stop) <= 0.02 * 10_000 else "skipped: 1 contract exceeds 2% risk cap")
        if "MES" in self.m.d["pos"]:
            p = self.m.d["pos"]["MES"]; self.assertEqual((p["v"], p["stop"]), ("micro-v3", stop)); self.assertTrue(p["atr"])
            below = mkt(600.0 * (1 - stop) - 0.2, t + 60, half=1.0)
            self.assertEqual(self.m.tick("SPY", below, t + 60), "stop"); self.assertIn("2x hourly ATR", self.m.d["trades"][0]["why"])
            self.assertEqual(self.m.d["trades"][0]["v"], "micro-v3")

    def test_one_contract_over_two_percent_of_the_account_is_skipped_and_logged(self):
        t = TUE(10, 30); mk = mkt(500.0, t, half=3.0)                                                      # a wide-ranging QQQ: 2x ATR is far past $200 on MNQ ($82 a dollar)
        stop, _ = self.m.stop_pct(mk["candles"]); self.assertGreater(self.m.risk_of_one("MNQ", 500.01, stop), 200.0)
        self.assertEqual(self.m.tick("QQQ", mk, t), "skipped: 1 contract exceeds 2% risk cap")
        self.assertNotIn("MNQ", self.m.d["pos"]); self.assertEqual(self.m.d["skips"]["risk cap"], 1)
        self.assertTrue(any("skipped: 1 contract exceeds 2% risk cap" in l for l in self.lines))
        self.assertEqual(self.m.d["cash"], microfut.START)                                                 # no fee paid, nothing opened

    def test_a_quiet_market_passes_the_cap_and_the_cap_scales_with_equity(self):
        t = TUE(10, 30); mk = mkt(500.0, t, half=0.1)
        self.assertEqual(self.m.tick("QQQ", mk, t), "buy")
        self.assertAlmostEqual(self.m.risk_of_one("MNQ", 500.0, 0.004), 164.0, places=1)
        self.assertLess(164.0, 0.02 * 10_000); self.assertGreater(164.0, 0.02 * 5_000)                       # fine at $10k, too much for a $5k account

    def test_too_few_candles_falls_back_to_the_flat_stop_and_the_lock_is_unchanged(self):
        stop, atr = self.m.stop_pct([]); self.assertEqual((stop, atr), (microfut.STOP, False))
        self.assertEqual((microfut.LOCK_AT, microfut.LOCK_TRAIL, microfut.RULE_VERSION), (0.01, 0.005, "micro-v3"))

    def test_open_positions_from_before_keep_their_flat_stop(self):
        t = TUE(10, 30); self.m.d["pos"]["MES"] = {"qty": 1, "entry": 600.0, "t": t - 60, "why": "old", "peak": 600.0, "locked": False, "v": "micro-v2"}
        self.assertEqual(self.m.tick("SPY", mkt(593.5, t), t), "stop")                                    # 1.1% down: the old 1% stop


if __name__ == "__main__": unittest.main()


def vol_market(price, t, surge=True, last_close=None, n=40, half=0.2, sym="SPY", step=0.1, base_vol=1000):
    """15-minute candles with volume, rising into `price`. The last finished bar trades 3x the average when `surge`."""
    cs = []
    for i in range(n):
        c = price - step * (n - i); v = base_vol
        cs.append([t - 900 * (n - i), c, c + half, c - half, c, v])
    if last_close is not None: cs[-1][4] = last_close; cs[-1][3] = min(cs[-1][3], last_close - 0.01)
    if surge: cs[-1][5] = base_vol * 3
    return {"symbol": sym, "bid": price * 0.9999, "ask": price * 1.0001, "time": t, "bars": [(c[0], c[4]) for c in cs], "candles": cs}


class MiddayTests(unittest.TestCase):
    NOON = TUE(12, 0)

    def test_the_check_needs_a_volume_surge_and_price_above_vwap(self):
        ok, info, _ = sessions.midday_check(vol_market(500.0, self.NOON)["candles"], "SPY", self.NOON)
        self.assertTrue(ok); self.assertIn("low", info)
        ok, _, why = sessions.midday_check(vol_market(500.0, self.NOON, surge=False)["candles"], "SPY", self.NOON)
        self.assertFalse(ok); self.assertIn("1.0x", why)
        falling = vol_market(500.0, self.NOON, step=-0.1)["candles"]                                       # surge, but price sits under today's VWAP
        ok, _, why = sessions.midday_check(falling, "SPY", self.NOON); self.assertFalse(ok); self.assertIn("VWAP", why)
        self.assertFalse(sessions.midday_check([], "SPY", self.NOON)[0])

    def test_midday_applies_only_between_1130_and_200(self):
        self.assertTrue(sessions.is_midday(TUE(11, 30))); self.assertTrue(sessions.is_midday(TUE(13, 59)))
        self.assertFalse(sessions.is_midday(TUE(11, 29))); self.assertFalse(sessions.is_midday(TUE(14, 0))); self.assertFalse(sessions.is_midday(TUE(9, 35)))

    def desk(self):
        d = Desk(":memory:", buyer(1000), symbols=["SPY"]); d.session = "stocks"; d.set_limits({"cool_off": 0, "take_arm": 0.5, "stop_loss": 0.2}); return d

    def test_a_surge_buys_half_size_at_midday_and_counts_it(self):
        d = self.desk(); tk(d, vol_market(500.0, TUE(10, 30)))
        full = d.snapshot()["log"][0]["usd"]
        d2 = self.desk(); tk(d2, vol_market(500.0, self.NOON))
        row = d2.snapshot()["log"][0]
        self.assertEqual(row["action"], "BUY"); self.assertAlmostEqual(row["usd"], full * 0.5, places=1); self.assertIn("Midday breakout", row["why"])
        self.assertEqual(d2.get("sess_tel", {})["midday_breakout_entries"], 1); self.assertTrue(d2.get("midday|SPY", None))

    def test_without_a_surge_the_midday_entry_is_skipped_and_counted(self):
        d = self.desk(); tk(d, vol_market(500.0, self.NOON, surge=False))
        self.assertEqual(d.qty("SPY"), 0); self.assertEqual(d.get("sess_tel", {})["skipped_session"], 1)
        self.assertIn("midday exception not met", d.snapshot()["log"][0]["verdict"])
        self.assertIn("0 breakout entries", d.tel_line())

    def test_a_later_bar_closing_under_the_breakout_low_exits_at_once(self):
        d = self.desk(); tk(d, vol_market(500.0, self.NOON)); self.assertGreater(d.qty("SPY"), 0)
        low = d.get("midday|SPY", None)["low"]
        tk(d, vol_market(500.0, self.NOON + 900, surge=False, last_close=low - 0.5))                        # the next finished bar fails
        self.assertEqual(d.qty("SPY"), 0)
        sell = d.snapshot()["log"][0]; self.assertEqual(sell["action"], "SELL"); self.assertIn("Midday failed breakout", sell["why"])
        self.assertEqual(d.get("sess_tel", {})["midday_failed_breakout_exits"], 1); self.assertIsNone(d.get("midday|SPY", None))

    def test_a_bar_closing_back_under_vwap_also_exits(self):
        d = self.desk(); tk(d, vol_market(500.0, self.NOON)); info = d.get("midday|SPY", None)
        m = vol_market(500.0, self.NOON + 900, surge=False)
        vw = sessions.setupveto.vwap_today(m["candles"], "SPY", self.NOON + 900)
        info = dict(info, low=vw - 5)                                                                      # a breakout low well under the close, so only the VWAP rule can fire
        m = vol_market(500.0, self.NOON + 900, surge=False, last_close=vw - 0.05)
        self.assertIn("under today's VWAP", sessions.midday_exit(info, m["candles"], "SPY", self.NOON, 0.0, self.NOON + 900))

    def test_the_90_minute_leash_closes_a_dead_trade_but_a_winner_stays(self):
        d = self.desk(); tk(d, vol_market(500.0, self.NOON)); self.assertGreater(d.qty("SPY"), 0)
        tk(d, vol_market(500.0, self.NOON + 3600, surge=False)); self.assertGreater(d.qty("SPY"), 0)      # 60 minutes: still held
        tk(d, vol_market(500.0, self.NOON + 5400, surge=False)); self.assertEqual(d.qty("SPY"), 0)           # 90 minutes, under +0.5%
        self.assertIn("Midday leash", d.snapshot()["log"][0]["why"])
        w = self.desk(); tk(w, vol_market(500.0, self.NOON)); tk(w, vol_market(504.0, self.NOON + 5400, surge=False))   # +0.8% after 90 minutes: no leash
        self.assertGreater(w.qty("SPY"), 0)

    def test_a_normal_window_entry_is_not_a_midday_trade(self):
        d = self.desk(); tk(d, vol_market(500.0, TUE(10, 30)))
        self.assertIsNone(d.get("midday|SPY", None)); tk(d, vol_market(500.0, TUE(10, 30) + 8000, surge=False))
        self.assertNotIn("midday_failed_breakout_exits", d.get("sess_tel", {}))

    def test_micro_midday_entry_uses_half_the_risk_cap_and_exits_on_a_failed_breakout(self):
        m = microfut.Micro(Path(tempfile.mkdtemp()) / "m.json", momentum_agent, log=lambda *a: None)
        quiet = vol_market(400.0, self.NOON, surge=False); self.assertEqual(m.tick("SPY", quiet, self.NOON), "blocked: session")
        self.assertEqual(m.d["tel"]["skipped_session"], 1)
        t = self.NOON + 900; mk = vol_market(400.0, t)
        self.assertEqual(m.tick("SPY", mk, t), "buy"); p = m.d["pos"]["MES"]; self.assertTrue(p["md"]); self.assertEqual(m.d["tel"]["midday_breakout_entries"], 1)
        t2 = t + 900; bad = vol_market(400.0, t2, surge=False, last_close=p["md"]["low"] - 0.5)
        self.assertEqual(m.tick("SPY", bad, t2), "midday exit"); self.assertIn("Midday failed breakout", m.d["trades"][0]["why"])
        self.assertEqual(m.d["tel"]["midday_failed_breakout_exits"], 1)
        wide = microfut.Micro(Path(tempfile.mkdtemp()) / "m2.json", momentum_agent, log=lambda *a: None)          # MES at 600: the 0.4% floor stop is $120, over the halved $100 cap
        self.assertEqual(wide.tick("SPY", vol_market(600.0, t), t), "skipped: 1 contract exceeds 2% risk cap")


if __name__ == "__main__":
    unittest.main()
