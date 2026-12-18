"""Big crypto moves, and what the desk did during them.

Every few minutes the crypto desk's 15-minute closes for the watched coins (Bitcoin and Ethereum by default) are checked. A move is
a rise of MOVE (3%) or more from a low within the last 6 hours. It is followed while it climbs and closed when the price gives back
1% from its high or 6 hours pass. Then the desk's own log for that coin over the move is read and the move is put in one of:
  caught      - the desk held the coin when the move began, or bought in its first half;
  late        - it bought, but only in the second half;
  blocked     - the team wanted to buy and the risk gate said no (the rule is named, with how often);
  held        - the team looked and chose not to buy (its reason is kept);
  not asked   - no decision on that coin during the move at all.
Falls of the same size are kept too, as "avoided" (no position), "held through" or "stopped out", since staying out of a drop
counts for the "fewer losses" side. Nothing here trades; it only keeps the record, shown on the Results page.
"""
import json
import threading
import time
from collections import Counter

COINS = ["BTC/USD", "ETH/USD"]
MOVE = 0.03
WINDOW = 6 * 3600
GIVE_BACK = 0.01
KEEP = 120


class Watch:
    def __init__(self, path, desk, now=time.time, log=print):
        self.path, self.desk, self.now, self.log = path, desk, now, log
        self.lock = threading.Lock()
        try: self.d = json.loads(path.read_text())
        except Exception: self.d = {"open": {}, "done": []}

    def save(self):
        try:
            tmp = self.path.with_suffix(".tmp"); tmp.write_text(json.dumps(self.d)); tmp.replace(self.path)
        except Exception as e: self.log(f"Crypto moves: could not save: {type(e).__name__} {e}")

    def bars(self, sym):
        m = self.desk.markets.get(sym) or {}
        return sorted(m.get("bars") or [])

    def step(self, now=None):
        now = now or self.now()
        with self.lock:
            for sym in COINS:
                b = [x for x in self.bars(sym) if x[0] >= now - 2 * WINDOW]
                if len(b) < 8: continue
                for side in ("up", "down"):
                    self.follow(sym, side, b, now)
            self.save()

    def follow(self, sym, side, b, now):
        key = f"{sym}|{side}"
        o = self.d["open"].get(key)
        last_t, last = b[-1]
        if o is None:
            recent = [x for x in b if x[0] >= last_t - WINDOW]
            pick = min if side == "up" else max
            t0, p0 = pick(recent, key=lambda x: x[1])
            move = last / p0 - 1 if side == "up" else 1 - last / p0
            if move >= MOVE and t0 < last_t:
                self.d["open"][key] = {"sym": sym, "side": side, "t0": t0, "p0": p0, "t1": last_t, "p1": last}
            return
        better = last > o["p1"] if side == "up" else last < o["p1"]
        if better: o["t1"], o["p1"] = last_t, last
        back = 1 - last / o["p1"] if side == "up" else last / o["p1"] - 1
        if back >= GIVE_BACK or last_t - o["t0"] >= WINDOW:
            self.d["done"] = (self.d["done"] + [self.judge(o)])[-KEEP:]
            del self.d["open"][key]

    def rows(self, sym, t0, t1):
        return self.desk.db.execute("SELECT t, action, usd, verdict, why FROM log WHERE symbol=? AND t>=? AND t<=? ORDER BY t",
                                    (sym, t0, t1)).fetchall()

    def held_at(self, sym, t):
        """Whether the desk had sym when the move began: its last fill before t was a buy, with no sell after."""
        r = self.desk.db.execute("SELECT action FROM log WHERE symbol=? AND t<? AND verdict='Filled on paper' ORDER BY t DESC LIMIT 1", (sym, t)).fetchone()
        return bool(r and r[0] == "BUY")

    def judge(self, o):
        sym, side, t0, t1 = o["sym"], o["side"], o["t0"], o["t1"]
        size = abs(o["p1"] / o["p0"] - 1)
        rows = self.rows(sym, t0, t1)
        mid = t0 + (t1 - t0) / 2
        fills = [r for r in rows if r[3] == "Filled on paper"]
        buys = [r for r in fills if r[1] == "BUY"]
        sells = [r for r in fills if r[1] == "SELL"]
        blocked = Counter(str(r[3]).replace("Blocked: ", "") for r in rows if r[1] == "BUY" and str(r[3]).startswith("Blocked"))
        holds = [r for r in rows if r[1] == "HOLD"]
        had = self.held_at(sym, t0)
        detail, outcome = "", ""
        if side == "up":
            if had or any(r[0] <= mid for r in buys): outcome = "caught"; detail = "already held it" if had else "bought in the first half"
            elif buys: outcome = "late"; detail = f"bought {round((buys[0][0] - t0) / 60)} minutes in"
            elif blocked:
                rule, n = blocked.most_common(1)[0]
                outcome = "blocked"; detail = f"{rule} ({n} time{'s' if n != 1 else ''})"
            elif holds: outcome = "held"; detail = str(holds[-1][4] or "")[:220]
            else: outcome = "not asked"; detail = "no decision on it during the move"
        else:
            if not had and not buys: outcome = "avoided"; detail = "had none"
            elif sells: outcome = "stopped out"; detail = str(sells[0][4] or "")[:160]
            else: outcome = "held through"; detail = "held the position through the fall"
        others = Counter(str(r[0]).replace("Blocked: ", "") for r in self.desk.db.execute(
            "SELECT verdict FROM log WHERE t>=? AND t<=? AND action='BUY' AND verdict LIKE 'Blocked%'", (t0, t1)).fetchall())
        return {"sym": sym, "side": side, "t0": t0, "t1": t1, "p0": o["p0"], "p1": o["p1"], "move": round(size, 4),
                "outcome": outcome, "detail": detail, "decisions": len(rows), "blocked": dict(blocked.most_common(3)),
                "desk_blocks": dict(others.most_common(3))}

    def view(self):
        with self.lock:
            done = list(self.d["done"])[::-1]
            ups = [x for x in done if x["side"] == "up"]
            tally = Counter(x["outcome"] for x in ups)
            rules = Counter()
            for x in ups:
                if x["outcome"] == "blocked": rules[x["detail"].split(" (")[0]] += 1
            return {"coins": COINS, "move": MOVE, "moves": done[:30], "tally": dict(tally), "rules": rules.most_common(5),
                    "open": list(self.d["open"].values())}

    def loop(self, every=300):
        while True:
            try: self.step()
            except Exception as e: self.log(f"Crypto moves problem: {type(e).__name__} {e}")
            time.sleep(every)
