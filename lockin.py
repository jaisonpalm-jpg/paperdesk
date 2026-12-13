"""Lock-in mode: a promise to let the team trade without you.

While it is on, the server refuses manual orders and the Halt button. The team, the risk gate and the exit rules keep running, and resuming a halted team is still allowed.
To leave early you ask to unlock, and it only takes effect after a wait, so a bad moment passes first. Nothing here touches the money: it only says no to the person at the keyboard.
"""
import json, os, threading, time
from pathlib import Path

CHOICES = (1, 7, 30)   # days
WAIT = 600             # seconds between asking to unlock and it happening


class Lock:
    def __init__(self, path):
        self.path, self.mutex = Path(path), threading.Lock()
        try: d = json.loads(self.path.read_text())
        except (OSError, ValueError): d = {}
        d = d if isinstance(d, dict) else {}
        self.until, self.unlock_at = self.num(d.get("until")), self.num(d.get("unlock_at"))

    @staticmethod
    def num(v):
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e12 else 0.0

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"until": self.until, "unlock_at": self.unlock_at}))
        os.replace(tmp, self.path)

    def active(self, now=None):
        now = now or time.time()
        return now < self.until and not (self.unlock_at and now >= self.unlock_at)

    def status(self, now=None):
        now = now or time.time()
        on = self.active(now)
        return {"active": on, "until": self.until if on else 0, "unlock_at": self.unlock_at if on and self.unlock_at else 0,
                "choices": list(CHOICES), "wait": WAIT}

    def act(self, a, days=None, now=None):
        """start (days), unlock, or cancel. Returns an error message, or "" when done."""
        now = now or time.time()
        with self.mutex:
            on = self.active(now)
            if a == "start":
                if on: return "Lock-in is already on."
                if isinstance(days, bool) or days not in CHOICES: return "Pick 1, 7 or 30 days."
                self.until, self.unlock_at = now + days * 86400, 0.0
            elif a == "unlock":
                if not on: return "Lock-in is not on."
                if not self.unlock_at: self.unlock_at = min(now + WAIT, self.until)
            elif a == "cancel":
                if not on: return "Lock-in is not on."
                self.unlock_at = 0.0
            else:
                return "Unknown action."
            self.save()
        return ""
