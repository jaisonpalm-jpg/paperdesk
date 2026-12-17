"""Replay: run the real Desk (same risk gate, exit rules and fees as live) over past 15-minute candles.

Fills use the candle's price with a small spread. Inside each candle the desk is also shown the low and the high, so a stop-loss that
would have been hit mid-candle is hit here too. Decisions are made once per candle, on the close, like live.
Nothing here places a real order or touches a live desk's money.
"""
import json
import threading
import time

import stats

SPREAD = 0.0002          # bid and ask sit 0.01% either side of the candle price
HOLD_USD = 5000          # the buy-and-hold comparison buys this much, the biggest single order the risk gate allows
DAYS = (1, 3, 7, 14)
STEPS = (1, 4)           # the team looks every candle, or every 4th (hourly)
MAX_DECISIONS = 200      # model decisions in one replay: keeps the cost and the wait sensible
SECONDS_PER_CALL = 4


def quote(price, now, closed):
    return {"bid": price * (1 - SPREAD / 2), "ask": price * (1 + SPREAD / 2), "time": now, "bars": closed[-200:], "candles": []}


def replay(make_desk, symbol, candles, start_ts, agent, step=1, fee=0.0025, progress=None, cancelled=None):
    """candles: [[t_open, o, h, l, c]] oldest first, including some history before start_ts for the agent to look back on."""
    seen = [0]

    def stepped(closes, held, symbol=None):
        seen[0] += 1
        if (seen[0] - 1) % step:
            return {"action": "HOLD", "usd": 0, "why": f"Replay: the team looks every {step} candles."}
        return agent(closes, held, symbol=symbol)

    d = make_desk(stepped)
    closed, curve, hold, hold_curve, stopped = [], [], None, [], False
    window = [k for k in candles if k[0] + 900 >= start_ts]
    done = 0
    for t0, o, h, l, c, *_ in candles:
        tc = t0 + 900
        if tc < start_ts:
            closed.append((t0, c))
            continue
        if cancelled and cancelled():
            stopped = True
            break
        if d.qty(symbol) > 0:  # exits can fire inside the candle: visit the low and the high, in the order the candle's colour suggests
            first, second = (l, h) if c >= o else (h, l)
            for frac, price in ((.25, first), (.5, second)):
                d.tick(quote(price, t0 + 900 * frac, closed), now=t0 + 900 * frac)
        closed.append((t0, c))
        d.tick(quote(c, tc + 1, closed), now=tc + 1)
        curve.append((tc, d.account(symbol)[2]))
        if hold is None:
            hold = {"qty": HOLD_USD / (c * (1 + SPREAD / 2)), "cash": 100_000 - HOLD_USD * (1 + fee)}
        hold_curve.append((tc, hold["cash"] + hold["qty"] * c * (1 - SPREAD / 2)))
        done += 1
        if progress: progress(done, len(window))
    s = d.stats()
    final = curve[-1][1] if curve else 100_000.0
    hold_final = hold_curve[-1][1] if hold_curve else 100_000.0
    return {"summary": s["summary"], "trips": s["trips"], "curve": stats.thin(curve), "hold_curve": stats.thin(hold_curve),
            "final": final, "pnl": final - 100_000.0, "hold_pnl": hold_final - 100_000.0, "drawdown": stats.drawdown(curve),
            "hold_drawdown": stats.drawdown(hold_curve), "bars": done, "stopped": stopped, "decisions": seen[0]}


class Replays:
    """Runs one replay at a time in the background and keeps the last few results in a file."""

    def __init__(self, path, desks, team, fetch_bars, make_desk, fee_of, now=time.time):
        self.path, self.desks, self.team, self.fetch_bars, self.make_desk, self.fee_of, self.now = path, desks, team, fetch_bars, make_desk, fee_of, now
        self.lock = threading.Lock()
        self.job = {"running": False, "done": 0, "total": 0, "label": "", "error": ""}
        self.cancel = threading.Event()

    # --- results on disk ---
    def results(self):
        try:
            return json.loads(open(self.path).read())
        except (OSError, ValueError):
            return []

    def save(self, result):
        keep = ([result] + self.results())[:3]
        tmp = str(self.path) + ".tmp"
        with open(tmp, "w") as f: json.dump(keep, f)
        import os
        os.replace(tmp, self.path)

    def snapshot(self):
        with self.lock:
            return {"job": {k: v for k, v in self.job.items()}, "results": self.results()}

    # --- planning ---
    def plan(self, desk, sym, days, who, step):
        """Checks the request and works out what it would cost. Returns (plan, error)."""
        if desk not in self.desks or sym not in self.desks[desk].symbols: return None, "That market is not on this desk."
        if days not in DAYS: return None, "Pick 1, 3, 7 or 14 days."
        if who not in ("rules", "team"): return None, "Pick who trades."
        if step not in STEPS: return None, "Pick how often the team looks."
        bars = days * 96 if "/" in sym else days * 92 if "_" in sym else days * 26  # stock candles only exist while the market is open: about 26 a day
        plan = {"bars": bars, "decisions": 0, "calls": 0, "cost": 0.0, "minutes": 0, "step": step}
        if who == "team":
            t = self.team
            if not t or not t.configured(): return None, "No AI model is connected, so there is no team to replay."
            roles = [r for r in ("chart", "skeptic", "lead", "riskai") if t.is_on(r)]
            if "lead" not in roles: return None, "Switch the Desk Lead on first; the team cannot decide without it."
            plan["decisions"] = -(-bars // step)
            if plan["decisions"] > MAX_DECISIONS: return None, f"That is {plan['decisions']} team decisions; the limit is {MAX_DECISIONS}. Pick fewer days or check every 4th candle."
            plan["calls"] = plan["decisions"] * len(roles)
            plan["cost"] = round(plan["calls"] * t.call_cost() * 1.5, 3)  # a little padding: prompts grow as the replay adds history
            plan["minutes"] = max(1, round(plan["calls"] * SECONDS_PER_CALL / 60))
            left = t.cap() - t.spent()
            if plan["cost"] > left: return None, f"Estimated ${plan['cost']:.2f} but only ${max(0, left):.2f} is left in this month's AI budget."
        return plan, ""

    # --- running ---
    def start(self, desk, sym, days, who, step, confirm):
        with self.lock:
            if self.job["running"]: return {"error": "A replay is already running."}
        plan, error = self.plan(desk, sym, days, who, step)
        if error: return {"error": error}
        if who == "team" and not confirm: return {"error": "", "needs_confirm": True, "plan": plan}
        with self.lock:
            self.cancel.clear()
            self.job = {"running": True, "done": 0, "total": plan["bars"], "label": f"{sym.replace('/USD', '')}, {days} days", "error": ""}
        threading.Thread(target=self.run, args=(desk, sym, days, who, step), daemon=True).start()
        return {"error": "", "started": True, "plan": plan}

    def progress(self, done, total):
        with self.lock: self.job.update(done=done, total=total)

    def run(self, desk, sym, days, who, step):
        try:
            now = self.now()
            start = now - days * 86400
            warm = 86400 if "/" in sym else 4 * 86400 if "_" in sym else 5 * 86400  # enough history for the 8-hour look-back, across weekends for stocks
            candles = self.fetch_bars(sym, start - warm, now)
            if len([k for k in candles if k[0] + 900 >= start]) < 8: raise ValueError("Too few candles came back for that period.")
            live = self.desks[desk]
            fee, limits = self.fee_of(sym), live.get("limits", None)
            make = lambda agent: self.make_desk(agent, sym, limits)
            from_here = lambda: self.cancel.is_set()
            runs = []
            rules = replay(make, sym, candles, start, self.team_rules(), 1, fee, self.progress, from_here)
            rules["name"] = "Simple trend rule"
            runs.append(rules)
            if who == "team" and not self.cancel.is_set():
                twin = self.team.replica(self.team.cap() - self.team.spent())
                self.progress(0, rules["bars"])
                result = replay(make, sym, candles, start, twin.decide, step, fee, self.progress, from_here)
                self.team.charge(twin.spent())
                result.update(name="AI team", cost=round(twin.spent(), 4), calls=sum(twin.get("calls:" + r, 0) for r in ("chart", "skeptic", "lead", "riskai")))
                if twin.paused(): result["note"] = "The AI budget ran out part-way, so the rest of the period was skipped."
                runs.append(result)
            for r in runs:
                r["pnl_pct"] = r["pnl"] / 100_000
            self.save({"t": now, "desk": desk, "symbol": sym, "days": days, "step": step, "from": start, "to": now, "bars": rules["bars"],
                       "hold": {"name": f"Buy and hold ${HOLD_USD:,}", "pnl": rules["hold_pnl"], "drawdown": rules["hold_drawdown"], "curve": rules["hold_curve"]},
                       "runs": runs, "stopped": self.cancel.is_set()})
            with self.lock: self.job.update(running=False, error="")
        except Exception as e:
            print("Replay problem:", type(e).__name__, e, flush=True)
            with self.lock: self.job.update(running=False, error=f"The replay stopped: {type(e).__name__}. Check the deploy log.")

    def team_rules(self):
        from desk import momentum_agent
        return momentum_agent
