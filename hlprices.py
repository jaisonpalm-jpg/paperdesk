"""Hyperliquid's own prices, for the copy accounts (free, public, read only).

The copy rule copies whatever a followed trader trades on Hyperliquid, so it prices those markets from Hyperliquid itself rather
than from the Crypto desk: every coin listed there, and the "xyz:" style markets (stocks and others run by separate exchanges on
Hyperliquid). One request returns the middle price of every market on the main exchange; one more per separate exchange that a
followed trader uses. Prices are refreshed every 20 seconds, and a 15-minute price history is kept for each, so the copy accounts
can be valued and their exits checked like any desk.
"""
import threading
import time

URL = "https://api.hyperliquid.xyz/info"
EVERY, SPREAD, KEEP = 20, 0.0002, 200        # seconds between refreshes; half the assumed bid/ask gap; 15-minute closes kept


def symbol_of(coin): return f"{coin}/USD"


def coin_of(sym): return sym[:-4] if sym.endswith("/USD") else sym


class Mids:
    def __init__(self, get_json, now=time.time, log=print):
        self.get_json, self.now, self.log = get_json, now, log
        self.px, self.at, self.dexes, self.bars, self.lock, self.warned = {}, 0.0, set(), {}, threading.Lock(), False

    def hourly(self, sym, now=None, hours=20):
        """The last complete hourly candles for sym as [(high, low, close)], oldest first, from Hyperliquid's candle history.
        For the copy accounts' volatility stop. [] when Hyperliquid has none or does not answer."""
        now = now or self.now()
        end = int(now - now % 3600) * 1000
        try:
            rows = self.get_json(URL, {"type": "candleSnapshot", "req": {"coin": coin_of(sym), "interval": "1h",
                                                                         "startTime": end - (hours + 1) * 3600 * 1000, "endTime": end}}, None) or []
            out = [(float(r["h"]), float(r["l"]), float(r["c"])) for r in rows if isinstance(r, dict) and int(r.get("t", end)) < end]
            return out[-hours:]
        except Exception as e:
            self.log(f"Hyperliquid candles problem: {sym}: {type(e).__name__} {e}")
            return []

    def candles(self, sym, now=None, hours=30):
        """1-hour candles [t, open, high, low, close, volume] (t in seconds), oldest first, the hour still forming included. [] when there are none.
        For the copy rule's trend and VWAP check."""
        now = now or self.now()
        try:
            rows = self.get_json(URL, {"type": "candleSnapshot", "req": {"coin": coin_of(sym), "interval": "1h",
                                                                         "startTime": int(now - hours * 3600) * 1000, "endTime": int(now) * 1000}}, None) or []
            return [[int(r["t"]) / 1000, float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"]), float(r.get("v") or 0)] for r in rows if isinstance(r, dict)]
        except Exception as e:
            self.log(f"Hyperliquid candles problem: {sym}: {type(e).__name__} {e}")
            return []

    def want(self, coin):
        """Remember a separate exchange a followed trader uses (the part before ':'), so its prices are fetched too."""
        if ":" in coin: self.dexes.add(coin.split(":", 1)[0])

    def refresh(self, now=None):
        now = now or self.now()
        if now - self.at < EVERY: return False
        self.at = now
        got = {}
        try:
            for dex in [None] + sorted(self.dexes):
                body = {"type": "allMids"} if dex is None else {"type": "allMids", "dex": dex}
                for k, v in (self.get_json(URL, body, None) or {}).items():
                    try: p = float(v)
                    except (TypeError, ValueError): continue
                    if p <= 0 or str(k).startswith("@"): continue         # '@123' keys are spot pairs: not traded by the copy rule
                    name = str(k) if dex is None or ":" in str(k) else f"{dex}:{k}"
                    got[name] = p
            self.warned = False
        except Exception as e:
            if not self.warned: self.warned = True; self.log(f"Hyperliquid prices problem: {type(e).__name__} {e}")
        with self.lock:
            self.px.update(got)
            for coin, p in got.items():
                b = self.bars.setdefault(coin, [])
                slot = now - now % 900
                if b and b[-1][0] == slot: b[-1] = (slot, p)
                else: b.append((slot, p)); del b[:-KEEP]
        return bool(got)

    def market(self, sym, now=None):
        """A desk-style market for sym ('SOL/USD', 'xyz:AVGO/USD'), or None if Hyperliquid has no price for it."""
        coin = coin_of(sym)
        with self.lock:
            p = self.px.get(coin)
            if not p: return None
            return {"symbol": sym, "bid": p * (1 - SPREAD), "ask": p * (1 + SPREAD), "time": self.at, "bars": list(self.bars.get(coin, [])),
                    "source": "Hyperliquid"}
