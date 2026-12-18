"""Scheduled and filed catalysts for stocks, read only: the next earnings date and the company's recent SEC 8-K filings.

Insider buying: officers and directors must report their trades in their own company's stock to the SEC on Form 4 within two
business days. Open-market purchases (transaction code P) are the informative ones, since insiders sell for many routine reasons
but buy for one; several insiders buying at once (a cluster) is the stronger signal. Sales are left out. Each Form 4 is read once
and kept.

Earnings dates come from Finnhub's free earnings calendar and need the FINNHUB_API_KEY variable (a free key); without it they are skipped.
8-K filings come from the SEC's public EDGAR data (free, no key). The SEC asks every program to say who it is in the User-Agent,
with a contact email: set SEC_USER_AGENT (for example "Echelon 21 paperdesk you@example.com"); WATCH_USER_AGENT is used if that is missing.
The SEC allows 10 requests a second; this asks for far less, from a cache. Crypto, currencies and index funds get nothing here.
"""
import threading
import clock
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone

import news as news_mod

TICKERS = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS = "https://data.sec.gov/submissions/CIK{:010d}.json"
FINNHUB = "https://finnhub.io/api/v1/calendar/earnings"
RECS = "https://finnhub.io/api/v1/stock/recommendation"
GRADES = "https://finnhub.io/api/v1/stock/upgrade-downgrade"
RECS_EVERY, GRADES_EVERY, GRADE_DAYS = 12 * 3600, 3 * 3600, 7
EARN_EVERY, FILE_EVERY, MAP_EVERY = 6 * 3600, 1800, 86400
FILED_DAYS, EARN_DAYS = 3, 14
INSIDER_DAYS, INSIDER_MAX = 30, 15         # Form 4s looked at per company: the last 30 days, at most 15
CLUSTER_PEOPLE, CLUSTER_USD = 2, 1_000_000 # a cluster: this many different insiders buying, or this much in total
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"
ITEMS = {"1.01": "signed a major agreement", "1.02": "ended a major agreement", "1.03": "bankruptcy", "2.01": "completed an acquisition or sale",
         "2.02": "results of operations (earnings)", "2.03": "took on major debt", "2.05": "restructuring or layoffs", "2.06": "an impairment",
         "3.01": "a delisting notice", "3.02": "sold unregistered shares", "4.01": "changed auditors", "4.02": "says earlier financial statements can't be relied on",
         "5.01": "a change in control", "5.02": "a director or officer change", "5.07": "a shareholder vote", "7.01": "a disclosure to investors",
         "8.01": "other events"}


# Sector leaders whose results tend to move the others in the group the next session. A stock in a group hears when another member reports.
PEERS = {
    "chips": ["NVDA", "AMD", "MU", "AVGO", "INTC", "QCOM", "TSM", "ASML", "AMAT", "LRCX", "KLAC", "MRVL", "ARM", "SMCI", "TXN"],
    "big tech": ["AAPL", "MSFT", "GOOGL", "GOOG", "AMZN", "META", "NFLX"],
    "software": ["MSFT", "ORCL", "CRM", "ADBE", "NOW", "SNOW", "PLTR", "INTU", "WDAY"],
    "banks": ["JPM", "BAC", "C", "WFC", "GS", "MS", "SCHW"],
    "autos and EVs": ["TSLA", "GM", "F", "RIVN", "LCID", "STLA", "TM"],
    "retail": ["WMT", "TGT", "COST", "HD", "LOW", "AMZN", "DG", "DLTR", "BBY"],
    "social and streaming": ["META", "NFLX", "SNAP", "PINS", "DIS", "ROKU", "SPOT"],
    "oil": ["XOM", "CVX", "COP", "OXY", "SLB", "HAL"],
    "drug makers": ["LLY", "NVO", "PFE", "MRK", "JNJ", "ABBV", "BMY", "AMGN"],
    "health insurers": ["UNH", "ELV", "CI", "HUM", "CVS", "CNC", "MOH"],
    "airlines": ["DAL", "UAL", "AAL", "LUV", "ALK"],
    "payments": ["V", "MA", "PYPL", "AXP", "COF", "SQ", "XYZ"],
    "crypto stocks": ["COIN", "MSTR", "HOOD", "MARA", "RIOT"],
}
LEADERS = {s for g in PEERS.values() for s in g}
WHEN = {"bmo": "before the open", "amc": "after the close", "dmh": "during market hours"}


def is_stock(sym):
    return "/" not in sym and not news_mod.is_fx(sym) and sym not in news_mod.INDEX_FUNDS


def day(ts): return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")



def last_trading_day(day):
    """The weekday before a New York date (YYYY-MM-DD): Friday for a Monday. Market holidays are not skipped."""
    d = date.fromisoformat(day) - timedelta(days=1)
    while d.weekday() >= 5: d -= timedelta(days=1)
    return d.isoformat()

class Catalysts:
    def __init__(self, get_json, env, now=time.time, log=print, get_raw=None):
        self.get_json, self.env, self.now, self.log = get_json, env, now, log
        self.get_raw = get_raw          # (url, headers) -> bytes, for Form 4 XML; None turns insider buying off
        self.grades_off = False         # set when Finnhub refuses upgrades/downgrades (a paid feature)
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

    def leaders_reporting(self):
        """{symbol: (New York date, hour)} for sector leaders reporting from the last trading day to tomorrow, from one call for the
        whole market. The last trading day is in so a report after its close shows on the day the market reacts."""
        key = self.env.get("FINNHUB_API_KEY")
        if not key: return None
        def get():
            now = self.now()
            q = f"?from={clock.day(now - 4 * 86400)}&to={clock.day(now + 86400)}"
            rows = (self.get_json(FINNHUB + q, None, {"X-Finnhub-Token": key}) or {}).get("earningsCalendar") or []
            return {r["symbol"]: (r["date"], r.get("hour", "")) for r in rows if r.get("symbol") in LEADERS and r.get("date")}
        return self.cached(("peers",), EARN_EVERY, get)

    def peer_note(self, sym):
        """'Peer earnings: MU (chips) reports today after the close …' when another leader in sym's group reports today or tomorrow, else ''."""
        groups = [g for g, members in PEERS.items() if sym in members]
        if not groups: return ""
        got = self.leaders_reporting() or {}
        today = clock.day(self.now())
        prev = last_trading_day(today)
        seen, out = set(), []
        for g in groups:
            for peer in PEERS[g]:
                if peer == sym or peer in seen or peer not in got: continue
                d, hour = got[peer]
                if d < today:
                    if d == prev and hour == "amc":   # reported after the last close: today is the day its peers react
                        seen.add(peer)
                        out.append(f"{peer} ({g}) reported after the close {'yesterday' if (date.fromisoformat(today) - date.fromisoformat(d)).days == 1 else 'on ' + date.fromisoformat(d).strftime('%A')}, so today is the reaction day")
                    continue
                seen.add(peer)
                out.append(f"{peer} ({g}) reports {'today' if d == today else 'tomorrow'} {WHEN.get(hour, '(time not given)')}".rstrip())
        if not out: return ""
        return ("Peer earnings: " + "; ".join(out[:4]) + f". A sector leader's results often move its peers too, so holding {sym} through them is partly a gamble on news that isn't {sym}'s own")

    # --- analysts (Finnhub) ---
    def analysts(self, sym):
        """The two latest monthly recommendation counts, newest first, or None."""
        key = self.env.get("FINNHUB_API_KEY")
        if not key: return None
        def get():
            rows = self.get_json(RECS + f"?symbol={sym}", None, {"X-Finnhub-Token": key}) or []
            return sorted((r for r in rows if isinstance(r, dict) and r.get("period")), key=lambda r: r["period"], reverse=True)[:2]
        return self.cached(("recs", sym), RECS_EVERY, get)

    def grades(self, sym):
        """Upgrades and downgrades in the last GRADE_DAYS, or None. If Finnhub refuses (a paid feature), it is not asked again."""
        key = self.env.get("FINNHUB_API_KEY")
        if not key or self.grades_off: return None
        def get():
            now = self.now()
            try:
                rows = self.get_json(GRADES + f"?symbol={sym}&from={day(now - GRADE_DAYS * 86400)}&to={day(now)}", None, {"X-Finnhub-Token": key})
            except Exception as e:
                if getattr(e, "code", None) in (401, 403):
                    self.grades_off = True; self.log("Catalyst note: Finnhub's upgrades and downgrades need a paid plan; using recommendation counts only.")
                    return None
                raise
            if isinstance(rows, dict) and rows.get("error"):
                self.grades_off = True; self.log(f"Catalyst note: Finnhub upgrades and downgrades unavailable ({str(rows["error"])[:80]}).")
                return None
            return [r for r in (rows or []) if isinstance(r, dict)][:5]
        return self.cached(("grades", sym), GRADES_EVERY, get)

    def analyst_note(self, sym):
        parts = []
        try: recs = self.analysts(sym)
        except Exception: recs = None
        if recs:
            r = recs[0]
            buy, hold, sell = (r.get("strongBuy", 0) or 0) + (r.get("buy", 0) or 0), r.get("hold", 0) or 0, (r.get("sell", 0) or 0) + (r.get("strongSell", 0) or 0)
            text = f"Analysts ({str(r['period'])[:7]}): {buy} buy ({r.get('strongBuy', 0) or 0} strong), {hold} hold, {sell} sell"
            if len(recs) > 1:
                p = recs[1]
                pb, ph, ps = (p.get("strongBuy", 0) or 0) + (p.get("buy", 0) or 0), p.get("hold", 0) or 0, (p.get("sell", 0) or 0) + (p.get("strongSell", 0) or 0)
                text += f"; the month before {pb} buy, {ph} hold, {ps} sell"
            parts.append(text)
        try: g = self.grades(sym)
        except Exception: g = None
        if g:
            words = {"up": "upgraded", "down": "downgraded", "init": "started coverage", "main": "kept", "reit": "reiterated"}
            parts.append("This week: " + "; ".join(f"{str(x.get('company', 'an analyst'))[:30]} {words.get(x.get('action'), str(x.get('action', '')))}"
                                                   + (f" from {x['fromGrade']}" if x.get("fromGrade") and x.get("action") in ("up", "down") else "")
                                                   + (f" to {x['toGrade']}" if x.get("toGrade") else "") for x in g[:3]))
        return ". ".join(parts)

    # --- SEC filings ---
    def cik(self, sym):
        m = self.cached(("tickers",), MAP_EVERY, lambda: {str(v["ticker"]).upper(): int(v["cik_str"]) for v in self.get_json(TICKERS, None, self.ua()).values()})
        return (m or {}).get(sym.upper().replace(".", "-"))

    def recent(self, sym):
        """The company's recent filings from EDGAR, as parallel lists, cached half an hour."""
        cik = self.cik(sym)
        if not cik: return None
        return self.cached(("filings", sym), FILE_EVERY, lambda: (self.get_json(SUBMISSIONS.format(cik), None, self.ua()) or {}).get("filings", {}).get("recent", {}))

    def filings(self, sym):
        rec = self.recent(sym)
        if rec is None: return None
        out = []
        for form, date, items in zip(rec.get("form", []), rec.get("filingDate", []), rec.get("items", [])):
            if form in ("8-K", "8-K/A"): out.append({"date": date, "items": [i.strip() for i in str(items).split(",") if i.strip()]})
            if len(out) >= 10: break
        return out

    # --- insider buying (Form 4) ---
    def form4(self, cik, acc, doc):
        """Open-market purchases in one Form 4: [{name, title, date, shares, price, usd}]. Read once, then kept."""
        key = ("form4", acc)
        with self.lock: hit = self.cache.get(key)
        if hit: return hit[1]
        url = ARCHIVE.format(cik=cik, acc=acc.replace("-", ""), doc=str(doc).split("/")[-1])   # the raw XML, not the styled copy
        raw = self.get_raw(url, self.ua())
        out = parse_form4(raw)
        with self.lock:
            self.cache[key] = (self.now(), out)
            old = [k for k in self.cache if k[0] == "form4"]
            for k in old[:-2000]: self.cache.pop(k, None)
        return out

    def insiders(self, sym):
        """{buys: [...], people, usd, cluster} for the last INSIDER_DAYS, or None when it cannot be read."""
        if not is_stock(sym): return None
        rec, cik = self.recent(sym), self.cik(sym)
        if rec is None or not cik or not self.get_raw: return None
        cutoff = (datetime.fromtimestamp(self.now(), timezone.utc) - timedelta(days=INSIDER_DAYS)).strftime("%Y-%m-%d")
        buys, seen = [], 0
        for form, date, acc, doc in zip(rec.get("form", []), rec.get("filingDate", []), rec.get("accessionNumber", []), rec.get("primaryDocument", [])):
            if date < cutoff or seen >= INSIDER_MAX: break
            if form != "4": continue
            seen += 1
            try: buys += self.form4(cik, acc, doc)
            except Exception as e:
                if ("form4", sym) not in self.warned: self.warned.add(("form4", sym)); self.log(f"Catalyst problem: Form 4 for {sym}: {type(e).__name__} {e}")
        people = {b["name"] for b in buys}
        usd = sum(b["usd"] for b in buys)
        return {"buys": buys, "people": len(people), "usd": usd, "cluster": len(people) >= CLUSTER_PEOPLE or usd >= CLUSTER_USD}

    def insider_note(self, sym):
        try: i = self.insiders(sym)
        except Exception: return ""
        if not i: return ""
        if not i["buys"]: return f"no insider purchases reported in the last {INSIDER_DAYS} days"
        by = {}
        for b in i["buys"]:
            k = (b["name"], b["title"]); by[k] = by.get(k, 0) + b["usd"]
        top = sorted(by.items(), key=lambda kv: -kv[1])[:3]
        return (("Insider buying cluster" if i["cluster"] else "Insider buying") + f" (SEC Form 4, last {INSIDER_DAYS} days): {i['people']} insider"
                + ("s" if i["people"] != 1 else "") + f" bought {money(i['usd'])} on the open market: "
                + ", ".join(f"{t + ' ' if t else ''}{n.title()} {money(v)}" for (n, t), v in top))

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
        note = self.peer_note(sym)
        if note: parts.append(note)
        f = self.filings(sym)
        if f is not None:
            cutoff = (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=FILED_DAYS)).strftime("%Y-%m-%d")
            recent = [x for x in f if x["date"] >= cutoff]
            if recent:
                parts.append(f"SEC 8-K filings in the last {FILED_DAYS} days: " + "; ".join(
                    f"{x['date'][5:]}: " + (", ".join(ITEMS.get(i, "item " + i) for i in x["items"] if i != "9.01") or "exhibits only") for x in recent[:4]))
            else:
                parts.append(f"no SEC 8-K filings in the last {FILED_DAYS} days")
        note = self.insider_note(sym)
        if note: parts.append(note)
        note = self.analyst_note(sym)
        if note: parts.append(note)
        return (". ".join(parts) + ".") if parts else ""


def money(v):
    return f"${v / 1e6:.1f}M" if v >= 1e6 else f"${v / 1e3:.0f}k" if v >= 1e3 else f"${v:.0f}"


def parse_form4(raw):
    """Open-market purchases (code P, shares acquired) from a Form 4's XML."""
    if isinstance(raw, bytes): raw = raw.decode("utf-8", "replace")
    root = ET.fromstring(raw)
    txt = lambda node, path: (node.findtext(path) or "").strip() if node is not None else ""
    owners = root.findall("reportingOwner")
    name = " & ".join(txt(o, "reportingOwnerId/rptOwnerName") for o in owners if txt(o, "reportingOwnerId/rptOwnerName"))[:80]
    rel = owners[0].find("reportingOwnerRelationship") if owners else None
    title = txt(rel, "officerTitle") or ("Director" if txt(rel, "isDirector") in ("1", "true") else "10% owner" if txt(rel, "isTenPercentOwner") in ("1", "true") else "")
    out = []
    for t in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        if txt(t, "transactionCoding/transactionCode") != "P" or txt(t, "transactionAmounts/transactionAcquiredDisposedCode/value") != "A": continue
        try:
            shares, price = float(txt(t, "transactionAmounts/transactionShares/value")), float(txt(t, "transactionAmounts/transactionPricePerShare/value") or 0)
        except ValueError:
            continue
        if shares <= 0 or price <= 0: continue
        out.append({"name": name or "an insider", "title": title[:40], "date": txt(t, "transactionDate/value"), "shares": shares, "price": price, "usd": shares * price})
    return out
