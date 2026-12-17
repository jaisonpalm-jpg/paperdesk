"""A code-only Bitcoin scalp test: a separate $10,000 paper account, no AI, priced from Hyperliquid's public BTC order book.

Every 2 seconds it reads the best bid and ask and the resting dollars near the price. The rule:
  long when the price breaks above its high of the last 3 minutes and buyers outweigh sellers near the price (60%+ of the dollars);
  short on the mirror image. One position at a time, $1,000 a trade, filled at the ask to buy and the bid to sell.
  Out at +0.25% (take profit), -0.15% (stop) or after 5 minutes. 60 seconds' pause after each trade, 40 trades a New York day,
  and no more trades that day once it is down $100 at the app's fees.
Every trade is scored three ways: before fees, at Hyperliquid's taker fee (0.045% a fill), and at this app's crypto fee
(0.25% a fill), so it shows both whether the signal has any edge and whether that edge survives costs.
"""
import json, os, threading, time
from collections import deque

import clock

URL = "https://api.hyperliquid.xyz/info"
COIN, SYMBOL = "BTC", "BTC/USD"
START, SIZE = 10000.0, 1000.0
EVERY = 2                     # seconds between order-book reads
LOOK, NEED = 180, 170         # the breakout window, and how much history it needs first
TAKE, STOP, MAX_HOLD = 0.0025, 0.0015, 300
COOL, PER_DAY, DAY_LOSS = 60, 40, 100.0
LEAN, NEAR, MAX_SPREAD = 0.60, 0.001, 0.0002
FEES = {"gross": 0.0, "hl": 0.00045, "app": 0.0025}


def read(book):
    """(bid, ask, bid dollars, ask dollars within NEAR of the middle) from an l2Book reply, or None."""
    try:
        bids, asks = book["levels"][0], book["levels"][1]
        bid, ask = float(bids[0]["px"]), float(asks[0]["px"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if not 0 < bid < ask: return None
    mid = (bid + ask) / 2
    near = lambda rows, ok: sum(float(r["px"]) * float(r["sz"]) for r in rows if ok(float(r["px"])))
    return bid, ask, near(bids, lambda p: p >= mid * (1 - NEAR)), near(asks, lambda p: p <= mid * (1 + NEAR))


def score(side, entry, exit_):
    """{gross, hl, app} dollar results of one $SIZE trade."""
    qty = SIZE / entry
    move = (exit_ - entry) * qty * (1 if side == "long" else -1)
    return {k: round(move - f * (SIZE + exit_ * qty), 4) for k, f in FEES.items()}


class Scalp:
    def __init__(self, path, get_json=None, now=time.time, log=print):
        self.path, self.get_json, self.now, self.log = path, get_json, now, log
        self.lock = threading.Lock()
        self.hist = deque(maxlen=LOOK // EVERY + 30)      # (t, mid, buyer share near the price)
        self.last, self.error, self.fails = None, "", 0
        try:
            with open(path) as fh: self.d = json.load(fh)
        except (OSError, ValueError): self.d = {}
        for k, v in (("on", True), ("trades", []), ("pos", None), ("day", ""), ("n", 0), ("day_app", 0.0), ("cool", 0.0)): self.d.setdefault(k, v)

    def save(self):
        tmp = str(self.path) + ".tmp"
        with open(tmp, "w") as fh: json.dump(self.d, fh)
        os.replace(tmp, self.path)

    def set_on(self, on):
        with self.lock: self.d["on"] = bool(on); self.save()
        return {"error": "", "on": self.d["on"]}

    def poll(self, now=None):
        """One order-book read and one step. Never raises."""
        now = now or self.now()
        try: got = read(self.get_json(URL, {"type": "l2Book", "coin": COIN}, None) or {})
        except Exception as e: got = None; self.error = f"{type(e).__name__}"
        if got is None:
            self.fails += 1
            if self.fails in (30, 300): self.log(f"Scalp test note: no Hyperliquid BTC book for {self.fails} reads ({self.error or 'unreadable reply'})")
            return None
        self.fails, self.error = 0, ""
        return self.step(now, *got)

    def step(self, now, bid, ask, bid_usd, ask_usd):
        """Record one read; close or open a position. Returns 'open', 'close' or None."""
        mid = (bid + ask) / 2
        share = bid_usd / (bid_usd + ask_usd) if bid_usd + ask_usd > 0 else 0.5
        with self.lock:
            self.last = {"t": now, "bid": bid, "ask": ask, "share": share}
            day = clock.day(now)
            if self.d["day"] != day: self.d.update(day=day, n=0, day_app=0.0)
            prior = [h for h in self.hist if now - h[0] <= LOOK]
            self.hist.append((now, mid, share))
            p = self.d["pos"]
            if p:
                px = bid if p["side"] == "long" else ask          # what closing would fill at
                ret = (px - p["entry"]) / p["entry"] * (1 if p["side"] == "long" else -1)
                why = "Take profit" if ret >= TAKE else "Stop-loss" if ret <= -STOP else "Time stop" if now - p["t"] >= MAX_HOLD else ""
                if not why: return None
                s = score(p["side"], p["entry"], px)
                self.d["trades"].append({"t0": p["t"], "t1": now, "side": p["side"], "entry": p["entry"], "exit": px, "why": why, "lean": p["lean"], **s})
                self.d["trades"] = self.d["trades"][-2000:]
                self.d.update(pos=None, cool=now + COOL, day_app=self.d["day_app"] + s["app"])
                self.save()
                return "close"
            if not self.d["on"] or now < self.d["cool"] or self.d["n"] >= PER_DAY or self.d["day_app"] <= -DAY_LOSS: return None
            if not prior or now - prior[0][0] < NEED or (ask - bid) / mid > MAX_SPREAD: return None
            recent = [h[2] for h in prior if now - h[0] <= 30] + [share]
            lean = sum(recent) / len(recent)
            hi, lo = max(h[1] for h in prior), min(h[1] for h in prior)
            side = "long" if mid > hi and lean >= LEAN else "short" if mid < lo and lean <= 1 - LEAN else None
            if not side: return None
            self.d["pos"] = {"side": side, "entry": ask if side == "long" else bid, "t": now, "lean": round(lean, 3)}
            self.d["n"] += 1
            self.save()
            return "open"

    # --- what the pages read ---
    def totals(self, trades=None):
        trades = self.d["trades"] if trades is None else trades
        out = {k: round(sum(t[k] for t in trades), 2) for k in FEES}
        out.update(trades=len(trades), won={k: sum(1 for t in trades if t[k] > 0) for k in FEES},
                   exits={w: sum(1 for t in trades if t["why"] == w) for w in ("Take profit", "Stop-loss", "Time stop")})
        return out

    def view(self):
        with self.lock:
            now, t, p, last = self.now(), self.totals(), self.d["pos"], self.last
            day = [x for x in self.d["trades"] if x["t1"] >= clock.midnight(now)]
            warm = max(0, NEED - (now - self.hist[0][0])) if self.hist else NEED
            return {"on": self.d["on"], "start": START, "size": SIZE, "equity": round(START + t["app"], 2), "totals": t, "today": self.totals(day),
                    "pos": p, "last": last, "fresh": bool(last and now - last["t"] < 20), "warming": round(warm), "n": self.d["n"], "max": PER_DAY,
                    "stopped": self.d["day_app"] <= -DAY_LOSS and self.d["day"] == clock.day(now), "recent": list(reversed(self.d["trades"][-12:])),
                    "rule": {"take": TAKE, "stop": STOP, "hold": MAX_HOLD, "look": LOOK, "lean": LEAN, "cool": COOL, "day_loss": DAY_LOSS, "fees": FEES}}

    def trips_between(self, t0, t1):
        """Closed scalps in [t0, t1) shaped like Desk round trips (scored at the app's fee), for the Journal recap."""
        with self.lock:
            return [{"symbol": SYMBOL, "t0": x["t0"], "t1": x["t1"], "pnl": x["app"], "basis": SIZE * (1 + FEES["app"]), "exit": x["why"],
                     "why": "Scalp " + x["side"] + ": breakout"} for x in self.d["trades"] if t0 <= x["t1"] < t1]
