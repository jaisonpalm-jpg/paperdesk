"""Kalshi's short markets (crypto 15 minute, hourly and daily; daily city temperatures; hourly stock index; Fed and inflation), read from its public market data. No key, no account, nothing can be traded:
the paper book in predict.py keeps the bets. Prices are dollars between 0 and 1, like Polymarket's."""
import re
import urllib.parse
from datetime import datetime, timezone

import weather

BASE = "https://external-api.kalshi.com/trade-api/v2/markets"
# series ticker -> (asset, label, how many to list)
SERIES = {"KXBTC15M": ("Bitcoin", "15 min", 2), "KXETH15M": ("Ethereum", "15 min", 2), "KXSOL15M": ("Solana", "15 min", 2),
          "KXBTC": ("Bitcoin", "1 hour", 3), "KXETH": ("Ethereum", "1 hour", 3), "KXBTCD": ("Bitcoin", "daily", 3), "KXETHD": ("Ethereum", "daily", 3),
          "KXINXHUD": ("S&P 500", "hourly index", 2), "KXNDQHUD": ("Nasdaq-100", "hourly index", 2),
          "KXFEDDECISION": ("Fed decision", "economy", 6), "KXTSAW": ("TSA screenings", "weekly TSA", 12),
          "KXEURUSD": ("EUR/USD", "fx range", 16), "KXUSDJPY": ("USD/JPY", "fx range", 16), "KXEURUSDAW": ("EUR/USD", "fx above", 20), "KXCPIYOY": ("CPI inflation", "economy", 6), "KXCPICORE": ("Core CPI", "economy", 6),
          "KXRATECUTCOUNT": ("Rate cuts", "economy", 6), "KXCPI": ("CPI", "economy", 6), "KXGDP": ("GDP", "economy", 6), "KXPAYROLLS": ("Payrolls", "economy", 6), "KXU3": ("Unemployment", "economy", 6),
          "KXGOLD15M": ("Gold", "15 min comm", 2), "KXSILVER15M": ("Silver", "15 min comm", 2), "KXWTI15M": ("WTI Oil", "15 min comm", 2),
          "KXAAAGASW": ("AAA gas (week)", "gas", 10), "KXAAAGASM": ("AAA gas (month)", "gas", 10)}
CITY = {}                                               # series -> key in weather.CITIES
for _k, _c in weather.CITIES.items():
    SERIES[_c["series"]] = (_c["name"], "daily temp", 12); CITY[_c["series"]] = _k
GROUP = {"15 min": "crypto", "1 hour": "crypto", "daily": "crypto", "daily temp": "temp", "hourly index": "stocks", "economy": "economy", "weekly TSA": "weekly", "fx range": "forex", "fx above": "forex", "15 min comm": "comm", "gas": "gas"}
HORIZON = {"economy": 75 * 86400, "weekly": 8 * 86400, "gas": 40 * 86400}                       # how far ahead a market may close and still be listed (default 40 hours)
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


MONTHS = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}


def temp_range(m):
    """(low, high, 'YYYY-MM-DD') for a temperature market from its wording, with None for an open end; None if it cannot be read."""
    text = " ".join(str(m.get(k) or "") for k in ("yes_sub_title", "title", "subtitle"))
    d = re.search(r"-(\d\d)([A-Z]{3})(\d\d)(?:-|$)", str(m.get("ticker", "")))
    if not d or d.group(2) not in MONTHS: return None
    day = f"{2000 + int(d.group(1))}-{MONTHS[d.group(2)]:02d}-{d.group(3)}"
    b = re.search(r"(-?\d+)\s*°?\s*(?:to|-)\s*(-?\d+)", text)
    if b and int(b.group(1)) <= int(b.group(2)): return int(b.group(1)), int(b.group(2)), day
    a = re.search(r"(-?\d+)\s*°?\s*or\s*(?:above|higher|more|warmer)", text)
    if a: return int(a.group(1)), None, day
    c = re.search(r"(-?\d+)\s*°?\s*or\s*(?:below|lower|less|colder)", text)
    if c: return None, int(c.group(1)), day
    return None


def econ_question(m):
    """'Fed decision in January: Fed maintains rate?' from the market's title and the outcome it pays on."""
    clean = lambda x: " ".join(re.sub(r"[<>]", "", str(x or "")).split()).rstrip("?").strip()
    title, sub = clean(m.get("title")), clean(m.get("yes_sub_title"))
    return ((f"{title}: {sub}" if sub and sub.lower() not in title.lower() else title or sub)[:220]) + "?"


def parse(m, series, now):
    """One Kalshi market as the same plain dict predict.parse_market makes, or None if it is not a simple above-the-price market."""
    if not isinstance(m, dict) or series not in SERIES or not SOURCE_OK(m.get("ticker")): return None
    asset, label, _ = SERIES[series]
    stype, strike, end = str(m.get("strike_type") or "greater"), num(m.get("floor_strike")), moment(m.get("close_time"))
    rng = temp_range(m) if label == "daily temp" else None
    lo = hi = None
    if label.startswith("fx"):                       # currencies: a range, or one open-ended side of it
        floor_, cap = num(m.get("floor_strike")), num(m.get("cap_strike"))
        if stype == "between": lo, hi = floor_, cap
        elif stype.startswith("greater"): lo = floor_
        elif stype.startswith("less"): hi = cap if cap is not None else floor_
        if end is None or (lo is None and hi is None): return None
    elif label == "daily temp":
        if rng is None or end is None: return None
    elif label == "economy":
        if end is None or not str(m.get("title") or m.get("yes_sub_title") or "").strip(): return None
    elif strike is None or end is None or not stype.startswith("greater"): return None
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
    return {"id": PREFIX + str(m["ticker"]), "token": "", "src": "kalshi", "kind": label, "group": GROUP[label], "city": CITY.get(series, ""), "asset": asset, "strike": strike if rng is None and label != "economy" and not label.startswith("fx") else None, "lo": lo, "hi": hi,
            "question": (f"{asset} high on {rng[2]}: " + (f"{rng[0]}° or above" if rng[1] is None else f"{rng[1]}° or below" if rng[0] is None else f"{rng[0]}° to {rng[1]}°") + "?" if rng is not None else
                         econ_question(m) if label == "economy" else
                         (f"{asset} " + (f"between {lo:g} and {hi:g}" if lo is not None and hi is not None else f"at {lo:g} or above" if lo is not None else f"below {hi:g}") + f" at {'10 am' if label == 'fx range' else '5 pm'} Eastern?") if label.startswith("fx") else
                         f"Average daily TSA screenings above {strike * 1e6 if strike < 100 else strike:,.0f} for the week ending {m['ticker'].split('-')[1]}?" if label == "weekly TSA" else
                         f"{asset} above ${strike:,.{3 if label == 'gas' else 2}f} when this {label.replace(' comm', '')} market closes?" if label != "hourly index" else f"{asset} above {strike:,.2f} when the hour ends?"),
            "expires": moment(m.get("expected_expiration_time") or m.get("expiration_time") or m.get("latest_expiration_time")),
            "range": rng,
            "yes": yes, "bid": bid, "ask": ask, "volume24h": vol, "move": 0.0, "liquidity": num(m.get("open_interest_fp")) or num(m.get("open_interest")) or 0.0,
            "end": end, "closed": closed, "active": status in ("active", "open", ""), "accepting": not closed,
            "url": "https://kalshi.com/markets/" + urllib.parse.quote(series.lower())}


def fetch_quick(get_json, now, groups=None, report=None):
    """Open short markets closing soonest in each series, 15-minute ones first. groups limits which kinds are asked for (default all).
    report, a dict, gets {series: (markets Kalshi sent, markets kept, error or "")} for the logs."""
    out = []
    for series, (asset, label, keep) in SERIES.items():
        if groups is not None and GROUP[label] not in groups: continue
        try:
            raw = (get_json(BASE + "?" + urllib.parse.urlencode({"series_ticker": series, "status": "open", "limit": 200})) or {}).get("markets") or []
        except Exception as e:
            if report is not None: report[series] = (0, 0, f"{type(e).__name__} {getattr(e, 'code', '')}".strip())
            continue                                     # one series being down must not hide the others
        got = [m for m in (parse(r, series, now) for r in raw) if m and not m["closed"] and 0.03 <= m["yes"] <= 0.97 and m["end"] - now <= HORIZON.get(GROUP[label], 40 * 3600)]
        if label == "daily temp": got.sort(key=lambda m: (m["end"], (m["range"][0] if m["range"][0] is not None else -999)))
        elif label == "weekly TSA": got.sort(key=lambda m: (m["end"], m["strike"] or 0))
        elif label.startswith("fx"): got.sort(key=lambda m: (m["end"], m["lo"] if m["lo"] is not None else -1e9))
        elif label in ("1 hour", "daily", "economy", "gas"):
            soonest = min((m["end"] for m in got), default=None)
            got = sorted((m for m in got if m["end"] == soonest), key=lambda m: abs(m["yes"] - 0.5))
        else:
            got.sort(key=lambda m: m["end"])
        out += got[:keep]
        if report is not None: report[series] = (len(raw), min(len(got), keep), "")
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
