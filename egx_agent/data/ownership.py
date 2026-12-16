"""Each company's free float from two owners lists: Mubasher's (its major-shareholders list) and Arab Finance's ("major
shareholders, from the latest disclosure"), each 100% minus the big holders. TradingView's free float
(data/dividends.py) is the fallback.

Checked in 2026-10 against 25 companies' own disclosure forms (the ones where the sources disagreed): Arab Finance
was within 5 points on 16 of 23 (typically 0.9 off), Mubasher on 16 of 23 (1.7 off), TradingView on 2 of 22 (23 off;
it says 100% when it doesn't know: Sidi Kerir, Faisal Bank). The two lists go wrong on different companies, mostly by
missing an owner (Edita's 48.75% holder on Mubasher, Kora's 75% owner on both), which makes the float look bigger:
where they disagreed the lower one was closer 6 times in 8. So the site shows the lower of the two (combined), and
a list without a single big holder says nothing (it would make a company 100% free).

Neither groups family members or related companies that each hold under 5% (El Sewedy's family, about 78%), so a
few companies' real float is lower than shown.

Mubasher's list is one request for the whole market; Arab Finance is one page a stock, 5 seconds apart: BUDGET
stocks a run, each again after REFRESH_DAYS.

Each new list is compared with the one before it (save, owner_moves): a big owner who bought, sold, appeared or left
the list goes into owner_changes, shown on the stock page and, for the stocks you hold, on Home and in Telegram.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime, timedelta

from .news import API, Fetcher, api

ARAB_FINANCE = "https://www.arabfinance.com/en/home/companyprofileoverview"   # robots.txt allows it, no delay asked

BUDGET = 12                  # stocks a run (a minute of Arab Finance's pages)
REFRESH_DAYS = 30            # owners change rarely
BIG = 5.0                    # a holder of this % or more isn't free float
AGREE = 5.0                  # points apart that still count as the same free float
MOVE_MIN = 1.0               # an owner below this % on both lists isn't worth a line (Mubasher lists tiny holders)
MOVE = 0.5                   # points a stake must move to count; less is the lists' rounding


def fetch_owners(f: Fetcher) -> dict[str, list[tuple[str, float]]]:
    """Every EGX company's holders and their % from Mubasher's major-shareholders list (the whole market in one
    request). Raises when it can't be read or comes back empty, so a bad read never wipes the stored lists (from
    13 Nov 2026 the old profile pages came back without the list, and 235 stocks' lists were stored empty)."""
    out: dict[str, list[tuple[str, float]]] = {}
    for page in range(20):
        data = api(f, "tadawuly/countries/major-shareholders", page=page, size=5000)
        for x in data.get("majorShareHolders") or []:
            if x.get("symbol") and x.get("holder") and x.get("current") is not None:
                out.setdefault(x["symbol"], []).append((x["holder"].strip(), float(x["current"])))
        if not data.get("hasNext"):
            break
    if not out:
        raise RuntimeError("Mubasher's owners list came back empty")
    return out


def parse_af(page: str) -> list[tuple[str, float]]:
    """Arab Finance's major holders and their % ([] when it lists none). They're all big holders, or related groups."""
    i = page.find("كبار المساهمين")
    if i < 0:
        return []
    txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "|", page[i:page.find("<script", i)]))
    return [(n.strip(" |"), float(p)) for n, p in
            re.findall(r"\|([^|]{2,150}?)\|[| ]*إجمالى عدد الأسهم[| ]*[\d,]+[| ]*النسبة[| ]*([\d.]+) ?%", txt)]


def free_float(holders: list[tuple[str, float]], big: float = BIG) -> float | None:
    """100% minus the holders of `big`% or more, as a fraction. None without a list, when it adds up to more than 100%,
    or when nobody in it holds that much: a list that misses the owners, far more often than a company without any."""
    if not holders or sum(p for _, p in holders) > 100.5:
        return None
    owned = sum(p for _, p in holders if p >= big)
    return round(1 - owned / 100, 4) if owned else None


def update(conn: sqlite3.Connection, symbols: list[str], budget: int = BUDGET, f: Fetcher | None = None) -> int:
    """Read the ownership lists of up to `budget` of these stocks, never-read or oldest first. Returns how many."""
    since = (datetime.now() - timedelta(days=REFRESH_DAYS)).isoformat(timespec="seconds")
    seen = {r[0]: r[1] for r in conn.execute("SELECT symbol, updated FROM ownership")}
    due = sorted((s for s in symbols if seen.get(s, "") < since), key=lambda s: seen.get(s, ""))[:budget]
    if not due:
        return 0
    f = f or Fetcher()
    f.last.setdefault(API.split("/")[2], time.monotonic())    # the news step may have just read it
    mub = fetch_owners(f)               # refused or down: stop, and don't mark any as read
    for sym in due:
        holders = mub.get(sym, [])      # not on Mubasher's list: none it knows of
        try:
            a = f.get(ARAB_FINANCE, params={"key": sym}, headers={"X-Requested-With": "XMLHttpRequest"})
            af = parse_af(a.text) if a.status_code == 200 else None
        except Exception:      # Mubasher's list still counts
            af = None
        save(conn, sym, holders, af, datetime.now().isoformat(timespec="seconds"))
        conn.commit()
    return len(due)


def owner_moves(old: list, new: list) -> list[tuple[str, float | None, float | None]]:
    """(owner, % before, % after) for each big owner whose stake moved by MOVE points or more, or who appeared (before
    None) or left the list (after None). One leaving and one appearing with the same stake is a renaming: dropped."""
    o, n = {h: p for h, p in old}, {h: p for h, p in new}
    moves = [(h, o.get(h), n.get(h)) for h in dict.fromkeys([*o, *n])
             if max(o.get(h) or 0, n.get(h) or 0) >= MOVE_MIN
             and (o.get(h) is None or n.get(h) is None or abs(n[h] - o[h]) >= MOVE)]
    left = {round(b, 1) for _, b, a in moves if a is None}
    came = {round(a, 1) for _, b, a in moves if b is None}
    return [m for m in moves if not ((m[2] is None and round(m[1], 1) in came) or (m[1] is None and round(m[2], 1) in left))]


def save(conn: sqlite3.Connection, sym: str, holders: list, af: list | None, updated: str) -> bool:
    """Store a stock's two lists unless what's stored is as new, noting each big owner's move against the lists
    before (Arab Finance's when both have one, it lists the latest disclosure; else Mubasher's). Also the Mac's file
    (app/macfeed.py) goes through here, so the website notes the same moves. Returns whether it was stored."""
    old = conn.execute("SELECT holders, af_holders, updated FROM ownership WHERE symbol=?", (sym,)).fetchone()
    if old and (old[2] or "") >= updated:
        return False
    if old:
        before_af, before = json.loads(old[1]) if old[1] else None, json.loads(old[0] or "[]")
        af = before_af if af is None else af            # Arab Finance didn't answer this time: keep its last list
        src, a, b = ("arabfinance", af, before_af) if af and before_af else ("mubasher", holders, before)
        if a and b:
            conn.executemany("INSERT OR IGNORE INTO owner_changes(symbol, holder, before, after, seen, source) "
                             "VALUES (?,?,?,?,?,?)", [(sym, h, x, y, updated, src) for h, x, y in owner_moves(b, a)])
    conn.execute("INSERT OR REPLACE INTO ownership(symbol, holders, free_float, updated, af_holders, af_free_float) "
                 "VALUES (?,?,?,?,?,?)",
                 (sym, json.dumps(holders, ensure_ascii=False), free_float(holders), updated,
                  None if af is None else json.dumps(af, ensure_ascii=False), free_float(af, 0) if af else None))
    return True


def recent_moves(conn: sqlite3.Connection, since: str, symbol: str | None = None) -> list[dict]:
    """The owner moves seen since this day (newest first), of one stock or all."""
    q = "SELECT symbol, holder, before, after, seen, source FROM owner_changes WHERE seen >= ?"
    args = [since] + ([symbol] if symbol else [])
    rows = conn.execute(q + (" AND symbol = ?" if symbol else "") + " ORDER BY seen DESC, symbol", args)
    return [dict(r) for r in rows]


def combined(tv: float | None, mub: float | None, af: float | None = None) -> dict | None:
    """What the site shows: the lower of the two owners lists' free floats (see the top), or TradingView's when
    neither has one (not its 100%, which means it doesn't know). "differ": the two lists are over AGREE points apart."""
    tv = tv if tv is not None and tv < 0.995 else None
    lists = [v for v in (af, mub) if v is not None]
    value = min(lists) if lists else tv
    if value is None:
        return None
    return {"value": value, "af": af, "mub": mub, "tv": tv,
            "differ": len(lists) == 2 and abs(af - mub) * 100 > AGREE}
