"""Entry filter for the Trend rule on crypto and forex (trend-v2, 12/19/2026).

The plain trend rule buys whenever the 2-hour average is above the 8-hour average. That was losing in choppy markets, so three checks
now stand in front of every buy:
  1. the market mood (the same daily-chart reading the team uses) must not be choppy or risk-off. Forex has no mood reading, so it skips this one;
  2. the price must be at or above today's VWAP;
  3. the cross must be real: the 2-hour average must sit more than 0.25 hourly ATRs above the 8-hour average, so a whisker-thin cross is skipped.
Where a reading is missing (no volume for a VWAP, too few hours for an ATR) that one check is skipped and the rule behaves as before.
Exits are untouched. Plain code, paper money, nothing here places an order.
"""
import riskstops
import setupveto

RULE_VERSION = "trend-v2"     # v1: no filters
WHIPSAW_ATR = 0.25


def make(regime, kind):
    """regime: guards.Regime or None. kind: 'crypto', 'stocks' or 'fx'. Returns check(sym, market, now) -> "" when the buy may go ahead, else why not."""
    def check(sym, m, now):
        if not m: return ""
        r = regime.get(kind) if regime else None
        if r and r["label"] in ("choppy", "risk-off"):
            return f"Trend filter: the market mood is {r['label']}, longs wait for a trending market"
        price = m.get("ask")
        vw = setupveto.vwap_today(m.get("candles"), sym, now) if m.get("candles") else None
        if vw and price and price < vw:
            return f"Trend filter: price is {price / vw - 1:+.2%} under today's VWAP"
        bars = [c for _, c in m.get("bars") or []]
        a = riskstops.atr_pct(m.get("candles")) if m.get("candles") else None
        if a and len(bars) >= 32 and price:
            fast, slow = sum(bars[-8:]) / 8, sum(bars[-32:]) / 32
            if fast - slow <= WHIPSAW_ATR * a * price:
                return f"Trend filter: the 2h average is only {(fast - slow) / price:.2%} above the 8h average, inside {WHIPSAW_ATR}x the hourly range ({a:.2%}): a whipsaw cross"
        return ""
    return check
