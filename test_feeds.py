import json, unittest
from datetime import datetime, timezone
import feeds

NOW = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc).timestamp()      # Tue 9:00 am Eastern


def F(routes=None, env=None, text=None):
    routes = routes or {}
    def gj(url, body=None, headers=None):
        for k, v in routes.items():
            if k in url or (body and k == json.dumps(body)):
                if isinstance(v, Exception): raise v
                return v
        raise OSError("no route " + url)
    def gt(url, headers=None):
        for k, v in (text or {}).items():
            if k in url:
                if isinstance(v, Exception): raise v
                return v
        raise OSError("no route " + url)
    return feeds.Feeds(gj, gt, env or {}, now=lambda: NOW, log=lambda *a: None)


class HealthTests(unittest.TestCase):
    def test_states_waiting_live_stale_error_and_missing_key(self):
        f = F({"get_volatility_index_data": {"result": {"data": [[NOW * 1000, 1, 1, 1, 45.0]]}}, "get_book_summary": OSError("down")})
        self.assertEqual(f.state("dvol"), "waiting"); self.assertEqual(f.state("fred"), "missing key")
        self.assertTrue(f.refresh("dvol", NOW)); self.assertEqual(f.state("dvol", NOW), "live")
        self.assertEqual(f.state("dvol", NOW + 3000), "stale")                        # older than twice its refresh time
        f.fetchers["dvol"] = lambda now: (_ for _ in ()).throw(OSError("boom"))
        f.refresh("dvol", NOW + 4000); self.assertEqual(f.state("dvol", NOW + 4000), "stale")     # failed but still has the last good data
        self.assertIsNotNone(f.get("dvol"))
        self.assertFalse(F().refresh("vix", NOW)); g = F(); g.refresh("vix", NOW); self.assertEqual(g.state("vix", NOW), "error")
        row = next(r for r in g.health(NOW) if r["key"] == "vix"); self.assertIn("OSError", row["note"])
        self.assertIn("FRED_API_KEY", next(r for r in g.health(NOW) if r["key"] == "fred")["note"])

    def test_refresh_never_raises_and_poll_only_runs_due_feeds(self):
        f = F(); f.poll(NOW)
        self.assertEqual(set(f.try_at), {k for k, _, _, n in feeds.FEEDS if not n and k not in feeds.FAST})        # keyed feeds are not even tried without a key
        self.assertEqual(f.due(NOW + 10), [])                                           # just tried
        self.assertIn("vix", f.due(NOW + 130))                                          # errors retry within two minutes, not after the full interval


class MacroTests(unittest.TestCase):
    CAL = {"economicCalendar": [{"event": "CPI YoY", "country": "US", "impact": "high", "time": "2026-12-15 14:30:00"},
                                {"event": "Fed Chair Speech", "country": "US", "impact": "high", "time": "2026-12-15 15:00:00"},
                                {"event": "Retail Sales", "country": "US", "impact": "medium", "time": "2026-12-15 13:30:00"},
                                {"event": "ECB Interest Rate Decision", "country": "EU", "impact": "high", "time": "2026-12-17 13:15:00"}]}

    def test_finnhub_calendar_keeps_high_impact_macro_releases_only(self):
        ev = feeds.parse_finnhub_calendar(self.CAL)
        self.assertEqual([(e["name"], e["ccy"]) for e in ev], [("CPI YoY", "US"), ("ECB Interest Rate Decision", "EU")])

    def test_fred_release_dates_use_the_usual_release_times_eastern_and_dst(self):
        ev = feeds.parse_fred_dates({"release_dates": [{"release_id": 10, "date": "2026-12-10"}, {"release_id": 10, "date": "2027-07-14"}]}, 10)
        self.assertEqual(datetime.fromtimestamp(ev[0]["t"], timezone.utc).strftime("%H:%M"), "13:30")      # 8:30 EST
        self.assertEqual(datetime.fromtimestamp(ev[1]["t"], timezone.utc).strftime("%H:%M"), "12:30")      # 8:30 EDT
        fomc = feeds.parse_fred_dates({"release_dates": [{"date": "2026-12-16"}]}, 101)
        self.assertEqual(datetime.fromtimestamp(fomc[0]["t"], timezone.utc).strftime("%H:%M"), "19:00")    # 2:00 pm EST

    def test_the_blackout_window_and_next_event_for_stocks_and_forex(self):
        f = F({"economic": self.CAL}, {"FINNHUB_API_KEY": "k"}); self.assertTrue(f.refresh("macro", NOW))
        self.assertEqual(f.macro_next("stocks", NOW)["name"], "CPI YoY")            # 9:30 ET in this example, thirty minutes away
        self.assertIsNone(f.macro_block("stocks", 15, NOW))                           # not yet inside +-15 minutes
        self.assertEqual(f.macro_block("stocks", 15, NOW + 20 * 60)["name"], "CPI YoY")
        self.assertEqual(f.macro_block("fx", 15, NOW + 31 * 60 + 14 * 60)["name"], "CPI YoY")   # 14 minutes after
        self.assertIsNone(f.macro_block("stocks", 0, NOW + 25 * 60))                  # 0 turns it off
        self.assertIsNone(f.macro_block("stocks", 15, datetime(2026, 12, 17, 13, 15, tzinfo=timezone.utc).timestamp()))   # the ECB only matters to currencies
        self.assertEqual(f.macro_block("fx", 15, datetime(2026, 12, 17, 13, 15, tzinfo=timezone.utc).timestamp())["ccy"], "EU")

    def test_a_calendar_the_plan_refuses_falls_back_to_fred_dates(self):
        f = F({"calendar/economic": OSError("403"), "release/dates": {"release_dates": [{"date": "2026-12-16"}]}}, {"FINNHUB_API_KEY": "k", "FRED_API_KEY": "f"})
        self.assertTrue(f.refresh("macro", NOW)); self.assertGreaterEqual(len(f.get("macro")), 1); self.assertIn("FRED", f.note["macro"])

    def test_fred_series_and_the_economy_anchor_text(self):
        def obs(vals): return {"observations": [{"date": f"2026-{12 - i:02d}-01", "value": str(v)} for i, v in enumerate(vals)]}
        cpi = [320.0] + [310.0] * 11 + [300.0, 299.0]
        f = F({"CPIAUCSL": obs(cpi), "CPILFESL": obs(cpi), "FEDFUNDS": obs([4.33, 4.33]), "PAYEMS": obs([159_000, 158_850]),
               "nowcast_month": [{"chart": {"caption": "December 2026"}, "dataset": [{"seriesname": "CPI Inflation", "data": [{"value": "2.9"}, {"value": "3.1"}]}, {"seriesname": "Core CPI Inflation", "data": [{"value": "3.0"}]}]}],
               "economic": self.CAL}, {"FRED_API_KEY": "f", "FINNHUB_API_KEY": "k"})
        for k in ("fred", "nowcast", "macro"): self.assertTrue(f.refresh(k, NOW), k)
        text = f.economy_anchors(NOW)
        self.assertIn("CPI +6.67% year on year", text); self.assertIn("payrolls +150k", text); self.assertIn("CPI 3.10%", text); self.assertIn("Next high-impact release: CPI YoY", text)
        self.assertEqual(F().economy_anchors(NOW), "")
        with self.assertRaises(ValueError): feeds.parse_nowcast({"x": 1})


class CryptoTests(unittest.TestCase):
    def test_dvol_atm_iv_and_the_volatility_floor(self):
        under = 100_000.0
        book = {"result": [{"instrument_name": "BTC-16DEC26-100000-C", "mark_iv": 52.0, "underlying_price": under}, {"instrument_name": "BTC-16DEC26-100000-P", "mark_iv": 54.0, "underlying_price": under},
                           {"instrument_name": "BTC-16DEC26-90000-C", "mark_iv": 70.0, "underlying_price": under}, {"instrument_name": "BTC-15DEC26-100000-C", "mark_iv": 99.0, "underlying_price": under}]}
        f = F({"get_volatility_index_data": {"result": {"data": [[NOW * 1000, 1, 1, 1, 48.0]]}}, "get_book_summary": book})
        self.assertTrue(f.refresh("dvol", NOW))
        d = f.get("dvol")["BTC"]; self.assertEqual(d["dvol"], 48.0); self.assertAlmostEqual(d["atm_iv"], 53.0)   # the 15th expires at 08:00 UTC, under 6 hours away: skipped
        self.assertAlmostEqual(f.vol_floor("crypto", "Bitcoin", NOW), 0.53 / (365 * 86400) ** 0.5)
        self.assertIsNone(f.vol_floor("crypto", "Bitcoin", NOW + 4 * 3600))                    # stale: no floor rather than an old one
        self.assertIsNone(F().vol_floor("crypto", "Bitcoin", NOW))

    def test_funding_and_open_interest_flags_fall_back_to_hyperliquid(self):
        hl = [{"universe": [{"name": "BTC"}, {"name": "ETH"}, {"name": "SOL"}]}, [{"funding": "0.00005", "openInterest": "100", "markPx": "100000"}, {"funding": "0.00001", "openInterest": "10", "markPx": "4000"}, {}]]
        f = F({"fapi.binance.com": OSError("HTTP 451"), json.dumps({"type": "metaAndAssetCtxs"}): hl})
        self.assertTrue(f.refresh("deriv", NOW)); d = f.get("deriv")
        self.assertEqual(d["BTC"]["src"], "Hyperliquid"); self.assertAlmostEqual(d["BTC"]["oi"], 10_000_000)
        self.assertIn("crowded longs", f.derivs_context("BTC/USD", NOW))                      # 0.005%/h x 8 = 0.04% per 8 hours
        self.assertEqual(f.derivs_context("ETH/USD", NOW), "")                                # 0.008% per 8h: normal
        hl[1][1]["openInterest"] = "10.6"; f.refresh("deriv", NOW + 3600)
        self.assertGreater(f.get("deriv")["ETH"]["oi_1h"], 0.05); self.assertIn("open interest is up", f.derivs_context("ETH/USD", NOW + 3600))


class StockFeedTests(unittest.TestCase):
    def test_vix_sets_an_hourly_volatility_floor(self):
        f = F({"finance/chart": {"chart": {"result": [{"meta": {"regularMarketPrice": 18.5, "regularMarketTime": NOW}}]}}})
        self.assertTrue(f.refresh("vix", NOW)); self.assertAlmostEqual(f.vol_floor("stocks", None, NOW) * (3600 ** 0.5) * 100 * 6.5 ** 0.5 * 252 ** 0.5, 18.5, places=6)
        g = F({"finance/chart": OSError("429"), "delayed_quotes": {"data": {"current_price": 21.0}}}); g.refresh("vix", NOW); self.assertEqual(g.get("vix")["src"], "CBOE")

    def test_earnings_within_a_day_from_finnhub_and_nasdaq(self):
        f = F({"calendar/earnings": {"earningsCalendar": [{"symbol": "NVDA", "date": "2026-12-15", "hour": "amc"}, {"symbol": "AAPL", "date": "2026-12-18", "hour": "bmo"}]}}, {"FINNHUB_API_KEY": "k"})
        self.assertTrue(f.refresh("earnings", NOW))
        self.assertAlmostEqual(f.earnings_soon("NVDA", 24, NOW), 16.25 * 3600 - 9 * 3600 + 0, delta=1)      # 4:15 pm ET is 7h15 after 9:00 am
        self.assertIsNone(f.earnings_soon("AAPL", 24, NOW)); self.assertIsNone(f.earnings_soon("MSFT", 24, NOW))
        g = F({"api.nasdaq.com": {"data": {"rows": [{"symbol": "ORCL", "time": "time-after-hours"}]}}}); self.assertTrue(g.refresh("earnings", NOW))
        self.assertIsNotNone(g.earnings_soon("ORCL", 24, NOW))


class FaaTests(unittest.TestCase):
    XML = """<AIRPORT_STATUS_INFORMATION><Update_Time>Tue Dec 15 14:00:00 2026 GMT</Update_Time>
    <Delay_type><Name>Ground Stops</Name><Ground_Stop_List><Program><ARPT>ATL</ARPT><Reason>thunderstorms</Reason></Program><Program><ARPT>BNA</ARPT><Reason>wind</Reason></Program></Ground_Stop_List></Delay_type>
    <Delay_type><Name>Ground Delay Programs</Name><Ground_Delay_List><Ground_Delay><ARPT>JFK</ARPT><Reason>low ceilings</Reason><Avg>45 minutes</Avg></Ground_Delay></Ground_Delay_List></Delay_type></AIRPORT_STATUS_INFORMATION>"""

    def test_only_top_hubs_count_and_the_lines_name_the_kind_and_reason(self):
        f = F(text={"nasstatus": self.XML}); self.assertTrue(f.refresh("faa", NOW))
        self.assertEqual(f.faa_lines(NOW), ["FAA: ground stops at ATL (thunderstorms)", "FAA: ground delay programs at JFK (low ceilings)"])
        self.assertEqual(f.get("faa")["total"], 3); self.assertEqual(f.faa_lines(NOW + 3600), [])
        g = F(text={"nasstatus": "<oops"}); g.refresh("faa", NOW); self.assertEqual(g.state("faa", NOW), "error")


class WireTests(unittest.TestCase):
    RSS = """<rss><channel><item><title>Fed holds rates steady</title><pubDate>Tue, 15 Dec 2026 13:30:00 GMT</pubDate></item>
             <item><title>Old thing</title><pubDate>Mon, 14 Dec 2026 01:00:00 GMT</pubDate></item></channel></rss>"""
    ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Exchange hacked</title><updated>2026-12-15T13:50:00Z</updated></entry></feed>"""

    def test_wires_merge_by_kind_and_one_dead_source_does_not_spoil_the_rest(self):
        f = F(text={"federalreserve": self.RSS, "coindesk": self.ATOM, "ecb.europa": OSError("503")})
        self.assertTrue(f.refresh("wires", NOW)); self.assertIn("down:", f.note["wires"])
        self.assertEqual(f.wire_heads("fx", NOW), ["Fed holds rates steady (Fed)"]); self.assertEqual(f.wire_heads("crypto", NOW), ["Exchange hacked (CoinDesk)"])
        self.assertEqual(f.wire_heads("fx", NOW + 3 * 3600), [])
        g = F(); g.refresh("wires", NOW); self.assertEqual(g.state("wires", NOW), "error")


class StationTests(unittest.TestCase):
    def test_observations_and_the_cli_report(self):
        obs = {"features": [{"properties": {"timestamp": "2026-12-15T13:51:00+00:00", "temperature": {"value": 8.3}}}, {"properties": {"timestamp": "2026-12-15T12:51:00+00:00", "temperature": {"value": 10.0}}}, {"properties": {"temperature": {"value": None}}}]}
        self.assertEqual(feeds.parse_observations(obs)["high_f"], 50)
        cli = {"productText": "CLIMATE SUMMARY FOR DECEMBER 14 2026...\nWEATHER ITEM   OBSERVED\nTEMPERATURE (F)\n TODAY\n  MAXIMUM         47    3:59 PM  60\n  MINIMUM         33"}
        self.assertEqual(feeds.parse_cli(cli), {"cli_high": 47, "cli_date": "2026-12-14"})
        f = F({"/observations": obs, "products/types/CLI": {"@graph": [{"id": "p1"}]}, "products/p1": cli})
        self.assertTrue(f.refresh("nws", NOW)); s = f.station("NYC", NOW)
        self.assertEqual((s["high_f"], s["cli_high"]), (50, 47)); self.assertIsNone(f.station("Nowhere", NOW))
        self.assertEqual(set(f.get("nws")), set(feeds.STATIONS))


class PolyTests(unittest.TestCase):
    def test_the_twin_of_a_kalshi_fifteen_minute_market_is_found_by_window(self):
        end = NOW // 900 * 900 + 900
        mk = lambda up: [{"outcomes": '["Up", "Down"]', "outcomePrices": f'["{up}", "{1 - up:.2f}"]', "liquidityNum": 4000}]
        f = F({f"btc-updown-15m-{int(end - 900)}": mk(0.62)}); self.assertTrue(f.refresh("poly", NOW))
        self.assertEqual(f.poly_mid({"asset": "Bitcoin", "end": end}, NOW), (0.62, 4000.0))
        self.assertIsNone(f.poly_mid({"asset": "Ethereum", "end": end}, NOW)); self.assertIsNone(f.poly_mid({"asset": "Bitcoin", "end": end + 100}, NOW))
        self.assertIsNone(f.poly_mid({"asset": "S&P 500", "end": end}, NOW))


if __name__ == "__main__":
    unittest.main()
