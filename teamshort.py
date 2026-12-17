"""The team short account: a $10,000 paper account where the agent team shorts stocks.

Like the short rule, it runs on flipped prices (see short.py), so the ordinary long-only accounting works: buying the flipped
price is opening a short, and a price rise shows up as a loss. The team itself never sees flipped prices: this agent turns them
back into real ones and asks the team in "short" mode (SHORT, COVER or HOLD).

Only stocks on the short scout's list get an AI call; anything else is held without one, so the cost stays small. Plain-code
guards, ahead of the team:
- flat by 3:50 pm Eastern, and no new shorts after 3:30 pm: nothing held overnight;
- no new short into an earnings report today or tomorrow;
- at most $500 a short until the account has a record (the desk's own 1.5% stop limits each loss).
"""
import time
from datetime import datetime, timezone

import fx

START, MAX_USD, STOP = 10_000.0, 500.0, 0.015
FLAT_AT, LAST_OPEN = 15 * 60 + 50, 15 * 60 + 30


def fund(desk):
    if not desk.get("short_funded", False):
        desk.put("cash", START); desk.put("short_funded", True)
    if desk.get("limits", {}).get("stop_loss") != STOP:      # restores the 1.5% stop if an earlier version let the stock desk overwrite it
        desk.put("limits", {**desk.get("limits", {}), "stop_loss": STOP})


def make_agent(team, short_list, earnings_soon, now=time.time):
    """short_list() -> symbols the scout picked; earnings_soon(sym) -> True when a report is due today or tomorrow."""
    def agent(closes, position_value, symbol="SPY"):
        t = now()
        e = fx.eastern(datetime.fromtimestamp(t, timezone.utc))
        mins = e.hour * 60 + e.minute
        if position_value > 0 and mins >= FLAT_AT:
            return {"action": "SELL", "usd": position_value, "why": "Team shorts: covering by 3:50 pm, nothing held overnight."}
        if position_value <= 0:
            if symbol not in short_list(): return {"action": "HOLD", "usd": 0, "why": "Team shorts: not on the short scout's list."}
            if mins >= LAST_OPEN: return {"action": "HOLD", "usd": 0, "why": "Team shorts: too late in the day to open a short."}
            try:
                if earnings_soon(symbol): return {"action": "HOLD", "usd": 0, "why": "Team shorts: earnings today or tomorrow, no new short."}
            except Exception:
                pass
        real = [1.0 / c for c in closes if c]
        p = team.decide(real, position_value, t, symbol, side="short")
        if p.get("action") == "BUY": p = {**p, "usd": min(float(p.get("usd") or 0), MAX_USD)}
        return p
    return agent
