// Stock: TradingView-style chart with your levels, why it does or doesn't qualify, your position, Shariah details.
import { html, useApi, useState, useEffect, useStore, store, fmt, tone, cls, remember, todayISO, api, toast, refreshAll, stockHref, STATIC } from '../lib.js';
import {
  Icon, Badges, IndexPills, StatusChip, Kpi, Callout, PageLoading, Seg, DayBar, WatchStar,
  Cautions, NewsList, Why, LiveChart, LIVE_NOTE, Term, More, Change, StockAvatar, Fold, Rating, Reason, useQuotes, livePosition, PositionCard, sessionState,
  Bell, useBells, ownerText, sources, BuySellBar, periodText, resultText,
} from '../ui.js';
import { t, tn } from '../i18n.js';
import { PriceChart } from '../charts.js';
import { RightsPage } from './rights.js';
import { LAYER_NAMES } from './layers.js';
import { methodsFor, LEAN } from '../methods.js';

const RANGES = [
  { value: 60, label: '3M' }, { value: 120, label: '6M' }, { value: 250, label: '1Y' }, { value: 500, label: '2Y' },
  { value: 1000, label: '4Y' }, { value: 100000, label: 'All' },   // labels go through t() in Seg
];
// Bars shown for each range on the 4-hour (2 bars a session) and 1-hour (5 a session) charts.
const INTRADAY_RANGES = {
  '4h': [{ value: 44, label: '1M' }, { value: 130, label: '3M' }, { value: 260, label: '6M' }, { value: 100000, label: 'All' }],
  '1h': [{ value: 25, label: '1W' }, { value: 110, label: '1M' }, { value: 330, label: '3M' }, { value: 100000, label: 'All' }],
};
const FRAMES = [{ value: '1d', label: '1D' }, { value: '4h', label: '4H' }, { value: '1h', label: '1H' }];
const VIEWS = [{ value: 'agent', label: 'Agent chart' }, { value: 'live', label: 'Live (TradingView)' }];
const PANES = [['zones', 'Support & resistance'], ['fib', 'Fibonacci'], ['ema', 'Averages'], ['volume', 'Volume'],
  ['rsi', 'RSI'], ['macd', 'MACD'],
  ['waves', 'Elliott waves'], ['gann', 'Gann'], ['harmonic', 'Harmonic']];
const PANES_ON = { zones: true, fib: false, ema: true, volume: true, rsi: true, macd: true };

// A rights issue's rights (KORA_r1) open their own view (rights.js); every other symbol the stock's page.
export function StockPage({ route }) {
  const sym = (route.arg || remember('symbol') || 'COMI').toUpperCase();
  return /_R1$/.test(sym) ? html`<${RightsPage} base=${sym.slice(0, -3)} ex=${route.query.ex} key=${sym + (route.query.ex || '')} />` : html`<${StockMain} route=${route} key=${sym} />`;
}

function StockMain({ route }) {
  const sym = (route.arg || remember('symbol') || 'COMI').toUpperCase();
  useEffect(() => { remember('symbol', sym); }, [sym]);
  const { data, error } = useApi(`/stock/${encodeURIComponent(sym)}`);
  const [bars, setBars] = useState(Number(remember('bars')) || 250);
  const [show, setShow] = useState(() => {
    try { return { ...PANES_ON, ...JSON.parse(remember('panes') || '{}') }; }
    catch { return { ...PANES_ON }; }
  });
  const toggle = k => setShow(s => { const n = { ...s, [k]: !s[k] }; remember('panes', JSON.stringify(n)); return n; });
  const pickRange = v => { setBars(v); remember('bars', v); };
  const [view, setView] = useState('agent');          // the agent's chart first, every time
  const [frame, setFrame] = useState(() => (FRAMES.some(f => f.value === remember('frame')) ? remember('frame') : '1d'));
  const pickFrame = v => { setFrame(v); remember('frame', v); };
  const [ibars, setIbars] = useState({ '4h': 130, '1h': 110 });
  const hourly = useApi(view === 'agent' && frame !== '1d' ? `/stock/${encodeURIComponent(sym)}/intraday` : null);

  const rights = (useStore(s => s.rights) || []).find(r => r.base === sym);   // its KORA_r1 while it lasts
  const quotes = useQuotes(data && data.has_data ? [data.symbol] : []);
  const quote = quotes[sym];
  if (!data) return html`<${PageLoading} error=${error} />`;

  const info = data.info || {};
  const st = data.stats;
  const mub = data.mubasher || {};       // Mubasher's lists (data/mubasher.py)
  const pe = data.fundamentals && data.fundamentals.values && data.fundamentals.values.pe;
  return html`
    <div class="card stock-head">
      <div class="who">
        <div class="sym-line"><${StockAvatar} symbol=${data.symbol} size=${40} /><span class="sym-big" style="font-size:26px">${data.symbol}</span>
          <${WatchStar} symbol=${data.symbol} label /><${StockBell} sym=${data.symbol} tg=${data.telegram} /><${IndexPills} info=${info} />
          ${data.signal && html`<${StatusChip} status=${data.signal.action} />`}
          ${data.position && html`<span class="tag"><${Icon} name="briefcase" size=${13} />${t('You hold it')}</span>`}
          ${rights && html`<a class="tag" href=${stockHref(rights.symbol)}><${Icon} name="split" size=${13} />${rights.symbol}</a>`}</div>
        <div class="row" style="gap:8px"><span class="stock-name" dir="rtl">${info.name_ar || ''}</span>
          <span class="faint">·</span><span class="stock-sector">${tn(info.sector || '')}</span></div>
        <${Badges} info=${info} />
      </div>
      ${st && html`<div class="price">
        <div class="price-line"><span class="big">${fmt.price(st.close)}</span><${Change} value=${st.change} pill /></div>
        <div class="faint" style="font-size:12px">${t(store.status && store.status.final === false && st.last_bar === (store.status.market || {}).date ? 'Session price of {date}' : 'Close of {date}', { date: fmt.date(st.last_bar) })}</div>
        ${quote && Math.abs(quote.price - st.close) > 1e-9 && (sessionState().state === 'open'
          ? html`<div class="live-now"><span class="live-dot"></span>
              ${t('Live')} <b>${fmt.price(quote.price)}</b> <${Change} value=${quote.change} /> <span class="faint">${t('~15 min late')}</span></div>`
          : html`<div class="live-now">${t('Newest close')} <b>${fmt.price(quote.price)}</b> <${Change} value=${quote.change} /></div>`)}</div>`}
      ${st && html`<div class="head-stats">
        <div class="hs-tile"><span>${t('3-month change')}</span><b class=${tone(st.ret63)}>${fmt.pct(st.ret63, 0)}</b>
          ${st.index_ret63 != null && html`<small>EGX30 ${fmt.pct(st.index_ret63, 0)}</small>`}</div>
        ${st.high52 > st.low52 && html`<div class="hs-tile hs-range"><span>${t('1-year low – high')}</span>
          <div class="hs-bar"><i style=${`inset-inline-start:${Math.min(100, Math.max(0, (st.close - st.low52) / (st.high52 - st.low52) * 100))}%`}></i></div>
          <small class="hs-ends"><bdi>${fmt.price(st.low52)}</bdi><bdi>${fmt.price(st.high52)}</bdi></small></div>`}
        <div class="hs-tile"><span>${t('Traded a day')}</span><b>${fmt.short(st.value_avg20)} ${t('EGP')}</b></div>
        ${pe != null && html`<div class="hs-tile"><span>${t('Price / earnings (P/E)')}</span><b>${pe > 0 ? `${fmt.num(pe, 1)}×` : t('loss-making')}</b>
          ${pe > 0 && data.fundamentals.sector_median && data.fundamentals.sector_median.pe ? html`<small>${t('sector')} ${fmt.num(data.fundamentals.sector_median.pe, 1)}×</small>` : ''}</div>`}
        ${data.corporate && data.corporate.results && data.corporate.results.next && html`<div class="hs-tile">
          <span><${Term} k="results">${t('Next results')}<//></span><b>${fmt.date(data.corporate.results.next)}</b><small>${t('expected')}</small></div>`}
      </div>`}
    </div>

    ${!data.has_data ? html`<div style="margin-top:14px"><${Callout} tone="warn"><b>${t('No price data.')}</b> ${data.message}<//></div>`
      : html`
      <${Verdict} data=${data} />
      <div class="stock-layout">
        <div class="stack" style="min-width:0">
        <div class="card chart-card">
          <div class="chart-toolbar">
            <${Seg} options=${VIEWS} value=${view} onChange=${setView} />
            ${view === 'agent' && html`<${Seg} options=${FRAMES} value=${frame} onChange=${pickFrame} />
            ${frame === '1d' ? html`<${Seg} options=${RANGES} value=${bars} onChange=${pickRange} />`
              : html`<${Seg} options=${INTRADAY_RANGES[frame]} value=${ibars[frame]} onChange=${v => setIbars(b => ({ ...b, [frame]: v }))} />`}
            <div class="right">${PANES.map(([k, label]) => html`<button class=${cls('toggle-chip', show[k] && 'on')}
              onClick=${() => toggle(k)}>${t(label)}</button>`)}</div>`}
          </div>
          ${view === 'agent' ? (frame === '1d'
            ? html`<${PriceChart} series=${data.series} levels=${data.levels} fills=${data.fills} bars=${bars} show=${show} chart=${data.chart} />`
            : hourly.data && hourly.data[frame]
              ? html`<${PriceChart} series=${hourly.data[frame]} levels=${data.levels} bars=${ibars[frame]} show=${show} chart=${data.chart} />`
              : html`<div class="chart-box chart-wait">${hourly.data || hourly.error
                ? html`<p class="faint">${t('No hourly prices for this stock yet. They download with each scan.')}</p>`
                : html`<p class="faint">${t('Loading…')}</p>`}</div>`)
            : html`<${LiveChart} symbol=${data.symbol} />
              <p class="faint chart-note">${t(LIVE_NOTE)} ${t('Your buy, stop and target lines are on the Agent chart.')}</p>`}
        </div>
        ${data.news && html`<div class="card stock-news"><div class="card-title"><${Icon} name="news" size=${15} />${t('News')}
            <span class="right faint">Mubasher, Reuters, Zawya</span></div>
          <${NewsList} items=${data.news} sources=${SOURCES} limit=${5}
            empty="No headlines for this stock yet. The agent reads a few stocks' news each run. It can take a couple of days to reach every stock." />
          <${More} label="About these headlines"><p>${t('Headlines link to the publisher. The green/red dot is a rough guess from keywords, not a reading of the article.')}</p><//></div>`}
        </div>
        <aside class="stack">
          ${data.cautions && data.cautions.length > 0 && html`<div class="card"><div class="card-title">
            <${Icon} name="alert" size=${15} />${t('Good to know now')}</div><${Cautions} items=${data.cautions} /></div>`}
          ${data.position && html`<${PositionPanel} p=${data.position} hold=${data.hold} c=${data.chart} atr=${st.atr_pct * st.close} quotes=${quotes} />`}
          ${data.signal && html`<${SignalPanel} data=${data} />`}
          <${EntryCard} data=${data} />
          ${data.chart && html`<${LevelsPanel} c=${data.chart} pos=${data.position} atr=${st.atr_pct * st.close} sym=${data.symbol} tg=${data.telegram} />`}
          <a class="btn block" href=${`#/calc/${encodeURIComponent(data.symbol)}`}><${Icon} name="coins" />${t('Size a buy with your rules')}</a>
          <a class="btn block ghost" href=${`#/compare/${encodeURIComponent(data.symbol)}`}><${Icon} name="bars" />${t('Compare with another stock')}</a>
          ${!data.signal && !data.position && (data.checklist || []).length > 0 && html`<${Checklist} list=${data.checklist} />`}
          ${data.layers && html`<${LayersCard} l=${data.layers} />`}
          ${mub.buy_sell && html`<${BuySellCard} list=${mub.buy_sell} />`}
          ${mub.results && html`<${ResultsCard} list=${mub.results} />`}
          ${(data.fundamentals || data.free_float || mub.short_sell) && html`<${CompanyPanel} f=${data.fundamentals || { values: {} }} ff=${data.free_float} ss=${mub.short_sell} />`}
          ${data.analysts && html`<${AnalystPanel} a=${data.analysts} close=${st.close} />`}
          ${mub.fair_values && html`<${FairValuesCard} list=${mub.fair_values} close=${st.close} />`}
          ${mub.insiders && html`<${InsidersCard} list=${mub.insiders} />`}
          ${data.owner_moves && data.owner_moves.length > 0 && html`<${OwnerMoves} list=${data.owner_moves} />`}
          ${data.big_deals && data.big_deals.length > 0 && html`<${BigDeals} list=${data.big_deals} />`}
          ${mub.events && html`<${CalendarCard} list=${mub.events} />`}
          ${mub.announcements && html`<${FilingsCard} list=${mub.announcements} />`}
          ${data.corporate && html`<${CorporatePanel} c=${data.corporate} />`}
          <${ShariahPanel} info=${info} />
        </aside>
      </div>`}`;
}

// The page in one line: Buy / Hold / Sell / Wait / Avoid, from the signal, the checklist, your position, the model
// and the chart levels. A summary of the cards below, not a new rule.
export function verdictFor(data) {
  const st = data.stats || {}, ch = data.chart, pr = data.prediction, pos = data.position, sig = data.signal;
  const close = st.close;
  const notes = [];
  const modelNote = () => {
    if (!pr) return;
    // half or less of its 3-month high: after crashes like that its top ratings did worse than the rest (2026-10)
    const closes = ((data.series && data.series.close) || []).slice(-60).filter(v => v != null);
    const crashed = closes.length > 0 && close <= Math.max(...closes) * 0.5;
    if (pr.top10 && crashed) notes.push(t("The model ranks it in its top 10% (#{rank} of {n}). But it is at half its 3-month high or less. After crashes like that, its top-rated stocks usually kept falling in the tests.", { rank: fmt.int(pr.rank10), n: fmt.int(pr.count) }));
    else if (pr.top10) notes.push(t('The model ranks it in its top 10% (#{rank} of {n}).', { rank: fmt.int(pr.rank10), n: fmt.int(pr.count) }));
    else if (pr.rank10 && pr.count && pr.rank10 > pr.count / 2) notes.push(t('The model ranks it in its bottom half (#{rank} of {n}).', { rank: fmt.int(pr.rank10), n: fmt.int(pr.count) }));
  };
  if (pos) {
    if (pos.status === 'EXIT') return { kind: 'sell', label: 'Sell', line: tn(pos.reason), notes };
    if (pos.status === 'BOUNCE') return { kind: 'sell', label: 'Sell on a bounce', line: tn(pos.reason), notes };
    const line = t('{a} above your stop ({stop}), {b} to your target ({target}).', {
      a: fmt.pct(close / pos.stop - 1, 1, false), stop: fmt.price(pos.stop),
      b: fmt.pct(pos.target / close - 1, 1, false), target: fmt.price(pos.target) });
    if (pos.status && pos.status !== 'HOLD') notes.push(tn(pos.reason));
    modelNote();
    return { kind: 'hold', label: 'Hold', line, notes };
  }
  if (sig && sig.action === 'BUY') {
    modelNote();
    if (ch && ch.hurdle) notes.push(t('Resistance at {price} comes before the target.', { price: fmt.price(ch.hurdle.price) }));
    return { kind: 'buy', label: 'Buy', notes, line: t('A BUY signal{setup}: buy up to {price}, stop {stop}, target {target}.', {
      setup: sig.setup ? ` (${t(sig.setup)})` : '', price: fmt.price(sig.entry_high), stop: fmt.price(sig.stop), target: fmt.price(sig.target) }) };
  }
  const list = data.checklist || [];
  if (list.length && !list[0].ok) {
    return { kind: 'avoid', label: 'Avoid', notes, line: t('Too thinly traded or its price history is unreliable, so the agent never buys it.') };
  }
  if (!sig && list.length > 1 && !list[1].ok) {
    modelNote();
    return { kind: 'avoid', label: 'Avoid for now', notes, line: t('Not in an uptrend: the price is under its 20- or 50-day average.') };
  }
  const missing = list.filter(c => !c.ok).length;
  let line = sig ? t('A strong uptrend, but no entry trigger yet.')
    : t('An uptrend, but {n} of the entry checks are not met yet.', { n: missing });
  const sup = ch && (ch.supports || [])[0];
  if (sup && close) {
    const gap = 1 - sup.price / close;
    if (gap > 0.05) notes.push(t('The price is {gap} above the nearest support; a better entry is near {price}.', { gap: fmt.pct(gap, 1, false), price: fmt.price(sup.price) }));
    else notes.push(t('The price is close to support at {price}.', { price: fmt.price(sup.price) }));
  }
  if (ch && ch.rr < 1.5) notes.push(t('Reward/risk is only {rr}× from here.', { rr: fmt.num(ch.rr, 1) }));
  modelNote();
  return { kind: 'wait', label: 'Wait', line, notes };
}

const VERDICT_ICON = { buy: 'checkCircle', hold: 'briefcase', sell: 'sell', wait: 'history', avoid: 'xCircle' };

// The page in one card: what to do (verdictFor), what each method says as one line of chips (methods.js), and the
// model's rating. The sentences behind each (the notes, the rating's reasons, each method's line) open under Details.
function Verdict({ data }) {
  const v = verdictFor(data);
  const m = methodsFor(data, (store.status || {}).market);
  const p = data.prediction;
  const b = p && p.rating != null && (p.bands || []).find(x => p.rating >= x.from && p.rating <= x.to);
  return html`<div class=${cls('card verdict', v.kind)}>
    <div class="verdict-head"><span class="verdict-chip"><${Icon} name=${VERDICT_ICON[v.kind]} size=${15} />${t(v.label)}</span>
      <span class="verdict-line">${v.line}</span></div>
    ${m.rows.length >= 3 && html`<div class="method-chips">
      <span class=${cls('methods-chip', m.kind)}>${t('{a} of {b} lean to buy', { a: m.n.yes, b: m.rows.length })}</span>
      ${m.rows.map(r => html`<span class="mchip" title=${r.text} key=${r.name}><span class=${LEAN[r.lean][1]}><${Icon} name=${LEAN[r.lean][0]} size=${13} /></span>${t(r.name)}</span>`)}
    </div>`}
    ${p && p.rating != null && b && b.hit != null && html`<p class="verdict-rate faint">${t('Rating {v}/100', { v: p.rating })} · ${t('within 2 weeks, stocks rated like it reached the target before the stop {hit} of the time (average stock: {base})', {
      hit: fmt.pct(b.hit, 0, false), base: fmt.pct(p.base && p.base[10], 0, false) })}</p>`}
    <${More} label="Details">
      ${v.notes.length > 0 && html`<ul class="verdict-notes">${v.notes.map(n => html`<li>${n}</li>`)}</ul>`}
      ${m.rows.length >= 3 && html`<ul class="methods-list">${m.rows.map(r => html`<li key=${r.name}>
        <span class=${LEAN[r.lean][1]}><${Icon} name=${LEAN[r.lean][0]} size=${15} /></span>
        <div><b>${t(r.name)}</b>${r.tested && html` <span class="tag sm">${t('tested')}</span>`}
          <div class="muted">${r.text}</div></div></li>`)}</ul>`}
      ${p && p.why10 && p.why10.length > 0 && html`<div class="verdict-why"><b>${t('Why this rating')}</b> <${Reason} items=${p.why10} /></div>`}
      ${!(p && p.rating != null) && html`<p class="muted">${t('No rating: the model rates only stocks with enough daily trading.')}</p>`}
      <p class="faint verdict-foot">${t('"Tested" methods helped in 10 years of EGX tests; the others are information. Counting agreement was not tested. Not advice.')}</p>
    <//>
  </div>`;
}

function StockBell({ sym, tg }) {
  const [bells, setBells] = useBells(tg);
  return html`<${Bell} sym=${sym} tg=${tg} bells=${bells} setBells=${setBells} />`;
}

// Where to buy it: now (only with a BUY signal), on a dip to support or on a breakout, each with the chart's own stop
// and target at that price (levels.entries). The best is the BUY when there is one, else the most reward for the risk.
const ENTRY = {
  now: ['Now: at the next session', 'Up to {price}. Skip it if it opens higher.'],
  today: ["At today's price", "For comparison: there's no BUY signal, so the rules wouldn't buy here."],
  dip: ['On a dip to support', 'If it falls to about {price} ({away}) and holds there.'],
  breakout: ['On a breakout', 'On a close above {price} ({away}) with more trading than usual: the BUY rule\'s trigger.'],
};

function EntryCard({ data }) {
  const sig = data.signal, ch = data.chart, close = data.stats.close;
  const rows = [];
  if (sig && sig.action === 'BUY') rows.push({ kind: 'now', price: sig.entry_high, stop: sig.stop, target: sig.target });
  else if (ch) rows.push({ kind: 'today', price: close, stop: ch.stop, target: ch.target });
  rows.push(...(data.entries || []).map(e => ({ ...e })));
  if (rows.length < 2 && rows[0] && rows[0].kind === 'today') return null;
  for (const r of rows) r.rr = (r.target - r.price) / (r.price - r.stop);
  const best = rows[0].kind === 'now' ? rows[0]
    : rows.filter(r => r.kind !== 'today').reduce((b, r) => (!b || r.rr > b.rr ? r : b), null);
  const uptrend = (sig && sig.action === 'BUY') || !(data.checklist && data.checklist[1] && !data.checklist[1].ok);
  const how = { now: 'now', dip: 'on a dip', breakout: 'on a breakout' }[best && best.kind];
  return html`<${Fold} title="Where to buy it"
    hint=${best ? t('Best: {how} at {price}, {rr}× reward for the risk', { how: t(how), price: fmt.price(best.price), rr: fmt.num(best.rr, 1) }) : ''}>
    ${!uptrend && html`<p class="entry-note">${t("Not in an uptrend now. The rules buy only in one: price above its 20- and 50-day averages. Until then, these are prices to watch, not buys.")}</p>`}
    ${rows.map(r => html`<div class=${cls('entry-row', r === best && 'best', r.kind === 'today' && 'ref')}>
      <span class="entry-name">${t(ENTRY[r.kind][0])}${r === best && html`<span class="best-chip">${t('Best')}</span>`}</span>
      <span class="entry-price">${fmt.price(r.price)}</span>
      ${r.kind !== 'today' && html`<span class="entry-detail">${t(ENTRY[r.kind][1], { price: fmt.price(r.price), away: fmt.pct(r.away, 1) })}
        ${r.kind === 'dip' && r.why && r.why.length ? html` ${t('Support:')} ${sources(r.why)}.` : ''}</span>`}
      ${r.kind === 'today' && html`<span class="entry-detail">${t(ENTRY.today[1])}</span>`}
      <span class="entry-nums"><span class="down">${t('stop')} ${fmt.price(r.stop)}</span><span class="up">${t('target')} ${fmt.price(r.target)}</span>
        <span>${t('{rr}× reward for the risk', { rr: fmt.num(r.rr, 1) })}</span></span>
    </div>`)}
    <p class="faint entry-foot">${t('Stops and targets from the chart\'s support and resistance at each price. Prices to watch, not advice.')}</p>
  <//>`;
}

function Checklist({ list }) {
  const passed = list.filter(c => c.ok).length;
  return html`<${Fold} title="Why it isn't a BUY yet" hint=${t('{k} of {n} checks met', { k: passed, n: list.length })}>
    <ul class="checklist" dir="ltr">${list.map(c => html`<li>
      <span class=${c.ok ? 'ok' : 'no'}><${Icon} name=${c.ok ? 'checkCircle' : 'xCircle'} /></span><span>${c.text}</span></li>`)}</ul><//>`;
}

// The 7 layers (egx_agent/layers.py): GrowthX's "Market mirror" checklist, built from standard formulas, at the last
// close, 7 on top like the video's building, with what 10 years of EGX said about the score. Checks, not advice.

function layerLine(x, brk) {
  const pct = v => fmt.pct(v, 1, false);
  switch (x.key) {
    case 'trend': return x.ok ? t('Price above its 50-day average, the 20-day above it')
      : x.vs_ema50 < 0 ? t('Price {v} under its 50-day average', { v: pct(-x.vs_ema50) }) : t('The 20-day average is still under the 50-day');
    case 'momentum': return x.rsi > 70 ? t('RSI {v}: overbought', { v: fmt.num(x.rsi, 0) })
      : x.rsi < 50 ? t('RSI {v}: weak', { v: fmt.num(x.rsi, 0) })
      : !x.macd_up ? t('RSI {v}, but MACD is falling', { v: fmt.num(x.rsi, 0) }) : t('RSI {v}: rising, not overbought', { v: fmt.num(x.rsi, 0) });
    case 'volume': return x.ok ? t('More shares traded on up days ({v}×)', { v: fmt.num(x.updown, 1) }) : t('More shares traded on down days');
    case 'volatility': return t(x.ok ? 'Daily swing {v}: normal for it' : 'Daily swing {v}: among its wildest of the year', { v: pct(x.atr_pct) });
    case 'squeeze': return t(x.on ? 'Coiled: a tight range, a move may come' : x.released_up ? 'Just left a tight range, upward' : 'Not coiled');
    case 'timeframes': return t(x.week_up && x.month_up ? 'The week and the month are both up' : x.week_up ? 'The week is up, the month is down'
      : x.month_up ? 'The month is up, the week is down' : 'The week and the month are both down');
    case 'smart_money': {
      const b = brk && (brk.up ? (brk.kind === 'CHoCH' ? 'Turned up: broke its last high ({date})' : 'Breaking higher highs ({date})')
        : (brk.kind === 'CHoCH' ? 'Turned down: broke its last low ({date})' : 'Breaking lower lows ({date})'));
      return `${b ? t(b, { date: fmt.date(brk.date, false) }) : t('No clear break yet')} · ${t(x.cmf > 0 ? 'money flowing in' : 'money flowing out')}`;
    }
    default: return '';
  }
}

function LayersCard({ l }) {
  const s = l.study, pass = l.score >= l.pass_at;
  const rows = l.items.map((x, i) => ({ x, i })).reverse();
  return html`<${Fold} title=${html`<span>${t('7 layers')} · <b class=${pass ? 'up' : ''}>${l.score}/7</b></span>`}>
    <div class="layers">${rows.map(({ x, i }) => html`<div class=${cls('layer', `l${i + 1}`, x.ok ? 'ok' : 'no')}>
      <span class="n">${i + 1}</span><div class="lw"><b>${t(LAYER_NAMES[x.key])}</b><span>${layerLine(x, l.last_break)}</span></div>
      <${Icon} name=${x.ok ? 'checkCircle' : 'xCircle'} size=${17} /></div>`)}</div>
    <${More} label="What the 7 layers are"><p>${t('A checklist from GrowthX’s “Market mirror” video. It\'s built from standard formulas on daily prices. 1 trend (50-day average). 2 momentum (RSI and MACD). 3 volume (up days against down days). 4 volatility (the daily swing, ATR). 5 squeeze (Bollinger bands inside the Keltner channel). 6 the week and the month (each above its own average). 7 smart money (the last swing break, and money flow). The video trades only at 6/7 or more. Tested on EGX since {year}. The past, not a promise.', { year: s ? s.from.slice(0, 4) : '2016' })}</p><//>
  <//>`;
}

function SignalPanel({ data }) {
  const s = data.signal;
  const buy = s.action === 'BUY';
  // a BUY opens with its prices and the Log button; NEAR A BUY folds to one line, its reasons a tap away
  return html`<${Fold} open=${buy}
    title=${html`<span class="sig-title"><${StatusChip} status=${s.action} /> ${t('Score')} ${fmt.num(s.score, 0)}${s.setup ? ` · ${t(s.setup)}` : ''}</span>`}
    hint=${buy ? '' : t('In a strong uptrend but no entry trigger yet.')}>
    ${buy && html`<div class="stat-list" style="margin-bottom:14px">
      <span class="k"><${Term} k="buyupto">${t('Buy up to')}<//></span><span class="v">${fmt.price(s.entry_high)}</span>
      <span class="k"><${Term} k="stop">${t('Stop-loss')}<//></span><span class="v down">${fmt.price(s.stop)}</span>
      <span class="k"><${Term} k="target">${t('Target')}<//></span><span class="v up">${fmt.price(s.target)}</span>
      <span class="k">${t('Shares')}</span><span class="v">${s.shares ? fmt.int(s.shares) : '–'}</span>
      <span class="k">${t('Max loss')}</span><span class="v">${fmt.egp(s.risk_egp)}</span></div>`}
    <ul class="reasons" dir="auto">${(s.reasons || []).map(r => html`<li class=${/^Caution/.test(r) ? 'caution' : ''}>${tn(r)}</li>`)}</ul>
    ${buy && html`<a class="btn primary block" style="margin-top:14px"
      href=${`#/portfolio?buy=${encodeURIComponent(data.symbol)}&price=${s.entry_high.toFixed(2)}&shares=${s.shares || ''}`}>
      <${Icon} name="plus" />${t('Log this buy')}</a>`}
  <//>`;
}

// Where a level comes from: "swing low 2026-03-16" → "Swing low (16 Mar 2026)", each in the chosen language.

// The chart zone your stop or target sits at. levels.py puts a stop 0.3× the daily range under a support's low and a
// target 0.1× under a resistance's low; the range has moved since they were set, so the match is a little loose.
// A stop you set on a support is inside its zone; otherwise it's the nearest zone above the stop.
const stopZone = (p, c, atr) => {
  const zs = (c && c.supports) || [];
  return zs.find(z => p.stop >= z.low - 1e-3 && p.stop <= z.high + 1e-3)
    || zs.filter(z => z.low > p.stop && z.low - p.stop <= 0.6 * atr).sort((a, b) => a.low - b.low)[0] || null;
};
const targetZone = (p, c, atr) => ((c && c.resistances) || []).find(z => Math.abs(z.low - 0.1 * atr - p.target) <= 0.3 * atr) || null;
function nextTarget(p, c, atr) {
  const z = ((c && c.resistances) || []).find(r => r.low - 0.1 * atr > p.target * 1.02);
  return z ? z.low - 0.1 * atr : null;
}

function stopWhy(p, c, atr) {
  const z = stopZone(p, c, atr);
  if (p.my_stop && Math.abs(p.stop - p.my_stop) < 1e-6) {
    return z ? `${t('the stop you set, at support:')} ${sources(z.sources)}` : t('the stop you set');
  }
  if (z) return `${t('just under support:')} ${sources(z.sources)}`;
  if (p.stop >= p.avg_price * 0.9995) return t('raised as the price rose: it now protects at least your buy price');
  if (p.stop_src === 'yours') return t('the stop you entered');
  if (p.stop_src === 'formula') return t('no support in reach when you bought, so 2× the daily range under your price');
  if (p.stop_src === 'chart') return t('just under a support on the chart the day you bought');
  return '';
}

function targetWhy(p, c, atr) {
  const z = targetZone(p, c, atr);
  if (z) return `${t('just under resistance:')} ${sources(z.sources)}`;
  if (p.target_src === 'formula') return t('no resistance within reach when you bought, so 2× the risk');
  if (p.target_src === 'chart') return t('just under a resistance on the chart the day you bought');
  return '';
}

// "Stop" / "Target" beside the zone each one sits under: the plan's, or your position's when you hold it.
function tagFor(z, down, c, pos, atr) {
  if (pos) {
    if (down && z === stopZone(pos, c, atr)) {
      return html` <span class="tag down">${pos.stop < z.low - 1e-3
        ? t('Your stop ({price}) just under', { price: fmt.price(pos.stop) }) : t('Your stop')}</span>`;
    }
    if (!down && z === targetZone(pos, c, atr)) return html` <span class="tag up">${t('Your target')}</span>`;
    return '';
  }
  const same = (a, b) => (a || []).slice(0, 3).join('|') === (b || []).slice(0, 3).join('|');
  if (down && c.stop_why.length && same(z.sources, c.stop_why)) return html` <span class="tag down">${t('Stop')}</span>`;
  if (!down && c.target_why.length && same(z.sources, c.target_why)) return html` <span class="tag up">${t('Target')}</span>`;
  return '';
}

// Your own stop right on a support (local/api.js setStop).
async function stopAt(pos, price) {
  try {
    toast((await api(`/portfolio/${pos.id}/stop`, { method: 'POST', body: { stop: +price.toFixed(3) } })).message);
    refreshAll();
  } catch (err) {
    toast(err.message, 'error', 9000);
  }
}

function ZoneList({ c, pos, atr }) {
  // a support between your stop and the price can become your stop
  const canStop = z => STATIC && pos && pos.id && pos.stop != null && z.price > pos.stop + 1e-6 && z.price < c.close;
  // the level's 5 signs of strength (levels.test_zones): the dots, a line of how it was tested, and a flip tag
  const tested = k => (!k.touches ? t('Not reached in the last year') : [
    k.touches === 1 ? t('1 touch') : t('{n} touches', { n: k.touches }),
    k.held + k.broke > 0 && t('held {h} of {m}', { h: k.held, m: k.held + k.broke }), k.is_weekly && t('a weekly level'),
    k.ago === 0 ? t('touched in the last session') : k.ago != null && t('last touched {n} sessions ago', { n: k.ago }),
  ].filter(Boolean).join(' · '));
  const zone = (z, down) => html`<div class=${cls('zone', down ? 'down' : 'up')}><span class="p">${fmt.price(z.price)}
      <small><span dir="ltr">${fmt.pct(z.price / c.close - 1, 1)}</span></small></span>
    <span class="s" title=${t('Strength')}>${z.test ? '●'.repeat(z.test.score) + '○'.repeat(5 - z.test.score) : '●'.repeat(Math.min(5, Math.round(z.strength / 1.5)) || 1)}</span>
    <span class="w">${sources(z.sources)}${tagFor(z, down, c, pos, atr)}${z.test && z.test.flip && html` <span class="tag">${t(z.test.flip === 'up' ? 'Was a ceiling, now a floor' : 'Was a floor, now a ceiling')}</span>`}
      ${z.test && html`<div class="faint" style="font-size:11.5px">${tested(z.test)}</div>`}${down && canStop(z) && html`
      <button type="button" class="btn sm ghost zone-stop" onClick=${() => stopAt(pos, z.price)}>${t('Stop here')}</button>`}</span></div>`;
  return html`<div class="zone-list">
      ${(c.resistances || []).slice().reverse().map(z => zone(z, false))}
      <div class="zone now"><span class="p">${fmt.price(c.close)}</span><span>${t('Last close')}</span></div>
      ${(c.supports || []).map(z => zone(z, true))}</div>
    <p class="faint" style="font-size:12px;margin-top:8px">${t((c.supports || []).concat(c.resistances || []).some(z => z.test)
      ? 'Dots: the level’s 5 signs of strength. Touched 3+ times. Busy trading at it. A weekly level too. Touched in the last 3 months. Held more often than it broke.'
      : 'More dots: more tools agree on the level.')}</p>`;
}

// Stop-loss and target from the chart's support and resistance (egx_agent/levels.py), for every stock. When you hold
// it, your position's stop and target are the only ones shown (Your position), and this card lists the levels.
function LevelsPanel({ c, pos, atr, sym, tg }) {
  const hint = tg && tg.bot && html`<p class="faint tg-hint"><${Icon} name="bell" size=${13} />${' '}
    ${t('A Telegram message when it nears support or reaches resistance: send {cmd} to @{bot}.', { cmd: `/watch ${sym} levels`, bot: tg.bot })}</p>`;
  if (pos) {
    return html`<${Fold} title="Support & resistance levels" hint=${t('from the chart')}>
      <${ZoneList} c=${c} pos=${pos} atr=${atr} />
      <${More} label="How these are worked out"><p>${t(LEVELS_HOW)}</p><//>${hint}<//>`;
  }
  return html`<div class="card levels-card">
    <div class="card-title"><${Icon} name="target" size=${15} />${t('Stop-loss & target')}
      <span class="right faint">${t('from the chart')}</span></div>
    <div class="stat-list">
      <span class="k"><${Term} k="stop">${t('Stop-loss')}<//></span>
      <span class="v down">${fmt.price(c.stop)} <span class="faint" style="font-weight:500">${fmt.pct(-c.stop_pct, 1)}</span></span>
      <span class="k"><${Term} k="target">${t('Target')}<//></span>
      <span class="v up">${fmt.price(c.target)} <span class="faint" style="font-weight:500">${fmt.pct(c.target_pct, 1)}</span></span>
      ${c.target2 && html`<span class="k">${t('Next target')}</span>
        <span class="v up">${fmt.price(c.target2)} <span class="faint" style="font-weight:500">${fmt.pct(c.target2 / c.close - 1, 1)}</span></span>`}
      <span class="k"><${Term} k="rr">${t('Reward / risk')}<//></span><span class="v">${fmt.num(c.rr, 1)}×</span>
    </div>
    <ul class="level-why">
      ${c.stop_why.length > 0 && html`<li><b class="down">${t('Stop')}</b> ${t('just under support:')} ${sources(c.stop_why)}</li>`}
      ${c.method === 'atr' && html`<li><b class="down">${t('Stop')}</b> ${t('no support in range, so 2× the daily range')}</li>`}
      ${c.target_why.length > 0 && html`<li><b class="up">${t('Target')}</b> ${t('just under resistance:')} ${sources(c.target_why)}</li>`}
      ${!c.target_why.length && html`<li><b class="up">${t('Target')}</b> ${t('no resistance within reach, so {r}× the risk', { r: fmt.num(c.rr, 1) })}</li>`}
      ${c.hurdle && html`<li class="caution">${t('Resistance at {price} comes first: {what}', { price: fmt.price(c.hurdle.price), what: sources(c.hurdle.sources) })}</li>`}
    </ul>
    <p class="faint" style="font-size:12px;margin-top:10px">${t('For a buy at the last close ({price}). The agent logs these with your buy.', { price: fmt.price(c.close) })}</p>
    <${More} label="Support & resistance levels"><${ZoneList} c=${c} atr=${atr} /><//>
    <${More} label="How these are worked out"><p>${t(LEVELS_HOW)}</p><//>${hint}
  </div>`;
}

const LEVELS_HOW = 'The agent marks prices where buyers or sellers stepped in before. Swing highs and lows of the last '
  + 'year. Fibonacci retracements (23.6–78.6%) and extensions (127.2%, 161.8%) of the latest big rise. '
  + 'The 20- and 50-day averages. Monthly pivots. The most-traded price (6 months). The 1-year high. '
  + 'Levels close together make one zone. The more tools agree, the stronger it is. The stop goes a '
  + 'little under the nearest solid support. It\'s at least one normal daily move away, and at most the '
  + 'widest stop in Settings. The target goes a little under the first resistance that pays 1.5× the risk '
  + 'or more. It is a plan, not a promise.';

const SOURCES = { mubasher: 'Mubasher', reuters: 'Reuters', zawya: 'Zawya', 'dow-jones': 'Dow Jones', lse: 'LSE filings',
  alborsa: 'Al Borsa News', dne: 'Daily News Egypt' };

// Cash dividends (TradingView: the latest and the next announced; kept as they're seen), bonus shares/splits, and
// Mubasher's list of the company's corporate actions (announced → ex-date) from the exchange's filings.
function CorporatePanel({ c }) {
  const cash = c.dividends || [];
  const bonus = c.bonus || [];
  const acts = c.actions || [];
  const r = c.results;
  return html`<${Fold} title="Dividends, bonus shares & results"
      hint=${c.yield != null ? t('Yield {pct} a year', { pct: fmt.pct(c.yield, 1, false) }) : ''}>
    ${r && (r.next || r.last) && html`<div class="stat-list" style="margin-bottom:12px">
      ${r.next && html`<span class="k"><${Term} k="results">${t('Next results')}<//></span>
        <span class="v">${fmt.date(r.next)} <span class="tag">${t('expected')}</span></span>`}
      ${r.last && html`<span class="k">${t('Last results')}</span><span class="v" style="font-weight:500">${fmt.date(r.last)}</span>`}</div>`}
    ${cash.length ? html`<div class="stat-list">${cash.slice(0, 6).map(x => html`
      <span class="k">${fmt.date(x.ex_date)}${x.upcoming ? html` <span class="tag">${t('coming')}</span>` : ''}</span>
      <span class="v">${fmt.num(x.amount, x.amount < 1 ? 3 : 2)} ${t('EGP')}
        <span class="faint" style="font-weight:500"> ${fmt.pct(x.pct, 1, false)}${x.pay_date ? ` · ${t('paid {date}', { date: fmt.date(x.pay_date) })}` : ''}</span></span>`)}
      </div>` : html`<p class="muted" style="font-size:13px">${t('No cash dividend seen for it yet.')}</p>`}
    ${bonus.length > 0 && html`<div class="stat-list" style="margin-top:12px">${bonus.map(b => html`
      <span class="k">${fmt.date(b.ex_date)}</span><span class="v" style="font-weight:500">${b.text}</span>`)}</div>`}
    ${acts.length > 0 && html`<div class="card-sub" style="margin-top:14px;font-weight:650;font-size:13px">${t('Announcements (Mubasher)')}</div>
      <div class="stat-list" style="margin-top:6px">${acts.slice(0, 8).map(a => html`
        <span class="k">${a.effective ? fmt.date(a.effective) : '–'}${a.effective > todayISO() ? html` <span class="tag">${t('coming')}</span>` : ''}</span>
        <span class="v" style="font-weight:500">${t(a.label)}<span class="faint"> · ${t('announced {date}', { date: fmt.date(a.announced) })}</span></span>`)}</div>`}
    <${More} label="How to read these dates"><p>${t("Dates are ex-dates: buy before that day to get the dividend. Amounts per share, % of today's price, from TradingView. The announcements come from Mubasher's list of the exchange's filings. The next results date is TradingView's estimate from when the company reported before.")}</p><//><//>`;
}

// The company's numbers from TradingView (data/dividends.py FUNDAMENTALS), next to the middle of its sector.
const COMPANY = [
  ['market_cap', 'Market value', v => `${fmt.short(v)} ${t('EGP')}`],
  ['pe', 'Price / earnings (P/E)', v => (v > 0 ? `${fmt.num(v, 1)}×` : t('loss-making'))],
  ['pb', 'Price / book', v => `${fmt.num(v, 1)}×`],
  ['eps_growth', 'Profit growth (1 year)', v => fmt.pct(v, 0)],
  ['revenue_growth', 'Sales growth (1 year)', v => fmt.pct(v, 0)],
  ['net_margin', 'Net margin', v => fmt.pct(v, 0, false)],
  ['roe', 'Return on equity', v => fmt.pct(v, 0, false)],
  ['debt_equity', 'Debt / equity', v => `${fmt.num(v, 2)}×`],
];
const GROWTH = new Set(['eps_growth', 'revenue_growth']);

function CompanyPanel({ f, ff, ss }) {
  const v = f.values, med = f.sector_median || {};
  const rows = COMPANY.filter(([k]) => v[k] != null);
  return html`<${Fold} title="Company numbers"
      hint=${v.pe > 0 ? t('P/E {pe}', { pe: fmt.num(v.pe, 1) }) : v.market_cap ? t('Worth {v}', { v: `${fmt.short(v.market_cap)} ${t('EGP')}` })
        : ff ? t('Free float {p}', { p: fmt.pct(ff.value, 0, false) }) : ''}>
    <div class="stat-list">${rows.map(([k, label, show]) => html`
      <span class="k">${t(label)}</span>
      <span class=${cls('v', GROWTH.has(k) && tone(v[k]))}>${show(v[k])}${k !== 'market_cap' && med[k] != null
        ? html`<span class="faint" style="font-weight:500"> · ${t('sector')} ${show(med[k])}</span>` : ''}</span>`)}
      ${ff && html`<span class="k">${t('Free float')}</span><span class="v">${fmt.pct(ff.value, 0, false)}<span class="faint" style="font-weight:500"> · ${
        ff.af != null && ff.mub != null ? (ff.differ ? t('the lower of Arab Finance {a} and Mubasher {m}', { a: fmt.pct(ff.af, 0, false), m: fmt.pct(ff.mub, 0, false) })
          : t('Arab Finance and Mubasher agree')) : t(ff.af != null ? "Arab Finance's owners list" : ff.mub != null ? "Mubasher's owners list" : 'TradingView')}</span></span>`}
    </div>
    ${ss && html`<div class="stat-list" style="margin-top:6px"><span class="k">${t('Short selling')}</span>
      <span class="v">${t('Allowed from {date}', { date: fmt.date(ss.from, false) })}</span></div>`}
    ${rows.length < COMPANY.length && html`<p class="faint" style="font-size:12px;margin-top:8px">${t('TradingView has no figure for the rest.')}</p>`}
    <${More} label="What these mean"><p>${t(COMPANY_HOW)}</p><//>
    ${f.updated && html`<p class="faint" style="font-size:11.5px;margin-top:8px">${t('From TradingView, the latest yearly figures, checked {date}. Sector: the middle of {n} companies in {sector}.', {
      date: fmt.date((f.updated || '').slice(0, 10)), n: fmt.int(f.peers), sector: t(f.sector || 'Other') })}</p>`}<//>`;
}

// Analysts' 12-month targets from TradingView (data/dividends.py ANALYSTS), against today's close.
function AnalystPanel({ a, close }) {
  const gap = close ? a.avg / close - 1 : null;
  return html`<${Fold} title="Analysts' targets"
      hint=${gap != null ? t('{p} to the average', { p: fmt.pct(gap, 0) }) : fmt.price(a.avg)}>
    <div class="stat-list">
      <span class="k">${t('Average target')}</span>
      <span class="v">${fmt.price(a.avg)}${gap != null ? html` <span class=${tone(gap)}>${fmt.pct(gap, 0)}</span>` : ''}</span>
      ${a.n > 1 && html`<span class="k">${t('Lowest – highest')}</span><span class="v">${fmt.price(a.low)} – ${fmt.price(a.high)}</span>`}
      <span class="k">${t('Ratings')}</span>
      <span class="v">${t('{b} buy · {h} hold · {s} sell', { b: a.buy, h: a.hold, s: a.sell })}</span>
    </div>
    <${More} label="About these"><p>${t(ANALYST_HOW)}</p><//>
    <p class="faint" style="font-size:11.5px;margin-top:8px">${t('From TradingView, {n} analysts, checked {date}.', {
      n: fmt.int(a.n), date: fmt.date((a.updated || '').slice(0, 10)) })}</p><//>`;
}

// Buyers and sellers, from Mubasher (data/mubasher.py): each session's money that bought at the asking price against
// the money that sold at the bid, the last 20 sessions. Who pushed the price, not where it goes next.
function BuySellCard({ list }) {
  const last = list[list.length - 1];
  const net = list.reduce((a, r) => a + r.buy - r.sell, 0);
  const max = Math.max(1, ...list.map(r => Math.abs(r.buy - r.sell)));
  const total = last.buy + last.sell;
  return html`<${Fold} title="Buyers and sellers" hint=${total > 0 ? t('Buyers {p}', { p: fmt.pct(last.buy / total, 0, false) }) : ''}>
    <${BuySellBar} bs=${[last.buy, last.sell, last.date]} />
    ${list.length > 1 && html`<div class="bs-days" role="img" aria-label=${t('Buyers minus sellers, each session')}>${list.map(r => {
      const n = r.buy - r.sell;
      return html`<span class=${n >= 0 ? 'up' : 'down'} style=${`height:${3 + 33 * Math.abs(n) / max}px`}
        title=${`${fmt.date(r.date, false)} · ${fmt.short(n)} ${t('EGP')}`}></span>`;
    })}</div>
    <p class="faint" style="font-size:12.5px;margin-top:6px">${t(net >= 0 ? 'Last {n} sessions: buyers paid {v} EGP more than sellers got.'
      : 'Last {n} sessions: sellers got {v} EGP more than buyers paid.', { n: list.length, v: fmt.short(Math.abs(net)) })}</p>`}
    <${More} label="About these"><p>${t(BUYSELL_HOW)}</p><//><//>`;
}

// The latest results, from Mubasher on the day they're announced: the profit against the same period a year before.
function ResultsCard({ list }) {
  const r0 = list[0];
  return html`<${Fold} title="Latest results" hint=${periodText(r0)}>
    <div class="stat-list">${list.map(r => html`
      <span class="k">${fmt.date(r.announced, false)}</span><span class="v" style="font-weight:500">${resultText(r)}</span>`)}</div>
    <p class="faint" style="font-size:11.5px;margin-top:8px">${t('Net profit, from Mubasher on the day it was announced.')}${
      r0.pe > 0 ? ` ${t('P/E {pe} then.', { pe: fmt.num(r0.pe, 1) })}` : ''}</p><//>`;
}

// Brokers' fair values and ratings, from Mubasher: each broker's latest in the last 18 months.
function FairValuesCard({ list, close }) {
  return html`<${Fold} title="Brokers' fair values" hint=${t('{n} brokers', { n: list.length })}>
    <div class="stat-list">${list.map(f => html`
      <span class="k" dir="auto">${f.source}</span>
      <span class="v">${fmt.price(f.value)}${close ? html` <span class=${tone(f.value / close - 1)}>${fmt.pct(f.value / close - 1, 0)}</span>` : ''}${
        f.rating ? ` · ${t(f.rating)}` : ''}<span class="faint" style="font-weight:400"> · ${fmt.date(f.released)}</span></span>`)}</div>
    <${More} label="About these"><p>${t(FAIR_HOW)}</p><//><//>`;
}

// Insiders' trades the exchange published (board members, managers, their families), from Mubasher, a year.
function InsidersCard({ list }) {
  const shown = list.slice(0, 10);
  return html`<${Fold} title="Insiders' trades" hint=${t('{n} in a year', { n: list.length })}>
    <div class="stat-list">${shown.map(x => html`
      <span class="k">${fmt.date(x.date, false)}</span>
      <span class="v" style="font-weight:500"><bdi class=${x.side === 'buy' ? 'up' : 'down'}>${t(x.side === 'buy' ? 'Bought' : 'Sold')}</bdi> · ${t('{n} shares at {p}', { n: fmt.int(x.shares), p: fmt.price(x.price) })} · <bdi>${fmt.short(x.shares * x.price)} ${t('EGP')}</bdi>${
          x.who ? html`<span class="faint" dir="auto"> · ${x.who}</span>` : ''}</span>`)}</div>
    <${More} label="About these"><p>${t(INSIDERS_HOW)}</p><//><//>`;
}

// The company's calendar from Mubasher: what's coming (soonest first), then the last year's events.
const EVENT_KINDS = { Dividends: 'Dividends', 'Shareholder Meeting': 'Shareholder meeting',
  'Extraordinary Shareholder Meeting': 'Extraordinary meeting', 'Board of Directors Meeting': 'Board meeting',
  'Ordinary and Extraordinary General Meeting': 'Shareholder meeting', 'General Company Events': 'Company news', Actions: 'Company action' };
function CalendarCard({ list }) {
  const today = todayISO();
  const next = list.filter(e => e.date >= today).reverse();
  const rows = [...next, ...list.filter(e => e.date < today).slice(0, 8)];
  return html`<${Fold} title="Company calendar" open=${next.length > 0}
      hint=${next.length ? t('Next: {date}', { date: fmt.date(next[0].date, false) }) : t('Nothing coming yet')}>
    <div class="stat-list">${rows.map(e => html`
      <span class="k" style=${e.date >= today ? 'color:var(--up);font-weight:600' : ''}>${fmt.date(e.date)}</span>
      <span class="v" style="font-weight:500">${t(EVENT_KINDS[e.category] || e.category)}<span class="faint" style="font-weight:400"> · ${
        t(e.title)}${e.time ? ` · ${e.time}` : ''}</span></span>`)}</div>
    <p class="faint" style="font-size:11.5px;margin-top:8px">${t('Meetings and dividend dates, from Mubasher. Green: coming.')}</p><//>`;
}

// The company's own filings to the exchange, as Mubasher lists them (each links to the filing, in English).
function FilingsCard({ list }) {
  return html`<${Fold} title="Company announcements" hint=${t('{n} in a year', { n: list.length })}>
    <div class="stat-list">${list.map(a => html`
      <span class="k">${fmt.date(a.published.slice(0, 10), false)}</span>
      <span class="v" style="font-weight:500" dir="ltr">${a.url ? html`<a href=${a.url} target="_blank" rel="noopener noreferrer">${a.title}</a>` : a.title}</span>`)}</div>
    <p class="faint" style="font-size:11.5px;margin-top:8px">${t("The company's own filings to the exchange, from Mubasher. In English.")}</p><//>`;
}

const BUYSELL_HOW = 'Each trade has a buyer and a seller. When a buyer pays the price a seller asks, the money counts for buyers. When a seller takes the price a buyer bids, it counts for sellers. More money from buyers means buyers were in a hurry, so they pushed the price. It shows who pushed the price that day, not where it goes next. From Mubasher. The agent\'s signals don\'t use it.';

const FAIR_HOW = 'A fair value is the price a broker\'s analyst thinks the stock is worth. Each line is that broker\'s latest. Old ones can be far from today. Analysts\' targets often run too high. Read them as one opinion. From Mubasher. The agent\'s signals don\'t use them.';

const INSIDERS_HOW = 'Insiders are board members, managers and their families. They must tell the exchange when they buy or sell. It publishes the trade a few days later. Insiders buying with their own money can be a good sign. Selling often has other reasons, like paying bills. The name is usually not given. From Mubasher. The agent\'s signals don\'t use them.';

// Big owners buying or selling: each time the owners lists are read again (about monthly), what moved
// (data/ownership.py owner_moves), the last 12 months.
function OwnerMoves({ list }) {
  return html`<${Fold} title="Big owners' moves" hint=${t('{n} in a year', { n: list.length })}>
    <div class="stat-list">${list.map(m => html`
      <span class="k">${fmt.date(m.seen.slice(0, 10), false)}</span><span class="v" style="font-weight:500" dir="auto">${ownerText(m)}</span>`)}</div>
    <${More} label="About these"><p>${t(OWNERS_HOW)}</p><//><//>`;
}

// Big deals: a block of the stock's shares traded in one go, from its own headlines (data/news.py big_deals), the
// last 12 months. Who's behind it, when the headline says.
const DEAL_SIDE = { buy: 'Bought', sell: 'Sold' };
const DEAL_WHO = {
  insider: 'a company official', fund: 'a fund', company: 'a company or institution',
  shareholder: 'a shareholder', staff: "the staff's reward plan",
};
function BigDeals({ list }) {
  const shown = list.slice(0, 10);
  return html`<${Fold} title="Big deals" hint=${t('{n} in a year', { n: list.length })}>
    <div class="stat-list">${shown.map(d => html`
      <span class="k">${fmt.date(d.published.slice(0, 10), false)}</span>
      <span class="v" style="font-weight:500">
        <bdi class=${d.side === 'buy' ? 'up' : d.side === 'sell' ? 'down' : ''}>${t(DEAL_SIDE[d.side] || 'Changed hands')}</bdi>${
          d.value != null && html` · <bdi>${fmt.short(d.value)} ${t('EGP')}</bdi>`}${d.who && html` · <bdi>${t(DEAL_WHO[d.who])}</bdi>`}
        <a class="faint" style="display:block;font-weight:400;font-size:12px" href=${d.url} target="_blank" rel="noopener noreferrer" dir="auto">${d.title}</a>
      </span>`)}</div>
    <${More} label="About these"><p>${t(DEALS_HOW)}</p><//><//>`;
}

const DEALS_HOW = 'A big deal is a large block of shares traded in one go. It\'s taken from the stock\'s own headlines (Mubasher, Reuters, Zawya). Funds, companies, big owners and the company\'s officials make these, rarely small investors. So they show when a big player bought or sold. A headline usually names one side only. "Changed hands" means it didn\'t say who bought. Only deals in the news are here, so some are missing. The agent reads each stock\'s news every few days. Its signals don\'t use these.';

const OWNERS_HOW = 'Each company\'s list of big owners is read again about once a month (Arab Finance\'s latest disclosure, or Mubasher\'s). It\'s compared with the last one. A stake that moved half a point or more shows here. So does a new owner, or one that left the list. They show on the day the new list was read, which can be weeks after the trade. An owner that left usually fell under 5% or sold out. The agent\'s signals don\'t use these.';

const ANALYST_HOW = 'Where brokers\' analysts think the price will be in about 12 months. And whether they say buy, hold or sell. TradingView doesn\'t say when each target was set. So one can be months old, especially a target far below today\'s price. Studies find analysts\' targets run too high and miss by a lot. Read them as one opinion. Most EGX companies have one to four analysts. Many have none. The agent\'s signals don\'t use them.';

const COMPANY_HOW = 'P/E: the price divided by a year\'s profit per share. Lower is cheaper, but growing companies usually cost more. Price / book: the price against what the company owns minus what it owes. Growth: the last 12 months against the 12 before. It\'s in EGP, so inflation lifts it too. Net margin: profit from each pound of sales. Return on equity: yearly profit on the owners\' money. Debt / equity: borrowing against the owners\' money. Over 1 is a lot, except for banks. Free float: the share of the company anyone can trade. It leaves out owners of 5% or more. It comes from the owners lists of Arab Finance and Mubasher, the lower of the two. A list that misses an owner makes the float look bigger. When neither has a list, it\'s TradingView\'s. Family members or related companies under 5% each still count as free. The exchange also counts GDR shares as not free, so its figure can be lower. A small float moves more on less money. The agent\'s signals don\'t use these. They help you know the company.';

// Your position: the same card as Today and My Portfolio (live price, P&L, stop to target), and where the stop and
// target come from. The stop rises to each new support under the price (egx_agent/engine.py); the target stays.
function PositionPanel({ p, hold, c, atr, quotes }) {
  const next = p.stop != null && c ? nextTarget(p, c, atr) : null;
  const sw = p.stop != null ? stopWhy(p, c, atr) : '';
  const tw = targetWhy(p, c, atr);
  return html`<${PositionCard} p=${livePosition(p, quotes)} hold=${hold}>
    ${(sw || tw || next) && html`<${More} label="Where the stop and target come from"><ul class="level-why">
      ${sw && html`<li><b class="down">${t('Stop')}</b> ${sw}</li>`}
      ${tw && html`<li><b class="up">${t('Target')}</b> ${tw}</li>`}
      ${next && html`<li><b class="up">${t('Next target')}</b> ${fmt.price(next)}: ${t('the next resistance above your target, if the price gets through it')}</li>`}
    </ul>
    <p class="faint" style="font-size:12px;margin-top:8px">${p.stops_mine
      ? t('The stop stays where it is until you change it (Settings → Your stops). The target stays where it was set.')
      : t('Each evening the stop rises to just under the newest support below the price, and never goes down. The target stays where it was set.')}</p><//>`}
    <a class="btn sm block" href=${`#/portfolio?open=${p.id}`}>${t('Sell or edit in My Portfolio')}</a>
  <//>`;
}

function ShariahPanel({ info }) {
  return html`<${Fold} title="Shariah details" hint=${info.kashif_label || ''}>
    <div class="stat-list">
      <span class="k">${t('Kashif status')}</span><span class="v" dir="auto">${info.kashif_label || 'not listed'}</span>
      <span class="k">${t('Purity grade')}</span><span class="v">${info.purity || '–'}</span>
      <span class="k">${t('Purification')}</span><span class="v">${info.purification_pct || '–'}</span>
      <span class="k">${t('Statements date')}</span><span class="v">${info.statements_date || '–'}</span>
      <span class="k">${t('EGX33 member')}</span><span class="v">${info.egx33 ? (info.egx33_manual ? 'yes (added by you)' : 'yes') : 'no'}</span>
      <span class="k">${t('Last checked')}</span><span class="v">${info.kashif_updated ? fmt.date(info.kashif_updated) : '–'}</span>
    </div>
    <a class="btn sm block" style="margin-top:14px" href=${info.kashif_url} target="_blank" rel="noopener">
      ${t('Open on kasheif.com')} <${Icon} name="external" size=${14} /></a><//>`;
}
