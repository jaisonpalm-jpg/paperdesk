"""Crypto positioning, read only: how crowded the perpetual-futures side of Bitcoin and Ether is.
Source: Hyperliquid's public info endpoint (free, no key, no account). Funding is what longs pay shorts each hour when positive;
open interest is the dollar value of all open contracts. Nothing here places a bet or changes a rule. It is shown on the Predict page
and given to the team as one line of context when it weighs a crypto trade."""
import threading
import time
from collections import deque

URL = "https://api.hyperliquid.xyz/info"
COINS = {"BTC/USD": "BTC", "ETH/USD": "ETH"}
EVERY, KEEP, SAMPLE_EVERY = 120, 26 * 3600, 60
HOUR_FUNDS = 24 * 365                        # funding is paid every hour; this turns it into a yearly figure


def label(annual):
    """Plain-word reading of the yearly funding rate. The normal resting level is about +11% a year."""
    if annual is None: return ""
    return "long-heavy (longs are paying a lot to stay in)" if annual > 40 else "short-heavy (shorts are paying)" if annual < 0 else "normal"


def parse(reply):
    """{coin: {mark, funding, oi_usd, prev}} from a metaAndAssetCtxs reply; coins that are missing or odd are left out."""
    meta, ctxs = reply[0], reply[1]
    out = {}
    for u, c in zip(meta.get("universe") or [], ctxs):
        if u.get("name") not in COINS.values(): continue
        try:
            mark, oi = float(c["markPx"]), float(c["openInterest"])
            out[u["name"]] = {"mark": mark, "funding": float(c["funding"]), "oi_usd": oi * mark, "prev": float(c.get("prevDayPx") or 0)}
        except (KeyError, TypeError, ValueError):
            continue
    return out


class Positioning:
    def __init__(self, get_json, now=time.time):
        self.get_json, self.now = get_json, now
        self.lock = threading.RLock()
        self.data, self.at, self.error, self.try_at = {}, 0.0, "", 0.0
        self.hist = {c: deque() for c in COINS.values()}          # (time, open interest in dollars), about a day of it

    def refresh(self, now=None):
        """Fetch if due. Never raises. True when new numbers arrived."""
        now = now or self.now()
        if now - self.try_at < EVERY: return False
        self.try_at = now
        try:
            got = parse(self.get_json(URL, {"type": "metaAndAssetCtxs"}, None))
            if not got: raise ValueError("no Bitcoin or Ether numbers in the reply")
        except Exception as e:
            with self.lock: self.error = f"{type(e).__name__} {e}"
            return False
        with self.lock:
            self.data, self.at, self.error = got, now, ""
            for coin, v in got.items():
                h = self.hist[coin]
                if not h or now - h[-1][0] >= SAMPLE_EVERY: h.append((now, v["oi_usd"]))
                while h and now - h[0][0] > KEEP: h.popleft()
        return True

    def change(self, coin, span, now):
        """Fractional change in open interest over the last span seconds, or None until about that much history exists."""
        h = self.hist[coin]
        if len(h) < 2 or h[-1][1] <= 0: return None
        old = next((v for t, v in h if t >= now - span), None)
        if h[0][0] > now - span * 0.9 or old in (None, 0): return None
        return h[-1][1] / old - 1

    def view(self):
        now = self.now()
        with self.lock:
            rows = {}
            for sym, coin in COINS.items():
                v = self.data.get(coin)
                if not v: continue
                annual = v["funding"] * HOUR_FUNDS * 100
                rows[sym] = {"coin": coin, "funding_hour": v["funding"] * 100, "funding_year": annual, "read": label(annual), "oi_usd": v["oi_usd"],
                             "oi_1h": self.change(coin, 3600, now), "oi_24h": self.change(coin, 86400, now),
                             "day": (v["mark"] / v["prev"] - 1) if v["prev"] else None}
            return {"ok": bool(rows) and now - self.at < 900, "at": self.at, "error": self.error, "rows": rows}

    def line(self, symbol):
        """One sentence for the team, or '' when there is nothing recent."""
        v = self.view()
        r = v["rows"].get(symbol) if v["ok"] else None
        if not r: return ""
        oi = f"{r['oi_usd'] / 1e9:.1f} billion" if r["oi_usd"] >= 1e9 else f"{r['oi_usd'] / 1e6:.0f} million"
        ch = "".join(f", {n} {x * 100:+.1f}%" for n, x in (("1h", r["oi_1h"]), ("24h", r["oi_24h"])) if x is not None)
        return (f"Perpetual futures positioning for {r['coin']} (context only, not a trade signal): funding {r['funding_year']:+.0f}% a year, "
                f"{r['read']}; open interest ${oi}{' (change ' + ch[2:] + ')' if ch else ''}.")
