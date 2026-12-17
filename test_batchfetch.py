import os, time, unittest
from datetime import datetime, timezone
from unittest import mock
import desk


def iso(t): return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class BatchTests(unittest.TestCase):
    def setUp(self):
        now = time.time() - 3600
        self.syms = [f"S{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(25)]
        self.bars = {s: [{"t": iso(now - 900 * k), "o": 10 + k, "h": 11 + k, "l": 9 + k, "c": 10 + k, "v": 100} for k in range(300)] for s in self.syms}
        self.calls = []

    def fake(self, url, body=None, headers=None):
        self.calls.append(url)
        syms = url.split("symbols=")[1].split("&")[0].replace("%2C", ",").split(",")
        if "quotes" in url: return {"quotes": {s: {"bp": 10.0, "ap": 10.1, "t": iso(time.time())} for s in syms}}
        page = "page_token" in url
        half = {s: (b[:150] if not page else b[150:]) for s, b in self.bars.items() if s in syms}
        return {"bars": half, "next_page_token": None if page else "p2"}

    def test_twenty_five_stocks_in_three_calls_same_result_as_one_by_one(self):
        with mock.patch.dict(os.environ, {"APCA_API_KEY_ID": "k", "APCA_API_SECRET_KEY": "s"}), mock.patch.object(desk, "get_json", self.fake):
            out = desk.fetch_markets(self.syms)
            self.assertEqual(len(out), 25); self.assertEqual(len(self.calls), 3)            # one quote call, two pages of candles
            one = desk.market_from("SAA", {"bp": 10.0, "ap": 10.1, "t": iso(time.time())}, self.bars["SAA"])
            self.assertEqual(out["SAA"]["bars"], one["bars"]); self.assertEqual(len(out["SAA"]["candles"]), 96)
            self.assertEqual(out["SAA"]["bars"][-1][1], 10.0)                               # newest finished candle, last 200 kept

    def test_a_missing_symbol_is_left_out_and_currencies_are_not_batched(self):
        with mock.patch.dict(os.environ, {"APCA_API_KEY_ID": "k", "APCA_API_SECRET_KEY": "s"}), mock.patch.object(desk, "get_json", self.fake):
            del self.bars["SAB"]
            out = desk.fetch_markets(["SAA", "SAB", "EUR_USD"])
            self.assertEqual(set(out), {"SAA"})

    def test_the_cap_is_twenty_five(self):
        self.assertEqual(desk.MAX_MARKETS, 25)


if __name__ == "__main__":
    unittest.main()
