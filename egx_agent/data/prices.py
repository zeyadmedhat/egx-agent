"""Daily EGX prices.

TvProvider pulls from TradingView through the unofficial tvdatafeed library (free, no login). It is
flaky ("Connection to remote host was lost"), so every call retries. Other providers (EODHD, Twelve
Data) can be added later by implementing PriceProvider.fetch().
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from typing import Callable, Protocol

import pandas as pd

from .. import db

INDEX_SYMBOL = "EGX30"
log = logging.getLogger(__name__)

# Kashif code → TradingView code, where they differ (renamed companies, or listings TradingView keys by ISIN).
TV_ALIASES = {
    "AIHC": "AIH",            # Arabia Investments Holding
    "ANFI": "TYCN",           # Tycoon Investments Holding (formerly Alexandria National Financial Investments)
    "FCMD": "EGS3I0S1C019",   # Future Care for Medical Industries
    "NAPR": "EGS370O1C013",   # National Printing
}
# Stocks known to have no current prices anywhere.
KNOWN_STATUS = {"SIMO": "trading suspended on EGX since Dec 2018"}
NOTE_NOT_FOUND = "not found on TradingView"
NOTE_NEVER_TRADED = "listed but never traded yet (only a par-value quote, zero volume)"


class PriceProvider(Protocol):
    def fetch(self, symbol: str, n_bars: int) -> pd.DataFrame | None:
        """Return columns date (YYYY-MM-DD str), open, high, low, close, volume; oldest first. None if unavailable."""


class TvProvider:
    def __init__(self, retries: int = 4, pause: float = 1.5, aliases: dict[str, str] | None = None):
        self.retries = retries
        self.pause = pause
        self.aliases = {**TV_ALIASES, **{k.upper(): v.upper() for k, v in (aliases or {}).items()}}
        self._local = threading.local()

    def _client(self):
        if not hasattr(self._local, "tv"):
            logging.getLogger("tvDatafeed.main").setLevel(logging.CRITICAL)
            from tvDatafeed import TvDatafeed

            self._local.tv = TvDatafeed()
        return self._local.tv

    def fetch(self, symbol: str, n_bars: int, exchange: str = "EGX") -> pd.DataFrame | None:
        from tvDatafeed import Interval

        raw = self._hist(symbol, n_bars, Interval.in_daily, exchange)
        if raw is not None:
            df = raw.reset_index()[["datetime", "open", "high", "low", "close", "volume"]]
            df["date"] = pd.to_datetime(df["datetime"]).dt.strftime("%Y-%m-%d")
            df = df.drop(columns="datetime").drop_duplicates("date", keep="last")
            return df[["date", "open", "high", "low", "close", "volume"]].dropna()
        return None

    def fetch_hourly(self, symbol: str, n_bars: int) -> pd.DataFrame | None:
        """Hourly bars: columns ts (YYYY-MM-DD HH:MM, the bar's start in the machine's time zone, Cairo on the
        Mac and on the website's runs), open, high, low, close, volume; oldest first."""
        from tvDatafeed import Interval

        raw = self._hist(symbol, n_bars, Interval.in_1_hour)
        if raw is None:
            return None
        df = raw.reset_index()[["datetime", "open", "high", "low", "close", "volume"]]
        df["ts"] = pd.to_datetime(df["datetime"]).dt.strftime("%Y-%m-%d %H:%M")
        df = df.drop(columns="datetime").drop_duplicates("ts", keep="last")
        return df[["ts", "open", "high", "low", "close", "volume"]].dropna()

    def _hist(self, symbol: str, n_bars: int, interval, exchange: str = "EGX"):
        tv_symbol = self.aliases.get(symbol, symbol) if exchange == "EGX" else symbol
        for attempt in range(self.retries):
            try:
                raw = self._client().get_hist(symbol=tv_symbol, exchange=exchange, interval=interval, n_bars=n_bars)
            except Exception as exc:  # network errors inside the library
                log.debug("fetch %s failed: %s", symbol, exc)
                raw = None
            if raw is not None and len(raw):
                return raw
            time.sleep(self.pause * (attempt + 1))
        return None


def _bars_needed(last: str | None, years: int) -> int:
    if last is None:
        return int(years * 250) + 60
    gap_days = (date.today() - date.fromisoformat(last)).days
    return max(15, int(gap_days * 5 / 7) + 10)


def _nice_factors() -> list[float]:
    bonus = {1 + k / n for n in range(1, 21) for k in range(1, min(n, 5) + 1)}   # k free shares for every n held
    splits = set(range(2, 21))
    ups = sorted(bonus | splits)
    return ups + [1 / f for f in ups]


NICE_FACTORS = _nice_factors()


def snap_factor(f: float) -> float:
    """Round a measured price ratio to the bonus or split ratio it almost certainly is (1.2497 → 1.25)."""
    best = min(NICE_FACTORS, key=lambda x: abs(x / f - 1))
    return round(best, 6) if abs(best / f - 1) < 0.005 else round(f, 4)


def rebase_info(conn: sqlite3.Connection, symbol: str, fresh: pd.DataFrame) -> dict | None:
    """How TradingView re-based a stock's past prices (bonus shares, split), or None if they still match.

    Returns {"factor": old price ÷ new price, "ex_date": first session on the new basis (None if unknown)}.
    """
    old = pd.read_sql_query(
        "SELECT date, close FROM prices WHERE symbol=? AND date >= ?", conn, params=(symbol, fresh["date"].min())
    )
    merged = old.merge(fresh[["date", "close"]], on="date", suffixes=("_old", "_new"))
    merged = merged[(merged["close_old"] > 0) & (merged["close_new"] > 0)].reset_index(drop=True)
    if len(merged) < 2:
        return None
    ratio = merged["close_old"] / merged["close_new"]
    # The latest stored bar may have been saved mid-session, so it can't prove a re-base on its own...
    moved = ((ratio - 1).abs() > 0.02) & (merged.index < len(merged) - 1)
    if moved.sum() < 2:
        return None
    # A re-base moves every earlier bar by the same ratio. A few odd bars are just a data correction.
    last_moved = moved[moved].index.max()
    if moved.loc[:last_moved].mean() < 0.9:
        return None
    factor = float(ratio[moved].median())
    # ...but it was re-based too if it moved by the same ratio.
    moved |= (ratio / factor - 1).abs() < 0.015
    later = fresh.loc[fresh["date"] > merged.loc[moved, "date"].max(), "date"]
    return {"factor": snap_factor(factor), "ex_date": later.min() if len(later) else None}


def fix_double_rebase(conn: sqlite3.Connection, symbols=None) -> list[str]:
    """TradingView sometimes divides a stock's last sessions before an ex-date twice (KORA's rights issue, ex 14 Oct
    2026: 11–13 Oct ÷ 1.8333², 7 Oct and before ÷ 1.8333), so the chart drops by the event's own factor between two
    sessions, a fall EGX's daily limit (±20%) never allows. Those sessions are multiplied back. Returns the fixed."""
    fixed = []
    for sym, ex_date, f in conn.execute("SELECT symbol, ex_date, factor FROM price_events WHERE factor > 1.3").fetchall():
        if symbols is not None and sym not in symbols:
            continue
        rows = conn.execute("SELECT date, open, close FROM prices WHERE symbol=? AND date < ? ORDER BY date DESC LIMIT 30",
                            (sym, ex_date)).fetchall()[::-1]
        start = next((b[0] for a, b in zip(rows, rows[1:]) if b[1] > 0 and abs(a[2] / b[1] / f - 1) < 0.03), None)
        if start:
            conn.execute("UPDATE prices SET open=open*?, high=high*?, low=low*?, close=close*? "
                         "WHERE symbol=? AND date>=? AND date<?", (f, f, f, f, sym, start, ex_date))
            fixed.append(sym)
    conn.commit()
    return fixed


def update_rights(conn: sqlite3.Connection, provider: PriceProvider | None = None, today: str | None = None) -> int:
    """The daily prices of the rights issues trading now (their dates: news.KNOWN_ACTIONS schedule), kept as
    rights_prices "KORA_r1" for their chart: TradingView (EGX:KORAR1) drops them once the issue is over."""
    from .news import KNOWN_ACTIONS
    today = today or date.today().isoformat()
    n = 0
    for k in KNOWN_ACTIONS:
        at = {s[2]: s[0] for s in k.get("schedule", [])}
        start, end = at.get("Rights trading starts"), at.get("Rights trading ends")
        if not start or not start <= today <= (date.fromisoformat(end) + timedelta(days=7)).isoformat():
            continue
        df = (provider or TvProvider()).fetch(f"{k['symbol']}R1", 40)
        if df is None:
            continue
        df = df[(df["date"] >= start) & (df["date"] <= end)]
        conn.executemany("INSERT OR REPLACE INTO rights_prices VALUES (?,?,?,?,?,?,?)",
                         [(f"{k['symbol']}_r1", *r) for r in df[["date", "open", "high", "low", "close", "volume"]].itertuples(index=False)])
        n += len(df)
    conn.commit()
    return n


def update_prices(
    conn: sqlite3.Connection,
    symbols: list[str],
    provider: PriceProvider | None = None,
    years: int = 5,
    workers: int = 4,
    progress: Callable[[int, int, str], None] | None = None,
    aliases: dict[str, str] | None = None,
) -> dict:
    """Download new bars for every symbol. Returns counts of updated / failed / never-traded symbols."""
    backup = provider is None          # TradingView's misses are tried on Mubasher (not with a test's provider)
    provider = provider or TvProvider(aliases=aliases)
    plan = {s: db.last_price_date(conn, s) for s in symbols}
    full_years = max(years, int(db.get_meta(conn, "history_years_loaded") or 0))  # keep a deeper download deep
    lock = threading.Lock()
    done, updated, failed, readjusted, not_traded = 0, [], [], [], []
    rebased: dict[str, dict] = {}

    def work(sym: str):   # a stock new to the agent gets as much history as the others
        return sym, provider.fetch(sym, _bars_needed(plan[sym], years if plan[sym] else full_years))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(work, s) for s in symbols]
        for fut in as_completed(futures):
            sym, df = fut.result()
            with lock:
                done += 1
                if df is None:
                    failed.append(sym)
                elif plan[sym] is None and float(df["volume"].sum()) == 0:
                    # A placeholder quote at par value with no volume: listed, but no trade has ever happened.
                    not_traded.append(sym)
                elif plan[sym] is not None and (info := rebase_info(conn, sym, df)):
                    # History was re-based; re-download the full series in the main thread below.
                    readjusted.append(sym)
                    rebased[sym] = info
                else:
                    db.upsert_prices(conn, sym, df)
                    updated.append(sym)
                if progress:
                    progress(done, len(symbols), sym)

    events = []
    for sym in readjusted:
        full = provider.fetch(sym, _bars_needed(None, full_years))
        if full is not None:
            db.delete_prices(conn, sym)
            db.upsert_prices(conn, sym, full)
            updated.append(sym)
            info = rebased[sym]
            ex_date = info["ex_date"] or full["date"].iloc[-1]
            db.add_price_event(conn, sym, ex_date, info["factor"])
            events.append({"symbol": sym, "ex_date": ex_date, "factor": info["factor"]})
        else:
            failed.append(sym)
    backed = from_mubasher(conn, [s for s in failed if plan[s]][:BACKUP_MAX], plan) if backup else []
    failed = [s for s in failed if s not in backed]
    updated += backed
    fix_double_rebase(conn, set(updated))

    notes = {s: KNOWN_STATUS.get(s, NOTE_NOT_FOUND) for s in failed if plan[s] is None}
    notes.update({s: NOTE_NEVER_TRADED for s in not_traded})
    today = date.today().isoformat()
    for sym in symbols:
        note = notes.get(sym)
        conn.execute(
            "UPDATE stocks SET price_missing_since=?, price_note=? WHERE symbol=?",
            (today if note else None, note, sym),
        )
    conn.commit()
    return {"updated": len(updated), "failed": sorted(failed), "readjusted": sorted(readjusted),
            "not_traded": sorted(not_traded), "events": events, "from_mubasher": sorted(backed)}


BACKUP_MAX = 10      # stocks a run tries on Mubasher when TradingView had nothing new


def from_mubasher(conn: sqlite3.Connection, symbols: list[str], last: dict[str, str | None]) -> list[str]:
    """New days for stocks TradingView missed, from Mubasher's daily prices (data/mubasher.py), when its close on
    the last stored day matches ours (within 2%: a re-based history waits for TradingView). Returns the ones filled."""
    if not symbols:
        return []
    from .mubasher import Fetcher, bars
    f, out = Fetcher(), []
    for sym in symbols:
        try:
            df = bars(f, sym)
        except Exception:      # Mubasher down too: they stay missing
            continue
        old = conn.execute("SELECT close FROM prices WHERE symbol = ? AND date = ?", (sym, last[sym])).fetchone()
        same = df[df["date"] == last[sym]] if df is not None else None
        if not old or same is None or same.empty or abs(float(same["close"].iloc[0]) / old[0] - 1) > 0.02:
            continue
        new = df[df["date"] > last[sym]]
        if len(new):
            db.upsert_prices(conn, sym, new)
            out.append(sym)
    return out


HOURLY_BARS = 1000   # about 8 months of hourly bars (EGX trades 5 a day), so about 400 four-hour bars


def update_intraday(conn: sqlite3.Connection, symbols: list[str], provider=None, workers: int = 4,
                    aliases: dict[str, str] | None = None) -> dict:
    """Download each stock's hourly bars for the 1-hour and 4-hour charts, replacing the stored ones. Only a chart
    needs them, so a stock that fails keeps what it had."""
    provider = provider or TvProvider(aliases=aliases)
    got, failed = 0, []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(provider.fetch_hourly, s, HOURLY_BARS): s for s in symbols}
        for fut in as_completed(futures):
            df = fut.result()
            if df is None or df.empty:
                failed.append(futures[fut])
            else:
                db.replace_intraday(conn, futures[fut], df)
                got += 1
    if got:
        db.set_meta(conn, "hourly_at", datetime.now().isoformat(timespec="seconds"))
    return {"updated": got, "failed": sorted(failed)}


def hourly_due(conn: sqlite3.Connection, every: timedelta = timedelta(minutes=50)) -> bool:
    """During a session the hourly bars are downloaded about once an hour: enough for hourly candles."""
    at = db.get_meta(conn, "hourly_at")
    return not at or intraday_behind(conn) or datetime.now() - datetime.fromisoformat(at) >= every


def intraday_behind(conn: sqlite3.Connection, symbol: str | None = None) -> bool:
    """True when the hourly bars (one stock's, or the newest of all) end before the last daily close stored."""
    where, args = ("WHERE symbol=?", (symbol,)) if symbol else ("", ())
    hourly = conn.execute(f"SELECT MAX(ts) FROM intraday {where}", args).fetchone()[0]
    daily = conn.execute(f"SELECT MAX(date) FROM prices {where}", args).fetchone()[0]
    return bool(daily) and (not hourly or hourly[:10] < daily)


_refreshing = threading.Lock()


def refresh_intraday(conn: sqlite3.Connection, symbol: str, provider=None, aliases: dict[str, str] | None = None) -> bool:
    """On your Mac, when a stock's 1-hour or 4-hour chart is opened: download its hourly bars first if they are
    missing or older than its last close. Returns whether new bars were stored."""
    if not intraday_behind(conn, symbol):
        return False
    with _refreshing:
        if not intraday_behind(conn, symbol):
            return False
        df = (provider or TvProvider(aliases=aliases)).fetch_hourly(symbol, HOURLY_BARS)
        if df is None or df.empty:
            return False
        db.replace_intraday(conn, symbol, df)
        return True


def four_hour(hourly: pd.DataFrame, session_start: int = 10) -> pd.DataFrame:
    """4-hour bars from hourly ones, as TradingView makes them for EGX: one from the 10:00 open to 14:00, then
    14:00 to the close."""
    if hourly.empty:
        return hourly
    ts = hourly.index
    start = ts.normalize() + pd.to_timedelta(session_start + (ts.hour - session_start) // 4 * 4, unit="h")
    g = hourly.groupby(start)
    return pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                         "close": g["close"].last(), "volume": g["volume"].sum()})


DEEP_YEARS = 10  # the prediction model learns from this much history


def extend_history(
    conn: sqlite3.Connection,
    symbols: list[str],
    years: int = DEEP_YEARS,
    provider: PriceProvider | None = None,
    workers: int = 4,
    progress: Callable[[int, int, str], None] | None = None,
    aliases: dict[str, str] | None = None,
) -> dict:
    """One-time deeper download: add the older bars so each stock has up to `years` of history.

    Stored bars are left alone. If TradingView re-based the stock's history meanwhile (bonus shares, split), the
    whole series is replaced and the event recorded, exactly as update_prices does.
    """
    provider = provider or TvProvider(aliases=aliases)
    first = {s: conn.execute("SELECT MIN(date) AS d FROM prices WHERE symbol=?", (s,)).fetchone()["d"] for s in symbols}
    todo = [s for s in symbols if first[s]]
    added, failed, events, done = 0, [], [], 0

    def work(sym: str):
        return sym, provider.fetch(sym, _bars_needed(None, years))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(work, s) for s in todo]
        for fut in as_completed(futures):
            sym, df = fut.result()
            done += 1
            if df is None:
                failed.append(sym)
            elif info := rebase_info(conn, sym, df):
                db.delete_prices(conn, sym)
                db.upsert_prices(conn, sym, df)
                ex_date = info["ex_date"] or df["date"].iloc[-1]
                db.add_price_event(conn, sym, ex_date, info["factor"])
                events.append({"symbol": sym, "ex_date": ex_date, "factor": info["factor"]})
            else:
                added += int((df["date"] < first[sym]).sum())
                db.upsert_prices(conn, sym, df)   # also fixes any stored bar TradingView has since corrected
            if progress:
                progress(done, len(todo), sym)
    fix_double_rebase(conn, set(todo) - set(failed))
    if len(failed) < max(1, len(todo) // 2):
        db.set_meta(conn, "history_years_loaded", str(years))
    return {"symbols": len(todo), "bars_added": added, "failed": sorted(failed), "events": events}


def load_all(conn: sqlite3.Connection, symbols: list[str]) -> dict[str, pd.DataFrame]:
    out = {}
    for s in symbols:
        df = db.load_prices(conn, s)
        if len(df):
            out[s] = df
    return out


def sanity_flags(df: pd.DataFrame, index_last: pd.Timestamp | None = None) -> list[str]:
    """Reasons to distrust a price series. Flagged stocks never get BUY signals."""
    flags = []
    if df.empty:
        return ["no data"]
    recent = df.tail(120)
    jumps = recent["close"].pct_change().abs()
    if (jumps > 0.30).any():
        when = jumps.idxmax().date()
        flags.append(f"unusual {jumps.max():.0%} one-day move on {when} (possible unadjusted split/bonus)")
    last60 = df.tail(60)
    if len(last60) and (last60["volume"] <= 0).mean() > 0.2:
        flags.append("frequent zero-volume days")
    if index_last is not None and df.index[-1] < index_last - timedelta(days=10):
        flags.append(f"stale data (last bar {df.index[-1].date()})")
    return flags


SCREENER = "https://scanner.tradingview.com/egypt/scan"


def live_market(aliases: dict[str, str] | None = None) -> dict:
    """Every EGX stock's session so far from TradingView's screener (about 15 minutes late), for the Money flow page:
    {at, rows: [[symbol, price, change, traded EGP, volume against its 10-day average]]}. The same as worker/bot.js flow."""
    import requests

    back = {v: k for k, v in {**TV_ALIASES, **{k.upper(): v.upper() for k, v in (aliases or {}).items()}}.items()}
    r = requests.post(SCREENER, json={"columns": ["name", "close", "change", "Value.Traded", "relative_volume_10d_calc"],
                                      "range": [0, 400]}, timeout=10)
    r.raise_for_status()
    rows = []
    for row in r.json().get("data") or []:
        name, price, change, value, rel = (row.get("d") or [None] * 5)[:5]
        if name and price and price > 0:
            rows.append([back.get(name, name), float(price), None if change is None else float(change) / 100,
                         float(value or 0), None if rel is None else float(rel)])
    return {"at": int(time.time() * 1000), "rows": rows}


def live_quotes(symbols: list[str], aliases: dict[str, str] | None = None) -> dict[str, dict]:
    """The latest price of a few stocks from TradingView's screener, about 15 minutes late during the session (the
    same as its own price boxes): {symbol: {price, change}}, change against the last close. Stocks it doesn't know
    are left out."""
    import requests

    names = {**TV_ALIASES, **{k.upper(): v.upper() for k, v in (aliases or {}).items()}}
    tv = {f"EGX:{names.get(s, s)}": s for s in symbols}
    if not tv:
        return {}
    r = requests.post(SCREENER, json={"symbols": {"tickers": list(tv)}, "columns": ["close", "change"]}, timeout=10)
    r.raise_for_status()
    out = {}
    for row in r.json().get("data") or []:
        price, change = (row.get("d") or [None, None])[:2]
        if row.get("s") in tv and price and price > 0:
            out[tv[row["s"]]] = {"price": float(price), "change": None if change is None else float(change) / 100}
    return out
