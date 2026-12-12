import json, threading, time, unittest, urllib.request

from alerts import Alerts, KINDS
from desk import Desk, serve
from test_desk import market, buyer


def make(env=None, **kw):
    sent = []
    a = Alerts(":memory:", env if env is not None else {"NTFY_TOPIC": "abcdefgh12345678"}, post=lambda url, data, headers: sent.append((url, data, headers)),
               log=lambda *x: sent.append(("log",) + x), background=False, **kw)
    return a, sent


class AlertsTests(unittest.TestCase):
    def test_saves_and_pushes(self):
        a, sent = make()
        a.add("fill", "Bought BTC $2,000", "At 100,010. test", now=5)
        self.assertEqual(a.snapshot()["items"][0]["title"], "Bought BTC $2,000")
        url, data, headers = sent[0]
        self.assertEqual(url, "https://ntfy.sh/abcdefgh12345678"); self.assertEqual(data, b"At 100,010. test")
        self.assertEqual(headers["Title"], "Bought BTC $2,000"); self.assertEqual(headers["Priority"], "default")

    def test_exit_alerts_are_high_priority_and_titles_are_ascii(self):
        a, sent = make()
        a.add("exit", "Stop-loss: sold BTC − é", "x")
        self.assertEqual(sent[0][2]["Priority"], "high"); self.assertTrue(sent[0][2]["Title"].isascii())

    def test_no_topic_means_saved_but_not_pushed(self):
        a, sent = make({})
        a.add("fill", "t", "b")
        self.assertEqual(len(a.snapshot()["items"]), 1); self.assertEqual(sent, []); self.assertFalse(a.snapshot()["push"])

    def test_a_bad_topic_is_refused_and_flagged(self):
        a, sent = make({"NTFY_TOPIC": "../../evil"})
        a.add("fill", "t", "b")
        self.assertEqual(sent, []); self.assertTrue(a.snapshot()["topic_problem"])

    def test_switching_a_kind_off_silences_it_but_not_the_test(self):
        a, sent = make()
        self.assertEqual(a.set_pref("pick", False), ""); self.assertEqual(a.set_pref("nope", True), "Unknown alert type.")
        a.add("pick", "p", ""); a.add("test", "Test alert", "hi")
        self.assertEqual([i["kind"] for i in a.snapshot()["items"]], ["test"])
        self.assertFalse(a.snapshot()["kinds"]["pick"]["on"]); self.assertTrue(a.snapshot()["kinds"]["fill"]["on"])

    def test_push_failure_never_raises_and_is_logged_once(self):
        logs = []
        a = Alerts(":memory:", {"NTFY_TOPIC": "abcdefgh12345678"}, post=lambda *x: (_ for _ in ()).throw(OSError("down")), log=lambda *x: logs.append(x), background=False)
        a.add("fill", "t", "b"); a.add("fill", "t2", "b")
        self.assertEqual(len(logs), 1); self.assertEqual(len(a.snapshot()["items"]), 2)

    def test_keeps_only_the_latest_200(self):
        a, _ = make({})
        for i in range(230): a.add("fill", f"t{i}", "")
        self.assertEqual(len(a.snapshot(500)["items"]), 200)


class HookTests(unittest.TestCase):
    def desk(self, agent):
        d = Desk(":memory:", agent, symbols=["BTC/USD"]); got = []
        d.alert = lambda kind, title, body="": got.append((kind, title, body))
        return d, got

    def test_a_fill_alerts_and_a_blocked_order_does_not(self):
        d, got = self.desk(buyer(2000))
        d.tick(market())
        self.assertEqual([g[:2] for g in got], [("fill", "Bought BTC $2,000")])
        d2, got2 = self.desk(buyer(9000)); d2.tick(market())
        self.assertEqual(got2, [])

    def test_exits_alert_as_exits(self):
        d, got = self.desk(buyer(2000))
        now = time.time(); m = market(); m["time"] = now
        d.tick(m, now=now)
        m2 = dict(m); m2["bid"], m2["ask"] = m["bid"] * 0.95, m["bid"] * 0.9501
        d.tick(m2, now=now + 5)
        self.assertEqual([g[0] for g in got], ["fill", "exit"]); self.assertTrue(got[1][1].startswith("Stop-loss: sold BTC"))

    def test_daily_loss_stop_alerts_once_a_day(self):
        d, got = self.desk(buyer(2000))
        d.put("day", time.strftime("%Y-%m-%d", time.gmtime())); d.put("day_start", 200_000)  # equity is already far below the day's start
        for bar in (1, 2, 3): d.tick(market(bar=bar))
        self.assertEqual([g[0] for g in got], ["risk"])

    def test_no_alert_hook_is_fine(self):
        d = Desk(":memory:", buyer(2000), symbols=["BTC/USD"]); d.tick(market())
        self.assertEqual(len(d.snapshot()["log"]), 1)


class ApiTests(unittest.TestCase):
    def test_list_toggle_and_test_over_http(self):
        a, sent = make()
        server = serve({"crypto": Desk(":memory:", symbols=["BTC/USD"])}, 0, alerts=a)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            post = lambda body, hdr={"X-Desk": "1"}: urllib.request.urlopen(urllib.request.Request(base + "/api/alerts", json.dumps(body).encode(), hdr, method="POST"))
            self.assertEqual(json.load(post({"test": True}))["push"], True)
            self.assertEqual(json.load(post({"kind": "fill", "on": False}))["error"], "")
            snap = json.load(urllib.request.urlopen(base + "/api/alerts"))
            self.assertEqual(snap["items"][0]["kind"], "test"); self.assertFalse(snap["kinds"]["fill"]["on"])
            with self.assertRaises(urllib.error.HTTPError) as e: post({"test": True}, {})
            self.assertEqual(e.exception.code, 403)
        finally:
            server.shutdown(); server.server_close()


if __name__ == "__main__":
    unittest.main()


class TeamHookTests(unittest.TestCase):
    def test_budget_alert_once_a_month_and_pick_alert(self):
        import json as _json
        import test_agents, test_scan
        t, _ = test_agents.team(); got = []
        t.alert = lambda kind, title, body="": got.append((kind, title, body))
        t.set_cap(0.0001)
        t.decide(test_agents.CLOSES, 0); t.decide(test_agents.CLOSES, 0); t.decide(test_agents.CLOSES, 0)
        self.assertEqual([g[0] for g in got], ["budget"])
        s = test_scan.team_with(_json.dumps({"picks": [{"symbol": "NVDA", "why": "up 6% on heavy volume"}]})); got2 = []
        s.alert = lambda kind, title, body="": got2.append((kind, title, body))
        s.scan(test_scan.ScanTests.ROWS, now=1000)
        self.assertEqual(got2[0][:2], ("pick", "Scout found NVDA")); self.assertIn("heavy volume", got2[0][2])
