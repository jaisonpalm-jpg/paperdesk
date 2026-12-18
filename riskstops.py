"""Volatility stops and risk sizing, in plain code.

The fixed stop sells any position that is down a set share (1.5% by default) whatever the market. That is loose for a calm
market and inside the normal wiggle of a jumpy one. Here the stop is set from the market's own recent movement instead:
ATR (average true range) of hourly candles, times ATR_MULT, plus both fees, since the desk measures gains after fees.

Sizing follows from it so that a stop-out costs about the same as it would under the fixed stop: the team's order is scaled
by fixed stop / volatility stop. A wide stop gets a smaller position, a tight stop a larger one, and the money at risk per
trade stays where the team's confidence put it. The team still decides what to buy and when; this only changes where the
stop sits and how many dollars go in.
"""

ATR_MULT = 2.0            # stop this many hourly ATRs below the entry
ATR_HOURS = 14            # hours averaged
MIN_HOURS = 6             # fewer complete hours than this: no reading, the fixed stop applies
BOUNDS = (0.004, 0.08)    # price distance kept between 0.4% and 8%
FX_BOUNDS = (0.001, 0.02) # currencies move far less
SCALE = (0.25, 3.0)       # an order is never cut below a quarter or raised above three times what the team asked for


def hourly(candles):
    """15-minute candles [t, o, h, l, c] -> complete hourly (high, low, close), oldest first. The hour still forming is left out."""
    groups = {}
    for c in sorted(candles or [], key=lambda x: x[0]):
        if len(c) < 5: continue
        h = int(c[0] // 3600)
        g = groups.get(h)
        groups[h] = [max(g[0], c[2]), min(g[1], c[3]), c[4], g[3] + 1] if g else [c[2], c[3], c[4], 1]
    return [tuple(g[:3]) for _, g in sorted(groups.items()) if g[3] >= 4]


def atr_pct(candles, hours=ATR_HOURS):
    """Average true range of the last `hours` complete hours, as a share of the last close. None when there is too little."""
    bars = hourly(candles)
    trs = [max(h - l, abs(h - bars[i - 1][2]), abs(l - bars[i - 1][2])) for i, (h, l, _) in enumerate(bars) if i > 0]
    trs = trs[-hours:]
    if len(trs) < MIN_HOURS or bars[-1][2] <= 0: return None
    return sum(trs) / len(trs) / bars[-1][2]


def atr_hourly(bars, hours=ATR_HOURS):
    """The same reading from ready-made hourly candles [(high, low, close)], oldest first, the last one complete."""
    bars = [b for b in bars or [] if len(b) == 3 and b[2] > 0]
    trs = [max(h - l, abs(h - bars[i - 1][2]), abs(l - bars[i - 1][2])) for i, (h, l, _) in enumerate(bars) if i > 0][-hours:]
    if len(trs) < MIN_HOURS: return None
    return sum(trs) / len(trs) / bars[-1][2]


def stop_for(candles, fee, is_fx=False, hourly=None):
    """The stop as a loss after fees, the same units as the desk's stop_loss setting. None means use the fixed stop.
    hourly: ready-made hourly candles, used when there are no 15-minute ones (the copy accounts, priced from Hyperliquid)."""
    a = atr_pct(candles) if candles else atr_hourly(hourly)
    if a is None: return None
    lo, hi = FX_BOUNDS if is_fx else BOUNDS
    return min(hi, max(lo, ATR_MULT * a)) + 2 * fee


def scale(stop, fixed):
    """How much to multiply the team's order by so a stop-out risks what the fixed stop would have."""
    if not stop or stop <= 0 or not fixed: return 1.0
    return min(SCALE[1], max(SCALE[0], fixed / stop))
