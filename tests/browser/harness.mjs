// Browser checks for the UI shell and shared components (plan section 5, AC20 prerequisites).
//
//   PLAYWRIGHT_CORE=<path to the playwright-core package folder> [SHOT_DIR=<folder>] node tests/browser/harness.mjs
//
// Starts its own static server on 127.0.0.1 (public/ at the root, tests/browser/ under /tests/browser/),
// drives headless Chrome (playwright-core, channel 'chrome'), prints PASS or FAIL per check and exits 1
// when anything fails. The server and the browser are always closed before exit.
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, '..', '..');
const publicDir = path.join(repo, 'public');
const shotDir = process.env.SHOT_DIR || path.join(os.tmpdir(), 'plainquery-ui-shots');
const coreDir = process.env.PLAYWRIGHT_CORE;
if (!coreDir) {
  console.error('Set PLAYWRIGHT_CORE to the folder of the playwright-core package.');
  process.exit(2);
}
const { chromium } = createRequire(path.join(coreDir, 'package.json'))(coreDir);
fs.mkdirSync(shotDir, { recursive: true });

const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.json': 'application/json' };

function startServer() {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://x');
    let rel = decodeURIComponent(url.pathname);
    let base = publicDir;
    if (rel.startsWith('/tests/browser/')) {
      base = here;
      rel = rel.slice('/tests/browser'.length);
    }
    if (rel === '/' || rel === '') rel = '/index.html';
    const file = path.resolve(path.join(base, rel));
    if (!file.startsWith(base + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
      res.writeHead(404, { 'content-type': 'text/plain' });
      res.end('not found');
      return;
    }
    res.writeHead(200, { 'content-type': TYPES[path.extname(file)] ?? 'application/octet-stream', 'cache-control': 'no-store' });
    fs.createReadStream(file).pipe(res);
  });
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(server)));
}

// ---- colour maths (WCAG 2.x) ----
function parseColor(text) {
  const m = /rgba?\(([^)]+)\)/.exec(text);
  if (m) {
    const [r, g, b, a = 1] = m[1].split(/[\s,/]+/).filter(Boolean).map(Number);
    return { r, g, b, a };
  }
  const hex = /^#([0-9a-f]{6})$/i.exec(text.trim());
  if (hex) return { r: parseInt(hex[1].slice(0, 2), 16), g: parseInt(hex[1].slice(2, 4), 16), b: parseInt(hex[1].slice(4), 16), a: 1 };
  throw new Error(`cannot parse colour ${text}`);
}
function lum({ r, g, b }) {
  const f = (v) => ((v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}
function ratio(a, b) {
  const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}
function over(top, under) {
  const a = top.a;
  return { r: top.r * a + under.r * (1 - a), g: top.g * a + under.g * (1 - a), b: top.b * a + under.b * (1 - a), a: 1 };
}

// ---- result bookkeeping ----
let failures = 0;
function report(tag, name, ok, detail = '') {
  if (!ok) failures += 1;
  console.log(`${ok ? 'PASS' : 'FAIL'} [${tag}] ${name}${detail ? ` (${detail})` : ''}`);
}

const tokens = (() => {
  const css = fs.readFileSync(path.join(publicDir, 'css', 'tokens.css'), 'utf8');
  const out = {};
  for (const m of css.matchAll(/--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})\s*;/g)) out[m[1]] = parseColor(m[2]);
  return out;
})();

function tokenContrast() {
  // [text token, background token, minimum]: every pair the CSS uses for text, plus chart marks at 3:1
  const pairs = [
    ['ink', 'page', 4.5], ['ink', 'panel', 4.5], ['steel', 'page', 4.5], ['steel', 'panel', 4.5],
    ['accept', 'panel', 4.5], ['accept', 'page', 4.5], ['reject', 'panel', 4.5], ['reject', 'page', 4.5],
    ['ink', 'tape', 4.5], ['page', 'ink', 4.5], ['line', 'ink', 4.5], ['page', 'steel', 4.5],
    ['series-1', 'panel', 3], ['series-2', 'panel', 3], ['series-3', 'panel', 3],
    ['steel', 'panel', 3], ['accept', 'panel', 3], ['reject', 'panel', 3],
  ];
  const seen = new Set();
  for (const [fg, bg, min] of pairs) {
    const key = `${fg}/${bg}/${min}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const r = ratio(tokens[fg], tokens[bg]);
    report('tokens', `contrast ${fg} on ${bg} >= ${min}:1`, r >= min, r.toFixed(2));
  }
}

const SEL_INTERACTIVE = 'a[href], button:not(:disabled), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex="0"]';

async function collectConsole(page, sink) {
  page.on('console', (msg) => {
    if (msg.type() === 'error') sink.errors.push(`console: ${msg.text()}`);
  });
  page.on('pageerror', (err) => sink.errors.push(`pageerror: ${err.message}`));
  page.on('requestfailed', (req) => sink.errors.push(`requestfailed: ${req.url()}`));
  page.on('request', (req) => sink.requests.push(req.url()));
}

async function domContrast(page, tag) {
  const items = await page.evaluate(() => {
    const out = [];
    const hidden = (el) => {
      for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
        const cs = getComputedStyle(n);
        if (cs.display === 'none' || cs.visibility === 'hidden') return true;
        if (n.matches?.(':disabled') || n.closest?.('button:disabled')) return true;
      }
      return false;
    };
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const seen = new Set();
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!node.nodeValue.trim()) continue;
      const el = node.parentElement;
      if (!el || seen.has(el) || ['SCRIPT', 'STYLE', 'TITLE', 'DESC'].includes(el.tagName.toUpperCase())) continue;
      seen.add(el);
      if (hidden(el)) continue;
      const rect = el.getBoundingClientRect();
      if (rect.width <= 1 && rect.height <= 1) continue; // sr-only
      const cs = getComputedStyle(el);
      const fg = el instanceof SVGElement ? cs.fill : cs.color;
      const chain = [];
      for (let n = el; n && n.nodeType === 1; n = n.parentElement) chain.push(getComputedStyle(n).backgroundColor);
      out.push({ text: node.nodeValue.trim().slice(0, 40), fg, chain });
    }
    return out;
  });
  let worst = { r: 99, text: '' };
  let bad = [];
  for (const it of items) {
    let bg = { r: 255, g: 255, b: 255, a: 1 };
    for (const c of it.chain.slice().reverse()) {
      const p = parseColor(c);
      if (p.a > 0) bg = over(p, bg);
    }
    const fg = over(parseColor(it.fg), bg);
    const r = ratio(fg, bg);
    if (r < worst.r) worst = { r, text: it.text };
    if (r < 4.5) bad.push(`${it.text} ${r.toFixed(2)}`);
  }
  report(tag, `rendered text contrast >= 4.5:1 on ${items.length} text elements`, items.length > 60 && bad.length === 0, bad.length ? bad.slice(0, 4).join('; ') : `lowest ${worst.r.toFixed(2)} ("${worst.text}")`);
}

async function tabThrough(page, tag) {
  await page.evaluate((sel) => {
    document.querySelectorAll(sel).forEach((el, i) => el.setAttribute('data-tabid', String(i)));
  }, SEL_INTERACTIVE);
  const expected = await page.evaluate((sel) => Array.from(document.querySelectorAll(sel)).filter((el) => el.getClientRects().length > 0).length, SEL_INTERACTIVE);
  const reached = new Map();
  for (let i = 0; i < expected + 6; i++) {
    await page.keyboard.press('Tab');
    const info = await page.evaluate(() => {
      const el = document.activeElement;
      if (!el || el === document.body) return null;
      const cs = getComputedStyle(el);
      return { id: el.getAttribute('data-tabid'), label: (el.textContent || el.tagName).trim().slice(0, 24), outlineStyle: cs.outlineStyle, outlineWidth: cs.outlineWidth, outlineColor: cs.outlineColor, shadow: cs.boxShadow };
    });
    if (info?.id !== undefined && info?.id !== null) reached.set(info.id, info);
  }
  const all = [...reached.values()];
  report(tag, `Tab reaches every interactive element`, reached.size === expected, `${reached.size} of ${expected}`);
  const noRing = all.filter((i) => !(i.outlineStyle === 'solid' && i.outlineWidth === '3px' && parseColor(i.outlineColor).r === 242 && parseColor(i.outlineColor).g === 183 && i.shadow.includes('rgb(20, 32, 43)')));
  report(tag, 'focus ring is 3px tape plus ink outline on every focused element', all.length > 0 && noRing.length === 0, noRing.slice(0, 3).map((i) => `${i.label}: ${i.outlineWidth} ${i.outlineColor}`).join('; '));
}

async function noOverflow(page, tag, what) {
  const m = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth, bw: document.body.scrollWidth }));
  report(tag, `no horizontal scroll (${what})`, m.sw <= m.cw && m.bw <= m.cw, `scrollWidth ${m.sw}, clientWidth ${m.cw}`);
}

async function harnessChecks(browser, base, vp) {
  const tag = `${vp.width}x${vp.height} harness`;
  const ctx = await browser.newContext({ viewport: vp, reducedMotion: 'no-preference' });
  await ctx.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: base });
  const page = await ctx.newPage();
  const sink = { errors: [], requests: [] };
  await collectConsole(page, sink);
  await page.goto(`${base}/tests/browser/harness.html`);
  await page.waitForFunction(() => window.__ready === true);
  await page.waitForTimeout(100);

  await noOverflow(page, tag, 'document');
  const wide = await page.evaluate(() => {
    const wraps = Array.from(document.querySelectorAll('.table-wrap'));
    const w = wraps[1];
    return { scroll: w.scrollWidth, client: w.clientWidth, docOk: document.documentElement.scrollWidth <= document.documentElement.clientWidth };
  });
  if (vp.width < 600) report(tag, 'wide table scrolls inside its own container', wide.scroll > wide.client && wide.docOk, `${wide.scroll} > ${wide.client}`);

  // verdicts
  const v = await page.evaluate(async () => {
    const { doorNumber } = await import('/js/lib/doorbank.js');
    const strips = Array.from(document.querySelectorAll('.verdict'));
    const [acc, rej, unav] = strips;
    return {
      roles: strips.every((s) => s.getAttribute('role') === 'status'),
      accNumber: acc.querySelector('.door-number')?.textContent,
      expectNumber: doorNumber('7f3a91c2'),
      accText: acc.textContent,
      rejItems: Array.from(rej.querySelectorAll('li.reason')).map((li) => ({ code: li.querySelector('.reason__code')?.textContent, msg: !!li.querySelector('.reason__message')?.textContent, frag: li.querySelector('.reason__fragment')?.textContent ?? null, hint: li.querySelector('.reason__hint')?.textContent ?? null })),
      rejTags: Array.from(rej.querySelectorAll('.door-tag')).map((t) => t.textContent),
      rejNumber: rej.querySelector('.door-number'),
      unavTags: Array.from(unav.querySelectorAll('.door-tag')).map((t) => t.textContent),
      unavNumber: !!unav.querySelector('.door-number'),
      fiveCodes: Array.from(document.querySelectorAll('.verdict-door')).at(-1).textContent,
      doors: { H04: doorNumber('7f3a91c2'), A01: doorNumber('00000000'), none: doorNumber(null) },
    };
  });
  report(tag, 'verdict strips are role=status', v.roles);
  report(tag, 'accepted verdict shows the door number built from the hash', /^[A-H]-\d\d$/.test(v.accNumber) && v.accNumber === v.expectNumber && v.doors.H04 === 'H-04' && v.doors.A01 === 'A-01' && v.doors.none === '--', `${v.accNumber}`);
  report(tag, 'accepted verdict shows the limit note and the row cap', v.accText.includes('LIMIT added: 501') && v.accText.includes('capped at 500 rows'));
  report(tag, 'rejected verdict lists every reason with code, message, fragment and hint', v.rejItems.length === 3 && v.rejItems[0].code === 'multiple_statements' && v.rejItems[1].hint?.includes('parcel_id') && v.rejItems[2].frag?.startsWith('read_csv') && v.rejItems.every((r) => r.msg) && v.rejItems[1].frag === 'recipient_hash' && v.rejItems[2].hint === null);
  report(tag, 'rejected verdict shows a tag per code and no door number', v.rejTags.join(',') === 'multiple_statements,restricted_column,function_not_allowed' && v.rejNumber === null, v.rejTags.join(','));
  report(tag, 'guard unavailable looks latched and never shows a door number', v.unavTags.join() === 'guard_unavailable' && !v.unavNumber);
  report(tag, 'more than three codes are summarised', v.fiveCodes.includes('+2 more') && !v.fiveCodes.includes('d_code'));

  // door animation (motion allowed)
  const motion = await page.evaluate(async () => {
    await Promise.all(document.getAnimations().map((a) => a.finished.catch(() => null)));
    const acc = document.querySelector('.verdict-door[data-state="accepted"] .door-leaf');
    const rej = document.querySelector('.verdict-door[data-state="rejected"] .door-leaf');
    const cs = getComputedStyle(acc);
    return { name: cs.animationName, dur: cs.animationDuration, accT: cs.transform, rejT: getComputedStyle(rej).transform, rejAnim: getComputedStyle(rej).animationName };
  });
  const scaleX = Number((/matrix\(([^,]+),/.exec(motion.accT) ?? [])[1]);
  report(tag, 'door swing is a 150 ms transform animation; open door is narrowed, latched door is not', motion.name === 'door-swing' && motion.dur === '0.15s' && scaleX > 0.2 && scaleX < 0.4 && motion.rejT === 'none' && motion.rejAnim === 'none', `${motion.name} ${motion.dur} scaleX ${scaleX}`);

  // tables
  const t = await page.evaluate(() => {
    const table = document.querySelector('.data-table');
    const rows = Array.from(table.querySelectorAll('tbody tr'));
    const first = rows[0];
    const numCell = first.querySelector('td[data-col="pickup_rate"]');
    const idCell = first.querySelector('td[data-col="locker_id"]');
    const nameCell = first.querySelector('td[data-col="site_name"]');
    return {
      n: rows.length,
      gutter: rows.map((r) => r.querySelector('th.gutter')?.textContent),
      headGutter: table.querySelector('thead th.gutter .sr-only')?.textContent,
      rate: numCell.textContent, align: getComputedStyle(numCell).textAlign, nameAlign: getComputedStyle(nameCell).textAlign,
      count: first.querySelector('td[data-col="parcels"]').textContent, dwell: first.querySelector('td[data-col="avg_dwell"]').textContent,
      idMono: idCell.classList.contains('mono'), nameMono: nameCell.classList.contains('mono'),
      tab: table.closest('.table-wrap').getAttribute('tabindex'), region: table.closest('.table-wrap').getAttribute('role'),
      tnum: getComputedStyle(numCell).fontVariantNumeric, note: table.closest('.table-block').querySelector('.note')?.textContent,
      caption: table.querySelector('caption').textContent,
    };
  });
  report(tag, 'table has 12 rows with a door-number gutter 01..12', t.n === 12 && t.gutter.join() === Array.from({ length: 12 }, (_, i) => String(i + 1).padStart(2, '0')).join() && t.headGutter === 'Row');
  report(tag, 'numbers are formatted by unit, right aligned, tabular', t.rate === '90.0%' && t.count === '1,200' && t.dwell === '4.3 h' && t.align === 'right' && t.nameAlign === 'left' && t.tnum.includes('tabular-nums'), `${t.rate} ${t.count} ${t.dwell} ${t.align}`);
  report(tag, 'ids use the mono face, words do not; scroll region is focusable and named; note and caption shown', t.idMono && !t.nameMono && t.tab === '0' && t.region === 'region' && t.note === '12 of 4,812 rows shown.' && t.caption.length > 0);

  // charts
  const c = await page.evaluate(() => {
    const [bar, line] = [document.querySelector('#bar-holder svg.chart__svg'), document.querySelector('#line-holder svg.chart__svg')];
    const figs = Array.from(document.querySelectorAll('.chart-figure'));
    const texts = (svg) => Array.from(svg.querySelectorAll('text.chart-value')).map((t) => t.textContent);
    const vbw = (svg) => Number(svg.getAttribute('viewBox').split(' ')[2]);
    const longBar = figs[0].querySelector('svg.chart__svg');
    const longLabel = Array.from(longBar.querySelectorAll('text')).find((t) => t.querySelector('title')?.textContent.startsWith('A very long'));
    const lineFig = figs[1].querySelector('svg.chart__svg');
    return {
      barLabel: bar.getAttribute('aria-label'), barTitle: bar.querySelector('title')?.textContent, barRole: bar.getAttribute('role'),
      bars: bar.querySelectorAll('rect.bar').length, barVals: texts(bar), vb: vbw(bar), holder: document.querySelector('#bar-holder').clientWidth,
      legend: document.querySelectorAll('#bar-holder .chart-legend li').length,
      lineVals: texts(line), linePaths: line.querySelectorAll('path.line').length,
      cut: longLabel?.firstChild?.textContent, cutTitle: longLabel?.querySelector('title')?.textContent,
      figBarTable: figs[0].querySelector('.data-table')?.textContent, figBarRows: figs[0].querySelectorAll('tbody tr').length,
      fig3Paths: lineFig.querySelectorAll('path.line').length, fig3Dash: [1, 2, 3].map((n) => getComputedStyle(lineFig.querySelector(`path.line-${n}`)).strokeDasharray),
      fig3Marks: [1, 2, 3].map((n) => lineFig.querySelectorAll(`.mark-${n}`).length),
      fig3Tag: [1, 2, 3].map((n) => lineFig.querySelector(`.mark-${n}`).tagName),
      fig3TableRows: figs[1].querySelectorAll('tbody tr').length, fig3Cell: figs[1].querySelector('tbody tr:nth-child(7) td[data-col="s2"]').textContent,
      fig3EndLabels: texts(lineFig), fig3Legend: figs[1].querySelectorAll('.chart-legend li').length,
      desc: bar.querySelector('desc')?.textContent,
    };
  });
  report(tag, 'bar chart: aria-label, <title>, one rect per value, direct value labels', c.barLabel === 'Pickup rate by site type' && c.barTitle === c.barLabel && c.barRole === 'img' && c.bars === 6 && c.barVals.join() === '87.3%,88.0%,91.0%,90.5%,84.2%,85.0%', c.barVals.join(' '));
  report(tag, 'bar chart: two series get a legend, drawn at the container width (1:1 viewBox)', c.legend === 2 && c.vb <= c.holder + 1 && c.vb >= 280, `viewBox ${c.vb}, container ${c.holder}`);
  report(tag, 'bar chart: long category cut with an ellipsis and the full text in a <title>', !!c.cut && c.cutTitle.startsWith('A very long site type') && c.cut.length < c.cutTitle.length, `${JSON.stringify(c.cut)} | ${JSON.stringify(c.cutTitle?.slice(0, 30))}`);
  report(tag, 'chart description lists the values', c.desc.includes('Residential 87.3%'));
  report(tag, 'chart figure: the table beneath holds the same numbers', c.figBarRows === 4 && c.figBarTable.includes('5,200') && c.figBarTable.includes('2,750'));
  report(tag, 'line chart: one path per series, markers differ by shape and dash, end labels shown', c.fig3Paths === 3 && c.fig3Dash[0] === 'none' && c.fig3Dash[1] !== 'none' && c.fig3Dash[2] !== 'none' && c.fig3Dash[1] !== c.fig3Dash[2] && c.fig3Tag.join() === 'circle,rect,polygon' && c.fig3Marks[2] === 11 && c.fig3EndLabels.join() === '66.0%,54.0%,52.0%' && c.fig3Legend === 3, `${c.fig3EndLabels.join(' ')} marks ${c.fig3Marks.join('/')}`);
  report(tag, 'line chart: a null value leaves a gap and shows as an en dash in the table', c.fig3Cell === '\u2013' && c.fig3TableRows === 12);
  report(tag, 'single-series line chart labels short series point by point', c.lineVals.join() === '5.2 h,6.1 h,4.8 h,5.5 h' && c.linePaths === 1, c.lineVals.join(' '));

  // SQL box
  await page.focus('#sql-main');
  const lines0 = await page.evaluate(() => ({ gutter: document.querySelector('.sqlbox__gutter').textContent, label: document.querySelector('label[for="sql-main"]')?.textContent, ro: document.querySelector('#sql-main').readOnly }));
  report(tag, 'SQL box has a label and a line number per line', lines0.gutter.split('\n').map((s) => s.trim()).join() === '1,2,3,4' && lines0.label === 'SQL (DuckDB)' && !lines0.ro);
  await page.evaluate(() => { window.__sqlCalls.length = 0; document.querySelector('#sql-main').setSelectionRange(0, 0); });
  await page.keyboard.type('-- a\n');
  await page.keyboard.type('-- b');
  const early = await page.evaluate(() => window.__sqlCalls.length);
  await page.waitForTimeout(500);
  const late = await page.evaluate(() => ({ calls: window.__sqlCalls.slice(), gutter: document.querySelector('.sqlbox__gutter').textContent.split('\n').length }));
  report(tag, 'SQL box onChange is debounced: one call with the final text after 300 ms', early === 0 && late.calls.length === 1 && late.calls[0].startsWith('-- a\n-- bSELECT site_id'), `before ${early}, after ${late.calls.length}`);
  report(tag, 'line numbers follow edits', late.gutter === 5, `${late.gutter} lines`);
  const set = await page.evaluate(() => {
    const el = document.querySelector('.sqlbox');
    window.__sqlCalls.length = 0;
    el.setValue('SELECT 1');
    return { calls: window.__sqlCalls.slice(), value: el.getValue() };
  });
  report(tag, 'setValue notifies at once', set.calls.join() === 'SELECT 1' && set.value === 'SELECT 1');

  // copy button, states, badges, card
  const copyBtn = page.locator('button.btn--small').first();
  await copyBtn.click();
  await page.waitForTimeout(150);
  const clip = await page.evaluate(() => navigator.clipboard.readText());
  const copied = await copyBtn.textContent();
  report(tag, 'copy button puts the text on the clipboard and says Copied', clip === 'SELECT 42 AS answer' && copied === 'Copied', `${clip} / ${copied}`);
  await page.locator('button', { hasText: 'Try again' }).click();
  report(tag, 'error state Try again calls the retry handler', (await page.evaluate(() => window.__retryCount)) === 1);
  await page.locator('#announce-btn').click();
  await page.waitForTimeout(100);
  report(tag, 'announce writes to one polite live region', (await page.evaluate(() => document.querySelectorAll('#live-region[aria-live="polite"]').length)) === 1 && (await page.locator('#live-region').textContent()) === 'Announced');
  const misc = await page.evaluate(() => {
    const b = document.querySelector('.recorded-badge');
    const card = document.querySelector('.defcard');
    return { badge: b.textContent, live: document.querySelector('.live-check').textContent, card: card.textContent, loading: document.querySelector('.loading').getAttribute('role'), err: document.querySelector('.state--error').getAttribute('role') };
  });
  report(tag, 'recorded badge shows the label and provenance', misc.badge.includes('Recorded model decisions, live tools') && misc.badge.includes('claude-code') && misc.badge.includes('claude-opus-5-6') && misc.badge.includes('2026-12-20') && misc.badge.includes('2 made, 1 discarded'));
  report(tag, 'live check mark, loading and error roles', misc.live === 'live check' && misc.loading === 'status' && misc.err === 'alert');
  report(tag, 'definition card shows owner, grain, expression, filter reason, caveat, version and 12-char hash', ['Customer operations', 'one row per parcel', "status = 'collected'", 'Test sites are not real customers.', 'Parcels still in a locker', '0123456789ab'].every((s) => misc.card.includes(s)) && !misc.card.includes('0123456789abc'));

  const css = await page.evaluate(async () => {
    const { loadCss } = await import('/js/lib/dom.js');
    const before = document.querySelectorAll('link[rel="stylesheet"]').length;
    const a = loadCss('/css/tokens.css');
    const b = loadCss('/css/tokens.css');
    const c = loadCss('/css/app.css');
    await Promise.all([a, b, c]);
    return { same: a === b, added: document.querySelectorAll('link[rel="stylesheet"]').length - before };
  });
  report(tag, 'loadCss is idempotent (same promise, no second link)', css.same && css.added === 0);

  // keyboard, contrast, focus
  const fresh = await ctx.newPage();
  await fresh.goto(`${base}/tests/browser/harness.html`);
  await fresh.waitForFunction(() => window.__ready === true);
  await tabThrough(fresh, tag);
  await domContrast(fresh, tag);
  await fresh.close();

  if (vp.width >= 1000) {
    await page.setViewportSize({ width: 700, height: 800 });
    await page.waitForTimeout(300);
    const vb = await page.evaluate(() => Number(document.querySelector('#bar-holder svg.chart__svg').getAttribute('viewBox').split(' ')[2]));
    report(tag, 'chart redraws when its container narrows', vb < 700 && vb <= (await page.evaluate(() => document.querySelector('#bar-holder').clientWidth)) + 1, `viewBox ${vb}`);
    await page.setViewportSize(vp);
  }

  await page.locator('#verdicts').screenshot({ path: path.join(shotDir, `verdicts-${vp.width}.png`) });
  await page.locator('#charts').screenshot({ path: path.join(shotDir, `charts-${vp.width}.png`) });
  await page.screenshot({ path: path.join(shotDir, `harness-${vp.width}.png`), fullPage: true });
  report(tag, 'no console errors or failed requests', sink.errors.length === 0, sink.errors.slice(0, 3).join(' | '));
  const external = sink.requests.filter((u) => !u.startsWith(base) && !u.startsWith('data:') && !u.startsWith('blob:'));
  report(tag, 'no network request leaves localhost', sink.requests.length > 5 && external.length === 0, `${sink.requests.length} requests${external.length ? `, external: ${external[0]}` : ''}`);
  await ctx.close();
}

async function reducedMotion(browser, base, vp) {
  const ctx = await browser.newContext({ viewport: vp, reducedMotion: 'reduce' });
  const page = await ctx.newPage();
  await page.goto(`${base}/tests/browser/harness.html`);
  await page.waitForFunction(() => window.__ready === true);
  const m = await page.evaluate(async () => {
    await Promise.all(document.getAnimations().map((a) => a.finished.catch(() => null)));
    const cs = getComputedStyle(document.querySelector('.verdict-door[data-state="accepted"] .door-leaf'));
    return { name: cs.animationName, dur: cs.animationDuration, transform: cs.transform, trans: cs.transitionDuration };
  });
  const scaleX = Number((/matrix\(([^,]+),/.exec(m.transform) ?? [])[1]);
  report(`${vp.width}x${vp.height} reduced-motion`, 'door animation is off and the door is still drawn open', m.name === 'none' && scaleX < 0.4 && scaleX > 0.2 && (m.trans === '0s'), `${m.name} ${m.dur} scaleX ${scaleX}`);
  await ctx.close();
}

// Fake screens so the router is tested on its own, whatever the real screens do.
const SCREEN_RE = /\/js\/screens\/\w+\.js(\?.*)?$/;
const FAKE = {
  home: `import { h } from '/js/lib/dom.js'; export const title = 'Home'; export async function render(root) { root.append(h('h1', {}, 'Fake home')); }`,
  query: `import { h } from '/js/lib/dom.js'; export async function render(root, ctx) { root.append(h('h1', {}, 'Fake query'), h('p', { id: 'params' }, JSON.stringify(ctx.params))); }`,
  runs: `import { h } from '/js/lib/dom.js'; export async function render(root, ctx) { root.append(h('h1', {}, 'Fake runs'), h('p', { id: 'params' }, JSON.stringify(ctx.params))); ctx.setTitle('Run ' + (ctx.params[0] ?? 'list')); }`,
  evals: `import { h } from '/js/lib/dom.js'; export async function render(root) { root.append(h('p', { id: 'noheading' }, 'Evals without a heading')); }`,
};
const SLOW = `import { h } from '/js/lib/dom.js'; export async function render(root, ctx) { window.__slowSignal = ctx.signal; root.append(h('h1', {}, 'Slow runs')); await new Promise((r) => { window.__releaseSlow = r; }); root.append(h('p', { id: 'late' }, 'LATE CONTENT')); }`;

async function fulfillScreens(page, overrides = {}) {
  await page.route(SCREEN_RE, (route) => {
    const name = /screens\/(\w+)\.js/.exec(route.request().url())[1];
    const body = overrides[name] ?? FAKE[name];
    route.fulfill({ status: 200, contentType: 'text/javascript', body });
  });
}

async function shellChecks(browser, base, vp) {
  const tag = `${vp.width}x${vp.height} shell`;
  const ctx = await browser.newContext({ viewport: vp });
  const page = await ctx.newPage();
  const sink = { errors: [], requests: [] };
  await collectConsole(page, sink);
  await fulfillScreens(page);
  await page.goto(`${base}/`);
  await page.waitForSelector('#app h1');

  const first = await page.evaluate(() => ({
    title: document.title, active: document.activeElement?.tagName, mark: !!document.querySelector('.brand__mark svg'),
    note: document.querySelector('.topbar-note')?.textContent, footer: document.querySelector('footer')?.textContent,
    current: Array.from(document.querySelectorAll('nav [aria-current]')).map((a) => a.textContent),
    busy: document.getElementById('app').hasAttribute('aria-busy'), lang: document.documentElement.lang,
    meta: ['description', 'theme-color'].map((n) => document.querySelector(`meta[name="${n}"]`)?.content?.length > 0),
    og: ['og:title', 'og:description'].map((n) => document.querySelector(`meta[property="${n}"]`)?.content?.length > 0),
    icon: document.querySelector('link[rel="icon"]')?.getAttribute('href'),
    brand: document.querySelector('.brand__name').textContent,
    navLinks: Array.from(document.querySelectorAll('nav a')).map((a) => a.textContent),
  }));
  report(tag, 'first load: title, door-bank mark, label, footer text, nav current, not busy', first.title.startsWith('plainquery') && first.mark && first.note === 'synthetic data: Larkbox, a fictional parcel-locker operator' && first.footer === 'Portfolio project by Hasnat Ahmed · synthetic data · source on GitHub' && first.current.join() === 'Home' && !first.busy && first.brand === 'plainquery' && first.navLinks.join() === 'Home,Query,Runs,Evals', first.title);
  report(tag, 'first load does not steal focus', first.active === 'BODY');
  report(tag, 'meta: description, theme colour, OG title and description, favicon, lang', first.meta.every(Boolean) && first.og.every(Boolean) && first.icon === '/favicon.svg' && first.lang === 'en');
  const iconStatus = await page.evaluate(async () => (await fetch('/favicon.svg')).status);
  report(tag, 'favicon.svg is served', iconStatus === 200);
  await noOverflow(page, tag, 'home');

  // skip link: first Tab stop, moves focus to main
  await page.keyboard.press('Tab');
  const skip = await page.evaluate(() => ({ text: document.activeElement.textContent, top: document.activeElement.getBoundingClientRect().top }));
  await page.keyboard.press('Enter');
  const afterSkip = await page.evaluate(() => ({ id: document.activeElement.id, hash: location.hash }));
  report(tag, 'skip link is the first Tab stop, visible on focus, and focuses <main> without changing the route', skip.text === 'Skip to main content' && skip.top >= 0 && afterSkip.id === 'app' && afterSkip.hash === '');

  // navigation by click
  await page.click('nav a[data-nav="query"]');
  await page.waitForSelector('h1:text("Fake query")');
  const q = await page.evaluate(() => ({ title: document.title, focus: document.activeElement.textContent, current: document.querySelector('nav [aria-current]').textContent, count: document.querySelectorAll('nav [aria-current]').length, busy: document.getElementById('app').hasAttribute('aria-busy') }));
  report(tag, 'route change: title updated, focus on the h1, one aria-current, not busy', q.title === 'Query · plainquery' && q.focus === 'Fake query' && q.current === 'Query' && q.count === 1 && !q.busy, `${q.title} / ${q.focus}`);
  await page.evaluate(() => { location.hash = '#/runs/r-42'; });
  await page.waitForSelector('h1:text("Fake runs")');
  const r = await page.evaluate(() => ({ title: document.title, params: document.getElementById('params').textContent, current: document.querySelector('nav [aria-current]').textContent }));
  report(tag, '#/runs/<id> passes params, keeps Runs current, screen can set the title', r.params === '["r-42"]' && r.current === 'Runs' && r.title === 'Run r-42 · plainquery', `${r.title} ${r.params}`);
  await page.evaluate(() => { location.hash = '#/evals'; });
  await page.waitForSelector('#noheading');
  const e = await page.evaluate(() => ({ focus: document.activeElement.id, title: document.title }));
  report(tag, 'a screen without an h1 gets focus on <main>', e.focus === 'app' && e.title === 'Evals · plainquery');
  await page.evaluate(() => { location.hash = '#/nowhere'; });
  await page.waitForSelector('h1:text("Page not found")');
  const nf = await page.evaluate(() => ({ cur: document.querySelectorAll('nav [aria-current]').length, title: document.title }));
  report(tag, 'unknown route shows Page not found, no nav item current', nf.cur === 0 && nf.title === 'Not found · plainquery');
  await page.evaluate(() => { location.hash = ''; });
  await page.waitForSelector('h1:text("Fake home")');
  report(tag, 'empty hash shows Home', true);
  await noOverflow(page, tag, 'after navigation');
  report(tag, 'shell: no console errors', sink.errors.length === 0, sink.errors.slice(0, 3).join(' | '));
  const external = sink.requests.filter((u) => !u.startsWith(base) && !u.startsWith('data:') && !u.startsWith('blob:'));
  report(tag, 'shell: no network request leaves localhost', external.length === 0 && sink.requests.length > 3);

  await ctx.close();

  // a slow screen cannot write into the next screen, and its signal is aborted
  // (fresh page: the slow module must be the first runs.js the browser loads)
  const ctx4 = await browser.newContext({ viewport: vp });
  const page4 = await ctx4.newPage();
  await fulfillScreens(page4, { runs: SLOW });
  await page4.goto(`${base}/#/home`);
  await page4.waitForSelector('h1:text("Fake home")');
  await page4.evaluate(() => { location.hash = '#/runs'; });
  await page4.waitForFunction(() => window.__releaseSlow && document.getElementById('app').getAttribute('aria-busy') === 'true');
  const slowSeen = await page4.evaluate(() => document.querySelector('#app h1')?.textContent);
  await page4.evaluate(() => { location.hash = '#/query'; });
  await page4.waitForSelector('h1:text("Fake query")');
  const stale = await page4.evaluate(async () => {
    const aborted = window.__slowSignal.aborted;
    window.__releaseSlow();
    await new Promise((r) => setTimeout(r, 100));
    return { aborted, late: !!document.getElementById('late'), h1: document.querySelector('#app h1').textContent, busy: document.getElementById('app').hasAttribute('aria-busy') };
  });
  report(tag, 'a screen is in the page while it renders; a slow one is aborted and cannot write into the next screen', slowSeen === 'Slow runs' && stale.aborted && !stale.late && stale.h1 === 'Fake query' && !stale.busy);
  await ctx4.close();

  // error boundary with retry
  const ctx2 = await browser.newContext({ viewport: vp });
  const page2 = await ctx2.newPage();
  let fail = true;
  await page2.route(SCREEN_RE, (route) => {
    const name = /screens\/(\w+)\.js/.exec(route.request().url())[1];
    if (name === 'evals' && fail) return route.abort();
    return route.fulfill({ status: 200, contentType: 'text/javascript', body: FAKE[name] });
  });
  await page2.goto(`${base}/#/evals`);
  await page2.waitForSelector('[role="alert"]');
  const err = await page2.evaluate(() => ({ h1: document.querySelector('#app h1')?.textContent, retry: !!Array.from(document.querySelectorAll('#app button')).find((b) => b.textContent === 'Try again'), busy: document.getElementById('app').hasAttribute('aria-busy'), title: document.title }));
  report(tag, 'a screen that fails to load shows a retryable error state', err.retry && err.h1 === 'This screen could not be shown' && !err.busy && err.title === 'Error · plainquery');
  await page2.screenshot({ path: path.join(shotDir, `shell-error-${vp.width}.png`) });
  fail = false;
  await page2.click('button:text("Try again")');
  await page2.waitForSelector('#noheading');
  report(tag, 'Try again loads the screen', (await page2.locator('[role="alert"]').count()) === 0);
  await page2.screenshot({ path: path.join(shotDir, `shell-${vp.width}.png`) });
  await ctx2.close();

  // real screen modules keep the render(root, ctx) contract
  const ctx3 = await browser.newContext({ viewport: vp });
  const page3 = await ctx3.newPage();
  await page3.goto(`${base}/tests/browser/harness.html`);
  const contract = await page3.evaluate(async () => {
    const out = {};
    for (const n of ['home', 'query', 'runs', 'evals']) out[n] = typeof (await import(`/js/screens/${n}.js`)).render;
    return out;
  });
  report(tag, 'every screen module exports render()', Object.values(contract).every((t) => t === 'function'), JSON.stringify(contract));
  await ctx3.close();
}

async function main() {
  const server = await startServer();
  const base = `http://127.0.0.1:${server.address().port}`;
  let browser;
  try {
    tokenContrast();
    browser = await chromium.launch({ channel: 'chrome', headless: true });
    for (const vp of [{ width: 360, height: 740 }, { width: 1280, height: 800 }]) {
      await harnessChecks(browser, base, vp);
      await shellChecks(browser, base, vp);
      await reducedMotion(browser, base, vp);
    }
  } catch (err) {
    failures += 1;
    console.log(`FAIL harness crashed: ${err.stack}`);
  } finally {
    if (browser) await browser.close();
    server.closeAllConnections?.();
    await new Promise((resolve) => server.close(resolve));
  }
  console.log(failures === 0 ? 'ALL CHECKS PASSED' : `${failures} CHECK(S) FAILED`);
  process.exit(failures === 0 ? 0 : 1);
}

main();
