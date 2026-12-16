"""Telegram alerts: after each scan, the orders for the next session arrive on your phone.

Set up in Settings → Alerts. The admin creates one bot with @BotFather and pastes its token (kept in config.yaml,
only ever sent to api.telegram.org, never shown again). Each person then opens the bot through a one-time link
(t.me/<bot>?start=<code>) and presses Start, which tells the agent their chat. On your Mac you are both.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import math
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta

import pandas as pd
import requests

from egx_agent import breadth, config, db, holidays, layers, levels, portfolio, predict, scan
from egx_agent.data import news

from . import views

API = "https://api.telegram.org/bot{token}/{method}"
TOKEN_RE = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{30,60}$")
MAX_LEN = 4000  # Telegram allows 4096 characters per message
ICON = {"adjust": "⚠️", "sell": "🔴", "stop": "🔵", "review": "🟠", "buy": "🟢"}
KASHIF = {"compliant": "🟢", "non_compliant": "🔴", "awaiting": "🕐", "blocked": "🚫"}


class TelegramError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def call(token: str, method: str, **params):
    try:
        r = requests.post(API.format(token=token, method=method), json=params, timeout=20)
    except requests.RequestException:
        # The library's message contains the URL, and so the token: don't pass it on.
        raise TelegramError("Can't reach Telegram. Check your internet connection.") from None
    try:
        data = r.json()
    except ValueError:
        raise TelegramError(f"Telegram answered with an error ({r.status_code}).", r.status_code) from None
    if not data.get("ok"):
        if r.status_code in (401, 404):
            raise TelegramError("Telegram doesn't recognise this bot token. Copy it again from @BotFather.",
                                r.status_code)
        raise TelegramError(f"Telegram: {data.get('description') or r.status_code}", r.status_code)
    return data["result"]


def check_token(token: str) -> dict:
    token = token.strip()
    if not TOKEN_RE.match(token):
        raise TelegramError("That doesn't look like a bot token. It looks like 123456789:AAE…, "
                            "copied from @BotFather's message.")
    me = call(token, "getMe")
    return {"username": me.get("username"), "name": me.get("first_name")}


START_RE = re.compile(r"^/start\s+([A-Za-z0-9_-]{8,64})\s*$")
BELL_RE = re.compile(r"^/start\s+watch-([A-Za-z0-9]{2,12})\s*$", re.I)   # the website's bell (Picks)
KEEP_STARTS = 200


def new_link_code() -> str:
    return secrets.token_urlsafe(12)


def collect_starts(conn: sqlite3.Connection, token: str) -> dict:
    """Read the bot's new messages and remember every "/start <code>" (who pressed Start through which link).

    Messages are confirmed to Telegram once read, so the list never fills up; the codes are kept in the shared
    meta table because several people may connect at about the same time.
    """
    seen = json.loads(db.get_meta(conn, "telegram_starts") or "{}")
    offset = int(db.get_meta(conn, "telegram_update_offset") or 0)
    updates = call(token, "getUpdates", timeout=0, offset=offset or None, allowed_updates=["message"])
    for u in updates:
        offset = max(offset, int(u["update_id"]) + 1)
        msg = u.get("message") or {}
        chat = msg.get("chat") or {}
        m = START_RE.match(msg.get("text") or "")
        if m and chat.get("type") == "private":
            name = " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x)
            seen[m.group(1)] = {"id": str(chat["id"]), "name": name or chat.get("username") or "you", "at": _now()}
    if updates:
        seen = dict(sorted(seen.items(), key=lambda kv: kv[1]["at"])[-KEEP_STARTS:])
        db.set_meta(conn, "telegram_starts", json.dumps(seen))
        db.set_meta(conn, "telegram_update_offset", str(offset))
    return seen


def find_chat_by_code(conn: sqlite3.Connection, token: str, code: str) -> dict | None:
    """The chat that pressed Start through this person's link, or None if they haven't yet."""
    try:
        return collect_starts(conn, token).get(code)
    except TelegramError as exc:
        if exc.status != 409:
            raise
    # 409: the website's bot answers through its Cloudflare Worker (worker/bot.js), and Telegram hands the messages
    # only to it. The Worker notes each other /start, so ask it who pressed Start through this link.
    hook = (call(token, "getWebhookInfo").get("url") or "").removesuffix("/telegram")
    if not hook.startswith("https://"):
        raise TelegramError("Telegram gives this bot's messages to another program, so it can't be connected here.")
    try:
        r = requests.post(hook + "/started", json={"code": code}, timeout=20)
        found = r.json() if r.ok else {}
    except (requests.RequestException, ValueError):
        raise TelegramError("The bot's Cloudflare Worker didn't answer. Try again in a minute.") from None
    if not found.get("found"):
        return None
    return {"id": str(found["id"]), "name": found.get("name") or "you", "at": _now()}


def send(token: str, chat_id: str, text: str, buttons: list | None = None) -> None:
    params = dict(chat_id=chat_id, text=text, parse_mode="HTML", disable_web_page_preview=True)
    try:
        call(token, "sendMessage", **params, **({"reply_markup": {"inline_keyboard": buttons}} if buttons else {}))
    except TelegramError as exc:
        if not buttons or exc.status != 400:
            raise
        call(token, "sendMessage", **params)     # Telegram refused the buttons: the message matters more


# ------------------------------------------------------------------ the message

def _e(x) -> str:
    return html.escape(str(x), quote=False)


def _shariah(info: dict) -> str:
    egx = "EGX33 ✓" if info.get("egx33") else "EGX33 ✗"
    return f"{egx} · Kashif {KASHIF.get(info.get('kashif_status'), '–')}"


# The website's friends choose English or Arabic in Telegram (/lang; at first, their Telegram app's language).
MONTHS_AR = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
DAYS_AR = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]


def _date(day: str, lang: str = "en", weekday: bool = False) -> str:
    if lang != "ar":
        return views.nice_date(day, weekday)
    d = pd.Timestamp(day)
    return (f"{DAYS_AR[d.weekday()]} " if weekday else "") + f"{d.day} {MONTHS_AR[d.month - 1]}"


# The exit rules' notes (egx_agent/engine.py) in Arabic; anything else stays as written. In step with worker/bot.js.
NOTES_AR = [
    (r"^Trend break \(closed below 50-day average\)", "كسر الاتجاه (أغلق تحت متوسط 50 يومًا)"),
    (r"^Max hold reached \((\d+) trading days\)", r"انتهت مدة الاحتفاظ (\1 جلسة)"),
    (r"^Trailing stop", "الوقف المتحرك"), (r"^Breakeven stop", "وقف التعادل"), (r"^Stop-loss", "وقف الخسارة"),
    (r": closed at ([\d.]+), under your stop \(([\d.]+)\)", r": أغلق عند \1، تحت وقفك (\2)"),
    (r"^Big loss \(([-−]?[\d.]+%)\): back above its 20-day average on ([\d-]+)", r"خسارة كبيرة (\1): عاد فوق متوسط 20 يومًا يوم \2"),
    (r"^Big loss \(([-−]?[\d.]+%)\): no close above its 20-day average in (\d+) sessions",
     r"خسارة كبيرة (\1): لم يغلق فوق متوسط 20 يومًا خلال \2 جلسة"),
    (r"^Big loss \(([-−]?[\d.]+%)\): sell at the first close above its 20-day average \(([\d.]+) now\), by ([\d-]+) at the latest",
     r"خسارة كبيرة (\1): بع عند أول إغلاق فوق متوسط 20 يومًا (الآن \2)، وفي موعد أقصاه \3"),
    (r"^Target reached", "تم الوصول للهدف"), (r": sell at the next open", ": بع عند الافتتاح القادم"),
    (r": sell at the open \(flagged before ([\d-]+)\)", r": بع عند الافتتاح (ظهرت قبل \1)"),
    (r" \(gap down\)", " (فجوة هبوط)"), (r" \(gap up\)", " (فجوة صعود)"), (r" on ([\d-]+) at ([\d.]+)", r" يوم \1 عند \2"),
    (r"^Day (\d+): no \+1R move yet \(needs ([\d.]+)\)\. Consider exiting\.",
     r"اليوم \1: لم يتحرك +1R بعد (يحتاج \2). فكّر في الخروج."),
    (r"^Raise your stop to ([\d.]+)", r"ارفع وقفك إلى \1"), (r"^Stop ([\d.]+), target ([\d.]+)", r"الوقف \1، الهدف \2"),
]


def note_ar(text: str) -> str:
    for pattern, arabic in NOTES_AR:
        text = re.sub(pattern, arabic, text, count=1)
    return text


SWITCH_ICON = {"full": "🟢", "half": "🟡", "off": "🔴"}
SWITCH_AR = {"full": "حجم كامل", "half": "نصف الحجم", "off": "لا مشتريات جديدة"}


def _switch_line(v: dict, lang: str = "en") -> str:
    sw = v.get("switch")
    if not sw:
        return ""
    if lang == "ar":
        return f"مفتاح السوق: {SWITCH_ICON[sw['state']]} {SWITCH_AR.get(sw['state'], sw['label'])} (لاختيارات النموذج)"
    return f"Market switch: {SWITCH_ICON[sw['state']]} {sw['label']} (for the model's picks)"


def _back_line(m: dict, b: dict | None, lang: str = "en") -> str:
    """While new BUYs are off: what turns them back on. EGX30 must close above its 50-day EMA, and a close above
    today's EMA is above the new EMA too, so today's EMA is the level. And 40% of stocks above their 50-day average."""
    need = []
    ema, close = m.get("egx30_ema50"), m.get("egx30_close")
    if ema and close and close < ema:
        need.append(f"إغلاق EGX30 فوق {ema:,.0f} ({ema / close - 1:+.1%})" if lang == "ar" else
                    f"EGX30 closes above {ema:,.0f} ({ema / close - 1:+.1%})")
    if m.get("weak_breadth") and b:
        need.append(f"{breadth.SWITCH_OFF_BELOW:.0%} على الأقل من الأسهم فوق متوسط 50 يومًا (الآن {b['above50']:.0%})"
                    if lang == "ar" else
                    f"at least {breadth.SWITCH_OFF_BELOW:.0%} of stocks are above their 50-day average "
                    f"(now {b['above50']:.0%})")
    if not need:
        return ""
    return ("↩️ تعود إشارات الشراء بعد " + " و".join(need)) if lang == "ar" else \
        ("↩️ New BUYs come back once " + " and ".join(need))


MOOD_ICON = {"Extreme fear": "😱", "Fear": "😟", "Neutral": "😐", "Greed": "😀", "Extreme greed": "🤑"}
MOOD_AR = {"Extreme fear": "خوف شديد", "Fear": "خوف", "Neutral": "محايد", "Greed": "طمع", "Extreme greed": "طمع شديد"}


def _mood_line(d, lang: str = "en") -> str | None:
    """The fear & greed gauge (egx_agent/mood.py) in one line, or None before there's enough history."""
    x = views.mood_brief(d)
    if not x:
        return None
    s = round(x["score"])
    f = x.get("flows") if (x.get("flows") or {}).get("date") == x["date"] else None    # that session's, or none
    m = lambda v: f"{'+' if v > 0 else '−' if v < 0 else ''}{abs(v):,.{1 if abs(v) < 10 else 0}f}"   # noqa: E731
    if lang == "ar":
        return f"مزاج السوق: {MOOD_ICON[x['label']]} {MOOD_AR[x['label']]} ({s} من 100)" + (
            f"\nصافي الشراء: المصريون {m(f['egyptians'])} · العرب {m(f['arabs'])} · الأجانب {m(f['foreigners'])} مليون جنيه"
            if f else "")
    return f"Market mood: {MOOD_ICON[x['label']]} {x['label']} ({s} of 100)" + (
        f"\nNet buying: Egyptians {m(f['egyptians'])} · Arabs {m(f['arabs'])} · foreigners {m(f['foreigners'])} million EGP"
        if f else "")


def _caution_lines(items: list[dict], indent: str = "      ", lang: str = "en") -> list[str]:
    """A signal's or position's cautions (views.cautions_map), one short line each."""
    out, ar = [], lang == "ar"
    for c in items or []:
        day = _date(c["date"], lang) if c.get("date") else ""
        if c["kind"] == "ex_dividend":
            amt = (f" ({c['amount']:g} جنيه)" if ar else f" ({c['amount']:g} EGP)") if c.get("amount") else ""
            out.append(f"{indent}ℹ️ توزيع نقدي {day}{amt}: ينخفض السعر بقيمته صباح ذلك اليوم وتحصل عليه نقدًا؛ اخفض "
                       "الوقف بنفس القيمة في المساء السابق" if ar else
                       f"{indent}ℹ️ Ex-dividend {day}{amt}: the price drops by it that morning and you get it in cash; "
                       "lower the stop by the same amount the evening before")
        elif c["kind"] == "bad_news":
            out.append(f"{indent}⚠️ {'خبر' if ar else 'News'}: {_e(c['title'])} ({_e(c['source'])})")
        elif c["kind"] in ("bonus", "split"):
            out.append(f"{indent}ℹ️ {'أسهم منحة' if c['kind'] == 'bonus' else 'تجزئة'} {day}: يُعاد حساب السعر في ذلك اليوم"
                       if ar else
                       f"{indent}ℹ️ {'Bonus shares' if c['kind'] == 'bonus' else 'Split'} {day}: the price is re-based that day")
        elif c["kind"] == "rights":
            out.append(f"{indent}ℹ️ حق اكتتاب {day}: يحق لمن يملك السهم عند إغلاق الجلسة السابقة الاكتتاب في أسهم "
                       "جديدة، وينخفض السعر بقيمة الحق صباح ذلك اليوم. اكتتب أو بِع الحق في موعده وإلا تضيع قيمته"
                       if ar else
                       f"{indent}ℹ️ Rights issue {day}: holders at the close before can subscribe to new shares, and the "
                       "price drops by the right's value that morning. Subscribe or sell the rights in time, or their "
                       "value is lost")
    return out


def _pct(v: float) -> str:
    return f"{v:.1f}%"


def _short(v: float) -> str:
    return f"{v / 1e9:.1f}B" if abs(v) >= 1e9 else f"{v / 1e6:.1f}M" if abs(v) >= 1e6 else f"{v:,.0f}"


PERIODS = {"Annual": {"en": "Full year", "ar": "العام كاملًا"}, "Quarter 1": {"en": "Q1", "ar": "الربع الأول"},
           "Quarter 2 (Cumulative)": {"en": "6 months", "ar": "6 أشهر"},
           "Quarter 3 (Cumulative)": {"en": "9 months", "ar": "9 أشهر"}}   # Mubasher's names for results periods


def _result(x: dict, lang: str = "en") -> str:
    """A company's results in one line: the period, the profit, and the change from a year before."""
    ar, p, was = lang == "ar", x["profit"], x["before"]
    period = f"{PERIODS.get(x['period'], {}).get(lang, x['period'])} {x['year']}"
    if p is None:
        return f"نتائج {period}" if ar else f"{period} results"
    word = ("ربح" if p >= 0 else "خسارة") if ar else ("profit" if p >= 0 else "loss")
    head = f"نتائج {period}: {word} {_short(abs(p))} جنيه" if ar else f"{period} results: {word} of {_short(abs(p))} EGP"
    if was is not None and was < 0 <= p:
        return head + ("، بعد خسارة قبل عام" if ar else ", after a loss a year before")
    if was is not None and was > 0 > p:
        return head + ("، بعد ربح قبل عام" if ar else ", after a profit a year before")
    if x["change"] is None or was is None or was <= 0:
        return head
    return head + (f"، {x['change'] * 100:+.0f}% عن العام السابق" if ar else f", {x['change'] * 100:+.0f}% on a year before")


def changes_lines(d: views.Data, symbols: list[str], lang: str = "en", news_limit: int = 5) -> list[str]:
    """What changed for the stocks you hold since the session before (views.stock_changes): new headlines, a cash
    dividend or a bonus/rights issue announced, a big owner buying or selling, an insider's trade, results."""
    ch = views.stock_changes(d, symbols)["by_symbol"]
    ar, lines, heads = lang == "ar", [], []
    for sym in sorted(ch):
        c, b = ch[sym], f"<b>{_e(sym)}</b>"
        for x in c.get("dividends", []):
            lines.append(f"💵 {b}: توزيع نقدي {x['amount']:g} جنيه، الاستحقاق {_date(x['ex_date'], lang)}" if ar else
                         f"💵 {b}: cash dividend of {x['amount']:g} EGP announced, ex-date {_date(x['ex_date'])}")
        for x in c.get("actions", []):
            lines.append(f"📣 {b}: {_e(x['label'])}" + (f" ({_date(x['effective'], lang)})" if x["effective"] else ""))
        for m in c.get("owners", []):
            who, was, now = _e(m["holder"]), m["before"], m["after"]
            if ar:
                what = (f"مساهم كبير جديد بنسبة {_pct(now)}" if was is None else
                        f"خرج من قائمة كبار المساهمين (كان {_pct(was)})" if now is None else
                        f"{'رفع' if now > was else 'خفّض'} حصته من {_pct(was)} إلى {_pct(now)}")
            else:
                what = (f"new big owner with {_pct(now)}" if was is None else
                        f"no longer on the big owners list (had {_pct(was)})" if now is None else
                        f"{'raised' if now > was else 'cut'} its stake from {_pct(was)} to {_pct(now)}")
            lines.append(f"👤 {b}: {who} {what}")
        for x in c.get("insiders", []):
            v = _short((x["shares"] or 0) * (x["price"] or 0))
            lines.append((f"🕴 {b}: أحد المطّلعين {'اشترى' if x['side'] == 'buy' else 'باع'} {x['shares']:,.0f} سهم "
                          f"بسعر {x['price']:g} ({v} جنيه)، {_date(x['date'], lang)}") if ar else
                         (f"🕴 {b}: an insider {'bought' if x['side'] == 'buy' else 'sold'} {x['shares']:,.0f} shares "
                          f"at {x['price']:g} ({v} EGP), {_date(x['date'])}"))
        for x in c.get("results", []):
            lines.append(f"📊 {b}: {_result(x, lang)}")
        heads +=[{**n, "symbol": sym} for n in c.get("news", [])]
    heads.sort(key=lambda n: n["published"], reverse=True)
    dot = {1: "🟢", -1: "🔴"}
    return lines + [f"{dot.get(n['tone'], '⚪')} <b>{_e(n['symbol'])}</b>: {_e(n['title'])} "
                    f"({_e(news.SOURCES.get(n['source'], n['source']))})" for n in heads[:news_limit]]


def _cold_lines(d: views.Data, lang: str = "en") -> list[str]:
    """On a day with BUYs: a warning when the BUYs' live record is clearly worse than the tests (record.health:
    10 points or more fewer winners, after 30 ended)."""
    h = views.signal_record(d)["health"]
    if h["status"] != "cold":
        return []
    if lang == "ar":
        return ["", f"⚠️ آخر {h['closed']} إشارة ربحت {h['win_rate']:.0%} مقابل {h['test_win_rate']:.0%} في الاختبارات. "
                    "فكّر في مراكز أصغر حتى تتحسن."]
    return ["", f"⚠️ The last {h['closed']} signals won {h['win_rate']:.0%} against {h['test_win_rate']:.0%} in the tests. "
                "Consider smaller positions until they recover."]


def _market_head(d: views.Data, m: dict, scan_date: str, blocked, lang: str = "en", back: bool = False) -> list[str]:
    """The top of both evening messages (yours and the friends'): the close, EGX30 and whether buys are on, breadth
    and its switch, what turns new BUYs back on (back, the friends' message; yours says it under the orders) and the
    market mood."""
    ar = lang == "ar"
    if ar:
        mood = ("🔴 تجنب المخاطر" + (": لا مشتريات جديدة" if blocked else "")) if m.get("risk_off") else "🟢 السوق جيد"
        lines = [f"📊 <b>EGX Agent · إغلاق {_date(scan_date, lang, True)}</b>"]
    else:
        mood = ("🔴 Risk-off" + (": no new buys" if blocked else "")) if m.get("risk_off") else "🟢 Market OK"
        lines = [f"📊 <b>EGX Agent · {views.nice_date(scan_date, True)} close</b>"]
    lines.append(f"EGX30 {m['egx30_close']:,.0f}  {'▼' if m['egx30_change'] < 0 else '▲'} {m['egx30_change']:+.1%} · {mood}")
    b = views.breadth_data(d)
    if b:
        v = breadth.verdict(b, m.get("egx30_off", m.get("risk_off")))
        if v["change_week"] is None:
            week = ""
        else:
            week = f" ({v['change_week'] * 100:+.0f} {'نقطة في أسبوع' if ar else 'pts in a week'})"
        lines.append(f"الاتساع: {b['above50']:.0%} من الأسهم فوق متوسط 50 يومًا{week}" if ar else
                     f"Breadth: {b['above50']:.0%} of stocks above their 50-day average{week}")
        lines.append(_switch_line(v, lang))
    if back and blocked and (line := _back_line(m, b, lang)):
        lines.append(line)
    if line := _mood_line(d, lang):
        lines.append(line)
    return lines


def bot_positions(d: views.Data, cfg: dict) -> list[dict] | None:
    """Your open positions from the portfolio you keep on the site (synced through the bot), so the Mac's orders match
    it; None when the bot's address isn't set here, it doesn't answer, or your portfolio isn't linked (then the Mac's
    own record)."""
    url, token, chat = (str(cfg.get(k) or "").strip() for k in ("telegram_worker_url", "telegram_token", "telegram_chat_id"))
    if not (url and token and chat):
        return None
    try:
        book = worker_call(url, token, f"/mine?chat={chat}").get("book")
    except (TelegramError, AttributeError):
        return None
    return views.book_positions(d, book) if isinstance(book, dict) else None


def build_message(d: views.Data, positions: list[dict] | None = None) -> tuple[str, bool]:
    """The scan summary as Telegram HTML, and whether it asks you to do anything. `positions`: your own from the site
    (bot_positions) instead of the Mac's record."""
    m = views.market_info(d.conn)
    o = views.orders(d, positions)
    if not m or not o:
        return "<b>EGX Agent</b>\nNo scan yet. Open the dashboard and press Run scan.", False
    head = _market_head(d, m, o["scan_date"], o["blocked"])

    preds = views.predictions(d)
    warn = views.cautions_map(d)
    body = ["", f"📋 <b>Orders for {views.nice_date(o['session'], True)}</b>"]
    for it in o["items"]:
        body.append("")
        body.append(f"{ICON[it['kind']]} <b>{_e(it['title'])}</b>")
        body.append(_e(it["detail"]))
        if it["kind"] == "buy":
            if it.get("source") == "model":
                body.append("🎯 A prediction-model pick (its top picks that pass the checks are BUYs too)")
            body.append(_shariah(it["info"]))
            body += _caution_lines(warn.get(it["symbol"]), "")
            pr = preds["by_symbol"].get(it["symbol"])
            if pr and pr.get("p10") is not None and preds["base"].get(10):
                rank = f"#{pr['rank10']:.0f} of {preds['count']}, " if pr.get("rank10") else ""
                body.append(f"Model: {rank}{pr['p10']:.0%} chance of target before stop in 2 weeks "
                            f"(average stock {preds['base'][10]:.0%})" if pr.get("top10") else
                            f"Model: {rank}not one of its top picks today")
    if any(it["kind"] == "buy" for it in o["items"]):
        body += _cold_lines(d)
    if not o["items"]:
        body.append("Nothing to do. " + ("No new buys while EGX30 is below its 50-day average." if o["blocked"]
                                         else "No BUY signals at this close."))
        if o["blocked"] and (line := _back_line(m, views.breadth_data(d))):
            body.append(line)
    tail = []
    if o["holds"]:
        tail.append("Holding: " + ", ".join(f"{h['symbol']} (stop {views.px(h['stop'])})" for h in o["holds"]))
    if o["skipped"]:
        tail.append("Not bought: " + ", ".join(f"{s['symbol']} ({_e(s['note'])})" for s in o["skipped"]))
    held = sorted({p["symbol"] for p in (views.open_positions(d) if positions is None else positions)})
    held_warn = [ln for sym in held for ln in _caution_lines(warn.get(sym), f"<b>{_e(sym)}</b> ")
                 if "Ex-dividend" in ln or "re-based" in ln or "Rights" in ln]
    held_news = changes_lines(d, held)
    if held_warn or held_news:
        tail += ["", "💼 <b>Your stocks</b>"] + held_warn + held_news
    paper = portfolio.account_summary(d.conn, "paper", d.cfg, d.closes())
    if paper["open_count"] or paper["realized"]:
        tail.append(f"🧪 Paper account {paper['equity']:,.0f} EGP ({paper['return_pct']:+.1%})")
    tail = ([""] + tail if tail else []) + ["", "<i>Rules-based signals, not investment advice.</i>"]

    text = "\n".join(head + body + tail)
    while len(text) > MAX_LEN and len(body) > 3:  # a very long list: keep the most urgent, drop from the end
        body = body[:-2]
        text = "\n".join(head + body + ["…more on the dashboard."] + tail)
    return text, bool(o["items"])


def build_site_message(d: views.Data, site_url: str = "", lang: str = "en", personal: list[str] | None = None) -> str:
    """The GitHub Pages site's message, sent to each friend who connected Telegram: the day's signals for everyone,
    without share counts (each person sizes them with their own numbers on the site). `personal`: the friend's own
    positions (personal_part), when their portfolio is linked to the bot; None when it isn't."""
    ar = lang == "ar"
    m = views.market_info(d.conn)
    scan_date, df = views.current_scan(d.conn)
    if not m or not scan_date:
        return "<b>EGX Agent</b>\n" + ("لا يوجد فحص بعد." if ar else "No scan yet.")
    rows = views.records(df)
    buys = [r for r in rows if r["action"] == "BUY"]
    session = views.sessions_after(scan_date, 1)
    blocked = m.get("risk_off") and d.cfg.get("riskoff_block_buys")
    lines = _market_head(d, m, scan_date, blocked, lang, back=True)
    preds = views.predictions(d)
    warn = views.cautions_map(d)
    if ar:
        lines += ["", f"🟢 <b>إشارات الشراء لجلسة {_date(session, lang, True)}</b>" if buys
                  else "⚪ <b>لا توجد إشارات شراء</b> عند هذا الإغلاق."]
    else:
        lines += ["", f"🟢 <b>BUY signals for {views.nice_date(session, True)}</b>" if buys
                  else "⚪ <b>No BUY signals</b> at this close."]
    for r in sorted(buys, key=views.signal_order):      # the order money goes in: the model's rank first
        lines += ["", _buy_line(r, lang)]
        extra = [f"{'التقييم' if ar else 'score'} {r['score']:.0f}", _shariah(d.info(r["symbol"]))]
        pr = preds["by_symbol"].get(r["symbol"])
        if pr and pr.get("p10") is not None and preds["base"].get(10):
            if ar:
                extra.append(f"من أفضل اختيارات النموذج {pr['p10']:.0%} (المتوسط {preds['base'][10]:.0%})"
                             if pr.get("top10") else "ليس من أفضل اختيارات النموذج")
            else:
                extra.append(f"model top pick {pr['p10']:.0%} (avg {preds['base'][10]:.0%})" if pr.get("top10")
                             else "not a model top pick")
        lines.append(" · ".join(extra))
        lines += _caution_lines(warn.get(r["symbol"]), "", lang=lang)
    if buys:
        lines += _cold_lines(d, lang)
    near = sorted((r for r in rows if r["action"] != "BUY"), key=views.signal_order)
    if near:              # the site's "Close to a BUY" list: the first few by the same order
        names, more = [_e(r["symbol"]) for r in near[:3]], len(near) - 3
        lines += ["", f"👀 <b>قريبة من الشراء</b>: {'، '.join(names)}" + (f" و{more} أخرى" if more > 0 else "") + "." if ar else
                  f"👀 <b>Close to a BUY</b>: {', '.join(names)}" + (f" and {more} more" if more > 0 else "") + "."]
    if week := _week_line(d, lang):
        lines.append(("" if near else "\n") + "📅 " + week)
    lines += whale_lines(d, lang)
    if personal:
        lines += personal
    if ar:
        foot = ("عدد الأسهم لكل صفقة وفلتر الشريعة على الموقع." if personal is not None else
                "افتح الموقع لعدد الأسهم وفلتر الشريعة وما تفعله في مراكزك، أو اربط محفظتك (الإعدادات ← ربط تيليجرام) "
                "لتصلك أوامرك هنا.")
        lines += ["", f"<i>{foot}</i>" + (f"\n{site_url}" if site_url else ""), "",
                  "<i>إشارات مبنية على قواعد، وليست نصيحة استثمارية. أرسل /stop لإيقاف هذه الرسائل.</i>"]
    else:
        foot = ("Your share counts and Shariah filter are on the site." if personal is not None else
                "Open the site for your share counts, your Shariah filter and what to do with your own positions, "
                "or link your portfolio (Settings → Connect Telegram) to get your orders here.")
        lines += ["", f"<i>{foot}</i>" + (f"\n{site_url}" if site_url else ""), "",
                  "<i>Rules-based signals, not investment advice. Send /stop to stop these messages.</i>"]
    text = "\n".join(lines)
    return text if len(text) <= MAX_LEN else text[:MAX_LEN - 20] + ("\n…المزيد على الموقع." if ar else "\n…more on the site.")


WHALES_SHOWN = 6     # names per line in the message; the rest are on the site's Money flow tab


def whale_lines(d: views.Data, lang: str = "en") -> list[str]:
    """The site's whale footprints (views.footprints) in a few lines: stocks whose last 20 sessions look like a big
    player buying or selling steadily, and a huge day with a flat price. [] when there are none."""
    ar = lang == "ar"
    feet = (views.money_flow(d) or {}).get("footprints") or []
    if not feet:
        return []
    groups = [("🟢", "علامات شراء" if ar else "Signs of buying", ("quiet_buying", "buying_streak")),
              ("🔴", "علامات بيع" if ar else "Signs of selling", ("quiet_selling", "selling_streak")),
              ("⚪", "حجم ضخم والسعر ثابت" if ar else "Huge volume, flat price", ("big_flat",))]
    lines = ["", "🐋 <b>آثار الحيتان</b> (آخر 20 جلسة)" if ar else "🐋 <b>Whale footprints</b> (last 20 sessions)"]
    for dot, name, kinds in groups:
        rows = [r for r in feet if any(k in kinds for k in r["kinds"])]
        if not rows:
            continue
        def tag(r):
            b = r.get("big") if "big_flat" in kinds else None
            return f"<b>{_e(r['symbol'])}</b>" + (f" ({_date(b['date'], lang)}، {b['x']:.1f}×)" if b and ar else
                                                  f" ({_date(b['date'])}, {b['x']:.1f}×)" if b else "")
        more = len(rows) - WHALES_SHOWN
        names = ("، " if ar else ", ").join(tag(r) for r in rows[:WHALES_SHOWN])
        lines.append(f"{dot} {name}: {names}" + ((f" و{more} أخرى" if ar else f" and {more} more") if more > 0 else ""))
    lines.append("<i>آثار وليست إشارات. في الاختبارات لم تختر أسهمًا رابحة.</i>" if ar else
                 "<i>Footprints, not signals. In tests they didn't pick winners.</i>")
    return lines


def _week_line(d: views.Data, lang: str = "en") -> str | None:
    """Next week's three best chances (the site's Predictions → Next week), or, in a weak market, to skip short trades."""
    wk, lt = predict.WEEK, predict.latest(d.conn)
    if lt.empty or f"p{wk}" not in lt or lt[f"p{wk}"].isna().all():
        return None
    ar = lang == "ar"
    if "level" in lt and (lt["level"] == "weak").any():
        return ("الأسبوع القادم: السوق ضعيف، الأفضل تجنب الصفقات القصيرة (/week)." if ar else
                "Next week: weak market, better to skip short trades (/week).")
    best = lt.dropna(subset=[f"p{wk}"]).sort_values(f"rank{wk}").head(3)
    names = ("، " if ar else ", ").join(f"{_e(s)} {r[f'p{wk}']:.0%}" for s, r in best.iterrows())
    return f"أفضل فرص الأسبوع القادم: {names} (/week)." if ar else f"Next week's best chances: {names} (/week)."


def _buy_line(r: dict, lang: str = "en") -> str:
    lv = (views.px(r["entry_high"]), views.px(r["stop"]), views.px(r["target"]))
    if lang == "ar":
        pick = " (اختيار النموذج)" if r.get("source") == "model" else ""
        return f"🟢 <b>{_e(r['symbol'])}</b>{pick}\nاشترِ حتى <b>{lv[0]}</b> · الوقف {lv[1]} · الهدف {lv[2]}"
    pick = " (model pick)" if r.get("source") == "model" else ""
    return f"🟢 <b>{_e(r['symbol'])}</b>{pick}\nBuy up to <b>{lv[0]}</b> · stop {lv[1]} · target {lv[2]}"


def personal_part(d: views.Data, positions: list[dict], lang: str = "en") -> tuple[list[str], bool]:
    """A linked friend's own positions (views.book_positions) for the evening message: what to do at the next
    session, most urgent first, as the orders list on the site. Also whether there is anything to do."""
    o = views.orders(d, positions) if positions else None
    if not o:
        return [], False
    items = _order_items(o, positions, lang)
    lines = ["", "💼 <b>مراكزك</b>" if lang == "ar" else "💼 <b>Your positions</b>"]
    for kind, title, detail in items:
        lines += [f"{ICON[kind]} <b>{title}</b>", _e(detail)]
    if o["holds"]:
        ar = lang == "ar"
        lines.append(("تحتفظ بـ: " if ar else "Holding: ") + ("، " if ar else ", ").join(
            f"{_e(h['symbol'])} ({'الوقف' if ar else 'stop'} {views.px(h['stop'])}، {'اليوم' if ar else 'day'} {h['day']})"
            if ar else f"{_e(h['symbol'])} (stop {views.px(h['stop'])}, day {h['day']})" for h in o["holds"]))
    if new := changes_lines(d, sorted({p["symbol"] for p in positions}), lang, 3):
        lines += ["", "🆕 <b>جديد في أسهمك</b>" if lang == "ar" else "🆕 <b>New for your stocks</b>"] + new
    return lines, bool(items)


def break_line(day: str, lang: str = "en") -> str | None:
    """On the last session before a break (a Thursday, or the day before a holiday), the same fact as Home's line
    (pages/today.js): tested on EGX30 since 2016 (10 Nov 2026), these days rose more often, by about a round trip's fees."""
    d = date.fromisoformat(day)
    gap = (date.fromisoformat(holidays.sessions_after(day, 1)) - d).days
    if gap > (3 if d.weekday() == 3 else 1):
        return ("📅 اليوم آخر جلسة قبل عطلة رسمية. منذ 2016 ارتفع EGX30 في 63% من هذه الأيام (53% في الأيام الأخرى)، "
                "بمتوسط +0.4%: تقريبًا ما تكلّفه عمولات شراء وبيع. معلومة عن التوقيت، وليست صفقة." if lang == "ar" else
                "📅 Today is the last session before a holiday. Since 2016 EGX30 rose on 63% of these days (53% of other "
                "days), +0.4% on average: about what a buy and a sell cost in fees. A fact about timing, not a trade.")
    if d.weekday() == 3:
        return ("📅 اليوم آخر جلسة قبل عطلة نهاية الأسبوع. منذ 2016 ارتفع EGX30 في 60% من أيام الخميس (52% في الأيام "
                "الأخرى)، بمتوسط +0.2%: أقل مما تكلّفه عمولات شراء وبيع. معلومة عن التوقيت، وليست صفقة." if lang == "ar" else
                "📅 Today is the last session before the weekend. Since 2016 EGX30 rose on 60% of Thursdays (52% of other "
                "days), +0.2% on average: less than a buy and a sell cost in fees. A fact about timing, not a trade.")
    return None


def morning_message(d: views.Data, positions: list[dict], lang: str = "en") -> str | None:
    """The reminder the Worker sends at 9:30 Cairo, before the session the last close's orders are for: what to do at
    the open (a linked friend's own orders, then the BUY signals) and, before a break, break_line; None when there's
    nothing of either."""
    scan_date, df = views.current_scan(d.conn)
    if not scan_date:
        return None
    o = views.orders(d, positions) if positions else None
    items = _order_items(o, positions, lang) if o else []
    buys = sorted((r for r in views.records(df) if r["action"] == "BUY"), key=views.signal_order)
    brk = break_line(views.sessions_after(scan_date, 1), lang)
    if not items and not buys and not brk:
        return None
    ar = lang == "ar"
    lines = [f"☀️ <b>{'قبل الافتتاح' if ar else 'Before the open'}</b> · "
             f"{'من إغلاق' if ar else 'from the'} {_date(scan_date, lang, True) if ar else views.nice_date(scan_date, True)}"
             f"{'' if ar else ' close'}"]
    if items:
        lines += [""] + [f"{ICON[kind]} {title}" for kind, title, _ in items]
    for r in buys:
        lines += ["", _buy_line(r, lang)]
    if brk:
        lines += ["", brk]
    foot = ("عدد الأسهم لكل صفقة على الموقع. " if ar else "Your share counts are on the site. ") if buys else ""
    lines += ["", f"<i>{foot}{'/morning off يوقف هذا التذكير.' if ar else '/morning off stops this reminder.'}</i>"]
    text = "\n".join(lines)
    return text if len(text) <= MAX_LEN else text[:MAX_LEN - 20] + "\n…"


def _order_items(o: dict, positions: list[dict], lang: str) -> list[tuple[str, str, str]]:
    """views.orders' items for your own positions (the BUYs are for everyone, without share counts), each
    (kind, title, detail) in the friend's language; the English title is HTML-escaped here."""
    ar = lang == "ar"
    items = [it for it in o["items"] if it["kind"] != "buy"]
    days = {p["symbol"]: p["day"] for p in positions}
    out = []
    for it in items:
        sym = _e(it["symbol"])
        if not ar:
            title, detail = it["title"], it["detail"]
        elif it["kind"] == "adjust" and it.get("rights"):
            title = f"سجّل ما تفعله بحقوق اكتتاب {sym}"
            detail = (f"لديك {it['rights']:,} حق اكتتاب. بعد أن تكتتب أو تبيعها، سجّل ذلك في صفحة محفظتي. "
                      "لا يمكن فحص الوقف حتى تفعل.")
        elif it["kind"] == "adjust":
            title = f"حدّث {sym} لأسهم المنحة أو التجزئة"
            detail = "على صفحة محفظتي أدخل عدد الأسهم التي تملكها الآن. لا يمكن فحص الوقف حتى تفعل."
        elif it["kind"] == "sell":
            title, detail = f"بع كل {it['shares']:,} من {sym} عند الافتتاح", note_ar(it["detail"])
        elif it["kind"] == "stop" and it["key"].startswith("exdiv:"):
            amount = it["from"] - it["to"]
            title = f"اخفض وقف {sym} إلى {views.px(it['to'])} قبل الافتتاح"
            detail = (f"{sym} يصرف توزيعًا نقديًا: يفتح السعر أقل بحوالي {amount:g} جنيه وتحصل على {amount:g} جنيه "
                      "للسهم. يخفض الوكيل الوقف والهدف بنفس القيمة حتى لا يبيع الهبوط وحده.")
        elif it["key"].startswith("bounce:"):
            title, detail = f"بع {sym} عند الارتداد: عند أول إغلاق فوق {views.px(it['level'])}", note_ar(it["detail"])
        elif it["kind"] == "stop":
            title = f"ارفع وقف {sym} إلى {views.px(it['to'])}"
            detail = f"كان {views.px(it['from'])}. بع إذا هبط السعر إلى {views.px(it['to'])}."
        else:
            title, detail = f"قرّر بشأن {sym}: اليوم {days.get(it['symbol'], '')} بدون تقدم", note_ar(it["detail"])
        out.append((it["kind"], title if ar else _e(title), detail))
    return out


# ------------------------------------------------------------------ the website: a message to each friend
# Each friend presses "Connect Telegram" on the site, which opens t.me/<bot>?start=<the site's code>. The code comes
# from the site's password (static_site.telegram_code), so only people who can open the site have it, and changing
# the password disconnects everyone until they press the new link. The GitHub job reads the bot's messages a few
# times a day. It doesn't confirm them to Telegram (your Mac's copy reads the same bot): it remembers the last one
# it handled instead, and ignores any other /start (like your Mac's own link).
STOP_RE = re.compile(r"^/stop(@\w+)?\s*$")
WELCOME = ("✅ <b>Connected.</b> After each EGX close you'll get the day's signals here. Your share counts are on "
           "the website.\nSend /help for alerts on the stocks you follow, or /stop to stop.")
STOPPED = "Stopped. To start again, open the website → Settings → Connect Telegram."
RESET = ("The website's password has changed, so these messages have stopped. Open the website with the new "
         "password → Settings → Connect Telegram to get them again.")


def _fingerprint(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()[:16]


def _subscribers(conn: sqlite3.Connection) -> dict:
    return json.loads(db.get_meta(conn, "site_subscribers") or "{}")


def _reply(token: str, chat_id: str, text: str) -> None:
    try:
        send(token, chat_id, text)
    except TelegramError:
        pass  # only a courtesy: the next message tries again


# Alerts for the stocks a friend follows: sent after a close, when the stock gets a BUY signal or closes past a price.
WATCH_RE = re.compile(r"^/watch(?:@\w+)?\s+([A-Za-z0-9]{2,12})(?:\s+([0-9]+(?:[.,][0-9]+)?|levels|layers))?\s*$", re.I)
UNWATCH_RE = re.compile(r"^/unwatch(?:@\w+)?\s+([A-Za-z0-9]{2,12})(?:\s+(buy|levels|layers))?\s*$", re.I)   # a kind: only that alert
LIST_RE = re.compile(r"^/(?:list|alerts)(?:@\w+)?\s*$", re.I)
WEEKLY_RE = re.compile(r"^/weekly(?:@\w+)?\s+(on|off)\s*$", re.I)
QUIET_RE = re.compile(r"^/quiet(?:@\w+)?(?:\s+(on|off))?\s*$", re.I)
MORNING_RE = re.compile(r"^/morning(?:@\w+)?(?:\s+(on|off))?\s*$", re.I)
LANG_RE = re.compile(r"^/lang(?:@\w+)?(?:\s+(\S+))?\s*$", re.I)
LANG_WORDS = {"ar": "ar", "arabic": "ar", "عربي": "ar", "العربية": "ar", "en": "en", "english": "en", "انجليزي": "en",
              "الإنجليزية": "en"}
MAX_ALERTS = 20


def _lang_of(msg: dict) -> str | None:
    """The language of the person's Telegram app, if it says: "ar" or "en"."""
    code = str((msg.get("from") or {}).get("language_code") or "")
    return ("ar" if code.startswith("ar") else "en") if code else None
HELP = ("<b>Alerts for the stocks you follow</b>, checked after each close:\n"
        "/watch COMI: when COMI gets a BUY signal\n"
        "/watch COMI 45: when COMI closes above 45 (or below, if 45 is under today's price)\n"
        "/watch COMI levels: when COMI closes near a strong support (a place to buy) or reaches resistance "
        "(a place to take profit)\n"
        "/watch COMI layers: when COMI reaches 6 of the 7 layers (a checklist, not a BUY signal)\n"
        "/unwatch COMI: stop COMI's alerts (/unwatch all: every alert)\n"
        "/list: your alerts\n"
        "/weekly off: no Thursday summary (/weekly on to have it again)\n"
        "/stop: stop all messages\n"
        "I read messages every few hours, so a reply can take up to 3 hours.")


def _alert_key(a) -> tuple:
    return a["chat_id"], a["symbol"], a["kind"]


def _drop_alert(conn: sqlite3.Connection, key: tuple) -> None:
    conn.execute("DELETE FROM watch_alerts WHERE chat_id=? AND symbol=? AND kind=?", key)


def forget_alerts(conn: sqlite3.Connection, chat_id: str, symbol: str | None = None, kind: str | None = None) -> int:
    """Remove a chat's alerts (all, one stock's, or one kind of one stock's). Returns how many there were."""
    if symbol and kind:
        return conn.execute("DELETE FROM watch_alerts WHERE chat_id=? AND symbol=? AND kind=?",
                            (chat_id, symbol, kind)).rowcount
    if symbol:
        return conn.execute("DELETE FROM watch_alerts WHERE chat_id=? AND symbol=?", (chat_id, symbol)).rowcount
    return conn.execute("DELETE FROM watch_alerts WHERE chat_id=?", (chat_id,)).rowcount


def _alert_text(a) -> str:
    if a["kind"] == "buy":
        return f"{a['symbol']}: a BUY signal"
    if a["kind"] == "levels":
        return f"{a['symbol']}: near support or resistance"
    if a["kind"] == "layers":
        return f"{a['symbol']}: reaches 6 of the 7 layers"
    return f"{a['symbol']}: a close {a['kind']} {views.px(a['price'])}"


def watch_command(conn: sqlite3.Connection, chat_id: str, text: str) -> str | None:
    """A connected friend's alert command: the reply, or None when the message isn't a command."""
    if not text.startswith("/"):
        return None
    if LIST_RE.match(text):
        rows = conn.execute("SELECT * FROM watch_alerts WHERE chat_id=? ORDER BY symbol, kind", (chat_id,)).fetchall()
        if not rows:
            return "You have no alerts yet.\n\n" + HELP
        return "<b>Your alerts</b>\n" + "\n".join(_e(_alert_text(a)) for a in rows)
    m = UNWATCH_RE.match(text)
    if m:
        sym = m.group(1).upper()
        n = forget_alerts(conn, chat_id, None if sym == "ALL" else sym, (m.group(2) or "").lower() or None)
        if sym == "ALL":
            conn.commit()
            return f"Removed all your alerts ({n})." if n else "You have no alerts."
        conn.commit()
        return f"Removed {n} alert{'s' if n != 1 else ''} for {_e(sym)}." if n else f"You have no alert for {_e(sym)}."
    m = WATCH_RE.match(text)
    if not m:
        return HELP
    sym = m.group(1).upper()
    if not conn.execute("SELECT 1 FROM stocks WHERE symbol=?", (sym,)).fetchone():
        return f"I don't know {_e(sym)}. Use the stock's EGX symbol, like COMI."
    have = conn.execute("SELECT COUNT(*) FROM watch_alerts WHERE chat_id=?", (chat_id,)).fetchone()[0]
    if have >= MAX_ALERTS:
        return f"You already have {MAX_ALERTS} alerts. Remove some with /unwatch first."
    last = conn.execute("SELECT close FROM prices WHERE symbol=? ORDER BY date DESC LIMIT 1", (sym,)).fetchone()
    if m.group(2) is None:
        kind, price = "buy", None
        reply = f"OK: I'll tell you when {sym} gets a BUY signal, after any close."
    elif m.group(2).lower() == "levels":
        kind, price = "levels", None
        reply = (f"OK: I'll tell you when {sym} closes near a strong support or reaches resistance "
                 "(the levels on its page on the website).")
    elif m.group(2).lower() == "layers":
        kind, price = "layers", None
        reply = f"OK: I'll tell you when {sym} reaches 6 of the 7 layers at a close (a checklist, not a BUY signal)."
    else:
        price = float(m.group(2).replace(",", "."))
        if last is None:
            return f"There are no prices for {_e(sym)} yet, so I can't watch its price."
        kind = "above" if price > last["close"] else "below"
        reply = (f"OK: I'll tell you when {sym} closes {kind} {views.px(price)} "
                 f"(last close {views.px(last['close'])}).")
    conn.execute("INSERT OR REPLACE INTO watch_alerts(chat_id, symbol, kind, price, created, fired) VALUES "
                 "(?,?,?,?,?,NULL)", (chat_id, sym, kind, price, _now()))
    conn.commit()
    return reply


NEAR_SUPPORT = 0.015    # a close this close above a strong support zone's top (or inside it) is "near support"


def level_touch(d: views.Data, symbol: str, data_date: str, lang: str = "en") -> dict | None:
    """Did the close on `data_date` come near a strong support or reach a strong resistance (levels.py)?
    {key, text}: the key names the zone, so the same touch isn't sent again day after day."""
    ind = d.indicators(symbol)
    if ind.empty or str(ind.index[-1].date()) != data_date:
        return None
    p = levels.plan_at(ind, d.cfg)
    if not p:
        return None
    c, name = p["close"], _e(symbol)
    sup = next((z for z in p["supports"] if z["strength"] >= levels.SOLID), None)
    res = next((z for z in p["resistances"] if z["strength"] >= levels.SOLID), None)
    if lang == "ar" and sup and c <= sup["high"] * (1 + NEAR_SUPPORT):
        return {"key": f"support {sup['price']:.2f}", "text": (
            f"🔔 <b>{name}</b> · قرب الدعم\nأغلق عند {views.px(c)} يوم {_date(data_date, lang)}، قرب الدعم عند "
            f"<b>{views.px(sup['price'])}</b> ({_e(', '.join(sup['sources'][:2]))}).\nدخل المشترون هناك من قبل؛ وإغلاق أقل "
            f"منه بوضوح يكسره.\nوقف الرسم البياني {views.px(p['stop'])} · الهدف {views.px(p['target'])}")}
    if lang == "ar" and res and c >= res["low"] * 0.99:
        return {"key": f"resistance {res['price']:.2f}", "text": (
            f"🔔 <b>{name}</b> · عند المقاومة\nأغلق عند {views.px(c)} يوم {_date(data_date, lang)}، عند المقاومة "
            f"<b>{views.px(res['price'])}</b> ({_e(', '.join(res['sources'][:2]))}).\nدخل البائعون هناك من قبل: مكان لجني "
            "بعض الربح، أو انتظر إغلاقًا واضحًا فوقها.")}
    if sup and c <= sup["high"] * (1 + NEAR_SUPPORT):
        return {"key": f"support {sup['price']:.2f}", "text": (
            f"🔔 <b>{name}</b> · near support\nClosed at {views.px(c)} on {views.nice_date(data_date)}, near support at "
            f"<b>{views.px(sup['price'])}</b> ({_e(', '.join(sup['sources'][:2]))}).\nBuyers stepped in there before; a "
            f"close well under it would break it.\nChart stop {views.px(p['stop'])} · target {views.px(p['target'])}")}
    if res and c >= res["low"] * 0.99:
        return {"key": f"resistance {res['price']:.2f}", "text": (
            f"🔔 <b>{name}</b> · at resistance\nClosed at {views.px(c)} on {views.nice_date(data_date)}, at resistance "
            f"<b>{views.px(res['price'])}</b> ({_e(', '.join(res['sources'][:2]))}).\nSellers stepped in there before: "
            "a place to take some profit, or to wait for a clear close above it.")}
    return None


LAYER_AR = {"trend": "الاتجاه", "momentum": "الزخم", "volume": "حجم التداول", "volatility": "التذبذب",
            "squeeze": "الانضغاط", "timeframes": "الأسبوع والشهر", "smart_money": "الأموال الذكية"}


def layers_reached(d: views.Data, symbol: str, data_date: str, lang: str = "en") -> dict | None:
    """Did the close on `data_date` take the stock to 6/7 layers or more, from under it the session before
    (layers.py)? {key, text}: the key is the day, so one crossing is told once."""
    ind = d.indicators(symbol)
    if len(ind) < 121 or str(ind.index[-1].date()) != data_date:
        return None
    f = layers.frame(ind)
    now, before = int(f["score"].iloc[-1]), int(f["score"].iloc[-2])
    if now < layers.PASS or before >= layers.PASS:
        return None
    miss = [k for k in layers.LAYERS if not f[k].iloc[-1]]
    if lang == "ar":
        rest = f"ينقصه: {'، '.join(LAYER_AR[k] for k in miss)}" if miss else "الطبقات السبع كلها ناجحة"
        return {"key": data_date, "text": f"🔔 <b>{_e(symbol)}</b> · {now}/7 من الطبقات السبع\nعند إغلاق "
                f"{_date(data_date, 'ar')}، {rest}.\nقائمة فحص، وليست إشارة شراء."}
    rest = f"misses {', '.join(k.replace('_', ' ') for k in miss)}" if miss else "all 7 pass"
    return {"key": data_date, "text": f"🔔 <b>{_e(symbol)}</b> · {now}/7 layers\nAt the {views.nice_date(data_date)} "
            f"close, {rest}.\nA checklist, not a BUY signal."}


def fire_watch_alerts(conn: sqlite3.Connection, token: str, data_date: str, cfg: dict | None = None) -> int:
    """After a close: tell each connected friend about the stocks they follow. A BUY alert stays (it fires once per
    close with a BUY); a price alert is done once it fires. Returns how many were sent."""
    subs = _subscribers(conn)
    cache = views.Cache()
    _, df = views.current_scan(conn)
    buys = {r["symbol"]: r for r in views.records(df) if r["action"] == "BUY"}
    sent = 0
    for a in conn.execute("SELECT * FROM watch_alerts ORDER BY chat_id, symbol").fetchall():
        if a["chat_id"] not in subs:          # disconnected: their alerts go too
            _drop_alert(conn, _alert_key(a))
            continue
        text = None
        ar = subs[a["chat_id"]].get("lang") == "ar"
        stop_these = (f"/unwatch {_e(a['symbol'])} لإيقاف هذه التنبيهات." if ar
                      else f"/unwatch {_e(a['symbol'])} to stop these.")
        if a["kind"] == "buy":
            b = buys.get(a["symbol"])
            if b and a["fired"] != data_date:
                lv = (views.px(b["entry_high"]), views.px(b["stop"]), views.px(b["target"]))
                text = (f"🔔 <b>{_e(a['symbol'])}</b> · إشارة شراء\nعند إغلاق {_date(data_date, 'ar')}: اشترِ حتى "
                        f"<b>{lv[0]}</b>\nالوقف {lv[1]} · الهدف {lv[2]}\n\n<i>عدد الأسهم على الموقع. {stop_these}</i>" if ar else
                        f"🔔 <b>{_e(a['symbol'])}</b> · BUY signal\nAt the {views.nice_date(data_date)} close: buy up to "
                        f"<b>{lv[0]}</b>\nStop {lv[1]} · target {lv[2]}\n\n<i>Your share count is on the website. {stop_these}</i>")
        elif a["kind"] == "layers":
            hit = layers_reached(views.Data(conn, cfg or config.DEFAULTS, cache), a["symbol"], data_date,
                                 "ar" if ar else "en")
            if hit and a["fired"] != hit["key"]:
                text = hit["text"] + f"\n\n<i>{stop_these}</i>"
        elif a["kind"] == "levels":
            hit = level_touch(views.Data(conn, cfg or config.DEFAULTS, cache), a["symbol"], data_date,
                              "ar" if ar else "en")
            if hit and a["fired"] != hit["key"]:
                text = hit["text"] + f"\n\n<i>{stop_these}</i>"
        else:
            row = conn.execute("SELECT close FROM prices WHERE symbol=? AND date=?", (a["symbol"], data_date)).fetchone()
            if row and (row["close"] >= a["price"] if a["kind"] == "above" else row["close"] <= a["price"]):
                text = (f"🔔 <b>{_e(a['symbol'])}</b> · {'فوق' if a['kind'] == 'above' else 'تحت'} {views.px(a['price'])}\n"
                        f"أغلق عند <b>{views.px(row['close'])}</b> يوم {_date(data_date, 'ar')}.\n\n<i>انتهى هذا التنبيه.</i>" if ar else
                        f"🔔 <b>{_e(a['symbol'])}</b> · {a['kind']} {views.px(a['price'])}\nClosed at "
                        f"<b>{views.px(row['close'])}</b> on {views.nice_date(data_date)}.\n\n<i>This alert is done.</i>")
        if not text:
            continue
        try:
            send(token, a["chat_id"], text)
        except TelegramError:
            continue            # tried again after the next run
        sent += 1
        if a["kind"] in ("buy", "levels", "layers"):      # standing alerts: remember what was sent, not twice
            conn.execute("UPDATE watch_alerts SET fired=? WHERE chat_id=? AND symbol=? AND kind=?",
                         (data_date if a["kind"] == "buy" else hit["key"], *_alert_key(a)))
        else:
            _drop_alert(conn, _alert_key(a))
    conn.commit()
    return sent


def sync_subscribers(conn: sqlite3.Connection, token: str, code: str, updates: list | None = None,
                     answered: bool = False, web: list | None = None) -> dict:
    """Connect the friends who pressed Start through the site's link and disconnect those who sent /stop.
    `updates`: the messages, when the Worker collected them (it has `answered` them already), else read here.
    `web`: the website's bells from the Worker ({seq, cid, text}: /watch SYMBOL or /unwatch SYMBOL buy), after them.
    Returns counts only (the logs are public)."""
    subs = _subscribers(conn)
    seen = int(db.get_meta(conn, "site_update_seen") or 0)
    fp = _fingerprint(code)
    replies, joined, left, commands = [], 0, 0, 0
    if updates is None:
        updates = call(token, "getUpdates", timeout=0, allowed_updates=["message"])
    for u in sorted(updates, key=lambda u: u["update_id"]):
        if int(u["update_id"]) <= seen:
            continue
        seen = int(u["update_id"])
        msg = u.get("message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") != "private":
            continue
        cid, text = str(chat["id"]), (msg.get("text") or "").strip()
        told = _lang_of(msg)
        if bell := BELL_RE.match(text):          # t.me/<bot>?start=watch-SYMBOL: the same as /watch SYMBOL
            text = f"/watch {bell.group(1)}"
        if cid in subs and told and not subs[cid].get("lang"):
            subs[cid]["lang"] = told       # their Telegram app's language, until they choose with /lang
        m = START_RE.match(text)
        # The site's Connect button may add a browser's link after the code (the Worker links that browser).
        if m and hmac.compare_digest(m.group(1)[:len(code)], code):
            if subs.get(cid, {}).get("code") != fp:
                name = " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x)
                subs[cid] = {"name": name or chat.get("username") or "", "code": fp, "since": _now(), "sent_for": None,
                             **({"lang": told} if told else {})}
                replies.append((cid, WELCOME))
                joined += 1
        elif cid in subs and (q := QUIET_RE.match(text)):
            subs[cid]["quiet"] = (q.group(1) or "on").lower() == "on"
            replies.append((cid, "OK: after a close I'll only message you when there's something to do." if subs[cid]["quiet"]
                            else "OK: you'll get every close's message again."))
            commands += 1
        elif cid in subs and (mo := MORNING_RE.match(text)):
            subs[cid]["morning"] = (mo.group(1) or "on").lower() == "on"
            replies.append((cid, "OK: I'll remind you at 9:30 on days with something to do at the open."
                            if subs[cid]["morning"] else "OK: no morning reminder. /morning on to have it again."))
            commands += 1
        elif cid in subs and (lg := LANG_RE.match(text)):
            now = subs[cid].get("lang") or told or "en"
            subs[cid]["lang"] = LANG_WORDS.get((lg.group(1) or "").lower()) or ("en" if now == "ar" else "ar")
            replies.append((cid, "تم: سأرد بالعربية." if subs[cid]["lang"] == "ar" else "OK: I'll answer in English."))
            commands += 1
        elif STOP_RE.match(text) and cid in subs:
            del subs[cid]
            forget_alerts(conn, cid)
            replies.append((cid, STOPPED))
            left += 1
        elif cid in subs and (w := WEEKLY_RE.match(text)):
            subs[cid]["weekly"] = w.group(1).lower() != "off"
            replies.append((cid, "OK: you'll get the week's summary after Thursday's close." if subs[cid]["weekly"]
                            else "OK: no weekly summary. Send /weekly on to have it again."))
            commands += 1
        elif cid in subs and (reply := watch_command(conn, cid, text)):
            replies.append((cid, reply))
            commands += 1
    web_seen = int(db.get_meta(conn, "site_web_seen") or 0)
    for w in sorted(web or [], key=lambda w: w["seq"]):
        if int(w["seq"]) <= web_seen:
            continue
        web_seen = int(w["seq"])
        cid, text = str(w["cid"]), str(w["text"])
        if cid in subs and (WATCH_RE.match(text) or UNWATCH_RE.match(text)):
            watch_command(conn, cid, text)
            commands += 1
    db.set_meta(conn, "site_web_seen", str(web_seen))
    if answered:
        replies = []
    for cid in [c for c, s in subs.items() if s["code"] != fp]:   # the password changed
        del subs[cid]
        forget_alerts(conn, cid)
        replies.append((cid, RESET))
        left += 1
    db.set_meta(conn, "site_subscribers", json.dumps(subs))
    db.set_meta(conn, "site_update_seen", str(seen))
    for cid, text in replies:
        _reply(token, cid, text)
    return {"connected": len(subs), "joined": joined, "left": left, "commands": commands}


# The Cloudflare Worker (worker/bot.js) that answers the bot's messages at once. Set up with
# "Set up instant Telegram replies.command"; the run finds it through the WORKER_URL and WORKER_KEY secrets.

def worker_call(url: str, key: str, path: str, body: dict | None = None) -> dict:
    try:
        r = requests.request("POST" if body is not None else "GET", url.rstrip("/") + path, json=body, timeout=30,
                             headers={"Authorization": f"Bearer {key}"})
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError) as exc:
        raise TelegramError(f"The Telegram Worker didn't answer ({type(exc).__name__}).") from None


def _r(v, digits=3):
    return None if v is None or not math.isfinite(v) else round(float(v), digits)


def bot_info(conn: sqlite3.Connection, cfg: dict) -> dict:
    """What the bot answers /stock, /top, /buys and /why from: each stock's last close, today's signal, the prediction
    model's chances and rating, the company's results in brief (co), the chart's stop, target and nearest support and
    resistance, the best way in on a dip or a breakout (be), and the BUY rule's checks
    (k: liquid, uptrend, breakout, volume, ADX as 1/0, with the 20-day high, volume ratio and ADX behind them).
    Short keys: it's sent every run."""
    d = views.Data(conn, cfg, views.Cache())
    scan_date, df = views.current_scan(conn)
    sig = {r["symbol"]: r for r in views.records(df)}
    pred = predict.latest(conn)
    pred = {} if pred.empty else views.clean(pred.to_dict("index"))
    preds = views.predictions(d)
    firms = views.company_brief(d)
    names = dict(conn.execute("SELECT symbol, name_ar FROM stocks").fetchall())
    wk = predict.WEEK
    stocks = {}
    for sym, last in d.last_two().items():
        s = {"n": names.get(sym) or "", "c": last["close"], "d": last["date"],
             "ch": _r(last["close"] / last["prev"] - 1, 4) if last["prev"] else None}
        if sym in sig:
            r = sig[sym]
            s.update(a=r["action"], e=_r(r.get("entry_high")), s=_r(r.get("stop")), t=_r(r.get("target")))
        p = pred.get(sym) or {}
        for hz in (10, 20):
            if p.get(f"p{hz}") is not None:
                s.update({f"p{hz}": _r(p[f"p{hz}"]), f"r{hz}": p.get(f"rank{hz}"), f"x{hz}": _r(p.get(f"exp{hz}"), 4)})
        if p.get(f"p{wk}") is not None and p.get(f"move{wk}") is not None:   # next week: chance, rank, ± move, state
            s.update(w=_r(p[f"p{wk}"]), wr=p.get(f"rank{wk}"), wm=_r(p[f"move{wk}"], 4), wl=p.get("level"))
        g = (preds["by_symbol"].get(sym) or {}).get("rating")
        if g is not None:
            s["g"] = g
        if co := firms.get(sym):                # the company's results in brief, for /why
            s["co"] = [_r(co.get(k), 3) for k in ("growth", "sales", "margin", "pe", "sector_pe")]
        ind = d.indicators(sym)
        try:
            plan = levels.plan_at(ind, cfg)
        except Exception:
            plan = None
        try:
            k = views.rule_checks(ind, cfg) if len(ind) >= 30 else None
        except Exception:  # one odd price history must not stop the bot's data for every stock
            k = None
        if k:
            s.update(k="".join("1" if k[x] else "0" for x in ("liquid", "trend", "breakout", "volume", "adx")),
                     h20=_r(k["high20"]), vr=_r(k["vol_ratio"], 2), adx=_r(k["adx14"], 1))
        if plan:
            s.update(cs=_r(plan["stop"]), ct=_r(plan["target"]),
                     sup=_r(plan["supports"][0]["price"]) if plan["supports"] else None,
                     res=_r(plan["resistances"][0]["price"]) if plan["resistances"] else None)
            try:   # the best way in besides today's price (the stock page's Where to buy it): [d|b, price, stop, target, rr]
                ents = levels.entries(ind, cfg, plan)
            except Exception:
                ents = []
            if ents:
                e = max(ents, key=lambda e: e["rr"])
                s["be"] = [e["kind"][0], _r(e["price"]), _r(e["stop"]), _r(e["target"]), _r(e["rr"], 1)]
        stocks[sym] = s
    # /week: how its strong picks and the average stock did in the tests, how many are its top 10%, a weak market
    test = (((predict.load_meta(predict.model_dir(conn)) or {}).get("horizons") or {}).get(str(wk)) or {}).get("week")
    week = {"strong": _r(test["strong"]["hit"], 4), "all": _r(test["all"]["hit"], 4), "top": preds.get("top_n"),
            "weak": any(s.get("wl") == "weak" for s in stocks.values())} if test else None
    # /egx30: the index in brief (views.index_view, the website's EGX30 page)
    x = views.index_view(d)
    x30 = None
    if x.get("has_data"):
        per = {p["key"]: p for p in x["periods"]}
        x30 = {"d": x["date"], "c": _r(x["close"], 2), "ch": _r(x["change"], 4), "e50": _r(x["ema50"], 2),
               "r": {k: _r((per.get(k) or {}).get("egp"), 4) for k in ("1W", "1M", "YTD", "1Y")},
               "u": {k: _r((per.get(k) or {}).get("usd"), 4) for k in ("YTD", "1Y")},
               "ath": _r(x["from_ath"], 4), "hi": _r(x["high52"], 2), "lo": _r(x["low52"], 2),
               "off": x["close"] < x["ema50"], "blk": bool(cfg.get("riskoff_block_buys")), "b50": _r(x["above50"], 3),
               "wb": bool(views.market_info(conn).get("weak_breadth")),    # fewer than 40% above: no new BUYs either
               "md": [round(md["score"]), md["label"]] if (md := views.mood_brief(d)) else None,
               # the nearest two supports and resistances (levels.nearby), nearest first
               "sr": [[_r(z["price"], 0) for z in (x.get("levels") or {}).get(k, [])[:2]] for k in ("supports", "resistances")]}
    # final: False while the scan is one taken during the session (the Worker then still asks for the one after it)
    return {"scan": scan_date, "final": scan.scan_is_final(conn), "pred": db.get_meta(conn, "prediction_date"),
            "stocks": stocks, "bands": [[b["from"], b["to"], _r(b["hit"], 4), _r(b["ret"], 4)] for b in preds.get("bands") or []],
            "base10": _r((preds.get("base") or {}).get("10"), 4), "rated": preds.get("count") or 0,
            "min_value": cfg["min_avg_value_egp"], "week": week, "x30": x30,
            "hol": [h["date"] for h in holidays.upcoming()],     # the Worker asks for no scans on these
            # /whales: the after-close message's whale lines, ready to send ("" when there are none)
            "wh": {lang: "\n".join(whale_lines(d, lang)[1:]) for lang in ("en", "ar")}}


def worker_state(conn: sqlite3.Connection, code: str, cfg: dict | None = None, extra: dict | None = None) -> dict:
    """What the Worker needs to answer on its own: who's connected (and their language and /quiet), their alerts, and
    each stock's last close. `extra`: the site's address and key (for the mini app) and each linked friend's
    positions as checked at this close ("mine")."""
    alerts: dict = {}
    for a in conn.execute("SELECT chat_id, symbol, kind, price FROM watch_alerts"):
        alerts.setdefault(a["chat_id"], []).append({"symbol": a["symbol"], "kind": a["kind"], "price": a["price"]})
    stocks = {r["symbol"]: r["close"] for r in conn.execute(
        "SELECT s.symbol, (SELECT close FROM prices p WHERE p.symbol = s.symbol ORDER BY date DESC LIMIT 1) AS close "
        "FROM stocks s")}
    extra = dict(extra or {})
    info = {**bot_info(conn, cfg or config.DEFAULTS), **({"site": extra.pop("site")} if extra.get("site") else {})}
    return {"fp": _fingerprint(code), "seen": int(db.get_meta(conn, "site_update_seen") or 0),
            "web_seen": int(db.get_meta(conn, "site_web_seen") or 0), "stocks": stocks,
            "subs": {c: {"weekly": s.get("weekly", True), **{k: s[k] for k in ("lang", "quiet") if s.get(k)},
                         **({"morning": False} if s.get("morning") is False else {})}
                     for c, s in _subscribers(conn).items()},
            "alerts": alerts, "info": info, **{k: v for k, v in extra.items() if k != "site"}}


def send_to_subscribers(conn: sqlite3.Connection, token: str, text, data_date: str) -> dict:
    """Send this close's message to every connected friend who hasn't had it yet (a friend who connects later
    gets the latest one). A friend who blocked the bot is removed; other failures are tried again next run.
    `text`: the message, or a function of (chat, friend) giving theirs: {"text", "buttons"}, or None for nothing
    today (/quiet on a day with nothing to do)."""
    subs = _subscribers(conn)
    sent = failed = gone = 0
    for cid, s in list(subs.items()):
        if s.get("sent_for") == data_date:
            continue
        mine = text(cid, s) if callable(text) else {"text": text}
        if mine is None:
            s["sent_for"] = data_date
            continue
        try:
            if mine.get("buttons"):
                send(token, cid, mine["text"], mine["buttons"])
            else:
                send(token, cid, mine["text"])
            s["sent_for"] = data_date
            sent += 1
        except TelegramError as exc:
            if exc.status == 403 or "chat not found" in str(exc).lower():
                del subs[cid]
                gone += 1
            else:
                failed += 1
    db.set_meta(conn, "site_subscribers", json.dumps(subs))
    return {"sent": sent, "failed": failed, "gone": gone}


# ------------------------------------------------------------------ the weekly summary (after Thursday's close)

HEALTH_WORDS = {"ok": "🟢 on track (its top picks keep beating the average stock)",
                "weak": "🟠 weaker than in its tests (still better than the average stock)",
                "bad": "🔴 not working lately (it adds no BUYs of its own until it does)",
                "early": "⚪ too early to judge its live results"}


week_of = views.week_of      # the EGX week (Sunday–Thursday) a day belongs to, named by its Sunday


def weekly_due(data_date: str | None, sent_for: str | None, today: date | None = None) -> bool:
    """The summary goes once a week: after the week's last close (Thursday's, or Wednesday's when Thursday is a holiday),
    or on Friday or Saturday if that scan came late. Never for an older week's data."""
    if not data_date:
        return False
    today = today or datetime.now(scan.CAIRO).date()
    week = week_of(data_date)
    if sent_for == week or week_of(today.isoformat()) != week:
        return False
    return week_of(holidays.sessions_after(data_date, 1)) != week or today.weekday() in (4, 5)


HEALTH_AR = {"ok": "🟢 على المسار (أفضل اختياراته تتفوق على السهم المتوسط)",
             "weak": "🟠 أضعف من اختباراته (ما زال أفضل من السهم المتوسط)",
             "bad": "🔴 لا يعمل مؤخرًا (لا يضيف إشارات شراء خاصة به حتى يتحسن)",
             "early": "⚪ مبكر للحكم على نتائجه الفعلية"}


def build_weekly(d: views.Data, site_url: str = "", mine: bool = True, lang: str = "en") -> str:
    """The week in one message: the market, the week's BUY signals, how the last month's signals are doing, the
    paper account, and whether the prediction model still works. mine: your own positions too (your Mac)."""
    ar = lang == "ar"
    data_date = db.get_meta(d.conn, "scan_data_date")
    week = week_of(data_date)
    lines = [f"📅 <b>EGX Agent · أسبوع {_date(week, lang)}</b>" if ar
             else f"📅 <b>EGX Agent · the week of {views.nice_date(week)}</b>"]
    rc = views.week_recap(d) or {}
    if rc.get("egx30"):
        lines.append(f"EGX30 {rc['egx30']['close']:,.0f}: {rc['egx30']['change']:+.1%} "
                     + ("هذا الأسبوع" if ar else "this week"))
    sep = "، " if ar else ", "
    for key, en, arw in (("best", "Rose most", "الأكثر ارتفاعًا"), ("worst", "Fell most", "الأكثر انخفاضًا")):
        if rc.get(key):
            lines.append(f"{arw if ar else en}: " + sep.join(f"{_e(x['symbol'])} {x['ret']:+.1%}" for x in rc[key]))
    b = views.breadth_data(d)
    m = views.market_info(d.conn)
    if b:
        lines.append(_switch_line(breadth.verdict(b, m.get("egx30_off", m.get("risk_off")) if m else None), lang))
    if line := _mood_line(d, lang):
        lines.append(line)

    first = rc.get("buys") or []
    lines += ["", f"🟢 <b>إشارات الشراء هذا الأسبوع: {len(first)}</b>" if ar else f"🟢 <b>BUY signals this week: {len(first)}</b>"]
    if first:
        lines.append(("، " if ar else ", ").join(
            f"{_e(r['symbol'])}{' 🎯' if r['model'] else ''} ({_date(r['date'], lang)})" for r in first))
    if past := rc.get("past"):
        n, up, avg = past["n"], past["up"], past["avg"]
        lines += [""]
        lines.append(f"📈 إشارات الشراء الـ{n} في الأسابيع الأربعة السابقة: {avg:+.1%} في المتوسط منذ إغلاق "
                     f"الإشارة، {up} من {n} صاعدة (قبل الوقف والهدف)." if ar else
                     f"📈 The {n} BUY signals of the 4 weeks before: {avg:+.1%} on average "
                     f"since their signal close, {up} of {n} up (before stops and targets).")

    if mine:
        positions = views.open_positions(d)
        if positions:
            lines += ["", f"💼 <b>Your {len(positions)} position{'s' if len(positions) != 1 else ''}</b>"]
            for p in positions:
                lines.append(f"{_e(p['symbol'])} {p['pnl_pct']:+.1%} · {p['status'].lower()}")
    paper = portfolio.account_summary(d.conn, "paper", d.cfg, d.closes())
    if paper["open_count"] or paper["realized"]:
        lines += ["", f"🧪 الحساب التجريبي {paper['equity']:,.0f} جنيه ({paper['return_pct']:+.1%} منذ بدايته)" if ar else
                  f"🧪 Paper account {paper['equity']:,.0f} EGP ({paper['return_pct']:+.1%} since it started)"]
    meta = predict.load_meta(predict.model_dir(d.conn))
    if meta:
        h = predict.health(d.conn, meta)
        if h["status"] in HEALTH_WORDS:
            lines += ["", f"🤖 <b>نموذج التوقع</b>: {HEALTH_AR[h['status']]}" if ar else
                      f"🤖 <b>Prediction model</b>: {HEALTH_WORDS[h['status']]}"]
    if ar:
        lines += ["", (f"{site_url}\n" if site_url else "") + "<i>إشارات مبنية على قواعد، وليست نصيحة استثمارية."
                  + ("" if mine else " /weekly off يوقف هذا الملخص.") + "</i>"]
    else:
        lines += ["", (f"{site_url}\n" if site_url else "") + "<i>Rules-based signals, not investment advice."
                  + ("" if mine else " /weekly off stops this summary.") + "</i>"]
    text = "\n".join(lines)
    return text if len(text) <= MAX_LEN else text[:MAX_LEN - 20] + "\n…"


def weekly_after_scan(conn: sqlite3.Connection, cfg: dict) -> str:
    """Your Mac: the week's summary to your own Telegram, once a week."""
    token, chat = cfg.get("telegram_token"), cfg.get("telegram_chat_id")
    data_date = db.get_meta(conn, "scan_data_date")
    if not (token and chat) or not scan.scan_is_final(conn) \
            or not weekly_due(data_date, db.get_user_meta(conn, "weekly_sent_for")):
        return ""
    send(token, chat, build_weekly(views.Data(conn, cfg, views.Cache())))
    db.set_user_meta(conn, "weekly_sent_for", week_of(data_date))
    return "weekly summary sent"


def send_weekly_to_subscribers(conn: sqlite3.Connection, token: str, text, week: str) -> int:
    """The website: the week's summary to every connected friend who hasn't turned it off (/weekly off).
    `text`: one message, or {language: message}."""
    subs = _subscribers(conn)
    sent = 0
    for cid, s in subs.items():
        if s.get("weekly", True) is False or s.get("weekly_for") == week:
            continue
        try:
            send(token, cid, text.get(s.get("lang") or "en", text["en"]) if isinstance(text, dict) else text)
        except TelegramError:
            continue            # tried again next run
        s["weekly_for"] = week
        sent += 1
    db.set_meta(conn, "site_subscribers", json.dumps(subs))
    return sent


# ------------------------------------------------------------------ sending after a scan

def after_scan(conn: sqlite3.Connection, cfg: dict, force: bool = False) -> str:
    """Send the latest scan to Telegram, once per closing-price date. Returns what happened, for the logs."""
    token, chat = cfg.get("telegram_token"), cfg.get("telegram_chat_id")
    if not (token and chat):
        return "off"
    data_date = db.get_meta(conn, "scan_data_date")
    if not data_date:
        return "no scan yet"
    if not force and db.get_user_meta(conn, "telegram_sent_for") == data_date:
        return "already sent"
    if not force and not scan.scan_is_final(conn):
        return "waiting for the close"   # a scan during the session: the one after the close is sent
    d = views.Data(conn, cfg, views.Cache())
    text, action = build_message(d, bot_positions(d, cfg))
    if not force and cfg.get("telegram_only_action") and not action:
        db.set_user_meta(conn, "telegram_sent_for", data_date)
        return "nothing to do, so not sent"
    try:
        send(token, chat, text)
    except TelegramError as exc:
        db.set_user_meta(conn, "telegram_error", json.dumps({"at": _now(), "message": str(exc)}))
        raise
    db.set_user_meta(conn, "telegram_sent_for", data_date)
    db.set_user_meta(conn, "telegram_last_sent", _now())
    db.set_user_meta(conn, "telegram_error", None)
    return "sent"


# ------------------------------------------------------------------ settings

def save(**changes) -> dict:
    cfg = config.load_config()
    cfg.update(changes)
    config.save_config(cfg)
    return cfg


def status(conn: sqlite3.Connection, cfg: dict, is_admin: bool = True) -> dict:
    token = cfg.get("telegram_token") or ""
    err = db.get_user_meta(conn, "telegram_error")
    bot = db.get_meta(conn, "telegram_bot")
    return {
        "token_set": bool(token), "token_hint": f"…{token[-4:]}" if token and is_admin else "",
        "bot": json.loads(bot) if bot and token else None,
        "connected": bool(token and cfg.get("telegram_chat_id")),
        "chat_name": db.get_user_meta(conn, "telegram_chat_name") if cfg.get("telegram_chat_id") else None,
        "only_action": bool(cfg.get("telegram_only_action")),
        "last_sent": db.get_user_meta(conn, "telegram_last_sent"),
        "error": json.loads(err) if err else None,
        "can_set_bot": is_admin,
    }


def forget_me(conn: sqlite3.Connection) -> None:
    """Remove this person's Telegram status (after they disconnect or the bot changes)."""
    conn.execute("DELETE FROM user_meta WHERE key LIKE 'telegram_%'")
    conn.commit()
