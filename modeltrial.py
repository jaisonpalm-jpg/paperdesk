"""Model test: other AI models make the Desk Lead's call on the same facts, and are scored on what the price did next.

On a sample of real decisions, each test model gets exactly what the live Desk Lead got: the same instructions, the same prices,
indicators, setup record, news and the other bots' notes, at the same moment. Its answer is recorded and never traded. An hour and
four hours later every answer, the live Desk Lead's included, is graded the way the team's scorecard grades holds and buys.

Authority: over time the record decides how much say each model has. Every model, the live Desk Lead included, is judged on the
last 30 days for profitability (paper result of its buys after costs), risk (its worst drawdown, and losing buys not much bigger than
winning ones) and consistency (most weeks ahead, and an edge that is steady rather than a few lucky trades). A model climbs a ladder,
observer -> adviser -> co-lead -> lead, one rung a week at most, each rung needing more evidence and a clearer win over the live
Desk Lead on the very same decisions. It drops a rung as soon as its record stops qualifying, and straight to observer after a bad
week. Promoted models answer every live decision and vote, weighted by rung, on the final call and its confidence. Authority never
reaches the risk gate, position limits or exit rules.

Each model has its own monthly spending cap, separate from the team's. To stay inside it, each decision is offered to the test with
a chance worked out from the model's average cost per call: a cheap model answers often, an expensive one on a sample. All models
draw against the same random number per decision, so a pricier model's sample is a subset of a cheaper one's and they can be compared
on the very same decisions. Calls run in the background and never slow the live decision down.
"""
import json
import random
import sqlite3
import threading
import time
from datetime import datetime, timezone

import decisions

DEFAULT = "qwen/qwen3.8-flash:3,moonshotai/kimi-k2.6:4,z-ai/glm-5.3-flash:3,~anthropic/claude-sonnet-latest:5"   # model:monthly cap in USD
NAMES = {"qwen/qwen3.8-flash": "Qwen 3.8 Flash", "moonshotai/kimi-k2.6": "Kimi K2.6", "z-ai/glm-5.3-flash": "GLM 5.3 Flash",
         "~anthropic/claude-sonnet-latest": "Claude Sonnet (latest)"}
LIVE = "live"                 # the live Desk Lead's own answers, on the same sampled decisions
START_GUESS = 0.003           # cost per call assumed before a model has answered (USD)
PER_DAY_GUESS = 1500          # decisions a day assumed before the counter has a day of data
FEE_BAR = decisions.BAR
STAKE = 1000.0                # paper result: each BUY counted as $1,000 held four hours, after a round trip of costs
MAX_RUNNING = 4
LEVELS = ["observer", "adviser", "co-lead", "lead"]
WEIGHT = {"observer": 0.0, "adviser": 0.5, "co-lead": 1.0, "lead": 2.0}
NEED = {   # what each rung needs over the last 30 days: scored answers, buys, weeks with buys, t-score of the buy results, margin over the live lead
    "adviser": {"scored": 60, "buys": 15, "weeks": 2, "t": 1.0, "beat": 0.0},
    "co-lead": {"scored": 150, "buys": 40, "weeks": 3, "t": 1.5, "beat": 0.0},
    "lead": {"scored": 300, "buys": 80, "weeks": 4, "t": 2.0, "beat": 0.0}}
WEEK = 7 * 86400
CALL_TIMEOUT = 25          # seconds a promoted model gets to answer a live decision before it is left out of that vote


def parse_models(text):
    out = []
    for part in str(text or "").split(","):
        name, _, cap = part.strip().rpartition(":")
        try: cap = float(cap)
        except ValueError: continue
        if name and cap > 0: out.append((name, cap))
    return out


def read_call(text):
    """(action, confidence) from a Desk Lead style JSON reply, or None."""
    try:
        d = json.loads(text[text.index("{"):text.rindex("}") + 1])
        a = str(d.get("action", "")).upper()
        if a not in ("BUY", "SELL", "HOLD"): return None
        c = d.get("confidence")
        return a, float(c) if isinstance(c, (int, float)) and not isinstance(c, bool) else None
    except (ValueError, AttributeError):
        return None


class Trial:
    def __init__(self, path, env, call, log=print, now=time.time, rand=random.random):
        self.env, self.call, self.log, self.now, self.rand = env, call, log, now, rand
        self.models = parse_models(env.get("TRIAL_MODELS", DEFAULT))
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.lock, self.running, self.warned = threading.Lock(), threading.Semaphore(MAX_RUNNING), set()
        with self.lock:
            self.db.execute("CREATE TABLE IF NOT EXISTS answers (id INTEGER PRIMARY KEY, t REAL, sym TEXT, price REAL, model TEXT, action TEXT, conf REAL, cost REAL)")
            self.db.execute("CREATE TABLE IF NOT EXISTS prices (sym TEXT, t REAL, price REAL)")
            self.db.execute("CREATE INDEX IF NOT EXISTS p_sym ON prices (sym, t)")
            self.db.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
            self.db.commit()

    def get(self, k, default):
        with self.lock: row = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        try: return json.loads(row[0]) if row else default
        except ValueError: return default

    def put(self, k, v):
        with self.lock: self.db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (k, json.dumps(v))); self.db.commit()

    def on(self): return self.get("on", True)

    def month(self, now): return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m")

    def spent(self, model, now):
        with self.lock:
            r = self.db.execute("SELECT COALESCE(SUM(cost),0) FROM answers WHERE model=? AND t>=?", (model, self.month_start(now))).fetchone()
        return r[0]

    @staticmethod
    def month_start(now):
        d = datetime.fromtimestamp(now, timezone.utc)
        return datetime(d.year, d.month, 1, tzinfo=timezone.utc).timestamp()

    def avg_cost(self, model):
        with self.lock: r = self.db.execute("SELECT AVG(cost), COUNT(*) FROM (SELECT cost FROM answers WHERE model=? AND cost>0 ORDER BY id DESC LIMIT 50)", (model,)).fetchone()
        return r[0] if r[1] else START_GUESS

    def per_day(self, now):
        with self.lock: r = self.db.execute("SELECT COUNT(*) FROM prices WHERE t>?", (now - 86400,)).fetchone()[0]
        return r if r >= 50 else PER_DAY_GUESS

    def chance(self, model, cap, now):
        """How often this model is asked, so a month of decisions spends about its cap. 0 once the cap is reached."""
        if self.spent(model, now) >= cap: return 0.0
        return min(1.0, (cap / 30.0) / (self.avg_cost(model) * self.per_day(now)))

    # --- the hook: called once per live Desk Lead decision ---
    def offer(self, system, user, symbol, price, live, now=None, voted=False):
        """live: the Desk Lead's proposal dict. Records the price, and maybe starts the test models on the same question."""
        now = now or self.now()
        if not price or price <= 0: return 0
        with self.lock:
            self.db.execute("INSERT INTO prices VALUES (?,?,?)", (symbol, now, price))
            self.db.execute("DELETE FROM prices WHERE t < ?", (now - 40 * 86400,)); self.db.commit()
        if not self.on() or not self.models or not self.env.get("LLM_API_KEY"): return 0
        u, chosen = self.rand(), []
        voting = {m for m, _ in self.promoted()}
        for model, cap in self.models:
            if model not in voting and u < self.chance(model, cap, now): chosen.append(model)
        if not chosen and not voted: return 0
        self.save(now, symbol, price, LIVE, live.get("action", "HOLD"), live.get("confidence"), 0.0)
        for model in chosen:
            threading.Thread(target=self.ask, args=(model, system, user, symbol, price, now), daemon=True).start()
        return len(chosen)

    def ask(self, model, system, user, symbol, price, now, wait=False):
        if not self.running.acquire(timeout=CALL_TIMEOUT if wait else 1): return None
        try:
            base = self.env.get("LLM_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
            body = {"model": model, "max_tokens": int(float(self.env.get("LLM_MAX_TOKENS") or 1200)),
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                    "usage": {"include": True}, "reasoning": {"effort": self.env.get("LLM_REASONING_EFFORT", "low")}}
            out = self.call(base + "/chat/completions", body, {"Authorization": "Bearer " + self.env["LLM_API_KEY"]})
            text = str(out["choices"][0]["message"].get("content") or "")
            cost = (out.get("usage") or {}).get("cost")
            cost = float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else START_GUESS
            got = read_call(text)
            if got: self.save(now, symbol, price, model, got[0], got[1], cost)
            else: self.save(now, symbol, price, model, "NONE", None, cost)          # paid for, but no usable answer: counted against it
            return got
        except Exception as e:
            if model not in self.warned:
                self.warned.add(model); self.log(f"Model test problem: {model}: {type(e).__name__} {e}", flush=True)
        finally:
            self.running.release()

    def save(self, t, sym, price, model, action, conf, cost):
        with self.lock:
            self.db.execute("INSERT INTO answers (t, sym, price, model, action, conf, cost) VALUES (?,?,?,?,?,?,?)", (t, sym, price, model, action, conf, cost))
            self.db.commit()

    # --- scoring ---
    def later(self, sym, t, span):
        with self.lock:
            r = self.db.execute("SELECT price FROM prices WHERE sym=? AND t BETWEEN ? AND ? ORDER BY t LIMIT 1", (sym, t + span, t + span + decisions.SLACK)).fetchone()
        return r[0] if r else None

    def records(self, now=None):
        """Per model, the last 30 days: counts, grades, buy results (time, $), the paper curve's drawdown, weeks ahead, t-score,
        and the paired comparison with the live Desk Lead on the same decisions."""
        now = now or self.now()
        with self.lock:
            rows = self.db.execute("SELECT t, sym, price, model, action, conf FROM answers WHERE t > ? ORDER BY t", (now - 30 * 86400,)).fetchall()
        blank = lambda: {"answered": 0, "none": 0, "scored": 0, "buys": {"good": 0, "bad": 0, "flat": 0}, "holds": {"missed": 0, "dodged": 0, "flat": 0},
                         "sells": {"good": 0, "bad": 0, "flat": 0}, "results": [], "paired": 0, "agree": 0, "pair_self": 0.0, "pair_live": 0.0}
        out, result_of = {}, {}
        for t, sym, price, model, action, conf in rows:
            r = out.setdefault(model, blank())
            r["answered"] += 1
            if action == "NONE": r["none"] += 1; continue
            later = self.later(sym, t, decisions.HORIZONS["4h"])
            if later is None: continue
            bar = FEE_BAR[decisions.kind_of(sym)]
            move = later / price - 1
            r["scored"] += 1
            r[{"BUY": "buys", "HOLD": "holds", "SELL": "sells"}[action]][decisions.grade(action, move, bar)] += 1
            res = STAKE * (move - bar / 2) if action == "BUY" else 0.0     # half the bar is about one round trip of costs
            if action == "BUY": r["results"].append((t, res))
            result_of[(model, t, sym)] = (action, res)
        for (model, t, sym), (action, res) in result_of.items():
            if model == LIVE or (LIVE, t, sym) not in result_of: continue
            la, lres = result_of[(LIVE, t, sym)]
            r = out[model]; r["paired"] += 1; r["agree"] += la == action; r["pair_self"] += res; r["pair_live"] += lres
        for r in out.values():
            res = [x for _, x in r["results"]]
            r["paper"] = round(sum(res), 2)
            peak = cur = dd = 0.0
            for x in res:
                cur += x; peak = max(peak, cur); dd = max(dd, peak - cur)
            r["drawdown"] = round(dd, 2)
            wins, losses = [x for x in res if x > 0], [-x for x in res if x < 0]
            r["avg_win"] = round(sum(wins) / len(wins), 2) if wins else 0.0
            r["avg_loss"] = round(sum(losses) / len(losses), 2) if losses else 0.0
            weeks = {}
            for t, x in r["results"]: weeks[int((now - t) // WEEK)] = weeks.get(int((now - t) // WEEK), 0.0) + x
            r["weeks"], r["weeks_up"] = len(weeks), sum(1 for v in weeks.values() if v > 0)
            n = len(res)
            if n >= 2:
                mean = sum(res) / n; sd = (sum((x - mean) ** 2 for x in res) / (n - 1)) ** 0.5
                r["t"] = round(mean / (sd / n ** 0.5), 2) if sd > 0 else (9.9 if mean > 0 else 0.0)
            else:
                r["t"] = 0.0
            r["pair_self"], r["pair_live"] = round(r["pair_self"], 2), round(r["pair_live"], 2)
            del r["results"]
        return out

    def qualifies(self, r, rung, live):
        """Whether a record earns a rung: enough evidence, profitable, steady, risk no worse than the live lead's, and ahead of it on the same decisions."""
        need = NEED[rung]
        buys = sum(r["buys"].values())
        return (r["scored"] >= need["scored"] and buys >= need["buys"] and r["weeks"] >= need["weeks"]
                and r["paper"] > 0 and r["t"] >= need["t"]                                            # profitable, and not on luck alone
                and r["weeks_up"] * 2 > r["weeks"]                                                     # ahead in most weeks
                and (r["avg_loss"] <= 1.5 * max(r["avg_win"], 1.0))                                    # losers not much bigger than winners
                and r["drawdown"] <= max(1.5 * (live or {}).get("drawdown", 0.0), 0.5 * r["paper"], STAKE * 0.03)
                and r["paired"] >= need["scored"] // 2 and r["pair_self"] - r["pair_live"] > need["beat"])

    def review(self, now=None):
        """Once a day: move each model at most one rung. Up only after a week on its rung; down whenever it no longer qualifies;
        straight to observer after a losing week bigger than 3% of the stake per buy-day."""
        now = now or self.now()
        day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        if self.get("review_day", "") == day: return None
        self.put("review_day", day)
        recs, levels, since, log = self.records(now), self.get("levels", {}), self.get("since", {}), []
        live = recs.get(LIVE)
        for model, _ in self.models:
            r = recs.get(model)
            cur = levels.get(model, "observer"); i = LEVELS.index(cur)
            if r is None: continue
            recent = self.recent_loss(model, now)
            if i and recent < -STAKE * 0.03 * max(1, self.buy_days(model, now)):
                new = "observer"
            elif i and not self.qualifies(r, cur, live):
                new = LEVELS[i - 1]
            elif i < len(LEVELS) - 1 and now - since.get(model, 0) >= WEEK and self.qualifies(r, LEVELS[i + 1], live):
                new = LEVELS[i + 1]
            else:
                continue
            if new != cur:
                levels[model], since[model] = new, now
                log.append({"t": now, "model": model, "from": cur, "to": new})
        self.put("levels", levels); self.put("since", since)
        if log: self.put("moves", (self.get("moves", []) + log)[-30:])
        for m in log: self.log(f"Model test: {NAMES.get(m['model'], m['model'])} moved from {m['from']} to {m['to']}.", flush=True)
        return log

    def recent_loss(self, model, now):
        with self.lock:
            rows = self.db.execute("SELECT t, sym, price, action FROM answers WHERE model=? AND action='BUY' AND t > ?", (model, now - WEEK - 4 * 3600)).fetchall()
        total = 0.0
        for t, sym, price, _ in rows:
            later = self.later(sym, t, decisions.HORIZONS["4h"])
            if later: total += STAKE * (later / price - 1 - FEE_BAR[decisions.kind_of(sym)] / 2)
        return total

    def buy_days(self, model, now):
        with self.lock:
            return self.db.execute("SELECT COUNT(DISTINCT CAST(t / 86400 AS INT)) FROM answers WHERE model=? AND action='BUY' AND t > ?", (model, now - WEEK)).fetchone()[0]

    def level(self, model): return self.get("levels", {}).get(model, "observer")

    def promoted(self):
        return [(m, cap) for m, cap in self.models if WEIGHT[self.level(m)] > 0]

    # --- the vote: promoted models answer the live decision itself ---
    def votes(self, system, user, symbol, price, now=None):
        """Ask every promoted model, in parallel, within CALL_TIMEOUT. Returns [(model, action, confidence, weight)]. Each answer is also
        saved and scored like any other. A model past its monthly cap sits this decision out."""
        now = now or self.now()
        if not self.on() or not self.env.get("LLM_API_KEY"): return []
        asked = [(m, cap) for m, cap in self.promoted() if self.spent(m, now) < cap]
        got, threads = {}, []
        def one(model):
            got[model] = self.ask(model, system, user, symbol, price, now, wait=True)
        for m, _ in asked:
            th = threading.Thread(target=one, args=(m,), daemon=True); th.start(); threads.append(th)
        end = time.time() + CALL_TIMEOUT
        for th in threads: th.join(max(0.0, end - time.time()))
        return [(m, got[m][0], got[m][1], WEIGHT[self.level(m)]) for m, _ in asked if got.get(m)]

    def live_weight(self, now=None):
        """The live Desk Lead's say: 1, or 0.5 while its own 30-day record is clearly losing (and a model has earned a say)."""
        r = self.records(now).get(LIVE)
        return 0.5 if r and r["scored"] >= 60 and r["paper"] < 0 and r["t"] <= -1.0 else 1.0

    def report(self, now=None):
        now = now or self.now()
        recs, caps = self.records(now), dict(self.models)
        models = [LIVE] + [m for m, _ in self.models]
        rows = []
        for m in models:
            r = recs.get(m, {"answered": 0})
            rows.append({"model": m, "name": "DeepSeek (live Desk Lead)" if m == LIVE else NAMES.get(m, m), **r,
                         "level": "incumbent" if m == LIVE else self.level(m), "weight": 1.0 if m == LIVE else WEIGHT[self.level(m)],
                         "spent": round(self.spent(m, now), 3) if m != LIVE else None, "cap": caps.get(m),
                         "chance": round(self.chance(m, caps[m], now), 3) if m in caps else None})
        return {"on": self.on(), "rows": rows, "days": 30, "stake": STAKE, "need": NEED, "weights": WEIGHT, "moves": list(reversed(self.get("moves", [])))[:8]}


def blend(live_action, live_conf, live_weight, votes):
    """The final call from the live Desk Lead and the promoted models' votes. votes: [(name, action, confidence, weight)].
    BUY or SELL needs more than half the total weight; the confidence is the weighted confidence of that side over ALL the weight,
    so dissent lowers it (and a blended BUY under the desk's 60 is no buy). Returns (action, confidence, summary)."""
    every = [("DeepSeek", live_action, live_conf, live_weight)] + list(votes)
    total = sum(w for _, _, _, w in every)
    side = lambda a: sum(w for _, x, _, w in every if x == a)
    conf_of = lambda a: sum(w * (c if c is not None else 60.0) for _, x, c, w in every if x == a) / total if total else 0.0
    if side("BUY") * 2 > total: action, conf = "BUY", conf_of("BUY")
    elif side("SELL") * 2 > total: action, conf = "SELL", conf_of("SELL")
    else: action, conf = "HOLD", (live_conf if live_conf is not None else 0.0)
    text = "; ".join(f"{NAMES.get(n, n)} {a}{f' {c:.0f}' if c is not None else ''} (x{w:g})" for n, a, c, w in every)
    return action, round(conf, 1), f"Vote: {text} -> {action}" + (f" at {conf:.0f}" if action != "HOLD" else "")
