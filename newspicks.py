"""Stocks in the news: which tickers today's headlines keep naming, and how much each one moves.

Plain code gathers and measures; the Desk Lead only picks from the short list (see autopilot.news_pick).
Sources: Alpaca's news feed (articles come tagged with the tickers they cover) and Alpaca daily bars, both with the existing keys.
"""
import re
import time
import urllib.parse
from datetime import datetime, timezone

NEWS = "https://data.alpaca.markets/v1beta1/news"
BARS = "https://data.alpaca.markets/v2/stocks/bars"
STOCK_OK = re.compile(r"^[A-Z]{1,5}$")
FUNDS = {"SPY", "QQQ", "DIA", "IWM", "VOO", "VTI", "TLT", "GLD", "SLV", "XLF", "XLE", "XLK", "ARKK", "SOXL", "TQQQ", "SQQQ", "UVXY", "VXX"}
LOOK_BACK = 20 * 3600      # news since yesterday's session
MIN_ARTICLES = 2           # a single mention is noise
MIN_PRICE = 5.0
CANDIDATES = 8


def iso(t): return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tally(items, skip):
    """{ticker: [headlines]} for stock tickers the articles are tagged with, most-covered first. Funds and skipped tickers are left out."""
    out = {}
    for it in items:
        syms = [s for s in (it.get("symbols") or []) if isinstance(s, str)]
        if len(syms) > 6: continue                     # a round-up naming everything is about nothing in particular
        for s in syms:
            s = s.upper()
            if STOCK_OK.match(s) and s not in FUNDS and s not in skip:
                out.setdefault(s, []).append(str(it.get("headline") or "")[:160])
    return dict(sorted(out.items(), key=lambda kv: -len(kv[1])))


def movement(bars):
    """{price, day (last day's change), range5 (average high-to-low over the last five days, as a share of the close)} or None."""
    bars = [b for b in bars or [] if all(isinstance(b.get(k), (int, float)) for k in ("h", "l", "c")) and b["c"] > 0]
    if len(bars) < 2: return None
    last = bars[-5:]
    return {"price": bars[-1]["c"], "day": bars[-1]["c"] / bars[-2]["c"] - 1, "range5": sum((b["h"] - b["l"]) / b["c"] for b in last) / len(last)}


class Source:
    def __init__(self, get_json, auth):
        self.get_json, self.auth = get_json, auth

    def ready(self): return bool(self.auth)

    def headlines(self, now):
        q = urllib.parse.urlencode({"start": iso(now - LOOK_BACK), "limit": 50, "sort": "desc"})
        return (self.get_json(f"{NEWS}?{q}", None, self.auth) or {}).get("news", [])

    def moves(self, symbols, now):
        if not symbols: return {}
        q = urllib.parse.urlencode({"symbols": ",".join(sorted(symbols)), "timeframe": "1Day", "start": iso(now - 12 * 86400), "limit": 1000, "feed": "iex"})
        bars = (self.get_json(f"{BARS}?{q}", None, self.auth) or {}).get("bars") or {}
        return {s: m for s, b in bars.items() if (m := movement(b))}

    def candidates(self, watched, now):
        """[{symbol, articles, headlines, price, day, range5}] worth showing the Desk Lead, best covered first."""
        counts = {s: h for s, h in tally(self.headlines(now), set(watched)).items() if len(h) >= MIN_ARTICLES}
        top = list(counts)[:CANDIDATES * 2]
        mv = self.moves(top, now)
        out = [{"symbol": s, "articles": len(counts[s]), "headlines": counts[s][:3], **mv[s]} for s in top if s in mv and mv[s]["price"] >= MIN_PRICE]
        return out[:CANDIDATES]
