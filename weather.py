"""Daily high temperatures, for Kalshi's "highest temperature in <city>" markets. Public National Weather Service data, no key.
Each market settles on one named station's maximum for the day, a whole number of degrees Fahrenheit (New York: Central Park; Chicago: Midway)."""
import math
import time
from datetime import datetime, timedelta, timezone

# key -> Kalshi series, the station it settles on, where to ask for the forecast, and the plain-time offset from UTC (hours) and whether the city uses daylight time
CITIES = {
    "NYC": {"name": "NYC", "series": "KXHIGHNY", "station": "KNYC", "lat": 40.7812, "lon": -73.9665, "off": -5, "dst": True},
    "CHI": {"name": "Chicago", "series": "KXHIGHCHI", "station": "KMDW", "lat": 41.7868, "lon": -87.7522, "off": -6, "dst": True},
    "MIA": {"name": "Miami", "series": "KXHIGHMIA", "station": "KMIA", "lat": 25.7959, "lon": -80.2870, "off": -5, "dst": True},
    "PHL": {"name": "Philadelphia", "series": "KXHIGHPHIL", "station": "KPHL", "lat": 39.8744, "lon": -75.2424, "off": -5, "dst": True},
    "DEN": {"name": "Denver", "series": "KXHIGHDEN", "station": "KDEN", "lat": 39.8561, "lon": -104.6737, "off": -7, "dst": True},
    "LAX": {"name": "Los Angeles", "series": "KXHIGHLAX", "station": "KLAX", "lat": 33.9425, "lon": -118.4081, "off": -8, "dst": True},
    "AUS": {"name": "Austin", "series": "KXHIGHAUS", "station": "KAUS", "lat": 30.1944, "lon": -97.6700, "off": -6, "dst": True},
    "PHX": {"name": "Phoenix", "series": "KXHIGHTPHX", "station": "KPHX", "lat": 33.4343, "lon": -112.0116, "off": -7, "dst": False},
}
UA = "paperdesk paper-trading (personal project)"
FORECAST_EVERY, OBS_EVERY, GRID_EVERY = 600, 300, 86400


def is_dst(utc):
    """US daylight time: from the second Sunday of March (7:00 UTC) to the first Sunday of November (6:00 UTC)."""
    y = datetime.fromtimestamp(utc, timezone.utc).year
    mar = datetime(y, 3, 1, 7, tzinfo=timezone.utc); mar += timedelta(days=(6 - mar.weekday()) % 7 + 7)
    nov = datetime(y, 11, 1, 6, tzinfo=timezone.utc); nov += timedelta(days=(6 - nov.weekday()) % 7)
    return mar.timestamp() <= utc < nov.timestamp()


def local(utc, off=-5, dst=True):
    """Wall-clock time in a US zone (default New York) as a plain datetime."""
    return datetime.fromtimestamp(utc + (off + 1 if dst and is_dst(utc) else off) * 3600, timezone.utc).replace(tzinfo=None)


def cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def sigma_for(hour, have_forecast=True):
    """How far the day's final high can still be from the best guess, by local hour."""
    if not have_forecast: return 0.6
    return 3.0 if hour < 9 else 2.4 if hour < 12 else 1.6 if hour < 15 else 1.1 if hour < 17 else 0.7


def distribution(mu, sigma, floor=None):
    """P(final reported high = k) for whole degrees k. mu is the best guess for the rest of the day; floor is the highest whole degree
    already recorded, which the final high cannot go below (any chance of ending lower becomes a chance of ending exactly there)."""
    lo, hi = int(math.floor(mu - 5 * sigma)) - 1, int(math.ceil(mu + 5 * sigma)) + 1
    if floor is not None: lo, hi = min(lo, floor), max(hi, floor)
    p = {k: cdf((k + .5 - mu) / sigma) - cdf((k - .5 - mu) / sigma) for k in range(lo, hi + 1)}
    if floor is not None:
        p[floor] += sum(v for k, v in p.items() if k < floor)
        p = {k: v for k, v in p.items() if k >= floor}
    tot = sum(p.values())
    return {k: v / tot for k, v in p.items()} if tot > 1e-9 else None


def bucket_prob(dist, lo, hi):
    return sum(v for k, v in dist.items() if (lo is None or k >= lo) and (hi is None or k <= hi))


def f_of(c):
    return c * 9 / 5 + 32


class CityTemp:
    def __init__(self, get_json, now=time.time, city="NYC"):
        self.get_json, self.now, self.city = get_json, now, CITIES[city]
        self.point = f"https://api.weather.gov/points/{self.city['lat']},{self.city['lon']}"
        self.obs_url = f"https://api.weather.gov/stations/{self.city['station']}/observations?limit=40"
        self.hourly_url, self.grid_at, self.fc, self.fc_at, self.ob, self.ob_at = None, 0.0, [], 0.0, [], 0.0
        self.error = ""

    def get(self, url):
        return self.get_json(url, None, {"User-Agent": UA, "Accept": "application/geo+json"})

    def forecast(self, now):
        if self.fc and now - self.fc_at < FORECAST_EVERY: return self.fc
        if not self.hourly_url or now - self.grid_at > GRID_EVERY:
            self.hourly_url = (self.get(self.point).get("properties") or {}).get("forecastHourly"); self.grid_at = now
        if not self.hourly_url or not str(self.hourly_url).startswith("https://api.weather.gov/"): raise ValueError("no hourly forecast address")
        out = []
        for p in (self.get(self.hourly_url).get("properties") or {}).get("periods") or []:
            try:
                t = datetime.fromisoformat(str(p["startTime"])).timestamp(); v = float(p["temperature"])
            except (KeyError, TypeError, ValueError):
                continue
            out.append((t, v if str(p.get("temperatureUnit", "F")).upper() == "F" else f_of(v)))
        self.fc, self.fc_at = sorted(out), now
        return self.fc

    def observed(self, now):
        if self.ob and now - self.ob_at < OBS_EVERY: return self.ob
        out = []
        for f in self.get(self.obs_url).get("features") or []:
            p = f.get("properties") or {}
            v = (p.get("temperature") or {}).get("value")
            try:
                out.append((datetime.fromisoformat(str(p["timestamp"]).replace("Z", "+00:00")).timestamp(), f_of(float(v))))
            except (KeyError, TypeError, ValueError):
                continue
        self.ob, self.ob_at = sorted(out), now
        return self.ob

    def expected(self, now=None, sigma_scale=1.0):
        """{date, mu, sigma, seen, dist} for today's final high, or None when the data cannot be had."""
        now = now or self.now()
        try:
            fc, ob = self.forecast(now), self.observed(now)
            self.error = ""
        except Exception as e:
            self.error = f"{type(e).__name__} {e}"
            return None
        c = self.city
        lt = local(now, c["off"], c["dst"]); today = lt.date()
        seen = max((v for t, v in ob if local(t, c["off"], c["dst"]).date() == today), default=None)
        rest = [v for t, v in fc if local(t, c["off"], c["dst"]).date() == today and t >= now - 3600]
        if not rest and seen is None: return None
        mu = max(rest) if rest else seen
        sigma = sigma_for(lt.hour, bool(rest)) * sigma_scale
        d = distribution(mu, sigma, round(seen) if seen is not None else None)
        return {"date": today.isoformat(), "mu": mu, "sigma": sigma, "seen": seen, "dist": d} if d else None


class NYTemp(CityTemp):
    def __init__(self, get_json, now=time.time):
        super().__init__(get_json, now, "NYC")


MIN_PRICE = 0.10
STAKE, MIN_EDGE, MAX_GAP, PER_DAY, MAX_OPEN = 25.0, 0.08, 0.35, 12, 10


def decide(m, exp, fee, p=None):
    """(side, fair chance of yes, edge) for one temperature market, or None. exp comes from NYTemp.expected()."""
    if not exp or not m.get("range"): return None
    lo, hi, day = m["range"]
    if day != exp["date"]: return None                       # only today's high: tomorrow's forecast is too loose to trade
    fair = bucket_prob(exp["dist"], lo, hi)
    p = p or {}
    if abs(fair - m["yes"]) > p.get("max_gap", MAX_GAP): return None           # this far apart is more likely a mistake than a bargain
    ey, en = fair - m["ask"] / (1 - fee), (1 - fair) - (1 - m["bid"]) / (1 - fee)
    side, edge = ("YES", ey) if ey >= en else ("NO", en)
    if (m["ask"] if side == "YES" else 1 - m["bid"]) < p.get("min_price", MIN_PRICE): return None      # cheap long shots lose more often than their price says
    return (side, fair, edge) if edge >= p.get("min_edge", MIN_EDGE) else None
