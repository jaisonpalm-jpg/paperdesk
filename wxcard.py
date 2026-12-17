"""Per-city scorecard for the temperature rule's forecast sources.

Each day, for each city, the first forecast of the day's high that each source gives after 9 am local time is kept (the
Weather Service, the forecast-model runs' average, Visual Crossing), and so is the high the city's settlement station actually
recorded. The recorded high is the highest of the station's regular readings for that local day, which can sit up to about a
degree under the official daily report Kalshi settles on, since that report also counts the minutes between readings.

From the last 30 settled days the card gives each source, in each city: how many days it has, its average lean (positive =
forecast too warm) and its typical miss. Once a source has 10 days in a city, the rule corrects it for its own lean there,
weights it by how small its misses are, and stops counting it if it misses far more than the best source in that city.
"""
import json
import threading
from pathlib import Path

SOURCES = {"nws": "Weather Service", "ens": "Model runs", "vc": "Visual Crossing"}
DAYS, MIN_N, DROP = 30, 10, 1.5      # days looked back; days before a source's record is used; worse than this times the best is dropped
SNAP_HOUR = 9                         # local hour from which a day's forecasts are taken


class Card:
    def __init__(self, path):
        self.path, self.lock = Path(path), threading.Lock()
        try: self.d = json.loads(self.path.read_text())
        except Exception: self.d = {}
        self.d.setdefault("pred", {}); self.d.setdefault("act", {})

    def save(self):
        tmp = self.path.with_suffix(".tmp"); tmp.write_text(json.dumps(self.d)); tmp.replace(self.path)

    def forecast(self, city, date, values, hour):
        """values: {source: forecast high}; only the first one of the day after SNAP_HOUR counts."""
        if hour < SNAP_HOUR: return
        with self.lock:
            day = self.d["pred"].setdefault(city, {}).setdefault(date, {})
            new = {s: round(float(v), 1) for s, v in values.items() if s in SOURCES and v is not None and s not in day}
            if not new: return
            day.update(new)
            self.trim(city); self.save()

    def observe(self, city, date, high):
        with self.lock:
            act = self.d["act"].setdefault(city, {})
            if act.get(date) is None or high > act[date]:
                act[date] = round(float(high)); self.trim(city); self.save()

    def trim(self, city):
        for k in ("pred", "act"):
            days = self.d[k].get(city, {})
            for old in sorted(days)[:-(DAYS + 5)]: days.pop(old, None)

    def stats(self, city, source, today):
        """{n, bias, mae} over settled days (before today) in the last DAYS, or None with no days."""
        with self.lock:
            pred, act = self.d["pred"].get(city, {}), self.d["act"].get(city, {})
            errs = [pred[d][source] - act[d] for d in sorted(pred) if d < today and d in act and source in pred[d]][-DAYS:]
        if not errs: return None
        return {"n": len(errs), "bias": round(sum(errs) / len(errs), 2), "mae": round(sum(abs(e) for e in errs) / len(errs), 2)}

    def ready(self, city, source, today):
        st = self.stats(city, source, today)
        return st if st and st["n"] >= MIN_N else None

    def table(self, cities):
        """cities: [(key, name, that city's local date today)]."""
        out = []
        for key, name, today in cities:
            row = {"city": name, "sources": {}}
            ready = {s: self.ready(key, s, today) for s in SOURCES}
            best = min((st["mae"] for st in ready.values() if st), default=None)
            for s in SOURCES:
                st = self.stats(key, s, today)
                if not st: continue
                use = "learning" if st["n"] < MIN_N else ("dropped" if best is not None and st["mae"] > DROP * max(best, 0.5) else "weighted")
                row["sources"][s] = {**st, "use": use}
            out.append(row)
        return out
