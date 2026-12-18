"""Performance numbers, worked out from the desk's own log. Plain code; nothing here asks a model anything."""


def reason_of(why):
    w = str(why or "")
    return ("Stop-loss" if w.startswith("Stop-loss") else "Take profit" if w.startswith("Take profit")
            else "Time stop" if w.startswith("Time stop") else "Manual" if w.startswith("Manual order") else "Team call")


def round_trips(rows, fee_of):
    """rows: oldest first, each with t, action, usd, price, why, verdict, symbol (and maybe notes).
    A round trip starts with a buy from flat and ends when the position is sold down to zero. Fees are included."""
    open_, out = {}, []
    for r in rows:
        if r.get("verdict") != "Filled on paper" or r.get("action") not in ("BUY", "SELL") or not r.get("price"):
            continue
        sym, f, o = r["symbol"], fee_of(r["symbol"]), open_.get(r["symbol"])
        if r["action"] == "BUY":
            if o is None:
                o = open_[sym] = {"symbol": sym, "t0": r["t"], "why": r.get("why", ""), "notes": r.get("notes"),
                                  "qty": 0.0, "cost": 0.0, "basis": 0.0, "proceeds": 0.0, "fees": 0.0}
            o["qty"] += r["usd"] / r["price"]
            o["cost"] += r["usd"] * (1 + f)
            o["fees"] += r["usd"] * f
        elif o is not None and o["qty"] > 0:
            q = min(o["qty"], r["usd"] / r["price"])
            basis = o["cost"] * q / o["qty"]
            o["basis"] += basis
            o["proceeds"] += q * r["price"] * (1 - f)
            o["fees"] += q * r["price"] * f
            o["qty"] -= q
            o["cost"] -= basis
            o["t1"], o["exit"] = r["t"], reason_of(r.get("why"))
            if o["qty"] <= 1e-9:
                pnl = o["proceeds"] - o["basis"]
                out.append({"symbol": sym, "t0": o["t0"], "t1": o["t1"], "pnl": pnl, "ret": pnl / o["basis"] if o["basis"] else 0.0,
                            "fees": o["fees"], "exit": o["exit"], "why": o["why"], "notes": o["notes"], "basis": o["basis"]})
                del open_[sym]
    return out


def summary(trips):
    n = len(trips)
    wins, losses = [t["pnl"] for t in trips if t["pnl"] > 0], [t["pnl"] for t in trips if t["pnl"] <= 0]
    gross_win, gross_loss = sum(wins), -sum(losses)
    reasons = {}
    for t in trips:
        b = reasons.setdefault(t["exit"], {"n": 0, "pnl": 0.0})
        b["n"] += 1
        b["pnl"] += t["pnl"]
    return {"trades": n, "wins": len(wins), "win_rate": len(wins) / n if n else None,
            "avg_win": gross_win / len(wins) if wins else None, "avg_loss": -gross_loss / len(losses) if losses else None,
            "profit_factor": gross_win / gross_loss if gross_loss > 0 else None,
            "expectancy": sum(t["pnl"] for t in trips) / n if n else None,
            "total": sum(t["pnl"] for t in trips), "fees": sum(t["fees"] for t in trips),
            "best": max((t["pnl"] for t in trips), default=None), "worst": min((t["pnl"] for t in trips), default=None),
            "minutes": sum(t["t1"] - t["t0"] for t in trips) / n / 60 if n else None, "by_exit": reasons}


def drawdown(curve):
    """Largest fall from a high point, as a share of that high. curve: [(t, value)] oldest first."""
    peak, worst = 0.0, 0.0
    for _, v in curve:
        peak = max(peak, v)
        if peak > 0: worst = max(worst, (peak - v) / peak)
    return worst


def thin(curve, n=100):
    if len(curve) <= n: return [list(p) for p in curve]
    step = (len(curve) - 1) / (n - 1)
    return [list(curve[round(i * step)]) for i in range(n)]
