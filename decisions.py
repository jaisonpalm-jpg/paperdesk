"""Scoring the team's decisions, holds included, by what the price did next.

Every team decision is already logged with its market and price, and decisions come every 15 minutes, so the price an hour and four
hours later is in the same log. A move counts only if it is bigger than a round trip of fees plus a little (the BAR for that kind of market):

  HOLD then a rise past the bar   -> missed move        BUY then a rise   -> good buy      SELL then a drop  -> good sell
  HOLD then a drop past the bar   -> dodged drop        BUY then a drop   -> bad buy       SELL then a rise  -> sold too soon
  anything then a smaller move    -> flat (a hold was fine; a trade cost fees for nothing)

Nothing here changes a decision. It only grades them.
"""
import re
import threading
import time

BAR = {"crypto": 0.006, "stock": 0.003, "fx": 0.0012}
HORIZONS = {"1h": 3600, "4h": 4 * 3600}
SLACK = 1800          # the later price must be within half an hour of the horizon
DAYS = 14


def kind_of(sym): return "crypto" if "/" in sym else "fx" if "_" in sym else "stock"


def grade(action, move, bar):
    up, down = move >= bar, move <= -bar
    if action == "HOLD": return "missed" if up else "dodged" if down else "flat"
    if action == "BUY": return "good" if up else "bad" if down else "flat"
    if action == "SELL": return "good" if down else "bad" if up else "flat"
    return None


def score(rows, now=None, days=DAYS):
    """rows: [(t, action, price, why, symbol)] oldest first. Returns the card for the scoreboard."""
    now = now or time.time()
    by_sym = {}
    for r in rows:
        t, action, price, why, sym = r
        if not sym or not price or price <= 0 or str(why or "").startswith("Manual order"): continue
        by_sym.setdefault(sym, []).append((t, action, price, why))
    out = {h: {"HOLD": {"missed": 0, "dodged": 0, "flat": 0}, "BUY": {"good": 0, "bad": 0, "flat": 0}, "SELL": {"good": 0, "bad": 0, "flat": 0}} for h in HORIZONS}
    misses, n, buys = [], 0, []
    for sym, rs in by_sym.items():
        bar = BAR[kind_of(sym)]
        for i, (t, action, price, why) in enumerate(rs):
            if t < now - days * 86400 or action not in ("HOLD", "BUY", "SELL"): continue
            if str(why).startswith(("Agents paused", "Desk Lead failed", "Not enough", "Blocked")): continue
            counted = False
            for h, span in HORIZONS.items():
                later = next((p for tt, _, p, _ in rs[i + 1:] if span <= tt - t <= span + SLACK), None)
                if later is None: continue
                move = later / price - 1
                g = grade(action, move, bar)
                out[h][action][g] += 1; counted = True
                if h == "4h" and g == "missed": misses.append({"t": t, "symbol": sym, "move": round(move, 4), "why": str(why)[:200]})
                if h == "4h" and action == "BUY": buys.append((confidence(why), g))
            n += counted
    misses.sort(key=lambda m: -m["move"])
    kept = []
    for m in misses:                                    # back-to-back holds before the same rise are one missed move, not several
        if not any(k["symbol"] == m["symbol"] and abs(k["t"] - m["t"]) < HORIZONS["4h"] for k in kept): kept.append(m)
    misses = kept
    four = out["4h"]["HOLD"]; holds = sum(four.values())
    verdict = ("Not enough scored decisions yet: each one needs four hours of prices after it." if holds + sum(out["4h"]["BUY"].values()) < 20 else
               f"Of {holds} holds scored at four hours, {four['missed']} came before a rise big enough to pay after fees ({four['missed'] / holds:.0%}), "
               f"{four['dodged']} before a drop and {four['flat']} before nothing much." if holds else "")
    card = {"n": n, "days": days, "bars": BAR, "horizons": out, "misses": misses[:5], "verdict": verdict}
    card["trust"] = trust(buys, out["4h"]["HOLD"])
    return card


# --- rewards: confidence that proves right earns bigger positions ---------------------------------------------------------------
CONF = re.compile(r"\(confidence (\d+)")
NEED, NEED_PROVEN, NEED_HIGH = 15, 30, 10      # scored buys before the team can earn or lose trust
HIGH = 80                                       # a "high-confidence" call
BOOST_AT, BOOST = 85, 1.5                       # very high confidence gets this extra, once trust is earned
LEVELS = {"new": 1.0, "cold": 0.5, "earned": 1.5, "proven": 2.5}


def confidence(why):
    m = CONF.search(str(why or "")); return int(m.group(1)) if m else None


def hit_rate(rows):
    good, bad = sum(g == "good" for _, g in rows), sum(g == "bad" for _, g in rows)
    return (good / (good + bad) if good + bad else None), good, bad


def trust(buys, holds):
    """The team's trust level from its own scored buys (4 hours on). A buy that rose past fees is a hit, one that fell past them a miss;
    flat ones count for neither. Holds before a rise are reported too, so sitting out moves is never free."""
    rate, good, bad = hit_rate(buys)
    high = [b for b in buys if b[0] is not None and b[0] >= HIGH]
    hrate, hgood, hbad = hit_rate(high)
    n = len(buys)
    if n >= NEED_PROVEN and rate is not None and rate >= 0.60 and len(high) >= NEED_HIGH and (hrate or 0) >= 0.60: level = "proven"
    elif n >= NEED and rate is not None and rate >= 0.55: level = "earned"
    elif n >= NEED and rate is not None and rate < 0.40: level = "cold"
    else: level = "new"
    scored_holds = sum(holds.values())
    missed = holds.get("missed", 0) / scored_holds if scored_holds else None
    return {"level": level, "mult": LEVELS[level], "boost": level in ("earned", "proven"), "n": n, "good": good, "bad": bad, "rate": rate,
            "high_n": len(high), "high_rate": hrate, "missed_rate": missed, "holds": scored_holds}


def report(t):
    """The line the Desk Lead reads before each decision."""
    pct = lambda x: "–" if x is None else f"{x:.0%}"
    nxt = {"new": f"{max(0, NEED - t['n'])} more scored buys before your trust can change",
           "cold": "your buys have been missing, so sizes are halved until the hit rate is back over 40%",
           "earned": "keep the hit rate over 60% with 10 or more calls at 80+ to reach proven (2.5 times)",
           "proven": "your record has earned the largest sizes"}[t["level"]]
    return (f"Your record on this desk, last {DAYS} days, scored 4 hours after each call: {t['n']} buys, {t['good']} rose past fees and {t['bad']} fell past them "
            f"(hit rate {pct(t['rate'])}; at 80+ confidence {pct(t['high_rate'])} over {t['high_n']}). Holds before a move you could have caught: "
            f"{pct(t['missed_rate'])} of {t['holds']}. Trust: {t['level']}, sizes times {t['mult']:g}"
            + (f", and {BOOST:g} times more at {BOOST_AT}+ confidence" if t["boost"] else "") + f". Next: {nxt}.")


class Trust:
    """Per-desk trust for the team, worked out at most every ten minutes."""
    def __init__(self, desks, every=600):
        self.desks, self.every, self.cache, self.lock = desks, every, {}, threading.Lock()

    def for_symbol(self, symbol, now=None):
        now = now or time.time()
        name = next((k for k, d in self.desks.items() if symbol in d.symbols), None)
        if name is None: return None
        with self.lock:
            hit = self.cache.get(name)
            if hit and now - hit[0] < self.every: return hit[1]
        t = card(self.desks[name], now)["trust"]
        with self.lock: self.cache[name] = (now, t)
        return t


def card(desk, now=None):
    with desk.lock:
        rows = desk.db.execute("SELECT t, action, price, why, symbol FROM log WHERE t >= ? ORDER BY t", ((now or time.time()) - (DAYS + 1) * 86400,)).fetchall()
    return score(rows, now)
