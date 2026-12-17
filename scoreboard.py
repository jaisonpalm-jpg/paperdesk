"""The scoreboard: is the AI team any better than something simple?

A second real desk (the "shadow") trades the same live prices with the simple trend rule, under the same fees, exit rules and risk limits.
The scoreboard compares the team, that shadow and plain buy-and-hold, all measured from the moment the shadow started.
Nothing here places an order. The shadow is paper money like everything else.
"""
import time

import stats

MIN_DAYS = 14        # a verdict needs at least this long...
MIN_TRADES = 20      # ...and this many closed team trades; before that the card says it is too early
POINT = 0.0025       # returns closer than a quarter of a point are called level


def follow(live, shadow, market, now=None, own_limits=False):
    """Feed the shadow desk the same market tick the live desk just got. Keeps its markets, and unless own_limits its limits, in step with the live desk."""
    for sym in live.symbols:
        if sym not in shadow.symbols: shadow.add_symbol(sym)   # a market removed from the live desk is left alone: its position would otherwise vanish
    limits = live.get("limits", {})
    if not own_limits and shadow.get("limits", {}) != limits: shadow.put("limits", limits)
    if shadow.get("born", None) is None: shadow.put("born", now or time.time())
    if market.get("symbol") in shadow.symbols: shadow.tick(market, now)


def returns(eq, col):
    """First and last value of one column of the equity rows, the share gained, and the worst fall from a high."""
    pts = [(r[0], r[col]) for r in eq if r[col]]
    if len(pts) < 2: return None
    return {"start": pts[0][1], "end": pts[-1][1], "ret": pts[-1][1] / pts[0][1] - 1, "dd": stats.drawdown(pts)}


def row(name, r, summary=None, scale=None):
    out = {"name": name, "ret": None, "pnl": None, "dd": None, "trades": None, "win_rate": None, "fees": None}
    if not r: return out
    out.update(ret=r["ret"], pnl=(scale or r["start"]) * r["ret"] if scale else r["end"] - r["start"], dd=r["dd"])
    if summary: out.update(trades=summary["trades"], win_rate=summary["win_rate"], fees=summary["fees"])
    return out


def board(live, shadow, now, spike=None, dip=None, short=None, more=None):
    t0 = shadow.get("born", None)
    if t0 is None: return {"started": False}
    a, b = live.window(t0), shadow.window(t0)
    team, trend = returns(a["eq"], 1), returns(b["eq"], 1)
    hold = returns(a["eq"], 2)
    days = max(0.0, (now - t0) / 86400)
    rows = [row("AI team", team, a["summary"]), row("Simple trend rule", trend, b["summary"]),
            row("Just hold", hold, scale=team["start"] if team else None)]
    if spike is not None and spike.get("born", None) is not None:
        s = spike.window(t0)
        r = row("Spike rule", returns(s["eq"], 1), s["summary"])
        r["since"] = spike.get("born", None)                  # it started later than the others, so its return covers a shorter time
        rows.insert(2, r)
    if dip is not None and dip.get("born", None) is not None:
        s = dip.window(t0)
        r = row("Dip rule", returns(s["eq"], 1), s["summary"])
        r["since"] = dip.get("born", None)
        rows.insert(len(rows) - 1, r)                         # just before "Just hold"
    if short is not None and short.get("born", None) is not None:
        s = short.window(t0)
        r = row("Short rule", returns(s["eq"], 1), s["summary"])
        r["since"] = short.get("born", None)
        rows.insert(len(rows) - 1, r)
    for label, extra in more or []:                            # e.g. the copy rule's two accounts
        if extra.get("born", None) is None: continue
        s = extra.window(t0)
        r = row(label, returns(s["eq"], 1), s["summary"])
        r["since"] = extra.get("born", None)
        rows.insert(len(rows) - 1, r)
    n = a["summary"]["trades"]
    enough = days >= MIN_DAYS and n >= MIN_TRADES
    return {"started": True, "since": t0, "days": days, "enough": enough, "rows": rows, "verdict": verdict(team, trend, hold, days, n, enough),
            "need": {"days": MIN_DAYS, "trades": MIN_TRADES}}


def verdict(team, trend, hold, days, n, enough):
    if not team or not trend:
        return "Collecting data. The first numbers appear after a few price checks."
    if not enough:
        return f"Too early to say. {days:.0f} day{'' if round(days) == 1 else 's'} and {n} closed team trade{'' if n == 1 else 's'} so far. I would wait for {MIN_DAYS} days and {MIN_TRADES} trades before reading anything into it."
    pts = lambda x: f"{abs(x) * 100:.1f} point{'' if abs(round(x * 100, 1)) == 1 else 's'}"
    parts = []
    for name, other in (("the trend rule", trend), ("holding", hold)):
        if not other: continue
        d = team["ret"] - other["ret"]
        parts.append(f"level with {name}" if abs(d) < POINT else f"{pts(d)} {'ahead of' if d > 0 else 'behind'} {name}")
    return "The team is " + " and ".join(parts) + ". A few weeks is still a small sample, so this is not proof of an edge either way."
