"""Which crypto coins are busiest: Hyperliquid's public 24-hour volume ranking (free, no key, read only).
The autopilot uses it once a day to put the most-traded coins that the price feed carries on the Crypto desk."""
import re

URL = "https://api.hyperliquid.xyz/info"
NAME = re.compile(r"^[A-Z]{2,5}$")   # plain tickers only; Hyperliquid's "kPEPE"-style lots and odd names are skipped


def ranked(reply, top=15):
    """Coin names by 24-hour dollar volume, busiest first, from a metaAndAssetCtxs reply."""
    meta, ctxs = reply[0], reply[1]
    out = []
    for u, c in zip(meta.get("universe") or [], ctxs):
        name = str(u.get("name", ""))
        if u.get("isDelisted") or not NAME.match(name): continue
        try: out.append((float(c["dayNtlVlm"]), name))
        except (KeyError, TypeError, ValueError): continue
    return [n for v, n in sorted(out, reverse=True) if v > 0][:top]


def popular(get_json, top=15):
    return ranked(get_json(URL, {"type": "metaAndAssetCtxs"}, None), top)
