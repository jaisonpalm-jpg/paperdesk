"""Every paper account on one page: what it started with, what it holds now, and what it has won and lost since it began.

Each account is handed in as a dict: group, name, what (one plain line), status, start, cash, open (count of open positions or
bets), open_value (what they are worth now, or at cost where noted) and trips (closed trades or settled bets, each with pnl and t1).
Everything here is paper money: the accounts are separate, so the total is only a sum for a quick look.
"""

STATUS_ORDER = {"Live": 0, "Testing": 1, "Comparison": 2, "Paused": 3, "Ended": 4}
BUCKETS = [("live", "Live accounts", "What the team is actually trading", ("Live",)),
           ("testing", "Testing", "Experiments, including paused and ended ones", ("Testing", "Paused", "Ended")),
           ("comparison", "Comparison rules", "Plain rules run beside the team to measure it", ("Comparison",))]


def card(a):
    trips = a.get("trips") or []
    wins = [t["pnl"] for t in trips if t["pnl"] > 0]
    losses = [t["pnl"] for t in trips if t["pnl"] <= 0]
    start, cash, open_value = float(a["start"]), float(a["cash"]), float(a.get("open_value") or 0)
    equity = cash + open_value
    realized = sum(wins) + sum(losses)
    n = len(trips)
    return {"group": a["group"], "name": a["name"], "what": a.get("what", ""), "status": a.get("status", "Live"),
            "start": round(start, 2), "cash": round(cash, 2), "equity": round(equity, 2), "change": round(equity - start, 2),
            "ret": (equity - start) / start if start else None,
            "open": a.get("open", 0), "open_value": round(open_value, 2), "open_note": a.get("open_note", ""),
            "unrealized": round(equity - start - realized, 2),
            "trades": n, "won_n": len(wins), "lost_n": len(losses), "won": round(sum(wins), 2), "lost": round(sum(losses), 2),
            "net": round(realized, 2), "win_rate": len(wins) / n if n else None,
            "avg_win": round(sum(wins) / len(wins), 2) if wins else None, "avg_loss": round(sum(losses) / len(losses), 2) if losses else None,
            "best": round(max(wins), 2) if wins else None, "worst": round(min(losses), 2) if losses else None,
            "last": max((t["t1"] for t in trips), default=None), "since": a.get("since"),
            "parts": a.get("parts") or [], "rules": a.get("rules") or []}


def build(accounts, log=print):
    out = []
    for a in accounts:
        try: out.append(card(a() if callable(a) else a))
        except Exception as e:
            log(f"Accounts page problem: {getattr(a, '__name__', '')} {type(e).__name__} {e}")
    buckets = []
    for key, name, what, statuses in BUCKETS:
        t = totals([c for c in out if c["status"] in statuses])
        if t["accounts"]: buckets.append({"key": key, "name": name, "what": what, **t})
    return {"accounts": out, "total": totals(out), "buckets": buckets}


def totals(cards):
    t = {k: round(sum(c[k] for c in cards), 2) for k in ("start", "equity", "change", "won", "lost", "net", "open_value")}
    t.update(trades=sum(c["trades"] for c in cards), won_n=sum(c["won_n"] for c in cards), lost_n=sum(c["lost_n"] for c in cards),
             accounts=len(cards), ahead=sum(1 for c in cards if c["change"] > 0), behind=sum(1 for c in cards if c["change"] < 0))
    t["ret"] = t["change"] / t["start"] if t["start"] else None
    return t


def parts_of(trips, label_of):
    """Split settled bets by the rule that placed them: [{name, trades, won_n, net}], biggest first."""
    by = {}
    for t in trips:
        k = label_of(t)
        r = by.setdefault(k, {"name": k, "trades": 0, "won_n": 0, "net": 0.0})
        r["trades"] += 1; r["won_n"] += t["pnl"] > 0; r["net"] += t["pnl"]
    return sorted(({**r, "net": round(r["net"], 2)} for r in by.values()), key=lambda r: -r["trades"])
