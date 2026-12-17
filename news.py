"""Headlines for one market, merged from every news source that has a key set. Cached, so neither the sources nor the model are hit on every candle.

Sources (each optional, each fails on its own):
  Alpaca (Benzinga)  APCA_API_KEY_ID + APCA_API_SECRET_KEY   stocks and crypto, per symbol
  Finnhub            FINNHUB_API_KEY                          company news for stocks, general market news, crypto news
  CryptoPanic        CRYPTOPANIC_API_KEY                      crypto only, per coin
  Free feeds         no key                                   public RSS: Decrypt and Cointelegraph (crypto), MarketWatch MarketPulse
                                                              (markets and the economy), Federal Reserve monetary-policy releases
If every configured source fails, the general Fed/SEC feeds from the Watch tab are used instead.
"""
import html
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
import threading
import time
import urllib.parse
from datetime import datetime, timezone

ALPACA = "https://data.alpaca.markets/v1beta1/news"
FINNHUB = "https://finnhub.io/api/v1"
PANIC = ("https://cryptopanic.com/api/developer/v2/posts/", "https://cryptopanic.com/api/v1/posts/")  # newer address first
# Public RSS feeds, free and keyless. Used for this app's own reading (personal use); check each site's terms before selling the app.
FREE = {"Decrypt": ("https://decrypt.co/feed", "crypto"),
        "Cointelegraph": ("https://cointelegraph.com/rss", "crypto"),
        "MarketWatch": ("https://feeds.content.dowjones.io/public/rss/mw_marketpulse", "market"),
        "Federal Reserve": ("https://www.federalreserve.gov/feeds/press_monetary.xml", "all")}
INDEX_FUNDS = {"SPY", "QQQ", "DIA", "IWM", "VOO", "VTI", "TLT"}   # broad funds: general market news is their news
KEEP, DAYS, FRESH = 8, 3, 600  # headlines kept per market, days back, seconds before asking again
COINS = {"BTC": ("bitcoin", "btc"), "ETH": ("ethereum", "ether", "eth"), "SOL": ("solana", "sol"), "XRP": ("xrp", "ripple"),
         "DOGE": ("dogecoin", "doge"), "ADA": ("cardano", "ada"), "LTC": ("litecoin", "ltc"), "AVAX": ("avalanche", "avax"),
         "LINK": ("chainlink",), "DOT": ("polkadot",), "BCH": ("bitcoin cash", "bch"), "SHIB": ("shiba inu", "shib"), "PEPE": ("pepe",),
         "UNI": ("uniswap",), "AAVE": ("aave",), "SUI": ("sui",), "HYPE": ("hyperliquid", "hype token"), "TRUMP": ("trump coin", "trump memecoin", "$trump"),
         "BNB": ("bnb", "binance coin"), "TON": ("toncoin",), "TRX": ("tron", "trx"), "ARB": ("arbitrum",), "APT": ("aptos",), "NEAR": ("near protocol",),
         "XLM": ("stellar", "xlm"), "HBAR": ("hedera", "hbar"), "FIL": ("filecoin",), "ENA": ("ethena",), "WIF": ("dogwifhat",), "BONK": ("bonk",)}


def http_get(url, timeout=8):
    """Raw bytes of a feed. Short timeout: a slow site must never hold up a decision."""
    req = urllib.request.Request(url, headers={"User-Agent": os.environ.get("WATCH_USER_AGENT", "paperdesk personal news reader"),
                                               "Accept": "application/rss+xml, application/xml, text/xml"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(2_000_000)


def rss_rows(raw, source):
    """[(published, title, source, url, summary)] from an RSS 2.0 feed."""
    out = []
    for item in ET.fromstring(raw).iter("item"):
        title = plain(item.findtext("title") or "")
        if not title: continue
        try: t = parsedate_to_datetime((item.findtext("pubDate") or "").strip()).timestamp()
        except Exception: t = None
        out.append((t, title, source, (item.findtext("link") or "").strip(), plain(item.findtext("description") or "")[:400]))
    return out[:40]


def is_crypto(symbol):
    return "/" in symbol


def is_fx(symbol):
    return bool(re.match(r"^[A-Z]{3}_[A-Z]{3}$", str(symbol)))


def when(value):
    """Seconds since 1970 from an epoch number or an ISO-8601 string; None if it is neither."""
    try:
        if isinstance(value, (int, float)): return float(value)
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    except (ValueError, TypeError):
        return None


def age(seconds):
    if seconds < 90 * 60: return f"{max(1, round(seconds / 60))} min ago"
    if seconds < 36 * 3600: return f"{round(seconds / 3600)} h ago"
    return f"{round(seconds / 86400)} d ago"


def plain(text):
    """A headline with any HTML tags and entities removed."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", "", str(text)))).strip()


def key_of(title):
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()[:60]


EXTRA_NAMES = {}   # base symbol -> extra names learned from the news filter report (see newsaudit.Audit)


def mentions(symbol, text):
    base = symbol.split("/")[0].upper()
    words = tuple(COINS.get(base, (base.lower(),))) + tuple(EXTRA_NAMES.get(base, ()))
    return any(re.search(r"\b" + re.escape(w) + r"\b", text.lower()) for w in words)


class SymbolNews:
    def __init__(self, get_json, env, alpaca_auth, fallback=None, log=print, get_raw=None):
        self.get_json, self.env, self.alpaca_auth, self.fallback, self.log = get_json, env, alpaca_auth, fallback, log
        self.get_raw = get_raw                      # fetches a feed's bytes; None turns the free feeds off
        self.cache, self.warned, self.general, self.shown = {}, set(), {}, {}
        self.feeds = {}                             # feed name -> (fetched at, rows); shared by every market
        self.audit = None                           # a newsaudit.Audit; records what reached the News bot and what was cut

    def sources(self):
        """Names of the sources that have a key, for the logs and the Settings page."""
        return [n for n, on in (("Alpaca", bool(self.alpaca_auth)), ("Finnhub", bool(self.env.get("FINNHUB_API_KEY"))),
                                ("CryptoPanic", bool(self.env.get("CRYPTOPANIC_API_KEY")))) if on] + (list(FREE) if self.get_raw else [])

    # --- one function per source: each returns [(published, title, source)] or raises ---
    def alpaca(self, symbol, now):
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - DAYS * 86400))
        q = urllib.parse.urlencode({"symbols": symbol, "limit": 10, "sort": "desc", "start": since})
        items = (self.get_json(f"{ALPACA}?{q}", headers=self.alpaca_auth) or {}).get("news", [])
        return [(when(i.get("created_at")), i["headline"], i.get("source") or "Benzinga", i.get("url")) for i in items if i.get("headline")]

    def finnhub_get(self, path, params):
        reply = self.get_json(f"{FINNHUB}/{path}?" + urllib.parse.urlencode(params), headers={"X-Finnhub-Token": self.env["FINNHUB_API_KEY"]})
        return reply if isinstance(reply, list) else []

    def finnhub_general(self, category, now):
        hit = self.general.get(category)
        if not (hit and now - hit[0] < FRESH):
            hit = self.general[category] = (now, self.finnhub_get("news", {"category": category}))
        return hit[1]

    def finnhub(self, symbol, now):
        row = lambda i: (when(i.get("datetime")), i["headline"], i.get("source") or "Finnhub", i.get("url"))
        if is_crypto(symbol):
            return [row(i) for i in self.finnhub_general("crypto", now) if i.get("headline") and mentions(symbol, i["headline"] + " " + str(i.get("summary", "")))]
        day = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))
        own = [row(i) for i in self.finnhub_get("company-news", {"symbol": symbol, "from": day(now - DAYS * 86400), "to": day(now)}) if i.get("headline")]
        if len(own) >= 3: return own
        # index funds like SPY and QQQ have little company news of their own: top up with the general market feed
        return own + [row(i) for i in sorted(self.finnhub_general("general", now), key=lambda i: -(i.get("datetime") or 0))[:5] if i.get("headline")]

    def panic(self, symbol, now):
        base = symbol.split("/")[0].upper()
        last = None
        for url in PANIC:  # the address changed once; try the new one, then the old one
            try:
                q = urllib.parse.urlencode({"auth_token": self.env["CRYPTOPANIC_API_KEY"], "currencies": base, "public": "true"})
                items = (self.get_json(f"{url}?{q}") or {}).get("results", [])
                return [(when(i.get("published_at")), i["title"], (i.get("source") or {}).get("title") or "CryptoPanic", i.get("url"))
                        for i in items if i.get("title")]
            except Exception as e:
                last = e
        raise last

    def feed(self, name, now):
        """One free feed's rows, fetched at most every 10 minutes whether it worked or not. A broken feed gives [] and is logged once."""
        hit = self.feeds.get(name)
        if hit and now - hit[0] < FRESH: return hit[1]
        rows = []
        try:
            rows = rss_rows(self.get_raw(FREE[name][0]), name)
            self.warned.discard(("feed", name))
        except Exception as e:
            if ("feed", name) not in self.warned:
                self.warned.add(("feed", name)); self.log(f"News problem: free feed {name}: {type(e).__name__} {e}")
        self.feeds[name] = (now, rows)
        return rows

    def free(self, symbol, now):
        base, crypto, out = symbol.split("/")[0].upper(), is_crypto(symbol), []
        for name, (_, kind) in FREE.items():
            if kind == "crypto" and not crypto: continue
            rows = self.feed(name, now)
            if kind == "crypto" or (kind == "market" and base not in INDEX_FUNDS and not is_fx(symbol)):
                rows = [r for r in rows if mentions(symbol, r[1] + " " + r[4])]      # only stories about this coin or company
            elif kind == "market":                                                # an index fund or a currency: the latest market headlines
                rows = sorted(rows, key=lambda r: -(r[0] or 0))[:5]               # an index fund: the latest market headlines
            out += [r[:4] for r in rows]
        return out

    # --- put them together ---
    def __call__(self, symbol, now=None):
        now = time.time() if now is None else now
        hit = self.cache.get(symbol)
        if hit and now - hit[0] < FRESH:
            return hit[1]
        found, worked = [], 0
        fx = is_fx(symbol)                                  # currencies: no company or coin news, only the market and the Fed
        for name, fn, ready in (("Alpaca", self.alpaca, bool(self.alpaca_auth) and not fx),
                                ("Finnhub", self.finnhub, bool(self.env.get("FINNHUB_API_KEY")) and not fx),
                                ("CryptoPanic", self.panic, bool(self.env.get("CRYPTOPANIC_API_KEY")) and is_crypto(symbol)),
                                ("Free feeds", self.free, bool(self.get_raw))):
            if not ready: continue
            try:
                got = fn(symbol, now)
                found += got
                if got or name != "Free feeds": worked += 1        # empty free feeds still leave room for the Fed/SEC fallback
                self.warned.discard((name, symbol))
            except Exception as e:  # one source failing never stops the others; say so once per source and market
                if (name, symbol) not in self.warned:
                    self.warned.add((name, symbol))
                    self.log(f"News problem: {name} for {symbol}: {type(e).__name__} {getattr(e, 'code', '')} {e}".replace("  ", " "))
        if not worked:  # nothing configured, or everything failed: the general feeds are better than silence
            out = self.fallback() if self.fallback else []
            self.cache[symbol] = (now - FRESH + 60, out)  # look again in a minute
            self.shown[symbol] = {"at": now, "fallback": True, "items": [{"title": str(t), "source": "Fed / SEC feed", "t": 0, "url": ""} for t in out]}
            return out
        seen, out, items = set(), [], []
        for t, title, src, url in sorted(found, key=lambda r: -(r[0] or 0)):
            k = key_of(title)
            if not k or k in seen or (t and now - t > DAYS * 86400): continue
            seen.add(k)
            out.append(f"{title} ({src}{', ' + age(max(0, now - t)) if t else ''})")
            items.append({"title": plain(title)[:300], "source": str(src)[:60], "t": t or 0, "url": url if str(url or "").startswith(("https://", "http://")) else ""})
            if len(out) == KEEP: break
        if self.audit:
            try: self.audit.saw(symbol, [(t, title, src) for t, title, src, url in found], {key_of(i["title"]) for i in items}, now)
            except Exception as e: self.log(f"News audit problem: {type(e).__name__} {e}")
        self.cache[symbol] = (now, out)
        self.shown[symbol] = {"at": now, "fallback": False, "items": items}
        return out

    def items(self, symbol, now=None):
        """The same headlines the News bot reads for this market, as structured rows for the News tab: {at, fallback, items:[{title, source, t, url}]}."""
        self(symbol, now)
        return self.shown.get(symbol) or {"at": 0, "fallback": False, "items": []}


class Feed:
    """Keeps the News tab's headlines fresh in the background so a page load never waits on the news sources."""

    def __init__(self, news, symbols, now=time.time):
        self.news, self.symbols, self.now = news, symbols, now
        self.lock, self.running = threading.Lock(), False

    def snapshot(self):
        syms = list(self.symbols())
        stale = [s for s in syms if self.now() - self.news.shown.get(s, {}).get("at", 0) > FRESH]
        if stale: self.refresh(stale)
        return {"markets": [{"symbol": s, **self.news.shown.get(s, {"at": 0, "fallback": False, "items": []})} for s in syms],
                "sources": self.news.sources(), "busy": self.running}

    def refresh(self, syms, wait=False):
        with self.lock:
            if self.running: return None
            self.running = True
        def run():
            try:
                for s in syms:
                    try: self.news.items(s, self.now())
                    except Exception as e: self.news.log(f"News feed problem: {s}: {type(e).__name__}")
            finally:
                with self.lock: self.running = False
        t = threading.Thread(target=run, daemon=True)
        t.start()
        if wait: t.join()
        return t
