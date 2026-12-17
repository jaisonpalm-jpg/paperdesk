"""What a stock looked like before it moved: the numbers the pre-move autopsy and the early scanner both use.

All from 5-minute bars (Alpaca's free IEX feed; IEX sees a slice of all trading, so volumes are compared IEX to IEX).
  rvol     relative volume: volume so far today vs a normal day's volume by this time of day (20-day average, typical intraday curve)
  cmf      money flow (Chaikin): over the last 30 minutes, where each bar closed in its range, weighted by volume; -1 to +1, above 0 = buyers in control
  upvol    buying pressure: the share of the last 30 minutes' volume traded in bars that closed up
  accel    price acceleration: the last 15 minutes' move minus the 15 minutes' before it; above 0 = speeding up
  run_hour the move over the hour before
  pm_vol   pre-market volume as a share of a normal day's volume
"""
from datetime import datetime, timezone

# Typical share of a US session's volume done by N minutes after the open (heavy at the open and the close).
CURVE = [(0, 0.0), (30, 0.14), (60, 0.22), (90, 0.29), (120, 0.35), (150, 0.40), (180, 0.45), (210, 0.50),
         (240, 0.55), (270, 0.61), (300, 0.67), (330, 0.74), (360, 0.83), (390, 1.0)]
# The early scanner's test: unusual volume, buyers in control, speeding up, and not already far gone.
EARLY = {"rvol": 2.0, "cmf": 0.15, "upvol": 0.6, "accel": 0.0, "move_min": 0.01, "move_max": 0.06}


def curve(minutes):
    if minutes <= 0: return 0.0
    for (m0, s0), (m1, s1) in zip(CURVE, CURVE[1:]):
        if minutes <= m1: return s0 + (s1 - s0) * (minutes - m0) / (m1 - m0)
    return 1.0


def parse(raw):
    """Alpaca bars -> [{t (start, unix), o, h, l, c, v}] oldest first, skipping bad rows."""
    out = []
    for x in raw or []:
        try:
            out.append({"t": datetime.fromisoformat(str(x["t"]).replace("Z", "+00:00")).timestamp(),
                        **{k: float(x[k]) for k in "ohlcv"}})
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out, key=lambda b: b["t"])


def avg_volume(daily, before_day):
    """Average daily volume over up to 20 sessions before `before_day` (YYYY-MM-DD), from parsed daily bars."""
    vols = [b["v"] for b in daily if datetime.fromtimestamp(b["t"], timezone.utc).strftime("%Y-%m-%d") < before_day][-20:]
    return sum(vols) / len(vols) if vols else None


def measure(bars, upto, open_t, adv, prev_close=None):
    """The numbers using only bars that ended by `upto` (unix). bars: parsed 5-minute bars incl. pre-market; open_t: 9:30 New York."""
    done = [b for b in bars if b["t"] + 300 <= upto]
    if not done: return None
    win, last = done[-6:], done[-1]["c"]
    rng = lambda b: b["h"] - b["l"]
    vol = sum(b["v"] for b in win)
    cmf = sum(((b["c"] - b["l"]) - (b["h"] - b["c"])) / rng(b) * b["v"] for b in win if rng(b) > 0) / vol if vol else 0.0
    upvol = sum(b["v"] for b in win if b["c"] > b["o"]) / vol if vol else 0.0
    def ret(a, b): return b / a - 1 if a else 0.0
    accel = 0.0
    if len(done) >= 7:
        accel = ret(done[-4]["c"], done[-1]["c"]) - ret(done[-7]["c"], done[-4]["c"])
    hour = [b for b in done if b["t"] + 300 > upto - 3600]
    run_hour = ret(hour[0]["o"], last) if hour else 0.0
    sess = [b for b in done if b["t"] >= open_t]
    pre = [b for b in done if b["t"] < open_t]
    mins = (upto - open_t) / 60
    rvol = (sum(b["v"] for b in sess) / (adv * curve(mins))) if adv and sess and curve(mins) >= 0.02 else None
    return {"price": last, "rvol": None if rvol is None else round(rvol, 2), "cmf": round(cmf, 3), "upvol": round(upvol, 3),
            "accel": round(accel, 4), "run_hour": round(run_hour, 4),
            "pm_vol": round(sum(b["v"] for b in pre) / adv, 3) if adv else None,
            "move_open": round(ret(sess[0]["o"], last), 4) if sess else None,
            "move_prev": round(ret(prev_close, last), 4) if prev_close else None}


def early(m):
    """(flag, [what it lacked]) for one measurement against the early scanner's test."""
    if not m: return False, ["no bars"]
    miss = []
    if m["rvol"] is None or m["rvol"] < EARLY["rvol"]: miss.append(f"volume only {m['rvol'] or 0:.1f}x normal (needs {EARLY['rvol']:.0f}x)")
    if m["cmf"] < EARLY["cmf"]: miss.append(f"money flow {m['cmf']:+.2f} (needs {EARLY['cmf']:+.2f})")
    if m["upvol"] < EARLY["upvol"]: miss.append(f"buying pressure {m['upvol'] * 100:.0f}% (needs {EARLY['upvol'] * 100:.0f}%)")
    if m["accel"] <= EARLY["accel"]: miss.append("not speeding up")
    mo = m.get("move_open")
    if mo is None or mo < EARLY["move_min"]: miss.append("not yet up 1% from the open")
    elif mo > EARLY["move_max"]: miss.append("already up more than 6% from the open")
    return not miss, miss


def ignition(bars, open_t, close_t, prev_close):
    """When the day's run started: {kind 'gap'|'intraday', t (when it was visible), price, after (ignition to close), peak (ignition to the high)} or None.
    A gap: most of the gain came before the open; it started when pre-market first covered a quarter of the gap.
    Intraday: the run from the session low before the high of the day; it started when price first covered a quarter of that run."""
    sess = [b for b in bars if open_t <= b["t"] < close_t]
    if len(sess) < 6 or not prev_close: return None
    close, opened = sess[-1]["c"], sess[0]["o"]
    total = close - prev_close
    if total <= 0: return None
    hod = max(range(len(sess)), key=lambda i: sess[i]["h"])
    high = sess[hod]["h"]
    if (opened - prev_close) / total >= 0.6:
        target = prev_close + 0.25 * (opened - prev_close)
        pre = [b for b in bars if b["t"] < open_t and b["c"] >= target]
        b = pre[0] if pre else sess[0]
        t, px, kind = b["t"] + 300, b["c"], "gap"
    else:
        lo = min(range(hod + 1), key=lambda i: sess[i]["l"])
        target = sess[lo]["l"] + 0.25 * (high - sess[lo]["l"])
        b = next((x for x in sess[lo:hod + 1] if x["c"] >= target), sess[hod])
        t, px, kind = b["t"] + 300, b["c"], "intraday"
    return {"kind": kind, "t": t, "price": px, "after": round(close / px - 1, 4), "peak": round(high / px - 1, 4)}
