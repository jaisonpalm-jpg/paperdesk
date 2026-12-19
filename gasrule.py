"""The AAA gas rule (gas-v1): Kalshi's weekly and monthly 'AAA national average above $X' markets. The national average moves a fraction of a cent a day, so the rule projects today's
average forward by a damped version of its last-week drift and asks how likely that lands above the strike given a typical daily wobble. It starts OFF and always records what it
would have done (read-only telemetry on the card) so the edge maths can be inspected before any paper money rides on it."""
import math

import guard
from quickrule import cdf

STAKE, MAX_OPEN, PER_DAY = 25.0, 4, 6
DRIFT_KEEP = 0.5       # share of the last week's daily drift assumed to continue
DAY_SD = 0.004         # typical size of a day's change in the national average, dollars
FLOOR_SD = 0.004       # the least spread allowed, so a market a few hours from close is never called certain
MIN_LEFT = 6 * 3600    # seconds: no new bets this close to settlement


def fair_above(view, strike, left):
    """Chance the national average is above the strike when the market settles, or None without a usable view. view is feeds.gas_view()."""
    if not view or not strike or left <= 0: return None
    days = left / 86400
    mu = view["now"] + (view.get("drift") or 0.0) * DRIFT_KEEP * days
    sd = max(FLOOR_SD, DAY_SD * math.sqrt(max(days, 0.25)))
    return cdf((mu - strike) / sd)


def decide(m, view, now, fee, p=None, why=None, info=None):
    """(side, fair chance of yes, edge) or None. why['reason'] says why not; info collects the numbers for the card."""
    p = p or {}
    why = why if why is not None else {}
    left = m["end"] - now
    if left < p.get("min_left", MIN_LEFT): why["reason"] = "time"; return None
    raw = fair_above(view, m.get("strike"), left)
    if raw is None: why["reason"] = "nodata"; return None
    if info is not None: info.update(p_model=round(raw, 4), p_market=round(m["yes"], 4))
    if abs(raw - m["yes"]) > p.get("max_gap", 0.30): why["reason"] = "gap"; return None
    fair = guard.shrink(raw, m["yes"], p.get("model_weight", guard.MODEL_WEIGHT))
    if info is not None: info["p_adj"] = round(fair, 4)
    yes_cost, no_cost = m["ask"] / (1 - fee), (1 - m["bid"]) / (1 - fee)
    ey, en = fair - yes_cost, (1 - fair) - no_cost
    side, edge = ("YES", ey) if ey >= en else ("NO", en)
    paid = m["ask"] if side == "YES" else 1 - m["bid"]
    why["edge"], why["side"], why["fair"] = edge, side, fair
    if not guard.price_ok(paid, {"min_price": p.get("min_price", 0.20), "max_price": p.get("max_price", guard.MAX_PRICE)}): why["reason"] = "price"; return None
    if edge < p.get("min_edge", 0.08): why["reason"] = "edge"; return None
    if edge > p.get("max_edge", 0.15): why["reason"] = "maxedge"; return None
    return (side, fair, edge)
