"""Headlines for one market, from Alpaca's news feed. Cached, so the model is not fed (and Alpaca not asked) on every candle."""
import time
import urllib.parse

NEWS = "https://data.alpaca.markets/v1beta1/news"
KEEP, DAYS, FRESH = 6, 3, 600  # headlines kept per market, how far back to look, seconds before asking Alpaca again


class SymbolNews:
    def __init__(self, get_json, auth, fallback=None, log=print):
        self.get_json, self.auth, self.fallback, self.log = get_json, auth, fallback, log
        self.cache, self.warned = {}, set()

    def __call__(self, symbol, now=None):
        now = time.time() if now is None else now
        hit = self.cache.get(symbol)
        if hit and now - hit[0] < FRESH:
            return hit[1]
        try:
            if not self.auth: raise RuntimeError("no Alpaca keys")
            since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - DAYS * 86400))
            q = urllib.parse.urlencode({"symbols": symbol, "limit": 10, "sort": "desc", "start": since})
            items = (self.get_json(f"{NEWS}?{q}", headers=self.auth) or {}).get("news", [])
            out = [self.line(i) for i in items if i.get("headline")][:KEEP]
        except Exception as e:  # Alpaca said no (plan limit, bad keys, network): use the general feeds, say so once
            if symbol not in self.warned:
                self.warned.add(symbol)
                self.log(f"News problem for {symbol}: {type(e).__name__} {getattr(e, 'code', '')} {e}; using the general Fed/SEC feeds".strip())
            out = self.fallback() if self.fallback else []
            self.cache[symbol] = (now - FRESH + 60, out)  # try Alpaca again in a minute
            return out
        self.warned.discard(symbol)
        self.cache[symbol] = (now, out)
        return out

    @staticmethod
    def line(item):
        return f"{item['headline']} ({item.get('source', 'news')})"
