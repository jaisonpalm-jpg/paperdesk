import json, os, tempfile, time, unittest
import leaders
from leaders import Leaders, rows_of, candidate, top


def row(i, value=200_000, month=(50_000, 0.20, 5e6), week=(1000, .01, 1e6), allt=(500_000, 1.5, 9e7), name=""):
    w = lambda t: {"pnl": str(t[0]), "roi": str(t[1]), "vlm": str(t[2])}
    return {"ethAddress": "0x" + f"{i:040x}", "accountValue": str(value), "displayName": name or None,
            "windowPerformances": [["day", w((0, 0, 0))], ["week", w(week)], ["month", w(month)], ["allTime", w(allt)]], "prize": 0}


def text(rows, pre='{"leaderboardRows": ', post="}"):
    return pre + json.dumps(rows) + post


def chunks(s, n):
    return [s[i:i + n] for i in range(0, len(s), n)]


class ParseTests(unittest.TestCase):
    def test_reads_every_row_whatever_the_chunk_size(self):
        data = [row(i, name="Ünï" if i == 3 else "") for i in range(1, 8)]
        s = text(data)
        for n in (1, 7, 64, 100_000):
            got = list(rows_of(chunks(s, n)))
            self.assertEqual([r["ethAddress"] for r in got], [r["ethAddress"] for r in data], n)
        self.assertEqual(list(rows_of(chunks(s, 5)))[2]["displayName"], "Ünï")

    def test_stops_at_the_end_of_the_list_and_ignores_what_follows(self):
        s = '{"leaderboardRows": ' + json.dumps([row(1)]) + ', "other": {"x": [1, 2, 3]}}'
        self.assertEqual(len(list(rows_of(chunks(s, 3)))), 1)

    def test_empty_list_and_bad_shapes(self):
        self.assertEqual(list(rows_of(['{"leaderboardRows": []}'])), [])
        with self.assertRaises(ValueError): list(rows_of(['{"nothing": 1}']))
        with self.assertRaises(ValueError): list(rows_of(['{"leaderboardRows": [1, 2]}']))
        with self.assertRaises(ValueError): list(rows_of([]))


class FilterTests(unittest.TestCase):
    def test_a_good_trader_passes_with_numbers_read_as_floats(self):
        c = candidate(row(1, name="HyperTrader"))
        self.assertEqual((c["name"], c["value"], c["month"]["roi"], c["all"]["pnl"]), ("HyperTrader", 200000.0, 0.2, 500000.0))
        self.assertEqual(c["address"], "0x" + "0" * 39 + "1")

    def test_each_filter_rejects(self):
        for bad in (row(1, value=10_000), row(1, month=(5_000, .5, 5e6)), row(1, allt=(-9e5, -.4, 9e7)), row(1, month=(50_000, .2, 100))):
            self.assertIsNone(candidate(bad))
        for broken in ({"ethAddress": "nope"}, {"ethAddress": "0x" + "1" * 40}, {"ethAddress": "0x" + "1" * 40, "accountValue": "x", "windowPerformances": [["month", "junk"]]}):
            self.assertIsNone(candidate(broken))

    def test_top_ranks_by_month_return_and_keeps_n(self):
        rows = [row(i, month=(50_000, i / 100, 5e6)) for i in range(1, 200)] + [row(500, value=5)]
        best = top(chunks(text(rows), 4096), n=5)
        self.assertEqual([c["month"]["roi"] for c in best], [1.99, 1.98, 1.97, 1.96, 1.95])


class LeadersTests(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "l.json"); self.t = [1_000_000.0]; self.calls = 0
        def stream():
            self.calls += 1
            if getattr(self, "boom", False): raise OSError("offline")
            return iter(chunks(text([row(1), row(2, month=(60_000, .5, 5e6))]), 50))
        self.l = Leaders(self.path, stream, now=lambda: self.t[0], log=lambda *a, **k: None)

    def settle(self):
        for _ in range(200):
            if not self.l.running: return
            time.sleep(0.02)

    def test_first_look_starts_a_background_refresh_then_serves_the_saved_list(self):
        self.assertEqual(self.l.snapshot()["rows"], []); self.settle()
        s = self.l.snapshot(); self.assertEqual([r["month"]["roi"] for r in s["rows"]], [0.5, 0.2]); self.assertEqual(s["error"], "")
        self.assertEqual(self.calls, 1)

    def test_fresh_list_is_not_fetched_again_but_an_old_one_is(self):
        self.l.refresh(wait=True); self.t[0] += 3600; self.l.snapshot(); self.settle(); self.assertEqual(self.calls, 1)
        self.t[0] += leaders.REFRESH; self.l.snapshot(); self.settle(); self.assertEqual(self.calls, 2)

    def test_failure_keeps_the_old_list_reports_it_and_waits_before_retrying(self):
        self.l.refresh(wait=True); self.boom = True
        self.t[0] += leaders.REFRESH + 1; s = self.l.snapshot(); self.settle()
        s = self.l.snapshot(); self.assertIn("Could not load", s["error"]); self.assertEqual(len(s["rows"]), 2)
        n = self.calls; self.l.snapshot(); self.settle(); self.assertEqual(self.calls, n)   # inside the 10-minute wait
        self.t[0] += 700; self.boom = False; self.l.snapshot(); self.settle()
        self.assertEqual(self.l.snapshot()["error"], "")

    def test_one_refresh_at_a_time_and_corrupt_file_is_ignored(self):
        open(self.path, "w").write("not json"); self.assertEqual(self.l.saved()["rows"], [])
        self.l.running = True; self.assertIsNone(self.l.refresh()); self.assertEqual(self.calls, 0)


if __name__ == "__main__":
    unittest.main()
