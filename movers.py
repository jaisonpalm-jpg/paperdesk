"""Missed movers: after each US session, take the day's biggest gainers ($5 and up) and work out what the trend rule and the
spike rule would actually have made on them, trading only during the session, on the same 15-minute candles, $2,000 a trade,
after the same cost per fill as the live desk. Any position still open at the close is sold at the close (a day trade).

This answers "are we missing real money, or only noise?" without hindsight: each rule only sees candles up to the moment it decides.

Day two: the next session, each of those gainers is checked again: the gap at the open, the move from 10:00 to the close (after the
opening half hour the morning check waits out), and the whole day. Whether the morning check picked it is kept with it, so the record
shows both whether follow-through pays and whether the picks beat the ones left alone.
"""
import json
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import clock
import newspicks
import spike
from desk import momentum_agent, us_market_open, STOCK_FEE

SCREENER = "https://data.alpaca.markets/v1beta1/screener/stocks"
BARS = "https://data.alpaca.markets/v2/stocks/bars"
TOP, MIN_PRICE, STAKE, KEEP_DAYS = 8, 5.0, 2000.0, 10
THIN_VOLUME, THIN_BARS = 20_000, 6   # pre-market shares and 5-minute bars below which a pre-market price is called thin
AFTER = 21 * 3600 + 15 * 60          # UTC: 4:15 pm New York in winter, 5:15 pm in summer; the session is over either way


def simulate(agent, bars, day, extras=False):
    """{pnl, trades} for one agent over the session on `day` (YYYY-MM-DD, UTC date of the session). bars: [(t, close, volume)] oldest first."""
    pnl, trades, held_usd, entry, opened = 0.0, 0, 0.0, None, None
    session = [i for i, b in enumerate(bars) if datetime.fromtimestamp(b[0], timezone.utc).strftime("%Y-%m-%d") == day and us_market_open(b[0] + 899)]
    if not session: return {"pnl": 0.0, "trades": 0}
    for i in session:
        closes, price = [b[1] for b in bars[:i + 1]], bars[i][1]
        value = held_usd * price / entry if entry else 0.0
        kw = {"volumes": [b[2] for b in bars[:i + 1]], "age": (bars[i][0] - opened) if entry else None, "times": [b[0] for b in bars[:i + 1]]} if extras else {}
        try: d = agent(closes, value, "SIM", **kw)
        except Exception: continue
        if d.get("action") == "BUY" and not entry:
            held_usd, entry, opened, trades = STAKE, price, bars[i][0], trades + 1
            pnl -= STAKE * STOCK_FEE
        elif d.get("action") == "SELL" and entry:
            pnl += value - held_usd - value * STOCK_FEE; held_usd, entry, opened = 0.0, None, None
    if entry:                                   # out at the close
        value = held_usd * bars[session[-1]][1] / entry
        pnl += value - held_usd - value * STOCK_FEE
    return {"pnl": round(pnl, 2), "trades": trades}


class Missed:
    def __init__(self, path, get_json, auth, desks, log=print, now=time.time):
        self.path, self.get_json, self.auth, self.desks, self.log, self.now = Path(path), get_json, auth, desks, log, now
        self.lock = threading.Lock()
        self.spike = spike.make_agent()

    def load(self):
        try: return json.loads(self.path.read_text())
        except Exception: return {"days": []}

    def save(self, d):
        tmp = self.path.with_suffix(".tmp"); tmp.write_text(json.dumps(d)); tmp.replace(self.path)

    def gainers(self):
        movers = self.get_json(SCREENER + "/movers?top=50", None, self.auth) or {}
        actives = self.get_json(SCREENER + "/most-actives?by=volume&top=50", None, self.auth) or {}
        syms = {str(x.get("symbol", "")).upper() for x in (movers.get("gainers") or []) + (actives.get("most_actives") or [])}
        return sorted(s for s in syms if newspicks.STOCK_OK.match(s) and s not in newspicks.FUNDS)

    def bars(self, symbols, start, timeframe):
        out, token = {}, None
        for _ in range(10):
            q = {"symbols": ",".join(symbols), "timeframe": timeframe, "start": newspicks.iso(start), "limit": 10000, "feed": "iex"}
            if token: q["page_token"] = token
            r = self.get_json(f"{BARS}?{urllib.parse.urlencode(q)}", None, self.auth) or {}
            for s, b in (r.get("bars") or {}).items(): out.setdefault(s, []).extend(b)
            token = r.get("next_page_token")
            if not token: break
        return out

    def run(self, now=None):
        """Score today's session. Returns the day's record, or None if there is nothing to do."""
        now = now or self.now()
        day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        syms = self.gainers()
        if not syms: return None
        daily = self.bars(syms, now - 5 * 86400, "1Day")
        moves = []
        for s, b in daily.items():
            b = [x for x in b if isinstance(x.get("c"), (int, float))]
            if len(b) >= 2 and b[-1].get("t", "").startswith(day) and b[-1]["c"] >= MIN_PRICE and b[-2]["c"] > 0:
                moves.append((b[-1]["c"] / b[-2]["c"] - 1, s, b[-1]["c"]))
        top = [m for m in sorted(moves, reverse=True) if m[0] > 0][:TOP]
        if not top: return None
        intraday = self.bars([s for _, s, _ in top], now - 8 * 86400, "15Min")
        watched = {s for d in self.desks.values() for s in d.symbols}
        rows = []
        for change, s, price in top:
            b = sorted((datetime.fromisoformat(x["t"].replace("Z", "+00:00")).timestamp(), float(x["c"]), x.get("v")) for x in intraday.get(s, []) if "t" in x and "c" in x)
            rows.append({"symbol": s, "change": round(change, 4), "price": price, "watched": s in watched,
                         "trend": simulate(momentum_agent, b, day), "spike": simulate(self.spike, b, day, extras=True)})
        prev = next((x for x in reversed(self.load().get("days", [])) if x["date"] < day), None)
        if prev:
            try: self.day_two(prev, day, now)
            except Exception as e: self.log(f"Missed movers problem: day two: {type(e).__name__} {e}")
        rec = {"date": day, "rows": rows, "trend": round(sum(r["trend"]["pnl"] for r in rows), 2), "spike": round(sum(r["spike"]["pnl"] for r in rows), 2)}
        with self.lock:
            d = self.load()
            if prev and prev.get("day2"):
                d["days"] = [prev if x["date"] == prev["date"] else x for x in d["days"]]
            d["days"] = ([x for x in d["days"] if x["date"] != day] + [rec])[-KEEP_DAYS:]; d["last"] = day; self.save(d)
        return rec

    def day_two(self, prev, day, now):
        """Fill prev["day2"]: how the previous session's gainers did in this session."""
        syms = [r["symbol"] for r in prev["rows"]]
        bars = self.bars(syms, now - 3 * 86400, "15Min")
        picked = set(self.load().get("morning", {}).get(day, []))
        cont = set(self.load().get("cont", {}).get(day, []))
        out = []
        for r in prev["rows"]:
            b = sorted((datetime.fromisoformat(x["t"].replace("Z", "+00:00")).timestamp(), float(x["o"]), float(x["c"])) for x in bars.get(r["symbol"], []) if "t" in x and "c" in x and "o" in x)
            sess = [x for x in b if datetime.fromtimestamp(x[0], timezone.utc).strftime("%Y-%m-%d") == day and us_market_open(x[0] + 899)]
            if len(sess) < 3 or not r.get("price"): continue
            base, opened, ten, close = r["price"], sess[0][1], sess[1][2], sess[-1][2]
            out.append({"symbol": r["symbol"], "change": r["change"], "gap": round(opened / base - 1, 4), "after30": round(close / ten - 1, 4),
                        "total": round(close / base - 1, 4), "picked": r["symbol"] in picked,
                        "after60": round(close / sess[3][2] - 1, 4) if len(sess) >= 5 else None, "cont": r["symbol"] in cont})
        prev["day2"] = {"date": day, "rows": out}

    def premarket(self, now=None):
        """Yesterday's gainers with where they trade this morning: [{symbol, change, price, pm, pm_change, volume, thin}]."""
        now = now or self.now()
        days = self.load().get("days", [])
        if not days: return []
        latest = days[-1]
        if latest["date"] >= clock.day(now): return []                  # the record is from today already: nothing to look ahead to
        rows = latest["rows"]
        bars = self.bars([r["symbol"] for r in rows], clock.midnight(now) + 4 * 3600, "5Min")
        out = []
        for r in rows:
            b = [x for x in bars.get(r["symbol"], []) if isinstance(x.get("c"), (int, float))]
            vol = sum(x.get("v") or 0 for x in b)
            pm = b[-1]["c"] if b else None
            out.append({"symbol": r["symbol"], "change": r["change"], "price": r["price"], "pm": pm,
                        "pm_change": round(pm / r["price"] - 1, 4) if pm and r.get("price") else None, "volume": vol,
                        "thin": not b or vol < THIN_VOLUME or len(b) < THIN_BARS})
        return out

    def continuation(self, now=None):
        """Yesterday's gainers with today's session so far, on 5-minute bars:
        [{symbol, change, price, open, last, vwap, above (share of closes since 10:00 above VWAP), held (share of yesterday's gain still held), volume, bars}]."""
        now = now or self.now()
        days = self.load().get("days", [])
        if not days or days[-1]["date"] >= clock.day(now): return []
        rows, start = days[-1]["rows"], clock.midnight(now) + 9.5 * 3600
        bars = self.bars([r["symbol"] for r in rows], start, "5Min")
        out = []
        for r in rows:
            b = sorted((x for x in bars.get(r["symbol"], []) if all(isinstance(x.get(k), (int, float)) for k in "ohlcv") and "t" in x), key=lambda x: x["t"])
            b = [x for x in b if datetime.fromisoformat(x["t"].replace("Z", "+00:00")).timestamp() >= start]
            if not b or not r.get("price") or r.get("change", 0) <= 0: continue
            pv = vol = 0.0; vw, ten = [], start + 1800
            for x in b:
                pv += (x["h"] + x["l"] + x["c"]) / 3 * x["v"]; vol += x["v"]
                vw.append((datetime.fromisoformat(x["t"].replace("Z", "+00:00")).timestamp(), x["c"], pv / vol if vol else x["c"]))
            late = [(c, v) for t, c, v in vw if t >= ten]
            prev = r["price"] / (1 + r["change"])
            out.append({"symbol": r["symbol"], "change": r["change"], "price": r["price"], "open": b[0]["o"], "last": b[-1]["c"], "vwap": round(vw[-1][2], 4),
                        "above": round(sum(c > v for c, v in late) / len(late), 3) if late else 0.0,
                        "held": round((b[-1]["c"] - prev) / (r["price"] - prev), 3), "volume": vol, "bars": len(b)})
        return out

    def mark_cont(self, day, syms):
        with self.lock:
            d = self.load(); m = d.get("cont", {}); m[day] = list(syms); d["cont"] = dict(sorted(m.items())[-KEEP_DAYS:]); self.save(d)

    def mark_picked(self, day, syms):
        with self.lock:
            d = self.load(); m = d.get("morning", {}); m[day] = list(syms); d["morning"] = dict(sorted(m.items())[-KEEP_DAYS:]); self.save(d)

    def step(self, now=None):
        """Once per weekday after the close."""
        now = now or self.now()
        t = datetime.fromtimestamp(now, timezone.utc)
        if not self.auth or t.weekday() >= 5 or now % 86400 < AFTER: return None
        if self.load().get("last") == t.strftime("%Y-%m-%d"): return None
        try: return self.run(now)
        except Exception as e:
            self.log(f"Missed movers problem: {type(e).__name__} {e}")
            with self.lock: d = self.load(); d["last"] = t.strftime("%Y-%m-%d"); self.save(d)      # one try a day
            return None

    def view(self):
        days = self.load().get("days", [])
        two = [r for x in days if x.get("day2") for r in x["day2"]["rows"]]
        avg = lambda rs, k: round(sum(r[k] for r in rs) / len(rs), 4) if rs else None
        pk, rest = [r for r in two if r["picked"]], [r for r in two if not r["picked"]]
        day2 = {"recent": next((x["day2"] for x in reversed(days) if x.get("day2")), None), "n": len(two),
                "after30": avg(two, "after30"), "up": round(sum(r["after30"] > 0 for r in two) / len(two), 2) if two else None,
                "picked": {"n": len(pk), "after30": avg(pk, "after30")}, "rest": {"n": len(rest), "after30": avg(rest, "after30")}}
        late = [r for r in two if r.get("after60") is not None]
        cn, cr = [r for r in late if r.get("cont")], [r for r in late if not r.get("cont")]
        day2["cont"] = {"n": len(cn), "after60": avg(cn, "after60")}; day2["cont_rest"] = {"n": len(cr), "after60": avg(cr, "after60")}
        return {"day2": day2, "latest": days[-1] if days else None,
                "ten": {"days": len(days), "trend": round(sum(x["trend"] for x in days), 2), "spike": round(sum(x["spike"] for x in days), 2)}}
