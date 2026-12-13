import json, tempfile, threading, unittest, urllib.error, urllib.request
from pathlib import Path
from lockin import Lock, WAIT
from desk import Desk, serve

T = 1_800_000_000.0


class LockTests(unittest.TestCase):
    def lock(self): return Lock(Path(tempfile.mkdtemp()) / "l.json")

    def test_start_only_for_the_offered_lengths_and_only_once(self):
        k = self.lock()
        for bad in (0, 2, -1, "7", True, None, 7.5): self.assertTrue(k.act("start", bad, T), bad)
        self.assertFalse(k.active(T)); self.assertEqual(k.act("start", 7, T), "")
        self.assertTrue(k.active(T + 6 * 86400)); self.assertFalse(k.active(T + 7 * 86400 + 1))
        self.assertIn("already", k.act("start", 1, T + 5))

    def test_unlock_waits_and_can_be_cancelled(self):
        k = self.lock(); k.act("start", 1, T)
        self.assertEqual(k.act("unlock", None, T + 100), ""); self.assertTrue(k.active(T + 100 + WAIT - 1)); self.assertFalse(k.active(T + 100 + WAIT))
        self.assertEqual(k.status(T + 200)["unlock_at"], T + 100 + WAIT)
        k.act("unlock", None, T + 300); self.assertEqual(k.status(T + 300)["unlock_at"], T + 100 + WAIT)   # asking again does not push it back
        k.act("cancel", None, T + 400); self.assertEqual(k.status(T + 400)["unlock_at"], 0); self.assertTrue(k.active(T + 100 + WAIT + 5))

    def test_unlock_never_waits_past_the_end_and_off_states_refuse(self):
        k = self.lock(); self.assertIn("not on", k.act("unlock", None, T)); self.assertIn("not on", k.act("cancel", None, T)); self.assertIn("Unknown", k.act("x", None, T))
        k.act("start", 1, T); k.act("unlock", None, T + 86400 - 5); self.assertEqual(k.unlock_at, T + 86400)

    def test_survives_a_restart_and_bad_files(self):
        k = self.lock(); k.act("start", 7)
        k2 = Lock(k.path); self.assertTrue(k2.active())
        k.path.write_text("[1,2]"); self.assertFalse(Lock(k.path).active())
        k.path.write_text('{"until": "soon", "unlock_at": true}'); self.assertFalse(Lock(k.path).active())
        k.path.write_text("not json"); self.assertFalse(Lock(k.path).active())


class ApiTests(unittest.TestCase):
    def test_locked_server_refuses_manual_orders_and_halt_but_allows_resume(self):
        d = Desk(":memory:", lambda *a, **k: {"action": "HOLD", "usd": 0, "why": "-"}, "x", ["BTC/USD"])
        k = Lock(Path(tempfile.mkdtemp()) / "l.json")
        server = serve({"crypto": d}, 0, lock=k); threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        def post(path, body=None):
            r = urllib.request.Request(base + path, json.dumps(body or {}).encode(), {"X-Desk": "1", "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(r) as f: return f.status, json.load(f)
            except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b"{}")
        try:
            self.assertEqual(post("/api/halt")[0], 200); self.assertTrue(d.get("halted", False)); self.assertEqual(post("/api/resume")[0], 200)
            self.assertEqual(post("/api/lock", {"a": "start", "days": 7})[1]["active"], True)
            self.assertEqual(post("/api/halt")[0], 423); self.assertFalse(d.get("halted", False))
            self.assertIn("Lock-in", post("/api/order", {"d": "crypto", "s": "BTC/USD", "side": "BUY", "usd": 10})[1]["error"])
            self.assertEqual(post("/api/lock", {"a": "start", "days": 3})[1]["error"], "Lock-in is already on.")
            self.assertTrue(json.load(urllib.request.urlopen(base + "/api/lock"))["active"])
            k.until = 0.0; self.assertEqual(post("/api/halt")[0], 200)
        finally:
            server.shutdown(); server.server_close()


if __name__ == "__main__":
    unittest.main()
