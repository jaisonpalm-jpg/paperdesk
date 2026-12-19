"""The copy rule: two paper accounts ($10,000 each) that copy the traders you follow on the Watch tab.

When a followed wallet opens a long on a coin your Crypto desk watches, the copy-longs account buys $1,000 of it; when that same
wallet closes the long, the copy sells. Shorts go to the copy-shorts account, which sees flipped prices like the short rule (see short.py),
so it gains when the price falls. A trade is copied only if the app sees it within 3 minutes, and every copy is closed after 24 hours
whatever the trader does. Same fees, risk limits and stop-losses as every desk. Paper only: nothing here can trade a real wallet.

It answers one question on the Scoreboard: does following these traders pay after the delay and the fees?
"""
import time

RULE_VERSION = "copylong-v2"   # 12/19/2026: 3-minute lag, +0.1% chase cap, trend + VWAP confirmation, auto-pause (v1: 20 minutes, +0.5%, no filter)
LATE = 0.001        # skip a copy when the price has already moved this much past the trader's fill
SHORTS = False      # copy shorts paused (12/18/2026, 7 of 31 won): open copies still close as before, no new ones
START = 10_000.0
STAKE = 1_000.0
FRESH = 3 * 60
PAUSE_N, PAUSE_WIN, PAUSE_PNL = 30, 0.35, 0.0   # pause new copies when the last 30 closed copies won under 35% and lost money net
HOLD_MAX = 24 * 3600


def agent(closes, position_value, symbol="BTC/USD", age=None):
    """Between copies, the copy accounts only enforce the 24-hour limit; buying and selling follow the traders."""
    if position_value > 0 and age is not None and age >= HOLD_MAX:
        return {"action": "SELL", "usd": position_value, "why": "Copy rule: 24 hours since the copy, closing it."}
    return {"action": "HOLD", "usd": 0, "why": "Copy rule: waiting for a followed trader."}


def confirm(sym, m, price, prices, now):
    """(ok, why): a long is copied only when the coin's hourly trend is up and its price is at or above today's VWAP.
    Uses the desk's own 15-minute candles when it has them, else Hyperliquid's hourly ones. Fails closed on Hyperliquid with no data;
    a desk with no candle history at all (no price feed to judge by) is not filtered."""
    import guards
    if m.get("candles"):
        ok, why = guards.own_strength(sym, m["candles"], price, now)
        return ok, ("trend up and at or above today's VWAP: " if ok else "") + why
    if not prices: return True, "no candle history to check"
    rows = prices.candles(sym, now)
    done = [c for c in rows if c[0] + 3600 <= now]
    if len(done) < 6: return False, "not enough hourly history to check the trend"
    closes = [c[4] for c in done]
    if not (closes[-1] > closes[-4] and closes[-1] > sum(closes[-6:]) / 6): return False, "the 1-hour trend is not up"
    day = int(now // 86400)
    today = [c for c in rows if int(c[0] // 86400) == day and c[5] > 0]
    vol = sum(c[5] for c in today)
    if vol <= 0: return False, "no VWAP yet today"
    vwap = sum((c[2] + c[3] + c[4]) / 3 * c[5] for c in today) / vol
    if price < vwap: return False, f"price is {price / vwap - 1:+.2%} under today's VWAP"
    return True, f"1-hour trend up and {price / vwap - 1:+.2%} vs today's VWAP"


def paused(desk, now=None):
    """(True, why) when the last PAUSE_N closed copies on this account won under PAUSE_WIN and lost money net. Open copies still close as usual."""
    trips = desk.trips_between(0, (now or time.time()) + 1)[-PAUSE_N:]
    if len(trips) < PAUSE_N: return False, ""
    rate, net = sum(1 for t in trips if t["pnl"] > 0) / len(trips), sum(t["pnl"] for t in trips)
    if rate < PAUSE_WIN and net < PAUSE_PNL:
        return True, f"auto-paused: the last {PAUSE_N} copies won {rate:.0%} and lost ${-net:,.0f}"
    return False, ""


def fund(desk):
    """Start a new copy account with $10,000 instead of the desk's usual $100,000."""
    if desk.get("cash", None) is None and not desk.get("copy_funded", False):
        desk.put("cash", START); desk.put("copy_funded", True); desk.db.commit()


def moves(direction):
    """[(account, action)] for one Hyperliquid fill direction."""
    d = str(direction)
    return {"Open Long": [("long", "open")], "Close Long": [("long", "close")], "Open Short": [("short", "open")], "Close Short": [("short", "close")],
            "Long > Short": [("long", "close"), ("short", "open")], "Short > Long": [("short", "close"), ("long", "open")]}.get(d, [])


class Copier:
    def __init__(self, watch, longs, shorts, alert=None, log=print, now=time.time):
        self.watch, self.desks, self.alert, self.log, self.now = watch, {"long": longs, "short": shorts}, alert, log, now
        self.adder = None   # (symbol, why, now) -> "added" or why not; the autopilot sets it so a followed trader's coin can go on the desk
        self.prices = None  # an hlprices.Mids: Hyperliquid's own prices, so any market a trader uses can be copied

    def state(self): return self.desks["long"].get("copy_state", {"seen": {}, "owner": {}, "last": []})

    def save(self, st): self.desks["long"].put("copy_state", st); self.desks["long"].db.commit()

    def step(self, now=None):
        """Look for new trades by followed wallets and copy them. Returns how many orders it placed."""
        now = now or self.now()
        st, placed = self.state(), 0
        for w in self.watch.wallets():
            addr, label = w["address"].lower(), w.get("label") or w["address"][:8]
            rows = sorted(self.watch.block("w:" + addr)["rows"], key=lambda r: r["t"])
            if not rows: continue
            if addr not in st["seen"]:                          # a newly followed wallet: its history is not copied
                st["seen"][addr] = rows[-1]["t"]; continue
            new = [r for r in rows if r["t"] > st["seen"][addr]]
            if not new: continue
            st["seen"][addr] = new[-1]["t"]
            for r in new:
                for side, what in moves(r["dir"]):
                    try: placed += self.copy(st, addr, label, r, side, what, now)
                    except Exception as e:          # one odd trade must never stop the rest, or be retried every minute
                        import traceback
                        self.log(f"Copy rule problem: {r.get('coin')} {side} {what}: {type(e).__name__} {e} at " + traceback.format_exc(limit=-2).replace(chr(10), " "), flush=True)
        self.save(st)
        return placed

    def feed(self, now=None):
        """Price every market the copy accounts list (and any they hold) from Hyperliquid, and tick both accounts.
        The short account sees flipped prices, as the short rule does. Called every 20 seconds."""
        if not self.prices: return 0
        import short
        now = now or self.now()
        st = self.state()
        for key in st["owner"]:                                   # markets held after a restart, which the saved list may have lost
            side, sym = key.split("|", 1)
            if sym not in self.desks[side].symbols: self.desks[side].add_symbol(sym)
            self.prices.want(sym[:-4])
        self.prices.refresh(now)
        n = 0
        for side, desk in self.desks.items():
            for sym in list(desk.symbols):
                m = self.prices.market(sym, now)
                if not m: continue
                desk.tick(short.flip(m) if side == "short" else m, now); n += 1
        return n

    def ready(self, sym, now):
        """Make sure both accounts list and price sym from Hyperliquid. False if Hyperliquid has no price for it."""
        if not self.prices: return sym in self.desks["long"].markets
        import short
        self.prices.want(sym[:-4])
        m = self.prices.market(sym, now)
        if not m:
            self.prices.at = 0; self.prices.refresh(now)           # a market on an exchange not fetched before: ask now
            m = self.prices.market(sym, now)
        if not m: return False
        for side, desk in self.desks.items():
            if sym not in desk.symbols: desk.add_symbol(sym)
            if now - (desk.markets.get(sym) or {}).get("time", 0) > 60: desk.tick(short.flip(m) if side == "short" else m, now)
        return True

    def copy(self, st, addr, label, r, side, what, now):
        sym, desk = f"{r['coin']}/USD", self.desks[side]
        verb = ("opened a " if what == "open" else "closed a ") + side
        if self.alert and what == "open": self.alert("watch", f"{label} {verb} on {r['coin']}", f"${r['usd']:,.0f} at {r['px']:,.4g}.")
        note = lambda why: st["last"].insert(0, {"t": now, "text": why}) or st.__setitem__("last", st["last"][:30])
        if what == "close" and (desk.qty(sym) <= 0 or st["owner"].get(f"{side}|{sym}") != addr): return 0   # nothing of theirs to close: not worth a line
        if side == "short" and what == "open" and not SHORTS:
            note(f"{label} {verb} on {r['coin']}: not copied, copy shorts are paused."); return 0
        if self.adder and what == "open" and ":" not in r["coin"] and sym not in self.desks["long"].symbols:
            self.adder(sym, f"{label} traded it", now)              # also offer the coin to the Crypto desk, for the team and the rules
        if not self.prices and sym not in desk.symbols:
            note(f"{label} {verb} on {r['coin']}: not copied, {r['coin']} is not on your Crypto desk."); return 0
        if now - r["t"] > FRESH:
            note(f"{label} {verb} on {r['coin']}: not copied, seen {(now - r['t']) / 60:.0f} minutes late."); return 0
        if self.prices:
            if not self.ready(sym, now):
                note(f"{label} {verb} on {r['coin']}: not copied, Hyperliquid gave no price for it."); return 0
        else:
            m = desk.markets.get(sym)
            if not m or now - m.get("time", 0) > 300:      # the desk has stopped (or not yet started) pricing this coin
                note(f"{label} {verb} on {r['coin']}: not copied, {r['coin']} is not on your Crypto desk right now."); return 0
        key = f"{side}|{sym}"
        with desk.lock:
            held = desk.qty(sym) > 0
            if what == "open":
                if held: note(f"{label} {verb} on {r['coin']}: already holding a copy."); return 0
                m = desk.markets.get(sym) or {}
                px = float(r.get("px") or 0)
                if px > 0 and m.get("ask") and side == "long" and m["ask"] > px * (1 + LATE):
                    note(f"{label} {verb} on {r['coin']}: not copied, the price is already {m['ask'] / px - 1:.1%} above their fill."); return 0
                if side == "long":
                    stop, why = paused(desk, now)
                    if stop:
                        note(f"{label} {verb} on {r['coin']}: not copied, copy longs {why}."); return 0
                    ok, why = confirm(sym, m, m.get("ask") or px, self.prices, now)
                    if not ok:
                        note(f"{label} {verb} on {r['coin']}: not copied, {why}."); return 0
                if self.prices and side == "long":
                    m["hourly"] = self.prices.hourly(sym, now)   # for the volatility stop
                p = {"action": "BUY", "usd": STAKE, "why": f"Copy rule: {label} {verb} on {r['coin']} (${r['usd']:,.0f})."}
            else:
                if not held or st["owner"].get(key) != addr: return 0      # only the trader whose trade was copied closes it
                m = desk.markets.get(sym) or {}
                p = {"action": "SELL", "usd": desk.qty(sym) * m.get("bid", 0), "why": f"Copy rule: {label} {verb} on {r['coin']}, closing the copy."}
            before = desk.qty(sym)
            desk.execute(p, now, sym); desk.db.commit()
            done = desk.qty(sym) != before
        if done:
            if what == "open": st["owner"][key] = addr
            else: st["owner"].pop(key, None)
            note(f"{label} {verb} on {r['coin']}: copied ({'bought' if what == 'open' else 'sold'} on the copy-{side}s account).")
        else:
            note(f"{label} {verb} on {r['coin']}: the copy was blocked by the desk's risk limits.")
        return 1 if done else 0

    def view(self):
        st = self.state()
        return {"last": st["last"][:10], "open": {k: v for k, v in st["owner"].items()}}
