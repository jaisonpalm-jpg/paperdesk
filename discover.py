"""Live discovery: what the Scout saw, and a scanner that runs all session.

1. What the Scout saw: the first time each stock appeared in its candidate lists each day, so the pre-move autopsy can say whether the
   Scout saw a mover before or after its run started.
2. The live scanner. Every 5 minutes from 10:00 to 3:30 pm New York time it measures:
   - today's emerging movers: the day's 50 biggest gainers and 50 most active stocks ($5 and up), flagged on unusual volume, buyers in
     control and speeding up, before they are far gone (premove.early);
   - yesterday's gainers still climbing (movers.climbing).
   A flag is handed to on_found, which puts the stock on the Stocks desk under the autopilot's limits. That only means watching:
   any buy still comes from the team's usual entry signals and the risk gate. After the close each flag is scored from the moment
   it was found to the close.
"""
import json, threading, time
from datetime import datetime, timezone
from pathlib import Path

import clock, fx, movers, newspicks, premove

SCREENER = "https://data.alpaca.markets/v1beta1/screener/stocks"
EVERY = 300                     # seconds between passes
FIRST, LAST = 10 * 60, 15 * 60 + 30   # New York minutes: passes from 10:00 (30 minutes of data first) to 3:30 pm
MIN_PRICE, KEEP_DAYS = 5.0, 15


class Discovery:
    def __init__(self, path, get_json, auth, bars, watched=lambda: set(), log=print, now=time.time, yesterday=lambda now: [], on_found=None):
        """bars(symbols, start, timeframe) -> {symbol: raw Alpaca bars} (movers.Missed.bars); yesterday(now) -> yesterday's gainers;
        on_found(symbol, why, kind, now) -> "" when the stock went on the desk, else why not (None: log only)."""
        self.path, self.get_json, self.auth, self.bars, self.watched, self.log, self.now = Path(path), get_json, auth, bars, watched, log, now
        self.yesterday, self.on_found = yesterday, on_found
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
        open_t, day = clock.midnight(now) + 9.5 * 3600, clock.day(now)
        try:
            syms = self.universe()
            yrows = self.yesterday(now) or []
            every = sorted(set(syms) | {r["symbol"] for r in yrows})
            if not every: return 0
            adv = self.avg_volumes(syms, now) if syms else {}
            raw = self.bars(every, open_t - 5.5 * 3600, "5Min")
        except Exception as e:
            if not self.warned: self.warned = True; self.log(f"Live discovery problem: {type(e).__name__} {e}")
            return 0
        self.warned = False
        done = set(self.flags(day))
        found = []
        for s in syms:
            if s in done: continue
            m = premove.measure(premove.parse(raw.get(s)), now, open_t, adv.get(s))
            if not m or m["price"] < MIN_PRICE: continue          # the most-active list has no price: the $5 floor is checked here
            if premove.early(m)[0]:
                found.append(("emerging", s, m["price"], m, f"{s} emerging: up {m['move_open'] * 100:+.1f}% from the open on {m['rvol']:.1f}x normal volume, "
                              f"money flow {m['cmf']:+.2f}, {m['upvol'] * 100:.0f}% of the last 30 minutes' volume in up bars, speeding up.", -m["rvol"]))
        for r in movers.climb_rows(yrows, raw, open_t):
            if r["symbol"] in done or movers.climbing(r): continue
            mv = r["last"] / r["open"] - 1
            found.append(("climbing", r["symbol"], r["last"], {k: r[k] for k in ("open", "vwap", "above", "held", "volume")},
                          f"{r['symbol']} still climbing after yesterday's {r['change'] * 100:+.1f}%: {mv * 100:+.1f}% from today's open, above VWAP "
                          f"{r['above'] * 100:.0f}% of the time since 10:00, holding {min(r['held'], 9.99) * 100:.0f}% of yesterday's gain.", -mv))
        found.sort(key=lambda f: f[5])
        watched, seen = self.watched(), set()
        flags = {}
        for kind, s, px, m, why, _ in found:
            if s in seen: continue
            seen.add(s)
            f = {"t": now, "price": px, "m": m, "kind": kind, "why": why, "watched": s in watched, "added": False, "note": ""}
            if s in watched: f["note"] = "already on the desk"
            elif self.on_found:
                try: f["note"] = self.on_found(s, "Live discovery: " + why, kind, now) or ""
                except Exception as e: f["note"] = f"{type(e).__name__}"
                f["added"] = f["note"] == ""
            else: f["note"] = "log only"
            flags[s] = f
        with self.lock:
            d = self.load(); d.setdefault("flags", {}).setdefault(day, {}).update(flags)
            d.setdefault("passes", {})[day] = d.get("passes", {}).get(day, 0) + 1
            self.save(d)
        return len(flags)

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
        def part(fs):
            return {"n": len(fs), "up": sum(f["to_close"] > 0 for f in fs), "avg": round(sum(f["to_close"] for f in fs) / len(fs), 4) if fs else None}
        return {"days": len(sc), "n": n, "up": up, "avg": round(sum(f["to_close"] for f in allf) / len(allf), 4) if allf else None,
                "emerging": part([f for f in allf if f.get("kind", "emerging") == "emerging"]), "climbing": part([f for f in allf if f.get("kind") == "climbing"]),
                "added": part([f for f in allf if f.get("added")]), "passes": d.get("passes", {}).get(clock.day(self.now()), 0),
                "today": sorted(({"symbol": s, "t": f["t"], "price": f["price"], "kind": f.get("kind", "emerging"), "added": f.get("added", False),
                                  "note": f.get("note", "")} for s, f in today.items()), key=lambda x: x["t"])}
