import json, os, threading, unittest, urllib.error, urllib.request
from unittest import mock
import desk
from watch import Watch, score

ADDR = "0x" + "a1" * 20
RSS = b"""<rss><channel><item><title>Rate decision</title><link>https://example.gov/a</link>
<pubDate>Wed, 09 Dec 2026 19:00:00 GMT</pubDate><description>Text</description></item>
<item><title>Bad link</title><link>javascript:alert(1)</link></item></channel></rss>"""


def fake(url, body=None, headers=None):
    if body: return json.dumps([{"time": 1000, "coin": "BTC", "side": "B", "px": "100", "sz": "2", "closedPnl": "0"}]).encode()
    if "bargo" in url: return json.dumps({"trades": [{"member": "A", "type": "purchase", "ticker": "X", "disclosure_date": "2026-12-01"}]}).encode()
    return RSS


class WatchTests(unittest.TestCase):
    def make(self, fetcher=fake, analyst=lambda item: "calm read"):
        w = Watch(":memory:", fetcher, analyst)
        w.change("wallet", ADDR, "Ace")
        w.refresh()
        return w

    def test_loads_all_sources_and_drops_unsafe_links(self):
        s = self.make().snapshot()
        self.assertEqual(s["members"][0]["rows"][0]["ticker"], "X")
        self.assertEqual(s["wallets"][0]["rows"][0]["usd"], 200)
        self.assertEqual({n["link"] for n in s["news"]}, {"https://example.gov/a"})

    def test_respects_refresh_interval(self):
        calls = []
        w = self.make(lambda *a: calls.append(a) or fake(*a))
        n = len(calls)
        w.refresh()
        self.assertEqual(len(calls), n)

    def test_failure_is_reported_not_raised(self):
        def boom(*a): raise OSError("down")
        s = self.make(boom).snapshot()
        self.assertIn("Could not update", s["latest"]["error"])
        self.assertTrue(s["news_errors"])

    def test_bad_input_and_limits(self):
        w = Watch(":memory:", fake)
        self.assertTrue(w.change("wallet", "0x123"))
        self.assertTrue(w.change("member", "a"))
        for i in range(4): self.assertIsNone(w.change("member", f"name{i}"))
        self.assertTrue(w.change("member", "onemore"))
        w.change("member", "pelosi", remove=True)
        self.assertNotIn("Pelosi", w.members())

    def test_analysis_is_cached_and_capped(self):
        calls = []
        w = self.make(analyst=lambda item: calls.append(1) or "read")
        for _ in range(2): self.assertEqual(w.analyze("https://example.gov/a"), ("read", None))
        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(w.analyze("https://elsewhere")[1])

    def test_http_needs_header(self):
        w = self.make()
        s = desk.serve(desk.Desk(":memory:"), 0, w)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{s.server_address[1]}/api/watch"
        body = json.dumps({"kind": "member", "value": "Smith"}).encode()
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(urllib.request.Request(url, data=body))
        urllib.request.urlopen(urllib.request.Request(url, data=body, headers={"X-Desk": "1"}))
        self.assertIn("Smith", w.members())
        s.shutdown(); s.server_close()

    def test_copy_starts_after_filing_and_compares_with_spy(self):
        bars = {"SPY": [("2026-12-01", 100, 100), ("2026-12-02", 100, 101), ("2026-12-03", 101, 110)],
                "X": [("2026-12-01", 10, 10), ("2026-12-02", 20, 20), ("2026-12-03", 21, 24)]}
        buy = {"ticker": "X", "disclosure_date": "2026-12-01"}
        r = score([buy, {"ticker": "NONE", "disclosure_date": "2026-12-01"}, {**buy, "disclosure_date": "2026-12-02"}], bars)
        self.assertEqual((r["n"], r["skipped"], r["beat"]), (1, 2, 1))
        self.assertAlmostEqual(r["copy"], 24 / 20 - 1 - 0.002)   # entry 20, never the pre-filing 10
        self.assertAlmostEqual(r["spy"], 110 / 100 - 1 - 0.002)

    def test_copy_test_pages_prices_and_skips_without_keys(self):
        def priced(url, body=None, headers=None):
            if "stocks/bars" in url:
                day = ("2026-12-02", "2026-12-03")["page_token" in url]
                bar = [{"t": day + "T05:00:00Z", "o": 10, "c": 11}]
                return json.dumps({"bars": {"X": bar, "SPY": bar}, "next_page_token": None if "page_token" in url else "n"}).encode()
            return fake(url, body, headers)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.make(priced).snapshot()["copy"]["rows"], [])
        with mock.patch.dict(os.environ, {"APCA_API_KEY_ID": "k", "APCA_API_SECRET_KEY": "s"}):
            rows = self.make(priced).snapshot()["copy"]["rows"]
        self.assertEqual(rows[-1]["n"], 1)


class LoginTests(unittest.TestCase):
    PW = "correct horse battery"

    def setUp(self):
        self.s = desk.serve(desk.Desk(":memory:"), 0, None, self.PW)
        threading.Thread(target=self.s.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.s.server_address[1]}"

    def tearDown(self):
        self.s.shutdown(); self.s.server_close()

    def call(self, path, data=None, cookie=None, headers=None):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k): return None
        req = urllib.request.Request(self.base + path, data=data, headers={**({"Cookie": cookie} if cookie else {}), **(headers or {})})
        try:
            r = urllib.request.build_opener(NoRedirect).open(req)
        except urllib.error.HTTPError as e:
            r = e
        return r.code, r.headers, r.read()

    def test_a_stale_cookie_is_cleared_and_never_traps_the_browser(self):
        stale = "desk=9999999999.deadbeef"                                     # a cookie signed before a deploy changed the secret
        code, h, _ = self.call("/", cookie=stale)
        self.assertEqual((code, h["Location"]), (303, "/login")); self.assertIn("Max-Age=0", h["Set-Cookie"])
        code, h, body = self.call("/login", cookie=stale)                      # not bounced back to / because a cookie merely exists
        self.assertEqual(code, 200); self.assertIn("Max-Age=0", h["Set-Cookie"]); self.assertIn(b"password", body)
        self.assertEqual(self.call("/login?x=1", cookie=stale)[0], 200)        # a query string is not a 404
        self.assertEqual(self.call("/login?x=1")[0], 200)
        code, h, _ = self.call("/api/state", cookie=stale); self.assertEqual(code, 401); self.assertIn("Max-Age=0", h["Set-Cookie"])
        self.assertIsNone(self.call("/login")[1]["Set-Cookie"])                # nothing to clear when there is no cookie
        _, h, _ = self.call("/login", ("password=" + self.PW.replace(" ", "+")).encode()); good = h["Set-Cookie"].split(";")[0]
        code, h, _ = self.call("/login?x=1", cookie=good); self.assertEqual((code, h["Location"]), (303, "/"))     # a valid one does go in
        self.assertEqual(self.call("/", cookie=good)[0], 200)

    def test_everything_needs_login_except_health_and_icons(self):
        self.assertEqual(self.call("/api/state")[0], 401)
        self.assertEqual(self.call("/")[0], 303)
        self.assertEqual(self.call("/api/halt", b"{}", headers={"X-Desk": "1"})[0], 401)
        for ok in ("/healthz", "/manifest.webmanifest", "/icon-192.png", "/login"):
            self.assertEqual(self.call(ok)[0], 200)

    def test_wrong_password_then_right_password(self):
        code, _, body = self.call("/login", b"password=nope")
        self.assertEqual(code, 401)
        code, h, _ = self.call("/login", ("password=" + self.PW.replace(" ", "+")).encode(), headers={"X-Forwarded-Proto": "https"})
        self.assertEqual(code, 303)
        cookie = h["Set-Cookie"]
        for flag in ("HttpOnly", "SameSite=Strict", "Secure"): self.assertIn(flag, cookie)
        self.assertEqual(self.call("/api/state", cookie=cookie.split(";")[0])[0], 200)
        self.assertEqual(self.call("/api/state", cookie="desk=9999999999.abc")[0], 401)
        self.assertEqual(self.call("/api/state", cookie="desk=1.abc")[0], 401)

    def test_lockout_after_five_wrong_tries(self):
        with mock.patch("time.sleep"):
            codes = [self.call("/login", b"password=bad")[0] for _ in range(6)]
        self.assertEqual(codes, [401] * 5 + [429])
        self.assertEqual(self.call("/login", ("password=" + self.PW.replace(" ", "+")).encode())[0], 429)


if __name__ == "__main__":
    unittest.main()
