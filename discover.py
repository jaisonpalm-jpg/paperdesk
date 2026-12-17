"""Discovery log and the shadow early scanner.

1. What the Scout saw: the first time each stock appeared in its candidate lists each day, so the pre-move autopsy can say whether the
   Scout saw a mover before or after its run started.
2. The early scanner (shadow mode: it only logs, it never adds a stock or trades). Every 15 minutes during the session it measures the
   day's busiest stocks and biggest gainers ($5 and up) and flags any with unusual volume, buyers in control and speeding up, before
   they are far gone (premove.early). After the close each flag is scored: did the stock keep going from the flag to the close?
"""
import json, threading, time
from datetime import datetime, timezone
from pathlib import Path

import clock, fx, newspicks, premove

SCREENER = "https://data.alpaca.markets/v1beta1/screener/stocks"
EVERY = 900                     # seconds between early-scanner passes
FIRST, LAST = 10 * 60, 15 * 60 + 45   # New York minutes: passes from 10:00 (30 minutes of data first) to 3:45 pm
MIN_PRICE, KEEP_DAYS = 5.0, 15


class Discovery:
    def __init__(self, path, get_json, auth, bars, watched=lambda: set(), log=print, now=time.time):
        """bars(symbols, start, timeframe) -> {symbol: raw Alpaca bars} (movers.Missed.bars)."""
        self.path, self.get_json, self.auth, self.bars, self.watched, self.log, self.now = Path(path), get_json, auth, bars, watched, log, now
        self.lock = threading.Lock()
        self.adv, self.last, self.warned = {}, 0.0, False

    def load(self):
        try: return json.loads(self.path.read_text())
        except Exception: return {}

    def save(self, d):
        for k in ("scout", "flags", "passes", "scored"):
            if isinstance(d.get(k), dict): d[k] = dict(sorted(d[k].items())[-KEEP_DAYS:])
        tmp = self.path.with_suffix(".tmp"); tmp.write_text(json.dumps(d)); tmp.replace(self.path)

    # --- the Scout's lists ---
    def note_scout(self, rows, now=None):
        now = now or self.now()
        day = clock.day(now)
        with self.lock:
            d = self.load(); seen = d.setdefault("scout", {}).setdefault(day, {})
            for r in rows:
                if r.get("kind") == "stock": seen.setdefault(r["symbol"], now)
            d.setdefault("scans", {})[day] = d.get("scans", {}).get(day, 0) + 1
            self.save(d)

    def scout_seen(self, day):
        d = self.load(); return d.get("scout", {}).get(day, {}), d.get("scans", {}).get(day, 0)

    def flags(self, day):
        return self.load().get("flags", {}).get(day, {})

    # --- the early scanner ---
    def universe(self):
        movers = self.get_json(SCREENER + "/movers?top=50", None, self.auth) or {}
        actives = self.get_json(SCREENER + "/most-actives?by=volume&top=50", None, self.auth) or {}
        out = {}
        for x in (movers.get("gainers") or []) + (actives.get("most_actives") or []):
            s = str(x.get("symbol", "")).upper()
            p = x.get("price")
            if newspicks.STOCK_OK.match(s) and s not in newspicks.FUNDS and (p is None or float(p) >= MIN_PRICE): out[s] = True
        return sorted(out)

    def avg_volumes(self, syms, now):
        day = clock.day(now)
        need = [s for s in syms if (day, s) not in self.adv]
        if need:
            daily = self.bars(need, now - 40 * 86400, "1Day")
            for s in need: self.adv[(day, s)] = premove.avg_volume(premove.parse(daily.get(s)), day)
            self.adv = {k: v for k, v in self.adv.items() if k[0] == day}
        return {s: self.adv.get((day, s)) for s in syms}

    def step(self, now=None):
        """One pass when due. Returns how many new flags, or None if not due."""
        now = now or self.now()
        mins = (now - clock.midnight(now)) / 60
        if fx.eastern(datetime.fromtimestamp(now, timezone.utc)).weekday() >= 5: return None
        if not (FIRST <= mins <= LAST) or now - self.last < EVERY: return None
        self.last = now
        try:
            syms = self.universe()
            if not syms: return 0
            open_t = clock.midnight(now) + 9.5 * 3600
            adv = self.avg_volumes(syms, now)
            raw = self.bars(syms, open_t - 5.5 * 3600, "5Min")
        except Exception as e:
            if not self.warned: self.warned = True; self.log(f"Early scanner problem: {type(e).__name__} {e}")
            return 0
        self.warned = False
        day, new = clock.day(now), 0
        watched = self.watched()
        with self.lock:
            d = self.load(); fl = d.setdefault("flags", {}).setdefault(day, {})
            for s in syms:
                if s in fl: continue
                m = premove.measure(premove.parse(raw.get(s)), now, open_t, adv.get(s))
                ok, _ = premove.early(m)
                if ok: fl[s] = {"t": now, "price": m["price"], "m": m, "watched": s in watched}; new += 1
            d.setdefault("passes", {})[day] = d.get("passes", {}).get(day, 0) + 1
            self.save(d)
        return new

    def score(self, day, closes):
        """After the close: closes {symbol: (close, high after the flag)}. Stores each flag's result and the day's summary."""
        with self.lock:
            d = self.load(); fl = d.get("flags", {}).get(day, {})
            for s, f in fl.items():
                if s in closes:
                    c, hi = closes[s]; f["to_close"] = round(c / f["price"] - 1, 4); f["peak"] = round(hi / f["price"] - 1, 4)
            done = [f for f in fl.values() if "to_close" in f]
            d.setdefault("scored", {})[day] = {"n": len(done), "up": sum(f["to_close"] > 0 for f in done),
                                                "avg": round(sum(f["to_close"] for f in done) / len(done), 4) if done else None}
            self.save(d)

    def summary(self):
        d = self.load(); sc = d.get("scored", {})
        n = sum(x["n"] for x in sc.values()); up = sum(x["up"] for x in sc.values())
        allf = [f for day in d.get("flags", {}).values() for f in day.values() if "to_close" in f]
        today = d.get("flags", {}).get(clock.day(self.now()), {})
        return {"days": len(sc), "n": n, "up": up, "avg": round(sum(f["to_close"] for f in allf) / len(allf), 4) if allf else None,
                "today": sorted(({"symbol": s, "t": f["t"], "price": f["price"]} for s, f in today.items()), key=lambda x: x["t"])}
