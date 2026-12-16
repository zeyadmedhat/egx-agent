"""Mubasher's whole-market lists, from its new site's data feed (Dec 2026, read through data/news.py api): insiders'
trades, each company's results, the exchange's company announcements, brokers' fair values, buyers against sellers
in each stock (the money that bought at the asking price against the money that sold at the bid), the weekly list
of stocks open to short selling, and a stock's daily prices when TradingView misses them. The site shows them; the
signals don't use them."""
from __future__ import annotations

import html
import json
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from .. import db
from .news import API, API_HEADERS, Fetcher, api

SLOW_EVERY = timedelta(hours=3)   # the lists that change a few times a day are read at most this often
FIRST_PAGES = 10                  # how far back an empty table reads (about 5 months of insiders' trades)
PAGES = 2                         # later: the newest pages, while every row on one is new
BIG = 200                         # rows a page: insiders' trades, results
FV_PAGE = 50                      # fair values a page (the most it gives)
FV_DAYS = 548                     # brokers' fair values older than 18 months aren't kept
ANN_PAGE = 10                     # announcements come 10 a page
BACKFILL = 8                      # stocks a run gets 60 days of buyers and sellers for, until each has them
BACKFILL_DAYS = 60
SHORT_WORD = "الشورت سيلينج"      # the weekly headline: "EGX names N securities allowed short selling from …"

AR_MONTHS = {"يناير": 1, "فبراير": 2, "مارس": 3, "أبريل": 4, "ابريل": 4, "مايو": 5, "يونيو": 6, "يوليو": 7,
             "أغسطس": 8, "اغسطس": 8, "سبتمبر": 9, "أكتوبر": 10, "اكتوبر": 10, "نوفمبر": 11, "ديسمبر": 12}
_AR = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ى": "ي", "ؤ": "و", "ئ": "ي"})
_DROP = re.compile(r"^(شركه|بنك|مجموعه)")
_ANN_SYM = re.compile(r"\(([A-Z0-9]+)\.CA\)")
_HREF = re.compile(r'href="([^"]+)"')


def _day(t: float) -> str:
    """A feed time (seconds or milliseconds, midnight UTC of the day) as YYYY-MM-DD."""
    return datetime.fromtimestamp(t / 1000 if t > 1e11 else t, timezone.utc).date().isoformat()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _has(conn: sqlite3.Connection, table: str, where: str, *args) -> bool:
    return conn.execute(f"SELECT 1 FROM {table} WHERE {where} LIMIT 1", args).fetchone() is not None


def _pages(f: Fetcher, path: str, key: str, pages: int, stop, **params) -> list[dict]:
    """The rows of a list's newest pages, down to a page with a row already stored (stop(row)) or the last one."""
    out = []
    for page in range(pages):
        data = api(f, path, page=page, **params) or {}
        rows = data.get(key) or []
        out += rows
        if len(rows) < params.get("size", 1) or data.get("isLast") or any(stop(r) for r in rows):
            break
    return out


def insiders(conn: sqlite3.Connection, f: Fetcher) -> int:
    """Board members' and other insiders' trades the exchange published (the trader is rarely named)."""
    pages = PAGES if _has(conn, "insider_trades", "1") else FIRST_PAGES
    rows = _pages(f, "tadawuly/countries/insider-trades", "rows", pages,
                  lambda r: _has(conn, "insider_trades", "id = ?", r.get("id")), size=BIG, desc="true")
    now = _now()
    vals = [(r["id"], r["symbol"], r["tradeDate"], r["type"].lower(), r.get("volume"), r.get("price"),
             None if r.get("trader") in (None, "", "Undisclosed") else r["trader"], now)
            for r in rows if r.get("type") in ("Buy", "Sell") and r.get("symbol") and "_" not in r["symbol"]
            and r.get("tradeDate") and r.get("id")]
    return conn.executemany("INSERT OR IGNORE INTO insider_trades VALUES (?,?,?,?,?,?,?,?)", vals).rowcount


def results(conn: sqlite3.Connection, f: Fetcher) -> int:
    """Each company's results the day they're announced: the profit, the same period a year before, the change."""
    pages = PAGES if _has(conn, "company_results", "1") else FIRST_PAGES
    rows = _pages(f, "tadawuly/countries/earnings", "rows", pages,
                  lambda r: _has(conn, "company_results", "id = ?", r.get("announcementId")),
                  size=BIG, sort="announcedDate", desc="true")
    now = _now()
    vals = [(r["announcementId"], r["symbol"], r["announcedDate"], r.get("earningsYear"), r.get("periodDescription") or "",
             r.get("announcementType") or "", r.get("statementType") or "", r.get("announcedValue"),
             r.get("comparedValue"), None if r.get("percentChange") is None else r["percentChange"] / 100,
             r.get("ttmPe"), now)
            for r in rows if r.get("announcementId") and r.get("symbol") and r.get("announcedDate")]
    return conn.executemany("INSERT OR IGNORE INTO company_results VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", vals).rowcount


def title(rest: str) -> str:
    """What a filing is about, from the part of its headline after the company: "- Release Regarding the Purchase of
    Treasury Stocks" → "Purchase of Treasury Stocks"."""
    rest = re.sub(r"^[\s\-–:]+", "", rest)
    rest = re.sub(r"^(release\s+)?(regarding|concerning|about|on)\s+(the\s+)?", "", rest, flags=re.I).strip()
    return rest[:1].upper() + rest[1:]


def announcements(conn: sqlite3.Connection, f: Fetcher) -> int:
    """The companies' own filings to the exchange, as Mubasher lists them (each links to the filing)."""
    pages = PAGES * 3 if _has(conn, "announcements", "1") else FIRST_PAGES
    rows = _pages(f, "news/announcements", "content", pages,
                  lambda r: _has(conn, "announcements", "id = ?", int(r.get("id") or 0)), size=ANN_PAGE)
    now, vals = _now(), []
    for r in rows:
        m = _ANN_SYM.search(r.get("headline") or "")
        if not (m and r.get("id") and r.get("dateTime")):
            continue
        rest = title(r["headline"][m.end():])
        href = _HREF.search(r.get("description") or "")
        vals.append((int(r["id"]), m[1], datetime.strptime(r["dateTime"], "%d-%b-%Y %H:%M").isoformat(timespec="minutes"),
                     rest or r["headline"], html.unescape(href[1]) if href else "", now))
    return conn.executemany("INSERT OR IGNORE INTO announcements VALUES (?,?,?,?,?,?)", vals).rowcount


def fair_values(conn: sqlite3.Connection, f: Fetcher) -> int:
    """Brokers' fair values and ratings (Mubasher Trade, Beltone, HSBC, …), the last 18 months."""
    cutoff = (date.today() - timedelta(days=FV_DAYS)).isoformat()

    def released(r) -> str:
        try:
            return datetime.strptime(r.get("releasedAt") or "", "%d %B %Y").date().isoformat()
        except ValueError:
            return ""
    pages = PAGES if _has(conn, "fair_values", "1") else FIRST_PAGES
    rows = _pages(f, "tadawuly/countries/fair-values", "rows", pages, lambda r: released(r) < cutoff or _has(
        conn, "fair_values", "symbol = ? AND source = ? AND released = ?", r.get("symbol"), r.get("source"), released(r)),
        size=FV_PAGE)
    vals = [(r["symbol"], r["source"], released(r), r.get("value"), r.get("recommendation") or "")
            for r in rows if r.get("symbol") and r.get("source") and r.get("value") and released(r) >= cutoff]
    return conn.executemany("INSERT OR REPLACE INTO fair_values VALUES (?,?,?,?,?)", vals).rowcount


def buy_sell(conn: sqlite3.Connection, f: Fetcher) -> int:
    """Each stock's money that bought and money that sold in its latest session (so far, during one)."""
    vals = [(r["symbol"], _day(r["timestamp"]), r["inFlow"], r["outFlow"])
            for r in api(f, "analysis-tools/liquidity-monitor") or []
            if r.get("symbol") and "_" not in r["symbol"] and r.get("timestamp") and r.get("inFlow") is not None
            and r.get("outFlow") is not None]
    conn.executemany("INSERT OR REPLACE INTO buy_sell VALUES (?,?,?,?)", vals)
    return len(vals)


def chart(f: Fetcher, symbol: str) -> list[dict]:
    """A stock's daily bars since 2019 (prices, and the money that bought and sold each day)."""
    return api(f, "tadawuly/companyPrices/chartData", symbol=symbol) or []


def backfill(conn: sqlite3.Connection, f: Fetcher, n: int = BACKFILL) -> int:
    """60 days of buyers and sellers for a few stocks that don't have them yet (none once every stock has)."""
    today = date.today()
    since, week = (today - timedelta(days=BACKFILL_DAYS)).isoformat(), (today - timedelta(days=7)).isoformat()
    tried = json.loads(db.get_meta(conn, "buy_sell_tried") or "{}")
    todo = [s for (s,) in conn.execute(
        "SELECT symbol FROM stocks WHERE symbol IN (SELECT DISTINCT symbol FROM prices WHERE date >= "
        "date((SELECT MAX(date) FROM prices), '-30 days')) AND symbol NOT IN (SELECT symbol FROM buy_sell "
        "GROUP BY symbol HAVING COUNT(*) >= 20) ORDER BY symbol") if tried.get(s, "") < week][:n]
    added = 0
    for sym in todo:
        tried[sym] = today.isoformat()       # one Mubasher doesn't have waits a week
        try:
            bars = chart(f, sym)
        except Exception:
            continue
        added += conn.executemany("INSERT OR IGNORE INTO buy_sell VALUES (?,?,?,?)", [
            (sym, _day(b["time"]), b["cashInTurnover"], b["cashOutTurnover"]) for b in bars
            if b.get("time") and b.get("cashInTurnover") is not None and b.get("cashOutTurnover") is not None
            and _day(b["time"]) >= since]).rowcount
    db.set_meta(conn, "buy_sell_tried", json.dumps(tried))
    return added


def bars(f: Fetcher, symbol: str) -> pd.DataFrame | None:
    """A stock's daily candles from Mubasher, in prices.py's shape (its high and low can sit inside the open)."""
    rows = [{"date": _day(b["time"]), "open": b["open"], "high": b["highPrice"], "low": b["lowPrice"],
             "close": b["closePrice"], "volume": b.get("volume") or 0}
            for b in chart(f, symbol) if b.get("time") and b.get("closePrice")]
    if not rows:
        return None
    df = pd.DataFrame(rows).drop_duplicates("date", keep="last")
    df["open"] = df["open"].fillna(df["close"])
    df["high"] = df[["open", "high", "close"]].max(axis=1)
    df["low"] = df[["open", "low", "close"]].min(axis=1)
    return df.reset_index(drop=True)


def calendar(conn: sqlite3.Connection, f: Fetcher, symbol: str, company_id: int) -> int:
    """A company's calendar (shareholder meetings, dividend and record dates, ...): its newest 10 events, the coming
    ones first. Read with the stock's own news (data/news.py), by Mubasher's company id."""
    rows = (api(f, f"tadawuly/companyProfiles/{company_id}/calendarEvents", size=10, page=0, periodId=1) or {}).get("content") or []
    vals = []
    for e in rows:
        try:
            day = datetime.strptime(e.get("date") or "", "%d-%b-%Y").date().isoformat()
        except ValueError:
            continue
        vals.append((symbol, day, e.get("category") or "", e.get("title") or "", e.get("time") or "", e.get("location") or ""))
    return conn.executemany("INSERT OR IGNORE INTO company_events VALUES (?,?,?,?,?,?)", vals).rowcount


def norm(s: str) -> str:
    """An Arabic name squeezed for matching: no spaces, marks or punctuation, one form of each letter."""
    return re.sub(r"[^ء-يa-z0-9]", "", re.sub(r"[ً-ْـ]", "", s.lower()).translate(_AR))


def match(name: str, names: dict[str, str]) -> str | None:
    """The symbol for a company named in an article: its name, or a part of it, starting another's."""
    keys = sorted(names, key=len, reverse=True)
    for part in re.split(r"\s+-\s+|[()]", name):
        for p in dict.fromkeys((norm(part), _DROP.sub("", norm(part)))):
            if len(p) < 4:
                continue
            if p in names:
                return names[p]
            hit = next((names[k] for k in keys if len(k) >= 6 and (p.startswith(k) or k.startswith(p)
                                                                   or (len(k) >= 8 and k in p))), None)
            if hit:
                return hit
    return None


def short_list(conn: sqlite3.Connection, f: Fetcher) -> int:
    """The weekly list of stocks open to short selling, from Mubasher's article on it (stored once a week)."""
    row = conn.execute("SELECT id, published FROM news WHERE source = 'mubasher' AND title LIKE ? AND "
                       "(title LIKE '%تحدد%' OR title LIKE '%مسموح%') ORDER BY published DESC LIMIT 1",
                       (f"%{SHORT_WORD}%",)).fetchone()
    old = json.loads(db.get_meta(conn, "short_sell") or "{}")
    if not row or old.get("id") == row[0]:
        return 0
    r = f.get(f"{API}/news/detail/{row[0].split(':')[1]}", headers={**API_HEADERS, "Accept-Language": "ar"})
    r.raise_for_status()               # this one answers with the article itself, not the usual wrapper
    text = html.unescape(re.sub(r"<[^>]+>", " ", r.json().get("body") or "")).replace("​", " ").replace("\xa0", " ")
    items = [n for _, n in re.findall(r"(?:^|\s)(\d{1,3})\s*[.\-]\s*(.+?)(?=\s+\d{1,3}\s*[.\-]\s|$)", text)]
    names = {norm(n): s for s, n in conn.execute("SELECT symbol, name_ar FROM stocks WHERE name_ar IS NOT NULL")}
    for x in api(f, "tadawuly/lookup/companyProfiles", "ar", page=0, size=1000) or []:
        if x.get("symbol") and x.get("companyName"):
            names.setdefault(norm(x["companyName"]), x["symbol"].split("_")[0])
    symbols = sorted({s for s in (match(n, names) for n in items) if s})
    m = re.search(r"الموافق\s+(\d{1,2})\s+(\S+)\s+(\d{4})", text)
    start = (date(int(m[3]), AR_MONTHS[m[2]], int(m[1])).isoformat() if m and m[2] in AR_MONTHS
             else row[1][:10])
    db.set_meta(conn, "short_sell", json.dumps({"id": row[0], "from": start, "listed": len(items), "symbols": symbols}))
    return len(symbols)


SLOW = {"Mubasher insider trades": insiders, "Mubasher results": results, "Mubasher announcements": announcements,
        "Mubasher fair values": fair_values, "Mubasher short-selling list": short_list}


def slow_due(conn: sqlite3.Connection) -> bool:
    at = db.get_meta(conn, "mubasher_lists")
    return not at or datetime.now() - datetime.fromisoformat(at) >= SLOW_EVERY


def slow_done(conn: sqlite3.Connection) -> None:
    db.set_meta(conn, "mubasher_lists", _now())


# ------------------------------------------------------------------ what the site shows
def _rows(conn: sqlite3.Connection, sql: str, *args) -> list[dict]:
    cur = conn.execute(sql, args)
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur]


def short_sell(conn: sqlite3.Connection) -> dict:
    """This week's short-selling list: {from, listed, symbols}, or {}."""
    return json.loads(db.get_meta(conn, "short_sell") or "{}")


def best_results(rows: list[dict]) -> list[dict]:
    """One line per company and period: the group's figures (consolidated) over the parent company's alone."""
    seen, out = set(), []
    for r in sorted(rows, key=lambda r: r["statement"] != "Consolidated"):
        key = (r["symbol"], r["year"], r["period"])
        if key not in seen:
            seen.add(key)
            out.append(r)
    return sorted(out, key=lambda r: r["announced"], reverse=True)


RESULT_COLS = "symbol, announced, year, period, audited, statement, profit, before, change, pe"


def for_stock(conn: sqlite3.Connection, symbol: str) -> dict:
    """The stock page's Mubasher cards: buyers and sellers (20 sessions), insiders' trades, announcements and the
    company's calendar (a year, and what's coming), the latest results, brokers' fair values (each broker's latest),
    and whether it can be short sold."""
    year = (date.today() - timedelta(days=365)).isoformat()
    fv = _rows(conn, "SELECT source, released, value, rating FROM fair_values WHERE symbol = ? AND released >= ? "
               "ORDER BY released DESC", symbol, (date.today() - timedelta(days=FV_DAYS)).isoformat())
    ss = short_sell(conn)
    out = {
        "buy_sell": _rows(conn, "SELECT date, buy, sell FROM (SELECT * FROM buy_sell WHERE symbol = ? "
                          "ORDER BY date DESC LIMIT 20) ORDER BY date", symbol),
        "insiders": _rows(conn, "SELECT date, side, shares, price, who FROM insider_trades WHERE symbol = ? AND "
                          "date >= ? ORDER BY date DESC, id DESC LIMIT 20", symbol, year),
        "results": best_results(_rows(conn, f"SELECT {RESULT_COLS} FROM company_results WHERE symbol = ? "
                                      "ORDER BY announced DESC LIMIT 12", symbol))[:4],
        "announcements": _rows(conn, "SELECT published, title, url FROM announcements WHERE symbol = ? AND "
                               "published >= ? ORDER BY published DESC LIMIT 10", symbol, year),
        "fair_values": [r for i, r in enumerate(fv) if r["source"] not in {x["source"] for x in fv[:i]}],
        "short_sell": {"from": ss["from"]} if symbol in ss.get("symbols", []) else None,
        "events": _rows(conn, "SELECT date, category, title, time FROM company_events WHERE symbol = ? AND date >= ? "
                        "ORDER BY date DESC LIMIT 12", symbol, year),
    }
    return {k: v for k, v in out.items() if v}


def latest_buy_sell(conn: sqlite3.Connection) -> dict[str, list]:
    """Every stock's latest session of buyers and sellers in the last week: {symbol: [buy, sell, date]}."""
    week = (date.today() - timedelta(days=7)).isoformat()
    return {r[0]: [round(r[1]), round(r[2]), r[3]] for r in conn.execute(
        "SELECT symbol, buy, sell, MAX(date) FROM buy_sell WHERE date >= ? GROUP BY symbol", (week,))}


def recent_results(conn: sqlite3.Connection, days: int = 30) -> list[dict]:
    """Every company's results announced in the last month, newest first."""
    since = (date.today() - timedelta(days=days)).isoformat()
    return best_results(_rows(conn, f"SELECT {RESULT_COLS} FROM company_results WHERE announced >= ?", since))


if __name__ == "__main__":     # the name matching on a few real lines
    names = {norm("أبو قير للاسمدة و الصناعات الكيماوية"): "ABUK", norm("كريدي أجريكول"): "CIEB",
             norm("إي اف جي القابضة"): "HRHO", norm("مستشفى كليوباترا"): "CLHO"}
    assert match("أبوقير للأسمدة والصناعات الكيماوية", names) == "ABUK"
    assert match("بنك كريدي أجريكول مصر", names) == "CIEB"
    assert match("مجموعة إي إف جي القابضة", names) == "HRHO"
    assert match("شركة مستشفى كليوباترا", names) == "CLHO"
    assert match("وثائق استثمار شركة صناديق المؤشرات - EGX 30 INDEX ETF", names) is None
    print("ok")
