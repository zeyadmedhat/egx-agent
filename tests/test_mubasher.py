"""Mubasher's whole-market lists (egx_agent/data/mubasher.py) against a fake feed, and the price backup's check."""
from datetime import date, timedelta

from egx_agent import db
from egx_agent.data import mubasher, prices
from tests.test_news import FakeFetcher, Resp

TODAY = date.today().isoformat()


def _wrap(data):
    return {"status": 200, "message": None, "data": data}


def _conn(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    for sym, name in (("ABUK", "أبو قير للاسمدة و الصناعات الكيماوية"), ("COMI", "البنك التجاري الدولي")):
        conn.execute("INSERT INTO stocks (symbol, name_ar) VALUES (?, ?)", (sym, name))
    return conn


ARTICLE = ("<p>أعلنت إدارة البورصة المصرية قائمة الأوراق المسموح لها بالشورت سيلينج اعتباراً من جلسة تداول يوم الخميس "
           "الموافق 17 ديسمبر 2026.&nbsp;</p><p>1. أبوقير للأسمدة والصناعات الكيماوية 2. البنك التجاري الدولي - مصر (سي آي بي) "
           "3. وثائق استثمار شركة صناديق المؤشرات - EGX 30 INDEX ETF</p>")


def test_the_lists_are_read_and_the_stock_page_shows_them(tmp_path):
    conn = _conn(tmp_path)
    conn.execute("INSERT INTO news (id, source, symbol, lang, published, title, url) VALUES (?,?,?,?,?,?,?)",
                 ("mubasher:9", "mubasher", "", "ar", TODAY + "T15:22", 'بورصة مصر تحدد 3 أوراق مسموحاً لها بـ"الشورت سيلينج"', "u"))
    f = FakeFetcher({
        "insider-trades": _wrap({"rows": [
            {"id": 1, "symbol": "COMI", "tradeDate": TODAY, "type": "Buy", "volume": 1000, "price": 120.5, "trader": "Undisclosed"},
            {"id": 2, "symbol": "GTWL_r1", "tradeDate": TODAY, "type": None, "volume": 5, "price": 1, "trader": None}]}),
        "countries/earnings": _wrap({"rows": [
            {"announcementId": 7, "symbol": "COMI", "announcedDate": TODAY, "earningsYear": 2026,
             "periodDescription": "Quarter 3 (Cumulative)", "announcementType": "Audited", "statementType": "Non Consolidated",
             "announcedValue": 40e9, "comparedValue": 30e9, "percentChange": 33.3, "ttmPe": 5.1},
            {"announcementId": 8, "symbol": "COMI", "announcedDate": TODAY, "earningsYear": 2026,
             "periodDescription": "Quarter 3 (Cumulative)", "announcementType": "Audited", "statementType": "Consolidated",
             "announcedValue": 45e9, "comparedValue": 36e9, "percentChange": 25.0, "ttmPe": 4.8}]}),
        "news/announcements": _wrap({"content": [
            {"id": "4198055", "headline": "Release from CIB (COMI.CA) - Release Regarding the Purchase of Treasury Stocks",
             "dateTime": "14-Dec-2026 15:24", "description": '<a href="https://example.com/1.pdf">Release</a>'},
            {"id": "4198056", "headline": "Market notice without a company", "dateTime": "14-Dec-2026 15:20"}]}),
        "fair-values": _wrap({"rows": [{"symbol": "COMI", "source": "Beltone", "releasedAt": date.today().strftime("%d %B %Y"),
                                        "value": 150.0, "recommendation": "Buy"}]}),
        "liquidity-monitor": _wrap([{"symbol": "COMI", "timestamp": 1797292800000, "inFlow": 300.0, "outFlow": 100.0}]),
        "news/detail/9": Resp({"newsId": 9, "body": ARTICLE}),
        "lookup/companyProfiles": _wrap([{"symbol": "ABUK", "companyName": "ابوقير للاسمدة"}]),
        "calendarEvents": _wrap({"content": [
            {"date": "09-Apr-2099", "category": "Dividends", "title": "Distribution of cash dividends", "time": None},
            {"date": "15-Mar-2026", "category": "Shareholder Meeting", "title": "Reviewing Agenda Items", "time": "14:00"},
            {"date": "", "category": "Dividends", "title": "No date"}]}),
    })
    assert mubasher.insiders(conn, f) == 1                 # the rights' line (GTWL_r1, no side) is skipped
    assert mubasher.results(conn, f) == 2
    assert mubasher.announcements(conn, f) == 1
    assert mubasher.fair_values(conn, f) == 1
    assert mubasher.buy_sell(conn, f) == 1
    assert mubasher.short_list(conn, f) == 2
    assert mubasher.insiders(conn, f) == 0                 # the second time: nothing new
    assert mubasher.short_list(conn, f) == 0               # the same article isn't read again
    assert mubasher.calendar(conn, f, "COMI", 13337) == 2   # the line without a date is skipped

    page = mubasher.for_stock(conn, "COMI")
    assert page["insiders"] == [{"date": TODAY, "side": "buy", "shares": 1000, "price": 120.5, "who": None}]
    assert [(r["statement"], r["profit"]) for r in page["results"]] == [("Consolidated", 45e9)]   # the group's figures
    assert page["announcements"][0]["title"] == "Purchase of Treasury Stocks"
    assert page["announcements"][0]["url"] == "https://example.com/1.pdf"
    assert page["fair_values"][0]["value"] == 150.0 and page["short_sell"] == {"from": "2026-12-17"}
    assert page["buy_sell"] == [{"date": "2026-12-15", "buy": 300.0, "sell": 100.0}]
    assert mubasher.short_sell(conn)["symbols"] == ["ABUK", "COMI"]
    assert mubasher.recent_results(conn)[0]["change"] == 0.25
    assert page["events"][0] == {"date": "2099-04-09", "category": "Dividends", "title": "Distribution of cash dividends",
                                 "time": ""}                # what's coming is kept, newest first


def test_the_price_backup_fills_new_days_only_when_the_histories_agree(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    day = lambda n: (date(2026, 12, 10) + timedelta(days=n)).isoformat()
    for sym in ("ABUK", "COMI"):
        conn.execute("INSERT INTO prices (symbol, date, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?)",
                     (sym, day(0), 10, 10, 10, 10.0, 100))
    import pandas as pd

    def bars(f, sym):   # COMI's history was re-based on Mubasher (its last stored day is 5.0 there, not 10.0)
        close = 10.0 if sym == "ABUK" else 5.0
        return pd.DataFrame([{"date": day(0), "open": close, "high": close, "low": close, "close": close, "volume": 1},
                             {"date": day(1), "open": 11, "high": 11, "low": 11, "close": 11.0, "volume": 2}])
    monkeypatch.setattr(mubasher, "bars", bars)
    assert prices.from_mubasher(conn, ["ABUK", "COMI"], {"ABUK": day(0), "COMI": day(0)}) == ["ABUK"]
    assert conn.execute("SELECT MAX(date) FROM prices WHERE symbol = 'ABUK'").fetchone()[0] == day(1)
    assert conn.execute("SELECT MAX(date) FROM prices WHERE symbol = 'COMI'").fetchone()[0] == day(0)


def test_names_in_an_article_match_the_stocks():
    names = {mubasher.norm("أبو قير للاسمدة و الصناعات الكيماوية"): "ABUK", mubasher.norm("كريدي أجريكول"): "CIEB",
             mubasher.norm("إي اف جي القابضة"): "HRHO"}
    assert mubasher.match("أبوقير للأسمدة والصناعات الكيماوية", names) == "ABUK"
    assert mubasher.match("بنك كريدي أجريكول مصر", names) == "CIEB"
    assert mubasher.match("مجموعة إي إف جي القابضة", names) == "HRHO"
    assert mubasher.match("وثائق استثمار شركة صناديق المؤشرات - EGX 30 INDEX ETF", names) is None
