"""Scoring the team's decisions, holds included, by what the price did next.

Every team decision is already logged with its market and price, and decisions come every 15 minutes, so the price an hour and four
hours later is in the same log. A move counts only if it is bigger than a round trip of fees plus a little (the BAR for that kind of market):

  HOLD then a rise past the bar   -> missed move        BUY then a rise   -> good buy      SELL then a drop  -> good sell
  HOLD then a drop past the bar   -> dodged drop        BUY then a drop   -> bad buy       SELL then a rise  -> sold too soon
  anything then a smaller move    -> flat (a hold was fine; a trade cost fees for nothing)

Nothing here changes a decision. It only grades them.
"""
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
    misses, n = [], 0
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
    return {"n": n, "days": days, "bars": BAR, "horizons": out, "misses": misses[:5], "verdict": verdict}


def card(desk, now=None):
    with desk.lock:
        rows = desk.db.execute("SELECT t, action, price, why, symbol FROM log WHERE t >= ? ORDER BY t", ((now or time.time()) - (DAYS + 1) * 86400,)).fetchall()
    return score(rows, now)
