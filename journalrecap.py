"""The Journal's daily recap: what every paper account did today (New York day), what it bet, and advice to do better.

The numbers and the rule-based advice come from code. When the Desk Lead's model is on, it rewrites them into a short summary and up to
three recommendations, each tied to a number it was given. Advice only: nothing here changes a setting or places an order."""
import json, os, threading, time
from datetime import datetime, timezone

import clock, fx

WRITE_AT = (21, 15)        # New York time; after the US close, alongside the team's evening recap
KEEP = 60                  # days of recaps kept

SYSTEM = ("You are the trading coach for a paper-trading desk run by AI agents. The owner wants more wins and fewer losses, with no emotion. "
          "Use ONLY the numbers in the data; invent nothing, name no trade that is not listed. Reply with JSON only: "
          '{"summary":"2 or 3 plain sentences on how the day went and why","advice":[{"do":"one specific change to try","because":"the number from the data that supports it"}]}. '
          "Give 1 to 3 pieces of advice, most important first. Prefer concrete changes (pause a losing rule, tighten or widen a stop, trade less, wait for confirmation, "
          "favor what worked). If a sample is small (under 5 trades), say it is too early to act on. Never suggest real money, leverage or more risk to win back losses.")


def money(v):
    """+$1,234, or cents under $10 so a small loss never shows as −$0."""
    a = abs(v)
    return ("+" if v >= 0 else "−") + "$" + (f"{a:.2f}" if 0 < a < 10 else format(round(a), ","))


def plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def mins(s):
    return f"{s / 3600:.1f} h" if s >= 5400 else f"{s / 60:.0f} min"


def entry_kind(why):
    """What started a trade, from the first words of its buy reason: 'Spike', 'News', 'Copy' … or 'Team call'."""
    w = str(why or "")
    head = w.split(":", 1)[0].strip()
    return head if ":" in w and 0 < len(head) <= 24 else "Team call"


def group(rows):
    """{n, won, net, staked, avg_win, avg_loss} for a list of {pnl, staked}."""
    wins = [r["pnl"] for r in rows if r["pnl"] > 0]
    losses = [r["pnl"] for r in rows if r["pnl"] <= 0]
    return {"n": len(rows), "won": len(wins), "net": round(sum(r["pnl"] for r in rows), 2), "staked": round(sum(r.get("staked") or 0 for r in rows), 2),
            "avg_win": round(sum(wins) / len(wins), 2) if wins else 0.0, "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0}


def facts(desk_trips, quick, t0, t1):
    """desk_trips: {account name: [round trips from Desk.trips_between]}; quick: settled bets from Book.calendar(). The day's numbers."""
    out = {"desks": {}, "rules": {}}
    for name, trips in desk_trips.items():
        rows = [{"pnl": t["pnl"], "staked": t.get("basis", 0.0), "hold": t["t1"] - t["t0"], "exit": t["exit"], "kind": entry_kind(t.get("why")), "symbol": t["symbol"]} for t in trips]
        if not rows: continue
        g = group(rows)
        wins, losses = [r for r in rows if r["pnl"] > 0], [r for r in rows if r["pnl"] <= 0]
        g["stops"] = sum(1 for r in losses if r["exit"] == "Stop-loss")
        g["hold_win"] = sum(r["hold"] for r in wins) / len(wins) if wins else None
        g["hold_loss"] = sum(r["hold"] for r in losses) / len(losses) if losses else None
        g["best"] = max(rows, key=lambda r: r["pnl"]); g["worst"] = min(rows, key=lambda r: r["pnl"])
        kinds = {}
        for r in rows: kinds.setdefault(r["kind"], []).append(r)
        g["by_kind"] = {k: group(v) for k, v in kinds.items()}
        syms = {}
        for r in rows: syms.setdefault(r["symbol"], []).append(r)
        g["by_symbol"] = {k: group(v) for k, v in syms.items()}
        out["desks"][name] = g
    bets = [b for b in quick if t0 <= b["t"] < t1]
    rules = {}
    for b in bets: rules.setdefault(b.get("rule") or "Your bet", []).append(b)
    for k, v in rules.items():
        g = group(v); g["sold"] = sum(1 for b in v if b.get("sold")); out["rules"][k] = g
    out["net"] = round(sum(g["net"] for g in out["desks"].values()) + sum(g["net"] for g in out["rules"].values()), 2)
    out["staked"] = round(sum(g["staked"] for g in out["desks"].values()) + sum(g["staked"] for g in out["rules"].values()), 2)
    out["n"] = sum(g["n"] for g in out["desks"].values()) + sum(g["n"] for g in out["rules"].values())
    out["won"] = sum(g["won"] for g in out["desks"].values()) + sum(g["won"] for g in out["rules"].values())
    return out


def rule_advice(f):
    """Plain advice from the numbers alone: used as hints for the model, and on its own when no model is on."""
    tips = []
    for name, g in f["desks"].items():
        losses = g["n"] - g["won"]
        if losses >= 3 and g["stops"] >= 0.6 * losses:
            tips.append((2, {"do": f"{name}: wait for confirmation before buying, or look at whether the stop is too tight", "because": f"{g['stops']} of {losses} losing trades ended at the stop-loss"}))
        if g["hold_win"] and g["hold_loss"] and g["won"] >= 2 and losses >= 2 and g["hold_loss"] > 2 * g["hold_win"]:
            tips.append((2, {"do": f"{name}: cut losers sooner; they were held much longer than winners", "because": f"losers held {mins(g['hold_loss'])} on average vs {mins(g['hold_win'])} for winners"}))
        if g["n"] >= 5 and g["avg_loss"] and abs(g["avg_loss"]) > 1.5 * g["avg_win"] and g["won"] / g["n"] < 0.6:
            tips.append((3, {"do": f"{name}: let winners run longer or take smaller losses; the average loss outweighs the average win", "because": f"average win {money(g['avg_win'])} vs average loss {money(g['avg_loss'])}, {g['won']} of {g['n']} won"}))
        if g["n"] >= 20 and g["net"] < 0:
            tips.append((2, {"do": f"{name}: trade less; many trades and a net loss suggests chasing noise", "because": f"{plural(g['n'], 'trade')} closed for {money(g['net'])}"}))
        for k, s in g["by_symbol"].items():
            if s["n"] >= 3 and s["won"] == 0:
                tips.append((1, {"do": f"{name}: consider dropping {k} from the watch list for now", "because": f"{s['n']} trades, none won, {money(s['net'])}"}))
        for k, s in g["by_kind"].items():
            if k != "Team call" and s["n"] >= 3 and s["net"] < 0 and s["won"] / s["n"] < 0.4:
                tips.append((1, {"do": f"{name}: the {k} entries are losing; consider switching that rule off for a few days", "because": f"{s['won']} of {s['n']} won, {money(s['net'])}"}))
    for k, g in f["rules"].items():
        if g["n"] >= 4 and g["net"] < 0 and g["won"] / g["n"] < 0.5:
            tips.append((2, {"do": f"{k}: consider pausing it until its review suggests better settings", "because": f"{g['won']} of {g['n']} bets won, {money(g['net'])} on {money(g['staked']).lstrip('+')} bet"}))
    best = [(g["net"], name) for name, g in list(f["desks"].items()) + list(f["rules"].items()) if g["n"] >= 3 and g["net"] > 0]
    if best:
        net, name = max(best)
        tips.append((0, {"do": f"Keep {name} as it is; it was the day's best", "because": f"{money(net)} today"}))
    if f["n"] and f["n"] < 5:
        tips.append((0, {"do": "Too few trades today to change anything; keep watching", "because": f"only {f['n']} closed"}))
    tips.sort(key=lambda x: -x[0])
    seen, out = set(), []
    for _, t in tips:
        if t["do"] not in seen: seen.add(t["do"]); out.append(t)
    return out[:3]


def lines(f):
    """The day's numbers as short lines, for the model and for the page."""
    out = []
    for name, g in f["desks"].items():
        s = (f"{name}: {plural(g['n'], 'trade')} closed, {g['won']} won, {money(g['net'])} on {money(g['staked']).lstrip('+')} traded; "
             f"avg win {money(g['avg_win'])}, avg loss {money(g['avg_loss'])}; {g['stops']} stopped out")
        if g["hold_win"] is not None and g["hold_loss"] is not None: s += f"; held {mins(g['hold_win'])} on winners, {mins(g['hold_loss'])} on losers"
        s += f"; best {g['best']['symbol']} {money(g['best']['pnl'])}, worst {g['worst']['symbol']} {money(g['worst']['pnl'])}"
        kinds = ", ".join(f"{k} {v['won']}/{v['n']} {money(v['net'])}" for k, v in sorted(g["by_kind"].items(), key=lambda kv: -kv[1]["n"])[:5])
        out.append(s + (f"; by entry: {kinds}" if kinds else ""))
    for k, g in f["rules"].items():
        out.append(f"{k}: {plural(g['n'], 'bet')} settled, {g['won']} won, {money(g['net'])} on {money(g['staked']).lstrip('+')} bet" + (f", {g['sold']} sold early" if g["sold"] else ""))
    return out


def parse(text):
    """The model's JSON reply as (summary, advice), or None."""
    if not text: return None
    t = text.strip()
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b <= a: return None
    try: j = json.loads(t[a:b + 1])
    except ValueError: return None
    if not isinstance(j, dict): return None
    summary = " ".join(str(j.get("summary") or "").split())[:600]
    advice = []
    for x in (j.get("advice") or [])[:3]:
        if isinstance(x, dict) and str(x.get("do") or "").strip():
            advice.append({"do": " ".join(str(x["do"]).split())[:240], "because": " ".join(str(x.get("because") or "").split())[:200]})
    return (summary, advice) if summary or advice else None


class Recap:
    def __init__(self, path, accounts, quick, team=None, log=print):
        """accounts: () -> {name: Desk}; quick: () -> settled bets (Book.calendar()) or []."""
        self.path, self.accounts, self.quick, self.team, self.log = path, accounts, quick, team, log
        self.mutex = threading.Lock()
        try:
            with open(path) as fh: self.d = json.load(fh)
        except (OSError, ValueError): self.d = {}
        self.d.setdefault("recaps", [])

    def save(self):
        tmp = str(self.path) + ".tmp"
        with open(tmp, "w") as fh: json.dump(self.d, fh)
        os.replace(tmp, self.path)

    def due(self, now):
        et = fx.eastern(datetime.fromtimestamp(now, timezone.utc))
        return (et.hour, et.minute) >= WRITE_AT and self.d.get("day") != clock.day(now)

    def build(self, now):
        t0 = clock.midnight(now)
        trips = {}
        for name, desk in self.accounts().items():
            try: trips[name] = desk.trips_between(t0, now)
            except Exception as e: self.log(f"Journal recap problem: {name}: {type(e).__name__} {e}")
        try: quick = self.quick() or []
        except Exception as e: quick = []; self.log(f"Journal recap problem: quick markets: {type(e).__name__} {e}")
        f = facts(trips, quick, t0, now)
        ls, tips = lines(f), rule_advice(f)
        summary, advice, source = "", tips, "rules"
        if f["n"] and self.team and self.team.configured() and self.team.is_on("lead") and not self.team.paused(now):
            data = "<data>Day: " + clock.day(now) + f". Overall: {f['n']} closed, {f['won']} won, {money(f['net'])} on {money(f['staked']).lstrip('+')} traded or bet.\n" + \
                   "\n".join(ls) + "\nHints from the code (use if the numbers support them): " + " | ".join(t["do"] + " (" + t["because"] + ")" for t in tips) + "</data>"
            try:
                got = parse(self.team.ask("lead", data, now, system=SYSTEM))
                if got: summary, advice, source = got[0], got[1] or tips, "ai"
            except Exception as e: self.log(f"Journal recap problem: model: {type(e).__name__} {e}")
        if not summary:
            summary = (f"{f['n']} trades and bets closed today, {f['won']} won, {money(f['net'])} on {money(f['staked']).lstrip('+')} traded or bet."
                       if f["n"] else "Nothing closed today.")
        slim = {"desks": {k: {x: g[x] for x in ("n", "won", "net", "staked", "stops", "avg_win", "avg_loss")} for k, g in f["desks"].items()},
                "rules": {k: {x: g[x] for x in ("n", "won", "net", "staked")} for k, g in f["rules"].items()}}
        return {"day": clock.day(now), "t": now, "n": f["n"], "won": f["won"], "net": f["net"], "staked": f["staked"],
                "summary": summary, "advice": advice, "lines": ls, "source": source, **slim}

    def write(self, now=None, auto=False):
        """Today's recap so far; a manual one is replaced by the evening's, which alone marks the day done."""
        now = now or time.time()
        r = self.build(now)
        r["partial"] = not auto
        with self.mutex:
            keep = [x for x in self.d["recaps"] if x["day"] != r["day"]] + [r]
            self.d["recaps"] = keep[-KEEP:]
            if auto: self.d["day"] = r["day"]
            self.save()
        return r

    def step(self, now=None):
        now = now or time.time()
        if self.due(now): self.write(now, auto=True)

    def view(self, n=14):
        return {"recaps": list(reversed(self.d["recaps"][-n:])), "write_at": "%d:%02d pm Eastern" % (WRITE_AT[0] - 12, WRITE_AT[1])}
