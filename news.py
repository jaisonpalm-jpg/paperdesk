"""Headlines for one market, merged from every news source that has a key set. Cached, so neither the sources nor the model are hit on every candle.

Sources (each optional, each fails on its own):
  Alpaca (Benzinga)  APCA_API_KEY_ID + APCA_API_SECRET_KEY   stocks and crypto, per symbol
  Finnhub            FINNHUB_API_KEY                          company news for stocks, general market news, crypto news
  CryptoPanic        CRYPTOPANIC_API_KEY                      crypto only, per coin
If every configured source fails, the general Fed/SEC feeds from the Watch tab are used instead.
"""
import re
import time
import urllib.parse
from datetime import datetime, timezone

ALPACA = "https://data.alpaca.markets/v1beta1/news"
FINNHUB = "https://finnhub.io/api/v1"
PANIC = ("https://cryptopanic.com/api/developer/v2/posts/", "https://cryptopanic.com/api/v1/posts/")  # newer address first
KEEP, DAYS, FRESH = 8, 3, 600  # headlines kept per market, days back, seconds before asking again
COINS = {"BTC": ("bitcoin", "btc"), "ETH": ("ethereum", "ether", "eth"), "SOL": ("solana", "sol"), "XRP": ("xrp", "ripple"),
         "DOGE": ("dogecoin", "doge"), "ADA": ("cardano", "ada"), "LTC": ("litecoin", "ltc"), "AVAX": ("avalanche", "avax"),
         "LINK": ("chainlink",), "DOT": ("polkadot",), "BCH": ("bitcoin cash", "bch")}


def is_crypto(symbol):
    return "/" in symbol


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


def key_of(title):
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()[:60]


def mentions(symbol, text):
    base = symbol.split("/")[0].upper()
    words = COINS.get(base, (base.lower(),))
    return any(re.search(r"\b" + re.escape(w) + r"\b", text.lower()) for w in words)


class SymbolNews:
    def __init__(self, get_json, env, alpaca_auth, fallback=None, log=print):
        self.get_json, self.env, self.alpaca_auth, self.fallback, self.log = get_json, env, alpaca_auth, fallback, log
        self.cache, self.warned, self.general = {}, set(), {}

    def sources(self):
        """Names of the sources that have a key, for the logs and the Settings page."""
        return [n for n, on in (("Alpaca", bool(self.alpaca_auth)), ("Finnhub", bool(self.env.get("FINNHUB_API_KEY"))),
                                ("CryptoPanic", bool(self.env.get("CRYPTOPANIC_API_KEY")))) if on]

    # --- one function per source: each returns [(published, title, source)] or raises ---
    def alpaca(self, symbol, now):
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - DAYS * 86400))
        q = urllib.parse.urlencode({"symbols": symbol, "limit": 10, "sort": "desc", "start": since})
        items = (self.get_json(f"{ALPACA}?{q}", headers=self.alpaca_auth) or {}).get("news", [])
        return [(when(i.get("created_at")), i["headline"], i.get("source") or "Benzinga") for i in items if i.get("headline")]

    def finnhub_get(self, path, params):
        reply = self.get_json(f"{FINNHUB}/{path}?" + urllib.parse.urlencode(params), headers={"X-Finnhub-Token": self.env["FINNHUB_API_KEY"]})
        return reply if isinstance(reply, list) else []

    def finnhub_general(self, category, now):
        hit = self.general.get(category)
        if not (hit and now - hit[0] < FRESH):
            hit = self.general[category] = (now, self.finnhub_get("news", {"category": category}))
        return hit[1]

    def finnhub(self, symbol, now):
        row = lambda i: (when(i.get("datetime")), i["headline"], i.get("source") or "Finnhub")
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
                return [(when(i.get("published_at")), i["title"], (i.get("source") or {}).get("title") or "CryptoPanic")
                        for i in items if i.get("title")]
            except Exception as e:
                last = e
        raise last

    # --- put them together ---
    def __call__(self, symbol, now=None):
        now = time.time() if now is None else now
        hit = self.cache.get(symbol)
        if hit and now - hit[0] < FRESH:
            return hit[1]
        found, worked = [], 0
        for name, fn, ready in (("Alpaca", self.alpaca, bool(self.alpaca_auth)),
                                ("Finnhub", self.finnhub, bool(self.env.get("FINNHUB_API_KEY"))),
                                ("CryptoPanic", self.panic, bool(self.env.get("CRYPTOPANIC_API_KEY")) and is_crypto(symbol))):
            if not ready: continue
            try:
                found += fn(symbol, now)
                worked += 1
                self.warned.discard((name, symbol))
            except Exception as e:  # one source failing never stops the others; say so once per source and market
                if (name, symbol) not in self.warned:
                    self.warned.add((name, symbol))
                    self.log(f"News problem: {name} for {symbol}: {type(e).__name__} {getattr(e, 'code', '')} {e}".replace("  ", " "))
        if not worked:  # nothing configured, or everything failed: the general feeds are better than silence
            out = self.fallback() if self.fallback else []
            self.cache[symbol] = (now - FRESH + 60, out)  # look again in a minute
            return out
        seen, out = set(), []
        for t, title, src in sorted(found, key=lambda r: -(r[0] or 0)):
            k = key_of(title)
            if not k or k in seen or (t and now - t > DAYS * 86400): continue
            seen.add(k)
            out.append(f"{title} ({src}{', ' + age(max(0, now - t)) if t else ''})")
            if len(out) == KEEP: break
        self.cache[symbol] = (now, out)
        return out
