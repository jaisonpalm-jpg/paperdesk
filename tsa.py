"""The TSA rule: Kalshi's weekly "average TSA airport screenings above X?" markets.

TSA publishes each day's national checkpoint count (public government data) on weekday mornings by about 9 am Eastern.
By midweek, part of the week's answer is already known; the rest is estimated from the same weekday a year earlier (364 days back,
so weekdays line up), scaled by how this year's recent days compare with last year's.

Kalshi averages only the days TSA has published before the market expires. Which days those are is not certain, so the rule
works the chance out twice (the days published by the market's expiration, and the full seven days) and bets only when both agree.
Plain code, no AI, paper money only.
"""
import math
import re
import statistics
from datetime import date, datetime, timedelta, timezone

URL = "https://www.tsa.gov/travel/passenger-volumes"
EVERY, YEAR_EVERY = 2 * 3600, 24 * 3600
DAY_ERR, GROWTH_ERR = 0.045, 0.02      # how far one estimated day, and the growth factor, tend to miss
STAKE, PER_DAY, MAX_OPEN = 25, 4, 4
MIN_EDGE, MIN_PRICE = 0.08, 0.10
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


def forecast(counts, days):
    """(mean of the daily counts over `days`, its standard deviation, how many were already known) or None without enough history."""
    recent = [d for d in sorted(counts)[-21:] if d - timedelta(days=364) in counts][-14:]
    if len(recent) < 7: return None
    growth = statistics.median(counts[d] / counts[d - timedelta(days=364)] for d in recent)
    vals, var, n_known = [], 0.0, 0
    for d in days:
        if d in counts: vals.append(counts[d]); n_known += 1; continue
        base = counts.get(d - timedelta(days=364))
        if base is None: return None
        est = base * growth
        vals.append(est); var += (est * DAY_ERR) ** 2
    if not vals: return None
    mean = sum(vals) / len(vals)
    unknown = sum(v for d, v in zip(days, vals) if d not in counts)
    var += (unknown * GROWTH_ERR) ** 2                     # one shared growth error moves every estimated day together
    return mean, math.sqrt(var) / len(vals), n_known


def chance_above(counts, strike, end, expires):
    """Chance of YES in both readings of which days count, or None. Returns (low, high, known days of the full week)."""
    week = [end - timedelta(days=6 - i) for i in range(7)]
    by_exp = [d for d in week if expires is None or published(d) <= expires] or week
    out = []
    for days in (by_exp, week):
        f = forecast(counts, days)
        if not f: return None
        mean, sd, known = f
        out.append(1.0 if sd <= 0 and mean > strike else 0.0 if sd <= 0 else 1 - phi((strike - mean) / sd))
    return min(out), max(out), forecast(counts, week)[2]


def decide(m, counts, fee, params=None):
    """(side, fair, edge, note) when both readings beat the price by MIN_EDGE after the fee, else None."""
    p = params or {}
    end, strike = week_end(m["id"]), m.get("strike")
    if not end or not strike: return None
    strike = strike * 1e6 if strike < 100 else strike     # Kalshi may quote the threshold in millions
    c = chance_above(counts, strike, end, m.get("expires"))
    if not c: return None
    lo, hi, known = c
    if known < 2: return None                              # too early in the week for an edge
    b = p.get("blend", BLEND)                              # lean toward the market's price, as the temperature rule does
    lo, hi = (1 - b) * lo + b * m["yes"], (1 - b) * hi + b * m["yes"]
    edge_need, floor = p.get("min_edge", MIN_EDGE), p.get("min_price", MIN_PRICE)
    yes_cost, no_cost = m["ask"] / (1 - fee), (1 - m["bid"]) / (1 - fee)
    if lo - yes_cost >= edge_need and m["ask"] >= floor: return "YES", lo, lo - yes_cost, known
    if (1 - hi) - no_cost >= edge_need and 1 - m["bid"] >= floor: return "NO", 1 - hi, (1 - hi) - no_cost, known
    return None


class TsaData:
    """TSA's published daily counts, this year and last, kept in memory and refreshed every two hours."""
    def __init__(self, get_raw, now, log=print):
        self.get_raw, self.now, self.log = get_raw, now, log
        self.counts, self.at, self.prior_at, self.error, self.try_at = {}, 0.0, 0.0, "", 0.0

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
            return True
        except Exception as e:
            self.error = f"{type(e).__name__} {e}"
            return False

    def latest(self):
        if not self.counts: return None
        d = max(self.counts); return {"date": d.isoformat(), "count": self.counts[d]}
