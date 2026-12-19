"""Three guards shared by every quick-market rule: how far to trust the rule's own chance, what the real order book would fill, and how the rule's
chances have scored against the market's own price. Plain math, no AI; nothing here places an order (the book is read only)."""
import math

MODEL_WEIGHT = 0.65       # share of the rule's own chance in the chance it bets on; the rest is the market's mid price
MAX_BOOK_SPREAD = 0.05    # skip when the book's best ask is this far above its best bid
MIN_PRICE, MAX_PRICE = 0.20, 0.85
NEAR = 0.01               # depth is counted at the best ask and up to this much worse
BREAKER_N, BRIER_MARGIN, DRAWDOWN_X, MIN_SHOWN = 20, 0.03, 5.0, 10


def shrink(p_model, p_market, w=MODEL_WEIGHT):
    """p_adj = w * p_model + (1 - w) * p_market, with w kept between 0 and 1."""
    w = max(0.0, min(1.0, float(w)))
    return w * p_model + (1 - w) * p_market


def price_ok(paid, p):
    """True when what would be paid per dollar of payout sits inside the rule's price range."""
    return p.get("min_price", MIN_PRICE) - 1e-9 <= paid <= p.get("max_price", MAX_PRICE) + 1e-9


def _levels(rows, scale=1.0):
    out = []
    for r in rows or []:
        try:
            price, qty = float(r[0]) * scale, float(r[1])
        except (TypeError, ValueError, IndexError): continue
        if 0 < price < 1 + 1e-9 and qty > 0: out.append((price, qty))
    return sorted(out)


def parse_book(reply):
    """Kalshi's order book as {"yes": [(price, qty), ...], "no": [...]}: bids only, prices in dollars, lowest first.
    Reads the dollar form (orderbook_fp) and the older cents form (orderbook). None when the reply is not an order book."""
    reply = reply or {}
    if not isinstance(reply, dict) or not ("orderbook_fp" in reply or "orderbook" in reply): return None      # not an order book at all
    fp = reply.get("orderbook_fp")
    if isinstance(fp, dict): return {"yes": _levels(fp.get("yes_dollars")), "no": _levels(fp.get("no_dollars"))}
    old = reply.get("orderbook") or {}
    return {"yes": _levels(old.get("yes"), 0.01), "no": _levels(old.get("no"), 0.01)}


def assess(book, side, stake, max_spread=MAX_BOOK_SPREAD):
    """What buying `stake` dollars of this side would really do on the book.
    Returns {ok, reason, price (average over the levels it takes), spread, depth_usd (dollars for sale within 1 cent of the best ask)}."""
    yes, no = book["yes"], book["no"]
    asks = sorted((1 - p, q) for p, q in (no if side == "YES" else yes))        # a bid on the other side is an ask on this one
    bids = yes if side == "YES" else no
    out = {"ok": False, "reason": "", "price": None, "spread": None, "depth_usd": 0.0}
    if not asks: out["reason"] = "empty"; return out
    best = asks[0][0]
    out["depth_usd"] = round(sum(p * q for p, q in asks if p <= best + NEAR + 1e-9), 2)
    if not bids: out["reason"] = "spread"; return out                              # nobody is bidding for this side: there is no price to leave at
    out["spread"] = round(best - bids[-1][0], 4)
    if out["spread"] > max_spread + 1e-9: out["reason"] = "spread"; return out
    if out["depth_usd"] < stake: out["reason"] = "depth"; return out
    left, contracts = stake, 0.0
    for p, q in asks:
        take = min(left, p * q); contracts += take / p; left -= take
        if left <= 1e-9: break
    if left > 1e-6: out["reason"] = "depth"; return out
    out["price"] = round(stake / contracts, 4); out["ok"] = True
    return out


def brier(pairs):
    """Mean squared miss of chances against what happened. pairs: [(chance the side wins, 1 or 0), ...]; None when empty."""
    return sum((p - y) ** 2 for p, y in pairs) / len(pairs) if pairs else None


def scores(rows):
    """rows: settled bets, oldest first, each with won, fair (the chance the rule gave its side) and optionally p_model and p_market (the market's chance for that side at entry).
    Returns {n, rule, market, adj}: the rule's raw model if logged, else the chance it bet on; and the market's own price at entry."""
    use = [r for r in rows if r.get("p_market") is not None or r.get("price") is not None]
    if not use: return {"n": 0, "rule": None, "market": None, "adj": None}
    y = lambda r: 1.0 if r["won"] else 0.0
    mk = lambda r: r["p_market"] if r.get("p_market") is not None else r["price"]
    return {"n": len(use), "rule": round(brier([(r["p_model"] if r.get("p_model") is not None else r["fair"], y(r)) for r in use]), 4),
            "adj": round(brier([(r["fair"], y(r)) for r in use]), 4), "market": round(brier([(mk(r), y(r)) for r in use]), 4)}


def breaker(rows, stake):
    """Why a rule should pause, or ''. rows: its settled bets, oldest first, since it was last switched on. Needs a full window of 20 settled bets:
    (a) its raw chances scored worse than the market's own price by over 0.03 Brier, or (b) money fell by 5 bets' worth from a peak within the window."""
    w = rows[-BREAKER_N:]
    if len(w) < BREAKER_N: return ""
    s = scores(w)
    if s["rule"] is not None and s["rule"] > s["market"] + BRIER_MARGIN:
        return f"Over its last {BREAKER_N} settled bets its chances scored {s['rule']:.3f} (Brier, lower is better) against the market's {s['market']:.3f}: worse than just using the market's price."
    run = peak = worst = 0.0
    for r in w:
        run += r["pnl"]; peak = max(peak, run); worst = max(worst, peak - run)
    if worst >= DRAWDOWN_X * stake: return f"Its paper money fell ${worst:,.0f} from a peak within its last {BREAKER_N} settled bets (limit ${DRAWDOWN_X * stake:,.0f})."
    return ""
