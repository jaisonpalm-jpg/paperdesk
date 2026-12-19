"""The scoreboard: is the AI team any better than something simple?

A second real desk (the "shadow") trades the same live prices with the simple trend rule, under the same fees, exit rules and risk limits.
The scoreboard compares the team, that shadow and plain buy-and-hold, all measured from the moment the shadow started.
Nothing here places an order. The shadow is paper money like everything else.
"""
import re
import time

import clock
import stats

MIN_DAYS = 14        # a verdict needs at least this long...
MIN_TRADES = 20      # ...and this many closed team trades; before that the card says it is too early
POINT = 0.0025       # returns closer than a quarter of a point are called level


def follow(live, shadow, market, now=None, own_limits=False, keep=None):
    """Feed the shadow desk the same market tick the live desk just got. Keeps its markets, and unless own_limits its limits, in step with the live desk."""
    for sym in live.symbols:
        if sym not in shadow.symbols: shadow.add_symbol(sym)   # a market removed from the live desk is left alone: its position would otherwise vanish
    limits = dict(live.get("limits", {}), **(keep or {}))   # keep: limits this shadow holds to whatever the live desk uses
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


def board(live, shadow, now, spike=None, dip=None, short=None, more=None, stops=None):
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
            "need": {"days": MIN_DAYS, "trades": MIN_TRADES}, "stops": stops_test(live, stops, now) if stops is not None else None,
            "confidence": confidence(live.trips_between(0, now + 1))}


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


STOPS_DAYS, STOPS_TRADES = 21, 30   # judge the stops test after about three weeks and this many closed trades on each side


def side(name, trips):
    """One side of the stops test, from round trips that opened after the test began."""
    s = stats.summary(trips)
    days = {}
    for t in trips: days[clock.day(t["t1"])] = days.get(clock.day(t["t1"]), 0.0) + t["pnl"]   # Eastern days
    return {"name": name, "trades": s["trades"], "pnl": s["total"] if trips else None, "win_rate": s["win_rate"], "avg_win": s["avg_win"],
            "avg_loss": s["avg_loss"], "worst": s["worst"], "worst_day": min(days.values()) if days else None,
            "stops": sum(1 for t in trips if t["exit"] == "Stop-loss")}


def stops_test(live, twin, now):
    """The same team orders, two ways: the live desk with volatility stops and sizing, the twin with the old fixed stop.
    Only trades opened after the twin started count, so positions held from before do not tilt either side."""
    t0 = twin.get("born", None)
    if t0 is None: return {"started": False, "mode": live.stop_mode()}
    pick = lambda d: [t for t in d.trips_between(t0, now + 1) if t["t0"] >= t0]
    a, b = side("Volatility stops", pick(live)), side("Old fixed stop", pick(twin))
    days = max(0.0, (now - t0) / 86400)
    n = min(a["trades"], b["trades"])
    if days < STOPS_DAYS or n < STOPS_TRADES:
        why = (f"Too early: {days:.0f} day{'' if round(days) == 1 else 's'} and {n} closed trade{'' if n == 1 else 's'} a side. "
               f"Judge it after about {STOPS_DAYS} days and {STOPS_TRADES} trades. Watch average loss and worst day first.")
    else:
        bits = []
        for key, label in (("avg_loss", "average loss"), ("worst_day", "worst day")):
            x, y = a[key], b[key]
            if x is not None and y is not None and y < 0:
                bits.append(f"{label} {abs(x) / abs(y) * 100 - 100:+.0f}% vs the fixed stop")
        net = (a["pnl"] or 0) - (b["pnl"] or 0)
        bits.append(f"net {'+' if net >= 0 else '−'}${abs(net):,.0f} {'ahead' if net >= 0 else 'behind'}")
        why = "Volatility stops: " + ", ".join(bits) + ". Lower losses with net at least level means keep it."
    return {"started": True, "since": t0, "days": days, "mode": live.stop_mode(), "rows": [a, b], "verdict": why}


CONF_BUCKETS = [(0, 60, "Under 60"), (60, 70, "60-69"), (70, 80, "70-79"), (80, 101, "80 and up")]
CONF_NEED = 100           # closed team trades before the check gives a verdict
CONF_RE = re.compile(r"\(confidence (\d{1,3})\)")


def confidence(trips):
    """Does the team's confidence mean anything? Its closed trades grouped by the confidence it gave when it bought:
    how often each group won and what it made per dollar. If the confident trades do no better, sizing by confidence only adds noise."""
    rows = []
    for t in trips:
        m = CONF_RE.search(str(t.get("why") or ""))
        if m: rows.append((int(m.group(1)), t))
    out = []
    for lo, hi, name in CONF_BUCKETS:
        ts = [t for c, t in rows if lo <= c < hi]
        if not ts: continue
        basis = sum(t.get("basis") or 0 for t in ts)
        out.append({"name": name, "n": len(ts), "win_rate": sum(t["pnl"] > 0 for t in ts) / len(ts), "net": round(sum(t["pnl"] for t in ts), 2),
                    "per_dollar": sum(t["pnl"] for t in ts) / basis if basis else None, "avg_size": round(basis / len(ts), 2)})
    n = len(rows)
    if n < CONF_NEED:
        verdict = f"Too early: {n} of {CONF_NEED} closed team trades with a confidence. Then this shows whether confident calls really win more."
    else:
        big = [b for b in out if b["n"] >= 10]
        if len(big) < 2: verdict = "Most trades fall in one confidence group, so there is nothing to compare yet."
        else:
            lo_b, hi_b = big[0], big[-1]
            better = hi_b["win_rate"] > lo_b["win_rate"] + 0.05 and (hi_b["per_dollar"] or 0) > (lo_b["per_dollar"] or 0)
            worse = hi_b["win_rate"] < lo_b["win_rate"] - 0.05 and (hi_b["per_dollar"] or 0) < (lo_b["per_dollar"] or 0)
            verdict = (f"Confidence pays: {hi_b['name']} won {hi_b['win_rate']:.0%} against {lo_b['win_rate']:.0%} for {lo_b['name']}. Keep sizing by it." if better else
                       f"Confidence is backwards: {hi_b['name']} won {hi_b['win_rate']:.0%} against {lo_b['win_rate']:.0%} for {lo_b['name']}. Equal sizes would do better." if worse else
                       f"Confidence does not separate winners: {hi_b['name']} won {hi_b['win_rate']:.0%}, {lo_b['name']} {lo_b['win_rate']:.0%}. Equal sizes would do as well and are simpler.")
    return {"n": n, "need": CONF_NEED, "rows": out, "verdict": verdict}
