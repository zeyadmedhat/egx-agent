"""News and corporate actions (dividends, bonus shares, rights issues) for every EGX stock, from reliable sources.

- Mubasher (mubasher.info), from the data feed its new site (Nov 2026) is drawn from: its corporate-actions list,
  taken from the exchange's filings, with the day each one was announced and its ex-date (every EGX company), the
  latest Egypt news with the stocks each headline names, and each stock's own news in Arabic and English. One
  request every 5 seconds, so each run reads only some stocks' news: today's signals first, then the ones read
  longest ago. (Mubasher's English Egypt news mostly stopped in Oct 2026; the Arabic is daily.)
- Reuters and Zawya, through TradingView's news feed: tagged to the exact stock.
- Al Borsa News (Arabic) and Daily News Egypt (English): general market and economy news, from their RSS feeds.

Only headlines, dates and links are kept (the articles belong to their publishers). Each headline gets topic tags
and a tone (good / bad / neutral) from keyword rules in Arabic and English: a quick guide, not a reading of the
article. Dividend and bonus-share events were tested walk-forward in 2026-09 (see predict.py); the news tone
isn't used by the model until there's enough history to test it.
"""
from __future__ import annotations

import html
import json
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Callable, Iterable
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

from .. import db

CAIRO = ZoneInfo("Africa/Cairo")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/128.0 Safari/537.36")
MUBASHER = {"ar": "https://www.mubasher.info", "en": "https://english.mubasher.info"}
MUBASHER_DELAY = 5.0          # seconds between pages on each Mubasher site (their old robots.txt Crawl-delay; kept)
# Mubasher's new site (live 13 Nov 2026) draws its pages in the browser from this data feed; the old pages' HTML
# stopped carrying the news and owners then. "CASE" is EGX's code in it.
API = "https://www.mubasher.info/api/v1"
API_HEADERS = {"Accept": "application/json", "Exchange-Code": "CASE", "PLATFORM": "web"}
LATEST_PAGE = 100             # headlines in one read of the latest Egypt news (about 6 days of Arabic ones)
LATEST_PAGES = 8              # more are read only while every headline on one is new: fills a gap of about 7 weeks
CA_PAGE = 50                  # corporate actions per request (the most the feed gives; the whole list is ~63)
CA_PAGES = 4                  # newest first, down to a month before the last one stored
CA_GAP = timedelta(days=30)
TV_NEWS = "https://news-headlines.tradingview.com/v2/headlines"
TV_PROVIDERS = {"reuters": "Reuters", "zawya": "Zawya", "dow-jones": "Dow Jones", "lse": "LSE filings"}
TV_MAX_SYMBOLS = 3         # a story tagged to more stocks than this is a market round-up, kept as market news
FEEDS = {                     # source: (url, language, the categories kept: None = all)
    "alborsa": ("https://www.alborsaanews.com/feed", "ar", {"البورصة", "البورصة والشركات"}),
    "dne": ("https://www.dailynewsegypt.com/category/business/feed/", "en", None),
}
SOURCES = {"mubasher": "Mubasher", "alborsa": "Al Borsa News", "dne": "Daily News Egypt", **TV_PROVIDERS}
BUDGET_S = 240                # time for Mubasher's stock pages per run (about 45 pages)
MUBASHER_PAGE = 25            # headlines on one of a stock's news pages
MUBASHER_PAGES = 3            # a stock's older pages are read too while every headline on one was new (the first time)
SOON_DAYS = 30                # a stock with a dividend, bonus shares or a rights issue going ex this soon is read early
REREAD_H = 12                 # ... unless its pages were read in the last 12 hours
# A few stocks' news is always an error on Mubasher's side (AMII, ANFI, GOUR in Oct 2026): they go to the back of
# the queue. Before, three of them in a row stopped every run as if the site were down, from 29 Sep 2026.
BROKEN_RUN = 10               # ... unless this many in a row are: then the site is down
MAC_FRESH = timedelta(days=3)  # how long a Mac file stands in for Mubasher's owners lists (app/macfeed.py)
KEEP_DAYS = 730               # market news older than this is dropped; a stock's own news is kept

# Corporate actions: Mubasher's English type -> our kind (anything else is "other")
KINDS = {
    "Cash Dividends": "dividend", "Bonus Shares Distribution": "bonus", "Stock Split": "split",
    "Capital Increase - Rights Issue": "rights", "Capital Increase - Private Placement": "placement",
    "Buying Treasury Stocks": "treasury_buy", "Selling Treasury Stocks": "treasury_sell",
    "Capital Reduction - Cancellation Of Treasury Stock": "treasury_cancel", "Stock Consolidation": "consolidation",
    "Capital Reduction - Decreaseing Total Number Of Shares": "reduction",
    "Capital Reduction - Redusing Par Value": "reduction",
}
# The new feed's names for them -> the old list's (the stored history uses those; same name, same line)
CA_TYPES = {
    "Cash Dividend": "Cash Dividends", "Bonus Shares": "Bonus Shares Distribution",
    "Right Issue": "Capital Increase - Rights Issue", "Non-Public Offering": "Capital Increase - Private Placement",
    "Treasury Stock Cancellation": "Capital Reduction - Cancellation Of Treasury Stock",
    "Reverse Split": "Stock Consolidation", "Par Value Reduction": "Capital Reduction - Redusing Par Value",
    "Reducing Shares": "Capital Reduction - Decreaseing Total Number Of Shares",
    "Amending Articles of Incorporation": "Amending articles of incorporation",
}
KIND_LABELS = {
    "dividend": "Cash dividend", "bonus": "Bonus shares", "split": "Stock split", "rights": "Rights issue",
    "placement": "Private placement", "treasury_buy": "Buying back shares", "treasury_sell": "Selling treasury shares",
    "treasury_cancel": "Cancelling treasury shares", "consolidation": "Share consolidation",
    "reduction": "Capital reduction", "other": "Other",
}

# ------------------------------------------------------------------ tags and tone (keyword rules)
TAGS = {                      # tag: (English pattern, Arabic pattern)
    "dividend": (r"dividend|coupon|cash distribution", r"كوبون|توزيع(ات)?\s+(ال)?أرباح|أرباح\s+نقدية|توزيعات\s+نقدية"),
    "bonus": (r"bonus share|free share|stock dividend", r"أسهم\s+(ال)?مجانية|أسهم\s+منحة|منحة\s+مجانية"),
    "results": (r"profit|net income|earnings|revenue|results|\bloss(es)?\b|\bQ[1-4]\b|\b[39]M\b|\bH[12]\b",
                r"أرباح|خسائر|صافي\s+(ال)?ربح|نتائج|إيرادات|مبيعات|الربع\s+(الأول|الثاني|الثالث|الرابع)"),
    "capital": (r"capital (increase|hike|rise)|rights issue", r"رأس\s*المال|رأسمال|اكتتاب"),
    "deal": (r"acqui|stake|merger|deal|contract|agreement|partnership|\bMoU\b",
             r"استحواذ|صفقة|اندماج|حصة|عقد|اتفاقي|تعاقد|شراكة|مذكرة\s+تفاهم"),
    "financing": (r"\bloan|financing|facility|bond|sukuk|securiti", r"تمويل|قرض|سندات|صكوك|توريق"),
    "legal": (r"lawsuit|suspen|halt|investigat|\bfine[ds]?\b|delist|court|penalt",
              r"دعوى|إيقاف|وقف\s+التداول|تعليق|شطب|غرامة|تحقيق|محكمة|مخالف"),
    "meeting": (r"general assembly|\bAGM\b|\bEGM\b|board", r"الجمعية|مجلس\s+(ال)?إدارة|مساهمو"),
    "buyback": (r"treasury|buy ?back", r"أسهم\s+(ال)?خزينة|شراء\s+أسهم"),
    "analysis": (r"technical|support|resistance|uptrend|downtrend|indicators", r"فني|الدعم|المقاومة|مؤشرات\s+فنية"),
}
GOOD = (r"\brise|\brises|\brose|jump|leap|surge|soar|higher|grow|growth|record|increase|\bup\b|beat|boost|gain|"
        r"skyrocket|double|approv|\bwins?\b|award|expan|narrow",
        r"ارتفاع|ترتفع|يرتفع|ارتفع|قفز|نمو|تنمو|ينمو|زياد|تزيد|يزيد|صعود|تصعد|يصعد|قياسي|تضاعف|يتضاعف|"
        r"توسع|تفوز|يفوز|فوز|موافق|تقلص\s+(ال)?خسائر")
BAD = (r"\bfall|\bfell|drop|decline|lower|\bloss|plunge|slump|\bdown\b|\bcut|suspen|lawsuit|halt|slide|shrink|"
       r"tumble|widen|default|\bfine[ds]?\b|delist|probe",
       r"تراجع|يتراجع|انخفاض|تنخفض|ينخفض|هبوط|تهبط|يهبط|خسائر|خسارة|إيقاف|تعليق|دعوى|غرامة|شطب|تقلص|يتقلص|"
       r"انكماش|ضعف|تعثر|ارتفاع\s+(ال)?خسائر")
_TAG_RE = {t: (re.compile(en, re.I), re.compile(ar)) for t, (en, ar) in TAGS.items()}
_GOOD = (re.compile(GOOD[0], re.I), re.compile(GOOD[1]))
_BAD = (re.compile(BAD[0], re.I), re.compile(BAD[1]))
_ARABIC = re.compile(r"[؀-ۿ]")


def classify(title: str) -> tuple[list[str], int]:
    """Topic tags and a tone (1 good, -1 bad, 0 neutral or mixed) for a headline, by keyword rules."""
    i = 1 if _ARABIC.search(title) else 0
    tags = [t for t, pats in _TAG_RE.items() if pats[i].search(title)]
    good, bad = len(_GOOD[i].findall(title)), len(_BAD[i].findall(title))
    if "legal" in tags:
        bad += 1
    if re.search(r"narrow|تقلص\s+(ال)?خسائر", title, re.I):      # a smaller loss is good news
        bad = max(bad - 2, 0)
    return tags, (good > bad) - (bad > good)


# ------------------------------------------------------------------ dates


def _now() -> datetime:
    return datetime.now(CAIRO).replace(tzinfo=None)


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M")


def _cairo(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc).astimezone(CAIRO).replace(tzinfo=None)


# ------------------------------------------------------------------ fetching
class Fetcher:
    """One requests session that waits between pages on the same site (Mubasher: 5 seconds)."""

    def __init__(self, session: requests.Session | None = None, delay: float = MUBASHER_DELAY):
        self.s = session or requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept-Language": "ar,en;q=0.8"})
        self.delay = delay
        self.last: dict[str, float] = {}

    def get(self, url: str, polite: bool = True, **kw) -> requests.Response:
        host = url.split("/")[2]
        if polite:
            wait = self.last.get(host, 0) + self.delay - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        try:
            return self.s.get(url, timeout=30, **kw)
        finally:
            self.last[host] = time.monotonic()


def api(f: Fetcher, path: str, lang: str = "en", **params):
    """The `data` of one answer from Mubasher's feed (raises when it refuses or says something went wrong)."""
    r = f.get(f"{API}/{path}", params=params or None, headers={**API_HEADERS, "Accept-Language": lang})
    r.raise_for_status()
    body = r.json()
    if body.get("status") != 200:
        raise RuntimeError(f"Mubasher {path}: {body.get('message')}")
    return body.get("data")


def fetch_corporate_actions(f: Fetcher, pages: int, stop: str = "") -> list[dict]:
    """Mubasher's corporate actions, newest announced first: `pages` pages, or fewer once one reaches `stop`."""
    rows = []
    for p in range(pages):
        data = api(f, "tadawuly/countries/corporate-action", page=p, size=CA_PAGE, sort="announcementDate", desc="true")
        for x in data.get("content") or []:
            ann, eff = x.get("announcementDateIso") or "", x.get("effectiveFromIso") or ""
            if eff and ann and ann > eff:
                ann = eff          # a few are dated after the ex-date: it was public by then at the latest
            typ = CA_TYPES.get(x.get("actionType"), x.get("actionType") or "")
            note = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", x.get("description") or ""))).strip()
            rows.append({"symbol": (x.get("symbol") or "").split("_")[0], "type": typ, "kind": KINDS.get(typ, "other"),
                         "announced": ann, "effective": eff, "note": note if len(note) > 30 else ""})
        if data.get("isLast") or (stop and rows and rows[-1]["announced"] and rows[-1]["announced"] < stop):
            break
    return rows


def parse_api_news(rows: list[dict], known: set[str] | None = None) -> list[dict]:
    """Headlines from the feed. With `known` (the EGX symbols), each is tagged to the stocks it names, or is market
    news ("") when it names none or more than TV_MAX_SYMBOLS of them."""
    out = []
    for x in rows:
        lang, nid, ts = (x.get("lang") or "").lower(), x.get("newsId"), x.get("publishDate")
        title = html.unescape(x.get("headline") or "").strip()
        if lang not in MUBASHER or not (nid and title and ts):
            continue
        item = {"id": f"mubasher:{nid}", "source": "mubasher", "lang": lang, "published": _iso(_cairo(ts / 1000)),
                "title": title, "url": f"{MUBASHER[lang]}/news/{nid}"}
        if known is not None:
            syms = [s for s in dict.fromkeys(x.get("stockCodes") or []) if s in known]
            item["symbols"] = syms if 0 < len(syms) <= TV_MAX_SYMBOLS else [""]
        out.append(item)
    return out


def fetch_tv(f: Fetcher, symbol: str | None = None) -> list[dict]:
    """Reuters/Zawya headlines: one stock's (about a year), or the whole Egyptian market's latest (symbol None)."""
    params = {"client": "web", "lang": "en"}
    params.update({"symbol": f"EGX:{symbol}"} if symbol else {"category": "stock", "market_country": "EG"})
    r = f.get(TV_NEWS, polite=False, params=params)
    r.raise_for_status()
    out = []
    for x in r.json().get("items", []):
        if x.get("provider") not in TV_PROVIDERS or not x.get("published"):
            continue
        related = x.get("relatedSymbols") or []
        syms = [s["symbol"].split(":", 1)[1] for s in related if s.get("symbol", "").startswith("EGX:")]
        if not syms:
            continue
        if len(related) > TV_MAX_SYMBOLS:
            syms = [""]
        title = re.sub(r"^((ZAWYA|REUTERS)(-[A-Z]+)?|SNG|REG)\s*[:-]\s*", "", x.get("title", "")).strip()
        out.append({"id": f"tv:{x['id']}", "source": x["provider"], "lang": "en",
                    "published": _iso(_cairo(x["published"])), "title": title,
                    "url": "https://www.tradingview.com" + x.get("storyPath", ""), "symbols": syms})
    return out


def fetch_feed(f: Fetcher, source: str) -> list[dict]:
    url, lang, keep = FEEDS[source]
    r = f.get(url, polite=False)
    r.raise_for_status()
    out = []
    for item in ET.fromstring(r.content).iter("item"):
        cats = {(c.text or "").strip() for c in item.findall("category")}
        if keep and not cats & keep:
            continue
        try:
            d = parsedate_to_datetime(item.findtext("pubDate") or "").astimezone(CAIRO).replace(tzinfo=None)
        except (TypeError, ValueError):
            continue
        link = (item.findtext("link") or "").strip()
        title = html.unescape(item.findtext("title") or "").strip()
        if title and link:
            out.append({"id": f"{source}:{link}", "source": source, "lang": lang, "published": _iso(d),
                        "title": title, "url": link})
    return out


# ------------------------------------------------------------------ storage
def save_news(conn: sqlite3.Connection, items: Iterable[dict], symbol: str = "") -> int:
    """Store headlines (for one stock, or the market: ""). Returns how many were new."""
    now = datetime.now().isoformat(timespec="seconds")
    before = conn.total_changes
    for it in items:
        tags, tone = classify(it["title"])
        for sym in it.get("symbols") or [symbol]:
            conn.execute(
                """INSERT OR IGNORE INTO news(id, symbol, source, lang, published, title, url, tags, tone, first_seen)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (it["id"], sym, it["source"], it["lang"], it["published"], it["title"], it["url"], ",".join(tags),
                 tone, now))
    conn.commit()
    return conn.total_changes - before


def save_corporate_actions(conn: sqlite3.Connection, rows: list[dict]) -> int:
    """Store corporate actions. Returns how many were new."""
    now = datetime.now().isoformat(timespec="seconds")
    before = conn.execute("SELECT COUNT(*) FROM corp_actions").fetchone()[0]
    for r in rows:
        if not r["symbol"]:
            continue
        conn.execute(
            """INSERT INTO corp_actions(symbol, kind, type, announced, effective, note, first_seen)
               VALUES (?,?,?,?,?,?,?) ON CONFLICT(symbol, type, announced, effective) DO UPDATE SET note=excluded.note""",
            (r["symbol"], r["kind"], r["type"], r["announced"], r["effective"], r["note"], now))
    conn.commit()
    return conn.execute("SELECT COUNT(*) FROM corp_actions").fetchone()[0] - before


# Announced by the regulator (FRA) but not on Mubasher's corporate-actions list yet, which runs weeks behind.
# effective: the first session without the right (holders at the close before get it).
# ponytail: kept by hand; add one when a stock you hold announces it, drop it once Mubasher lists it.
KNOWN_ACTIONS = [
    {"symbol": "KORA", "type": "Capital Increase - Rights Issue", "kind": "rights", "announced": "2026-10-04",
     "effective": "2026-10-14",
     "note": "0.9 new share for each share held, at 0.205 EGP each (with 0.005 fees). Subscription: 18 Oct to "
             "10 Nov 2026 (QNB's first round to 1 Nov, Thndr to 29 Oct). The rights traded alone 18–27 Oct, between Egyptians only.",
     # the rights page's milestones (Thndr's, Amwal Al Ghad / Al Mal News 12–13 Oct 2026): [day, Cairo time, what,
     # what the shares did then, their close (raw, before TradingView's re-base)]
     "schedule": [["2026-10-04", "", "Announced", "KORA closed at 6.87", 6.87],
                  ["2026-10-13", "14:30", "Last day to get the rights", "KORA fell 20% to 4.65", 4.65],
                  ["2026-10-14", "10:00", "Rights split off the shares",
                   "KORA opened at 2.53 and closed at 2.92. The rights were priced at 2.32", 2.92],
                  ["2026-10-18", "10:00", "Rights trading starts"],
                  ["2026-10-27", "14:30", "Rights trading ends"],
                  ["2026-10-29", "14:30", "Last day to subscribe on Thndr"],
                  ["2026-11-01", "", "Round 1 ends"],
                  ["2026-11-10", "", "Subscription closes"]]},
]


def update_actions(conn: sqlite3.Connection, fetcher: Fetcher | None = None) -> int:
    """The corporate actions the prediction model and the site need, from Mubasher's list: its newest pages, down to
    a month before the last line it gave (its whole list for a new database), and the hand-kept ones. Its old list
    wanted a login from 14 Nov 2026; the new site's feed gives it again (Dec 2026). TradingView's stand-ins for
    the weeks between (tv_actions) go once Mubasher has the same action. Returns how many lines it added or dropped."""
    last = conn.execute("SELECT MAX(announced) FROM corp_actions WHERE type NOT LIKE '%(TradingView)'").fetchone()[0]
    stop = (date.fromisoformat(last[:10]) - CA_GAP).isoformat() if last else ""
    rows = fetch_corporate_actions(fetcher or Fetcher(), CA_PAGES if stop else 100, stop)
    n = save_corporate_actions(conn, KNOWN_ACTIONS + [r for r in rows if (r["announced"] or "9") >= stop])
    gone = conn.execute(
        "DELETE FROM corp_actions WHERE type LIKE '%(TradingView)' AND EXISTS (SELECT 1 FROM corp_actions m "
        "WHERE m.symbol = corp_actions.symbol AND m.type NOT LIKE '%(TradingView)' AND m.effective != '' "
        "AND ABS(julianday(m.effective) - julianday(corp_actions.effective)) <= 7 AND (m.kind = corp_actions.kind "
        "OR (corp_actions.kind IN ('bonus', 'consolidation') AND m.kind IN ('bonus', 'split', 'rights', 'consolidation'))))"
    ).rowcount
    conn.commit()
    return n + gone


def tv_actions(conn: sqlite3.Connection) -> int:
    """New corporate actions from what TradingView already gives the agent, since Mubasher's list stopped: its cash
    dividends (data/dividends.py: ex-date, amount) and its re-based price histories (prices.py price_events: a factor
    above 1 is bonus shares or a split, below 1 a reverse split). A re-base can be a rights issue too; TradingView
    can't tell them apart, so it's stored as bonus shares. Returns how many were new (none without Mubasher's history:
    a few lines aren't the history the model learns from)."""
    if not conn.execute("SELECT 1 FROM corp_actions WHERE type NOT LIKE '%(TradingView)' LIMIT 1").fetchone():
        return 0
    last =conn.execute("SELECT MAX(first_seen) FROM corp_actions WHERE type NOT LIKE '%(TradingView)'").fetchone()[0]
    # from two weeks before Mubasher's last new line; one it (or a hand-kept line) already has, within a week, is skipped
    since = (datetime.fromisoformat(last) - timedelta(days=14)).date().isoformat() if last else ""
    have = [(r[0], r[1], r[2]) for r in conn.execute("SELECT symbol, kind, effective FROM corp_actions WHERE effective != ''")]
    resets = {"bonus", "split", "rights", "consolidation"}

    def known(sym, ex, kinds):
        return any(s == sym and k in kinds and abs((date.fromisoformat(e[:10]) - date.fromisoformat(ex)).days) <= 7
                   for s, k, e in have)
    rows = [{"symbol": s, "kind": "dividend", "type": "Cash dividend (TradingView)", "announced": (seen or ex)[:10],
             "effective": ex, "note": f"{amt:g} EGP a share" if amt else ""}
            for s, ex, amt, seen in conn.execute("SELECT symbol, ex_date, amount, first_seen FROM cash_dividends "
                                                 "WHERE ex_date >= ?", (since,)) if not known(s, ex, {"dividend"})]
    rows += [{"symbol": s, "kind": "bonus" if factor > 1 else "consolidation", "type": "Price re-base (TradingView)",
              "announced": (seen or ex)[:10], "effective": ex, "note": ""}
             for s, ex, factor, seen in conn.execute("SELECT symbol, ex_date, factor, detected FROM price_events "
                                                     "WHERE ex_date >= ?", (since,)) if not known(s, ex, resets)]
    return save_corporate_actions(conn, rows)


def mac_sends(conn: sqlite3.Connection) -> bool:
    """Has the Mac sent Mubasher's owners lists lately (app/macfeed.py)? The website's run then leaves them to it."""
    at = db.get_meta(conn, "mac_feed")
    return bool(at) and datetime.now() - datetime.fromisoformat(at) < MAC_FRESH


def _checked(conn) -> dict:
    try:
        return json.loads(db.get_meta(conn, "news_checked") or "{}")
    except ValueError:
        return {}


def update(conn: sqlite3.Connection, first: Iterable[str] = (), budget_s: float = BUDGET_S,
           fetcher: Fetcher | None = None, progress: Callable[[str], None] | None = None) -> dict:
    """Download what's new from every source. first: stocks whose Mubasher pages are read before the others
    (today's signals). Returns counts, and the sources that failed (the others still update)."""
    f = fetcher or Fetcher()
    say = progress or (lambda msg: None)
    res = {"new": 0, "actions": 0, "stocks": 0, "failed": [], "tried": []}

    def attempt(name: str, fn):
        res["tried"].append(name)
        try:
            return fn()
        except Exception:            # one source down must not stop the others
            res["failed"].append(name)
            return None

    say("Dividends, bonus shares and rights issues (Mubasher)…")
    res["actions"] = attempt("Corporate actions (Mubasher)", lambda: update_actions(conn, f)) or 0
    res["actions"] += attempt("Corporate actions (TradingView)", lambda: tv_actions(conn)) or 0

    say("Reuters and Zawya (TradingView)…")
    items = attempt("Reuters/Zawya", lambda: fetch_tv(f))
    if items:
        res["new"] += save_news(conn, items)
    for source in FEEDS:
        items = attempt(SOURCES[source], lambda: fetch_feed(f, source))
        if items:
            res["new"] += save_news(conn, items)
    # Mubasher's latest Egypt news, each headline on the stocks it names: newest first, further back only while a
    # whole page is new (a run after a gap fills it)
    known = {r[0] for r in conn.execute("SELECT symbol FROM stocks")}
    for lang in ("ar", "en"):
        for page in range(LATEST_PAGES):
            data = attempt("Mubasher latest news",
                           lambda: api(f, f"news/all/{page}/{LATEST_PAGE}", lang, version="v2"))
            rows = (data or {}).get("content") or []
            items = parse_api_news(rows, known)
            ids = [it["id"] for it in items]
            had = conn.execute(f"SELECT COUNT(DISTINCT id) FROM news WHERE id IN ({','.join('?' * len(ids))})",
                               ids).fetchone()[0] if ids else 0
            res["new"] += save_news(conn, items)
            if had or len(rows) < LATEST_PAGE:
                break
    # Mubasher's whole-market lists (data/mubasher.py): buyers and sellers every run; on a full run the other lists
    # every few hours (the short-selling list from the headline just read), and some stocks' 60 days of buyers and sellers
    from . import mubasher
    attempt("Mubasher buyers and sellers", lambda: mubasher.buy_sell(conn, f))
    if budget_s > 0:
        if mubasher.slow_due(conn):
            for name, fn in mubasher.SLOW.items():
                attempt(name, lambda fn=fn: fn(conn, f))
            mubasher.slow_done(conn)
        attempt("Mubasher buyers and sellers", lambda: mubasher.backfill(conn, f))
    conn.commit()

    # Each stock's own pages: today's signals and the stocks with a dividend, bonus shares or a rights issue going ex
    # soon first (unless read in the last few hours), then the ones read longest ago. The first time a stock is read,
    # its year of Reuters/Zawya news comes too (TradingView doesn't ask for a pause). Every stock that traded in the
    # month to the last close is read: one whose download failed once is still listed.
    today = _now().date()
    symbols = [r[0] for r in conn.execute(
        "SELECT symbol FROM stocks WHERE symbol IN (SELECT DISTINCT symbol FROM prices "
        "WHERE date >= date((SELECT MAX(date) FROM prices), '-30 days'))")]
    soon = [r[0] for r in conn.execute(
        "SELECT DISTINCT symbol FROM corp_actions WHERE kind IN ('dividend', 'bonus', 'split', 'rights') "
        "AND effective BETWEEN ? AND ? ORDER BY effective", (today.isoformat(), (today + timedelta(days=SOON_DAYS)).isoformat()))]
    checked = _checked(conn)
    recent = (datetime.now() - timedelta(hours=REREAD_H)).isoformat(timespec="seconds")
    first = [s for s in dict.fromkeys([*first, *soon]) if s in symbols and checked.get(s, {}).get("mubasher", "") < recent]
    order = first + sorted((s for s in symbols if s not in first),
                           key=lambda s: checked.get(s, {}).get("mubasher", ""))
    ids = attempt("Mubasher stock pages", lambda: {x["symbol"]: x["id"] for x in api(
        f, "tadawuly/lookup/companyProfiles", page=0, size=1000) or []}) or {}   # the feed asks by its own company id
    start = time.monotonic()
    misses = broke = 0
    for sym in order if ids else []:
        if time.monotonic() - start >= budget_s:      # 0: the stock pages wait for a later run
            break
        say(f"News for {sym}…")
        state = checked.setdefault(sym, {})
        if "tv" not in state:
            items = attempt("Reuters/Zawya", lambda: fetch_tv(f, sym))
            if items is not None:
                res["new"] += save_news(conn, items)
                state["tv"] = datetime.now().isoformat(timespec="seconds")
        ok, bad = sym in ids, sym not in ids          # a stock Mubasher doesn't list goes to the back of the queue
        for lang in ("ar", "en") if ok else ():
            for page in range(MUBASHER_PAGES):
                try:
                    data = api(f, f"tadawuly/news/all/{page}/{MUBASHER_PAGE}", lang, version="v2", newsType=1,
                               companyId=ids[sym])
                except Exception as exc:     # it answered that it can't (bad), or it didn't answer (a miss)
                    bad = bad or (page == 0 and isinstance(exc, RuntimeError))
                    ok = ok and page > 0
                    break
                items = [it for it in parse_api_news(data.get("content") or []) if it["lang"] == lang]
                new = save_news(conn, items, sym)
                res["new"] += new
                if len(data.get("content") or []) < MUBASHER_PAGE or new < len(items):   # the last page, or what we have
                    break
        if ok:                         # the company's calendar too (it failed on its own for weeks: the news still counts)
            try:
                mubasher.calendar(conn, f, sym, ids[sym])
            except Exception:
                pass
        if ok or bad:                  # a page Mubasher can't show goes to the back of the queue, like a read one
            state["mubasher"] = datetime.now().isoformat(timespec="seconds")
        if ok:
            res["stocks"] += 1
            misses = broke = 0
        elif bad:
            broke += 1
            if broke >= BROKEN_RUN:    # every page an error: the site is down after all
                res["failed"].append("Mubasher stock pages")
                break
        else:
            misses += 1
            if misses >= 3:            # the site isn't answering: try again next run
                res["failed"].append("Mubasher stock pages")
                break
    db.set_meta(conn, "news_checked", json.dumps(checked))
    conn.execute("DELETE FROM news WHERE symbol = '' AND published < ?",
                 (_iso(_now() - timedelta(days=KEEP_DAYS)),))
    conn.commit()
    res["failed"] = sorted(set(res["failed"]))
    res["tried"] = sorted(set(res["tried"]))
    # When the news last changed: a run that found nothing new leaves the site as it was (static_site's stamp)
    if res["new"] or res["actions"] or not db.get_meta(conn, "news_updated"):
        db.set_meta(conn, "news_updated", datetime.now().isoformat(timespec="seconds"))
    return res


# ------------------------------------------------------------------ the prediction model's event features
EVENT_FEATURES = [
    "div_ex_ahead", "div_since_ex", "div_since_ann", "n_div_3y",   # cash dividends: next ex-date, the last one, how often
    "bonus_ex_ahead", "bonus_since_ann",                           # bonus shares
    "rights_ex_ahead", "treasury_since_ann",                       # a rights issue coming; a share buyback announced
]
NONE_DAYS = 9999.0            # "no such event": far away, so the model reads it as nothing near


def load_events(conn: sqlite3.Connection) -> pd.DataFrame:
    """Corporate actions as (symbol, kind, announced, effective) with dates (for event_features)."""
    df = pd.read_sql_query("SELECT symbol, kind, announced, effective FROM corp_actions WHERE announced != ''", conn)
    for c in ("announced", "effective"):
        df[c] = pd.to_datetime(df[c].replace("", None))
    return df


def event_features(ds: pd.DataFrame, events: pd.DataFrame) -> pd.DataFrame:
    """For each (symbol, date) row of ds: days to the next announced ex-date and since the last announcement or
    ex-date, per kind, using only events announced before that day (an announcement on the day itself may come
    after the close). Days are calendar days; NONE_DAYS when there's none."""
    out = pd.DataFrame(NONE_DAYS, index=ds.index, columns=EVENT_FEATURES, dtype="float64")
    out["n_div_3y"] = 0.0
    if events is None or events.empty:
        return out
    def days(x) -> np.ndarray:                                           # dates as float days (NaT -> nan)
        v = pd.to_datetime(pd.Series(x)).to_numpy(dtype="datetime64[D]").astype("float64")
        v[pd.isna(pd.Series(x)).to_numpy()] = np.nan
        return v

    by_sym = {s: g for s, g in events.groupby("symbol")}
    for sym, rows in ds.groupby("symbol").groups.items():
        e = by_sym.get(sym)
        if e is None:
            continue
        t = days(ds.loc[rows, "date"].to_numpy())[:, None]                # rows × 1
        for kind, pre in (("dividend", "div"), ("bonus", "bonus"), ("rights", "rights"), ("treasury_buy", "treasury")):
            k = e[e["kind"] == kind]
            if k.empty:
                continue
            ann, eff = days(k["announced"].to_numpy())[None, :], days(k["effective"].to_numpy())[None, :]
            known = ann < t                                               # rows × events
            if f"{pre}_since_ann" in out:
                last = np.where(known, ann, -np.inf).max(axis=1)
                out.loc[rows, f"{pre}_since_ann"] = np.where(np.isfinite(last), t[:, 0] - last, NONE_DAYS)
            if f"{pre}_ex_ahead" in out:
                nxt = np.where(known & (eff > t), eff, np.inf).min(axis=1)
                out.loc[rows, f"{pre}_ex_ahead"] = np.where(np.isfinite(nxt), nxt - t[:, 0], NONE_DAYS)
            if pre == "div":
                past = known & (eff <= t)
                last = np.where(past, eff, -np.inf).max(axis=1)
                out.loc[rows, "div_since_ex"] = np.where(np.isfinite(last), t[:, 0] - last, NONE_DAYS)
                out.loc[rows, "n_div_3y"] = (past & (eff > t - 1095)).sum(axis=1)
    return out


# ------------------------------------------------------------------ reading
def _rows(cur) -> list[dict]:
    cols = [c[0] for c in cur.description]
    out = []
    for r in cur.fetchall():
        d = dict(zip(cols, r))
        if "tags" in d:
            d["tags"] = [t for t in (d["tags"] or "").split(",") if t]
        out.append(d)
    return out


def stock_news(conn: sqlite3.Connection, symbol: str, limit: int = 50) -> list[dict]:
    """A stock's headlines, newest first."""
    return _rows(conn.execute(
        "SELECT id, source, lang, published, title, url, tags, tone FROM news WHERE symbol = ? "
        "ORDER BY published DESC LIMIT ?", (symbol, limit)))


# ------------------------------------------------------------------ big deals (a block of the stock's own shares)
# A headline about one trade of a block of shares: "تنفيذ صفقة على أسهم …", "مساهم يرفع حصته … بصفقة قيمتها …",
# "… Block Traded For EGP …". Not a company's business deal (an acquisition, a contract): those are left out.
_DEAL_RE = (re.compile(r"block[- ]trad", re.I),
            re.compile(r"تنفيذ\s+صفق|بصفق|عبر\s+صفق|صفقات\s+بيع\s+وشراء|(ير|تر)فع\s+(حصت|ملكيت)|(يخ|تخ)فض\s+(حصت|ملكيت)"))
_NOT_DEAL = re.compile(r"استحواذ|العدول|تقييم|القيمة\s+العادلة|احتفال|acqui", re.I)
_SELLS = re.compile(r"خفض|يبيع|تبيع|بيع|\bsells?\b|\bsold\b|cuts?\s+stake", re.I)
_BUYS = re.compile(r"يرفع|ترفع|يشتري|تشتري|شراء|\bbuys?\b|\bbought\b|raises?\s+stake", re.I)
_VALUE_RE = (re.compile(r"([\d.,]+)\s*(مليون|ملايين|مليار)\s*جنيه"),
             re.compile(r"EGP\s*([\d.,]+)\s*(mln|bln|mn|bn|million|billion)\b", re.I))
_WHO = (("staff", re.compile(r"إثابة|تحفيز|incentive", re.I)),
        ("insider", re.compile(r"الرئيس\s+التنفيذي|رئيس\s+مجلس|عضو\s+مجلس|العضو\s+المنتدب|\bCEO\b|chairman", re.I)),
        ("fund", re.compile(r"صندوق|\bfund\b", re.I)),
        ("company", re.compile(r"(^|\s)(تبيع|تخفض|ترفع|تشتري)\s|^\S*\s*شركة|company\s+(sells|buys)", re.I)),
        ("shareholder", re.compile(r"مساهم|shareholder", re.I)))
DEAL_SAME = 0.05              # two headlines a day or less apart within 5% of each other's value are the same deal


def deal_of(title: str) -> dict | None:
    """What a headline says about a block of the stock's shares changing hands: {side: buy | sell | None (just
    "changed hands"), value: EGP or None, who: insider | fund | company | shareholder | None}. None when it isn't one."""
    t = title.replace("ّ", "")
    if not any(r.search(t) for r in _DEAL_RE) or _NOT_DEAL.search(t):
        return None
    sell, buy = bool(_SELLS.search(t)), bool(_BUYS.search(t))
    value = None
    for r in _VALUE_RE:
        if m := r.search(t):
            value = float(m.group(1).replace(",", "")) * (1e9 if m.group(2).lower() in ("مليار", "bln", "bn", "billion") else 1e6)
            break
    side = "sell" if sell and not buy else "buy" if buy and not sell else None
    who = next((w for w, r in _WHO if r.search(t)), None)
    if who is None and side and not re.match(r"\W*(تنفيذ|ال?بورصة|بورصة)", t):
        who = "company"       # a named buyer or seller ("جهاز مستقبل مصر يرفع حصته…", "Quantum Investment BV raises…")
    return {"side": side, "value": value, "who": who}


def big_deals(conn: sqlite3.Connection, symbol: str, since: str) -> list[dict]:
    """A stock's block deals from its own headlines since `since`, newest first, one per deal (Mubasher and Reuters
    often both report the same one: the one that says more is kept)."""
    out: list[dict] = []
    for n in _rows(conn.execute("SELECT published, title, url, source FROM news WHERE symbol = ? AND published >= ? "
                                "ORDER BY published DESC", (symbol, since))):
        if not (d := deal_of(n["title"])):
            continue
        d = {**n, **d}
        day = datetime.fromisoformat(d["published"][:10])
        same = next((o for o in out if abs((datetime.fromisoformat(o["published"][:10]) - day).days) <= 1 and (
            o["title"] == d["title"] or (o["value"] and d["value"] and abs(o["value"] - d["value"]) <= DEAL_SAME * o["value"]))), None)
        if same is None:
            out.append(d)
        elif sum(v is not None for v in (d["side"], d["who"])) > sum(v is not None for v in (same["side"], same["who"])):
            out[out.index(same)] = d
    return out


def recent_news(conn: sqlite3.Connection, days: int = 30, limit: int = 1500) -> list[dict]:
    """Every headline of the last `days` days (market news has symbol "")."""
    return _rows(conn.execute(
        "SELECT id, symbol, source, lang, published, title, url, tags, tone FROM news WHERE published >= ? "
        "ORDER BY published DESC LIMIT ?", (_iso(_now() - timedelta(days=days)), limit)))


def actions(conn: sqlite3.Connection, symbol: str | None = None, since: str | None = None,
            kinds: Iterable[str] | None = None) -> list[dict]:
    """Corporate actions, newest first. since: only those with an ex-date on or after it (or announced since then,
    when there's no ex-date)."""
    sql = "SELECT symbol, kind, type, announced, effective, note FROM corp_actions WHERE 1=1"
    args: list = []
    if symbol:
        sql += " AND symbol = ?"
        args.append(symbol)
    if since:
        sql += " AND (effective >= ? OR (effective = '' AND announced >= ?))"
        args += [since, since]
    kinds = list(kinds or [])
    if kinds:
        sql += f" AND kind IN ({','.join('?' * len(kinds))})"
        args += kinds
    rows = _rows(conn.execute(sql + " ORDER BY CASE effective WHEN '' THEN announced ELSE effective END DESC", args))
    return [{**r, "label": KIND_LABELS.get(r["kind"], r["type"])} for r in rows]


def cautions(conn: sqlite3.Connection, symbol: str, today: str, hold_days: int = 30, news_days: int = 5,
             div: dict | None = None, results: str | None = None) -> list[dict]:
    """What a buyer of this stock should know now: an ex-dividend date within the next month (the price drops by
    the dividend that morning, which can hit a stop), bonus shares or a rights issue coming, or bad news this week.
    div: the stock's next cash dividend from TradingView ({ex_date, amount}), to name the amount.
    results: TradingView's expected date for the company's next results (data/dividends.next_results)."""
    out = []
    day = datetime.fromisoformat(today)
    end = (day + timedelta(days=hold_days)).date().isoformat()
    tomorrow = (day + timedelta(days=1)).date().isoformat()
    exes = {}
    for a in actions(conn, symbol, since=tomorrow, kinds=("dividend", "bonus", "rights", "split")):
        if not a["effective"] or a["effective"] > end or a["announced"] > today:
            continue
        if a["kind"] == "dividend":
            exes[a["effective"]] = None
        elif a["kind"] in ("bonus", "split"):
            out.append({"kind": a["kind"], "date": a["effective"], "level": "info",
                        "text": f"{a['label']} on {a['effective']}: the price is re-based that day and you get "
                                "more shares, so it isn't a loss."})
        else:
            out.append({"kind": "rights", "date": a["effective"], "level": "info",
                        "text": f"Rights issue, ex-date {a['effective']}: holders at the close before can subscribe to "
                                f"new shares{': ' + a['note'].rstrip('.') if a.get('note') else ''}. That morning the "
                                "price drops by the right's value, which isn't a loss. Subscribe or sell the rights in "
                                "time, or their value is lost."})
    if div and div.get("ex_date") and tomorrow <= div["ex_date"] <= end:
        exes[div["ex_date"]] = div.get("amount")
    for ex, amount in sorted(exes.items()):
        # Not a reason to skip a BUY: counting the dividend, BUYs just before an ex-date did as well as the others
        # (2016–2026). What matters is that the drop doesn't sell by itself, so the stop moves down for it.
        out.insert(0, {"kind": "ex_dividend", "date": ex, "level": "info", "amount": amount,
                       "text": f"Goes ex-dividend on {ex}" + (f" ({amount:g} EGP a share)" if amount else "")
                               + ": the price drops by the dividend that morning and holders get it in cash. "
                                 "The agent lowers the stop and target by the same amount that day."})
    if results and tomorrow <= results <= end:
        # A guide, not a rule: the agent's tests don't cover results days, so it neither skips nor sizes for them.
        out.append({"kind": "results", "date": results, "level": "info",
                    "text": f"Results expected around {results} (TradingView's estimate). The price can move a lot "
                            "either way when they come out."})
    since = (day - timedelta(days=news_days)).strftime("%Y-%m-%dT00:00")
    for n in _rows(conn.execute(
            "SELECT source, published, title, url, tags, tone FROM news WHERE symbol = ? AND published >= ? "
            "AND tone < 0 ORDER BY published DESC LIMIT 2", (symbol, since))):
        out.append({"kind": "bad_news", "date": n["published"][:10], "level": "warn", "url": n["url"],
                    "title": n["title"], "source": SOURCES.get(n["source"], n["source"]),
                    "text": f"Bad news this week? “{n['title']}” ({SOURCES.get(n['source'], n['source'])})"})
    return out
