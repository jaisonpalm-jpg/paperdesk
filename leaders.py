"""Top traders from Hyperliquid's public leaderboard file. Read only: nothing here can place an order.

The file is large (about 40 MB, tens of thousands of traders), so it is read in chunks, one trader at a time, keeping only a short list
of candidates. The result is saved to disk and refreshed in the background every few hours.
"""
import codecs
import json
import threading
import time
import urllib.request

URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
MAX_BYTES = 150_000_000
REFRESH = 6 * 3600
KEEP = 15
MIN_ACCOUNT = 50_000      # dollars in the account: tiny accounts with lucky weeks are noise
MIN_MONTH_PNL = 10_000
MIN_ALL_PNL = 50_000      # profitable over its whole life too, not just one good month
MIN_VOLUME = 1_000_000    # traded real size this month


def num(x):
    try:
        v = float(x)
        return v if v == v and abs(v) != float("inf") else 0.0
    except (TypeError, ValueError):
        return 0.0


def stream_http(url=URL):
    """Yield the file as text, in chunks. Stops if it is much bigger than expected."""
    req = urllib.request.Request(url, headers={"User-Agent": "paperdesk"})
    dec, got = codecs.getincrementaldecoder("utf-8")("replace"), 0
    with urllib.request.urlopen(req, timeout=120) as r:
        while True:
            b = r.read(1 << 20)
            if not b: break
            got += len(b)
            if got > MAX_BYTES: raise ValueError("The leaderboard file is far bigger than expected.")
            yield dec.decode(b)
    yield dec.decode(b"", final=True)


def rows_of(chunks):
    """Yield each trader object from the leaderboard text without holding the whole file in memory."""
    buf, started, dec = "", False, json.JSONDecoder()
    for chunk in chunks:
        buf += chunk
        if not started:
            i = buf.find('"leaderboardRows"')
            if i < 0:
                buf = buf[-40:]
                continue
            j = buf.find("[", i)
            if j < 0:
                buf = buf[i:]
                continue
            buf, started = buf[j + 1:], True
        while True:
            buf = buf.lstrip(" \r\n\t,")
            if buf.startswith("]"): return
            if not buf.startswith("{"):
                if buf: raise ValueError("The leaderboard file has an unexpected shape.")
                break
            try:
                obj, end = dec.raw_decode(buf)
            except ValueError:
                break  # the object is cut off by the end of this chunk: read more
            yield obj
            buf = buf[end:]
    if not started: raise ValueError("The leaderboard file has no trader list.")


def windows(row):
    out = {}
    for item in row.get("windowPerformances") or []:
        try:
            name, v = item
            out[name] = {"pnl": num(v.get("pnl")), "roi": num(v.get("roi")), "vlm": num(v.get("vlm"))}
        except (TypeError, ValueError, AttributeError):
            continue
    return out


def candidate(row):
    """A short summary of a trader if they pass the filters, else None."""
    addr, w = str(row.get("ethAddress") or "").lower(), windows(row)
    value = num(row.get("accountValue"))
    month, week, allt = w.get("month"), w.get("week"), w.get("allTime")
    if not (len(addr) == 42 and addr.startswith("0x") and month and allt and week): return None
    if value < MIN_ACCOUNT or month["pnl"] < MIN_MONTH_PNL or allt["pnl"] < MIN_ALL_PNL or month["vlm"] < MIN_VOLUME: return None
    name = str(row.get("displayName") or "").strip()[:30]
    return {"address": addr, "name": name, "value": value, "month": month, "week": week, "all": allt}


def top(chunks, n=KEEP):
    """The n best traders by this month's return among those who pass the filters."""
    best = []
    for row in rows_of(chunks):
        c = candidate(row)
        if not c: continue
        best.append(c)
        if len(best) > n * 8:
            best.sort(key=lambda x: -x["month"]["roi"]); del best[n * 2:]
    best.sort(key=lambda x: -x["month"]["roi"])
    return best[:n]


class Leaders:
    def __init__(self, path, stream=stream_http, now=time.time, log=print):
        self.path, self.stream, self.now, self.log = path, stream, now, log
        self.lock = threading.Lock()
        self.running = False
        self.error = ""

    def saved(self):
        try:
            with open(self.path) as f: d = json.load(f)
            return d if isinstance(d.get("rows"), list) else {"at": 0, "rows": []}
        except (OSError, ValueError, AttributeError):
            return {"at": 0, "rows": []}

    def snapshot(self):
        """What the page shows. Starts a background refresh if the saved list is old."""
        d = self.saved()
        if self.now() - d.get("at", 0) > REFRESH: self.refresh()
        with self.lock:
            return {"rows": d["rows"], "at": d.get("at", 0), "busy": self.running, "error": self.error}

    def refresh(self, wait=False):
        with self.lock:
            if self.running: return None
            if self.error and self.now() - self.failed < 600: return None  # don't hammer after a failure
            self.running = True
        t = threading.Thread(target=self.run, daemon=True)
        t.start()
        if wait: t.join()
        return t

    failed = 0

    def run(self):
        try:
            rows = top(self.stream())
            import os
            tmp = str(self.path) + ".tmp"
            with open(tmp, "w") as f: json.dump({"at": self.now(), "rows": rows}, f)
            os.replace(tmp, self.path)
            with self.lock: self.error = ""
        except Exception as e:
            self.log("Leaderboard problem:", type(e).__name__, e, flush=True)
            with self.lock: self.error, self.failed = "Could not load the leaderboard right now. It will try again.", self.now()
        finally:
            with self.lock: self.running = False
