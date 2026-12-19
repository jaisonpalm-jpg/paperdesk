import json, unittest
import feeds
from test_feeds import F, NOW

GOLD, SILVER, WTI = "aa" * 32, "bb" * 32, "cc" * 32
SEARCH = {"metal": [{"id": "0x" + GOLD, "attributes": {"symbol": "Metal.XAU/USD"}}, {"id": "0x" + "dd" * 32, "attributes": {"symbol": "Metal.XAUG/USD"}}],
          "commodity": [{"id": "0x" + WTI, "attributes": {"symbol": "Commodities.USOILSPOT"}}]}


def pyth_reply(t, **prices):
    return {"parsed": [{"id": i, "price": {"price": str(int(p * 1e5)), "conf": "10", "expo": -5, "publish_time": t}} for i, p in prices.items()]}


class PythTests(unittest.TestCase):
    def test_parse_and_pick(self):
        self.assertAlmostEqual(feeds.parse_pyth(pyth_reply(NOW, **{GOLD: 4012.5}))[GOLD][0], 4012.5)
        self.assertEqual(feeds.pick_pyth(SEARCH["metal"], ("Metal.XAU/USD",))[0], GOLD)            # the exact symbol, not XAUG
        self.assertEqual(feeds.pick_pyth(SEARCH["commodity"], ("USOILSPOT", "WTI"))[0], WTI)
        self.assertIsNone(feeds.pick_pyth([{"id": "0x1", "attributes": {"symbol": "Crypto.BTC/USD"}}], ("Metal.XAU/USD",)))
        self.assertEqual(feeds.parse_pyth({"parsed": [{"id": "0x" + GOLD, "price": {"price": "x", "expo": -5, "publish_time": 1}}]}), {})

    def test_the_feed_finds_ids_once_and_serves_fresh_prices_only(self):
        f = F({"asset_type=metal": [SEARCH["metal"][0]], "query=XAG": [{"id": "0x" + SILVER, "attributes": {"symbol": "Metal.XAG/USD"}}], "asset_type=commodity": SEARCH["commodity"],
               "updates/price/latest": pyth_reply(NOW - 2, **{GOLD: 4000.0, SILVER: 50.0, WTI: 60.0})})
        self.assertTrue(f.refresh("pyth", NOW))
        self.assertEqual(f.pyth_price("Gold", NOW), (NOW - 2, 4000.0)); self.assertAlmostEqual(f.pyth_price("WTI Oil", NOW)[1], 60.0)
        self.assertIn("Commodities.USOILSPOT", f.note["pyth"])                                       # the card shows which feed it settled on
        self.assertIsNone(f.pyth_price("Gold", NOW + 60))                                            # a minute old: the market is shut
        self.assertEqual(f.state("pyth", NOW), "live")

    def test_env_override_and_failure(self):
        f = F({"updates/price/latest": pyth_reply(NOW, **{"ee" * 32: 3.0})}, {"PYTH_ID_GOLD": "0x" + "ee" * 32, "PYTH_ID_SILVER": "ff" * 32, "PYTH_ID_WTI": "11" * 32})
        self.assertTrue(f.refresh("pyth", NOW)); self.assertEqual(f.pyth_price("Gold", NOW)[1], 3.0); self.assertIsNone(f.pyth_price("Silver", NOW))
        g = F({}); self.assertFalse(g.refresh("pyth", NOW)); self.assertEqual(g.state("pyth", NOW), "error")


class GasTests(unittest.TestCase):
    PAGE = "<div>Current Avg. $3.125 $3.45 $3.80 $3.70</div><div>Yesterday Avg. $3.121</div><div>Week Ago Avg. $3.090</div><div>Month Ago Avg. $3.200</div><div>Year Ago Avg. $3.000</div>"

    def test_parse_and_drift(self):
        g = feeds.parse_aaa(self.PAGE, NOW)
        self.assertEqual((g["now"], g["yesterday"], g["week"], g["month"]), (3.125, 3.121, 3.09, 3.2)); self.assertAlmostEqual(g["drift"], 0.005)
        with self.assertRaises(ValueError): feeds.parse_aaa("<html>blocked</html>", NOW)
        with self.assertRaises(ValueError): feeds.parse_aaa("Current Avg. $31.25", NOW)

    def test_feed_and_staleness(self):
        f = F(text={"gasprices.aaa.com": self.PAGE}); self.assertTrue(f.refresh("gas", NOW))
        self.assertEqual(f.gas_view(NOW)["now"], 3.125); self.assertIsNone(f.gas_view(NOW + 40 * 3600))
        self.assertEqual(f.state("gas", NOW), "live")


class EconomyTests(unittest.TestCase):
    PAGE = "<p>The latest GDPNow estimate for real GDP growth (seasonally adjusted annual rate) in the fourth quarter of 2026 is 2.7 percent on December 17, up from 2.4 percent on December 12.</p>"

    def test_gdpnow_page_then_fred_fallback(self):
        self.assertEqual(feeds.parse_gdpnow(self.PAGE)["gdp"], 2.7); self.assertEqual(feeds.parse_gdpnow(self.PAGE)["date"], "December 17")
        with self.assertRaises(ValueError): feeds.parse_gdpnow("<p>nothing</p>")
        f = F({"series_id=GDPNOW": {"observations": [{"date": "2026-12-17", "value": "2.5"}]}}, {"FRED_API_KEY": "k"}, text={"atlantafed": "<p>moved</p>"})
        self.assertTrue(f.refresh("gdpnow", NOW)); self.assertEqual(f.get("gdpnow")["gdp"], 2.5); self.assertIn("used FRED", f.note["gdpnow"])
        self.assertTrue(F(text={"atlantafed": self.PAGE}).refresh("gdpnow", NOW))

    def test_fed_path_and_topic_anchors(self):
        yahoo = {"chart": {"result": [{"meta": {"regularMarketPrice": 96.35}}]}}
        poly = {"events": [{"markets": [{"question": "Fed decision in January: no change?", "outcomes": "[\"Yes\", \"No\"]", "outcomePrices": "[\"0.62\", \"0.38\"]", "liquidity": "9000"},
                                         {"question": "Will it rain?", "outcomes": "[\"Yes\", \"No\"]", "outcomePrices": "[\"0.5\", \"0.5\"]"}]}]}
        self.assertEqual(feeds.parse_zq(yahoo), 3.65); self.assertEqual(feeds.parse_poly_fed(poly), [("Fed decision in January: no change?", 0.62)])
        def obs(vals): return {"observations": [{"date": f"2026-{12 - i:02d}-01", "value": str(v)} for i, v in enumerate(vals)]}
        cpi = [320.0, 318.0, 316.0] + [310.0] * 10 + [300.0]
        f = F({"ZQ": yahoo, "public-search": poly, "GDPNOW": obs([2.5]), "CPIAUCSL": obs(cpi), "CPILFESL": obs(cpi), "FEDFUNDS": obs([4.33]), "PAYEMS": obs([159_000, 158_850]), "UNRATE": obs([4.4]), "ICSA": obs([218_000])},
              {"FRED_API_KEY": "k"}, text={"atlantafed": EconomyTests.PAGE})
        for k in ("fred", "gdpnow", "fomc"): self.assertTrue(f.refresh(k, NOW), k)
        gdp, fed, jobs, cpi_t = (f.economy_anchors(NOW, t) for t in ("KXGDP-26Q4", "KXFEDDECISION-27JAN", "KXPAYROLLS-26DEC", "KXCPI-26DEC"))
        self.assertIn("GDPNow estimate of real GDP growth: +2.7%", gdp); self.assertNotIn("payrolls", gdp)
        self.assertIn("implies" if False else "imply an average rate of 3.65%", fed); self.assertIn("Polymarket FOMC odds", fed); self.assertIn("fed funds 4.33%", fed)
        self.assertIn("unemployment 4.4%", jobs); self.assertIn("initial jobless claims 218,000", jobs); self.assertNotIn("GDPNow", jobs)
        self.assertIn("recent months", cpi_t); self.assertNotIn("Polymarket", cpi_t)
        self.assertIn("unemployment", f.economy_anchors(NOW))                                      # no topic: everything official


if __name__ == "__main__": unittest.main()
