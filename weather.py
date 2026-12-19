"""Daily high temperatures, for Kalshi's "highest temperature in <city>" markets. Public National Weather Service data, no key.
Each market settles on one named station's maximum for the day, a whole number of degrees Fahrenheit (New York: Central Park; Chicago: Midway)."""
import math
import time
import urllib.parse

import guard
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
# Forecast-model ensemble from Open-Meteo (free, no key, CC BY 4.0, non-commercial use): about 80 runs of the American and European models.
# It is fetched by a background loop (refresh_ens) so a slow reply can never hold up the betting loop.
ENS_URL, ENS_MODELS = "https://ensemble-api.open-meteo.com/v1/ensemble", "gfs_seamless,ecmwf_ifs025"
ENS_EVERY, ENS_RETRY, ENS_MAX_AGE = 1800, 600, 4 * 3600
ENS_MIN, ENS_BIAS, ENS_MAX_OFF, ENS_KERNEL_MIN, ENS_WEIGHT = 20, 0.7, 8.0, 0.8, 0.5
# Visual Crossing's free no-key weather API: today's forecast high for the city, a third, independent source. No key or account;
# use is counted per server address and the allowance is not published, so it is asked once an hour per city and backs off when refused.
# Its terms ask for "Weather data provided by Visual Crossing" next to the weather it informs (shown under the temperature rule).
CARRY, RUN_CAP = 0.5, 6.0   # share of today's running warm/cold gap carried into the expected high; the largest gap believed (°F)
VC_URL = "https://weather.visualcrossing.com/VisualCrossingWebServices/rest/services/timeline/{lat},{lon}/today"
VC_EVERY, VC_RETRY, VC_BACKOFF_MAX, VC_MAX_AGE, VC_BIAS, VC_WEIGHT = 3600, 900, 6 * 3600, 3 * 3600, 0.5, 1 / 3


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


def parse_ensemble(js):
    """(unix hours, list of runs) from an Open-Meteo ensemble reply. Every hourly column named temperature_2m... is one run."""
    if isinstance(js, list): js = js[0] if js else {}
    h = (js or {}).get("hourly") or {}
    times = h.get("time") or []
    runs = []
    for k, v in h.items():
        if str(k).startswith("temperature_2m") and isinstance(v, list) and len(v) == len(times):
            row = [float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None for x in v]
            if sum(x is not None for x in row) * 2 >= len(row) and row: runs.append(row)
    return times, runs


def mixture(centres, sigma, floor=None):
    """Average of one bell curve per forecast run, so the spread between runs shows up as the spread of the answer."""
    acc = {}
    for c in centres:
        for k, v in (distribution(c, sigma, floor) or {}).items(): acc[k] = acc.get(k, 0.0) + v
    tot = sum(acc.values())
    return {k: v / tot for k, v in acc.items()} if tot > 1e-9 else None


def blend(a, b, w):
    """(1-w) of distribution a plus w of distribution b."""
    return {k: (1 - w) * a.get(k, 0.0) + w * b.get(k, 0.0) for k in set(a) | set(b)}


def bucket_prob(dist, lo, hi):
    return sum(v for k, v in dist.items() if (lo is None or k >= lo) and (hi is None or k <= hi))


def f_of(c):
    return c * 9 / 5 + 32


class CityTemp:
    def __init__(self, get_json, now=time.time, city="NYC"):
        self.get_json, self.now, self.city, self.key = get_json, now, CITIES[city], city
        self.card = None   # a wxcard.Card, set by Predict: each source's record in this city
        self.point = f"https://api.weather.gov/points/{self.city['lat']},{self.city['lon']}"
        self.obs_url = f"https://api.weather.gov/stations/{self.city['station']}/observations?limit=40"
        self.hourly_url, self.grid_at, self.fc, self.fc_at, self.ob, self.ob_at = None, 0.0, [], 0.0, [], 0.0
        self.error = ""
        self.ens, self.ens_at, self.ens_try, self.ens_error = None, 0.0, 0.0, ""
        self.vc, self.vc_at, self.vc_try, self.vc_wait, self.vc_error = None, 0.0, 0.0, VC_RETRY, ""

    def refresh_vc(self, now=None):
        """Fetch Visual Crossing's forecast high for today if due. Never raises. True when a new one arrived.
        A refusal keeps the server's own reason (its first words) so the card says why; a 400 is retried once with the plainest request
        the free no-key service documents (location only, no date or field list)."""
        now = now or self.now()
        if (self.vc and now - self.vc_at < VC_EVERY) or now - self.vc_try < self.vc_wait: return False
        self.vc_try, c = now, self.city
        base = VC_URL.format(lat=c["lat"], lon=c["lon"])
        tries = [base + "?" + urllib.parse.urlencode({"unitGroup": "us", "include": "days", "elements": "datetime,tempmax", "contentType": "json"}),
                 base.rsplit("/today", 1)[0] + "?" + urllib.parse.urlencode({"unitGroup": "us", "contentType": "json"})]
        for i, url in enumerate(tries):
            try:
                day = (self.get_json(url, None, {"User-Agent": UA, "Accept-Encoding": "gzip"}).get("days") or [{}])[0]
                high = float(day["tempmax"]); date = str(day["datetime"])[:10]
                if not -60 < high < 140: raise ValueError(f"odd high {high}")
                self.vc, self.vc_at, self.vc_wait, self.vc_error = (date, high), now, VC_RETRY, ""
                return True
            except Exception as e:
                self.vc_error = f"{type(e).__name__} {e}"
                code = getattr(e, "code", None)
                if code == 400 and hasattr(e, "read"):
                    try: self.vc_error += ": " + " ".join(e.read(300).decode("utf-8", "replace").split())[:160]
                    except Exception: pass
                if code == 429: self.vc_wait = min(VC_BACKOFF_MAX, self.vc_wait * 2)   # refused: ask less often
                if code != 400 or i == len(tries) - 1: return False
        return False

    def refresh_ens(self, now=None):
        """Fetch the forecast-model ensemble if it is due. Never raises. True when new runs arrived."""
        now = now or self.now()
        if (self.ens and now - self.ens_at < ENS_EVERY) or now - self.ens_try < ENS_RETRY: return False
        self.ens_try, c = now, self.city
        q = urllib.parse.urlencode({"latitude": c["lat"], "longitude": c["lon"], "hourly": "temperature_2m", "models": ENS_MODELS,
                                    "temperature_unit": "fahrenheit", "timeformat": "unixtime", "forecast_days": 2})
        try:
            times, runs = parse_ensemble(self.get_json(f"{ENS_URL}?{q}", None, {"User-Agent": UA}))
            if len(runs) < ENS_MIN: raise ValueError(f"only {len(runs)} runs came back")
            self.ens, self.ens_at, self.ens_error = (times, runs), now, ""
            return True
        except Exception as e:
            self.ens_error = f"{type(e).__name__} {e}"
            return False

    def ens_highs(self, now):
        """Each run's highest forecast temperature for the rest of today (local), or []."""
        if not self.ens or now - self.ens_at > ENS_MAX_AGE: return []
        times, runs = self.ens
        c = self.city; today = local(now, c["off"], c["dst"]).date()
        idx = [i for i, t in enumerate(times) if isinstance(t, (int, float)) and t >= now - 3600 and local(t, c["off"], c["dst"]).date() == today]
        return [max(v) for v in ([row[i] for i in idx if row[i] is not None] for row in runs) if v]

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

    def running(self, fc, ob, now):
        """How far the latest station reading (last 90 minutes) is from what the hourly forecast said for that time, in °F, or None."""
        recent = [(t, v) for t, v in ob if now - t <= 5400]
        if not recent or not fc: return None
        t, v = recent[-1]
        near = min(fc, key=lambda x: abs(x[0] + 1800 - t))             # the forecast hour that contains the reading
        if abs(near[0] + 1800 - t) > 2700: return None
        return max(-RUN_CAP, min(RUN_CAP, v - near[1]))

    def expected(self, now=None, sigma_scale=1.0, ens_weight=ENS_WEIGHT, carry=CARRY):
        """{date, mu, sigma, seen, dist, ens} for today's final high, or None when the data cannot be had.
        With the ensemble loaded, dist blends the National Weather Service curve with one made from the forecast-model runs, whose centre is
        nudged most of the way toward the Weather Service number (it is corrected for the station; raw model grids are not)."""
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
        gap = self.running(fc, ob, now) if rest else None
        lift = carry * gap if gap is not None else 0.0          # running warmer than forecast now usually means a warmer afternoon too
        mu = max(rest) + lift if rest else seen
        sigma = sigma_for(lt.hour, bool(rest)) * sigma_scale
        floor = round(seen) if seen is not None else None
        date, card = today.isoformat(), getattr(self, "card", None)
        for day in {local(t, c["off"], c["dst"]).date() for t, _ in ob}:            # what each station recorded, for the scorecard
            hi = max(v for t, v in ob if local(t, c["off"], c["dst"]).date() == day)
            if card: card.observe(self.key, day.isoformat(), hi)
        st = (lambda s: card.ready(self.key, s, date)) if card else (lambda s: None)
        widen = lambda s: max(sigma, 1.25 * s["mae"] * sigma / sigma_for(9)) if s else sigma     # a source that misses more gets a wider curve
        comps, raw = [], {}                                     # (source, distribution, base weight, record)
        nst = st("nws") if rest else None
        d = distribution(mu - (nst["bias"] if nst else 0.0), widen(nst), floor)
        if not d: return None
        comps.append(("nws", d, 1.0, nst))
        if rest: raw["nws"] = mu - lift                         # the scorecard measures each source as published
        ens = None
        highs = self.ens_highs(now) if ens_weight > 0 and rest else []
        if len(highs) >= ENS_MIN:
            mean = sum(highs) / len(highs)
            if abs(mean - (mu - lift)) <= ENS_MAX_OFF:                      # a bigger gap means the model grid or units are off: ignore it
                raw["ens"] = mean
                est = st("ens")
                shift = -est["bias"] if est else ENS_BIAS * (mu - lift - mean)   # its own measured lean once known; until then nudged toward the station-corrected Weather Service
                e = mixture([h + shift + lift for h in highs], max(ENS_KERNEL_MIN, 0.5 * widen(est)), floor)
                if e:
                    comps.append(("ens", e, ens_weight / max(1e-6, 1 - ens_weight) if ens_weight < 1 else 99.0, est))
                    hs = sorted(highs)
                    ens = {"n": len(hs), "lo": hs[int(0.1 * (len(hs) - 1))] + shift, "hi": hs[int(0.9 * (len(hs) - 1))] + shift, "mean": mean + shift}
        vc = None
        if rest and self.vc and now - self.vc_at <= VC_MAX_AGE and self.vc[0] == date and abs(self.vc[1] - (mu - lift)) <= ENS_MAX_OFF:
            raw["vc"] = self.vc[1]
            vst = st("vc")
            centre = (self.vc[1] - vst["bias"] if vst else self.vc[1] + VC_BIAS * (mu - lift - self.vc[1])) + lift
            v = distribution(centre, widen(vst), floor)
            if v:
                comps.append(("vc", v, VC_WEIGHT / (1 - VC_WEIGHT) * sum(x[2] for x in comps), vst))     # a third of the whole, as before any record
                vc = {"high": self.vc[1], "centre": centre}
        spread = max(raw.values()) - min(raw.values()) if len(raw) >= 2 else 0.0      # as each source published it, before any lean is corrected
        if seen is not None and raw and seen >= max(raw.values()) - 0.5: spread = 0.0   # the record already tops every source: they only differ about hours that no longer matter (a rest-of-day forecast is far below the high so far)
        if card and raw: card.forecast(self.key, date, raw, lt.hour)
        scored = [x for x in comps if x[3]]
        if len(scored) == len(comps) and len(comps) > 1:         # every source has a record here: weight by accuracy, drop the clearly worse
            best = min(x[3]["mae"] for x in comps)
            comps = [x for x in comps if x[3]["mae"] <= 1.5 * max(best, 0.5)]
            weights = [1 / max(x[3]["mae"], 0.5) ** 2 for x in comps]
        else:
            weights = [x[2] for x in comps]
        tot = sum(weights)
        d = {}
        for (_, dist, _, _), w in zip(comps, weights):
            for k, val in dist.items(): d[k] = d.get(k, 0.0) + val * w / tot
        parts = [x[1] for x in comps] if len(comps) > 1 else None
        used = {x[0]: round(w / tot, 2) for x, w in zip(comps, weights)}
        return {"date": date, "mu": mu, "high": mu if seen is None else max(mu, seen), "spread": round(spread, 1), "raw": {k: round(v, 1) for k, v in raw.items()}, "sigma": sigma, "seen": seen, "dist": d, "ens": ens, "parts": parts, "vc": vc, "used": used,
                "running": round(gap, 1) if gap is not None else None}


def high_words(e):
    """'forecast high 52°F' while the day's high is still to come; 'high so far 70°F (rest of today forecast to reach 52°F)' once the record is above what is left of the forecast."""
    if e.get("seen") is not None and e["seen"] > e["mu"] + 0.5:
        return f"high so far {e['seen']:.0f}°F (the rest of today is forecast to reach only {e['mu']:.0f}°F)"
    return f"forecast high {e['mu']:.0f}°F" + (f", {e['seen']:.0f}°F so far" if e.get("seen") is not None else "")


class NYTemp(CityTemp):
    def __init__(self, get_json, now=time.time):
        super().__init__(get_json, now, "NYC")


MIN_PRICE = 0.20
STAKE, MIN_EDGE, MAX_GAP, PER_DAY, MAX_OPEN = 25.0, 0.08, 0.35, 12, 10
MAX_SPREAD = 3.0    # °F: when the sources' own published highs differ by more than this, nobody is sure what the day will do, so no bet


BLEND = 0.5     # share of the market's own price mixed into the rule's chance before it looks for an edge


def decide(m, exp, fee, p=None, info=None):
    """(side, fair chance of yes, edge) for one temperature market, or None. exp comes from NYTemp.expected().
    Every source loaded (the Weather Service curve, the forecast-model runs, Visual Crossing) must show an edge on the same side,
    and at least two are needed."""
    if not exp or not m.get("range"): return None
    p = p or {}
    if exp.get("spread", 0.0) > p.get("max_spread", MAX_SPREAD): return None     # the sources disagree about the day itself: check that before looking at any price
    call = decide_one(m, exp, exp["dist"], fee, p, info)
    if not call: return None
    if p.get("agree", 1) >= 0.5:
        parts = exp.get("parts")
        if not parts: return None                            # one source alone has not been good enough: wait for both
        for d in parts:
            other = decide_one(m, exp, d, fee, p)
            if not other or other[0] != call[0]: return None
    return call


def decide_one(m, exp, dist, fee, p, info=None):
    lo, hi, day = m["range"]
    if day != exp["date"]: return None                       # only today's high: tomorrow's forecast is too loose to trade
    raw = bucket_prob(dist, lo, hi)
    if abs(raw - m["yes"]) > p.get("max_gap", MAX_GAP): return None            # this far apart is more likely a mistake than a bargain
    b = p.get("blend", BLEND)
    fair = (1 - b) * raw + b * m["yes"]                      # lean toward the market: a real mispricing survives this, a model error mostly does not
    if info is not None: info.update(p_model=round(raw, 4), p_adj=round(fair, 4), p_market=round(m["yes"], 4))
    ey, en = fair - m["ask"] / (1 - fee), (1 - fair) - (1 - m["bid"]) / (1 - fee)
    side, edge = ("YES", ey) if ey >= en else ("NO", en)
    if not guard.price_ok(m["ask"] if side == "YES" else 1 - m["bid"], {"min_price": p.get("min_price", MIN_PRICE), "max_price": p.get("max_price", guard.MAX_PRICE)}): return None      # cheap long shots lose more often than their price says; at the top the fee eats the room
    return (side, fair, edge) if edge >= p.get("min_edge", MIN_EDGE) else None
