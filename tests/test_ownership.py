"""Free float from the owners lists (data/ownership.py): Mubasher's and Arab Finance's, 100% minus the big holders;
the site shows the lower one, TradingView's only without a list."""
import pytest

from egx_agent import db
from egx_agent.data import ownership

def _owner(sym, holder, pct):
    return {"symbol": sym, "holder": holder, "current": pct, "previous": pct, "change": 0, "updatedAt": "30 September 2026"}


OWNERS = [_owner("AAA", "Alpha Oryx Ltd", 21.521), _owner("AAA", "Saudi Egyptian Investment Co", 20.399),
          _owner("AAA", "Nasser Social Bank", 5.902), _owner("AAA", "Egyptian Chemical Industries", 2.695)]
AF = """<h3>كبار المساهمين</h3><small>وفقًا لآخر إفصاح</small><div><b>Quantum Investment B. V</b><span>إجمالى عدد الأسهم</span>
<span>682,523,990</span><span>النسبة</span><span>48.75 %</span></div><div><b>RIMCO E G T INVESTMENT L L C</b>
<span>إجمالى عدد الأسهم</span><span>141,127,054</span><span>النسبة</span><span>10.08 %</span></div><script>x()</script>"""


class Resp:
    def __init__(self, body, status=200):
        self.body, self.status_code, self.text = body, status, body if isinstance(body, str) else ""

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise OSError(self.status_code)


class Feed:
    """Mubasher's whole-market owners list (one request), and Arab Finance's page for each stock."""

    def __init__(self, rows, refused=False):
        self.rows, self.refused, self.asked, self.last = rows, refused, [], {}

    def get(self, url, params=None, headers=None):
        if "arabfinance" in url:                    # Arab Finance: AAA's list
            self.asked.append(params["key"])
            return Resp(AF if params["key"] == "AAA" else "<p>none</p>")
        assert "major-shareholders" in url and headers["Exchange-Code"] == "CASE"
        return Resp({}, 403) if self.refused else Resp(
            {"status": 200, "data": {"majorShareHolders": self.rows, "hasNext": False}})


def test_the_owners_list_gives_the_free_float_and_is_read_a_few_stocks_a_run(tmp_path):
    f = Feed(OWNERS)
    holders = ownership.fetch_owners(f)["AAA"]
    assert holders == [("Alpha Oryx Ltd", 21.521), ("Saudi Egyptian Investment Co", 20.399),
                       ("Nasser Social Bank", 5.902), ("Egyptian Chemical Industries", 2.695)]
    assert ownership.free_float(holders) == round(1 - (21.521 + 20.399 + 5.902) / 100, 4)      # 2.7% is free
    assert ownership.free_float([]) is None and ownership.free_float([("A", 70.0), ("B", 40.0)]) is None
    assert ownership.free_float([("A", 2.0)]) is None                  # nobody big: a list that misses the owners
    assert ownership.parse_af(AF) == [("Quantum Investment B. V", 48.75), ("RIMCO E G T INVESTMENT L L C", 10.08)]
    conn = db.connect(tmp_path / "egx.db")
    assert ownership.update(conn, ["AAA", "BBB", "CCC"], budget=2, f=f) == 2 and f.asked == ["AAA", "BBB"]
    assert ownership.update(conn, ["AAA", "BBB", "CCC"], budget=2, f=f) == 1 and f.asked[-1] == "CCC"  # the rest
    assert ownership.update(conn, ["AAA", "BBB", "CCC"], f=f) == 0                                     # fresh
    with pytest.raises(OSError):                           # refused: nothing is marked as read
        ownership.update(conn, ["DDD"], f=Feed(OWNERS, refused=True))
    with pytest.raises(RuntimeError):                      # an empty answer never wipes the stored lists (Nov 2026)
        ownership.update(conn, ["DDD"], f=Feed([]))
    assert ownership.update(conn, ["EEE"], f=f) == 1                     # not on Mubasher's list: none it knows of
    assert dict(conn.execute("SELECT symbol, free_float FROM ownership").fetchall()) == {
        "AAA": 0.5218, "BBB": None, "CCC": None, "EEE": None}
    assert conn.execute("SELECT af_free_float FROM ownership WHERE symbol='AAA'").fetchone()[0] == 0.4117


def test_the_lower_owners_list_is_shown_and_tradingview_only_without_one():
    """Checked against 25 companies' own disclosures: a list mostly goes wrong by missing an owner (too high), so the
    lower one; TradingView's 100% means it doesn't know."""
    assert ownership.combined(0.34, 0.899, 0.412) == {"value": 0.412, "af": 0.412, "mub": 0.899, "tv": 0.34,
                                                     "differ": True}                       # Edita
    assert ownership.combined(1.0, 0.262, 0.257)["value"] == 0.257 and not ownership.combined(1.0, 0.262, 0.257)["differ"]
    assert ownership.combined(0.30, None, None)["value"] == 0.30                           # no list: TradingView's
    assert ownership.combined(1.0, None, None) is None and ownership.combined(None, None) is None


def test_a_big_owners_move_is_noted_when_the_list_is_read_again(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    old = [["Fund A", 20.0], ["Bank B", 6.0], ["Old Name Co", 7.2], ["Tiny", 0.3]]
    new = [["Fund A", 23.5], ["Bank B", 6.2], ["New Name Co", 7.2], ["Tiny", 0.9], ["Buyer C", 5.1]]
    assert ownership.owner_moves(old, new) == [("Fund A", 20.0, 23.5), ("Buyer C", None, 5.1)]   # renames, rounding,
    assert ownership.owner_moves(new, [["Fund A", 23.5]]) == [("Bank B", 6.2, None), ("New Name Co", 7.2, None),
                                                              ("Buyer C", 5.1, None)]           # tiny holders: not moves
    assert ownership.save(conn, "AAA", old, old, "2026-09-01T10:00:00")
    assert not ownership.save(conn, "AAA", new, new, "2026-08-01T10:00:00")       # older than what's stored
    assert ownership.save(conn, "AAA", [], None, "2026-10-01T10:00:00")           # nothing to compare: no moves
    assert ownership.recent_moves(conn, "2026-01-01") == []
    assert ownership.save(conn, "AAA", [], new, "2026-10-09T10:00:00")            # Arab Finance's list, against its last
    assert [(m["holder"], m["before"], m["after"]) for m in ownership.recent_moves(conn, "2026-10-09", "AAA")] == [
        ("Buyer C", None, 5.1), ("Fund A", 20.0, 23.5)]
    assert ownership.recent_moves(conn, "2026-10-10") == []
