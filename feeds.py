"""External data feeds: macro calendar and FRED, the Cleveland Fed nowcast, crypto implied volatility and derivatives, VIX, earnings,
FAA airport status, central-bank and crypto news wires, NWS settlement-station readings and Polymarket reference odds.

Every feed here is read-only and public except two optional free keys (FRED_API_KEY, FINNHUB_API_KEY). The rules:
  * One background thread refreshes the feeds; the trading loops only ever READ the cache, so a slow or dead feed can never stall them.
  * Every request uses a short timeout (the caller hands in fetchers built with 5 seconds) and its own refresh interval.
  * A failure keeps the last good data, records the error, and shows on the Data feeds strip as `stale` or `error`; nothing raises into a rule.
  * A rule that needs a reading and has none simply behaves as it did before the feed existed.
Nothing here places an order.
"""
import json
import math
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import fx

UA_NOTE = "Echelon 21 paperdesk"
HUBS = ("ATL", "DFW", "DEN", "ORD", "LAX", "JFK", "CLT", "LAS", "MCO", "MIA")
MACRO_WORDS = re.compile(r"FOMC|Fed Interest Rate|Interest Rate Decision|Fed Rate|\bCPI\b|Consumer Price|\bPCE\b|Nonfarm|Non[- ]Farm|\bGDP\b|\bECB\b|\bBoJ\b|\bBOJ\b|Bank of Japan", re.I)
FRED_RELEASES = {10: ("CPI", "US", 8, 30), 50: ("Jobs report (nonfarm payrolls)", "US", 8, 30), 54: ("PCE inflation", "US", 8, 30),
                 53: ("GDP", "US", 8, 30), 101: ("FOMC statement", "US", 14, 0)}
FRED_SERIES = {"cpi": "CPIAUCSL", "core": "CPILFESL", "fedfunds": "FEDFUNDS", "payrolls": "PAYEMS", "unrate": "UNRATE", "claims": "ICSA"}
PYTH = "https://hermes.pyth.network/v2"
PYTH_ASSETS = {"Gold": ("XAU", "metal", ("Metal.XAU/USD",), "PYTH_ID_GOLD"), "Silver": ("XAG", "metal", ("Metal.XAG/USD",), "PYTH_ID_SILVER"),
               "WTI Oil": ("USOILSPOT", "commodity", ("USOILSPOT", "WTI"), "PYTH_ID_WTI")}   # asset -> (search word, Pyth asset type, symbols to prefer, optional env override of the feed id)
PYTH_FRESH = 45       # a Pyth price older than this (seconds) is not used: the market is shut or the feed is down
FAST = ("pyth",)      # feeds polled by their own quick thread
NOWCAST = "https://www.clevelandfed.org/-/media/files/webcharts/inflationnowcasting/nowcast_month.json"
WIRES = [("Fed", "https://www.federalreserve.gov/feeds/press_all.xml", "fx"), ("ECB", "https://www.ecb.europa.eu/rss/press.xml", "fx"),
         ("BoJ", "https://www.boj.or.jp/en/rss/whatsnew.xml", "fx"), ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/", "crypto"),
         ("The Block", "https://www.theblock.co/rss.xml", "crypto")]
WIRE_FRESH = 7200
# the eight Kalshi temperature settlement stations: city key -> (METAR station, NWS climate-report location, standard-time offset from UTC in hours)
STATIONS = {"NYC": ("KNYC", "NYC", -5), "CHI": ("KMDW", "MDW", -6), "MIA": ("KMIA", "MIA", -5), "PHL": ("KPHL", "PHL", -5),
            "DEN": ("KDEN", "DEN", -7), "LAX": ("KLAX", "LAX", -8), "AUS": ("KAUS", "AUS", -6), "PHX": ("KPHX", "PHX", -7)}      # keyed like weather.CITIES
FUNDING_EXTREME = 0.0003      # per 8 hours: about 33% a year, longs (or shorts) paying a lot to stay in
OI_SURGE_1H, OI_SURGE_4H = 0.03, 0.06
# key, label, ttl seconds, keys it needs (any one of them), what it feeds
FEEDS = [("macro", "Macro calendar", 1800, ("FINNHUB_API_KEY", "FRED_API_KEY")), ("fred", "FRED actuals", 3600, ("FRED_API_KEY",)),
         ("nowcast", "Cleveland Fed nowcast", 3600, ()), ("dvol", "Deribit volatility", 300, ()), ("deriv", "Funding and open interest", 300, ()),
         ("vix", "VIX", 300, ()), ("earnings", "Earnings calendar", 3600, ()), ("faa", "FAA airport status", 300, ()),
         ("wires", "Central bank and crypto wires", 300, ()), ("nws", "NWS stations", 900, ()), ("poly", "Polymarket reference", 120, ()),
         ("pyth", "Pyth commodities", 5, ()), ("gas", "AAA gas", 21600, ()), ("gdpnow", "Atlanta Fed GDPNow", 21600, ()), ("fomc", "Fed rate path", 1800, ())]
TTL = {k: t for k, _, t, _ in FEEDS}


def et_to_utc(day, hour, minute):
    """A New York wall-clock time on a YYYY-MM-DD date as a UTC timestamp."""
    y, mo, d = (int(x) for x in day.split("-"))
    naive = datetime(y, mo, d, hour, minute, tzinfo=timezone.utc)
    for off in (4, 5):
        t = naive + timedelta(hours=off)
        if fx.eastern(t) == naive: return t.timestamp()
    return (naive + timedelta(hours=5)).timestamp()


def num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


class Feeds:
    def __init__(self, get_json, get_text, env=None, now=time.time, log=print):
        """get_json(url, body=None, headers=None) -> parsed JSON; get_text(url, headers=None) -> str. Both should use a 5 second timeout."""
        self.get_json, self.get_text, self.env, self.now, self.log = get_json, get_text, env or {}, now, log
        self.lock = threading.RLock()
        self.data, self.ok_at, self.try_at, self.err, self.note = {}, {}, {}, {}, {}
        self.oi = {}                 # asset -> [(time, open interest)] for the 1h and 4h change
        self.fetchers = {"macro": self._macro, "fred": self._fred, "nowcast": self._nowcast, "dvol": self._dvol, "deriv": self._deriv, "vix": self._vix,
                         "earnings": self._earnings, "faa": self._faa, "wires": self._wires, "nws": self._nws, "poly": self._poly,
                         "pyth": self._pyth, "gas": self._gas, "gdpnow": self._gdpnow, "fomc": self._fomc}
        self.pyth_ids = {}
        self.stop = False

    # ---------- plumbing ----------
    def key(self, name): return (self.env.get(name) or "").strip()

    def needs(self, k):
        need = next((n for kk, _, _, n in FEEDS if kk == k), ())
        return bool(need) and not any(self.key(n) for n in need)

    def refresh(self, k, now=None):
        """Fetch one feed now. Never raises: the answer goes into the cache, or the error into the health row."""
        now = now or self.now()
        with self.lock: self.try_at[k] = now
        if self.needs(k): return False
        try:
            got = self.fetchers[k](now)
            with self.lock:
                if isinstance(got, tuple): got, note = got
                else: note = ""
                self.data[k], self.ok_at[k], self.note[k] = got, now, note
                if self.err.pop(k, None): self.log(f"Data feed {k}: back")
            return True
        except Exception as e:
            msg = f"{type(e).__name__}: {str(e)[:100]}"
            with self.lock:
                if self.err.get(k, [""])[0] != msg: self.log(f"Data feed {k} problem: {msg}")
                self.err[k] = (msg, now)
            return False

    def due(self, now=None):
        now = now or self.now()
        with self.lock:
            out = []
            for k, _, ttl, _ in FEEDS:
                if k in FAST: continue
                last = self.try_at.get(k, 0)
                if now - last >= (ttl if k not in self.err else min(ttl, 120)) and not self.needs(k): out.append(k)
            return out

    def poll(self, now=None):
        for k in self.due(now): self.refresh(k, now)

    def loop(self):
        while not self.stop:
            try: self.poll()
            except Exception as e: self.log(f"Data feeds loop problem: {type(e).__name__} {e}")
            time.sleep(15)

    def fast_loop(self):
        """The quick feeds (Pyth prices every 5 seconds) on their own thread, so a slow feed elsewhere never delays a price."""
        while not self.stop:
            for k in FAST: self.refresh(k)
            time.sleep(5)

    def state(self, k, now=None):
        now = now or self.now()
        with self.lock:
            if self.needs(k): return "missing key"
            if k not in self.try_at: return "waiting"
            ok, bad = self.ok_at.get(k), self.err.get(k)
            if bad and ok is None: return "error"
            if bad: return "stale"
            ttl = TTL[k]
            return "live" if ok is not None and now - ok <= 2 * ttl + 30 else "stale"

    def health(self, now=None):
        now = now or self.now()
        out = []
        with self.lock:
            for k, label, ttl, need in FEEDS:
                s = self.state(k, now)
                out.append({"key": k, "label": label, "state": s, "at": self.ok_at.get(k), "note": (self.err[k][0] if k in self.err else self.note.get(k, "")) if s != "missing key" else "needs " + " or ".join(need)})
        return out

    def get(self, k, now=None):
        """The cached data for a feed, or None when it has never loaded. Stale data is still returned: callers decide with age()."""
        with self.lock: return self.data.get(k)

    def age(self, k, now=None):
        now = now or self.now()
        with self.lock: return now - self.ok_at[k] if k in self.ok_at else None

    # ---------- 1. macro calendar, FRED, nowcast ----------
    def _macro(self, now):
        events, errs = [], []
        day0 = datetime.fromtimestamp(now - 86400, timezone.utc).strftime("%Y-%m-%d")
        day1 = datetime.fromtimestamp(now + 14 * 86400, timezone.utc).strftime("%Y-%m-%d")
        if self.key("FINNHUB_API_KEY"):
            try: events = parse_finnhub_calendar(self.get_json(f"https://finnhub.io/api/v1/calendar/economic?from={day0}&to={day1}", None, {"X-Finnhub-Token": self.key("FINNHUB_API_KEY")}))
            except Exception as e: errs.append(f"Finnhub calendar: {type(e).__name__} (the free plan may not include it)")
        if not events and self.key("FRED_API_KEY"):
            today = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
            for rid in FRED_RELEASES:
                try:
                    q = f"https://api.stlouisfed.org/fred/release/dates?release_id={rid}&api_key={self.key('FRED_API_KEY')}&file_type=json&realtime_start={today}&realtime_end=9999-12-31&include_release_dates_with_no_data=true&sort_order=asc&limit=3"
                    events += parse_fred_dates(self.get_json(q), rid)
                except Exception as e: errs.append(f"FRED release {rid}: {type(e).__name__}")
        if not events and errs: raise RuntimeError("; ".join(errs)[:160])
        events = sorted((e for e in events if e["t"] >= now - 3600), key=lambda e: e["t"])
        return events, ("Finnhub" if self.key("FINNHUB_API_KEY") and not errs else "FRED release dates") + f", {len(events)} upcoming; ECB and BoJ dates only if Finnhub's plan has them"

    def _fred(self, now):
        out, bad = {}, []
        for name, sid in FRED_SERIES.items():
            q = f"https://api.stlouisfed.org/fred/series/observations?series_id={sid}&api_key={self.key('FRED_API_KEY')}&file_type=json&sort_order=desc&limit=16"
            try: out[name] = parse_fred_series(self.get_json(q), name)
            except Exception as e: bad.append(f"{sid} {type(e).__name__}")            # one series failing must not hide the others
        if not out: raise RuntimeError("; ".join(bad[:2]))
        return out, ("; ".join(bad) + " failed") if bad else ""

    def _nowcast(self, now): return parse_nowcast(self.get_json(NOWCAST))

    # ---------- commodities: Pyth Hermes, the settlement source of Kalshi's gold, silver and oil 15-minute markets ----------
    def _pyth_resolve(self, asset):
        word, typ, prefer, env = PYTH_ASSETS[asset]
        override = self.key(env)
        if override: return override.lower().removeprefix("0x"), "env override"
        for q in dict.fromkeys((word, prefer[-1])):
            rows = self.get_json(f"{PYTH}/price_feeds?query={q}&asset_type={typ}") or []
            hit = pick_pyth(rows, prefer)
            if hit: return hit
        raise ValueError(f"no Pyth feed found for {asset}")

    def _pyth(self, now):
        bad = []
        for a in PYTH_ASSETS:
            if a in self.pyth_ids: continue
            try: self.pyth_ids[a] = self._pyth_resolve(a)
            except Exception as e: bad.append(f"{a} {type(e).__name__}")
        if not self.pyth_ids: raise RuntimeError("; ".join(bad) or "no feeds")
        q = "&".join(f"ids[]={i}" for i, _ in self.pyth_ids.values())
        got = parse_pyth(self.get_json(f"{PYTH}/updates/price/latest?{q}&parsed=true&encoding=hex"))
        out = {}
        for a, (i, sym) in self.pyth_ids.items():
            if i in got: out[a] = {"price": got[i][0], "t": got[i][1], "symbol": sym}
        if not out: raise RuntimeError("Pyth sent no prices")
        miss = [a for a in PYTH_ASSETS if a not in out]
        return out, "feeds: " + ", ".join(f"{a} = {v['symbol']}" for a, v in out.items()) + (f"; missing {', '.join(miss)}" if miss else "")

    def pyth_price(self, asset, now=None):
        """(publish time, price) of a commodity from Pyth, or None when it has not loaded or the price is older than 45 seconds (market shut)."""
        now = now or self.now()
        v = (self.get("pyth") or {}).get(asset)
        return (v["t"], v["price"]) if v and 0 <= now - v["t"] <= PYTH_FRESH else None

    # ---------- AAA national gas average ----------
    def _gas(self, now): return parse_aaa(self.get_text("https://gasprices.aaa.com/"), now)

    def gas_view(self, now=None):
        """{'now', 'yesterday', 'week', 'month', 'year', 'drift'} for the AAA national regular average (drift is dollars a day over the last week) or None when older than 36 hours."""
        now = now or self.now()
        d, age = self.get("gas"), self.age("gas", now)
        return d if d and age is not None and age <= 36 * 3600 else None

    # ---------- Atlanta Fed GDPNow ----------
    def _gdpnow(self, now):
        try: return parse_gdpnow(self.get_text("https://www.atlantafed.org/cqer/research/gdpnow"))
        except Exception as e:
            if not self.key("FRED_API_KEY"): raise
            r = self.get_json(f"https://api.stlouisfed.org/fred/series/observations?series_id=GDPNOW&api_key={self.key('FRED_API_KEY')}&file_type=json&sort_order=desc&limit=3")
            v = parse_fred_series(r, "gdpnow")
            return {"gdp": v["value"], "date": v["date"], "src": "FRED"}, f"Atlanta Fed page failed ({type(e).__name__}), used FRED"

    # ---------- the Fed's rate path: fed funds futures and Polymarket's FOMC odds ----------
    def _fomc(self, now):
        out, bad = {}, []
        try:
            r = self.get_json("https://query1.finance.yahoo.com/v8/finance/chart/ZQ%3DF?interval=1d&range=5d")
            out["implied"] = parse_zq(r)
        except Exception as e: bad.append(f"futures {type(e).__name__}")
        try:
            out["poly"] = parse_poly_fed(self.get_json("https://gamma-api.polymarket.com/public-search?q=fed%20decision&limit_per_type=6&events_status=active"))
        except Exception as e: bad.append(f"Polymarket {type(e).__name__}")
        if not out.get("implied") and not out.get("poly"): raise RuntimeError("; ".join(bad) or "nothing found")
        return out, ("; ".join(bad) + " failed") if bad else ""

    def macro_events(self, now=None):
        now = now or self.now()
        return [e for e in (self.get("macro") or []) if e["t"] >= now - 3600]

    def macro_next(self, kind, now=None):
        """The next scheduled high-impact release that matters for a stock ('stocks': US only) or currency ('fx': all) rule, or None."""
        now = now or self.now()
        for e in self.macro_events(now):
            if e["t"] >= now and (kind != "stocks" or e["ccy"] == "US"): return e
        return None

    def macro_block(self, kind, window_min, now=None):
        """The event that puts new bets on hold, if now is within window_min minutes either side of one; else None. A window of 0 turns it off."""
        now = now or self.now()
        if not window_min: return None
        for e in self.macro_events(now):
            if abs(e["t"] - now) <= window_min * 60 and (kind != "stocks" or e["ccy"] == "US"): return e
        return None

    def economy_anchors(self, now=None, topic=None):
        """Plain lines for the Economy estimate prompt. topic (a Kalshi ticker or question) narrows them to what bears on that market: inflation, jobs, GDP or the Fed.
        '' with nothing loaded."""
        now = now or self.now()
        t = (topic or "").upper()
        want = lambda *keys: not t or any(k in t for k in keys) or not any(x in t for x in ("CPI", "PAYROLL", "U3", "GDP", "FED", "RATECUT"))
        lines, f, n = [], self.get("fred"), self.get("nowcast")
        if f:
            bits = []
            if f.get("cpi") and want("CPI"):
                c = f["cpi"]; bits.append(f"CPI {c['yoy']:+.2f}% year on year ({c['date']})" + (", recent months " + ", ".join(f"{x:+.2f}%" for x in c["hist"]) if c.get("hist") else ""))
            if f.get("core") and want("CPI"): bits.append(f"core CPI {f['core']['yoy']:+.2f}% ({f['core']['date']})")
            if f.get("fedfunds") and want("FED", "RATECUT"): bits.append(f"fed funds {f['fedfunds']['value']:.2f}% ({f['fedfunds']['date']})")
            if f.get("payrolls") and want("PAYROLL", "U3"): bits.append(f"payrolls {f['payrolls']['change']:+,.0f}k on the month ({f['payrolls']['date']})")
            if f.get("unrate") and want("PAYROLL", "U3"): bits.append(f"unemployment {f['unrate']['value']:.1f}% ({f['unrate']['date']})")
            if f.get("claims") and want("PAYROLL", "U3"): bits.append(f"initial jobless claims {f['claims']['value']:,.0f} ({f['claims']['date']})")
            if bits: lines.append("FRED official data: " + "; ".join(bits) + ".")
        if n and want("CPI"):
            lines.append("Cleveland Fed inflation nowcast: " + ", ".join(f"{k} {v:.2f}%" for k, v in n.items() if isinstance(v, float)) + (f" ({n['label']})" if n.get("label") else "") + ".")
        g = self.get("gdpnow")
        if g and ("GDP" in t):
            lines.append(f"Atlanta Fed GDPNow estimate of real GDP growth: {g['gdp']:+.1f}% annualised (updated {g['date']}).")
        fm = self.get("fomc")
        if fm and ("FED" in t or "RATECUT" in t):
            if fm.get("implied") is not None: lines.append(f"Fed funds futures (front month) imply an average rate of {fm['implied']:.2f}%.")
            if fm.get("poly"): lines.append("Polymarket FOMC odds: " + "; ".join(f"{q} {p:.0%}" for q, p in fm["poly"][:5]) + ".")
        nxt = self.macro_next("fx", now)
        if nxt: lines.append(f"Next high-impact release: {nxt['name']} ({nxt['ccy']}) at {datetime.fromtimestamp(nxt['t'], timezone.utc):%Y-%m-%d %H:%M} UTC.")
        return "\n".join(lines)

    # ---------- 2. crypto implied volatility, funding, open interest ----------
    def _dvol(self, now):
        out, bad = {}, []
        ms = int(now * 1000)
        for cur in ("BTC", "ETH"):
            try:
                r = self.get_json(f"https://www.deribit.com/api/v2/public/get_volatility_index_data?currency={cur}&start_timestamp={ms - 4 * 3600 * 1000}&end_timestamp={ms}&resolution=60")
                rows = ((r or {}).get("result") or {}).get("data") or []
                out[cur] = {"dvol": num(rows[-1][4]), "at": rows[-1][0] / 1000}
                if out[cur]["dvol"] is None: raise ValueError("no DVOL reading")
            except Exception as e: bad.append(f"{cur} {type(e).__name__}")
            try:
                r = self.get_json(f"https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency={cur}&kind=option")
                iv = parse_atm_iv((r or {}).get("result") or [], now)
                if iv and cur in out: out[cur].update(iv)
            except Exception: pass         # near-term ATM IV is a bonus; the DVOL alone is enough
        if not any(v.get("dvol") for v in out.values()): raise RuntimeError("no DVOL: " + ", ".join(bad))
        return out, ("partial: " + ", ".join(bad)) if bad else ""

    def _deriv(self, now):
        out, bad = {}, []
        for asset, sym in (("BTC", "BTCUSDT"), ("ETH", "ETHUSDT")):
            try:
                p = self.get_json(f"https://fapi.binance.com/fapi/v1/premiumIndex?symbol={sym}")
                o = self.get_json(f"https://fapi.binance.com/fapi/v1/openInterest?symbol={sym}")
                out[asset] = {"funding": num(p["lastFundingRate"]), "oi": num(o["openInterest"]), "src": "Binance"}
                if out[asset]["funding"] is None or not out[asset]["oi"]: raise ValueError("empty reply")
            except Exception as e: bad.append(f"Binance {asset} {type(e).__name__}")
        if len(out) < 2:           # Binance refuses some regions (HTTP 451): Hyperliquid's public numbers fill in
            try:
                r = self.get_json("https://api.hyperliquid.xyz/info", {"type": "metaAndAssetCtxs"}, None)
                for a, d in parse_hl_ctx(r).items():
                    if a not in out: out[a] = d
            except Exception as e: bad.append(f"Hyperliquid {type(e).__name__}")
        if not out: raise RuntimeError("; ".join(bad)[:150])
        with self.lock:
            for a, d in out.items():
                hist = self.oi.setdefault(a, []); hist.append((now, d["oi"])); del hist[:-80]
                d["oi_1h"], d["oi_4h"] = oi_change(hist, now, 3600), oi_change(hist, now, 4 * 3600)
        return out, ("; ".join(bad) if bad else "") + (" (open interest change needs an hour of samples)" if not any(d.get("oi_1h") is not None for d in out.values()) else "")

    def vol_floor(self, kind, asset=None, now=None):
        """A per-second price volatility the 15-minute rules should not go under: the options market's own, when that reading is under 3 hours old."""
        now = now or self.now()
        if kind == "crypto":
            d, age = (self.get("dvol") or {}).get({"Bitcoin": "BTC", "Ethereum": "ETH"}.get(asset, asset)), self.age("dvol", now)
            if not d or age is None or age > 3 * 3600: return None
            iv = d.get("atm_iv") or d.get("dvol")
            return iv / 100 / math.sqrt(365 * 86400) if iv else None
        if kind == "stocks":
            v, age = self.get("vix"), self.age("vix", now)
            if not v or age is None or age > 3 * 3600 or not v.get("vix"): return None
            return v["vix"] / 100 / math.sqrt(252 * 6.5 * 3600)       # VIX is a yearly figure: 252 days of 6.5 trading hours
        return None

    def derivs_context(self, sym, now=None):
        """A sentence for the Skeptic when funding or open interest is extreme for a coin ('BTC/USD'); '' when normal or unknown."""
        now = now or self.now()
        d, age = (self.get("deriv") or {}).get(sym.split("/")[0]), self.age("deriv", now)
        if not d or age is None or age > 3600: return ""
        f = d["funding"] * (8 if d.get("src") == "Hyperliquid" else 1)       # Hyperliquid's rate is hourly, Binance's per 8 hours
        bits = []
        if abs(f) >= FUNDING_EXTREME: bits.append(f"funding is {f:+.3%} per 8 hours, {'longs are paying a lot: crowded longs, a flush lower is a risk' if f > 0 else 'shorts are paying a lot: crowded shorts, a squeeze higher is a risk'}")
        if (d.get("oi_1h") or 0) >= OI_SURGE_1H or (d.get("oi_4h") or 0) >= OI_SURGE_4H:
            bits.append(f"open interest is up {d.get('oi_1h') or 0:+.1%} in 1h and {d.get('oi_4h') or 0:+.1%} in 4h, new leverage is piling in")
        return f"{sym.split('/')[0]} derivatives: " + "; ".join(bits) + "." if bits else ""

    # ---------- 3. VIX and earnings ----------
    def _vix(self, now):
        try:
            r = self.get_json("https://query1.finance.yahoo.com/v8/finance/chart/%5EVIX?interval=15m&range=1d")
            meta = r["chart"]["result"][0]["meta"]
            v = num(meta["regularMarketPrice"])
            if not v: raise ValueError("no price")
            return {"vix": v, "at": meta.get("regularMarketTime"), "src": "Yahoo"}
        except Exception as e1:
            r = self.get_json("https://cdn.cboe.com/api/global/delayed_quotes/quotes/_VIX.json")
            v = num(((r or {}).get("data") or {}).get("current_price"))
            if not v: raise RuntimeError(f"Yahoo {type(e1).__name__}, CBOE no price")
            return {"vix": v, "at": now, "src": "CBOE"}, f"Yahoo failed ({type(e1).__name__})"

    def _earnings(self, now):
        days = [datetime.fromtimestamp(now + i * 86400, timezone.utc).strftime("%Y-%m-%d") for i in range(0, 3)]
        out, src = {}, ""
        if self.key("FINNHUB_API_KEY"):
            try:
                r = self.get_json(f"https://finnhub.io/api/v1/calendar/earnings?from={days[0]}&to={days[-1]}", None, {"X-Finnhub-Token": self.key("FINNHUB_API_KEY")})
                out, src = parse_finnhub_earnings(r), "Finnhub"
            except Exception: out = {}
        if not out:
            for d in days:
                r = self.get_json(f"https://api.nasdaq.com/api/calendar/earnings?date={d}", None, {"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
                for sym, t in parse_nasdaq_earnings(r, d).items(): out.setdefault(sym, t)      # the earliest report wins
            src = "Nasdaq"
        return out, f"{len(out)} reports in 3 days ({src})"

    def earnings_soon(self, sym, hours=24, now=None):
        """Seconds until a report for this stock if it is due within `hours` (or reported in the last two hours), else None."""
        now = now or self.now()
        t = (self.get("earnings") or {}).get(sym.upper())
        if t is None or self.age("earnings", now) is None: return None
        return t - now if -7200 <= t - now <= hours * 3600 else None

    # ---------- 4. FAA ----------
    def _faa(self, now):
        text = self.get_text("https://nasstatus.faa.gov/api/airport-status-information")
        return parse_faa(text), ""

    def faa_lines(self, now=None):
        """One plain line per active disruption at a top hub, for the TSA veto. [] when there are none or the feed has not loaded."""
        now = now or self.now()
        d, age = self.get("faa"), self.age("faa", now)
        if not d or age is None or age > 1800: return []
        return [f"FAA: {x['kind']} at {x['airport']}" + (f" ({x['reason']})" if x.get("reason") else "") for x in d["hubs"]]

    # ---------- 5. news wires ----------
    def _wires(self, now):
        items, bad = [], []
        for name, url, kind in WIRES:
            try: items += [dict(i, source=name, kind=kind) for i in parse_rss(self.get_text(url))[:25]]
            except Exception as e: bad.append(f"{name} {type(e).__name__}")
        if not items: raise RuntimeError("no wire answered: " + ", ".join(bad))
        items.sort(key=lambda i: -(i.get("t") or 0))
        return items[:120], ("down: " + ", ".join(bad)) if bad else ""

    def wire_heads(self, kind, now=None, words=None, limit=6):
        """Fresh headlines from the wires for 'fx' (Fed, ECB, BoJ) or 'crypto' (CoinDesk, The Block), newest first, as 'title (source)'."""
        now = now or self.now()
        out = []
        for i in self.get("wires") or []:
            if i["kind"] == kind and i.get("t") and now - i["t"] <= WIRE_FRESH and (words is None or words.search(i["title"])): out.append(f"{i['title'][:160]} ({i['source']})")
        return out[:limit]

    # ---------- 6. NWS stations ----------
    def _nws(self, now):
        hdr = {"User-Agent": f"({self.env.get('SEC_USER_AGENT') or UA_NOTE})", "Accept": "application/geo+json"}
        out, bad = {}, []
        for city, (icao, loc, off) in STATIONS.items():
            row = {}
            try:
                midnight = int((now + off * 3600) // 86400 * 86400 - off * 3600)
                start = datetime.fromtimestamp(midnight, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                row.update(parse_observations(self.get_json(f"https://api.weather.gov/stations/{icao}/observations?start={start}&limit=500", None, hdr)))
                row["day"] = datetime.fromtimestamp(now + off * 3600, timezone.utc).strftime("%Y-%m-%d")
            except Exception as e: bad.append(f"{city} obs {type(e).__name__}")
            try:
                lst = self.get_json(f"https://api.weather.gov/products/types/CLI/locations/{loc}", None, hdr)
                pid = ((lst or {}).get("@graph") or [{}])[0].get("id")
                if pid: row.update(parse_cli(self.get_json(f"https://api.weather.gov/products/{pid}", None, hdr)))
            except Exception as e: bad.append(f"{city} CLI {type(e).__name__}")
            if row: out[city] = row
        if not out: raise RuntimeError("no station answered: " + ", ".join(bad)[:120])
        return out, ("partial: " + ", ".join(bad[:4])) if bad else ""

    def station(self, city, now=None):
        """{'high_f', 'last_obs', 'day', 'cli_high', 'cli_date'} for a settlement city, or None."""
        now = now or self.now()
        age = self.age("nws", now)
        return (self.get("nws") or {}).get(city) if age is not None and age <= 3 * 3600 else None

    # ---------- 7. Polymarket reference odds ----------
    def _poly(self, now):
        out, bad = {}, []
        start = int(now // 900 * 900)
        for asset in ("btc", "eth"):
            for k in range(-1, 3):
                slug = f"{asset}-updown-15m-{start + 900 * k}"
                try:
                    p = parse_poly_updown(self.get_json(f"https://gamma-api.polymarket.com/markets?slug={slug}"))
                    if p: out[slug] = p
                except Exception as e: bad.append(f"{slug[-14:]} {type(e).__name__}")
        if not out and bad and len(bad) >= 6: raise RuntimeError("; ".join(bad[:2]))
        return out, f"{len(out)} 15-minute markets found" + ("" if out else " (none open right now, or Polymarket does not list this window)")

    def poly_mid(self, m, now=None):
        """Polymarket's 'up' price for the same coin and 15-minute window as a Kalshi market, as (price, liquidity), or None. Only 15-minute up/down markets overlap
        with a rule's bets; the rules' other markets have no Polymarket twin."""
        now = now or self.now()
        age = self.age("poly", now)
        asset = {"Bitcoin": "btc", "Ethereum": "eth"}.get(m.get("asset"))
        if not asset or age is None or age > 600 or not m.get("end"): return None
        end = int(round(m["end"] / 900) * 900)
        if abs(m["end"] - end) > 60: return None
        got = (self.get("poly") or {}).get(f"{asset}-updown-15m-{end - 900}")
        return (got["up"], got["liquidity"]) if got else None


# ---------- parsers: plain functions of a reply, so they can be tested on saved examples ----------
def parse_finnhub_calendar(r):
    out = []
    for x in (r or {}).get("economicCalendar") or []:
        name, imp = str(x.get("event") or ""), str(x.get("impact") or "").lower()
        if imp not in ("high", "3") or not MACRO_WORDS.search(name): continue
        try: t = datetime.strptime(str(x["time"])[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
        except (KeyError, ValueError): continue
        c = str(x.get("country") or "").upper()
        out.append({"t": t, "name": name[:80], "ccy": "US" if c == "US" else "JP" if c == "JP" else "EU" if c in ("EU", "EZ", "DE", "FR", "IT") else c, "src": "Finnhub"})
    return out


def parse_fred_dates(r, rid):
    name, ccy, h, mi = FRED_RELEASES[rid]
    return [{"t": et_to_utc(x["date"], h, mi), "name": name, "ccy": ccy, "src": "FRED"} for x in (r or {}).get("release_dates") or [] if re.match(r"\d{4}-\d{2}-\d{2}$", str(x.get("date")))]


def parse_fred_series(r, kind):
    obs = [(o["date"], num(o.get("value"))) for o in (r or {}).get("observations") or [] if num(o.get("value")) is not None]
    if not obs: raise ValueError("no observations")
    d, v = obs[0]
    if kind in ("cpi", "core"):
        if len(obs) < 13: raise ValueError("under 13 months")
        hist = [(obs[i][1] / obs[i + 12][1] - 1) * 100 for i in range(1, 3) if len(obs) > i + 12]      # the two months before the latest
        return {"date": d, "yoy": (v / obs[12][1] - 1) * 100, "hist": hist}
    if kind == "payrolls":
        if len(obs) < 2: raise ValueError("under 2 months")
        return {"date": d, "change": v - obs[1][1]}
    return {"date": d, "value": v}


def parse_nowcast(r):
    """Find the CPI and core CPI nowcast in the Cleveland Fed chart file. The file's layout is not documented, so this looks for chart series by name."""
    found, label = {}, ""

    def walk(x):
        nonlocal label
        if isinstance(x, dict):
            nm = str(x.get("seriesname") or x.get("name") or "")
            data = x.get("data")
            if nm and isinstance(data, list):
                vals = [num(d.get("value") if isinstance(d, dict) else d) for d in data]
                vals = [v for v in vals if v is not None]
                if vals and re.search(r"cpi", nm, re.I) and not re.search(r"actual", nm, re.I): found.setdefault("core CPI" if re.search(r"core", nm, re.I) else "CPI", vals[-1])
            if not label and isinstance(x.get("chart"), dict) and x["chart"].get("caption"): label = str(x["chart"]["caption"])[:60]
            for v in x.values(): walk(v)
        elif isinstance(x, list):
            for v in x: walk(v)
    walk(r)
    if not found: raise ValueError("unexpected format: no CPI series found")
    return dict(found, label=label)


def parse_atm_iv(rows, now):
    """Near-term at-the-money implied volatility from Deribit's option book summaries: the nearest expiry at least 6 hours out, strike nearest the price."""
    best = None
    for x in rows:
        try:
            _, ex, strike, cp = str(x["instrument_name"]).split("-")
            t = datetime.strptime(ex, "%d%b%y").replace(hour=8, tzinfo=timezone.utc).timestamp()      # Deribit options expire at 08:00 UTC
            iv, under = num(x.get("mark_iv")), num(x.get("underlying_price"))
            if not iv or not under or t - now < 6 * 3600: continue
        except (KeyError, ValueError): continue
        key = (t, abs(float(strike) - under))
        if best is None or key < best[0]: best = (key, t, [iv])
        elif key == best[0]: best[2].append(iv)
    return {"atm_iv": sum(best[2]) / len(best[2]), "atm_expiry": datetime.fromtimestamp(best[1], timezone.utc).strftime("%Y-%m-%d")} if best else None


def parse_hl_ctx(r):
    meta, ctxs = r[0]["universe"], r[1]
    out = {}
    for u, c in zip(meta, ctxs):
        if u.get("name") in ("BTC", "ETH"):
            px = num(c.get("markPx")) or 0
            out[u["name"]] = {"funding": num(c.get("funding")), "oi": (num(c.get("openInterest")) or 0) * px, "src": "Hyperliquid"}
    return out


def oi_change(hist, now, span):
    """Open interest now against the sample closest to `span` seconds ago (within a quarter of the span); None without one."""
    if len(hist) < 2: return None
    t, v = min(hist[:-1], key=lambda x: abs(x[0] - (now - span)))
    return hist[-1][1] / v - 1 if v and abs(t - (now - span)) <= span / 4 else None


def parse_finnhub_earnings(r):
    out = {}
    for x in (r or {}).get("earningsCalendar") or []:
        sym, day = str(x.get("symbol") or "").upper(), str(x.get("date") or "")
        if sym and re.match(r"\d{4}-\d{2}-\d{2}$", day): out[sym] = report_time(day, str(x.get("hour") or ""))
    return out


def parse_nasdaq_earnings(r, day):
    out = {}
    for x in (((r or {}).get("data") or {}).get("rows") or []):
        sym = str(x.get("symbol") or "").upper()
        if sym: out[sym] = report_time(day, {"time-pre-market": "bmo", "time-after-hours": "amc"}.get(str(x.get("time")), ""))
    return out


def report_time(day, hour):
    """Before the open 7:00, after the close 16:15 (Eastern), otherwise noon when the time of day is unknown."""
    return et_to_utc(day, *{"bmo": (7, 0), "amc": (16, 15)}.get(hour, (12, 0)))


def parse_faa(text):
    """Active ground stops, delay programs and closures at the top hubs from the FAA status XML."""
    root = ET.fromstring(text.strip())
    hubs, total = [], 0
    for dt in root.iter("Delay_type"):
        kind = (dt.findtext("Name") or "delay").strip().lower()
        for node in dt.iter():
            a = (node.findtext("ARPT") or "").strip().upper()
            if not a: continue
            total += 1
            if a in HUBS: hubs.append({"airport": a, "kind": kind, "reason": (node.findtext("Reason") or "").strip().lower()[:40]})
    return {"hubs": hubs, "total": total, "update": (root.findtext("Update_Time") or "").strip()}


def parse_rss(text):
    root = ET.fromstring(text.strip())
    out = []
    for it in list(root.iter("item")) + [e for e in root.iter() if e.tag.endswith("}entry") or e.tag == "entry"]:
        def find(*names):
            for e in it.iter():
                if e.tag.split("}")[-1] in names and (e.text or "").strip(): return e.text.strip()
        title, stamp = find("title"), find("pubDate", "published", "updated", "date")
        if not title: continue
        t = None
        try: t = parsedate_to_datetime(stamp).timestamp()
        except Exception:
            try: t = datetime.fromisoformat((stamp or "").replace("Z", "+00:00")).timestamp()
            except Exception: pass
        out.append({"title": re.sub(r"\s+", " ", title), "t": t})
    return out


def parse_observations(r):
    """The day's highest reading from NWS station observations (temperature in degrees C), as whole degrees F, and when the last one was."""
    temps, last = [], 0
    for f in (r or {}).get("features") or []:
        p = f.get("properties") or {}
        c = num((p.get("temperature") or {}).get("value"))
        if c is None: continue
        try: ts = datetime.fromisoformat(str(p["timestamp"]).replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError): continue
        temps.append(c * 9 / 5 + 32); last = max(last, ts)
    if not temps: raise ValueError("no temperatures")
    return {"high_f": round(max(temps)), "high_raw": round(max(temps), 1), "obs": len(temps), "last_obs": last}


def parse_cli(r):
    text = str((r or {}).get("productText") or "")
    hi = re.search(r"^\s*MAXIMUM\s+(-?\d+)", text, re.M)
    day = re.search(r"CLIMATE SUMMARY FOR ([A-Z]+ \d{1,2} \d{4})", text)
    if not hi: raise ValueError("no MAXIMUM line")
    d = datetime.strptime(day.group(1).title(), "%B %d %Y").strftime("%Y-%m-%d") if day else None
    return {"cli_high": int(hi.group(1)), "cli_date": d}


def parse_poly_updown(r):
    for m in r or []:
        outs = [str(o).strip().lower() for o in json.loads(m["outcomes"]) ] if isinstance(m.get("outcomes"), str) else [str(o).lower() for o in m.get("outcomes") or []]
        prices = [num(p) for p in (json.loads(m["outcomePrices"]) if isinstance(m.get("outcomePrices"), str) else m.get("outcomePrices") or [])]
        if "up" in outs and len(prices) == len(outs) and prices[outs.index("up")] is not None:
            return {"up": prices[outs.index("up")], "liquidity": num(m.get("liquidityNum")) or num(m.get("liquidity")) or 0.0}
    return None


# ---------- parsers for the commodity, gas, GDPNow and Fed-path feeds (written from the documented formats) ----------
def pick_pyth(rows, prefer):
    """The (feed id, symbol) in a Hermes price_feeds list whose symbol is exactly one of `prefer`, else one that contains the last word of it. None when nothing fits."""
    items = []
    for r in rows or []:
        sym = ((r or {}).get("attributes") or {}).get("symbol") or ""
        if (r or {}).get("id"): items.append((str(r["id"]).lower().removeprefix("0x"), sym))
    for want in prefer:
        for i, s in items:
            if s == want or s.endswith("." + want) or s.endswith("." + want + "/USD"): return i, s
    for i, s in items:
        if prefer and prefer[-1].upper() in s.upper() and not re.search(r"\d{2}/", s): return i, s
    return None


def parse_pyth(r):
    """{feed id: (price, publish time)} from a Hermes latest-price reply."""
    out = {}
    for p in (r or {}).get("parsed") or []:
        pr = p.get("price") or {}
        v, e, t = num(pr.get("price")), num(pr.get("expo")), num(pr.get("publish_time"))
        if v is None or e is None or not t: continue
        price = v / 10 ** int(-e) if e < 0 else v * 10 ** int(e)
        if price > 0: out[str(p.get("id", "")).lower().removeprefix("0x")] = (price, float(t))
    return out


def parse_aaa(text, now):
    """The AAA national regular average and its comparison rows from the page's text: 'Current Avg. $3.123 Yesterday Avg. ...'. The first price in each row is regular."""
    t = re.sub(r"<[^>]+>", " ", text or ""); t = re.sub(r"\s+", " ", t)
    row = lambda label: (lambda m: float(m.group(1)) if m else None)(re.search(label + r"\s*(?:Avg\.?|Average)?:?\s*\$?\s*(\d\.\d{2,3})", t, re.I))
    cur = row("Current")
    if cur is None:
        m = re.search(r"National Average[^$]{0,60}\$\s*(\d\.\d{2,3})", t, re.I)
        cur = float(m.group(1)) if m else None
    if cur is None or not 1.0 < cur < 10.0: raise ValueError("no national average on the page")
    out = {"now": cur, "yesterday": row("Yesterday"), "week": row("Week Ago"), "month": row("Month Ago"), "year": row("Year Ago"), "at": now}
    out["drift"] = (cur - out["week"]) / 7 if out["week"] else ((cur - out["yesterday"]) if out["yesterday"] else 0.0)
    return out


def parse_gdpnow(text):
    """The latest GDPNow growth estimate and its date from the Atlanta Fed page text."""
    t = re.sub(r"<[^>]+>", " ", text or ""); t = re.sub(r"\s+", " ", t)
    m = re.search(r"latest GDPNow estimate[^.]{0,120}?(-?\d+\.\d)\s*percent[^.]{0,40}?on\s+([A-Z][a-z]+\s+\d{1,2})", t, re.I)
    if not m: raise ValueError("no GDPNow estimate on the page")
    v = float(m.group(1))
    if abs(v) > 30: raise ValueError("estimate out of range")
    return {"gdp": v, "date": m.group(2), "src": "Atlanta Fed"}


def parse_zq(r):
    """The average fed funds rate implied by the front-month 30-day futures (100 minus the price), from a Yahoo chart reply."""
    meta = r["chart"]["result"][0]["meta"]
    p = num(meta.get("regularMarketPrice"))
    if not p or not 80 < p < 100: raise ValueError("no futures price")
    return round(100 - p, 3)


def parse_poly_fed(r):
    """[(question, yes price)] for open Fed decision markets in a Polymarket search reply, most liquid first."""
    rows = []
    for ev in (r or {}).get("events") or []:
        for m in ev.get("markets") or []:
            q = str(m.get("question") or "")
            if not re.search(r"\b(fed|fomc|bps|basis points|rate)\b", q, re.I) or m.get("closed"): continue
            try:
                outs, prices = json.loads(m["outcomes"]) if isinstance(m.get("outcomes"), str) else m.get("outcomes"), json.loads(m["outcomePrices"]) if isinstance(m.get("outcomePrices"), str) else m.get("outcomePrices")
                yes = float(prices[[str(o).lower() for o in outs].index("yes")])
            except Exception: continue
            rows.append((num(m.get("liquidity")) or 0.0, q[:90], yes))
    rows.sort(key=lambda x: -x[0])
    return [(q, y) for _, q, y in rows[:6]]
