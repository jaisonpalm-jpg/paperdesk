"""Micro futures paper account: what the trend rule's stock signals would do with micro futures leverage.

No free, licensed feed of real futures prices exists for an app like this, so each micro contract is priced from the fund that tracks
the same market: SPY for MES (S&P 500), QQQ for MNQ (Nasdaq-100), DIA for MYM (Dow) and GLD for MGC (gold). A fund's price times a
fixed factor stands in for the index level (SPY is about a tenth of the S&P 500, DIA about a hundredth of the Dow, and so on); the
factor drifts a little over time, so dollar figures are close, not exact. Because the funds only trade in stock-market hours, this
account only trades then too, and is flat by 3:55 pm Eastern every day: no overnight positions.

Each contract is worth its real dollars per index point (MES $5, MNQ $2, MYM $0.50, MGC $10 per $1 of gold). A position needs a
margin deposit (roughly the exchange's, brokers vary), the account starts with $10,000, and each fill costs about $1.50 a contract.
Long only: the trend rule buys when the 2-hour average is above the 8-hour average and exits when it falls below.

Next to it, the same trades are scored in the plain fund at $2,000 a trade, so the record shows what the leverage added or took away.
Plain code, no AI, paper money only.
"""
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import fx
import riskstops
import sessions

CONTRACTS = {
    "MES": {"name": "Micro S&P 500", "proxy": "SPY", "factor": 10.0, "mult": 5.0, "margin": 2500},
    "MNQ": {"name": "Micro Nasdaq-100", "proxy": "QQQ", "factor": 41.0, "mult": 2.0, "margin": 3500},
    "MYM": {"name": "Micro Dow", "proxy": "DIA", "factor": 100.0, "mult": 0.5, "margin": 1700},
    "MGC": {"name": "Micro Gold", "proxy": "GLD", "factor": 10.9, "mult": 10.0, "margin": 2500},
}
START, FEE, FUND_STAKE = 10_000.0, 1.50, 2000.0
MAX_MARGIN = 0.5          # at most half the account tied up in margin
DAILY_LOSS_PCT = 0.02     # no new positions after losing this share of the day's starting balance (was a flat $1,000, which is 10% of this $10,000 account)
STOP = 0.01               # the flat stop micro-v1 and v2 used; still the fallback when there are too few hourly candles to read the ATR
RISK_CAP = 0.02           # one contract's 2x ATR stop may risk at most this share of the account, or the trade is skipped
FLAT_AT = 15 * 60 + 55    # minutes after midnight Eastern: everything is closed by 3:55 pm
LOCK_AT = 0.01            # +1.0% in favor after fees: the stop moves up to break-even...
LOCK_TRAIL = 0.005        # ...and then trails 0.5% behind the peak
RULE_VERSION = "micro-v3" # v1: the 1% stop only; v2 (12/19/2026) added the profit lock; v3 (12/19/2026): 2x hourly ATR stop, 2% single-contract risk cap, entry windows
STALE = 600               # a price older than this is not traded on


def et_minutes(now):
    t = fx.eastern(datetime.fromtimestamp(now, timezone.utc))
    return t.hour * 60 + t.minute, t


def session(now):
    mins, t = et_minutes(now)
    return t.weekday() < 5 and 9 * 60 + 30 <= mins < 16 * 60


def per_point(code):
    """Dollars a contract makes when its fund moves $1."""
    c = CONTRACTS[code]
    return c["factor"] * c["mult"]


class Micro:
    def __init__(self, path, agent, log=print):
        self.path, self.agent, self.log = Path(path), agent, log
        self.lock = threading.Lock()
        self.d = self.load()
        self.last = {}            # proxy -> (time, price)

    def load(self):
        try: d = json.loads(self.path.read_text())
        except Exception: d = {}
        d.setdefault("cash", START); d.setdefault("pos", {}); d.setdefault("trades", []); d.setdefault("fund_pnl", 0.0)
        d.setdefault("bar", {}); d.setdefault("day", ""); d.setdefault("day_start", START); d.setdefault("born", time.time())
        return d

    def save(self):
        tmp = self.path.with_suffix(".tmp"); tmp.write_text(json.dumps(self.d)); tmp.replace(self.path)

    # --- money ---
    def open_pnl(self, code):
        p = self.d["pos"].get(code)
        if not p: return 0.0
        px = self.last.get(CONTRACTS[code]["proxy"], (0, p["entry"]))[1]
        return (px - p["entry"]) * per_point(code) * p["qty"]

    def equity(self):
        return self.d["cash"] + sum(self.open_pnl(c) for c in self.d["pos"])

    def margin_used(self):
        return sum(CONTRACTS[c]["margin"] * p["qty"] for c, p in self.d["pos"].items())

    # --- trading ---
    def stop_pct(self, candles):
        """How far under the entry the stop sits: 2 hourly ATRs (kept between 0.4% and 8% like the stock desks), or the old flat 1% when there are too few candles. (share, from_atr)"""
        a = riskstops.atr_pct(candles)
        if a is None: return STOP, False
        lo, hi = riskstops.BOUNDS
        return min(hi, max(lo, riskstops.ATR_MULT * a)), True

    def loss_cap(self):
        return DAILY_LOSS_PCT * self.d["day_start"]

    def risk_of_one(self, code, px, stop):
        """Dollars one contract loses if the stop is hit."""
        return stop * px * per_point(code)

    def tel(self, name, n=1):
        t = self.d.setdefault("tel", {}); t[name] = t.get(name, 0) + n

    def skip(self, why, now):
        day = self.d["day"]
        s = self.d.setdefault("skips", {})
        if s.get("day") != day: s.clear(); s["day"] = day
        s[why] = s.get(why, 0) + 1

    def open(self, code, px, now, why, stop=STOP):
        self.d["cash"] -= FEE
        self.d["pos"][code] = {"qty": 1, "entry": px, "t": now, "why": why, "peak": px, "locked": False, "v": RULE_VERSION, "stop": stop}

    def close(self, code, px, now, why):
        p = self.d["pos"].pop(code)
        pnl = (px - p["entry"]) * per_point(code) * p["qty"] - 2 * FEE
        self.d["cash"] += pnl + FEE                                   # the opening fee was already paid
        fund = FUND_STAKE * (px / p["entry"] - 1) - 2 * FUND_STAKE * 0.0005
        self.d["fund_pnl"] += fund
        self.d["trades"] = (self.d["trades"] + [{"code": code, "opened": p["t"], "closed": now, "entry": p["entry"], "exit": px,
                                                  "pnl": round(pnl, 2), "fund": round(fund, 2), "move": round(px / p["entry"] - 1, 5),
                                                  "why": why, "v": p.get("v")}])[-200:]

    def trips_between(self, t0, t1):
        """Closed micro-futures trades in [t0, t1), shaped like Desk round trips, for the Results breakdown."""
        with self.lock:
            return [{"symbol": x["code"], "t0": x["opened"], "t1": x["closed"], "pnl": x["pnl"], "basis": 0.0, "exit": x.get("why", ""),
                     "why": "Trend rule: one contract", "notes": {"rule_version": x.get("v") or "micro-v1"}} for x in self.d["trades"] if t0 <= x["closed"] < t1]

    def fee_move(self, code, entry):
        """The round-trip fee as a share of the entry price: a move has to beat it before it is a gain."""
        return 2 * FEE / (per_point(code) * entry)

    def lock_floor(self, code, p):
        """Where the profit lock sits once armed: break-even after fees, or 0.5% under the peak if that is higher. None until it arms."""
        if not p.get("locked"): return None
        return max(p["entry"] * (1 + self.fee_move(code, p["entry"])), p["peak"] * (1 - LOCK_TRAIL))

    def tick(self, proxy, market, now=None):
        """Feed one fund's market (the desk's shape: bid, ask, time, bars). Returns what happened, for tests."""
        now = now or time.time()
        code = next((c for c, v in CONTRACTS.items() if v["proxy"] == proxy), None)
        if not code or not market or now - market.get("time", 0) > STALE: return ""
        px = (market["bid"] + market["ask"]) / 2
        with self.lock:
            self.last[proxy] = (now, px)
            mins, t = et_minutes(now)
            day = t.strftime("%Y-%m-%d")
            if self.d["day"] != day: self.d["day"], self.d["day_start"] = day, self.equity()
            p = self.d["pos"].get(code)
            done = ""
            if p and (mins >= FLAT_AT or not session(now)):
                self.close(code, market["bid"], now, "Closed by 3:55 pm Eastern: no overnight positions."); done = "flat"
            elif p and p.get("locked") and market["bid"] <= self.lock_floor(code, p):
                self.close(code, market["bid"], now, f"Profit lock: the peak was {p['peak'] / p['entry'] - 1:+.2%} from the entry, sold on a {LOCK_TRAIL:.1%} pullback (never below break-even)."); done = "lock"
            elif p and market["bid"] <= p["entry"] * (1 - p.get("stop", STOP)):
                self.close(code, market["bid"], now, f"Stop: down {p.get('stop', STOP):.1%} from the entry" + (" (2x hourly ATR)." if p.get("v") == RULE_VERSION and p.get("atr") else ".")); done = "stop"
            elif p and p.get("md") and (mx := sessions.midday_exit(p["md"], market.get("candles"), proxy, p["t"], market["bid"] / p["entry"] - 1 - self.fee_move(code, p["entry"]), now)):
                self.close(code, market["bid"], now, mx); self.tel("midday_failed_breakout_exits"); done = "midday exit"
            elif session(now) and mins < FLAT_AT:
                if p:      # the profit lock: track the peak, and arm once the move beats +1.0% after fees
                    was = p.get("peak")
                    p["peak"] = max(was or p["entry"], market["bid"])
                    if p.get("locked") and p["peak"] != was: done = "peak"      # saved, so a restart keeps the trail
                    if not p.get("locked") and market["bid"] / p["entry"] - 1 - self.fee_move(code, p["entry"]) >= LOCK_AT:
                        p["locked"] = True; done = "armed"
                closes = [c for _, c in market.get("bars") or []]
                bar = (market.get("bars") or [[0]])[-1][0]
                if len(closes) >= 32 and self.d["bar"].get(code) != bar:    # one decision per finished 15-minute bar, as the desks do
                    self.d["bar"][code] = bar
                    held = per_point(code) * px if p else 0.0
                    call = self.agent(closes, held, proxy)
                    if call["action"] == "SELL" and p:
                        self.close(code, market["bid"], now, call["why"]); done = "sell"
                    elif call["action"] == "BUY" and not p:
                        eq = self.equity()
                        stop, from_atr = self.stop_pct(market.get("candles"))
                        gate = sessions.why_not("stocks", now)
                        md, cap = None, RISK_CAP
                        if gate and sessions.is_midday(now):      # midday exception: one contract is the smallest size, so "half size" is half the risk cap (1% of equity)
                            ok, md, miss = sessions.midday_check(market.get("candles"), proxy, now)
                            if ok: gate, cap = "", RISK_CAP * sessions.MIDDAY_SIZE
                            else: md = None
                        if self.d["day_start"] - eq >= self.loss_cap(): done = "blocked: daily loss"
                        elif gate: done = "blocked: session"; self.skip("session", now); self.tel("skipped_session")   # new entries only 9:45-11:30 and 2:00-3:45 ET; exits above run at all hours
                        elif self.risk_of_one(code, market["ask"], stop) > cap * eq:
                            done = "skipped: 1 contract exceeds 2% risk cap"; self.skip("risk cap", now)
                            self.log(f"{code}: skipped: 1 contract exceeds 2% risk cap (stop {stop:.2%} = ${self.risk_of_one(code, market['ask'], stop):,.0f} vs ${RISK_CAP * eq:,.0f})")
                        elif self.margin_used() + CONTRACTS[code]["margin"] > eq * MAX_MARGIN: done = "blocked: margin"
                        else:
                            self.open(code, market["ask"], now, call["why"] + (f" · Stop {stop:.2%} (2x hourly ATR)" if from_atr else f" · Stop {stop:.0%} (too few hourly candles for ATR)"), stop)
                            self.d["pos"][code]["atr"] = from_atr; done = "buy"
                            if md: self.d["pos"][code]["md"] = md; self.tel("midday_breakout_entries")
            if done: self.save()
            return done

    # --- the page ---
    def view(self, now=None):
        now = now or time.time()
        with self.lock:
            tr = self.d["trades"]
            won = sum(1 for x in tr if x["pnl"] > 0)
            rows = []
            for code, c in CONTRACTS.items():
                mine = [x for x in tr if x["code"] == code]
                p = self.d["pos"].get(code)
                last = self.last.get(c["proxy"])
                rows.append({"code": code, "name": c["name"], "proxy": c["proxy"], "per_point": per_point(code), "margin": c["margin"],
                             "index": round(last[1] * c["factor"], 1) if last else None, "notional": round(last[1] * per_point(code)) if last else None,
                             "trades": len(mine), "pnl": round(sum(x["pnl"] for x in mine), 2), "fund": round(sum(x["fund"] for x in mine), 2),
                             "open": {"entry": p["entry"], "pnl": round(self.open_pnl(code), 2), "t": p["t"], "locked": bool(p.get("locked")),
                                      "lock_at": self.lock_floor(code, p)} if p else None})
            eq = self.equity()
            return {"equity": round(eq, 2), "start": START, "cash": round(self.d["cash"], 2), "margin_used": self.margin_used(),
                    "today": round(eq - self.d["day_start"], 2), "trades": len(tr), "won": won, "fund_pnl": round(self.d["fund_pnl"], 2),
                    "futures_pnl": round(sum(x["pnl"] for x in tr), 2), "rows": rows, "recent": list(reversed(tr[-8:])), "since": self.d["born"],
                    "limits": {"tel": dict(self.d.get("tel", {})), "fee": FEE, "max_margin": MAX_MARGIN, "daily_loss_pct": DAILY_LOSS_PCT, "daily_loss": round(DAILY_LOSS_PCT * self.d["day_start"], 2), "stop": STOP, "atr_mult": riskstops.ATR_MULT, "risk_cap": RISK_CAP, "skips": dict(self.d.get("skips") or {}), "fund_stake": FUND_STAKE, "lock_at": LOCK_AT, "lock_trail": LOCK_TRAIL, "rule_version": RULE_VERSION}}
