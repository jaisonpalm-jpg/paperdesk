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
import fx
import newspicks
import premove
import spike
from desk import momentum_agent, us_market_open, STOCK_FEE

SCREENER = "https://data.alpaca.markets/v1beta1/screener/stocks"
BARS = "https://data.alpaca.markets/v2/stocks/bars"
TOP, MIN_PRICE, STAKE, KEEP_DAYS = 30, 5.0, 2000.0, 10
RISING_MIN = 0.10      # a rising gainer is kept from +10%; a fading one (up on the day, trending down) at any gain
CONT_HOLD = 0.6        # still climbing: holding at least this share of yesterday's gain,
CONT_ABOVE = 0.75      # above today's VWAP for this share of the 5-minute closes since 10:00,
CONT_VOL, CONT_BARS = 200_000, 10   # and real trading: shares since the open, and 5-minute bars with trades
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
        kw = {"volumes": [b[2] for b in bars[:i + 1]], "age": (bars[i][0] - opened) if entry else None, "times": [b[0] for b in bars[:i + 1]],
                                                                                                "candles": [[b[0], bars[j - 1][1] if j else b[1], max(b[1], bars[j - 1][1] if j else b[1]), min(b[1], bars[j - 1][1] if j else b[1]), b[1], b[2]]
                                                                                                            for j, b in list(enumerate(bars[:i + 1]))[-100:]]} if extras else {}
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


def hm(t):
    return fx.eastern(datetime.fromtimestamp(t, timezone.utc)).strftime("%I:%M %p").lstrip("0")


def why_missed(sym, watched, ig, lacked, news, scout_first, scans, pick, yesterday, flag):
    """Plain sentences on which discovery path missed a mover and why. ig: premove.ignition; lacked: what the early test lacked at the start."""
    out = []
    if watched: out.append("Already on the desk, so the team was watching it; whether it traded was the desk's own call.")
    if ig["kind"] == "gap":
        out.append("Most of the gain came before the open (a gap up), so no scanner during the session could catch it; only overnight news or the pre-market could.")
    if not scans: out.append("The Scout didn't scan that day (off, paused, or the AI budget was used up).")
    elif scout_first is None: out.append("Never in the Scout's lists: it sees only the top 25 gainers every 30 minutes, so a stock still building up doesn't show.")
    elif scout_first > ig["t"]: out.append(f"Reached the Scout's list at {hm(scout_first)}, after the run started at {hm(ig['t'])}: the Scout only sees stocks already up a lot.")
    else:
        out.append(f"In the Scout's list from {hm(scout_first)}, before the run" + (f"; the Scout picked it ({pick.get('status', 'new')})." if pick else ", but the Scout didn't pick it."))
    if news is not None:
        n, first = news
        if n == 0: out.append("No news in the 24 hours before the run, so the news pick and the breaking-news check had nothing to catch.")
        elif n == 1: out.append(f"One article before the run (\"{first[:90]}\"); the news pick needs 2 or more.")
        else: out.append(f"{n} articles before the run (first: \"{first[:90]}\"); the news pick runs only once, around 10 am.")
    out.append("Among yesterday's gainers, so the morning check and the live still-climbing check looked at it." if sym in yesterday else
               "Not among yesterday's gainers, so only live discovery's emerging test could find it.")
    if flag:
        out.append(f"Live discovery found it at {hm(flag['t'])} at {flag['price']:.2f}, " + ("before the run started" if flag["t"] <= ig["t"] else "after the run started")
                   + (", and it went on the desk." if flag.get("added") else f" ({flag['note']})." if flag.get("note") else "."))
    elif ig["kind"] == "intraday":
        out.append("Before the run, live discovery's emerging test " + ("would have passed, but no pass caught it (passes are 5 minutes apart, 10:00 to 3:30, and it only looks at the top 50 gainers and most active)." if not lacked else "lacked: " + "; ".join(lacked) + "."))
    return out


def trend(bars15, day):
    """'rising' when the session closed above its open and its VWAP, else 'fading'; None without session bars. bars15: raw 15-minute bars."""
    b = [x for x in premove.parse(bars15) if datetime.fromtimestamp(x["t"], timezone.utc).strftime("%Y-%m-%d") == day and us_market_open(x["t"] + 899)]
    if len(b) < 4: return None
    vol = sum(x["v"] for x in b)
    vwap = sum((x["h"] + x["l"] + x["c"]) / 3 * x["v"] for x in b) / vol if vol else b[-1]["c"]
    return "rising" if b[-1]["c"] > b[0]["o"] and b[-1]["c"] >= vwap else "fading"


def climbing(r):
    """'' when one of yesterday's gainers is still climbing today (see continuation()), else the first thing it lacks."""
    if r["volume"] < CONT_VOL or r["bars"] < CONT_BARS: return "thin trading"
    if r["last"] <= r["open"]: return "below today's open"
    if r["last"] <= r["vwap"] or r["above"] < CONT_ABOVE: return "below VWAP"
    if r["held"] < CONT_HOLD: return "gave back yesterday's gain"
    return ""


def climb_rows(rows, bars, start):
    """Yesterday's gainers with today's session so far, from raw 5-minute bars: [{symbol, change, price, open, last, vwap,
    above (share of closes since 10:00 above VWAP), held (share of yesterday's gain still held), volume, bars}]."""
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


def fingerprint(days):
    """Movers (runs that started during the session) vs the control group, averaged over the kept days:
    each number's average, and how often each passed its part of the early test, plus the whole test."""
    mv = [r["pre"]["m"] for x in days for r in x.get("rows", []) if r.get("pre") and r["pre"]["kind"] == "intraday" and r["pre"].get("m")]
    ct = [m for x in days for m in (x.get("control") or {}).get("ms", [])]
    gaps = sum(1 for x in days for r in x.get("rows", []) if r.get("pre") and r["pre"]["kind"] == "gap")
    E = premove.EARLY
    tests = {"rvol": lambda m: (m["rvol"] or 0) >= E["rvol"], "cmf": lambda m: m["cmf"] >= E["cmf"], "upvol": lambda m: m["upvol"] >= E["upvol"],
             "accel": lambda m: m["accel"] > E["accel"], "all": lambda m: premove.early(m)[0]}
    def side(ms):
        avg = lambda k: round(sum(m[k] for m in ms if m.get(k) is not None) / max(1, sum(1 for m in ms if m.get(k) is not None)), 4) if ms else None
        return {"n": len(ms), **{k: avg(k) for k in ("rvol", "cmf", "upvol", "accel", "run_hour")},
                "pass": {k: round(sum(1 for m in ms if f(m)) / len(ms), 2) if ms else None for k, f in tests.items()}}
    return {"movers": side(mv), "control": side(ct), "gaps": gaps}


class Missed:
    def __init__(self, path, get_json, auth, desks, log=print, now=time.time):
        self.path, self.get_json, self.auth, self.desks, self.log, self.now = Path(path), get_json, auth, desks, log, now
        self.lock = threading.Lock()
        self.spike = spike.make_agent()
        self.disc = None                       # discover.Discovery: what the Scout saw and the early scanner's flags
        self.picks = lambda: []                # the Scout's picks with their status

    def news_before(self, sym, t0, t1):
        """(articles tagged with sym between t0 and t1, the first headline) from Alpaca news, or None if the feed failed."""
        q = {"symbols": sym, "start": newspicks.iso(t0), "end": newspicks.iso(t1), "limit": 50, "sort": "asc"}
        try: items = (self.get_json(f"{newspicks.NEWS}?{urllib.parse.urlencode(q)}", None, self.auth) or {}).get("news") or []
        except Exception: return None
        items = [i for i in items if len(i.get("symbols") or []) <= 6]
        return len(items), (str(items[0].get("headline", "")) if items else "")

    def autopsy(self, day, now, rows, moves, daily, prev):
        """Fill each mover's "pre" (when its run started, the numbers before it, why discovery missed it) and return the control group:
        busy stocks that didn't move ($5+, between -1% and +2% on the day), measured at the movers' typical start time."""
        open_t = clock.midnight(now) + 9.5 * 3600
        close_t = open_t + 6.5 * 3600
        dbars = {s: premove.parse(b) for s, b in daily.items()}
        vol_today = lambda s: (dbars.get(s) or [{"v": 0}])[-1]["v"]
        ctrl = sorted((s for ch, s, _ in moves if -0.01 <= ch <= 0.02), key=lambda s: -vol_today(s))[:8]
        flags = self.disc.flags(day) if self.disc else {}
        syms = sorted({r["symbol"] for r in rows} | set(ctrl) | set(flags))
        raw = self.bars(syms, open_t - 5.5 * 3600, "5Min")
        bars = {s: premove.parse(raw.get(s)) for s in syms}
        adv = {s: premove.avg_volume(dbars.get(s) or [], day) for s in syms}
        prev_close = lambda s: dbars[s][-2]["c"] if len(dbars.get(s) or []) >= 2 else None
        seen, scans = self.disc.scout_seen(day) if self.disc else ({}, 0)
        picks = {p["symbol"]: p for p in (self.picks() or []) if p.get("t", 0) >= clock.midnight(now)}
        yesterday = {r["symbol"] for r in (prev or {}).get("rows", [])}
        starts = []
        for r in rows:
            s = r["symbol"]
            ig = premove.ignition(bars.get(s) or [], open_t, close_t, prev_close(s))
            if not ig: r["pre"] = None; continue
            m = premove.measure(bars[s], ig["t"] - 300, open_t, adv.get(s), prev_close(s))
            ok, lacked = premove.early(m)
            news = self.news_before(s, ig["t"] - 86400, ig["t"])
            r["pre"] = {**ig, "m": m, "news": news, "flag": flags.get(s),
                        "why": why_missed(s, r.get("watched"), ig, lacked, news, seen.get(s), scans, picks.get(s), yesterday, flags.get(s))}
            if ig["kind"] == "intraday": starts.append(ig["t"])
        at = sorted(starts)[len(starts) // 2] if starts else open_t + 5400
        ms = [m for m in (premove.measure(bars.get(s) or [], at, open_t, adv.get(s), prev_close(s)) for s in ctrl) if m]
        if self.disc and flags:
            closes = {}
            for sym, f in flags.items():
                after = [b for b in bars.get(sym) or [] if b["t"] + 300 > f["t"] and b["t"] < close_t]
                if after: closes[sym] = (after[-1]["c"], max(b["h"] for b in after))
            self.disc.score(day, closes)
        return {"n": len(ms), "at": at, "symbols": ctrl, "ms": ms}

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
        daily = self.bars(syms, now - 40 * 86400, "1Day")
        moves = []
        for s, b in daily.items():
            b = [x for x in b if isinstance(x.get("c"), (int, float))]
            if len(b) >= 2 and b[-1].get("t", "").startswith(day) and b[-1]["c"] >= MIN_PRICE and b[-2]["c"] > 0:
                moves.append((b[-1]["c"] / b[-2]["c"] - 1, s, b[-1]["c"]))
        up = [m for m in sorted(moves, reverse=True) if m[0] > 0][:60]
        if not up: return None
        intraday = self.bars([s for _, s, _ in up], now - 8 * 86400, "15Min")
        kind = {s: trend(intraday.get(s), day) for _, s, _ in up}
        top = [m for m in up if (kind[m[1]] in ("rising", None) and m[0] >= RISING_MIN) or kind[m[1]] == "fading"][:TOP]   # no session bars: kept from +10%
        if not top: return None
        watched = {s for d in self.desks.values() for s in d.symbols}
        rows = []
        for change, s, price in top:
            b = sorted((datetime.fromisoformat(x["t"].replace("Z", "+00:00")).timestamp(), float(x["c"]), x.get("v")) for x in intraday.get(s, []) if "t" in x and "c" in x)
            rows.append({"symbol": s, "change": round(change, 4), "price": price, "watched": s in watched, "dir": kind[s],
                         "trend": simulate(momentum_agent, b, day), "spike": simulate(self.spike, b, day, extras=True)})
        prev = next((x for x in reversed(self.load().get("days", [])) if x["date"] < day), None)
        if prev:
            try: self.day_two(prev, day, now)
            except Exception as e: self.log(f"Missed movers problem: day two: {type(e).__name__} {e}")
        rec = {"date": day, "rows": rows, "trend": round(sum(r["trend"]["pnl"] for r in rows), 2), "spike": round(sum(r["spike"]["pnl"] for r in rows), 2)}
        try: rec["control"] = self.autopsy(day, now, rows, moves, daily, prev)
        except Exception as e: self.log(f"Missed movers problem: autopsy: {type(e).__name__} {e}")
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
        return climb_rows(rows, self.bars([r["symbol"] for r in rows], start, "5Min"), start)

    def yesterday(self, now=None):
        """Yesterday's gainers (rising and fading) for today's live checks, or [] when the record is from today."""
        now = now or self.now()
        days = self.load().get("days", [])
        return days[-1]["rows"] if days and days[-1]["date"] < clock.day(now) else []

    def mark_cont(self, day, syms):
        with self.lock:
            d = self.load(); m = d.get("cont", {}); m[day] = sorted(set(m.get(day, [])) | set(syms)); d["cont"] = dict(sorted(m.items())[-KEEP_DAYS:]); self.save(d)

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
        return {"day2": day2, "latest": days[-1] if days else None, "fingerprint": fingerprint(days),
                "early": self.disc.summary() if self.disc else None,
                "ten": {"days": len(days), "trend": round(sum(x["trend"] for x in days), 2), "spike": round(sum(x["spike"] for x in days), 2)}}
