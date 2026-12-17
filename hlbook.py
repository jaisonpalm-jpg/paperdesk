"""Order book balance for coins, from Hyperliquid's public order book (free, no key, read only).

Once a minute, for each coin on the Crypto desk, the app looks at the resting buy and sell orders within 0.5% of the middle price
and compares their dollar sizes. A single snapshot can be faked (big orders placed to be seen, then pulled), so the bots get the
average of the last 10 snapshots, and only once at least 5 exist. Hyperliquid's book is far deeper than Alpaca's own, so it is
closer to where the price is actually made. It describes the next few minutes better than the next few hours: a small input.
"""
import threading
import time
from collections import deque

URL = "https://api.hyperliquid.xyz/info"
NEAR, KEEP, MIN_SAMPLES, EVERY = 0.005, 10, 5, 60


def balance(book):
    """(bid dollars, ask dollars) within NEAR of the middle price, from an l2Book reply, or None."""
    try:
        bids, asks = book["levels"][0], book["levels"][1]
        mid = (float(bids[0]["px"]) + float(asks[0]["px"])) / 2
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    side = lambda rows, ok: sum(float(r["px"]) * float(r["sz"]) for r in rows if ok(float(r["px"])))
    b = side(bids, lambda p: p >= mid * (1 - NEAR)); a = side(asks, lambda p: p <= mid * (1 + NEAR))
    return (b, a) if b > 0 and a > 0 else None


class Book:
    def __init__(self, get_json, now=time.time, log=print):
        self.get_json, self.now, self.log = get_json, now, log
        self.samples, self.lock, self.at, self.fails = {}, threading.Lock(), {}, {}

    def sample(self, symbols, now=None):
        """Take one snapshot per coin if a minute has passed. Never raises."""
        now = now or self.now()
        n = 0
        for sym in symbols:
            coin = sym.split("/")[0].upper()
            if "/" not in sym or now - self.at.get(coin, 0) < EVERY: continue
            self.at[coin] = now
            try:
                got = balance(self.get_json(URL, {"type": "l2Book", "coin": coin}, None) or {})
            except Exception:
                got = None
            if got is None:
                self.fails[coin] = self.fails.get(coin, 0) + 1
                if self.fails[coin] >= 3: self.at[coin] = now + 3600; self.fails[coin] = 0   # likely not listed under that name: ask again in an hour
                continue
            self.fails[coin] = 0
            with self.lock: self.samples.setdefault(coin, deque(maxlen=KEEP)).append((now, got[0], got[1]))
            n += 1
        return n

    def line(self, symbol):
        coin = symbol.split("/")[0].upper()
        if "/" not in symbol: return ""
        with self.lock: rows = [r for r in self.samples.get(coin, ()) if self.now() - r[0] <= KEEP * EVERY * 2]
        if len(rows) < MIN_SAMPLES: return ""
        b, a = sum(r[1] for r in rows) / len(rows), sum(r[2] for r in rows) / len(rows)
        ratio = b / a
        lean = f"bids outweigh asks {ratio:.1f} to 1" if ratio >= 1 else f"asks outweigh bids {1 / ratio:.1f} to 1"
        return (f"Order book (Hyperliquid, average of {len(rows)} one-minute snapshots): within 0.5% of the price, {lean} "
                f"(${b / 1e6:.2f}M bids, ${a / 1e6:.2f}M asks). It speaks to the next few minutes more than hours, and big orders can be pulled.")
