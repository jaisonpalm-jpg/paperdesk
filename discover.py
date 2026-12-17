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
# Big, liquid names whose large moves usually mean real news and institutional money.
BIGCAPS = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "AVGO", "JPM", "V", "MA", "LLY", "UNH", "XOM", "WMT",
           "COST", "ORCL", "NFLX", "AMD", "CRM", "ADBE", "PLTR", "JNJ", "HD", "BAC", "GS", "MU", "QCOM", "INTC", "CSCO"]
BIG_MIN, BIG_X, BIG_RVOL, BIG_HOLD = 0.025, 2.0, 1.5, 0.6   # a big day: at least 2.5% and 2x its usual daily move, on 1.5x volume, holding 60% of it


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

    def daily_stats(self, syms, now):
        """{symbol: {adv, move (average absolute daily move over 20 sessions), prev (last close before today)}}, cached for the day."""
        day = clock.day(now)
        need = [s for s in syms if (day, s) not in self.adv]
        if need:
            daily = self.bars(need, now - 40 * 86400, "1Day")
            for s in need:
                b = [x for x in premove.parse(daily.get(s)) if datetime.fromtimestamp(x["t"], timezone.utc).strftime("%Y-%m-%d") < day][-21:]
                moves = [abs(b[i]["c"] / b[i - 1]["c"] - 1) for i in range(1, len(b)) if b[i - 1]["c"]]
                self.adv[(day, s)] = {"adv": premove.avg_volume(b, day), "move": sum(moves) / len(moves) if moves else None, "prev": b[-1]["c"] if b else None}
            self.adv = {k: v for k, v in self.adv.items() if k[0] == day}
        return {s: self.adv.get((day, s)) or {} for s in syms}

    def avg_volumes(self, syms, now):
        return {s: v.get("adv") for s, v in self.daily_stats(syms, now).items()}

    @staticmethod
    def big_day(bars, open_t, st, now):
        """A big-cap's day so far, or None: {change, rvol, vwap, last, held, side}. Flagged by big_ok()."""
        sess = [b for b in bars if b["t"] >= open_t and b["t"] + 300 <= now]
        prev, adv, move = st.get("prev"), st.get("adv"), st.get("move")
        if len(sess) < 6 or not prev: return None
        vol = sum(b["v"] for b in sess)
        vwap = sum((b["h"] + b["l"] + b["c"]) / 3 * b["v"] for b in sess) / vol if vol else sess[-1]["c"]
        last, change = sess[-1]["c"], sess[-1]["c"] / prev - 1
        side = "up" if change > 0 else "down"
        peak = max(b["h"] for b in sess) if side == "up" else min(b["l"] for b in sess)
        held = (last - prev) / (peak - prev) if peak != prev else 0.0
        frac = premove.curve((now - open_t) / 60)
        rvol = vol / (adv * frac) if adv and frac >= 0.02 else None
        return {"change": round(change, 4), "rvol": None if rvol is None else round(rvol, 2), "vwap": round(vwap, 4), "last": last,
                "held": round(held, 3), "side": side, "usual": move}

    @staticmethod
    def big_ok(d):
        """'' when a big-cap's day counts as a big, real, holding move, else what it lacks."""
        if not d: return "no bars yet"
        need = max(BIG_MIN, BIG_X * (d["usual"] or 0))
        if abs(d["change"]) < need: return f"moved {d['change'] * 100:+.1f}%, needs {need * 100:.1f}%"
        if d["rvol"] is None or d["rvol"] < BIG_RVOL: return f"volume only {d['rvol'] or 0:.1f}x normal"
        if (d["side"] == "up" and d["last"] <= d["vwap"]) or (d["side"] == "down" and d["last"] >= d["vwap"]): return "on the wrong side of VWAP"
        if d["held"] < BIG_HOLD: return "gave back most of the move"
        return ""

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
            every = sorted(set(syms) | {r["symbol"] for r in yrows} | set(BIGCAPS))
            if not every: return 0
            stats = self.daily_stats(sorted(set(syms) | set(BIGCAPS)), now)
            adv = {k: v.get("adv") for k, v in stats.items()}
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
        for s in BIGCAPS:
            if s in done: continue
            d = self.big_day(premove.parse(raw.get(s)), open_t, stats.get(s) or {}, now)
            if d and not self.big_ok(d):
                found.append(("bigcap", s, d["last"], d, f"{s} having a big day: {d['change'] * 100:+.1f}% vs a usual {(d['usual'] or 0) * 100:.1f}% move, "
                              f"{d['rvol']:.1f}x normal volume, {'above' if d['side'] == 'up' else 'below'} VWAP and holding {min(d['held'], 9.99) * 100:.0f}% of the move.",
                              -abs(d["change"]) / max(d["usual"] or 0.01, 0.005)))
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
                "bigcap": part([f for f in allf if f.get("kind") == "bigcap"]),
                "added": part([f for f in allf if f.get("added")]), "passes": d.get("passes", {}).get(clock.day(self.now()), 0),
                "today": sorted(({"symbol": s, "t": f["t"], "price": f["price"], "kind": f.get("kind", "emerging"), "added": f.get("added", False),
                                  "note": f.get("note", "")} for s, f in today.items()), key=lambda x: x["t"])}
