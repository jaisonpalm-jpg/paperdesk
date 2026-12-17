"""Where the Market Scout looks: Alpaca's movers and most-active lists, filtered in plain code.
The model never browses. It reads this short list and says which few are worth the team's time."""
import re

SCREENER = "https://data.alpaca.markets/v1beta1/screener"
STOCK_OK = re.compile(r"^[A-Z]{1,5}$")  # no warrants, rights or odd share classes
PAIR_OK = re.compile(r"^[A-Z]{2,6}/USD$")


def num(v):
    try:
        v = float(v)
        return v if v == v and abs(v) != float("inf") else None
    except (TypeError, ValueError):
        return None


def universe(get_json, auth, watched, stocks=True, crypto=True, min_price=5.0, per_kind=10):
    """Candidates worth a look, never anything already watched. get_json(url, body, headers) -> parsed JSON."""
    rows = []
    if crypto:
        out = get_json(SCREENER + "/crypto/movers?top=25", None, auth)
        seen = set()
        for item in (out.get("gainers") or []) + (out.get("losers") or []):
            sym, pct, price = str(item.get("symbol", "")).upper(), num(item.get("percent_change")), num(item.get("price"))
            if not PAIR_OK.match(sym) or sym in watched or sym in seen or pct is None or not price: continue
            seen.add(sym)
            rows.append({"symbol": sym, "kind": "crypto", "price": price, "pct": pct, "active": False})
        rows = sorted(rows, key=lambda r: -abs(r["pct"]))[:per_kind]
    if stocks:
        movers = get_json(SCREENER + "/stocks/movers?top=25", None, auth)
        actives = get_json(SCREENER + "/stocks/most-actives?by=volume&top=25", None, auth)
        busy = {str(a.get("symbol", "")).upper() for a in actives.get("most_actives") or []}
        found, seen = [], set()
        for item in (movers.get("gainers") or []) + (movers.get("losers") or []):
            sym, pct, price = str(item.get("symbol", "")).upper(), num(item.get("percent_change")), num(item.get("price"))
            # a price floor keeps penny stocks out; being on the most-active list is the volume check
            if not STOCK_OK.match(sym) or sym in watched or sym in seen or pct is None or not price or price < min_price: continue
            seen.add(sym)
            found.append({"symbol": sym, "kind": "stock", "price": price, "pct": pct, "active": sym in busy})
        rows += sorted(found, key=lambda r: (not r["active"], -abs(r["pct"])))[:per_kind]
    return rows


def describe(rows):
    return "\n".join(f"{r['symbol']} | {r['kind']} | price {r['price']:.4g} | {r['pct']:+.1f}% today"
                     + (" | among the most active" if r["active"] else "") + (" | " + r["note"] if r.get("note") else "") for r in rows)
