"""A plain rule for the short Kalshi crypto markets. No AI: it compares the market's price with the chance that a random walk, at the
recent speed of the live price, ends above the strike. It only ever makes paper bets, and its record is kept apart so it can be judged."""
import math

import guard

MIN_PRICE = 0.20   # the cheapest side the rule will pay for: long shots below this lose more often than their price says
STAKE = 25.0          # dollars per bet
MIN_EDGE = 0.07       # the rule's chance must beat what you pay by this much, after the paper fee
MAX_EDGE = 0.15       # an edge bigger than this is skipped: in the record such bets won far less often than the rule said
MAX_GAP = 0.30        # a rule chance more than this far from the market is more likely a data problem than a bargain: skip
MAX_OPEN = 4
PER_DAY = 40
MIN_LEFT, MAX_LEFT = 180, 3600       # seconds to close
MIN_SAMPLES, SAMPLE_SPAN = 40, 3600  # samples needed, and how far back they count
MAX_AGE = 45                         # the live price must be at least this fresh
ASSETS = {"Bitcoin": "BTC/USD", "Ethereum": "ETH/USD"}
# hourly index markets: Kalshi's market name -> the fund the desk prices, whose moves stand in for the index
INDEX = {"S&P 500": "SPY", "Nasdaq-100": "QQQ"}
INDEX_AGE = 150       # the fund's latest quote must be at least this fresh (the stock desk polls more slowly than the crypto one)
INDEX_SPAN = 4800     # seconds of quotes kept: an hour of market plus the lead-in
INDEX_STAKE, INDEX_PER_DAY, INDEX_MAX_OPEN = 25.0, 12, 3


def cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def per_second_vol(samples):
    """Standard deviation of the log price per square-root second, from [(time, price), ...] oldest first. None if there is too little to go on."""
    if len(samples) < MIN_SAMPLES: return None
    var = span = 0.0
    for (t0, p0), (t1, p1) in zip(samples, samples[1:]):
        dt = t1 - t0
        if dt <= 0 or p0 <= 0 or p1 <= 0 or dt > 120: continue      # a gap this long would smear one big move over a lot of time
        var += math.log(p1 / p0) ** 2; span += dt
    if span < 300: return None
    return math.sqrt(var / span)


def fair_yes(price, strike, left, vol):
    """Chance the price is above the strike when the market closes, if it moves like a random walk with no drift."""
    if price <= 0 or strike <= 0 or left <= 0 or not vol: return None
    if vol * math.sqrt(left) < 1e-9: return 1.0 if price >= strike else 0.0
    return cdf(math.log(price / strike) / (vol * math.sqrt(left)))


def decide(m, price, samples, now, fee, p=None, skipped=None, why=None, info=None):
    """Returns (side, fair chance of yes, edge) or None. m is one quick market; price is the live price of its coin.
    A bet passed over only because its edge is over max_edge is appended to skipped, if given, as (side, fair, edge, price paid).
    When why is given, the reason for passing is put in it: why["reason"] is time, vol, gap, price, edge or maxedge (and why["edge"] the best edge seen)."""
    p = p or {}
    why = why if why is not None else {}
    left = m["end"] - now
    if not p.get("min_left", MIN_LEFT) <= left <= p.get("max_left", MAX_LEFT) or not m.get("strike"): why["reason"] = "time"; return None
    vol = per_second_vol(samples)
    if not vol: why["reason"] = "vol"; return None
    floor = (p.get("vol_floors") or {}).get(m.get("asset"))        # the options market's own view of how fast the price can move (Deribit IV, VIX)
    if floor and floor > vol:
        vol = floor
        if info is not None: info["vol_floor"] = floor
    fair = fair_yes(price, m["strike"], left, vol * p.get("vol_scale", 1.0))
    if fair is None or abs(fair - m["yes"]) > p.get("max_gap", MAX_GAP): why["reason"] = "gap"; return None
    raw = fair
    fair = guard.shrink(raw, m["yes"], p.get("model_weight", guard.MODEL_WEIGHT))        # lean toward the market: big disagreements with it have been mostly the rule's own error
    if info is not None: info.update(p_model=round(raw, 4), p_adj=round(fair, 4), p_market=round(m["yes"], 4))
    yes_cost, no_cost = m["ask"] / (1 - fee), (1 - m["bid"]) / (1 - fee)    # what a dollar of payout really costs after the fee
    ey, en = fair - yes_cost, (1 - fair) - no_cost
    side, edge = ("YES", ey) if ey >= en else ("NO", en)
    paid = m["ask"] if side == "YES" else 1 - m["bid"]
    why["edge"] = edge
    if not guard.price_ok(paid, {"min_price": p.get("min_price", MIN_PRICE), "max_price": p.get("max_price", guard.MAX_PRICE)}): why["reason"] = "price"; return None   # cheap long shots win far less often than their price implies; at the top the fee eats the room
    if edge < p.get("min_edge", MIN_EDGE): why["reason"] = "edge"; return None
    if edge > p.get("max_edge", 1.0):
        why["reason"] = "maxedge"
        if skipped is not None: skipped.append((side, fair, edge, paid))
        return None
    return (side, fair, edge)
