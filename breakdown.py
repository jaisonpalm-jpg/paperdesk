"""Today and this week in one place: every paper account and every rule being tested, what it traded, what won and what lost.

Accounts come in as (group, name, what it is, source); a source is anything with trips_between(t0, t1) giving closed round trips
({symbol, t0, t1, pnl, basis, exit, why}). Quick-market bets come from Book.calendar() and are grouped by the rule that placed them.
Days and weeks are Eastern: today from midnight, the week from Monday midnight.
"""

import datetime

import clock
import journalrecap

QUICK = {
    "Crypto rule": "Kalshi 15-minute crypto up-or-down markets, placed by a plain price rule.",
    "Temperature rule": "Kalshi daily high-temperature markets, placed from the weather forecast.",
    "Stock rule": "Kalshi hourly S&P 500 and Nasdaq range markets, placed by a plain price rule.",
    "TSA rule": "Kalshi weekly TSA traveller-count markets, placed from the history of checkpoint numbers.",
    "Forex rule": "Kalshi currency range markets, placed by a plain price rule.",
    "Your bet": "Quick-market bets you placed yourself.",
}
DETAIL = 60   # trades kept per account for the tap-to-open list


def week_start(now):
    """Monday 00:00 Eastern of the current week."""
    m = clock.midnight(now)
    wd = datetime.date.fromisoformat(clock.day(now)).weekday()
    t = m - wd * 86400
    return clock.midnight(t + 3 * 3600)   # land on that day's midnight even across a clock change


def tally(rows):
    won = [r for r in rows if r["pnl"] > 0]
    return {"n": len(rows), "won": len(won), "lost": len(rows) - len(won), "net": round(sum(r["pnl"] for r in rows), 2),
            "staked": round(sum(r.get("staked") or 0 for r in rows), 2)}


def short_sym(s):
    return str(s).replace("/USD", "")


def desk_rows(trips, day0):
    return [{"t": t["t1"], "what": short_sym(t["symbol"]), "pnl": round(t["pnl"], 2), "staked": round(t.get("basis") or 0, 2),
             "why": journalrecap.entry_kind(t.get("why")), "exit": t.get("exit") or "", "today": t["t1"] >= day0,
             "held": round(t["t1"] - t["t0"])} for t in trips]


def best_worst(rows):
    """Per market traded: the best and worst by net, for the one-line summary."""
    by = {}
    for r in rows: by[r["what"]] = by.get(r["what"], 0.0) + r["pnl"]
    if not by: return None, None
    b, w = max(by.items(), key=lambda x: x[1]), min(by.items(), key=lambda x: x[1])
    return ({"what": b[0], "net": round(b[1], 2)} if b[1] > 0 else None), ({"what": w[0], "net": round(w[1], 2)} if w[1] < 0 else None)


def account(group, name, what, rows):
    today = [r for r in rows if r["today"]]
    b, w = best_worst(today)
    return {"group": group, "name": name, "what": what, "today": tally(today), "week": tally(rows), "best": b, "worst": w,
            "trades": sorted(rows, key=lambda r: -r["t"])[:DETAIL]}


def build(accounts, quick, now, log=print):
    day0, wk0 = clock.midnight(now), week_start(now)
    out = []
    for group, name, what, src in accounts:
        if src is None: continue
        try: trips = src.trips_between(wk0, now + 1)
        except Exception as e:
            log(f"Results breakdown problem: {name}: {type(e).__name__} {e}")
            continue
        out.append(account(group, name, what, desk_rows(trips, day0)))
    bets = {}
    for q in quick or []:
        if not (wk0 <= q["t"] <= now + 1): continue
        bets.setdefault(q.get("rule") or "Your bet", []).append(
            {"t": q["t"], "what": str(q["q"])[:90], "pnl": q["pnl"], "staked": q.get("staked") or 0, "why": q.get("side") or "",
             "exit": "Sold early" if q.get("sold") else "Settled", "today": q["t"] >= day0, "held": round(q["t"] - (q.get("opened") or q["t"]))})
    for rule, rows in sorted(bets.items()):
        out.append(account("Quick markets", rule, QUICK.get(rule, "Quick-market bets."), rows))
    total = lambda key: {"n": sum(a[key]["n"] for a in out), "won": sum(a[key]["won"] for a in out), "lost": sum(a[key]["lost"] for a in out),
                         "net": round(sum(a[key]["net"] for a in out), 2), "staked": round(sum(a[key]["staked"] for a in out), 2)}
    traded = [a for a in out if a["week"]["n"]]
    lead = lambda key, f: (f(traded, key=lambda a: a[key]["net"]) if any(a[key]["n"] for a in traded) else None)
    top, bottom = lead("today", max), lead("today", min)
    return {"day": clock.day(now), "since": {"today": day0, "week": wk0}, "today": total("today"), "week": total("week"),
            "top": {"name": top["name"], "group": top["group"], "net": top["today"]["net"]} if top and top["today"]["net"] > 0 else None,
            "bottom": {"name": bottom["name"], "group": bottom["group"], "net": bottom["today"]["net"]} if bottom and bottom["today"]["net"] < 0 else None,
            "accounts": traded, "quiet": [a["name"] for a in out if not a["week"]["n"]]}
