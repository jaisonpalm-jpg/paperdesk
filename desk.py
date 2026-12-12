"""Paper trading desk. Real BTC prices, simulated money. No broker, no real orders."""
import hashlib, hmac, json, math, os, sqlite3, threading, time, urllib.parse, urllib.request
from http.cookies import SimpleCookie
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from watch import Watch
from agents import Team

SYMBOL = "BTC/USD"
START_CASH = 100_000.0
MAX_ORDER = 5_000.0        # dollars per buy
MAX_EXPOSURE = 0.50        # share of equity in BTC
DAILY_LOSS_STOP = 1_000.0  # blocks new buys for the rest of the UTC day
FEE = 0.0025               # assumed fee per fill
MAX_QUOTE_AGE = 120        # seconds
# Exit rules. Gains are measured after both fees.
STOP_LOSS = 0.015          # sell everything when the position is down this much
TAKE_PROFIT_ARM = 0.008    # once up this much, start watching for the turn
PULLBACK = 0.003           # ...and sell when price drops this far from its high
COOL_OFF = 3600            # seconds without new buys after an automatic exit
DATA = "https://data.alpaca.markets/v1beta3/crypto/us"
HERE = Path(__file__).parent
STORE = Path(os.environ.get("DATA_DIR") or HERE)  # on Railway, point this at the mounted volume
SESSION_DAYS = 30
FILES = {"/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
         "/icon-192.png": ("icon-192.png", "image/png"), "/icon-512.png": ("icon-512.png", "image/png")}
LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#333f4b"><title>Agent Desk · Sign in</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#333f4b;color:#f5f8fa;font:16px system-ui,sans-serif}
form{background:#414f5d;border-radius:28px;padding:28px;width:min(340px,86vw);display:flex;flex-direction:column;gap:14px;box-shadow:0 12px 40px #0006}
input,button{font:inherit;min-height:48px;border-radius:999px;border:0;padding:0 18px}input{background:#333f4b;color:#f5f8fa}
button{background:#cdf27e;color:#1c2630;font-weight:700}p{margin:0;color:#ffb4a8}h1{margin:0;font-size:20px}</style></head><body>
<form method="post" action="/login"><h1>Agent Desk (paper)</h1>%s<input type="password" name="password" placeholder="Password" aria-label="Password" autocomplete="current-password" autofocus required><button>Sign in</button></form></body></html>"""


def get_json(url, body=None, headers=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                 headers={"User-Agent": "paperdesk", "Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def parse_time(s):
    # Alpaca sends nanoseconds; seconds are enough here.
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()


# chart range -> (candle size, how far back, how many to show)
RANGES = {"1H": ("1Min", timedelta(hours=3), 60), "7D": ("2Hour", timedelta(days=7), 84), "1M": ("12Hour", timedelta(days=30), 60)}


def candle(x):
    return [parse_time(x["t"]), float(x["o"]), float(x["h"]), float(x["l"]), float(x["c"])]


_cache = {}


def fetch_candles(name):
    if name in _cache and time.time() - _cache[name][0] < 60:
        return _cache[name][1]
    size, back, count = RANGES[name]
    start = (datetime.now(timezone.utc) - back).strftime("%Y-%m-%dT%H:%M:%SZ")
    q = urllib.parse.urlencode({"symbols": SYMBOL, "timeframe": size, "start": start, "limit": 1000, "sort": "desc"})
    out = sorted(candle(x) for x in get_json(f"{DATA}/bars?{q}")["bars"].get(SYMBOL, []))[-count:]
    _cache[name] = (time.time(), out)
    return out


def fetch_market():
    start = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    q = urllib.parse.urlencode({"symbols": SYMBOL})
    quote = get_json(f"{DATA}/latest/quotes?{q}")["quotes"][SYMBOL]
    b = urllib.parse.urlencode({"symbols": SYMBOL, "timeframe": "15Min", "start": start, "limit": 200, "sort": "desc"})
    bars = get_json(f"{DATA}/bars?{b}")["bars"][SYMBOL]
    now = time.time()
    closed = [(parse_time(x["t"]), float(x["c"])) for x in bars if parse_time(x["t"]) + 900 <= now]
    return {"bid": float(quote["bp"]), "ask": float(quote["ap"]), "time": parse_time(quote["t"]), "bars": sorted(closed),
            "candles": sorted(candle(x) for x in bars)[-96:]}


# --- agents: they only PROPOSE. {"action": BUY|SELL|HOLD, "usd": n, "why": str} ---
def momentum_agent(closes, position_value):
    fast, slow = sum(closes[-8:]) / 8, sum(closes[-32:]) / 32
    if fast > slow:
        return {"action": "BUY", "usd": 2000, "why": f"2h average {fast:,.0f} is above 8h average {slow:,.0f}."}
    if fast < slow and position_value > 0:
        return {"action": "SELL", "usd": position_value, "why": f"2h average {fast:,.0f} fell below 8h average {slow:,.0f}."}
    return {"action": "HOLD", "usd": 0, "why": "Trend is down and there is nothing to sell."}


class Desk:
    def __init__(self, db_path, agent=momentum_agent, name="Momentum"):
        self.agent, self.name = agent, name
        self.lock = threading.RLock()
        self.market, self.error, self.thinking = None, "", False
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS log (t REAL, action TEXT, usd REAL, price REAL, why TEXT, verdict TEXT)")

    def get(self, k, default):
        row = self.db.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (k, json.dumps(v)))

    def account(self):
        cash, btc = self.get("cash", START_CASH), self.get("btc", 0.0)
        bid = self.market["bid"] if self.market else 0
        return cash, btc, cash + btc * bid

    def risk_check(self, action, usd, now):
        """Plain code. The agent cannot argue with it. Returns a block reason or None."""
        m = self.market
        cash, btc, equity = self.account()
        if self.get("halted", False): return "desk is halted"
        if now - m["time"] > MAX_QUOTE_AGE: return "price is stale"
        if not 0 < m["bid"] <= m["ask"] <= m["bid"] * 1.01: return "quote looks wrong"
        if not math.isfinite(usd) or usd <= 0: return "bad order size"
        if action == "SELL": return None if btc > 0 else "nothing to sell"
        if self.get("day_start", equity) - equity >= DAILY_LOSS_STOP: return "daily loss stop"
        if now < self.get("cool_until", 0): return "cooling off after an exit"
        if usd > MAX_ORDER: return "over max order size"
        if usd * (1 + FEE) > cash: return "not enough paper cash"
        if btc * m["bid"] + usd > equity * MAX_EXPOSURE: return "over max exposure"
        return None

    def execute(self, p, now):
        action, usd = p["action"], p["usd"]
        price, verdict = 0.0, "No order"
        if action in ("BUY", "SELL"):
            blocked = self.risk_check(action, usd, now)
            if blocked:
                verdict = "Blocked: " + blocked
            else:
                cash, btc, _ = self.account()
                if action == "BUY":
                    price = self.market["ask"]
                    cash, btc = cash - usd * (1 + FEE), btc + usd / price
                    self.put("cost", self.get("cost", 0.0) + usd * (1 + FEE))
                    self.put("peak", None)  # new average price, so watch for a new high
                else:
                    price = self.market["bid"]
                    qty = min(btc, usd / price)
                    if btc - qty < 1e-8: qty = btc
                    usd = qty * price
                    self.put("cost", self.get("cost", 0.0) * (1 - qty / btc))
                    cash, btc = cash + usd * (1 - FEE), btc - qty
                self.put("cash", cash); self.put("btc", btc)
                verdict = "Filled on paper"
        elif action != "HOLD":
            verdict = "Blocked: unknown action"
        self.db.execute("INSERT INTO log VALUES (?,?,?,?,?,?)", (now, action, usd, price, p["why"], verdict))

    def gain(self):
        """Open position's profit or loss as a share of what it cost, if sold now."""
        btc, cost = self.get("btc", 0.0), self.get("cost", 0.0)
        return btc * self.market["bid"] * (1 - FEE) / cost - 1 if self.market and btc > 0 and cost > 0 else None

    def check_exits(self, now):
        """Plain code, every price check, no agent involved. Runs even while halted."""
        m, gain = self.market, self.gain()
        if gain is None:
            return self.put("peak", None)
        if now - m["time"] > MAX_QUOTE_AGE or not 0 < m["bid"] <= m["ask"] <= m["bid"] * 1.01:
            return  # never act on a stale or broken price
        peak = self.get("peak", None)
        why = None
        if gain <= -STOP_LOSS:
            why = f"Stop-loss: position down {-gain:.2%} after fees."
        elif peak or gain >= TAKE_PROFIT_ARM:
            peak = max(peak or 0, m["bid"])
            self.put("peak", peak)
            # the gain > 0 check leaves a gap down below break-even to the stop-loss
            if m["bid"] <= peak * (1 - PULLBACK) and gain > 0:
                why = f"Take profit: price turned down from {peak:,.0f}, locking in {gain:.2%} after fees."
        if not why: return
        cash, btc, _ = self.account()
        usd = btc * m["bid"]
        for k, v in (("cash", cash + usd * (1 - FEE)), ("btc", 0.0), ("cost", 0.0), ("peak", None), ("cool_until", now + COOL_OFF)):
            self.put(k, v)
        self.db.execute("INSERT INTO log VALUES (?,?,?,?,?,?)", (now, "SELL", usd, m["bid"], why, "Filled on paper"))

    def tick(self, market, now=None):
        given, now = now, now or time.time()
        with self.lock:
            self.market = market
            equity = self.account()[2]
            day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
            if self.get("day", "") != day:
                self.put("day", day); self.put("day_start", equity)
            if self.get("base", None) is None and market["bid"] > 0:
                self.put("base", [market["bid"], equity])  # for "vs holding BTC"
            self.check_exits(now)
            bars = market["bars"]
            due = len(bars) >= 32 and not self.get("halted", False) and bars[-1][0] != self.get("last_bar", 0)
            if due:
                self.put("last_bar", bars[-1][0])  # one decision per candle
                closes = [c for _, c in bars]
                held = self.get("btc", 0.0) * market["bid"]
            self.db.commit()
        if not due: return
        self.thinking = True
        try:
            proposal = self.agent(closes, held)  # outside the lock so Halt always works
        except Exception as e:
            proposal = {"action": "HOLD", "usd": 0, "why": f"Agent failed: {type(e).__name__}"}
        finally:
            self.thinking = False
        with self.lock:
            self.execute(proposal, given or time.time())
            self.db.commit()

    def recent(self, n=20):
        with self.lock:
            rows = self.db.execute("SELECT * FROM log WHERE action != 'HOLD' ORDER BY t DESC LIMIT ?", (n,)).fetchall()
        return [dict(zip(("t", "action", "usd", "price", "why", "verdict"), r)) for r in rows]

    def set_halt(self, value):
        with self.lock:
            self.put("halted", bool(value)); self.db.commit()

    def snapshot(self):
        with self.lock:
            cash, btc, equity = self.account()
            rows = self.db.execute("SELECT * FROM log ORDER BY t DESC LIMIT 40").fetchall()
            m = self.market
            base = self.get("base", None)
            return {"thinking": self.thinking,
                    "exits": {"stop": STOP_LOSS, "arm": TAKE_PROFIT_ARM, "pullback": PULLBACK, "gain": self.gain(),
                              "watching": bool(self.get("peak", None)),
                              "cooling": max(0, self.get("cool_until", 0) - time.time())},
                    "vs_hold": equity / base[1] - m["bid"] / base[0] if m and base else None,
                    "candles": m.get("candles", []) if m else [],
                    "agent": self.name, "halted": self.get("halted", False), "error": self.error,
                    "ready": m is not None, "equity": equity if m else None, "cash": cash, "btc": btc,
                    "today": equity - self.get("day_start", equity) if m else None,
                    "open_pnl": btc * m["bid"] - self.get("cost", 0.0) if m else None,
                    "exposure": btc * m["bid"] / equity if m else 0, "max_exposure": MAX_EXPOSURE,
                    "loss_stop": DAILY_LOSS_STOP, "bid": m["bid"] if m else None,
                    "age": time.time() - m["time"] if m else None,
                    "bars": m["bars"][-96:] if m else [],
                    "log": [dict(zip(("t", "action", "usd", "price", "why", "verdict"), r)) for r in rows]}


refresh_now = threading.Event()


def serve(desk, port, watch=None, password=None, host="127.0.0.1", team=None):
    secret = hashlib.sha256(("desk|" + (os.environ.get("SESSION_SECRET") or password or "")).encode()).digest()
    fails = {}  # client address -> times of recent wrong passwords

    def sign(exp):
        return f"{exp}.{hmac.new(secret, str(exp).encode(), hashlib.sha256).hexdigest()}"

    class H(BaseHTTPRequestHandler):
        def send(self, code, body, kind="application/json", headers=()):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            for k, v in headers: self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def authed(self):
            if not password: return True
            try:
                exp, mac = SimpleCookie(self.headers.get("Cookie", ""))["desk"].value.split(".")
                return int(exp) > time.time() and hmac.compare_digest(sign(int(exp)), f"{exp}.{mac}")
            except (KeyError, ValueError):
                return False

        def login_page(self, code=200, note=""):
            self.send(code, (LOGIN_PAGE % (f"<p role='alert'>{note}</p>" if note else "")).encode(), "text/html; charset=utf-8")

        def login(self):
            who = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[-1].strip()
            recent = [t for t in fails.get(who, []) if t > time.time() - 600]
            if len(recent) >= 5:
                return self.login_page(429, "Too many tries. Wait 10 minutes.")
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 500: raise ValueError
                given = urllib.parse.parse_qs(self.rfile.read(size).decode())["password"][0]
            except (ValueError, KeyError, UnicodeDecodeError):
                return self.login_page(400, "Enter the password.")
            if not password or not hmac.compare_digest(hashlib.sha256(given.encode()).digest(), hashlib.sha256(password.encode()).digest()):
                fails[who] = recent + [time.time()]
                time.sleep(1)
                return self.login_page(401, "Wrong password.")
            fails.pop(who, None)
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            cookie = f"desk={sign(int(time.time()) + SESSION_DAYS * 86400)}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_DAYS * 86400}{secure}"
            self.send(303, b"", headers=[("Location", "/"), ("Set-Cookie", cookie)])

        def do_GET(self):
            if self.path == "/healthz":
                return self.send(200, b"ok", "text/plain")
            if self.path in FILES:
                name, kind = FILES[self.path]
                return self.send(200, (HERE / "static" / name).read_bytes(), kind)
            if self.path == "/login":
                return self.send(303, b"", headers=[("Location", "/")]) if self.authed() else self.login_page()
            if self.path == "/logout":
                return self.send(303, b"", headers=[("Location", "/login"), ("Set-Cookie", "desk=; Path=/; Max-Age=0")])
            if not self.authed():
                return self.send(303, b"", headers=[("Location", "/login")]) if self.path == "/" else self.send(401, b"{}")
            if self.path == "/":
                self.send(200, (HERE / "static" / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/api/state":
                snap = desk.snapshot()
                if team: snap["agent"] = team.label()
                self.send(200, json.dumps(snap).encode())
            elif self.path == "/api/team" and team:
                self.send(200, json.dumps(team.snapshot()).encode())
            elif self.path == "/api/watch" and watch:
                self.send(200, json.dumps(watch.snapshot()).encode())
            elif self.path.startswith("/api/candles?r=") and self.path[15:] in RANGES:
                try:
                    self.send(200, json.dumps(fetch_candles(self.path[15:])).encode())
                except Exception as e:
                    print("Chart data problem:", e)
                    self.send(502, b"[]")
            else:
                self.send(404, b"{}")

        def do_POST(self):
            if self.path == "/login":
                return self.login()
            if not self.authed():
                return self.send(401, b"{}")
            # custom header stops other websites from posting to the desk
            if self.headers.get("X-Desk") != "1":
                return self.send(403, b"{}")
            if self.path in ("/api/watch", "/api/analyze") and watch:
                return self.watch_post()
            if self.path == "/api/team" and team:
                return self.team_post()
            if self.path not in ("/api/halt", "/api/resume"):
                return self.send(403, b"{}")
            desk.set_halt(self.path == "/api/halt")
            self.send(200, b"{}")

        def team_post(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 500: raise ValueError
                body = json.loads(self.rfile.read(size))
                if "cap" in body:
                    error = team.set_cap(body["cap"])
                else:
                    on = body.get("on")
                    if on is not None and not isinstance(on, bool): raise ValueError
                    error = team.set_agent(str(body["agent"]), on, body.get("model"))
            except (ValueError, KeyError, TypeError):
                return self.send(400, b"{}")
            self.send(200, json.dumps({"error": error}).encode())

        def watch_post(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 2000: raise ValueError
                body = json.loads(self.rfile.read(size))
                if self.path == "/api/analyze":
                    take, error = watch.analyze(str(body["link"]))
                    out = {"take": take, "error": error}
                else:
                    error = watch.change(body["kind"], body["value"], body.get("label", ""), bool(body.get("remove")))
                    out = {"error": error}
                    if not error: refresh_now.set()
            except (ValueError, KeyError, TypeError):
                return self.send(400, b"{}")
            self.send(200, json.dumps(out).encode())

        def log_message(self, *a):
            pass

    return ThreadingHTTPServer((host, port), H)


def main():
    watch = Watch(STORE / "watch.db")

    def headlines():
        return [n["title"] for n in watch.snapshot().get("news", [])]

    team = Team(STORE / "team.db", get_json, os.environ, momentum_agent, headlines)
    desk = Desk(STORE / "desk.db", team.decide, "Agent team")

    def loop():
        while True:
            try:
                desk.tick(fetch_market()); desk.error = ""
                team.daily(desk.recent())
            except Exception as e:
                desk.error = f"Market data problem: {type(e).__name__}"
                print(desk.error, e)
            time.sleep(15)

    def watch_loop():
        while True:
            refresh_now.clear()
            try:
                watch.refresh()
            except Exception as e:
                print("Watchlist problem:", e)
            refresh_now.wait(60)

    threading.Thread(target=loop, daemon=True).start()
    threading.Thread(target=watch_loop, daemon=True).start()
    port = int(os.environ.get("PORT", 8000))
    host, password = os.environ.get("HOST", "127.0.0.1"), os.environ.get("APP_PASSWORD") or None
    if host != "127.0.0.1" and not password:
        raise SystemExit("Refusing to listen on the network without APP_PASSWORD.")
    if password and len(password) < 12:
        raise SystemExit("APP_PASSWORD must be at least 12 characters.")
    print(f"Paper desk on port {port}. Agent: {team.label()}. Login {'on' if password else 'off (local only)'}.")
    serve(desk, port, watch, password, host, team).serve_forever()


if __name__ == "__main__":
    main()
