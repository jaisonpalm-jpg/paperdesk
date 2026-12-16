"""Alerts: a saved list shown in the app, plus an optional phone push through ntfy (https://ntfy.sh).

Push is off until NTFY_TOPIC is set. The topic works like a password: anyone who knows it can read the alerts,
so use a long random one. Alerts only ever say what the paper desk did; no keys or account details go in them.
"""
import re
import sqlite3
import threading
import time
import urllib.request

KINDS = {"fill": "Trades the team makes", "exit": "Stop-loss and take-profit exits", "risk": "Daily loss stop reached",
         "budget": "Agent budget reached", "pick": "Scout finds a market to add", "recap": "Daily recap and the team's own changes",
         "watch": "A trader you follow opens a position"}
TOPIC_OK = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
PRIORITY = {"exit": "high", "risk": "high", "budget": "high"}


def ascii_only(text):
    return str(text).encode("ascii", "ignore").decode().replace("\n", " ").strip()  # header values must be plain ASCII


def send_ntfy(url, data, headers):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "paperdesk", **headers}, method="POST")
    urllib.request.urlopen(req, timeout=10).read()


class Alerts:
    def __init__(self, path, env, post=send_ntfy, log=print, background=True):
        self.env, self.post, self.log, self.background = env, post, log, background
        self.lock, self.warned = threading.Lock(), False
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, kind TEXT, title TEXT, body TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS prefs (kind TEXT PRIMARY KEY, on_ INTEGER)")
        self.db.commit()

    def topic(self):
        t = str(self.env.get("NTFY_TOPIC", "")).strip()
        return t if TOPIC_OK.match(t) else ""

    def enabled(self, kind):
        with self.lock:
            row = self.db.execute("SELECT on_ FROM prefs WHERE kind=?", (kind,)).fetchone()
        return True if row is None else bool(row[0])

    def set_pref(self, kind, on):
        if kind not in KINDS: return "Unknown alert type."
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO prefs VALUES (?,?)", (kind, int(bool(on)))); self.db.commit()
        return ""

    def add(self, kind, title, body="", now=None):
        """Record an alert and push it. Never raises: an alert problem must not stop a trade."""
        try:
            if kind not in KINDS and kind != "test": return
            if kind != "test" and not self.enabled(kind): return
            with self.lock:
                self.db.execute("INSERT INTO alerts (t, kind, title, body) VALUES (?,?,?,?)", (now or time.time(), kind, str(title)[:120], str(body)[:400]))
                self.db.execute("DELETE FROM alerts WHERE id <= (SELECT MAX(id) FROM alerts) - 200")
                self.db.commit()
            if self.topic():
                job = lambda: self.push(kind, title, body)
                threading.Thread(target=job, daemon=True).start() if self.background else job()
        except Exception as e:
            self.log("Alert problem:", type(e).__name__, e)

    def push(self, kind, title, body):
        server = str(self.env.get("NTFY_SERVER") or "https://ntfy.sh").rstrip("/")
        headers = {"Title": ascii_only(title)[:100] or "Agent Desk", "Priority": PRIORITY.get(kind, "default"), "Tags": "chart_with_upwards_trend"}
        try:
            self.post(f"{server}/{self.topic()}", str(body).encode("utf-8")[:900] or b"-", headers)
            self.warned = False
        except Exception as e:  # say so once, not on every alert
            if not self.warned:
                self.warned = True
                self.log("Alert push problem:", type(e).__name__, getattr(e, "code", ""))

    def snapshot(self, n=30):
        with self.lock:
            rows = self.db.execute("SELECT id, t, kind, title, body FROM alerts ORDER BY id DESC LIMIT ?", (n,)).fetchall()
            prefs = dict(self.db.execute("SELECT kind, on_ FROM prefs").fetchall())
        return {"items": [dict(zip(("id", "t", "kind", "title", "body"), r)) for r in rows], "push": bool(self.topic()),
                "kinds": {k: {"label": v, "on": bool(prefs.get(k, 1))} for k, v in KINDS.items()},
                "topic_problem": bool(str(self.env.get("NTFY_TOPIC", "")).strip()) and not self.topic()}
