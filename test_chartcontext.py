import unittest
from datetime import datetime, timezone
import hlbook, setups

OPEN = datetime(2026, 12, 15, 14, 30, tzinfo=timezone.utc).timestamp()     # Tuesday 9:30 am Eastern


def stock_days(n_days, sym_mult=1.0, last_day_bars=8, today_vol=3000.0, last_price=None):
    """15-minute regular-hours candles over n_days weekdays ending on Tuesday Dec 15, 2026 (today partial)."""
    out, day, made = [], 0, []
    t0 = OPEN
    days = []
    d = 0
    while len(days) < n_days:
        start = t0 - 86400 * d
        if datetime.fromtimestamp(start, timezone.utc).weekday() < 5: days.append(start)
        d += 1
    days.reverse()
    for i, start in enumerate(days):
        bars = 26 if i < len(days) - 1 else last_day_bars
        base = 100 * sym_mult * (1 + 0.002 * i)
        for k in range(bars):
            c = base + 0.05 * k
            out.append([start + 900 * k, c - 0.02, c + 0.1, c - 0.1, c, today_vol if i == len(days) - 1 else 1000.0])
    if last_price: out[-1][4] = last_price
    return out


class ContextTests(unittest.TestCase):
    def test_bigger_picture_levels(self):
        c = stock_days(12)
        text = setups.bigger(c, "NVDA", OPEN + 8 * 900)
        self.assertIn("yesterday's high", text); self.assertIn("this week's high", text); self.assertIn("10-day average", text)
        self.assertIn("hourly trend", text)

    def test_vwap_relative_volume_and_opening_range(self):
        c = stock_days(12, last_price=104.0)
        text = setups.today_line(c, "NVDA", OPEN + 8 * 900)
        self.assertIn("VWAP", text); self.assertIn("3.0x its usual", text); self.assertIn("above the opening range (a breakout)", text)
        early = stock_days(12, last_day_bars=2)
        self.assertIn("opening range forming", setups.today_line(early, "NVDA", OPEN + 1800))
        self.assertEqual(setups.today_line(c, "NVDA", OPEN - 3 * 3600), "")                                  # before the open: no session yet

    def test_strength_against_the_market(self):
        a, b = stock_days(12, sym_mult=1.0), stock_days(12, sym_mult=1.0)
        for x in a[-8:]: x[4] *= 1.03                                                                       # NVDA 3% stronger today
        text = setups.strength(a, b, "NVDA", "the S&P 500 (SPY)", OPEN + 8 * 900)
        self.assertIn("stronger than the market", text); self.assertIn("5 days", text)

    def test_context_puts_it_together_and_tops_up_recent_candles(self):
        calls, clock = [], [OPEN + 8 * 900]
        full = stock_days(12)
        def fetch(sym, start, end):
            calls.append((sym, start))
            return [c for c in full if start <= c[0] <= end + 120]
        s = setups.Setups(fetch, now=lambda: clock[0])
        text = s.context("NVDA")
        self.assertIn("Bigger picture", text); self.assertIn("Today:", text); self.assertIn("Against the market", text)
        self.assertEqual({x[0] for x in calls}, {"NVDA", "SPY"})
        clock[0] += 700; s.candles("NVDA"); self.assertGreater(calls[-1][1], OPEN)                          # ten minutes on: only the newest part


class BookTests(unittest.TestCase):
    def reply(self, bid_sz, ask_sz):
        return {"levels": [[{"px": "100", "sz": str(bid_sz), "n": 3}, {"px": "99.8", "sz": "5", "n": 1}, {"px": "90", "sz": "999", "n": 1}],
                           [{"px": "100.2", "sz": str(ask_sz), "n": 2}, {"px": "110", "sz": "999", "n": 1}]]}

    def test_balance_counts_only_near_the_price(self):
        b, a = hlbook.balance(self.reply(10, 5))
        self.assertAlmostEqual(b, 100 * 10 + 99.8 * 5); self.assertAlmostEqual(a, 100.2 * 5)
        self.assertIsNone(hlbook.balance({}))

    def test_averaged_over_snapshots_and_quiet_until_five(self):
        clock = [1_800_000_000.0]
        bk = hlbook.Book(lambda url, body, h: self.reply(20, 5), now=lambda: clock[0])
        for i in range(4): bk.sample(["BTC/USD", "SPY"]); clock[0] += 61
        self.assertEqual(bk.line("BTC/USD"), "")
        bk.sample(["BTC/USD"]); self.assertIn("bids outweigh asks", bk.line("BTC/USD")); self.assertEqual(bk.line("SPY"), "")

    def test_a_coin_hyperliquid_lacks_is_retried_hourly(self):
        clock = [1_800_000_000.0]; calls = []
        def get(url, body, h): calls.append(body["coin"]); raise ValueError("no such coin")
        bk = hlbook.Book(get, now=lambda: clock[0])
        for i in range(5): bk.sample(["ODD/USD"]); clock[0] += 61
        self.assertEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main()
