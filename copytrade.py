"""The copy rule: two paper accounts ($10,000 each) that copy the traders you follow on the Watch tab.

When a followed wallet opens a long on a coin your Crypto desk watches, the copy-longs account buys $1,000 of it; when that same
wallet closes the long, the copy sells. Shorts go to the copy-shorts account, which sees flipped prices like the short rule (see short.py),
so it gains when the price falls. A trade is copied only if the app sees it within 20 minutes, and every copy is closed after 24 hours
whatever the trader does. Same fees, risk limits and stop-losses as every desk. Paper only: nothing here can trade a real wallet.

It answers one question on the Scoreboard: does following these traders pay after the delay and the fees?
"""
import time

START = 10_000.0
STAKE = 1_000.0
FRESH = 20 * 60
HOLD_MAX = 24 * 3600


def agent(closes, position_value, symbol="BTC/USD", age=None):
    """Between copies, the copy accounts only enforce the 24-hour limit; buying and selling follow the traders."""
    if position_value > 0 and age is not None and age >= HOLD_MAX:
        return {"action": "SELL", "usd": position_value, "why": "Copy rule: 24 hours since the copy, closing it."}
    return {"action": "HOLD", "usd": 0, "why": "Copy rule: waiting for a followed trader."}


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

    def copy(self, st, addr, label, r, side, what, now):
        sym, desk = f"{r['coin']}/USD", self.desks[side]
        verb = ("opened a " if what == "open" else "closed a ") + side
        if self.alert and what == "open": self.alert("watch", f"{label} {verb} on {r['coin']}", f"${r['usd']:,.0f} at {r['px']:,.4g}.")
        note = lambda why: st["last"].insert(0, {"t": now, "text": why}) or st.__setitem__("last", st["last"][:30])
        if what == "close" and (desk.qty(sym) <= 0 or st["owner"].get(f"{side}|{sym}") != addr): return 0   # nothing of theirs to close: not worth a line
        if sym not in desk.symbols:
            got = self.adder(sym, f"{label} traded it", now) if self.adder and what == "open" else ""
            if got == "added": note(f"{label} {verb} on {r['coin']}: not copied this time; {r['coin']} was just added to your Crypto desk, so their next {r['coin']} trade is copied.")
            else: note(f"{label} {verb} on {r['coin']}: not copied, {r['coin']} is not on your Crypto desk" + (f" ({got})." if got else "."))
            return 0
        if now - r["t"] > FRESH:
            note(f"{label} {verb} on {r['coin']}: not copied, seen {(now - r['t']) / 60:.0f} minutes late."); return 0
        m = desk.markets.get(sym)
        if not m or now - m.get("time", 0) > 300:          # the desk has stopped (or not yet started) pricing this coin
            note(f"{label} {verb} on {r['coin']}: not copied, {r['coin']} is not on your Crypto desk right now."); return 0
        key = f"{side}|{sym}"
        with desk.lock:
            held = desk.qty(sym) > 0
            if what == "open":
                if held: note(f"{label} {verb} on {r['coin']}: already holding a copy."); return 0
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
