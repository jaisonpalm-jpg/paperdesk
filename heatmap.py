"""Today's heatmap: every market the app watches, plus the 11 S&P sector funds during stock hours.

Stocks and sector funds come from one Alpaca snapshot request (latest trade against the previous day's close), cached for two
minutes. Coins and currencies use the prices the desks already hold, measured from midnight New York time, the app's day.
Each tile carries whether the desk holds it and whether the team added it. The sector row also gives the team a one-line
market mood for stock decisions. Read only.
"""
import threading
import time

import clock

SECTORS = [("XLK", "Tech"), ("XLF", "Financials"), ("XLV", "Health"), ("XLY", "Discretionary"), ("XLP", "Staples"), ("XLE", "Energy"),
           ("XLI", "Industrials"), ("XLB", "Materials"), ("XLU", "Utilities"), ("XLRE", "Real estate"), ("XLC", "Comms")]
SNAP_EVERY = 120
SNAPSHOTS = "https://data.alpaca.markets/v2/stocks/snapshots"


def change_since(bars, t0, price):
    """Change from the last close at or before t0 (or the first after it) to price. bars: [(t, close)] oldest first."""
    before = [c for t, c in bars if t <= t0]
    ref = before[-1] if before else next((c for t, c in bars if t > t0), None)
    return price / ref - 1 if ref and price else None


class Heat:
    def __init__(self, get_json, headers, now=time.time, log=print):
        self.get_json, self.headers, self.now, self.log = get_json, headers, now, log     # headers() -> Alpaca key headers, or None without keys
        self.snap, self.snap_at, self.lock, self.warned, self.asked = {}, 0.0, threading.Lock(), False, set()

    def snapshots(self, symbols):
        """{symbol: (change, price)} for stock symbols and sector funds, from one request every two minutes."""
        h = self.headers()
        if not h: return {}
        now = self.now()
        want = sorted(set(symbols) | {s for s, _ in SECTORS})
        with self.lock:
            if now - self.snap_at < SNAP_EVERY and set(want) <= self.asked: return dict(self.snap)   # a symbol with no data does not force a refetch
        try:
            raw = self.get_json(f"{SNAPSHOTS}?symbols={','.join(want)}&feed=iex", None, h) or {}
            out = {}
            for s, v in raw.items():
                try:
                    price = float((v.get("latestTrade") or {}).get("p") or (v.get("dailyBar") or {}).get("c"))
                    prev = float((v.get("prevDailyBar") or {}).get("c"))
                    if price > 0 and prev > 0: out[s] = (price / prev - 1, price)
                except (TypeError, ValueError, AttributeError):
                    continue
            with self.lock: self.snap, self.snap_at, self.asked = out, now, set(want)
            self.warned = False
            return dict(out)
        except Exception as e:
            if not self.warned: self.warned = True; self.log(f"Heatmap problem: {type(e).__name__} {e}")
            with self.lock: return dict(self.snap)

    def tiles(self, desks, team_added=()):
        now = self.now()
        t0 = clock.midnight(now)
        stocks = [s for name, d in desks.items() if name == "stocks" for s in d.symbols]
        snap = self.snapshots(stocks)
        out = []
        for name, d in desks.items():
            for s in d.symbols:
                m = d.markets.get(s) or {}
                if name == "stocks":
                    ch, price = snap.get(s, (None, None))
                else:
                    price = (m["bid"] + m["ask"]) / 2 if m.get("bid") and m.get("ask") else None
                    ch = change_since(m.get("bars") or [], t0, price) if price else None
                out.append({"symbol": s, "desk": name, "change": round(ch, 5) if ch is not None else None, "price": price,
                            "held": d.qty(s) > 0, "team": s in team_added})
        sectors = [{"symbol": s, "name": n, "change": round(snap[s][0], 5)} for s, n in SECTORS if s in snap]
        return {"tiles": out, "sectors": sectors, "at": now}

    def mood(self):
        """One line on how the sectors are doing today, for stock decisions; '' without data."""
        with self.lock: snap = dict(self.snap)
        sec = [(snap[s][0], n) for s, n in SECTORS if s in snap]
        if len(sec) < 6: return ""
        sec.sort(reverse=True)
        up = sum(1 for c, _ in sec if c > 0)
        f = lambda c: f"{c * 100:+.1f}%"
        return (f"Market mood: {up} of {len(sec)} S&P sectors up today; strongest {sec[0][1]} {f(sec[0][0])}, {sec[1][1]} {f(sec[1][0])}; "
                f"weakest {sec[-1][1]} {f(sec[-1][0])}.")
