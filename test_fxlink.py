import os, unittest, urllib.error
from datetime import datetime, timezone
import fx

SAT = datetime(2026, 12, 19, 17, 0, tzinfo=timezone.utc).timestamp()      # Saturday noon New York: closed
TUE = datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc).timestamp()      # Tuesday noon New York: open


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.old = dict(os.environ); fx.LINK.update({"ok": 0.0, "tick": 0.0, "rejected": False, "error": ""})
        os.environ["OANDA_API_TOKEN"] = "demo"

    def tearDown(self): os.environ.clear(); os.environ.update(self.old)

    def test_missing_token_and_a_refused_token_say_so_even_when_closed(self):
        del os.environ["OANDA_API_TOKEN"]
        self.assertEqual(fx.link(SAT), {"state": "auth", "text": "OANDA_API_TOKEN missing or rejected"})
        os.environ["OANDA_API_TOKEN"] = "demo"
        def refuse(url, body=None, headers=None): raise urllib.error.HTTPError(url, 401, "no", {}, None)
        with self.assertRaises(urllib.error.HTTPError): fx.candles(refuse, "EUR_USD")
        self.assertEqual(fx.link(TUE)["state"], "auth"); self.assertEqual(fx.link(SAT)["state"], "auth")
        fx.candles(lambda *a, **k: {"candles": []}, "EUR_USD")                        # a good reply clears it
        self.assertNotEqual(fx.link(TUE)["state"], "auth")

    def test_closed_hours_say_connected_once_oanda_has_answered(self):
        fx.candles(lambda *a, **k: {"candles": []}, "EUR_USD")
        self.assertEqual(fx.link(SAT)["text"], "OANDA connected · FX markets closed until Sunday 5:00 PM ET")

    def test_open_hours_show_the_age_of_the_last_tick(self):
        fx.note_reply(True, tick=TUE - 7)
        fx.LINK["ok"] = TUE
        self.assertEqual(fx.link(TUE), {"state": "live", "text": "OANDA live · last tick 7s ago"})
        self.assertEqual(fx.link(TUE + 900)["state"], "stale")                        # a quarter hour with no new price while open

    def test_other_errors_are_not_called_a_bad_token(self):
        def down(url, body=None, headers=None): raise urllib.error.HTTPError(url, 503, "busy", {}, None)
        with self.assertRaises(urllib.error.HTTPError): fx.candles(down, "EUR_USD")
        self.assertFalse(fx.LINK["rejected"]); self.assertEqual(fx.link(TUE)["state"], "stale")


if __name__ == "__main__": unittest.main()
