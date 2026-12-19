"""Paper trading desk. Real BTC prices, simulated money. No broker, no real orders."""
import csv, gzip, hashlib, io, hmac, inspect, json, math, os, re, sqlite3, threading, time, urllib.error, urllib.parse, urllib.request
from http.cookies import SimpleCookie
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from watch import Watch
from agents import Team
import news as news_mod, scan, stats
from alerts import Alerts
from backtest import Replays
from leaders import Leaders
from predict import Book as PredictBook, Predict
import predict as predict_mod
from positioning import Positioning
import scoreboard
import decisions
import fx
import spike
import dip
import short
import copytrade
import newspicks
import tsa as tsa_mod
import journalrecap
import scalp as scalp_mod
from autopilot import Autopilot
import clock
import afd
import coins
import hlprices
import shortscout
import teamshort
import heatmap
import hlbook
import wxcard
import modeltrial
import microfut
import catalysts
import setups
import trendfilter
import newsaudit
import accounts as accounts_mod
import quickrule
import tuning
import botbrief
import breakdown
import cryptomiss
import guards
import riskstops
import setupveto
import feeds as feeds_mod
import sessions
from lockin import Lock

SYMBOL = "BTC/USD"  # Bitcoin is always watched; it also keeps the original saved-state names
SYMBOLS = "BTC/USD,ETH/USD,SPY,QQQ"  # override with the SYMBOLS variable. Crypto and stocks get separate desks.
START_CASH = 100_000.0
MAX_ORDER = 5_000.0        # dollars per buy
MAX_EXPOSURE = 0.50        # share of equity across ALL positions
MAX_SYMBOL_EXPOSURE = 0.25 # share of equity in any one symbol
DAILY_LOSS_PCT = 0.02      # blocks new buys for the rest of the day once the account is down this share of the day's starting balance (was a flat $1,000: 1% of $100k but 10% of $10k)
FEE = 0.0025               # assumed crypto fee per fill
STOCK_FEE = 0.0005         # assumed cost per stock fill (no commission; spread and slippage)
MAX_QUOTE_AGE = 120        # seconds
# Exit rules. Gains are measured after both fees.
STOP_LOSS = 0.015          # sell everything when the position is down this much
TAKE_PROFIT_ARM = 0.008    # once up this much, start watching for the turn
PULLBACK = 0.003           # ...and sell when price drops this far from its high
COOL_OFF = 3600            # seconds without new buys after an automatic exit
FX_EXITS = {"stop_loss": 0.004, "take_arm": 0.002, "pullback": 0.001}   # starting exits for the forex desk; changeable in Settings
# The numbers above are the defaults. These can be changed in the app, inside these bounds: name -> (default, lowest, highest).
LIMITS = {"max_order": (MAX_ORDER, 100, 50_000), "max_symbol": (MAX_SYMBOL_EXPOSURE, 0.05, 1), "max_total": (MAX_EXPOSURE, 0.05, 1),
          "daily_loss_pct": (DAILY_LOSS_PCT, 0.002, 0.20), "stop_loss": (STOP_LOSS, 0.002, 0.10), "take_arm": (TAKE_PROFIT_ARM, 0.001, 0.10),
          "pullback": (PULLBACK, 0.001, 0.05), "cool_off": (COOL_OFF, 0, 86_400)}
DATA = "https://data.alpaca.markets/v1beta3/crypto/us"
STOCK_DATA = "https://data.alpaca.markets/v2/stocks"
HERE = Path(__file__).parent
STORE = Path(os.environ.get("DATA_DIR") or HERE)  # on Railway, point this at the mounted volume
SESSION_DAYS = 30
FILES = {"/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
         "/lightweight-charts.js": ("lightweight-charts.js", "application/javascript; charset=utf-8"),
         "/LICENSE-lightweight-charts.txt": ("LICENSE-lightweight-charts.txt", "text/plain; charset=utf-8"),
         "/icon-192.png": ("icon-192.png", "image/png"), "/icon-512.png": ("icon-512.png", "image/png")}
LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#333f4b"><title>Agent Desk · Sign in</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#333f4b;color:#f5f8fa;font:16px system-ui,sans-serif}
form{background:#414f5d;border-radius:28px;padding:28px;width:min(340px,86vw);display:flex;flex-direction:column;gap:14px;box-shadow:0 12px 40px #0006}
input,button{font:inherit;min-height:48px;border-radius:999px;border:0;padding:0 18px}input{background:#333f4b;color:#f5f8fa}
button{background:#cdf27e;color:#1c2630;font-weight:700}p{margin:0;color:#ffb4a8}h1{margin:0;font-size:20px}</style></head><body>
<form method="post" action="/login"><h1>Agent Desk (paper)</h1>%s<input type="password" name="password" placeholder="Password" aria-label="Password" autocomplete="current-password" autofocus required><button>Sign in</button></form></body></html>"""


def get_json(url, body=None, headers=None, timeout=30):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                 headers={"User-Agent": "paperdesk", "Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if (r.headers.get("Content-Encoding") or "").lower() == "gzip": raw = gzip.decompress(raw)      # some services (Visual Crossing) insist on a gzip reply
        return json.loads(raw)


def get_bytes(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "paperdesk", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(2_000_000)


def parse_time(s):
    # Alpaca sends nanoseconds; seconds are enough here.
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()


# chart range -> (candle size, how far back, how many to show)
RANGES = {"1H": ("1Min", timedelta(hours=3), 60), "7D": ("2Hour", timedelta(days=7), 84), "1M": ("12Hour", timedelta(days=30), 60)}
SYMBOL_OK = re.compile(r"^(?:[A-Z]{2,5}/USD|[A-Z]{1,5}|[A-Z]{3}_[A-Z]{3})$")


def parse_symbols(text):
    """'BTC/USD,ETH/USD,SPY' -> (crypto list, stock list). At most 6 each, no odd characters. Bitcoin is always watched."""
    out = [s for s in dict.fromkeys(x.strip().upper() for x in str(text).split(",")) if SYMBOL_OK.match(s)]
    crypto = [s for s in out if is_crypto(s)][:6]
    return (crypto if SYMBOL in crypto else [SYMBOL] + crypto[:5]), [s for s in out if not is_crypto(s)][:6]


def is_crypto(sym):
    return "/" in sym


def fee_of(sym):
    return FEE if is_crypto(sym) else fx.fee(sym) if fx.is_fx(sym) else STOCK_FEE


def market_open(sym, now):
    """Crypto never closes; currencies trade Sunday 5 pm to Friday 5 pm New York time; stocks keep US market hours."""
    return True if is_crypto(sym) else fx.is_open(now) if fx.is_fx(sym) else us_market_open(now)


def can_price(sym):
    """Whether this server holds what it needs to get prices for the market."""
    return True if is_crypto(sym) else fx.ready() if fx.is_fx(sym) else stock_keys()


def us_market_open(now):
    """Weekdays 9:30-16:00 New York time. Holidays are not listed; a stale quote blocks orders on those days."""
    t = datetime.fromtimestamp(now, timezone.utc)

    def sunday(month, n):
        d = datetime(t.year, month, 1, tzinfo=timezone.utc)
        return d + timedelta(days=(6 - d.weekday()) % 7 + 7 * (n - 1))
    summer = sunday(3, 2).replace(hour=7) <= t < sunday(11, 1).replace(hour=6)
    et = t - timedelta(hours=4 if summer else 5)
    return et.weekday() < 5 and (9, 30) <= (et.hour, et.minute) < (16, 0)


def stock_keys():
    return bool(os.environ.get("APCA_API_KEY_ID") and os.environ.get("APCA_API_SECRET_KEY"))


def source(sym, days):
    """Where to ask for prices: (base address, extra query values, headers, how far back to look)."""
    if is_crypto(sym):
        return DATA, {}, {}, days
    auth = {"APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"], "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"]}
    return STOCK_DATA, {"feed": "iex"}, auth, days * 3  # weekends and nights have no stock candles


def candle(x):
    return [parse_time(x["t"]), float(x["o"]), float(x["h"]), float(x["l"]), float(x["c"]), float(x.get("v") or 0)]


_cache = {}


def fetch_candles(name, sym=SYMBOL):
    if (name, sym) in _cache and time.time() - _cache[name, sym][0] < 60:
        return _cache[name, sym][1]
    size, back, count = RANGES[name]
    if fx.is_fx(sym):
        gran = {"1Min": "M1", "5Min": "M5", "15Min": "M15", "1Hour": "H1", "1Day": "D"}.get(size, "M15")
        out = fx.fetch_range(get_json, sym, gran, (datetime.now(timezone.utc) - back * 2).timestamp(), count)
        _cache[name, sym] = (time.time(), out)
        return out
    base, extra, headers, _ = source(sym, 1)
    start = (datetime.now(timezone.utc) - (back if is_crypto(sym) else back * 2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    q = urllib.parse.urlencode({"symbols": sym, "timeframe": size, "start": start, "limit": 1000, "sort": "desc", **extra})
    out = sorted(candle(x) for x in get_json(f"{base}/bars?{q}", None, headers)["bars"].get(sym, []))[-count:]
    _cache[name, sym] = (time.time(), out)
    return out


def minute_closes(sym):
    """The last hour and a bit of 1-minute closes for a stock fund as [(time of the close, price)], for warming the stock rule after a deploy. Data only."""
    if not stock_keys(): return []
    base, extra, headers, _ = source(sym, 1)
    start = datetime.fromtimestamp(time.time() - 5400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    q = urllib.parse.urlencode({"symbols": sym, "timeframe": "1Min", "start": start, "limit": 200, "sort": "asc", **extra})
    rows = (get_json(f"{base}/bars?{q}", None, headers).get("bars") or {}).get(sym, [])
    return [(parse_time(x["t"]) + 60, float(x["c"])) for x in rows if x.get("c")]


def fetch_bars(sym, start_ts, end_ts):
    """Every 15-minute candle between two times, oldest first, for a replay. Follows Alpaca's pages."""
    if fx.is_fx(sym): return fx.fetch_bars(get_json, sym, start_ts, end_ts)
    base, extra, headers, _ = source(sym, 1)
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out, token = [], None
    for _ in range(14):
        q = {"symbols": sym, "timeframe": "15Min", "start": iso(start_ts), "end": iso(end_ts), "limit": 1000, "sort": "asc", **extra}
        if token: q["page_token"] = token
        reply = get_json(f"{base}/bars?" + urllib.parse.urlencode(q), None, headers)
        out += [candle(x) + [float(x.get("v") or 0)] for x in (reply.get("bars") or {}).get(sym, [])]    # with volume, for VWAP and relative volume
        token = reply.get("next_page_token")
        if not token: break
    return out


def fetch_daily(sym, days):
    """Daily closes for the last `days` days, oldest first, for the market regime."""
    base, extra, headers, _ = source(sym, 1)
    start = datetime.fromtimestamp(time.time() - days * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    q = urllib.parse.urlencode({"symbols": sym, "timeframe": "1Day", "start": start, "limit": 1000, **extra})
    return [float(x["c"]) for x in sorted(get_json(f"{base}/bars?{q}", None, headers)["bars"].get(sym, []), key=lambda x: x["t"])]


def market_from(sym, quote, bars):
    """One market's price and candles from an Alpaca quote and its 15-minute bars (any order; the last 200 are used)."""
    bars = sorted(bars, key=lambda x: parse_time(x["t"]))[-200:]
    now = time.time()
    done = sorted((parse_time(x["t"]), float(x["c"]), x.get("v")) for x in bars if parse_time(x["t"]) + 900 <= now)
    return {"symbol": sym, "bid": float(quote["bp"]), "ask": float(quote["ap"]), "time": parse_time(quote["t"]),
            "bars": [(t, c) for t, c, _ in done], "vols": [float(v) if isinstance(v, (int, float)) else None for _, _, v in done],
            "candles": sorted(candle(x) for x in bars)[-96:]}


def fetch_market(sym=SYMBOL):
    if fx.is_fx(sym): return fx.fetch_market(get_json, sym)
    base, extra, headers, days = source(sym, 2)
    start = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    latest = "latest/quotes" if is_crypto(sym) else "quotes/latest"  # Alpaca words the two paths differently
    quote = get_json(f"{base}/{latest}?" + urllib.parse.urlencode({"symbols": sym, **extra}), None, headers)["quotes"][sym]
    b = urllib.parse.urlencode({"symbols": sym, "timeframe": "15Min", "start": start, "limit": 200, "sort": "desc", **extra})
    return market_from(sym, quote, get_json(f"{base}/bars?{b}", None, headers)["bars"][sym])


def fetch_markets(syms):
    """Many Alpaca markets in a few calls: one quote call and one or two candle calls per kind (stocks, crypto), whatever the count.
    Returns {symbol: market}; a symbol Alpaca gave no quote or candles for is left out. Currencies go through fetch_market (OANDA)."""
    out, groups = {}, {}
    for s in syms:
        if not fx.is_fx(s): groups.setdefault(is_crypto(s), []).append(s)
    for crypto, group in groups.items():
        base, extra, headers, days = source(group[0], 2)
        start = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        latest = "latest/quotes" if crypto else "quotes/latest"
        quotes = (get_json(f"{base}/{latest}?" + urllib.parse.urlencode({"symbols": ",".join(group), **extra}), None, headers) or {}).get("quotes") or {}
        bars, token = {}, None
        for _ in range(8):
            q = {"symbols": ",".join(group), "timeframe": "15Min", "start": start, "limit": 10000, **extra}
            if token: q["page_token"] = token
            r = get_json(f"{base}/bars?{urllib.parse.urlencode(q)}", None, headers) or {}
            for s, b in (r.get("bars") or {}).items(): bars.setdefault(s, []).extend(b)
            token = r.get("next_page_token")
            if not token: break
        for s in group:
            if quotes.get(s) and bars.get(s): out[s] = market_from(s, quotes[s], bars[s])
    return out


# --- agents: they only PROPOSE. {"action": BUY|SELL|HOLD, "usd": n, "why": str} ---
def momentum_agent(closes, position_value, symbol=SYMBOL):
    fast, slow = sum(closes[-8:]) / 8, sum(closes[-32:]) / 32
    if fast > slow:
        return {"action": "BUY", "usd": 2000, "why": f"2h average {fast:,.2f} is above 8h average {slow:,.2f}."}
    if fast < slow and position_value > 0:
        return {"action": "SELL", "usd": position_value, "why": f"2h average {fast:,.2f} fell below 8h average {slow:,.2f}."}
    return {"action": "HOLD", "usd": 0, "why": "Trend is down and there is nothing to sell."}


def new_replay_desk(agent, sym, limits):
    """A fresh in-memory desk with $100,000 of paper money, for a replay. It carries over the live desk's risk limits, nothing else."""
    d = Desk(":memory:", agent, "Replay", [sym])
    if limits: d.put("limits", limits)
    return d


def pos(name, sym):
    """State key for one symbol's position. Bitcoin keeps its original key names so saved desks carry over."""
    return name if sym == SYMBOL else f"{name}|{sym}"


class Desk:
    def __init__(self, db_path, agent=momentum_agent, name="Momentum", symbols=None):
        self.agent, self.name, self.symbols = agent, name, symbols or [SYMBOL]
        self.lock = threading.RLock()
        self.decide_lock = threading.Lock()  # one decision at a time, whether a new candle or breaking news asked for it
        self.alert = None  # set to Alerts.add by main(); called as alert(kind, title, body)
        self.regime = None       # guards.Regime: size new buys by the market's mood (team desks and their twin only)
        self.guard_kind = None   # "crypto", "stocks" or "fx": which regime and time stop apply
        self.guard_links = False # refuse a new position that moves with positions already held
        self.entry_filter = None  # (symbol, market, now) -> '' or why a buy must wait; the trend rule's extra checks
        self.vwap_exit = False    # sell when the price reaches today's VWAP, if that is above the take-profit arm level (the dip rule)
        self.rule_version = None  # stamped on every new buy's notes, so a change of rules can be told apart in the results
        self.time_stop = None    # seconds a position may go nowhere before it is sold
        self.session = None      # 'stocks' or 'fx': new entries only in that kind's busy hours (sessions.py); exits are never held back
        self.regime_invert = False   # a short account: the market mood scales it the other way round (smaller when the leader is in a strong uptrend)
        self.fee_filter = False  # refuse a new position in a market too quiet to beat the fees
        self.mirror = None # another desk that takes the same team orders with the old fixed stop (see copy_in), for the stops test
        self.markets, self.error, self.thinking, self.notes = {}, "", False, {}
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS log (t REAL, action TEXT, usd REAL, price REAL, why TEXT, verdict TEXT)")
        saved = self.get("symbols", None)  # markets picked in the app win over the SYMBOLS variable
        if isinstance(saved, list) and saved and all(isinstance(x, str) and SYMBOL_OK.match(x) for x in saved):
            self.symbols = saved
        self.db.execute("CREATE TABLE IF NOT EXISTS equity (t REAL, v REAL, hold REAL)")
        for column in ("symbol TEXT DEFAULT 'BTC/USD'", "notes TEXT"):  # older desks get the new columns
            try:
                self.db.execute("ALTER TABLE log ADD COLUMN " + column)
            except sqlite3.OperationalError:
                pass

    @property
    def market(self):  # the Bitcoin market, kept for older callers
        return self.markets.get(SYMBOL)

    def get(self, k, default):
        with self.lock:  # one shared connection, many threads: take turns
            row = self.db.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, k, v):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (k, json.dumps(v)))

    def qty(self, sym):
        return self.get(pos("btc", sym), 0.0)

    def bid(self, sym):
        m = self.markets.get(sym)
        return m["bid"] if m else self.get("lastbid|" + sym, 0.0)  # after a restart, until the first fresh price

    def exposure(self):
        return sum(self.qty(s) * self.bid(s) for s in self.symbols)

    def account(self, sym=SYMBOL):
        cash = self.get("cash", START_CASH)
        return cash, self.qty(sym), cash + self.exposure()

    def risk_check(self, action, usd, now, sym=SYMBOL):
        """Plain code. The agent cannot argue with it. Returns a block reason or None."""
        m = self.markets[sym]
        cash, qty, equity = self.account(sym)
        if self.get("halted", False): return "desk is halted"
        if not market_open(sym, now): return "currency market is closed" if fx.is_fx(sym) else "stock market is closed"
        if now - m["time"] > MAX_QUOTE_AGE: return "price is stale"
        if not 0 < m["bid"] <= m["ask"] <= m["bid"] * 1.01: return "quote looks wrong"
        if not math.isfinite(usd) or usd <= 0: return "bad order size"
        if action == "SELL": return None if qty > 0 else "nothing to sell"
        if self.get("day_start", equity) - equity >= self.loss_cap(equity): return "daily loss stop"
        if now < self.get(pos("cool_until", sym), 0): return "cooling off after an exit"
        if now < self.get(pos("wait_until", sym), 0): return "waiting out the opening half hour (morning pick)"
        if usd > self.limit("max_order"): return "over max order size"
        if qty <= 0 and self.fee_filter:
            a = riskstops.atr_pct(m.get("candles"))
            cost = 2 * fee_of(sym)
            if a is not None and cost > 0 and a < guards.FEE_MOVE * cost:
                return f"too quiet to beat the fees (typical hourly move {a:.2%}, fees {cost:.2%} a round trip)"
        if qty <= 0 and (self.regime or self.guard_links):
            held = [s for s in self.symbols if s != sym and self.qty(s) > 0]
            r = self.regime.get(self.guard_kind) if self.regime else None
            if r and r["label"] == "risk-off" and len(held) >= guards.RISK_OFF_MAX and not self.regime_invert:
                strong = guards.own_strength(sym, m.get("candles"), m.get("ask"), now)
                if not strong[0]:
                    return f"market is risk-off and {len(held)} positions are already open"
                if len(held) >= guards.RISK_OFF_MAX + guards.STRONG_EXTRA:
                    return f"market is risk-off and {len(held)} positions are already open, even counting {sym.replace('/USD', '')}'s own strength"
            if self.guard_links:
                links = guards.linked(sym, held, self.markets)
                if len(links) >= guards.MAX_LINKED:
                    return "moves with positions already held (" + ", ".join(f"{h.replace('/USD', '')} {c:.2f}" for h, c in links[:3]) + ")"
        if usd * (1 + fee_of(sym)) > cash: return "not enough paper cash"
        if qty * m["bid"] + usd > equity * self.limit("max_symbol") or self.exposure() + usd > equity * self.limit("max_total"):
            return "over max exposure"
        return None

    def log(self, now, action, usd, price, why, verdict, sym, notes=None):
        self.db.execute("INSERT INTO log (t, action, usd, price, why, verdict, symbol, notes) VALUES (?,?,?,?,?,?,?,?)",
                        (now, action, usd, price, why, verdict, sym, json.dumps(notes) if notes else None))
        if verdict == "Filled on paper" and self.alert and not str(why).startswith("Manual order"):
            name = sym.replace("/USD", "")
            exit_rule = "Stop-loss" if str(why).startswith("Stop-loss") else "Take profit" if str(why).startswith("Take profit") else ""
            if exit_rule:
                self.alert("exit", f"{exit_rule}: sold {name}", f"${usd:,.0f} at {price:,.2f}. {why}")
            else:
                self.alert("fill", f"{'Bought' if action == 'BUY' else 'Sold'} {name} ${usd:,.0f}", f"At {price:,.2f}. {why}")

    def execute(self, p, now, sym=SYMBOL):
        action, usd, fee = p["action"], p["usd"], fee_of(sym)
        price, verdict, stop = 0.0, "No order", None
        if self.mirror and action in ("BUY", "SELL") and not str(p.get("why", "")).startswith("Manual order") and sym in self.markets:
            held = self.qty(sym) * self.markets[sym]["bid"]
            frac = min(1.0, usd / held) if action == "SELL" and held > 0 and isinstance(usd, (int, float)) and usd > 0 else None
            try: self.mirror.copy_in(dict(p), now, sym, self.markets[sym], frac)
            except Exception as e: print("Stops-test account problem:", sym, type(e).__name__, e)
        if action == "BUY" and self.stop_mode() == "atr" and sym in self.markets and isinstance(usd, (int, float)) and math.isfinite(usd) and usd > 0:
            stop = riskstops.stop_for(self.markets[sym].get("candles"), fee, fx.is_fx(sym), self.markets[sym].get("hourly"))
            if stop:
                k = riskstops.scale(stop, self.limit("stop_loss"))
                usd = round(usd * k, 2)
                p = dict(p, usd=usd, why=(str(p.get("why", "")) + f" · Volatility stop {stop:.1%}, size x{k:.2f}")[:400])
        if action == "BUY" and self.regime and isinstance(usd, (int, float)) and math.isfinite(usd) and usd > 0:
            r = self.regime.get(self.guard_kind)
            k = (guards.SIZE_SHORT if self.regime_invert else guards.SIZE).get(r["label"], 1.0) if r else 1.0
            note = f" · Market {r['label']}, size x{k:.2f}" if r else ""
            if r and r["label"] == "risk-off" and sym in self.markets and not self.regime_invert:   # a coin rising on its own in a weak market: treated as choppy, not risk-off
                m = self.markets[sym]
                strong = guards.own_strength(sym, m.get("candles"), m.get("ask"), now)
                if strong[0]:
                    k = guards.SIZE["choppy"]
                    note = f" · Market risk-off, but {strong[1]}: risk-off override, size x{k:.2f}"
            if k < 1:
                usd = round(usd * k, 2)
                p = dict(p, usd=usd, why=(str(p.get("why", "")) + note)[:400])
        if action in ("BUY", "SELL"):
            blocked = self.risk_check(action, usd, now, sym)
            midday_info = None
            if not blocked and action == "BUY" and self.session and self.qty(sym) <= 0 and not str(p.get("why", "")).startswith("Manual order"):
                blocked = sessions.why_not(self.session, now) or None
                if blocked and self.session == "stocks" and sessions.is_midday(now) and sym in self.markets:    # midday exception: half size, only on a volume surge above VWAP
                    ok, midday_info, miss = sessions.midday_check(self.markets[sym].get("candles"), sym, now)
                    if ok:
                        blocked = None
                        usd = round(usd * sessions.MIDDAY_SIZE, 2)
                        p = dict(p, usd=usd, why=(str(p.get("why", "")) + f" · Midday breakout (volume surge, above VWAP), size x{sessions.MIDDAY_SIZE}")[:400])
                        self.tel("midday_breakout_entries")
                    else:
                        blocked = blocked + f" (midday exception not met: {miss})"
                if blocked:
                    day = clock.day(now); s = self.get("sess_skips", {})
                    self.put("sess_skips", {"day": day, "n": (s.get("n", 0) if s.get("day") == day else 0) + 1})
                    self.tel("skipped_session")
            if not blocked and action == "BUY" and self.entry_filter:
                blocked = self.entry_filter(sym, self.markets.get(sym), now) or None
            if blocked:
                verdict = "Blocked: " + blocked
                rule = guards.rule_of(blocked) if action == "BUY" and self.guard_kind else None
                if rule and sym in self.markets:   # remember it, to see later what the price did: did the guard cost a gain or save a loss?
                    gl = self.get("guardlog", [])
                    if not any(x["sym"] == sym and x["rule"] == rule and now - x["t"] < 3600 for x in gl[-50:]):
                        gl.append({"t": now, "sym": sym, "rule": rule, "price": self.markets[sym]["ask"], "after": None})
                        self.put("guardlog", gl[-400:])
                day = clock.day(now)
                if blocked == "daily loss stop" and self.alert and self.get("loss_alert", "") != day:  # once a day, not every candle
                    self.put("loss_alert", day)
                    self.alert("risk", f"Daily loss stop reached ({sym.replace('/USD', '')} desk)", "New buys are blocked until midnight Eastern. Exit rules still run.")
            else:
                m = self.markets[sym]
                cash, btc, _ = self.account(sym)
                if action == "BUY":
                    price = m["ask"]
                    if btc <= 1e-12: self.put(pos("opened", sym), now)       # when this position began, for rules with a time limit
                    if btc <= 1e-12: self.put(pos("midday", sym), midday_info)   # set for a midday entry: the failed-breakout exit and 90-minute leash watch it
                    cash, btc = cash - usd * (1 + fee), btc + usd / price
                    self.put(pos("cost", sym), self.get(pos("cost", sym), 0.0) + usd * (1 + fee))
                    self.put(pos("peak", sym), None)  # new average price, so watch for a new high
                    if stop: self.put(pos("stop", sym), stop)   # the newest reading covers the whole position
                else:
                    price = m["bid"]
                    qty = min(btc, usd / price)
                    if btc - qty < 1e-8: qty = btc
                    usd = qty * price
                    self.put(pos("cost", sym), self.get(pos("cost", sym), 0.0) * (1 - qty / btc))
                    cash, btc = cash + usd * (1 - fee), btc - qty
                    if btc <= 0: self.put(pos("stop", sym), None)
                self.put("cash", cash); self.put(pos("btc", sym), btc)
                verdict = "Filled on paper"
        elif action != "HOLD":
            verdict = "Blocked: unknown action"
        notes = p.get("notes")
        if action == "BUY" and verdict == "Filled on paper" and getattr(self, "rule_version", None):
            notes = dict(notes or {}, rule_version=self.rule_version)   # which version of the rules opened this trade, so old and new results stay apart
        self.log(now, action, usd, price, p["why"], verdict, sym, notes)

    def rules_list(self):
        """The exit and risk rules this account trades under, in plain words, from its live settings."""
        L = self.limit
        out = []
        if self.stop_mode() == "atr":
            out.append(f"Volatility stop: sells at 2 hourly average ranges below the entry plus fees (0.4% to 8%); each buy is sized so a stop-out costs about what a {L('stop_loss'):.1%} stop would")
        else:
            out.append(f"Stop-loss: sells a position {L('stop_loss'):.1%} down after fees")
        out.append(f"Take profit: arms at +{L('take_arm'):.1%} after fees, then sells after a {L('pullback'):.1%} pullback from the high")
        if self.time_stop: out.append(f"Time stop: sells after {self.time_stop / 3600:.0f} hours if the take profit never armed")
        if self.regime and self.regime_invert: out.append(f"Market mood ({guards.NAME.get(self.guard_kind, self.guard_kind)}'s daily chart), turned around for shorts: full size when it is choppy or risk-off, new shorts at x{guards.SIZE_SHORT['trending']:.1f} size when it is in a strong uptrend")
        elif self.regime: out.append(f"Market mood ({guards.NAME.get(self.guard_kind, self.guard_kind)}'s daily chart): new buys at x0.6 size when choppy, x0.35 and at most {guards.RISK_OFF_MAX} positions open when risk-off; a market rising on its own (hourly trend up, above today's VWAP) is treated as choppy instead, up to {guards.RISK_OFF_MAX + guards.STRONG_EXTRA} positions")
        if self.guard_links: out.append(f"Correlation cap: no new position that moves with {guards.MAX_LINKED} already held (correlation {guards.LINK} or more)")
        out.append(f"Size limits: at most ${L('max_order'):,.0f} an order, {L('max_symbol'):.0%} of the account in one market, {L('max_total'):.0%} in all")
        out.append(self.loss_line())
        if self.session: out.append(f"Session filter: {sessions.describe(self.session)}" + (f" ({self.session_skips_today()} entries skipped today)" if self.session_skips_today() else ""))
        if self.session == "stocks": out.append(f"Midday exception (11:30 am-2:00 pm ET): half size, only when the last 15-minute bar's volume is {sessions.VOL_MULT}x the recent average and price is above today's VWAP; exits on a bar closing back under VWAP or the breakout bar's low, or after 90 minutes under +0.5%. {self.tel_line()}")
        if L("cool_off"): out.append(f"Cool-off: waits {L('cool_off') / 60:.0f} minutes before buying a market again after an exit")
        return out

    def score_guards(self, now=None):
        """Fill in how the price moved in the 4 hours after each guard block."""
        now = now or time.time()
        gl, changed = self.get("guardlog", []), False
        for x in gl:
            if x["after"] is None and now - x["t"] >= guards.FOLLOW:
                bid = (self.markets.get(x["sym"]) or {}).get("bid")
                if bid: x["after"] = bid / x["price"] - 1; changed = True
                elif now - x["t"] > 3 * 86400: x["after"] = 0.0; x["lost"] = True; changed = True
        if changed:
            with self.lock: self.put("guardlog", gl); self.db.commit()

    def regime_view(self):
        """The market's mood for this desk, for the Desk page; None where the guard is off or not yet read."""
        r = self.regime.get(self.guard_kind) if self.regime else None
        return dict(r, size=(guards.SIZE_SHORT if self.regime_invert else guards.SIZE)[r["label"]]) if r else None

    def stop_mode(self):
        """'atr' (stop set from the market's own movement, orders sized to match) or 'fixed' (one stop_loss for everything)."""
        return "atr" if self.get("stop_mode", "fixed") == "atr" else "fixed"

    def stop_pct(self, sym=SYMBOL):
        """The loss after fees at which the open position is sold."""
        v = self.get(pos("stop", sym), None)
        return v if self.stop_mode() == "atr" and isinstance(v, (int, float)) and v > 0 else self.limit("stop_loss")

    def copy_in(self, p, now, sym, market, frac=None):
        """Take an order the team gave another desk, as it was before any volatility sizing. A sell is the same share of this
        desk's own position, so 'sell all' there is 'sell all' here."""
        with self.lock:
            if sym not in self.symbols: self.add_symbol(sym)
            self.markets[sym] = market
            if self.get("born", None) is None: self.put("born", now)
            if p["action"] == "SELL" and frac is not None:
                p = dict(p, usd=frac * self.qty(sym) * market["bid"])
            self.execute(p, now, sym)
            self.db.commit()

    def gain(self, sym=SYMBOL):
        """Open position's profit or loss as a share of what it cost, if sold now."""
        m, btc, cost = self.markets.get(sym), self.qty(sym), self.get(pos("cost", sym), 0.0)
        return btc * m["bid"] * (1 - fee_of(sym)) / cost - 1 if m and btc > 0 and cost > 0 else None

    def risk(self, sym=SYMBOL):
        """How close each limit is, for the Risk meter. 'used' and 'limit' are in the same units, so used / limit is how full it is."""
        cash, qty, equity = self.account(sym)
        eq = equity if equity > 0 else 1.0
        out = {"total": {"used": self.exposure() / eq, "limit": self.limit("max_total")},
               "symbol": {"used": qty * self.bid(sym) / eq, "limit": self.limit("max_symbol")},
               "loss": {"used": max(0.0, self.get("day_start", equity) - equity), "limit": self.loss_cap(equity)}}
        gain = self.gain(sym)
        if gain is not None: out["stop"] = {"used": max(0.0, -gain), "limit": self.stop_pct(sym), "gain": gain}
        return out

    def manual(self, sym, side, usd, now=None):
        """An order from the person at the keyboard. It goes through exactly the same risk gate as the bots' orders. Returns {error, verdict, price}."""
        now = now or time.time()
        side = str(side).upper()
        try:
            usd = float(usd)
        except (TypeError, ValueError):
            return {"error": "That amount is not a number."}
        with self.lock:
            if sym not in self.symbols: return {"error": "That market is not on this desk."}
            if sym not in self.markets: return {"error": "No price for that market yet."}
            if side not in ("BUY", "SELL"): return {"error": "Choose buy or sell."}
            held = self.qty(sym) * self.markets[sym]["bid"]
            if side == "SELL" and held > 0: usd = min(usd, held)  # never ask to sell more than is held; with nothing held the gate says so
            self.execute({"action": side, "usd": usd, "why": "Manual order by you"}, now, sym)
            row = self.db.execute("SELECT verdict, price, usd FROM log ORDER BY rowid DESC LIMIT 1").fetchone()
            self.db.commit()
        return {"error": "", "verdict": row[0], "price": row[1], "usd": row[2]}

    def levels(self, sym=SYMBOL):
        """Prices where the exit rules would act on the open position, worked out the same way check_exits does. None when flat."""
        btc, cost = self.qty(sym), self.get(pos("cost", sym), 0.0)
        if btc <= 0 or cost <= 0: return None
        per = btc * (1 - fee_of(sym))  # what a sale returns per unit of price, after the fee
        even, peak = cost / per, self.get(pos("peak", sym), None)
        out = {"even": even, "stop": cost * (1 - self.stop_pct(sym)) / per, "arm": cost * (1 + self.limit("take_arm")) / per}
        if peak: out["exit"] = max(peak * (1 - self.limit("pullback")), even)  # the trailing sell only fires above break-even
        return out

    def at_vwap(self, sym, m, now):
        """True when today's VWAP sits above the take-profit arm level and the price has reached it (a dip bought well under VWAP sells there)."""
        lv = self.levels(sym)
        vw = setupveto.vwap_today(m.get("candles"), sym, now) if m.get("candles") and lv else None
        return bool(vw and vw >= lv["arm"] and m["bid"] >= vw)

    def check_exits(self, now, sym=SYMBOL):
        """Plain code, every price check, no agent involved. Runs even while halted."""
        m, gain = self.markets[sym], self.gain(sym)
        if gain is None:
            return self.put(pos("peak", sym), None)
        if now - m["time"] > MAX_QUOTE_AGE or not 0 < m["bid"] <= m["ask"] <= m["bid"] * 1.01:
            return  # never act on a stale or broken price
        if not market_open(sym, now):
            return  # nothing can be sold while the stock or currency market is shut
        peak = self.get(pos("peak", sym), None)
        why = None
        stop = self.stop_pct(sym)
        if gain <= -stop:
            why = f"Stop-loss: position down {-gain:.2%} after fees" + (f" (volatility stop {stop:.1%})." if stop != self.limit("stop_loss") else ".")
        elif self.get(pos("midday", sym), None) and (mx := sessions.midday_exit(self.get(pos("midday", sym), None), m.get("candles"), sym, self.get(pos("opened", sym), now), gain, now)):
            why = mx
            self.tel("midday_failed_breakout_exits")
        elif self.vwap_exit and self.at_vwap(sym, m, now):
            why = f"Take profit: price reached today's VWAP, locking in {gain:.2%} after fees."
        elif peak or gain >= self.limit("take_arm"):
            peak = max(peak or 0, m["bid"])
            self.put(pos("peak", sym), peak)
            # the gain > 0 check leaves a gap down below break-even to the stop-loss
            if m["bid"] <= peak * (1 - self.limit("pullback")) and gain > 0:
                why = f"Take profit: price turned down from {peak:,.2f}, locking in {gain:.2%} after fees."
        elif self.time_stop:
            opened = self.get(pos("opened", sym), None)
            if opened and now - opened >= self.time_stop:
                why = f"Time stop: held {(now - opened) / 3600:.0f} hours without reaching the profit target ({gain:+.2%} after fees)."
        if not why: return
        cash, btc, _ = self.account(sym)
        usd = btc * m["bid"]
        for k, v in (("cash", cash + usd * (1 - fee_of(sym))), (pos("btc", sym), 0.0), (pos("cost", sym), 0.0),
                     (pos("peak", sym), None), (pos("stop", sym), None), (pos("midday", sym), None), (pos("cool_until", sym), now + self.limit("cool_off"))):
            self.put(k, v)
        self.log(now, "SELL", usd, m["bid"], why, "Filled on paper", sym)

    def propose(self, closes, held, sym, trigger=None):
        try:
            names = inspect.signature(self.agent).parameters
        except (TypeError, ValueError):
            names = {}
        extra = {"trigger": trigger} if trigger and "trigger" in names else {}
        m = self.markets.get(sym) or {}
        if "volumes" in names:                                  # trading volume per candle, lined up with the closes (None where the feed gave none)
            v = m.get("vols") or []
            extra["volumes"] = v[-len(closes):] if len(v) >= len(closes) else None
        if "candles" in names: extra["candles"] = (m.get("candles") or [])[-len(closes):]   # the same candles with highs, lows and volume
        if "times" in names: extra["times"] = [t for t, _ in (m.get("bars") or [])][-len(closes):]
        if "entry" in names:                                    # average cost per unit of the open position, fees included
            q = self.qty(sym)
            extra["entry"] = self.get(pos("cost", sym), 0.0) / q if q > 0 else None
        if "age" in names:
            opened = self.get(pos("opened", sym), None)
            extra["age"] = (m.get("time") or time.time()) - opened if opened and self.qty(sym) > 0 else None   # measured on the quote clock
        return self.agent(closes, held, symbol=sym, **extra) if "symbol" in names else self.agent(closes, held, **extra)

    def tick(self, market, now=None):
        given, now = now, now or time.time()
        sym = market.get("symbol", SYMBOL)
        with self.lock:
            self.markets[sym] = market
            self.put("lastbid|" + sym, market["bid"])
            equity = self.account(sym)[2]
            day = clock.day(now)
            if self.get("day", "") != day:
                self.put("day", day); self.put("day_start", equity)
            if sym == self.symbols[0] and self.get("base", None) is None and market["bid"] > 0:
                self.put("base", [market["bid"], equity])  # for "vs holding" the first symbol
            self.check_exits(now, sym)
            if now - self.get("eq_t", 0) >= 300:  # a point on the equity curve, with what holding the first symbol would be worth
                base = self.get("base", None)
                m0 = self.markets.get(self.symbols[0])
                hold = base[1] * m0["bid"] / base[0] if base and m0 else None
                self.db.execute("INSERT INTO equity VALUES (?,?,?)", (now, self.account(sym)[2], hold))
                self.put("eq_t", now)
            bars = market["bars"]
            due = len(bars) >= 32 and not self.get("halted", False) and bars[-1][0] != self.get(pos("last_bar", sym), 0)
            if due:
                self.put(pos("last_bar", sym), bars[-1][0])  # one decision per candle
                closes = [c for _, c in bars]
                held = self.qty(sym) * market["bid"]
            self.db.commit()
        if not due: return
        with self.decide_lock:
            self.thinking = True
            try:
                proposal = self.propose(closes, held, sym)  # outside the lock so Halt always works
            except Exception as e:
                proposal = {"action": "HOLD", "usd": 0, "why": f"Agent failed: {type(e).__name__}"}
            finally:
                self.thinking = False
            with self.lock:
                self.execute(proposal, given or time.time(), sym)
                self.db.commit()

    REACT_GAP = 1800.0   # at most one news-triggered decision per market per half hour
    REACT_DAY = 6        # and this many a day for the whole desk

    def react(self, sym, headline, now=None):
        """A decision between candles because a headline just broke. Same team, same risk gate, same exit rules; it only changes when the team looks.
        Returns True if a decision was made."""
        now = now or time.time()
        day = clock.day(now)
        if not self.decide_lock.acquire(blocking=False): return False  # a decision is already under way; the next headline can ask again
        try:
            with self.lock:
                m = self.markets.get(sym)
                if (m is None or len(m.get("bars", [])) < 32 or self.get("halted", False) or not market_open(sym, now)
                        or now - m.get("time", 0) > MAX_QUOTE_AGE): return False
                if now - self.get(pos("react_t", sym), 0) < self.REACT_GAP: return False
                used = self.get("react_day", [day, 0])
                if used[0] != day: used = [day, 0]
                if used[1] >= self.REACT_DAY: return False
                self.put("react_day", [day, used[1] + 1]); self.put(pos("react_t", sym), now); self.db.commit()  # counted before the call, so a failing model cannot loop
                closes, held = [c for _, c in m["bars"]], self.qty(sym) * m["bid"]
            self.thinking = True
            try:
                proposal = self.propose(closes, held, sym, trigger=headline)
            except Exception as e:
                proposal = {"action": "HOLD", "usd": 0, "why": f"Agent failed: {type(e).__name__}"}
            finally:
                self.thinking = False
            proposal = dict(proposal, why=("Breaking news: " + str(headline)[:120] + " · " + str(proposal.get("why", "")))[:400])
            with self.lock:
                self.execute(proposal, now, sym)
                self.db.commit()
        finally:
            self.decide_lock.release()
        return True

    def counts(self, t0, t1=None):
        """Decision numbers since t0 for the daily recap. Manual orders are the person's, not the team's."""
        t1 = t1 or time.time()
        with self.lock:
            q = lambda extra: self.db.execute("SELECT COUNT(*) FROM log WHERE t >= ? AND t < ? AND why NOT LIKE 'Manual order%'" + extra, (t0, t1)).fetchone()[0]
            return {"decisions": q(""), "filled": q(" AND verdict = 'Filled on paper' AND action != 'HOLD'"), "blocked": q(" AND verdict LIKE 'Blocked%'"),
                    "news": q(" AND why LIKE 'Breaking news:%'")}

    def stats(self, sym=None):
        """Round trips, the numbers for them, and the equity curve. sym limits the trips to one market."""
        with self.lock:
            rows = [dict(zip(("t", "action", "usd", "price", "why", "verdict", "symbol", "notes"), r)) for r in
                    self.db.execute("SELECT t, action, usd, price, why, verdict, symbol, notes FROM log ORDER BY t").fetchall()]
            curve = self.db.execute("SELECT t, v, hold FROM equity ORDER BY t").fetchall()
        for r in rows:
            try: r["notes"] = json.loads(r["notes"]) if r["notes"] else None
            except ValueError: r["notes"] = None
        trips = stats.round_trips(rows, fee_of)
        if sym: trips = [t for t in trips if t["symbol"] == sym]
        return {"summary": stats.summary(trips), "trips": list(reversed(trips))[:8],
                "curve": stats.thin([(t, v) for t, v, _ in curve]), "hold": stats.thin([(t, h) for t, _, h in curve if h]),
                "drawdown": stats.drawdown([(t, v) for t, v, _ in curve]), "since": curve[0][0] if curve else None}

    def calendar(self):
        """Every closed round trip, newest last, for the Calendar page: when it closed, which market, how it ended, what it made after fees."""
        with self.lock:
            rows = [dict(zip(("t", "action", "usd", "price", "why", "verdict", "symbol"), r)) for r in
                    self.db.execute("SELECT t, action, usd, price, why, verdict, symbol FROM log ORDER BY t").fetchall()]
        trips = stats.round_trips(rows, fee_of)
        return [{"t": t["t1"], "symbol": t["symbol"], "pnl": round(t["pnl"], 2), "ret": round(t["ret"], 5), "exit": t["exit"], "staked": round(t["basis"], 2), "opened": t["t0"]} for t in trips][-3000:]

    def trips_between(self, t0, t1):
        """Round trips that closed in [t0, t1), with what started them and how long they were held, for the Journal recap."""
        with self.lock:
            rows = [dict(zip(("t", "action", "usd", "price", "why", "verdict", "symbol", "notes"), r)) for r in
                    self.db.execute("SELECT t, action, usd, price, why, verdict, symbol, notes FROM log WHERE t < ? ORDER BY t", (t1,)).fetchall()]
        for r in rows:
            try: r["notes"] = json.loads(r["notes"]) if r["notes"] else None
            except ValueError: r["notes"] = None
        return [t for t in stats.round_trips(rows, fee_of) if t0 <= t["t1"] < t1]

    def window(self, t0):
        """Equity points and closed-trade numbers since t0, for the scoreboard."""
        with self.lock:
            eq = self.db.execute("SELECT t, v, hold FROM equity WHERE t >= ? ORDER BY t", (t0,)).fetchall()
            rows = [dict(zip(("t", "action", "usd", "price", "why", "verdict", "symbol"), r)) for r in
                    self.db.execute("SELECT t, action, usd, price, why, verdict, symbol FROM log WHERE t >= ? ORDER BY t", (t0,)).fetchall()]
        return {"eq": eq, "summary": stats.summary(stats.round_trips(rows, fee_of))}

    COLUMNS = ("t", "action", "usd", "price", "why", "verdict", "symbol")

    def recent(self, n=20):
        with self.lock:
            rows = self.db.execute("SELECT " + ", ".join(self.COLUMNS) + " FROM log WHERE action != 'HOLD' ORDER BY t DESC LIMIT ?", (n,)).fetchall()
        return [dict(zip(self.COLUMNS, r)) for r in rows]

    def add_symbol(self, sym):
        with self.lock:
            self.symbols = self.symbols + [sym]
            self.put("symbols", self.symbols); self.db.commit()

    def remove_symbol(self, sym):
        with self.lock:
            self.symbols = [s for s in self.symbols if s != sym]
            self.markets.pop(sym, None)
            self.put("symbols", self.symbols); self.db.commit()

    def loss_cap(self, equity=None):
        """Dollars the account may lose in a day before new buys stop: the daily-loss percent of the day's starting balance, so the same rule scales from $10k to $100k."""
        if equity is None: equity = self.account()[2]
        return self.limit("daily_loss_pct") * self.get("day_start", equity)

    def loss_line(self):
        return f"Daily loss stop: {self.limit('daily_loss_pct'):.1%} of the day's starting balance (${self.loss_cap():,.0f} today); no new buys after that, exits still run"

    def tel(self, name, n=1):
        """Running session counters for the freeze: skipped_session, midday_breakout_entries, midday_failed_breakout_exits."""
        t = dict(self.get("sess_tel", {})); t[name] = t.get(name, 0) + n; self.put("sess_tel", t)

    def tel_line(self):
        t = self.get("sess_tel", {})
        return f"Midday: {t.get('midday_breakout_entries', 0)} breakout entries, {t.get('midday_failed_breakout_exits', 0)} failed-breakout exits, {t.get('skipped_session', 0)} entries skipped by session in total"

    def session_skips_today(self):
        s = self.get("sess_skips", {})
        return s.get("n", 0) if s.get("day") == clock.day(time.time()) else 0

    def limit(self, name):
        default, lo, hi = LIMITS[name]
        v = self.get("limits", {}).get(name)
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and lo <= v <= hi else default

    def limits(self):
        return {n: {"value": self.limit(n), "default": d, "min": lo, "max": hi} for n, (d, lo, hi) in LIMITS.items()}

    def set_limits(self, values):
        """All or nothing. Returns an error message, or "" when saved."""
        if not isinstance(values, dict) or not values: return "Nothing to save."
        for n, v in values.items():
            if n not in LIMITS: return "Unknown setting."
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v): return "Enter numbers only."
            if not LIMITS[n][1] <= v <= LIMITS[n][2]: return f"{n.replace('_', ' ').capitalize()} must be between {LIMITS[n][1]:g} and {LIMITS[n][2]:g}."
        with self.lock:
            self.put("limits", {**self.get("limits", {}), **values}); self.db.commit()
        return ""

    def set_halt(self, value):
        with self.lock:
            self.put("halted", bool(value)); self.db.commit()

    def chat(self, sym, n=8):
        """The latest decisions on one market with what each bot said, for the Team chat card."""
        out = []
        for r in self.db.execute("SELECT t, action, usd, price, why, verdict, notes FROM log WHERE symbol=? ORDER BY t DESC LIMIT ?", (sym, n)).fetchall():
            try: notes = json.loads(r[6]) if r[6] else None
            except ValueError: notes = None
            out.append({"t": r[0], "action": r[1], "usd": r[2], "price": r[3], "why": r[4], "verdict": r[5], "notes": notes if isinstance(notes, dict) else None})
        return out

    def daily(self, now=None):
        """What the team did since midnight New York time, across every market: decisions made, orders filled, orders the gate blocked. Manual orders are not the team's and are left out."""
        now = now or time.time()
        t0 = clock.midnight(now)
        q = lambda extra: self.db.execute("SELECT COUNT(*) FROM log WHERE t >= ? AND why NOT LIKE 'Manual order%'" + extra, (t0,)).fetchone()[0]
        return {"decisions": q(""), "filled": q(" AND verdict = 'Filled on paper' AND action != 'HOLD'"), "blocked": q(" AND verdict LIKE 'Blocked%'")}

    def snapshot(self, sym=None):
        sym = sym if sym in self.symbols else self.symbols[0]
        with self.lock:
            cash, btc, equity = self.account(sym)
            rows = self.db.execute("SELECT " + ", ".join(self.COLUMNS) + " FROM log ORDER BY t DESC LIMIT 40").fetchall()
            m, now = self.markets.get(sym), time.time()
            base, btc_m = self.get("base", None), self.markets.get(self.symbols[0])
            ready = bool(self.markets)
            return {"thinking": self.thinking, "symbol": sym,
                    "symbols": [{"symbol": s, "bid": self.bid(s) or None, "value": self.qty(s) * self.bid(s),
                                 "gain": self.gain(s), "ready": s in self.markets,
                                 "open": market_open(s, now),
                                 "note": self.notes.get(s, "")} for s in self.symbols],
                    "open": market_open(sym, now),
                    "exits": {"stop": self.limit("stop_loss"), "arm": self.limit("take_arm"), "pullback": self.limit("pullback"), "gain": self.gain(sym),
                              "watching": bool(self.get(pos("peak", sym), None)),
                              "cooling": max(0, self.get(pos("cool_until", sym), 0) - now)},
                    "hold_symbol": self.symbols[0], "vs_hold": equity / base[1] - btc_m["bid"] / base[0] if btc_m and base else None,
                    "candles": m.get("candles", []) if m else [],
                    "levels": self.levels(sym), "risk": self.risk(sym),
                    "fills": [{"t": r[0], "side": r[1], "price": r[3]} for r in rows if r[5] == "Filled on paper" and r[3] and r[6] == sym][:20],
                    "agent": self.name, "halted": self.get("halted", False), "error": self.error,
                    "ready": m is not None, "equity": equity if ready else None, "cash": cash, "btc": btc,
                    "today": equity - self.get("day_start", equity) if ready else None,
                    "open_pnl": btc * m["bid"] - self.get(pos("cost", sym), 0.0) if m else None,
                    "exposure": self.exposure() / equity if ready else 0, "max_exposure": self.limit("max_total"),
                    "loss_stop": self.loss_cap(), "loss_pct": self.limit("daily_loss_pct"), "bid": m["bid"] if m else None,
                    "age": now - m["time"] if m else None,
                    "bars": m["bars"][-96:] if m else [],
                    "log": [dict(zip(self.COLUMNS, r)) for r in rows],
                    "chat": self.chat(sym), "daily": self.daily(now), "regime": self.regime_view()}


refresh_now = threading.Event()


MAX_MARKETS = 25   # per desk; prices come in one batch per desk every 15 seconds (fetch_markets), well inside Alpaca's free 200 requests a minute


def add_market(desks, text):
    """Start watching a market. Returns an error message, or "" when added."""
    sym = str(text).strip().upper()
    if not SYMBOL_OK.match(sym): return "Use a ticker like NVDA, a crypto pair like SOL/USD, or a currency pair like EUR_USD."
    desk = desks.get("crypto") if is_crypto(sym) else desks.get("forex") if fx.is_fx(sym) else desks.get("stocks")
    if desk is None: return "There is no desk for that kind of market."
    if sym in desk.symbols: return "Already watching " + sym + "."
    if len(desk.symbols) >= MAX_MARKETS: return f"At most {MAX_MARKETS} markets per desk. Remove one first."
    if can_price(sym):  # without the keys a stock or currency can't be checked yet
        try:
            fetch_market(sym)
        except Exception:
            return f"Could not get prices for {sym}. Check the spelling and try again."
    desk.add_symbol(sym)
    return ""


def remove_market(desks, text):
    sym = str(text).strip().upper()
    desk = next((d for d in desks.values() if sym in d.symbols), None)
    if desk is None: return "Not on the list."
    if sym == desk.symbols[0]: return sym + " is the benchmark for its desk, so it stays."
    if desk.qty(sym) > 0: return "You hold " + sym + " right now. Remove it after the position is closed."
    desk.remove_symbol(sym)
    return ""


def serve(desks, port, watch=None, password=None, host="127.0.0.1", team=None, alerts=None, replays=None, leaders=None, feed=None, predict=None, shadows=None, lock=None, autopilot=None, spikes=None, missed=None, dips=None, shorts=None, copier=None, audit=None, micro=None, trial=None, heat=None, tshort=None, scout=None, jrecap=None, scalper=None, results=None, books=None, setupdesks=None, cmoves=None):
    desks = desks if isinstance(desks, dict) else {"crypto": desks}  # name -> Desk; the first is the default page
    secret = hashlib.sha256(("desk|" + (os.environ.get("SESSION_SECRET") or password or "")).encode()).digest()
    fails = {}  # client address -> times of recent wrong passwords
    gate = botbrief.Gate()   # bots' brief keys: guessing and flooding are turned away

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

        def stale_cookie(self):
            """A desk cookie the server will not accept (signed before a secret changed, expired, or mangled): the headers that clear it."""
            try: has = "desk" in SimpleCookie(self.headers.get("Cookie", ""))
            except Exception: has = False
            return [("Set-Cookie", "desk=; Path=/; Max-Age=0")] if has and not self.authed() else []

        def login_page(self, code=200, note=""):
            self.send(code, (LOGIN_PAGE % (f"<p role='alert'>{note}</p>" if note else "")).encode(), "text/html; charset=utf-8", headers=self.stale_cookie())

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

        def addr(self):
            return (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[-1].strip()

        def bot_of(self, given):
            """The bot whose brief key this is, or None (and the address is counted toward a lockout)."""
            if gate.blocked(self.addr()): return None
            label = botbrief.who(os.environ, given)
            if not label: gate.failed(self.addr()); time.sleep(0.5)
            return label

        def bot_brief(self, label, text):
            if not team: return "The team is not running."
            if not text.strip(): return "Nothing to send."
            if gate.too_soon(label): return "This bot sent an update less than a minute ago."
            team.set_brief(text, source=label)
            print(f"Brief received from the {label} bot ({len(text)} characters).")
            return ""

        def do_GET(self):
            if self.path == "/healthz":
                return self.send(200, b"ok", "text/plain")
            if urllib.parse.urlsplit(self.path).path == "/brief/post":   # a bot's one-box page: needs its brief key, not the password
                key = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("key", [""])[0]
                label = self.bot_of(key)
                if not label: return self.send(404, b"Not found", "text/plain")
                return self.send(200, botbrief.page(label, key).encode(), "text/html; charset=utf-8", headers=[("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer")])
            if self.path in FILES:
                name, kind = FILES[self.path]
                return self.send(200, (HERE / "static" / name).read_bytes(), kind)
            here = urllib.parse.urlsplit(self.path).path             # /login?x=1 is /login
            if here == "/login":
                return self.send(303, b"", headers=[("Location", "/")]) if self.authed() else self.login_page()
            if here == "/logout":
                return self.send(303, b"", headers=[("Location", "/login"), ("Set-Cookie", "desk=; Path=/; Max-Age=0")])
            if not self.authed():
                return self.send(303, b"", headers=[("Location", "/login"), *self.stale_cookie()]) if self.path == "/" else self.send(401, b"{}", headers=self.stale_cookie())
            if self.path == "/":
                self.send(200, (HERE / "static" / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif urllib.parse.urlsplit(self.path).path == "/api/state":
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                desk = desks.get(q.get("d", [""])[0]) or next(iter(desks.values()))
                snap = desk.snapshot(q.get("s", [""])[0])
                snap["desks"] = list(desks)
                if team: snap["agent"] = team.label()
                self.send(200, json.dumps(snap).encode())
            elif self.path == "/api/team" and team:
                self.send(200, json.dumps(team.snapshot()).encode())
            elif self.path == "/api/alerts" and alerts:
                self.send(200, json.dumps(alerts.snapshot()).encode())
            elif self.path.startswith("/api/scoreboard") and shadows:
                name = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("d", ["crypto"])[0]
                if name not in desks or name not in shadows: return self.send(404, b"{}")
                self.send(200, json.dumps(scoreboard.board(desks[name], shadows[name], time.time(), (spikes or {}).get(name), (dips or {}).get(name), (shorts or {}).get(name),
                                     ([("Setup rule + veto", setupdesks[name])] if setupdesks and name in setupdesks else []) + ([("Copy longs", copier.desks["long"]), ("Copy shorts", copier.desks["short"])] if copier and name == "crypto" else [("Team shorts", tshort)] if tshort and name == "stocks" else []) or None,
                                     stops=desks[name].mirror) | {"setupveto": setupdesks[name].agent.view() if setupdesks and name in setupdesks else None}).encode())
            elif self.path.startswith("/api/decisions"):
                name = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("d", ["crypto"])[0]
                if name not in desks: return self.send(404, b"{}")
                self.send(200, json.dumps(decisions.card(desks[name], time.time())).encode())
            elif self.path == "/api/missed":
                self.send(200, json.dumps(missed.view() if missed else {"latest": None, "ten": None}).encode())
            elif self.path == "/api/quickscore":
                self.send(200, json.dumps(predict.quick_score() if predict else {"rows": [], "total": None, "verdict": ""}).encode())
            elif urllib.parse.urlsplit(self.path).path == "/api/calendar":
                name = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("d", [next(iter(desks))])[0]
                if name not in desks: return self.send(404, b"{}")
                tw = desks[name].mirror
                self.send(200, json.dumps({"trips": desks[name].calendar(), "quick": predict.book.calendar() if predict else [],
                                           "fixed": tw.calendar() if tw else [], "test_since": tw.get("born", None) if tw else None}).encode())
            elif self.path == "/api/autopilot" and autopilot:
                self.send(200, json.dumps(autopilot.snapshot()).encode())
            elif self.path == "/api/lock" and lock:
                self.send(200, json.dumps(lock.status()).encode())
            elif urllib.parse.urlsplit(self.path).path == "/api/predict/history" and predict:
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                self.send(200, json.dumps(predict.history(str(q.get("id", [""])[0])[:40], str(q.get("r", ["1d"])[0])[:8])).encode())
            elif urllib.parse.urlsplit(self.path).path == "/api/predict/trades" and predict:
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                rows = predict.trades(str(q.get("rule", ["all"])[0]).lower()[:12])
                if str(q.get("format", ["json"])[0]).lower() == "csv":
                    buf = io.StringIO(); w = csv.DictWriter(buf, fieldnames=predict.TRADE_FIELDS); w.writeheader()
                    for r in rows: w.writerow({k: ("'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v) for k, v in r.items()})   # a spreadsheet must never run a market's text as a formula
                    name = "paperdesk-trades-" + time.strftime("%Y%m%d", time.gmtime()) + ".csv"
                    self.send(200, buf.getvalue().encode(), "text/csv; charset=utf-8", headers=[("Content-Disposition", f'attachment; filename="{name}"'), ("Cache-Control", "no-store")])
                else:
                    self.send(200, json.dumps({"timezone": "America/New_York", "fields": list(predict.TRADE_FIELDS), "trades": rows}).encode(), headers=[("Cache-Control", "no-store")])
            elif self.path == "/api/feeds" and predict and predict.feeds:
                self.send(200, json.dumps({"feeds": predict.feeds.health()}).encode(), headers=[("Cache-Control", "no-store")])
            elif self.path == "/api/predict" and predict:
                self.send(200, json.dumps(predict.snapshot()).encode())
            elif self.path == "/api/news" and feed:
                self.send(200, json.dumps({**feed.snapshot(), "bot_on": bool(team and team.is_on("news")), "configured": bool(team and team.configured()),
                                             "audit": audit.report() if audit else None}).encode())
            elif self.path == "/api/trial" and trial:
                self.send(200, json.dumps(trial.report()).encode())
            elif self.path == "/api/heatmap" and heat:
                added = {m["symbol"] for m in (autopilot.get("team_markets", []) + autopilot.get("coin_markets", []))} if autopilot else set()
                self.send(200, json.dumps(heat.tiles(desks, added)).encode())
            elif self.path == "/api/scalp" and scalper:
                self.send(200, json.dumps(scalper.view()).encode())
            elif self.path == "/api/journalrecap" and jrecap:
                self.send(200, json.dumps(jrecap.view()).encode())
            elif self.path == "/api/brief" and team:
                self.send(200, json.dumps(team.brief_view()).encode())
            elif self.path == "/api/accounts" and books:
                self.send(200, json.dumps(books()).encode())
            elif self.path == "/api/cryptomoves":
                self.send(200, json.dumps({"moves": cmoves.view() if cmoves else None,
                                           "guards": {k: guards.block_report(d.get("guardlog", [])) for k, d in desks.items() if d.guard_kind}}).encode())
            elif self.path == "/api/breakdown" and results:
                self.send(200, json.dumps(results()).encode())
            elif self.path == "/api/shortscout" and scout:
                self.send(200, json.dumps(scout.view()).encode())
            elif self.path == "/api/micro" and micro:
                self.send(200, json.dumps(micro.view()).encode())
            elif self.path == "/api/leaders" and leaders:
                self.send(200, json.dumps(leaders.snapshot()).encode())
            elif self.path == "/api/replay" and replays:
                self.send(200, json.dumps(replays.snapshot()).encode())
            elif urllib.parse.urlsplit(self.path).path == "/api/stats":
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                d = desks.get(q.get("d", [""])[0]) or next(iter(desks.values()))
                sym = q.get("s", [""])[0]
                self.send(200, json.dumps(d.stats(sym if sym in d.symbols else None)).encode())
            elif self.path == "/api/limits":
                first = next(iter(desks.values()))
                self.send(200, json.dumps({"limits": first.limits(), "symbols": {k: d.symbols for k, d in desks.items()}}).encode())
            elif self.path == "/api/watch" and watch:
                self.send(200, json.dumps({**watch.snapshot(), "copy_rule": copier.view() if copier else None}).encode())
            elif urllib.parse.urlsplit(self.path).path == "/api/candles":
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                r, sym = q.get("r", [""])[0], q.get("s", [SYMBOL])[0]
                if r not in RANGES or not any(sym in d.symbols for d in desks.values()) or not can_price(sym):
                    return self.send(404, b"[]")  # only symbols the desks watch, so nothing else reaches the price feed
                try:
                    self.send(200, json.dumps(fetch_candles(r, sym)).encode())
                except Exception as e:
                    print("Chart data problem:", e)
                    self.send(502, b"[]")
            else:
                self.send(404, b"{}")

        def do_POST(self):
            if urllib.parse.urlsplit(self.path).path == "/login":
                return self.login()
            if self.path in ("/brief/post", "/api/brief/push"):        # bots: their brief key only, never the password
                try:
                    size = int(self.headers.get("Content-Length", 0))
                    if not 0 < size <= botbrief.MAX_BODY * 3: raise ValueError
                    raw = self.rfile.read(size).decode("utf-8", "replace")
                except ValueError:
                    return self.send(400, b'{"error":"Bad request."}')
                if self.path == "/brief/post":
                    form = urllib.parse.parse_qs(raw)
                    key, text = form.get("key", [""])[0], form.get("text", [""])[0]
                else:
                    auth = self.headers.get("Authorization", "")
                    key = auth[7:] if auth.lower().startswith("bearer ") else self.headers.get("X-Brief-Key", "")
                    try: body = json.loads(raw)
                    except ValueError: body = None
                    text = body.get("text", "") if isinstance(body, dict) else raw
                label = self.bot_of(key)
                if not label: return self.send(404, b"Not found", "text/plain")
                err = self.bot_brief(label, str(text)[:botbrief.MAX_BODY])
                if self.path == "/brief/post":
                    return self.send(200 if not err else 429, botbrief.page(label, key, err or "Sent. The team will read it on its next look at each market.").encode(),
                                     "text/html; charset=utf-8", headers=[("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer")])
                return self.send(200 if not err else 429, json.dumps({"ok": not err, "error": err, "source": label}).encode())
            if not self.authed():
                return self.send(401, b"{}")
            # custom header stops other websites from posting to the desk
            if self.headers.get("X-Desk") != "1":
                return self.send(403, b"{}")
            if self.path in ("/api/watch", "/api/analyze") and watch:
                return self.watch_post()
            if self.path == "/api/team" and team:
                return self.team_post()
            if self.path == "/api/limits":
                return self.limits_post()
            if self.path == "/api/markets":
                return self.markets_post()
            if self.path == "/api/picks" and team:
                return self.picks_post()
            if self.path == "/api/alerts" and alerts:
                return self.alerts_post()
            if self.path == "/api/lock" and lock:
                return self.lock_post()
            if self.path == "/api/autopilot" and autopilot:
                return self.autopilot_post()
            if self.path == "/api/scalp" and scalper:
                try:
                    size = int(self.headers.get("Content-Length", 0))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 200 else {}
                    if not isinstance(body, dict) or "on" not in body: raise ValueError
                except ValueError: return self.send(400, b'{"error":"Bad request."}')
                scalper.set_on(bool(body["on"]))
                return self.send(200, json.dumps({"error": "", **scalper.view()}).encode())
            if self.path == "/api/brief" and team:
                try:
                    size = int(self.headers.get("Content-Length", 0))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 20_000 else {}
                    if not isinstance(body, dict) or not isinstance(body.get("text", ""), str): raise ValueError
                except ValueError: return self.send(400, b'{"error":"Bad request."}')
                return self.send(200, json.dumps(team.set_brief(body.get("text", ""))).encode())
            if self.path == "/api/stopmode":
                try:
                    size = int(self.headers.get("Content-Length", 0))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 200 else {}
                    if not isinstance(body, dict) or body.get("d") not in desks or body.get("mode") not in ("atr", "fixed"): raise ValueError
                except ValueError: return self.send(400, b'{"error":"Bad request."}')
                d = desks[body["d"]]
                with d.lock:
                    d.put("stop_mode", body["mode"]); d.db.commit()
                return self.send(200, json.dumps({"error": "", "mode": d.stop_mode()}).encode())
            if self.path == "/api/journalrecap" and jrecap:
                try: r = jrecap.write()
                except Exception as e: return self.send(200, json.dumps({"error": f"The recap did not run: {type(e).__name__}"}).encode())
                return self.send(200, json.dumps({"error": "", **jrecap.view()}).encode())
            if self.path == "/api/newsfilter" and audit:
                try:
                    size = int(self.headers.get("Content-Length", 0))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 300 else {}
                    if not isinstance(body, dict): raise ValueError
                    a = body.get("a")
                    if a == "analyze":
                        watched = {sy for dk in desks.values() for sy in dk.symbols}
                        out = audit.analyze(str(body.get("symbol", "")), team, fetch_market, team.news if team else None, watched)
                    elif a == "adopt": out = {"error": audit.adopt(str(body.get("kind", "")), str(body.get("value", ""))[:30], str(body.get("market", ""))[:12])}
                    elif a == "undo": out = {"error": audit.undo(int(body.get("id", 0)))}
                    else: raise ValueError
                    return self.send(200, json.dumps({**out, "report": audit.report()}).encode())
                except (ValueError, TypeError):
                    return self.send(400, json.dumps({"error": "Bad request."}).encode())
            if self.path == "/api/trial" and trial:
                try:
                    size = int(self.headers.get("Content-Length", 0))
                    body = json.loads(self.rfile.read(size)) if 0 < size <= 100 else {}
                    if not isinstance(body, dict) or not isinstance(body.get("on"), bool): raise ValueError
                    trial.put("on", body["on"])
                    return self.send(200, json.dumps(trial.report()).encode())
                except (ValueError, TypeError):
                    return self.send(400, json.dumps({"error": "Send on: true or false."}).encode())
            if self.path == "/api/order":
                if lock and lock.active(): return self.send(200, json.dumps({"error": "Lock-in is on, so manual orders are off. The team keeps trading."}).encode())
                return self.order_post()
            if self.path == "/api/replay" and replays:
                return self.replay_post()
            if self.path == "/api/predict" and predict:
                return self.predict_post()
            if self.path not in ("/api/halt", "/api/resume"):
                return self.send(403, b"{}")
            if lock and lock.active() and self.path == "/api/halt":
                return self.send(423, json.dumps({"error": "Lock-in is on, so Halt is off. Resuming is still allowed."}).encode())
            for d in desks.values(): d.set_halt(self.path == "/api/halt")
            self.send(200, b"{}")

        def markets_post(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 100: raise ValueError
                body = json.loads(self.rfile.read(size))
                error = add_market(desks, body["add"]) if "add" in body else remove_market(desks, body["remove"])
            except (ValueError, KeyError, TypeError):
                return self.send(400, b"{}")
            if "add" in body and not error and autopilot:   # a market added by hand gets the team's first look within a minute or two
                try: autopilot.look_soon(str(body["add"]).strip().upper(), "You added it by hand.")
                except Exception as e: print("First look problem:", type(e).__name__, e)
            self.send(200, json.dumps({"error": error}).encode())

        def predict_post(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 300: raise ValueError
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict): raise ValueError
                result = predict.act(body)
            except (ValueError, KeyError, TypeError):
                return self.send(400, b"{}")
            self.send(200, json.dumps(result).encode())

        def replay_post(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 300: raise ValueError
                body = json.loads(self.rfile.read(size))
                if body.get("cancel"):
                    replays.cancel.set()
                    return self.send(200, b'{"error": ""}')
                if not can_price(str(body["s"]).upper()):
                    return self.send(200, json.dumps({"error": "Currency replays need OANDA_API_TOKEN." if fx.is_fx(str(body["s"]).upper()) else "Stock replays need your Alpaca paper keys."}).encode())
                result = replays.start(str(body["d"]), str(body["s"]).upper(), int(body["days"]), str(body["who"]), int(body.get("step", 1)), bool(body.get("confirm")))
            except (ValueError, KeyError, TypeError):
                return self.send(400, b"{}")
            self.send(200, json.dumps(result).encode())

        def autopilot_post(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 200: raise ValueError
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict): raise ValueError
                error = ""
                if body.get("recap") is True:
                    if not autopilot.recap(force=True): error = "The recap did not run."
                elif "key" in body:
                    error = autopilot.set_on(str(body["key"]), body.get("on"))
                else:
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                return self.send(400, b"{}")
            self.send(200, json.dumps({"error": error, **autopilot.snapshot()}).encode())

        def lock_post(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 100: raise ValueError
                body = json.loads(self.rfile.read(size))
                error = lock.act(str(body["a"]), body.get("days"))
            except (ValueError, KeyError, TypeError, AttributeError):
                return self.send(400, b"{}")
            self.send(200, json.dumps({"error": error, **lock.status()}).encode())

        def order_post(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 300: raise ValueError
                body = json.loads(self.rfile.read(size))
                desk = desks[str(body["d"])]
                result = desk.manual(str(body["s"]).upper(), body["side"], body["usd"])
            except (ValueError, KeyError, TypeError):
                return self.send(400, b"{}")
            self.send(200, json.dumps(result).encode())

        def alerts_post(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 200: raise ValueError
                body = json.loads(self.rfile.read(size))
                if body.get("test"):
                    alerts.add("test", "Test alert", "If you can read this, alerts are working.")
                    return self.send(200, json.dumps({"error": "", "push": bool(alerts.topic())}).encode())
                error = alerts.set_pref(str(body["kind"]), body["on"])
            except (ValueError, KeyError, TypeError, AttributeError):
                return self.send(400, b"{}")
            self.send(200, json.dumps({"error": error}).encode())

        def picks_post(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 100: raise ValueError
                body = json.loads(self.rfile.read(size))
                sym = str(body["add"] if "add" in body else body["dismiss"]).strip().upper()
                if not any(p["symbol"] == sym and p["status"] == "new" for p in team.picks()):
                    return self.send(200, json.dumps({"error": "That pick is not waiting for you."}).encode())
                error = add_market(desks, sym) if "add" in body else ""
                if not error: team.set_pick(sym, "added" if "add" in body else "dismissed")
            except (ValueError, KeyError, TypeError):
                return self.send(400, b"{}")
            self.send(200, json.dumps({"error": error}).encode())

        def limits_post(self):
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 600: raise ValueError
                body = json.loads(self.rfile.read(size))
            except ValueError:
                return self.send(400, b"{}")
            error = ""
            for d in desks.values():  # one set of limits for every desk
                error = error or d.set_limits(body)
            self.send(200, json.dumps({"error": error}).encode())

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
    import sys
    sys.stdout.reconfigure(line_buffering=True)   # every log line reaches Railway as it happens, not when a buffer fills
    watch = Watch(STORE / "watch.db")

    def headlines():
        return [n["title"] for n in watch.snapshot().get("news", [])]

    keys = {"APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"], "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"]} if stock_keys() else {}
    team = Team(STORE / "team.db", get_json, os.environ, momentum_agent, news_mod.SymbolNews(get_json, os.environ, keys, headlines, get_raw=news_mod.http_get))
    feeds = feeds_mod.Feeds(lambda url, body=None, headers=None: get_json(url, body, headers, timeout=5),      # outside data: 5 second timeouts, cached, never in a trading path
                            lambda url, headers=None: get_bytes(url, headers, timeout=5).decode("utf-8", "replace"), os.environ)
    threading.Thread(target=feeds.loop, daemon=True).start()
    threading.Thread(target=feeds.fast_loop, daemon=True).start()      # Pyth commodity prices every 5 seconds
    crypto, stocks = parse_symbols(os.environ.get("SYMBOLS") or SYMBOLS)
    desks = {"crypto": Desk(STORE / "desk.db", team.decide, "Agent team", crypto)}
    desks["stocks"] = Desk(STORE / "stocks.db", team.decide, "Agent team", stocks or ["SPY", "QQQ"])
    if fx.ready():                                   # the forex desk appears once the OANDA token is set in Railway
        desks["forex"] = Desk(STORE / "forex.db", team.decide, "Agent team", list(fx.PAIRS))
        if not desks["forex"].get("limits", {}):     # currencies move a fraction of what crypto does: start with exits sized for that
            desks["forex"].set_limits(FX_EXITS)
        fxd = desks["forex"]
        if not fxd.get("pairs_added_1218", False):    # once: USD/CAD, AUD/USD and gold, each only if OANDA prices it for this account
            for p in fx.ADDED:
                if p in fxd.symbols: continue
                try:
                    fx.fetch_market(get_json, p); fxd.add_symbol(p)
                except Exception as e:
                    print(f"Forex: {p} not added, OANDA did not price it for this account ({type(e).__name__}).")
            with fxd.lock: fxd.put("pairs_added_1218", True); fxd.db.commit()
    shadows = {k: Desk(STORE / f"shadow_{k}.db", momentum_agent, "Trend rule", list(d.symbols)) for k, d in desks.items()}
    for k, d in desks.items():   # the stops test: the team's desks use volatility stops; a twin takes the same orders with the old fixed stop
        if d.get("stop_mode", None) is None:
            with d.lock: d.put("stop_mode", "atr"); d.db.commit()
        d.mirror = Desk(STORE / f"fixedstop_{k}.db", lambda c, h, symbol=SYMBOL: {"action": "HOLD", "usd": 0, "why": "Copies the team's orders."}, "Fixed stops", list(d.symbols))
    regime = guards.Regime(lambda sym, days: fetch_daily(sym, days) if can_price(sym) else [])
    for k, d in desks.items():   # the market-mood, correlation and time-stop guards: the team's desks and their twin, never the comparison rules
        kind = {"crypto": "crypto", "stocks": "stocks"}.get(k, "fx")
        for x in (d, d.mirror):
            x.regime = regime if kind != "fx" else None
            x.guard_kind, x.guard_links, x.time_stop, x.fee_filter = kind, True, guards.HOLD[kind], True
            if kind in ("stocks", "fx"): x.session = kind      # new entries only in the busy hours (sessions.py); exits run at all hours
            if kind == "crypto": x.rule_version = "team-crypto-v2"   # v1: 12-hour time stop
    threading.Thread(target=regime.loop, daemon=True).start()
    def earnings_block(sym, m, now):   # a report within 24 hours: no new entry in that stock (AI team and Setup rule)
        left = feeds.earnings_soon(sym, 24, now) if "/" not in sym else None
        return f"Earnings: {sym} reports within 24 hours, new entries wait" if left is not None else ""
    for x in (desks["stocks"], desks["stocks"].mirror):
        prev = x.entry_filter
        x.entry_filter = (lambda sym, m, now, p=prev: (p(sym, m, now) if p else "") or earnings_block(sym, m, now))
    for k, x in shadows.items():   # trend-v2 (12/19/2026): crypto and forex only. Longs need a trending mood, price at or above VWAP and a real (not whisker-thin) cross
        if k in ("crypto", "fx"):
            x.entry_filter, x.rule_version = trendfilter.make(regime if k == "crypto" else None, k), trendfilter.RULE_VERSION

    def setup_context(sym):
        c = team.setups.candles(sym) if team.setups else []
        now = time.time()
        return "\n".join(x for x in (setups.line([x[4] for x in c][-200:]), setups.bigger(c, sym, now), setups.today_line(c, sym, now), feeds.derivs_context(sym, now) if "/" in sym else "") if x)

    setupdesks = {}
    for k in ("crypto", "stocks"):   # code finds the setup, the Skeptic may only veto: the same guards and exits as the team
        if k not in desks: continue
        a = setupveto.Agent(lambda sym: team.setups.candles(sym) if team.setups else [],
                            lambda system, user, now: team.ask("skeptic", user, now, system=system), setup_context)
        x = Desk(STORE / f"setupveto_{k}.db", a, "Setup rule + veto", list(desks[k].symbols))
        a.store = x
        if x.get("stop_mode", None) is None:
            with x.lock: x.put("stop_mode", "atr"); x.db.commit()
        x.regime, x.guard_kind, x.guard_links, x.time_stop, x.fee_filter = regime, k, True, guards.HOLD[k], True
        x.rule_version = setupveto.RULE_VERSION[k]
        if k == "stocks": x.entry_filter, x.session = earnings_block, "stocks"
        setupdesks[k] = x
    spike_agent = spike.make_agent(team.news.items)
    spikes = {k: Desk(STORE / f"spike_{k}.db", spike_agent, "Spike rule", list(d.symbols)) for k, d in desks.items()}
    for k, x in spikes.items():   # spike-v2 (12/19/2026): crypto and stocks wait for a retest and use the volatility stop; forex is unchanged
        if k in ("crypto", "stocks"):
            x.rule_version = spike.RULE_VERSION
            if x.get("stop_mode", None) != "atr":
                with x.lock: x.put("stop_mode", "atr"); x.db.commit()
    dip_agent = dip.make_agent(team.news.items)
    dips = {k: Desk(STORE / f"dip_{k}.db", dip_agent, "Dip rule", list(d.symbols)) for k, d in desks.items()}
    DIP_KEEP = {}
    for k, x in dips.items():   # dip-v2 (12/19/2026): the team's volatility stop and sizing, a +2.0% / 0.5% trailing take profit (crypto, stocks), a sale at VWAP when that is higher
        x.rule_version, x.vwap_exit = dip.RULE_VERSION, True
        DIP_KEEP[k] = {"take_arm": dip.ARM, "pullback": dip.PULLBACK} if k != "fx" else {}
        if x.get("stop_mode", None) != "atr":
            with x.lock: x.put("stop_mode", "atr"); x.db.commit()
    shorts = {k: Desk(STORE / f"short_{k}.db", short.make_agent(), "Short rule", list(d.symbols)) for k, d in desks.items()}
    tshort = Desk(STORE / "team_short.db", lambda c, h, symbol="SPY": {"action": "HOLD", "usd": 0, "why": "Starting up."}, "Team shorts", list(desks["stocks"].symbols))
    teamshort.fund(tshort)
    tshort.regime, tshort.guard_kind, tshort.guard_links, tshort.time_stop = regime, "stocks", True, guards.HOLD["stocks"]     # parity with the long team (team-short-v2): SPY mood, correlation cap, 24 hour time stop
    tshort.regime_invert, tshort.session, tshort.rule_version = True, "stocks", teamshort.RULE_VERSION                             # the mood scales shorts the other way round; entries only in the busy hours
    if tshort.get("stop_mode", None) != "atr":                                                                                   # the same 2x hourly ATR stop and risk-normalised sizing as AI team stocks
        with tshort.lock: tshort.put("stop_mode", "atr"); tshort.db.commit()
    copies = {"long": Desk(STORE / "copy_long.db", copytrade.agent, "Copy longs", list(desks["crypto"].symbols)),
              "short": Desk(STORE / "copy_short.db", copytrade.agent, "Copy shorts", list(desks["crypto"].symbols))}
    for c in copies.values(): copytrade.fund(c)
    copies["long"].rule_version = copytrade.RULE_VERSION
    if copies["long"].get("stop_mode", None) is None:   # copy longs: the volatility stop, so a copy is not shaken out of the trader's idea
        with copies["long"].lock: copies["long"].put("stop_mode", "atr"); copies["long"].db.commit()
    alerts = Alerts(STORE / "alerts.db", os.environ)
    replays = Replays(STORE / "replays.json", desks, team, fetch_bars,
                      lambda agent, sym, limits: new_replay_desk(agent, sym, limits), fee_of)
    team.alert = alerts.add
    for d in desks.values(): d.alert = alerts.add

    def loop():
        while True:
            for desk in desks.values():
                bad = []
                priced = [s for s in desk.symbols if can_price(s)]
                try: batch = fetch_markets(priced)          # every Alpaca market on the desk in a few calls
                except Exception as e:
                    batch = {}; print("Market data problem (batch):", type(e).__name__, e)
                for sym in list(desk.symbols):
                    if not can_price(sym):
                        desk.notes[sym] = "Needs OANDA_API_TOKEN" if fx.is_fx(sym) else "Needs your Alpaca paper keys"
                        continue
                    try:
                        m = batch.get(sym) or fetch_market(sym)   # one-by-one only for currencies or a market the batch missed
                        desk.tick(m); desk.notes.pop(sym, None)
                        try:
                            k = next(k for k, v in desks.items() if v is desk)
                            scoreboard.follow(desk, shadows[k], m)  # the trend-rule twin sees the same tick
                        except Exception as e:
                            print("Shadow desk problem:", sym, type(e).__name__, e)
                        try:
                            if desk.mirror: scoreboard.follow(desk, desk.mirror, m)   # the fixed-stop twin runs its own exits on the same prices
                        except Exception as e:
                            print("Stops-test account problem:", sym, type(e).__name__, e)
                        try:
                            if k in setupdesks:
                                scoreboard.follow(desk, setupdesks[k], m)   # code finds the setup, the Skeptic may veto
                                setupdesks[k].agent.score_vetoes(lambda s: (desk.markets.get(s) or {}).get("bid"), time.time())
                        except Exception as e:
                            print("Setup-rule account problem:", sym, type(e).__name__, e)
                        try:
                            scoreboard.follow(desk, spikes[k], m)   # and so does the spike rule
                        except Exception as e:
                            print("Spike desk problem:", sym, type(e).__name__, e)
                        try:
                            scoreboard.follow(desk, dips[k], m, keep=DIP_KEEP[k])     # and the dip rule
                        except Exception as e:
                            print("Dip desk problem:", sym, type(e).__name__, e)
                        try:
                            scoreboard.follow(desk, shorts[k], short.flip(m))   # the short rule sees every price flipped (see short.py)
                            if k == "stocks": scoreboard.follow(desk, tshort, short.flip(m), own_limits=True)   # keeps its own tighter 1.5% stop   # the team short account, flipped the same way
                        except Exception as e:
                            print("Short desk problem:", sym, type(e).__name__, e)
                    except Exception as e:
                        bad.append(sym)
                        why = e.read()[:200].decode("utf-8", "replace") if isinstance(e, urllib.error.HTTPError) else ""
                        print("Market data problem:", sym, type(e).__name__, e, why)
                desk.error = "Market data problem: " + ", ".join(bad) if bad else ""
            try:
                team.daily(desks["crypto"].recent() + desks["stocks"].recent())
            except Exception as e:
                print("Team daily problem:", e)
            time.sleep(15)

    copier = copytrade.Copier(watch, copies["long"], copies["short"], alerts.add)
    copier.prices = hlprices.Mids(get_json)

    def copy_price_loop():
        """Every 20 seconds: Hyperliquid's prices into the copy accounts, which keep the Crypto desk's risk limits."""
        while True:
            try:
                for d in copies.values():
                    if d.get("limits", {}) != desks["crypto"].get("limits", {}): d.put("limits", desks["crypto"].get("limits", {}))
                copier.feed()
            except Exception as e:
                print(f"Copy desk problem: {type(e).__name__} {e}", flush=True)
            time.sleep(20)

    threading.Thread(target=copy_price_loop, daemon=True).start()

    def watch_loop():
        while True:
            refresh_now.clear()
            try:
                watch.refresh()
            except Exception as e:
                print("Watchlist problem:", e)
            try:
                copier.step()
            except Exception as e:
                print("Copy rule problem:", type(e).__name__, e)
            refresh_now.wait(60)

    def scout_loop():
        while True:
            time.sleep(60)
            try:
                now = time.time()
                if not team.scan_due(now): continue
                auth = {"APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"], "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"]} if stock_keys() else {}
                watched = {s for d in desks.values() for s in d.symbols}
                rows = scan.universe(get_json, auth, watched, stocks=stock_keys() and us_market_open(now), crypto=True)
                for r in rows:          # insider buying from SEC Form 4s, for the stocks among the candidates
                    if r["kind"] == "stock":
                        try: r["note"] = cats.insider_note(r["symbol"])
                        except Exception: pass
                try: missed.disc.note_scout(rows, now)     # what the Scout saw, for the pre-move autopsy
                except Exception: pass
                team.scan(rows, now)
            except Exception as e:
                print("Scout scan problem:", type(e).__name__, e)

    threading.Thread(target=loop, daemon=True).start()
    threading.Thread(target=watch_loop, daemon=True).start()
    threading.Thread(target=scout_loop, daemon=True).start()
    port = int(os.environ.get("PORT", 8000))
    host, password = os.environ.get("HOST", "127.0.0.1"), os.environ.get("APP_PASSWORD") or None
    if host != "127.0.0.1" and not password:
        raise SystemExit("Refusing to listen on the network without APP_PASSWORD.")
    if password and len(password) < 12:
        raise SystemExit("APP_PASSWORD must be at least 12 characters.")
    print(f"Paper desk on port {port}. Agent: {team.label()}. Login {'on' if password else 'off (local only)'}.")
    audit = newsaudit.Audit(STORE / "newsaudit.db"); team.news.audit = audit
    feed = news_mod.Feed(team.news, lambda: [s for d in desks.values() for s in d.symbols])
    predict = Predict(PredictBook(STORE / "predict.db", alerts.add), get_json, team, candles=lambda sym: fetch_candles("1H", sym), prices=lambda sym: (lambda m: ((m["bid"] + m["ask"]) / 2, m["time"]) if m else None)(next((dk.markets[sym] for dk in desks.values() if sym in dk.markets), None)))
    predict.wxcard = wxcard.Card(STORE / "wxcard.json")
    predict.feeds = feeds
    predict.afd = afd.Discussions(STORE / "afd.json", get_json, team)
    predict.start(warm=minute_closes)
    positioning = Positioning(get_json)
    cats = catalysts.Catalysts(get_json, os.environ, get_raw=get_bytes)
    heat = heatmap.Heat(get_json, lambda: source("SPY", 1)[2] if stock_keys() else None)
    def earnings_soon(sym):
        e = cats.earnings(sym)
        if not e or not e.get("date"): return False
        days = (datetime.strptime(e["date"], "%Y-%m-%d").date() - clock_today()).days
        return 0 <= days <= 1
    clock_today = lambda: datetime.strptime(clock.day(time.time()), "%Y-%m-%d").date()
    scout = shortscout.ShortScout(STORE / "shortscout.json", get_json, lambda: source("SPY", 1)[2] if stock_keys() else None,
                                  lambda sym: team.setups.candles(sym) if team.setups else [], cats.line, team, lambda sym, why, now: autopilot.admit(sym, why, now))
    tshort.agent = teamshort.make_agent(team, scout.short_list, earnings_soon)
    book = hlbook.Book(get_json)
    team.extra, predict.pos = (lambda sym: " ".join(x for x in (positioning.line(sym), cats.line(sym), book.line(sym), feeds.derivs_context(sym) if "/" in sym else (predict.macro_line("stocks", time.time()) if sym in desks["stocks"].symbols else ""),
                                                                (heat.snapshots(list(desks["stocks"].symbols)) and heat.mood()) if "/" not in sym and "_" not in sym and stock_keys() else "") if x)), positioning

    def book_loop():
        """Once a minute: an order book snapshot from Hyperliquid for each coin on the Crypto desk."""
        while True:
            try: book.sample(list(desks["crypto"].symbols))
            except Exception as e: print(f"Order book problem: {type(e).__name__} {e}", flush=True)
            time.sleep(60)

    threading.Thread(target=book_loop, daemon=True).start()
    team.setups = setups.Setups(fetch_bars)
    team.trial = trial = modeltrial.Trial(STORE / "modeltrial.db", os.environ, get_json)
    team.trust = decisions.Trust(desks).for_symbol      # the team's earned trust per desk: sizes and its own report card
    predict.tsa = tsa_mod.TsaData(news_mod.http_get, time.time)
    fxd = desks.get("forex")
    predict.fx_bars = (lambda pair: [c for _, c in (fxd.markets.get(pair) or {}).get("bars", [])]) if fxd else None
    import movers
    missed = movers.Missed(STORE / "missed.json", get_json, keys, desks)
    import discover
    missed.disc = discover.Discovery(STORE / "discover.json", get_json, keys, missed.bars, watched=lambda: {s for d in desks.values() for s in d.symbols},
                                     yesterday=missed.yesterday)
    missed.picks = team.picks

    def extras_loop():
        """Slow, optional data fetched away from the betting loop: forecast-model runs and futures positioning."""
        while True:
            for job in (predict.ens_tick, positioning.refresh, predict.tsa.refresh, missed.step, missed.disc.step):
                try: job(time.time())
                except Exception as e: print("Extra data problem:", job.__name__, type(e).__name__, e)
            time.sleep(30)

    threading.Thread(target=extras_loop, daemon=True).start()
    autopilot = Autopilot(STORE / "autopilot.json", team, desks, team.news, add_market, remove_market, shadows, alerts.add, stocks=newspicks.Source(get_json, keys), popular=lambda: coins.popular(get_json))
    autopilot.copy_desks = list(copier.desks.values()); copier.adder = autopilot.add_coin
    autopilot.movers, autopilot.context = missed, cats.line
    missed.disc.on_found = autopilot.discovered          # live discovery puts stocks on the desk; the team still decides any buy

    scalper = scalp_mod.Scalp(STORE / "scalp.json", get_json)
    if not scalper.d.get("retired"):   # 0 of 20 after the app's fees (12/18/2026): off for good; its record stays, the switch still works
        scalper.set_on(False)
        with scalper.lock: scalper.d["retired"] = True; scalper.save()

    def scalp_loop():
        """The code-only BTC scalp test: one Hyperliquid order-book read every 2 seconds."""
        time.sleep(30)
        while True:
            t = time.time()
            try: scalper.poll(t)
            except Exception as e: print(f"Scalp test problem: {type(e).__name__} {e}")
            time.sleep(max(0.2, scalp_mod.EVERY - (time.time() - t)))

    threading.Thread(target=scalp_loop, daemon=True).start()
    names = {"crypto": "Crypto desk", "stocks": "Stocks desk", "forex": "Forex desk"}
    jrecap = journalrecap.Recap(STORE / "journal_recap.json",
                                lambda: {**{names.get(k, k.title()): d for k, d in desks.items()}, "Team shorts": tshort, "Copy longs": copier.desks["long"], "Copy shorts": copier.desks["short"], "BTC scalp test": scalper,
                                                **{f"Setup rule + veto ({k})": x for k, x in setupdesks.items()}},
                                lambda: predict.book.calendar() if predict else [], team)

    kinds = {"crypto": "crypto", "stocks": "stocks", "forex": "forex"}
    team_what = "The AI agents pick the trades; code sets the volatility stop, the size and the market-mood, correlation and time-stop guards."
    rule_what = {"Trend rule": "Buys when the 2-hour average is above the 8-hour average. No AI.",
                 "Spike rule": "Buys a sudden jump on heavy volume. No AI.",
                 "Dip rule": "Buys a sharp drop that looks overdone. No AI.",
                 "Short rule": "Bets on falls with a plain price rule. No AI."}

    def results_accounts():
        out = []
        for k, d in desks.items():
            out.append(("AI team", f"AI team · {kinds.get(k, k)}", team_what, d))
            if d.mirror: out.append(("AI team", f"Fixed-stop twin · {kinds.get(k, k)}", "The same team orders with the old fixed stop and no volatility sizing, for the stops test.", d.mirror))
        out.append(("AI team", "Team shorts", "The team's own short picks on stocks.", tshort))
        for k, x in setupdesks.items():
            out.append(("AI team", f"Setup rule + veto · {kinds.get(k, k)}", "Code finds a pullback in an uptrend; the team's Skeptic may only veto it. Same stops, guards and exits as the team.", x))
        for label, group in (("Trend rule", shadows), ("Spike rule", spikes), ("Dip rule", dips), ("Short rule", shorts)):
            for k, d in group.items(): out.append(("Comparison rules", f"{label} · {kinds.get(k, k)}", rule_what[label], d))
        out += [("Other tests", "Copy longs", "Copies the longs of watched Hyperliquid wallets within 3 minutes, skipping any already 0.1% past the trader's fill or against the hourly trend or VWAP, with the volatility stop. Pauses itself when the last 30 copies were bad.", copier.desks["long"]),
                ("Other tests", "Copy shorts", "Copied the shorts of watched Hyperliquid wallets. Paused 12/18/2026: no new copies, open ones still close.", copier.desks["short"]),
                ("Other tests", "BTC scalp test", "Code-only Bitcoin scalps from the order book. Ended 12/18/2026: 0 of 20 after the app's fees.", scalper),
                ("Other tests", "Micro futures", "One-contract micro futures on the trend rule.", micro)]
        return out

    entry_of = {"AI team": "Entry: the AI team decides what to buy and when (chart, news and setup readers, the skeptic, risk and the Desk Lead); code can only shrink or block it",
                "Fixed-stop twin": "Entry: takes exactly the AI team's orders, before any volatility sizing",
                "Team shorts": "Entry: the team's own short picks on stocks", "Trend rule": "Entry: buys when the 2-hour average is above the 8-hour average, sells when it drops below. Crypto and forex (trend-v2) also need the price at or above today's VWAP, a clear gap over the 8-hour average (more than 0.25 hourly ranges) and, for crypto, a trending market mood. No AI",
                "Spike rule": "Entry: buys a sudden jump on heavy volume. Crypto and stocks (spike-v2) wait one candle for a retest that holds the breakout level, keeps a higher low and closes at or above VWAP. No AI", "Dip rule": "Entry: buys a sharp drop that looks overdone. Exits (dip-v2): volatility stop and sizing, +2.0% take-profit arm with a 0.5% trail (crypto, stocks), or today's VWAP when that is higher. No AI",
                "Short rule": "Entry: bets on falls with a plain price rule. No AI",
                "Copy longs": f"Entry: copies a followed wallet's new long within {copytrade.FRESH // 60} minutes, unless the price is already {copytrade.LATE:.1%} past their fill or the coin's hourly trend is not up or it is under today's VWAP; pauses itself if the last {copytrade.PAUSE_N} copies won under {copytrade.PAUSE_WIN:.0%} and lost money; closes when they close or after {copytrade.HOLD_MAX // 3600} hours",
                "Copy shorts": "Entry: paused, no new copies; open copies close when the trader closes or after 24 hours",
                "Setup rule + veto": f"Entry: buys ${setupveto.STAKE:,.0f} when the 15-minute and hourly trends are up, RSI is {setupveto.RSI_LO}-{setupveto.RSI_HI}, the price is at or above today's VWAP and the last candle closed up, unless the Skeptic vetoes it; sells when the 15-minute trend turns down"}

    def desk_account(group, name, what, d, status):
        def one():
            start = copytrade.START if d.get("copy_funded", False) else teamshort.START if d.get("short_funded", False) else START_CASH
            held = [x for x in d.symbols if d.qty(x) > 0]
            return {"group": group, "name": name, "what": what, "status": status, "start": start, "cash": d.get("cash", start),
                    "open": len(held), "open_value": d.exposure(), "trips": d.trips_between(0, time.time() + 1), "since": d.get("born", None),
                    "rules": [x for x in [next((v for k, v in entry_of.items() if name.startswith(k)), "")] if x] + d.rules_list(),
                    **({"note": accounts_mod.milestone(d.trips_between(0, time.time() + 1))} if name.startswith("Setup rule + veto") else {})}
        one.__name__ = name
        return one

    def book_account():
        b = predict.book
        done = [x for x in b.bets("done") if x["status"] in ("won", "lost", "sold")]
        trips = [{"t1": x["closed"] or 0, "pnl": (x["payout"] or 0) - x["cost"], "why": x.get("why")} for x in done]
        opened = b.bets("open")
        return {"group": "Quick markets", "name": "Prediction book", "status": "Live",
                "what": "One $10,000 book shared by every quick-market rule and your own bets on Kalshi and Polymarket.",
                "start": predict_mod.START, "cash": b.get("cash", predict_mod.START), "open": len(opened),
                "open_value": sum(x["cost"] for x in opened), "open_note": "open bets at what they cost",
                "trips": trips, "parts": accounts_mod.parts_of(trips, lambda t: predict_mod.rule_label(t["why"])), "rules": book_rules()}

    def book_rules():
        pc, pw, ps = predict.params("crypto"), predict.params("weather"), predict.params("stocks")
        cap = pc.get("max_edge", 1)
        return [f"Crypto rule: ${quickrule.STAKE:.0f} on a 15-minute crypto market when its price-speed math beats the price by {pc['min_edge']:.0%} or more"
                + (f", skipping edges over {cap:.0%} (edge cap)" if cap < 0.4 else "") + f"; at most {quickrule.MAX_OPEN} open and {quickrule.PER_DAY} a day",
                f"Temperature rule: daily-high markets when the forecast beats the price by {pw['min_edge']:.0%} or more, after mixing in {pw['blend']:.0%} of the market's own price"
                + ("; skips bets that lean against the forecaster's written discussion" if pw.get("veto", 0) >= 0.5 else ""),
                f"Stock rule: hourly S&P 500 and Nasdaq markets when its math beats the price by {ps['min_edge']:.0%} or more",
                "TSA and forex rules: weekly traveller counts and currency ranges, each with its own edge bar",
                f"Every rule pauses itself after {tuning.LOSS_STREAK} losses in a row or ${tuning.DAY_LOSS:,.0f} lost in a day; settings change only inside set limits, with your approval",
                f"Fees: Kalshi's {predict_mod.QFEE:.1%} on every quick bet"]

    def scalp_account():
        v = scalper.view()
        return {"group": "Other tests", "name": "BTC scalp test", "status": "Testing" if v["on"] else "Ended", "what": "Code-only Bitcoin scalps, scored at the app's fees.",
                "start": scalp_mod.START, "cash": v["equity"], "open": 1 if v.get("pos") else 0, "open_value": 0,
                "trips": scalper.trips_between(0, time.time() + 1),
                "rules": [f"Entry: a 3-minute breakout with buyers at least 60% of the order book's last 30 seconds",
                          f"Exits: +{scalp_mod.TAKE:.2%} take profit, −{scalp_mod.STOP:.2%} stop, closed after {scalp_mod.MAX_HOLD // 60} minutes",
                          f"Limits: {scalp_mod.PER_DAY} trades a day, stops for the day after −${scalp_mod.DAY_LOSS:.0f}; ended 12/18/2026 (0 of 20 after fees)"]}

    def micro_account():
        v = micro.view()
        return {"group": "Other tests", "name": "Micro futures", "status": "Testing", "what": "One-contract micro futures on the trend rule.",
                "start": microfut.START, "cash": v["equity"], "open": sum(1 for r in v["rows"] if r.get("open")), "open_value": 0,
                "open_note": "open contracts are counted in the balance", "trips": micro.trips_between(0, time.time() + 1),
                "rules": ["Entry: one contract when the trend rule turns, long or short", f"Stop (micro-v3): 2x hourly ATR under the entry (0.4% to 8%; the flat {microfut.STOP:.0%} only when there are too few hourly candles)", f"Risk cap: one contract may risk at most {microfut.RISK_CAP:.0%} of the account at that stop, or the trade is skipped ({(micro.d.get('skips') or {}).get('risk cap', 0) if (micro.d.get('skips') or {}).get('day') == micro.d['day'] else 0} skipped today)", f"Entry windows: new positions only 9:45-11:30 am and 2:00-3:45 pm ET; exits, stops and the profit lock run at all hours ({(micro.d.get('skips') or {}).get('session', 0) if (micro.d.get('skips') or {}).get('day') == micro.d['day'] else 0} skipped today)", f"Midday exception (11:30 am-2:00 pm ET): one contract only when the last 15-minute bar's volume is {sessions.VOL_MULT}x the recent average and price is above VWAP, with the risk cap halved to 1%; closes on a bar back under VWAP or the breakout low, or after 90 minutes under +0.5% ({(micro.d.get('tel') or {}).get('midday_breakout_entries', 0)} breakout entries, {(micro.d.get('tel') or {}).get('midday_failed_breakout_exits', 0)} failed-breakout exits, {(micro.d.get('tel') or {}).get('skipped_session', 0)} skipped by session in total)", f"Profit lock (micro-v2): at +{microfut.LOCK_AT:.1%} after fees the stop moves to break-even, then trails {microfut.LOCK_TRAIL:.1%} behind the peak",
                          f"Limits: at most {microfut.MAX_MARGIN:.0%} of the account in margin; no new positions after losing {microfut.DAILY_LOSS_PCT:.1%} of the day's starting balance (${microfut.DAILY_LOSS_PCT * micro.d['day_start']:,.0f} today)"]}

    def all_accounts():
        status = {"AI team": "Live", "Comparison rules": "Comparison", "Other tests": "Testing"}
        out = []
        for group, name, what, d in results_accounts():
            if d is None or not isinstance(d, Desk): continue
            st = "Paused" if name == "Copy shorts" else "Testing" if name.startswith("Fixed-stop twin") else status.get(group, "Live")
            out.append(desk_account(group, name, what, d, st))
        if predict: out.append(book_account)
        if scalper: out.append(scalp_account)
        if micro: out.append(micro_account)
        return accounts_mod.build(out)

    cmoves = cryptomiss.Watch(STORE / "cryptomoves.json", desks["crypto"]) if "crypto" in desks else None
    if cmoves: threading.Thread(target=cmoves.loop, daemon=True).start()

    def guard_loop():
        while True:
            for d in desks.values():
                try: d.score_guards()
                except Exception as e: print("Guard follow-up problem:", type(e).__name__, e)
            time.sleep(300)
    threading.Thread(target=guard_loop, daemon=True).start()

    results = lambda: breakdown.build(results_accounts(), predict.book.calendar() if predict else [], time.time())

    def autopilot_loop():
        time.sleep(90)
        while True:
            autopilot.step()
            for part in (lambda: audit.check(desks), lambda: audit.review(team, team.news.feeds), audit.learn, trial.review, scout.step, jrecap.step):
                try: part()
                except Exception as e: print(f"News audit problem: {type(e).__name__} {e}")
            time.sleep(60)

    threading.Thread(target=autopilot_loop, daemon=True).start()
    micro = microfut.Micro(STORE / "micro.json", momentum_agent)

    def micro_loop():
        """Once a minute in stock hours: price the four funds (from the stock desk when it already has a fresh quote) and feed the micro account."""
        while True:
            now = time.time()
            if stock_keys() and microfut.session(now):
                for c in microfut.CONTRACTS.values():
                    sym = c["proxy"]
                    try:
                        m = desks["stocks"].markets.get(sym) if "stocks" in desks else None
                        if not m or now - m.get("time", 0) > 90: m = fetch_market(sym)
                        micro.tick(sym, m, now)
                    except Exception as e:
                        print(f"Micro futures problem: {sym}: {type(e).__name__} {e}")
            time.sleep(60)

    threading.Thread(target=micro_loop, daemon=True).start()
    serve(desks, port, watch, password, host, team, alerts, replays, Leaders(STORE / "leaders.json"), feed, predict, shadows, Lock(STORE / "lockin.json"), autopilot, spikes, missed, dips, shorts, copier, audit, micro, trial, heat, tshort, scout, jrecap, scalper, results, all_accounts, setupdesks, cmoves).serve_forever()


if __name__ == "__main__":
    main()
