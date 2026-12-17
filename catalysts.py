"""Scheduled and filed catalysts for stocks, read only: the next earnings date and the company's recent SEC 8-K filings.

Earnings dates come from Finnhub's free earnings calendar and need the FINNHUB_API_KEY variable (a free key); without it they are skipped.
8-K filings come from the SEC's public EDGAR data (free, no key). The SEC asks every program to say who it is in the User-Agent,
with a contact email: set SEC_USER_AGENT (for example "Echelon 21 paperdesk you@example.com"); WATCH_USER_AGENT is used if that is missing.
The SEC allows 10 requests a second; this asks for far less, from a cache. Crypto, currencies and index funds get nothing here.
"""
import threading
import time
from datetime import datetime, timedelta, timezone

import news as news_mod

TICKERS = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS = "https://data.sec.gov/submissions/CIK{:010d}.json"
FINNHUB = "https://finnhub.io/api/v1/calendar/earnings"
EARN_EVERY, FILE_EVERY, MAP_EVERY = 6 * 3600, 1800, 86400
FILED_DAYS, EARN_DAYS = 3, 14
ITEMS = {"1.01": "signed a major agreement", "1.02": "ended a major agreement", "1.03": "bankruptcy", "2.01": "completed an acquisition or sale",
         "2.02": "results of operations (earnings)", "2.03": "took on major debt", "2.05": "restructuring or layoffs", "2.06": "an impairment",
         "3.01": "a delisting notice", "3.02": "sold unregistered shares", "4.01": "changed auditors", "4.02": "says earlier financial statements can't be relied on",
         "5.01": "a change in control", "5.02": "a director or officer change", "5.07": "a shareholder vote", "7.01": "a disclosure to investors",
         "8.01": "other events"}


def is_stock(sym):
    return "/" not in sym and not news_mod.is_fx(sym) and sym not in news_mod.INDEX_FUNDS


def day(ts): return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


class Catalysts:
    def __init__(self, get_json, env, now=time.time, log=print):
        self.get_json, self.env, self.now, self.log = get_json, env, now, log
        self.cache, self.lock, self.warned = {}, threading.Lock(), set()

    def ua(self):
        return {"User-Agent": self.env.get("SEC_USER_AGENT") or self.env.get("WATCH_USER_AGENT") or "paperdesk personal research tool"}

    def cached(self, key, every, fn):
        now = self.now()
        with self.lock: hit = self.cache.get(key)
        if hit and now - hit[0] < every: return hit[1]
        try:
            val = fn(); self.warned.discard(key[0])
        except Exception as e:
            if key[0] not in self.warned: self.warned.add(key[0]); self.log(f"Catalyst problem: {key[0]}: {type(e).__name__} {e}")
            val = hit[1] if hit else None
        with self.lock: self.cache[key] = (now, val)
        return val

    # --- earnings ---
    def earnings(self, sym):
        key = self.env.get("FINNHUB_API_KEY")
        if not key: return None
        def get():
            now = self.now()
            q = f"?from={day(now)}&to={day(now + EARN_DAYS * 86400)}&symbol={sym}"
            rows = (self.get_json(FINNHUB + q, None, {"X-Finnhub-Token": key}) or {}).get("earningsCalendar") or []
            rows = sorted((r for r in rows if r.get("symbol") == sym and r.get("date")), key=lambda r: r["date"])
            return rows[0] if rows else {}
        return self.cached(("earnings", sym), EARN_EVERY, get)

    # --- SEC filings ---
    def cik(self, sym):
        m = self.cached(("tickers",), MAP_EVERY, lambda: {str(v["ticker"]).upper(): int(v["cik_str"]) for v in self.get_json(TICKERS, None, self.ua()).values()})
        return (m or {}).get(sym.upper().replace(".", "-"))

    def filings(self, sym):
        cik = self.cik(sym)
        if not cik: return None
        def get():
            rec = (self.get_json(SUBMISSIONS.format(cik), None, self.ua()) or {}).get("filings", {}).get("recent", {})
            out = []
            for form, date, items in zip(rec.get("form", []), rec.get("filingDate", []), rec.get("items", [])):
                if form in ("8-K", "8-K/A"): out.append({"date": date, "items": [i.strip() for i in str(items).split(",") if i.strip()]})
                if len(out) >= 10: break
            return out
        return self.cached(("filings", sym), FILE_EVERY, get)

    # --- the line the team reads ---
    def line(self, sym):
        if not is_stock(sym): return ""
        now, parts = self.now(), []
        e = self.earnings(sym)
        if e:
            d = datetime.strptime(e["date"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            days = (d.date() - datetime.fromtimestamp(now, timezone.utc).date()).days
            when = {"bmo": "before the open", "amc": "after the close", "dmh": "during market hours"}.get(e.get("hour", ""), "time not given")
            parts.append(f"Earnings: {sym} reports {'today' if days == 0 else 'tomorrow' if days == 1 else f'in {days} days'} ({d.strftime('%b %d')}, {when})"
                         + (". Expect a big move either way; holding through it is a gamble" if days <= 1 else ""))
        elif e == {}:
            parts.append(f"Earnings: none scheduled for {sym} in the next {EARN_DAYS} days")
        f = self.filings(sym)
        if f is not None:
            cutoff = (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=FILED_DAYS)).strftime("%Y-%m-%d")
            recent = [x for x in f if x["date"] >= cutoff]
            if recent:
                parts.append(f"SEC 8-K filings in the last {FILED_DAYS} days: " + "; ".join(
                    f"{x['date'][5:]}: " + (", ".join(ITEMS.get(i, "item " + i) for i in x["items"] if i != "9.01") or "exhibits only") for x in recent[:4]))
            else:
                parts.append(f"no SEC 8-K filings in the last {FILED_DAYS} days")
        return (". ".join(parts) + ".") if parts else ""
