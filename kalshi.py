"""Kalshi's short crypto markets (15 minute, hourly, daily), read from its public market data. No key, no account, nothing can be traded:
the paper book in predict.py keeps the bets. Prices are dollars between 0 and 1, like Polymarket's."""
import urllib.parse
from datetime import datetime, timezone

BASE = "https://external-api.kalshi.com/trade-api/v2/markets"
# series ticker -> (asset, label, how many to list)
SERIES = {"KXBTC15M": ("Bitcoin", "15 min", 2), "KXETH15M": ("Ethereum", "15 min", 2), "KXSOL15M": ("Solana", "15 min", 2),
          "KXBTC": ("Bitcoin", "1 hour", 3), "KXETH": ("Ethereum", "1 hour", 3), "KXBTCD": ("Bitcoin", "daily", 3), "KXETHD": ("Ethereum", "daily", 3)}
PREFIX = "K:"
SOURCE_OK = lambda ticker: bool(ticker) and all(c.isalnum() or c in "-_." for c in ticker) and len(ticker) < 80


def num(x):
    try:
        v = float(x)
        return v if v == v and abs(v) != float("inf") else None
    except (TypeError, ValueError):
        return None


def dollars(m, name):
    """A price as dollars 0..1 from either the `_dollars` field or an older whole-cents field."""
    v = num(m.get(name + "_dollars"))
    if v is None:
        c = num(m.get(name))
        v = c / 100 if c is not None else None
    return v if v is not None and 0 <= v <= 1 else None


def moment(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def parse(m, series, now):
    """One Kalshi market as the same plain dict predict.parse_market makes, or None if it is not a simple above-the-price market."""
    if not isinstance(m, dict) or series not in SERIES or not SOURCE_OK(m.get("ticker")): return None
    asset, label, _ = SERIES[series]
    stype, strike, end = str(m.get("strike_type") or "greater"), num(m.get("floor_strike")), moment(m.get("close_time"))
    if strike is None or end is None or not stype.startswith("greater"): return None
    bid, ask, last = dollars(m, "yes_bid"), dollars(m, "yes_ask"), dollars(m, "last_price")
    result = str(m.get("result") or "").lower()
    status = str(m.get("status") or "").lower()
    closed = result in ("yes", "no") or status in ("closed", "determined", "finalized", "settled") or end <= now
    if result in ("yes", "no"): yes = 1.0 if result == "yes" else 0.0; bid = ask = yes
    elif bid is not None and ask is not None and bid <= ask and (ask > 0): yes = (bid + ask) / 2
    elif last is not None: yes, bid, ask = last, max(0.0, last - 0.01), min(1.0, last + 0.01)
    else: return None
    if bid is None or ask is None or not 0 <= bid <= ask <= 1: bid, ask = max(0.0, yes - 0.01), min(1.0, yes + 0.01)
    vol = num(m.get("volume_24h_fp")) or num(m.get("volume_24h")) or num(m.get("volume_fp")) or num(m.get("volume")) or 0.0
    return {"id": PREFIX + str(m["ticker"]), "token": "", "src": "kalshi", "kind": label, "asset": asset, "strike": strike, "question": f"{asset} above ${strike:,.2f} when this {label} market closes?",
            "yes": yes, "bid": bid, "ask": ask, "volume24h": vol, "move": 0.0, "liquidity": num(m.get("open_interest_fp")) or num(m.get("open_interest")) or 0.0,
            "end": end, "closed": closed, "active": status in ("active", "open", ""), "accepting": not closed,
            "url": "https://kalshi.com/markets/" + urllib.parse.quote(series.lower())}


def fetch_quick(get_json, now):
    """Open crypto markets closing soonest in each series, 15-minute ones first."""
    out = []
    for series, (asset, label, keep) in SERIES.items():
        try:
            raw = (get_json(BASE + "?" + urllib.parse.urlencode({"series_ticker": series, "status": "open", "limit": 200})) or {}).get("markets") or []
        except Exception:
            continue                                     # one series being down must not hide the others
        got = [m for m in (parse(r, series, now) for r in raw) if m and not m["closed"] and 0.03 <= m["yes"] <= 0.97 and m["end"] - now <= 40 * 3600]
        if label in ("1 hour", "daily"):
            soonest = min((m["end"] for m in got), default=None)
            got = sorted((m for m in got if m["end"] == soonest), key=lambda m: abs(m["yes"] - 0.5))
        else:
            got.sort(key=lambda m: m["end"])
        out += got[:keep]
    return out


def fetch_tickers(get_json, tickers, now):
    """Fresh quotes for specific Kalshi markets by id (closed and settled ones too, which is how a result shows up)."""
    out, ids = {}, [t[len(PREFIX):] for t in tickers if t.startswith(PREFIX)]
    for i in range(0, len(ids), 40):
        chunk = ids[i:i + 40]
        for r in (get_json(BASE + "?" + urllib.parse.urlencode({"tickers": ",".join(chunk), "limit": 100})) or {}).get("markets") or []:
            series = next((s for s in SERIES if str(r.get("ticker", "")).startswith(s + "-")), None)
            m = parse(r, series, now) if series else None
            if m: out[m["id"]] = m
    return out
