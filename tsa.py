"""The TSA rule: Kalshi's weekly "average TSA airport screenings above X?" markets.

TSA publishes each day's national checkpoint count (public government data) on weekday mornings by about 9 am Eastern.
By midweek, part of the week's answer is already known; the rest is estimated from the same weekday a year earlier (364 days back,
so weekdays line up), scaled by how this year's recent days compare with last year's.

Kalshi averages only the days TSA has published before the market expires. Which days those are is not certain, so the rule
works the chance out twice (the days published by the market's expiration, and the full seven days) and bets only when both agree.
Holidays: a day within a week of Thanksgiving, Christmas, New Year's Day, July 4, Memorial Day or Labor Day is compared with the
same day relative to that holiday last year, not the same weekday, because the holidays move against the weekdays from year to year.

Backtest: TSA's own history (this year and the two before) is replayed week by week: for every past week and every number of days
already published, the estimate is made from only what was known then and compared with what the week turned out to be. That gives
the rule its real typical miss and any lean high or low, which it then uses in place of assumed ones; the fewest published days it
bets with; and whether holiday weeks are fit to bet at all.
Plain code, no AI, paper money only.
"""
import math
import re
import statistics

import guard
from datetime import date, datetime, timedelta, timezone

URL = "https://www.tsa.gov/travel/passenger-volumes"
EVERY, YEAR_EVERY = 2 * 3600, 24 * 3600
DAY_ERR, GROWTH_ERR = 0.045, 0.02      # how far one estimated day, and the growth factor, tend to miss
STAKE, PER_DAY, MAX_OPEN = 25, 4, 4
MIN_EDGE, MIN_PRICE = 0.08, 0.20
BLEND = 0.5
ROW = re.compile(r"<td[^>]*>\s*(\d{1,2})/(\d{1,2})/(\d{4})\s*</td>\s*<td[^>]*>\s*([\d,]+)\s*</td>", re.I)
MONTHS = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}


def parse_html(html):
    """{date: count} from TSA's passenger-volumes table."""
    if isinstance(html, bytes): html = html.decode("utf-8", "replace")
    out = {}
    for m, d, y, n in ROW.findall(html):
        try: out[date(int(y), int(m), int(d))] = int(n.replace(",", ""))
        except ValueError: continue
    return out


def week_end(ticker):
    """The Sunday a KXTSAW-26DEC20 style ticker names, or None."""
    m = re.search(r"-(\d\d)([A-Z]{3})(\d\d)(?:-|$)", str(ticker))
    if not m or m.group(2) not in MONTHS: return None
    try: return date(2000 + int(m.group(1)), MONTHS[m.group(2)], int(m.group(3)))
    except ValueError: return None


def published(day):
    """When TSA's number for this day appears: 9 am Eastern (14:00 UTC) on the next weekday."""
    nxt = day + timedelta(days=1)
    while nxt.weekday() >= 5: nxt += timedelta(days=1)
    return datetime(nxt.year, nxt.month, nxt.day, 14, tzinfo=timezone.utc).timestamp()


def phi(x): return 0.5 * (1 + math.erf(x / math.sqrt(2)))


# --- holidays ---
NEAR = 7    # days either side of a holiday that it is taken to shape


def nth_weekday(y, month, weekday, n):
    """The n-th weekday (0 = Monday) of a month; n = -1 is the last one."""
    if n > 0:
        d = date(y, month, 1); d += timedelta(days=(weekday - d.weekday()) % 7)
        return d + timedelta(days=7 * (n - 1))
    d = date(y + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def holidays(y):
    return {"Thanksgiving": nth_weekday(y, 11, 3, 4), "Christmas": date(y, 12, 25), "New Year": date(y, 1, 1), "July 4": date(y, 7, 4),
            "Memorial Day": nth_weekday(y, 5, 0, -1), "Labor Day": nth_weekday(y, 9, 0, 1)}


def holiday_of(d):
    """(holiday name, that holiday's date) when d is within NEAR days of one, nearest first; else None."""
    best = None
    for y in (d.year - 1, d.year, d.year + 1):
        for name, h in holidays(y).items():
            gap = abs((d - h).days)
            if gap <= NEAR and (best is None or gap < best[0]): best = (gap, name, h)
    return best and (best[1], best[2])


FLOATING = {"Thanksgiving", "Memorial Day", "Labor Day"}   # holidays tied to a weekday, so they drift against the 52-week lookup


def reference(d, method="holiday"):
    """Last year's day to compare d with: the same weekday 52 weeks back, or near a holiday the same day relative to that holiday.
    method: "weekday" never adjusts; "floating" adjusts only near Thanksgiving, Memorial Day and Labor Day; "holiday" near all six."""
    if method in ("holiday", "floating"):
        h = holiday_of(d)
        if h and (method == "holiday" or h[0] in FLOATING):
            name, when = h
            prev = holidays(when.year - 1)[name]
            return prev + (d - when)
    return d - timedelta(days=364)


def forecast(counts, days, method="weekday"):
    """(mean of the daily counts over `days`, its standard deviation, how many were already known) or None without enough history."""
    recent = [d for d in sorted(counts)[-21:] if reference(d, method) in counts][-14:]
    if len(recent) < 7: return None
    growth = statistics.median(counts[d] / counts[reference(d, method)] for d in recent)
    vals, var, n_known = [], 0.0, 0
    for d in days:
        if d in counts: vals.append(counts[d]); n_known += 1; continue
        base = counts.get(reference(d, method))
        if base is None: return None
        est = base * growth
        vals.append(est); var += (est * DAY_ERR) ** 2
    if not vals: return None
    mean = sum(vals) / len(vals)
    unknown = sum(v for d, v in zip(days, vals) if d not in counts)
    var += (unknown * GROWTH_ERR) ** 2                     # one shared growth error moves every estimated day together
    return mean, math.sqrt(var) / len(vals), n_known


def chance_above(counts, strike, end, expires, cal=None):
    """Chance of YES in both readings of which days count, or None. Returns (low, high, known days of the full week).
    cal, from the backtest, corrects the estimate for its measured lean and widens it to its measured typical miss."""
    week = [end - timedelta(days=6 - i) for i in range(7)]
    by_exp = [d for d in week if expires is None or published(d) <= expires] or week
    method = (cal or {}).get("method", "weekday")
    full = forecast(counts, week, method)
    if not full: return None
    known = full[2]
    row = ((cal or {}).get("by_known") or {}).get(str(known))
    out = []
    for days in (by_exp, week):
        f = forecast(counts, days, method)
        if not f: return None
        mean, sd, _ = f
        if row and row["n"] >= MIN_WEEKS and sum(1 for d in days if d not in counts):
            mean, sd = mean / (1 + row["bias"]), max(sd, mean * row["rms"])
        out.append(1.0 if sd <= 0 and mean > strike else 0.0 if sd <= 0 else 1 - phi((strike - mean) / sd))
    return min(out), max(out), known


# --- the backtest ---
MIN_WEEKS = 8        # past weeks a figure needs before the rule leans on it
GOOD_MISS = 0.02     # a typical miss on the week's average at or under this is good enough to bet with


def stats(errs):
    if not errs: return {"n": 0, "bias": 0.0, "rms": 0.0}
    n = len(errs)
    return {"n": n, "bias": round(sum(errs) / n, 4), "rms": round(math.sqrt(sum(e * e for e in errs) / n), 4)}


def backtest(counts, method):
    """For every past week with full data, and 1 to 6 days already published, how far the estimate of the week's average missed.
    Returns {known: {n, bias, rms, normal: {...}, holiday: {...}}} with misses as fractions (0.02 = 2% high)."""
    days = sorted(counts)
    if not days: return {}
    ends = [d for d in days if d.weekday() == 6 and all(d - timedelta(days=i) in counts for i in range(7))]
    out = {}
    for k in range(1, 7):
        allv, norm, hol = [], [], []
        for e in ends:
            week = [e - timedelta(days=6 - i) for i in range(7)]
            seen = {d: v for d, v in counts.items() if d < week[k]}
            f = forecast(seen, week, method)
            if not f: continue
            actual = sum(counts[d] for d in week) / 7
            err = f[0] / actual - 1
            allv.append(err); (hol if any(holiday_of(d) for d in week) else norm).append(err)
        out[str(k)] = {**stats(allv), "normal": stats(norm), "holiday": stats(hol)}
    return out


def calibrate(counts):
    """Run both methods, keep the better one, and turn its record into the rule's settings."""
    runs = {m: backtest(counts, m) for m in ("weekday", "floating", "holiday")}
    def score(m):
        rows = [r for r in runs[m].values() if r["holiday"]["n"]]
        return sum(r["holiday"]["rms"] for r in rows) / len(rows) if rows else 9
    method = min(("weekday", "floating", "holiday"), key=score)     # ties go to the simplest
    rows = runs[method]
    ok = [int(k) for k, r in rows.items() if int(k) >= 2 and r["normal"]["n"] >= MIN_WEEKS and r["normal"]["rms"] <= GOOD_MISS]
    min_known = max(3, min(ok)) if ok else None
    hol_ok = {}
    for k, r in rows.items():
        h, nrm = r["holiday"], r["normal"]
        hol_ok[k] = h["n"] >= 4 and h["rms"] <= GOOD_MISS and h["rms"] <= 2 * max(nrm["rms"], 0.001)
    return {"method": method, "by_known": {k: {"n": r["normal"]["n"], "bias": r["normal"]["bias"], "rms": r["normal"]["rms"]} for k, r in rows.items()},
            "holiday_rows": {k: r["holiday"] for k, r in rows.items()}, "holiday_ok": hol_ok, "min_known": min_known,
            "compare": {m: {k: r["rms"] for k, r in runs[m].items()} for m in runs}, "weeks": max((r["n"] for r in rows.values()), default=0)}


def is_holiday_week(end):
    return any(holiday_of(end - timedelta(days=i)) for i in range(7))


def decide(m, counts, fee, params=None, cal=None, why=None, info=None):
    """(side, fair, edge, note) when both readings beat the price by MIN_EDGE after the fee, else None.
    With a backtest (cal): no bet before its fewest reliable published days, none at all if no number of days was reliable,
    and none in a holiday week unless holiday weeks tested as reliable. Without one: at least 3 days, and no holiday weeks."""
    p = params or {}
    end, strike = week_end(m["id"]), m.get("strike")
    note = (lambda **k: why.update(k)) if why is not None else (lambda **k: None)
    if not end or not strike: note(reason="unreadable"); return None
    strike = strike * 1e6 if strike < 100 else strike     # Kalshi may quote the threshold in millions
    c = chance_above(counts, strike, end, m.get("expires"), cal)
    if not c: note(reason="data", end=end.isoformat()); return None
    lo, hi, known = c
    need = (cal.get("min_known") if cal else 3)
    nxt = next((published(d) for d in (end - timedelta(days=6 - i) for i in range(7)) if d not in counts), None)
    note(end=end.isoformat(), known=known, need=need, next=nxt, holiday=is_holiday_week(end))
    if cal:
        if cal.get("min_known") is None: note(reason="unreliable"); return None
        if known < cal["min_known"]: note(reason="days"); return None
        if is_holiday_week(end) and not cal.get("holiday_ok", {}).get(str(known)): note(reason="holiday"); return None
    elif known < 3: note(reason="days"); return None
    elif is_holiday_week(end): note(reason="holiday"); return None
    b = p.get("blend", BLEND)                              # lean toward the market's price, as the temperature rule does
    raw_lo, raw_hi = lo, hi
    lo, hi = (1 - b) * lo + b * m["yes"], (1 - b) * hi + b * m["yes"]
    edge_need = p.get("min_edge", MIN_EDGE)
    rng = {"min_price": p.get("min_price", MIN_PRICE), "max_price": p.get("max_price", guard.MAX_PRICE)}
    yes_cost, no_cost = m["ask"] / (1 - fee), (1 - m["bid"]) / (1 - fee)
    if info is not None: info.update(p_model=round(raw_lo, 4), p_model_hi=round(raw_hi, 4), p_adj=round(lo, 4), p_market=round(m["yes"], 4))
    if lo - yes_cost >= edge_need and guard.price_ok(m["ask"], rng): return "YES", lo, lo - yes_cost, known
    if (1 - hi) - no_cost >= edge_need and guard.price_ok(1 - m["bid"], rng): return "NO", 1 - hi, (1 - hi) - no_cost, known
    note(reason="edge", edge=max(lo - yes_cost, (1 - hi) - no_cost), need_edge=edge_need)
    return None


class TsaData:
    """TSA's published daily counts, this year and last, kept in memory and refreshed every two hours."""
    def __init__(self, get_raw, now, log=print):
        self.get_raw, self.now, self.log = get_raw, now, log
        self.counts, self.at, self.prior_at, self.error, self.try_at = {}, 0.0, 0.0, "", 0.0
        self.cal, self.cal_at = None, 0.0     # the backtest's settings, worked out again at most daily

    def refresh(self, now=None):
        now = now or self.now()
        if now - self.try_at < 600 or (self.counts and now - self.at < EVERY): return False
        self.try_at = now
        try:
            got = parse_html(self.get_raw(URL))
            if len(got) < 20: raise ValueError("no daily numbers found on the page")
            if now - self.prior_at > YEAR_EVERY:
                year = datetime.fromtimestamp(now, timezone.utc).year
                for y in (year - 1, year - 2):
                    try: got = {**parse_html(self.get_raw(f"{URL}/{y}")), **got}
                    except Exception as e: self.log(f"TSA problem: {y} page: {type(e).__name__} {e}")
                self.prior_at = now
            else:
                got = {**{d: v for d, v in self.counts.items()}, **got}
            self.counts, self.at, self.error = got, now, ""
            if now - self.cal_at > YEAR_EVERY:
                try:
                    self.cal, self.cal_at = calibrate(got), now
                    c = self.cal
                    self.log("TSA backtest: " + f"{c['weeks']} weeks, method {c['method']}, bets from {c['min_known']} days known; " + "; ".join(
                        f"{k} known: miss {r['rms'] * 100:.1f}% lean {r['bias'] * 100:+.1f}% (holiday {c['holiday_rows'][k]['rms'] * 100:.1f}% over {c['holiday_rows'][k]['n']}, {'ok' if c['holiday_ok'][k] else 'skip'})"
                        for k, r in sorted(c["by_known"].items())) + "; methods at 3 known: " + ", ".join(f"{m} {v.get('3', 0) * 100:.2f}%" for m, v in c["compare"].items()))
                except Exception as e: self.log(f"TSA problem: backtest: {type(e).__name__} {e}")
            return True
        except Exception as e:
            self.error = f"{type(e).__name__} {e}"
            return False

    def latest(self):
        if not self.counts: return None
        d = max(self.counts); return {"date": d.isoformat(), "count": self.counts[d]}
