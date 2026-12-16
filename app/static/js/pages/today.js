// Home → Summary: the day in a few sentences, the orders for the next session and your positions. The market has its
// own tabs (Market, EGX30) and the BUY signals are on Picks (pages/picks.js), which reads the same /today.
import { html, useApi, useState, useEffect, api, toast, fmt, tone, stockHref, cls, todayISO, copyText, STATIC, store } from '../lib.js';
import {
  Icon, Badges, Empty, Callout, PageHead, SectionHead, PageLoading, JobControl, SessionBadge, useQuotes, quoteSymbols, livePosition,
  PositionCard, RightsCard, ownerText, resultText,
} from '../ui.js';
import { t, isAr, tn } from '../i18n.js';

// Summary, Picks and Track record read /today; before the first scan they explain how to get one.
export function useToday(title) {
  const { data, error } = useApi('/today');
  if (!data) return { page: html`<${PageLoading} error=${error} />` };
  if (!data.market) {
    return { page: html`<${PageHead} title=${title} />
      <div class="card"><${Empty} icon="activity" title="No scan yet"
        text=${STATIC ? 'The site scans by itself after every close. Check back after the next one.'
          : 'Press Run scan to download 5 years of prices for every EGX stock and look for signals. The first time takes about 5–10 minutes; after that about 2 minutes.'}
        action=${STATIC ? null : html`<${JobControl} />`} /></div>` };
  }
  const blocked = data.market.risk_off && data.cfg.riskoff_block_buys;
  return { data, blocked, alerts: data.positions.filter(p => p.status !== 'HOLD').length };
}

export function TodayPage() {
  const { page, data, blocked, alerts } = useToday('Today');
  if (page) return page;
  const m = data.market;
  return html`
    <${PageHead} title="Today" sub=${t('From {date}', { date: fmt.date(m.date) })}>
      <${SessionBadge} dataDate=${m.date} /><//>
    <${Brief} data=${data} blocked=${blocked} alerts=${alerts} />
    ${m.warnings && m.warnings.length > 0 && html`<a class="data-note" href="#/health" title=${m.warnings.map(tn).join('\n')}>
      <span class="health-dot warn"></span>${t(m.warnings.length === 1 ? '1 data source had a problem. The site still works.'
        : '{n} data sources had a problem. The site still works.', { n: m.warnings.length })} <b>${t('See data health')}</b></a>`}
    ${data.week && html`<${WeekCard} w=${data.week} positions=${data.positions} />`}
    ${data.orders && html`<${OrdersCard} o=${data.orders} />`}
    ${data.positions.length > 0 && html`<${Changes} ch=${data.changes} positions=${data.positions} />`}
    ${data.positions.length > 0 && html`<${Positions} positions=${data.positions} cfg=${data.cfg} alerts=${alerts} />`}`;
}

// "This week": EGX30 and the stocks since the last close before Sunday (views.week_recap), yours first, then how the
// week's and the 4 weeks before's BUY signals are doing. The same numbers as the weekly Telegram message.
function WeekCard({ w, positions }) {
  const move = (sym, ret) => html`<a class="recap-move" dir="ltr" href=${stockHref(sym)} key=${sym}>${sym}
    <b class=${tone(ret)}>${fmt.pct(ret)}</b></a>`;
  const mine = [...new Set(positions.map(p => p.symbol))].filter(s => w.moves && w.moves[s] != null)
    .sort((a, b) => w.moves[b] - w.moves[a]);
  const row = (label, items) => items.length > 0 && html`<div class="recap-row"><span class="faint">${t(label)}</span>
    <div class="recap-list">${items}</div></div>`;
  const e = w.egx30, p = w.past;
  return html`<section class="section"><div class="card">
    <div class="card-title"><${Icon} name="calendar" size=${15} />${t(w.done ? 'This week' : 'This week so far')}
      <span class="right faint">${t('since {date}', { date: fmt.date(w.week, false) })}</span></div>
    ${e && html`<p class="recap-big">EGX30 <b class=${tone(e.change)}>${fmt.pct(e.change)}</b>
      <span class="faint">${fmt.int(e.close)}</span></p>`}
    ${row('Your stocks', mine.map(s => move(s, w.moves[s])))}
    ${row('Rose most', (w.best || []).map(x => move(x.symbol, x.ret)))}
    ${row('Fell most', (w.worst || []).map(x => move(x.symbol, x.ret)))}
    <p class="muted recap-note">${w.buys && w.buys.length
      ? t(w.buys.length === 1 ? '1 BUY signal this week: {list}.' : '{n} BUY signals this week: {list}.',
        { n: w.buys.length, list: w.buys.map(b => b.symbol).join(isAr() ? '، ' : ', ') })
      : t('No BUY signals this week.')}
    ${p && ' ' + t('The {n} BUYs of the 4 weeks before: {up} of {n} are up, {avg} on average.',
      { n: p.n, up: p.up, avg: fmt.pct(p.avg) })}</p>
  </div></section>`;
}

// "What changed for your stocks": since the session before the last close (views.stock_changes), each stock you hold
// with a stop that moved, a dividend or bonus/rights issue announced, a big owner buying or selling, new headlines.
const DOT = { 1: 'up', '-1': 'down' };
function Changes({ ch, positions }) {
  const by = (ch && ch.by_symbol) || {};
  const rows = [...new Set(positions.map(p => p.symbol))].map(sym => {
    const c = by[sym] || {}, items = [];
    for (const p of positions.filter(x => x.symbol === sym && x.prev_stop != null && x.prev_stop !== x.stop)) {
      items.push(html`<span>${t('Stop raised from {a} to {b}', { a: fmt.price(p.prev_stop), b: fmt.price(p.stop) })}</span>`);
    }
    for (const x of c.dividends || []) {
      items.push(html`<span>${t('Cash dividend of {v} EGP announced, ex-date {date}', { v: fmt.num(x.amount, 2), date: fmt.date(x.ex_date, false) })}</span>`);
    }
    for (const x of c.actions || []) items.push(html`<span>${t(x.label)}${x.effective ? ` · ${fmt.date(x.effective, false)}` : ''}</span>`);
    for (const m of c.owners || []) items.push(html`<span dir="auto">${ownerText(m)}</span>`);
    for (const x of c.insiders || []) {
      items.push(html`<span>${t(x.side === 'buy' ? 'An insider bought {n} shares at {p}' : 'An insider sold {n} shares at {p}', {
        n: fmt.int(x.shares), p: fmt.price(x.price) })} · ${fmt.date(x.date, false)}</span>`);
    }
    for (const r of c.results || []) items.push(html`<span>${resultText(r)}</span>`);
    for (const n of c.news || []) {
      items.push(html`<a href=${n.url} target="_blank" rel="noopener" dir="auto"><span class=${cls('dot', DOT[n.tone])}>●</span> ${n.title}</a>`);
    }
    return { sym, items };
  }).filter(r => r.items.length);
  return html`<section class="section"><div class="card">
    <div class="card-title"><${Icon} name="news" size=${15} />${t('What changed for your stocks')}
      ${ch && ch.since && html`<span class="right faint">${t('since {date}', { date: fmt.date(ch.since, false) })}</span>`}</div>
    ${rows.length ? html`<div class="changes">${rows.map(r => html`<div class="change" key=${r.sym}>
        <a class="sym" href=${stockHref(r.sym)}>${r.sym}</a><div class="items">${r.items}</div></div>`)}</div>`
      : html`<p class="muted" style="font-size:13px">${t('Nothing new: no headlines, dividends, owner moves, results or stop changes.')}</p>`}
  </div></section>`;
}

// "Today in one minute": the market, the signals and your positions in a few plain sentences, from this page's data.
function Brief({ data, blocked, alerts }) {
  const m = data.market, b = data.breadth;
  const lines = [];
  const chg = m.egx30_change, value = fmt.int(m.egx30_close);
  lines.push(chg > 0 ? t('EGX30 rose {pct} to {value}.', { pct: fmt.pct(chg, 2, false), value })
    : chg < 0 ? t('EGX30 fell {pct} to {value}.', { pct: fmt.pct(-chg, 2, false), value })
      : t('EGX30 was flat at {value}.', { value }));
  const gap = m.egx30_close / m.egx30_ema50 - 1;
  lines[0] += ' ' + t(gap >= 0 ? 'It is {pct} above its 50-day average.' : 'It is {pct} below its 50-day average.',
    { pct: fmt.pct(Math.abs(gap), 1, false) });
  if (b) {
    lines.push(t('{up} stocks rose and {down} fell; {above} are above their 50-day average.',
      { up: b.advancers, down: b.decliners, above: fmt.pct(b.above50, 0, false) }));
  }
  if (data.mood) {
    lines.push(html`<a href="#/market">${t('Market mood: {label} ({score} of 100).',
      { label: t(data.mood.label), score: Math.round(data.mood.score) })}</a>`);
  }
  if (m.risk_off) lines.push(t(blocked ? 'Weak market: no new BUYs until the market recovers.' : 'Weak market: only very strong BUYs, and fewer of them.'));
  const syms = data.buys.map(x => x.symbol).join(isAr() ? '، ' : ', ');
  if (!data.buys.length) { if (!blocked) lines.push(t('No BUY signals for the next session.')); } else {
    lines.push(t(data.buys.length === 1 ? '1 BUY signal: {list}.' : '{n} BUY signals: {list}.', { n: data.buys.length, list: syms }));
  }
  const pos = data.positions;
  lines.push(!pos.length ? t('You have no open positions.')
    : alerts ? t('Your positions: {n} need action. See the orders below.', { n: alerts })
      : pos.length === 1 ? t('Your position: nothing to do, it stays on hold.') : t('Your {n} positions: nothing to do, all on hold.', { n: pos.length }));
  const brk = data.orders && !data.orders.stale && breakAfter(data.orders.session);
  if (brk) lines.push(t(brk === 'holiday' ? BEFORE_HOLIDAY : BEFORE_WEEKEND, { day: dayLabel(data.orders.session) }));
  for (const p of pos) {
    for (const c of p.cautions || []) {
      if (c.kind === 'results') lines.push(t('{sym}: results expected around {date}.', { sym: p.symbol, date: fmt.date(c.date, false) }));
      if (c.kind === 'ex_dividend') lines.push(t('{sym}: goes ex-dividend on {date}.', { sym: p.symbol, date: fmt.date(c.date, false) }));
    }
  }
  return html`<div class="card brief">
    <div class="brief-head">${t('Today in one minute')}</div>
    <ul>${lines.map(l => html`<li>${l}</li>`)}</ul>
    ${data.buys.length > 0 && html`<a class="btn sm primary brief-go" href="#/signals">${t('See the picks')}
      <${Icon} name="chevron" size=${14} /></a>`}
  </div>`;
}

// Your positions as cards: what to do, the price and profit/loss (live during the session), stop to target.
function Positions({ positions, cfg, alerts }) {
  const q = useQuotes(quoteSymbols(positions));
  const list = positions.map(p => livePosition(p, q));
  const total = list.reduce((s, p) => s + p.pnl + (p.rights ? p.rights.value : 0), 0);
  return html`<section class="section">
    <${SectionHead} title="Your open positions" count=${positions.length}
      hint=${html`${t(alerts ? (alerts === 1 ? '{n} needs your attention' : '{n} need your attention') : 'Nothing to do: all on hold', { n: alerts })}
${' '}· ${t('Total')} <b class=${tone(total)}>${fmt.signed(total)} ${t('EGP')}</b>`}>
      <a class="btn sm" href="#/portfolio">${t('Manage')} <${Icon} name="chevron" size=${14} /></a><//>
    <div class="pos-grid">${list.map(p => html`<${PositionCard} p=${p} key=${p.id}
      hold=${{ max: cfg.max_hold_days, review: cfg.review_day }} />${p.rights && html`<${RightsCard} p=${p} key=${`r${p.id}`} />`}`)}</div></section>`;
}

// ------------------------------------------------------------------ orders for the next session
const KIND = { adjust: 'UPDATE', sell: 'SELL', stop: 'STOP', review: 'REVIEW', buy: 'BUY' };

// The last session before a break: a Thursday (the weekend follows) or the day before a public holiday. Tested on
// EGX30 since 2016 (10 Nov 2026): these days rose more often than others, by about what a buy and a sell cost in fees.
const BEFORE_HOLIDAY = '{day} is the last session before a holiday. Since 2016, EGX30 rose on 63% of these days. Other days: 53%. The average gain (+0.4%) is about the fees of a buy and a sell. A fact, not a trade.';
const BEFORE_WEEKEND = '{day} is the last session before the weekend. Since 2016, EGX30 rose on 60% of Thursdays. Other days: 52%. The average gain (+0.2%) is less than the fees of a buy and a sell. A fact, not a trade.';

export function breakAfter(day, holidays = (store.status && store.status.holidays) || {}) {
  const d = new Date(day + 'T12:00:00Z');
  for (let k = 1; k < 20; k++) {
    const x = new Date(d.getTime() + k * 864e5);
    if (x.getUTCDay() === 5 || x.getUTCDay() === 6) continue;
    if (holidays[x.toISOString().slice(0, 10)]) return 'holiday';
    return d.getUTCDay() === 4 ? 'weekend' : null;
  }
  return null;
}

const dayLabel = day => new Date(day + 'T00:00:00').toLocaleDateString(isAr() ? 'ar-EG-u-nu-latn' : 'en-GB',
  { weekday: 'long', day: 'numeric', month: 'short' });

function sessionName(day) {
  const d = new Date(day + 'T00:00:00');
  const tomorrow = new Date(todayISO() + 'T00:00:00');
  tomorrow.setDate(tomorrow.getDate() + 1);
  const label = dayLabel(day);
  if (day === todayISO()) return t('today, {day}', { day: label });
  if (d.getTime() === tomorrow.getTime()) return t('tomorrow, {day}', { day: label });
  return label;
}


export const buyHref = (sym, price, shares) =>
  `#/portfolio?buy=${encodeURIComponent(sym)}&price=${Number(price).toFixed(2)}&shares=${shares || ''}`;

function OrderAction({ it }) {
  if (it.kind === 'buy') return html`<a class="btn sm" href=${buyHref(it.symbol, it.limit, it.shares)}><${Icon} name="plus" />${t('Log buy')}</a>`;
  if (it.kind === 'sell' || it.kind === 'review') {
    return html`<a class="btn sm" href=${`#/portfolio?open=${it.trade_id}`}><${Icon} name="sell" />${t('Log sale')}</a>`;
  }
  if (it.kind === 'adjust') return html`<a class="btn sm" href=${`#/portfolio?open=${it.trade_id}`}><${Icon} name="split" />${t('Update')}</a>`;
  return html`<a class="btn sm ghost" href=${stockHref(it.symbol)}><${Icon} name="chart" />${t('Chart')}</a>`;
}

function OrdersCard({ o }) {
  const initial = () => new Set(o.items.filter(i => i.done).map(i => i.key));
  const [done, setDone] = useState(initial);
  useEffect(() => setDone(initial()), [o]);
  const toggle = async it => {
    const before = done;
    const next = new Set(done);
    const on = !next.has(it.key);
    if (on) next.add(it.key); else next.delete(it.key);
    setDone(next);
    try {
      await api('/orders/check', { method: 'PUT', body: { session: o.session, item: it.key, done: on } });
    } catch (e) {
      setDone(before);
      toast(e.message, 'error', 8000);
    }
  };
  const copy = () => {
    const lines = [`EGX orders for ${sessionName(o.session)}`, ''];
    for (const it of o.items) lines.push(`${done.has(it.key) ? '[x]' : '[ ]'} ${it.title}`, `    ${it.detail}`);
    if (!o.items.length) lines.push('Nothing to do.');
    if (o.holds.length) lines.push('', `No change: ${o.holds.map(h => `${h.symbol} (stop ${fmt.price(h.stop)})`).join(', ')}`);
    if (copyText(lines.join('\n'))) toast('Copied. Paste it into your notes or a message to your broker.');
    else toast("Couldn't copy from this browser. Select the list and copy it instead.", 'error');
  };
  const n = o.items.length;
  const k = o.items.filter(i => done.has(i.key)).length;
  return html`<section class="section"><div class="card flush">
    <div class="orders-head">
      <div><h2>${t('Orders for {when}', { when: sessionName(o.session) })}</h2>
        <div class="sub">${n ? t('Most urgent first. Tick each one off as you place it at your broker.')
          : t('From {date}.', { date: fmt.date(o.scan_date) })}</div></div>
      <div class="right">
        ${n > 0 && html`<span class="orders-progress">${t('{k} of {n} done', { k, n })}<span class=${cls('bar', k === n && 'up')}>
          <span style=${`width:${(k / n) * 100}%`}></span></span></span>`}
        <button class="btn sm ghost" onClick=${copy} title=${t('Copy the list as text')}><${Icon} name="copy" />${t('Copy')}</button>
      </div>
    </div>
    ${o.stale && html`<div style="padding:0 18px 12px"><${Callout} tone="warn">${t('These orders were for {date}.', { date: fmt.date(o.session) })}${' '}
      ${t(STATIC ? "The next session's list appears here after the site's next scan." : "Press Run scan for the next session's list.")}<//></div>`}
    ${o.items.map(it => html`<div class=${cls('order', done.has(it.key) && 'done')} key=${it.key}>
      <button class=${cls('tick', done.has(it.key) && 'on')} onClick=${() => toggle(it)}
        aria-label=${done.has(it.key) ? 'Mark as not done' : 'Mark as done'} title="Done"><${Icon} name="check" /></button>
      <span class=${`kind ${it.kind}`}>${t(KIND[it.kind])}</span>
      <div class="o-body" dir="auto"><div class="o-title">${tn(it.title)}</div><div class="o-detail">${tn(it.detail)}</div>
        ${it.kind === 'buy' && html`<div class="o-shariah"><${Badges} info=${it.info} compact /></div>`}</div>
      <div class="o-act"><${OrderAction} it=${it} /></div>
    </div>`)}
    ${!n && html`<div class="orders-empty"><${Icon} name="checkCircle" />${t('Nothing to do at your broker.')}${' '}
      ${t(o.blocked ? 'No new buys in a weak market.' : 'No BUY signals at this close.')}</div>`}
    ${(o.holds.length > 0 || o.skipped.length > 0) && html`<div class="orders-foot">
      ${o.holds.length > 0 && html`<span>${t('No change')}: ${o.holds.map((h, i) => html`${i ? ', ' : ''}<b>${h.symbol}</b> (${t('stop')} ${fmt.price(h.stop)})`)}</span>`}
      ${o.skipped.length > 0 && html`<span>${t('Not bought')}: ${o.skipped.map((x, i) => html`${i ? ', ' : ''}<b>${x.symbol}</b> (<span dir="auto">${tn(x.note)}</span>)`)}</span>`}
    </div>`}
  </div></section>`;
}
