"""News and corporate actions: parsing each source, tags and tone, storage, cautions, the model's event features."""
import json
from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from app import alerts, static_site, views
from egx_agent import db
from egx_agent.data import news

NOW = datetime(2026, 9, 28, 18, 0)


@pytest.mark.parametrize("title, tags, tone", [
    ("CIB's consolidated profits leap to EGP 17.8bn in Q1-26", {"results"}, 1),
    ("Juhayna's net profit falls 20% in H1", {"results"}, -1),
    ("EFG Hermes narrows losses in 9M", {"results"}, 1),
    ("CIB unveils dividends for 2025, capital hike", {"dividend", "capital"}, 0),
    ("Egypt's FRA suspends trading on shares of XYZ", {"legal"}, -1),
    ("22 أكتوبر.. مساهمو القاهرة للأدوية يناقشون توزيع الأرباح", {"dividend", "meeting", "results"}, 0),
    ("ارتفاع أرباح البنك التجاري الدولي 7% في الربع الأول", {"results"}, 1),
    ("تراجع صافي ربح الشركة بنسبة 15%", {"results"}, -1),
    ("الشركة توزع أسهم مجانية بواقع سهم لكل سهمين", {"bonus"}, 0),
])
def test_headline_tags_and_tone(title, tags, tone):
    got_tags, got_tone = news.classify(title)
    assert tags <= set(got_tags) and got_tone == tone


def _feed(data):
    return {"status": 200, "data": data}


def _news(nid, title, lang="AR", ts=1790573914000, codes=("COMI",)):
    return {"newsId": nid, "lang": lang, "publishDate": ts, "headline": title, "stockCodes": list(codes),
            "countryCodes": ["EG"]}


def test_mubasher_feed_headlines_are_tagged_to_the_stocks_they_name():
    rows = [_news(4676348, "&quot;CIB&quot; يمول توسعات"),
            _news(2, "Egypt closes 2025 as best-performing market", "EN", codes=()),
            _news(3, "Most markets gain", "EN", codes=("COMI", "ABUK", "MHOT", "SWDY")),
            _news(4, "Aramco results", "EN", codes=("2222",)),
            _news(5, "", "AR"), _news(6, "Le titre", "FR")]
    got = news.parse_api_news(rows, {"COMI", "ABUK", "MHOT", "SWDY"})
    assert [(r["id"], r["lang"], r["title"], r["symbols"]) for r in got] == [
        ("mubasher:4676348", "ar", '"CIB" يمول توسعات', ["COMI"]),
        ("mubasher:2", "en", "Egypt closes 2025 as best-performing market", [""]),
        ("mubasher:3", "en", "Most markets gain", [""]),                 # more than 3 stocks: a round-up
        ("mubasher:4", "en", "Aramco results", [""])]                    # not an EGX stock: market news
    assert got[0]["published"] == "2026-09-28T08:38" and got[0]["url"] == "https://www.mubasher.info/news/4676348"
    assert "symbols" not in news.parse_api_news(rows[:1])[0]               # a stock's own news: stored on it


class Resp:
    def __init__(self, body, status=200):
        self.status_code, self.body = status, body
        self.text = body if isinstance(body, str) else json.dumps(body)
        self.content = self.text.encode()

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeFetcher:
    """Answers by URL (the first matching key); anything else fails like a site that's down."""

    def __init__(self, routes):
        self.routes, self.asked = routes, []

    def get(self, url, polite=True, params=None, **kw):
        if "headers" in kw:                     # Mubasher's feed: the language asked for, for the answers below
            params = dict(params or {}, _lang=kw["headers"]["Accept-Language"])
        self.asked.append((url, params))
        for key, body in self.routes.items():
            if key in url:
                return body if isinstance(body, Resp) else Resp(body(params) if callable(body) else body)
        raise ConnectionError(url)


def _tv(items):
    return {"items": items}


def _tv_item(i, title, syms, provider="zawya", ts=1790573914):
    return {"id": f"tag:{i}", "title": title, "provider": provider, "published": ts, "storyPath": f"/news/{i}/",
            "relatedSymbols": [{"symbol": s} for s in syms]}


def test_reuters_and_zawya_are_tagged_to_the_stock_and_roundups_are_market_news():
    f = FakeFetcher({"news-headlines": _tv([
        _tv_item(1, "ZAWYA: CIB extends $80mln financing", ["EGX:COMI"]),
        _tv_item(2, "Most Gulf markets gain", ["EGX:COMI", "EGX:TMGH", "TADAWUL:2222", "DFM:EMAAR"], "reuters"),
        _tv_item(3, "Crypto news", ["EGX:COMI"], "binance_news"),                  # not a source we keep
        _tv_item(4, "Saudi Aramco results", ["TADAWUL:2222"], "reuters"),          # not an EGX stock
    ])})
    rows = news.fetch_tv(f)
    assert [(r["title"], r["symbols"]) for r in rows] == [("CIB extends $80mln financing", ["COMI"]),
                                                         ("Most Gulf markets gain", [""])]
    assert rows[0]["published"] == "2026-09-28T08:38" and rows[0]["url"] == "https://www.tradingview.com/news/1/"


def _market(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    for sym in ("COMI", "MHOT", "ABUK"):
        conn.execute("INSERT INTO stocks(symbol, name_ar) VALUES (?, ?)", (sym, sym))
        conn.execute("INSERT INTO prices(symbol, date, open, high, low, close, volume) "
                     "VALUES (?, '2026-09-28', 1, 1, 1, 1, 1)", (sym,))
    conn.commit()
    return conn


def _ca(sym, typ, ann, eff):
    return {"symbol": sym, "actionType": typ, "announcementDateIso": ann, "effectiveFromIso": eff, "description": None}


CA_ROWS = [
    _ca("MHOT", "Cash Dividend", "2026-09-17", "2026-10-13"),
    _ca("ABUK_r1", "Bonus Shares", "2026-02-24", "2026-10-07"),
    _ca("COMI", "Cash Dividend", "2025-03-24", "2025-04-08"),
    _ca("COMI", "Cash Dividend", "2024-04-10", "2024-04-08"),                 # dated after its ex-date
    _ca("COMI", "Changing Trading Symbol", "2021-03-01", None),
]
IDS = _feed([{"symbol": s, "id": i} for i, s in enumerate(("COMI", "MHOT", "ABUK"), 1)])   # Mubasher's company ids
SYM = {1: "COMI", 2: "MHOT", 3: "ABUK"}


def _actions(rows):
    return _feed({"content": rows, "isLast": True})


def _load_actions(conn):
    f = FakeFetcher({"corporate-action": _actions(CA_ROWS)})
    return news.save_corporate_actions(conn, news.fetch_corporate_actions(f, 1))


def _items(ids, sym, lang):
    """A stock's own news in the language asked for (Arabic here; nothing in English)."""
    return [_news(i, f"Headline {i}", codes=(sym,)) for i in ids] if lang == "ar" else []


def test_update_reads_every_source_and_one_down_doesnt_stop_the_others(tmp_path):
    conn = _market(tmp_path)
    f = FakeFetcher({
        "corporate-action": _actions(CA_ROWS),
        "news-headlines": lambda params: _tv([_tv_item(params.get("symbol", "market"),
                                                       "CIB posts 7% rise in Q1 net profit", ["EGX:COMI"])]),
        "lookup/companyProfiles": IDS,
        "tadawuly/news/all/": lambda p: _feed({"content": _items([100 + p["companyId"]], SYM[p["companyId"]],
                                                                 p["_lang"])}),
        # the RSS feeds and Mubasher's latest Egypt news are down
    })
    res = news.update(conn, first=["MHOT"], budget_s=60, fetcher=f)
    assert res["actions"] == 6 and res["stocks"] == 3       # a new database: Mubasher's whole list, and the hand-kept line
    assert [a["kind"] for a in news.actions(conn, "ABUK")] == ["bonus"]               # ABUK_r1's line is ABUK's
    assert set(res["failed"]) == {"Al Borsa News", "Daily News Egypt", "Mubasher latest news",   # and its whole-market lists
                                  "Mubasher buyers and sellers", "Mubasher insider trades", "Mubasher results",
                                  "Mubasher announcements", "Mubasher fair values"}
    stock_pages = [p["companyId"] for u, p in f.asked if "tadawuly/news/all" in u]
    assert stock_pages[0] == 2                                                         # MHOT: today's signals first
    assert {n["symbol"] for n in news.recent_news(conn, days=3650)} >= {"COMI", "MHOT", "ABUK"}
    checked = json.loads(db.get_meta(conn, "news_checked"))
    assert set(checked) == {"COMI", "MHOT", "ABUK"} and all("tv" in v and "mubasher" in v for v in checked.values())
    # the next run: the corporate actions again (nothing new), but no second year of Reuters/Zawya per stock
    f.asked.clear()
    assert news.update(conn, budget_s=60, fetcher=f)["actions"] == 0
    assert not [p for u, p in f.asked if p and "symbol" in p]


def test_the_latest_egypt_news_reads_back_until_a_page_has_one_it_knows(tmp_path):
    conn = _market(tmp_path)
    pages = {"0": [_news(1, "خبر 1"), _news(2, "خبر 2", codes=())], "1": [_news(3, "خبر 3"), _news(4, "خبر 4")],
             "2": [_news(5, "خبر 5", codes=("ABUK", "MHOT"))]}
    f = FakeFetcher({f"/news/all/{k}/": _feed({"content": v}) for k, v in pages.items()})
    read = lambda: [u.split("/news/all/")[1] for u, p in f.asked if "/news/all/" in u and p["_lang"] == "ar"]
    news.LATEST_PAGE, before = 2, news.LATEST_PAGE
    try:
        news.update(conn, budget_s=0, fetcher=f)
        assert read() == ["0/2", "1/2", "2/2"]                     # all new: back to the last page (a short one)
        got = {(n["title"], n["symbol"]) for n in news.recent_news(conn, days=3650)}
        assert {("خبر 1", "COMI"), ("خبر 2", ""), ("خبر 5", "ABUK"), ("خبر 5", "MHOT")} <= got
        f.asked.clear()
        news.update(conn, budget_s=0, fetcher=f)
        assert read() == ["0/2"]                                    # page 0 has ones it knows: done
    finally:
        news.LATEST_PAGE = before


def test_a_stock_going_ex_soon_comes_early_and_a_new_stocks_older_pages_are_read(tmp_path):
    conn = _market(tmp_path)
    soon = (date.today() + timedelta(days=5)).isoformat()
    news.save_corporate_actions(conn, [{"symbol": "MHOT", "kind": "rights", "type": "Capital Increase - Rights Issue",
                                        "announced": "2026-09-01", "effective": soon, "note": ""}])
    f = FakeFetcher({"corporate-action": _actions([]), "news-headlines": _tv([]), "lookup/companyProfiles": IDS,
                     "tadawuly/news/all/1/": lambda p: _feed({"content": _items(
                         range(100, 105) if p["companyId"] == 2 else [], "MHOT", p["_lang"])}),
                     "tadawuly/news/all/": lambda p: _feed({"content": _items(
                         range(1, 26) if p["companyId"] == 2 else [200 + p["companyId"]], SYM[p["companyId"]], p["_lang"])})})
    news.update(conn, first=["COMI"], budget_s=60, fetcher=f)
    pages = [(SYM[p["companyId"]], u.split("/news/all/")[1].split("/")[0]) for u, p in f.asked
             if "tadawuly/news/all" in u and p["_lang"] == "ar"]
    assert pages == [("COMI", "0"), ("MHOT", "0"), ("MHOT", "1"), ("ABUK", "0")]   # the signal, then the one going ex
    assert len(news.stock_news(conn, "MHOT")) == 30
    f.asked.clear()
    news.update(conn, first=["COMI"], budget_s=60, fetcher=f)
    assert not [u for u, _ in f.asked if "/news/all/1/" in u]          # page 0 had nothing new: no need


def test_a_stock_mubasher_cant_show_goes_to_the_back_instead_of_stopping_the_run(tmp_path):
    """From 29 Sep 2026 three never-read stocks whose pages are always a 500 came first and stopped every run."""
    conn = _market(tmp_path)
    broken = {"status": 500, "message": "Company Details: Mix interaction attempt failed", "data": None}
    f = FakeFetcher({"corporate-action": _actions([]), "news-headlines": _tv([]), "lookup/companyProfiles": IDS,
                     "tadawuly/news/all/": lambda p: broken if p["companyId"] in (1, 3) else _feed({"content": []})})
    res = news.update(conn, budget_s=60, fetcher=f)
    assert "Mubasher stock pages" not in res["failed"] and res["stocks"] == 1           # MHOT was read
    checked = json.loads(db.get_meta(conn, "news_checked"))
    assert all("mubasher" in checked[s] for s in ("ABUK", "COMI", "MHOT"))            # all to the back of the queue
    monkey = FakeFetcher({"corporate-action": _actions([]), "news-headlines": _tv([]), "lookup/companyProfiles": IDS,
                          "tadawuly/news/all/": broken})
    news.BROKEN_RUN, before = 2, news.BROKEN_RUN
    try:                                                                                # every stock an error: down
        assert "Mubasher stock pages" in news.update(conn, budget_s=60, fetcher=monkey)["failed"]
    finally:
        news.BROKEN_RUN = before
    down = FakeFetcher({"news-headlines": _tv([])})                                     # no answer at all
    assert "Mubasher stock pages" in news.update(conn, budget_s=60, fetcher=down)["failed"]


def test_cautions_for_a_buyer(tmp_path):
    conn = _market(tmp_path)
    _load_actions(conn)
    today = "2026-09-28"
    c = news.cautions(conn, "MHOT", today, div={"ex_date": "2026-10-13", "amount": 1.25})
    assert len(c) == 1                                          # Mubasher's and TradingView's are the same dividend
    assert c[0]["kind"] == "ex_dividend" and c[0]["amount"] == 1.25 and "1.25 EGP" in c[0]["text"]
    assert news.cautions(conn, "MHOT", "2026-09-10") == []      # not announced yet on that day
    assert [x["kind"] for x in news.cautions(conn, "ABUK", today)] == ["bonus"]
    news.save_news(conn, [{"id": "x:1", "source": "reuters", "lang": "en", "published": "2026-09-27T10:00",
                           "title": "Egypt's FRA suspends trading on COMI shares", "url": "https://x/1"}], "COMI")
    bad = news.cautions(conn, "COMI", today)
    assert [x["kind"] for x in bad] == ["bad_news"] and bad[0]["source"] == "Reuters"
    assert news.cautions(conn, "COMI", "2026-10-10") == []      # more than 5 days later
    c = news.cautions(conn, "COMI", "2026-10-10", results="2026-10-25")
    assert [x["kind"] for x in c] == ["results"] and c[0]["date"] == "2026-10-25" and c[0]["level"] == "info"
    assert news.cautions(conn, "COMI", "2026-10-10", results="2026-12-25") == []   # after the longest hold
    assert news.cautions(conn, "COMI", "2026-10-10", results="2026-10-10") == []   # today: already out


def test_event_features_only_know_what_was_announced_before_the_day(tmp_path):
    conn = _market(tmp_path)
    _load_actions(conn)
    ds = pd.DataFrame({"symbol": ["MHOT", "MHOT", "MHOT", "COMI", "XYZ"],
                       "date": pd.to_datetime(["2026-09-17", "2026-09-18", "2026-10-14", "2026-09-28", "2026-09-28"])})
    f = news.event_features(ds, news.load_events(conn))
    none = news.NONE_DAYS
    assert list(f.columns) == news.EVENT_FEATURES
    assert f.loc[0, "div_ex_ahead"] == none                     # announced that day: maybe after the close
    assert f.loc[1, "div_ex_ahead"] == 25 and f.loc[1, "div_since_ann"] == 1
    assert f.loc[2, "div_ex_ahead"] == none and f.loc[2, "div_since_ex"] == 1 and f.loc[2, "n_div_3y"] == 1
    assert f.loc[3, "n_div_3y"] == 2 and f.loc[3, "div_since_ex"] == (date(2026, 9, 28) - date(2025, 4, 8)).days
    assert f.loc[4].tolist() == [none, none, none, 0, none, none, none, none]


def test_pages_messages_and_the_site_show_the_news(tmp_path, cfg):
    conn = _market(tmp_path)
    today = date.today()
    db.set_meta(conn, "scan_data_date", today.isoformat())
    day = lambda n: (today + timedelta(days=n)).isoformat()
    rows = [_ca("MHOT", "Cash Dividend", day(-11), day(15)), _ca("ABUK", "Bonus Shares", day(-200), day(9))]
    news.save_corporate_actions(conn, news.fetch_corporate_actions(FakeFetcher({"corporate-action": _actions(rows)}), 1))
    now_ms = datetime.now().timestamp() * 1000                                          # stays recent
    news.save_news(conn, news.parse_api_news([_news(4676348, '"CIB" يمول توسعات', ts=now_ms)]), "COMI")
    news.save_news(conn, [{"id": "m:1", "source": "alborsa", "lang": "ar", "published": news._iso(datetime.now()),
                           "title": "البورصة تربح 10 مليارات جنيه", "url": "https://alborsa/1"}])
    d = views.Data(conn, cfg, views.Cache())
    warn = views.cautions_map(d)
    assert set(warn) == {"MHOT", "ABUK"} and warn["MHOT"][0]["kind"] == "ex_dividend"
    feed = views.news_feed(d)
    assert {n["symbol"] for n in feed["items"]} == {"COMI", ""}
    lines = alerts._caution_lines(warn["MHOT"])
    assert "Ex-dividend" in lines[0] and "lower the stop" in lines[0]
    files = static_site.public_data(conn, cfg)
    assert files["core"]["cautions"]["MHOT"][0]["kind"] == "ex_dividend"
    assert files["news"]["items"] and "held" not in files["news"]
    assert sorted(a["kind"] for a in files["dividends"]["coming"]) == ["bonus", "dividend"]


@pytest.mark.parametrize("title, deal", [
    ('الرئيس التنفيذي لـ"قرة" يواصل خفض حصته بصفقة بيع جديدة بـ548.67 مليون جنيه', ("sell", 548.67e6, "insider")),
    ('مساهم بـ"كوبّر للاستثمار" يرفع حصته إلى 15.2% بصفقة قيمتها 6.89 مليون جنيه', ("buy", 6.89e6, "shareholder")),
    ('بقيمة 937.6 مليون جنيه.. صندوق يبيع أسهماً من رأسمال "فوري" ويخفض حصته لـ4.4%', ("sell", 937.6e6, "fund")),
    ('"Black Sparrow" تخفض حصتها في "فوري" بصفقة تجاوزت 72.6 مليون جنيه', ("sell", 72.6e6, "company")),
    ("تنفيذ صفقة على أسهم البنك التجاري الدولي بقيمة 2.45 مليار جنيه", (None, 2.45e9, None)),
    ("CIB Egypt's 18.5 Mln Shares Block Traded For EGP 2.46 Bln - EGX", (None, 2.46e9, None)),
    ('بـ 172.4 مليون جنيه.. تنفيذ صفقة "إثابة وتحفيز" على أسهم "إي فاينانس"', (None, 172.4e6, "staff")),
    ('إعمار مصر تختار "BDO كيز" لتحديد القيمة العادلة بصفقة الاستحواذ على "سكاي تاور"', None),   # a business deal
    ('البورصة المصرية تنظم فعالية "قرع الجرس" احتفالاً بصفقة "إيجيترانس نوسكو"', None),
    ("EGYTRANS Says Nafith Egypt Signs Deal With SCZONE To Develop, Operate Truck Yard At Sokhna Port", None),
])
def test_big_deals_are_read_from_headlines(title, deal):
    d = news.deal_of(title)
    assert (d and (d["side"], pytest.approx(d["value"]) if d["value"] else None, d["who"])) == (
        deal and (deal[0], pytest.approx(deal[1]), deal[2]))


def test_big_deals_keep_one_per_deal(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    news.save_news(conn, [
        {"id": "r1", "source": "reuters", "lang": "en", "published": "2026-08-17T10:09",
         "title": "CIB Egypt's 18.5 Mln Shares Block Traded For EGP 2.46 Bln - EGX", "url": "u1"},
        {"id": "m1", "source": "mubasher", "lang": "ar", "published": "2026-08-18T10:41",
         "title": "صندوق يرفع حصته في التجاري الدولي بصفقة قيمتها 2.45 مليار جنيه", "url": "u2"},
        {"id": "m2", "source": "mubasher", "lang": "ar", "published": "2026-08-17T11:00",
         "title": "أرباح التجاري الدولي ترتفع 20%", "url": "u3"},
    ], "COMI")
    got = news.big_deals(conn, "COMI", "2026-01-01")
    assert [(d["side"], d["who"], d["url"]) for d in got] == [("buy", "fund", "u2")]


def test_tradingview_fills_the_corporate_actions_mubasher_stopped_giving(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    news.save_corporate_actions(conn, [{"symbol": "AAA", "kind": "dividend", "type": "Cash Dividend",
                                        "announced": "2026-11-01", "effective": "2026-11-20", "note": ""}])
    conn.execute("UPDATE corp_actions SET first_seen='2026-11-12T22:00:00'")
    conn.executemany("INSERT INTO cash_dividends(symbol, ex_date, pay_date, amount, first_seen) VALUES (?,?,?,?,?)",
                     [("AAA", "2026-11-21", None, 1.0, "2026-11-15T18:00:00"),     # Mubasher has it (a day apart)
                      ("BBB", "2026-11-25", None, 2.5, "2026-11-15T18:00:00"),     # new
                      ("CCC", "2026-09-01", None, 1.0, "2026-08-20T18:00:00")])    # before Mubasher stopped
    conn.executemany("INSERT INTO price_events(symbol, ex_date, factor, detected) VALUES (?,?,?,?)",
                     [("DDD", "2026-11-18", 1.25, "2026-11-19T17:00:00"), ("EEE", "2026-11-19", 0.5, "2026-11-20T17:00:00")])
    assert news.tv_actions(conn) == 3 and news.tv_actions(conn) == 0
    got = {(r[0], r[1], r[2]) for r in conn.execute("SELECT symbol, kind, effective FROM corp_actions WHERE type LIKE '%TradingView%'")}
    assert got == {("BBB", "dividend", "2026-11-25"), ("DDD", "bonus", "2026-11-18"), ("EEE", "consolidation", "2026-11-19")}
