"""The whole app must start: main() runs in a separate process, offline, until it reaches serving. Catches startup-order mistakes."""
import os, subprocess, sys, tempfile, unittest

SCRIPT = r'''
import os, sys
sys.argv = ["desk.py"]
import desk
def offline(*a, **k): raise OSError("offline in the startup test")
desk.get_json = offline
class S:
    def serve_forever(self): print("STARTED-OK", flush=True); os._exit(0)
desk.serve = lambda *a, **k: S()
desk.main()
'''


class StartupTests(unittest.TestCase):
    def test_main_reaches_serving(self):
        env = {**os.environ, "APP_PASSWORD": "x" * 16, "DATA_DIR": tempfile.mkdtemp(), "PORT": "8899", "LLM_API_KEY": "", "APCA_API_KEY_ID": "", "APCA_API_SECRET_KEY": ""}
        r = subprocess.run([sys.executable, "-c", SCRIPT], cwd=os.path.dirname(os.path.abspath(__file__)), env=env, capture_output=True, text=True, timeout=60)
        self.assertIn("STARTED-OK", r.stdout, msg=(r.stderr or "")[-1500:])


if __name__ == "__main__":
    unittest.main()
