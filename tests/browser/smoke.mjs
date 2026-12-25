// Browser smoke test for the hosted UI (acceptance criterion AC20).
//
//   PLAYWRIGHT_CORE=<folder of the playwright-core package> node tests/browser/smoke.mjs
//
// Optional environment:
//   PLAINQUERY_PYTHON  Python to start the server with (default: the repo's .venv, then `python`)
//   SHOT_DIR           save a full-page screenshot of every screen at both sizes there
//   DOCS_SHOT          write the Home screenshot used by the README to this path (1280x800 only)
//
// Starts `plainquery serve` on a free port as a child process, drives headless Chrome (channel
// 'chrome') at 360x740 and 1280x800, prints one PASS or FAIL line per check, and stops the server
// and the browser in a finally block. Exit codes: 0 all passed, 1 a check failed, 2 Chrome, the
// playwright-core module or the server could not be started (so CI can skip the test).
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, '..', '..');
const SHOT_DIR = process.env.SHOT_DIR || '';
const DOCS_SHOT = process.env.DOCS_SHOT || '';
const WAIT = 30000;

let failures = 0;
function check(tag, name, ok, detail = '') {
  if (!ok) failures += 1;
  console.log(`${ok ? 'PASS' : 'FAIL'} [${tag}] ${name}${detail ? ` (${detail})` : ''}`);
}

function cannotRun(message) {
  console.error(`CANNOT RUN: ${message}`);
  process.exit(2);
}

// ---- playwright-core and Chrome ----
const coreDir = process.env.PLAYWRIGHT_CORE;
if (!coreDir) cannotRun('set PLAYWRIGHT_CORE to the folder of the playwright-core package.');
let chromium;
try {
  ({ chromium } = createRequire(path.join(coreDir, 'package.json'))(coreDir));
} catch (err) {
  cannotRun(`playwright-core could not be loaded from PLAYWRIGHT_CORE (${err.message.split('\n')[0]}).`);
}

// ---- the server ----
let server = null;
let serverPort = 0;

function freePort() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once('error', reject);
    probe.listen(0, '127.0.0.1', () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

function pythonCommand() {
  if (process.env.PLAINQUERY_PYTHON) return process.env.PLAINQUERY_PYTHON;
  for (const rel of [['.venv', 'Scripts', 'python.exe'], ['.venv', 'bin', 'python']]) {
    const candidate = path.join(repo, ...rel);
    if (fs.existsSync(candidate)) return candidate;
  }
  return 'python';
}

function stopServer() {
  if (!server || server.exitCode !== null || server.pid === undefined) return;
  const pid = server.pid;
  if (process.platform === 'win32') {
    // the venv launcher starts the real interpreter as a child: stop the whole tree by pid
    spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { stdio: 'ignore' });
  } else {
    try {
      process.kill(-pid, 'SIGTERM');
    } catch {
      /* already gone */
    }
  }
}
process.on('exit', stopServer);

async function startServer() {
  serverPort = await freePort();
  server = spawn(pythonCommand(), ['-m', 'plainquery.cli', 'serve', '--host', '127.0.0.1', '--port', String(serverPort)], {
    cwd: repo,
    stdio: 'ignore',
    windowsHide: true,
    detached: process.platform !== 'win32',
  });
  let spawnError = null;
  server.once('error', (err) => {
    spawnError = err;
  });
  const url = `http://127.0.0.1:${serverPort}/api/health`;
  const deadline = Date.now() + 60000;
  while (Date.now() < deadline) {
    if (spawnError) throw new Error(`the server did not start (${spawnError.message})`);
    if (server.exitCode !== null) throw new Error(`the server exited with code ${server.exitCode}`);
    try {
      const res = await fetch(url, { signal: AbortSignal.timeout(3000) });
      if (res.ok) return `http://127.0.0.1:${serverPort}`;
    } catch {
      /* not up yet */
    }
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  throw new Error('the server did not answer /api/health within 60 s');
}

function portIsClosed(port) {
  return new Promise((resolve) => {
    const socket = net.connect({ port, host: '127.0.0.1' });
    socket.once('connect', () => {
      socket.destroy();
      resolve(false);
    });
    socket.once('error', () => resolve(true));
  });
}

// ---- colour maths (WCAG 2.x), for the rendered-text contrast check ----
function parseColor(text) {
  const m = /rgba?\(([^)]+)\)/.exec(text);
  if (!m) throw new Error(`cannot parse colour ${text}`);
  const [r, g, b, a = 1] = m[1].split(/[\s,/]+/).filter(Boolean).map(Number);
  return { r, g, b, a };
}
function luminance({ r, g, b }) {
  const f = (v) => ((v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}
function ratio(a, b) {
  const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}
function over(top, under) {
  const a = top.a;
  return { r: top.r * a + under.r * (1 - a), g: top.g * a + under.g * (1 - a), b: top.b * a + under.b * (1 - a), a: 1 };
}

// ---- page helpers ----
function watch(page, base) {
  const sink = { errors: [], external: [], aborted: 0 };
  page.on('console', (msg) => {
    if (msg.type() === 'error') sink.errors.push(`console: ${msg.text()}`);
  });
  page.on('pageerror', (err) => sink.errors.push(`pageerror: ${err.message}`));
  page.on('requestfailed', (req) => {
    // the app cancels its own request when the visitor leaves a screen: that is not a failure
    if (req.failure()?.errorText === 'net::ERR_ABORTED') sink.aborted += 1;
    else sink.errors.push(`requestfailed: ${req.url()} ${req.failure()?.errorText}`);
  });
  page.on('response', (res) => {
    if (res.status() >= 400) sink.errors.push(`http ${res.status()}: ${res.url()}`);
  });
  page.on('request', (req) => {
    const url = req.url();
    if (/^https?:|^wss?:/.test(url) && !url.startsWith(base)) sink.external.push(url);
  });
  return sink;
}

function drain(sink) {
  const out = sink.errors.slice();
  sink.errors.length = 0;
  return out;
}

function clean(tag, where, sink) {
  const errors = drain(sink);
  check(tag, `${where}: no console errors or failed requests`, errors.length === 0, errors.slice(0, 3).join(' | '));
}

async function step(tag, name, fn) {
  try {
    await fn();
  } catch (err) {
    check(tag, name, false, `threw: ${String(err.message).split('\n')[0]}`);
  }
}

async function noOverflow(page, tag, where) {
  const m = await page.evaluate(() => {
    const iw = document.documentElement.clientWidth;
    const offenders = [];
    for (const el of document.querySelectorAll('body *')) {
      const box = el.getBoundingClientRect();
      if (box.width <= 0 || box.right <= iw + 0.5) continue;
      let clipped = false;
      for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        const o = getComputedStyle(p).overflowX;
        if (o === 'auto' || o === 'scroll' || o === 'hidden') {
          clipped = true;
          break;
        }
      }
      if (!clipped) offenders.push(`${el.tagName.toLowerCase()}.${String(el.className?.baseVal ?? el.className).slice(0, 30)} right=${Math.round(box.right)}`);
    }
    return { sw: document.documentElement.scrollWidth, cw: iw, offenders: offenders.slice(0, 4) };
  });
  check(tag, `no horizontal scroll ${where}`, m.sw <= m.cw, `scrollWidth ${m.sw}, clientWidth ${m.cw}${m.sw > m.cw ? `; offenders: ${m.offenders.join('; ')}` : ''}`);
}

async function textContrast(page, tag, where) {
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
      if (rect.width <= 1 && rect.height <= 1) continue;
      const cs = getComputedStyle(el);
      const fg = el instanceof SVGElement ? cs.fill : cs.color;
      const chain = [];
      for (let n = el; n && n.nodeType === 1; n = n.parentElement) chain.push(getComputedStyle(n).backgroundColor);
      out.push({ text: node.nodeValue.trim().slice(0, 40), fg, chain });
    }
    return out;
  });
  const bad = [];
  let lowest = { r: 99, text: '' };
  for (const it of items) {
    let bg = { r: 255, g: 255, b: 255, a: 1 };
    for (const c of it.chain.slice().reverse()) {
      const p = parseColor(c);
      if (p.a > 0) bg = over(p, bg);
    }
    const r = ratio(over(parseColor(it.fg), bg), bg);
    if (r < lowest.r) lowest = { r, text: it.text };
    if (r < 4.5) bad.push(`"${it.text}" ${r.toFixed(2)}`);
  }
  check(tag, `text contrast >= 4.5:1 ${where}`, items.length > 10 && bad.length === 0, bad.length ? bad.slice(0, 4).join('; ') : `${items.length} elements, lowest ${lowest.r.toFixed(2)}`);
}

async function shot(page, name) {
  if (!SHOT_DIR) return;
  await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`), fullPage: true });
  if (process.env.SHOT_SLICES) {
    // viewport-sized slices of the page, easier to read than one very tall image
    const { width, height } = page.viewportSize();
    const total = await page.evaluate(() => document.documentElement.scrollHeight);
    for (let i = 0, y = 0; i < Number(process.env.SHOT_SLICES) && y < total; i += 1, y += height) {
      await page.screenshot({ path: path.join(SHOT_DIR, `${name}-s${i}.png`), fullPage: true, clip: { x: 0, y, width, height: Math.min(height, total - y) } });
    }
  }
}

async function reasonCodes(page) {
  return page.$$eval('.home-panel .reason__code', (els) => els.map((e) => e.textContent));
}

async function typeSql(page, text) {
  await page.fill('#guard-sql', text);
}

async function focusRing(page) {
  return page.evaluate(() => {
    const cs = getComputedStyle(document.activeElement);
    return { outlineStyle: cs.outlineStyle, outlineWidth: cs.outlineWidth, boxShadow: cs.boxShadow };
  });
}
const ringVisible = (r) => (r.outlineStyle !== 'none' && parseFloat(r.outlineWidth) >= 2) || (r.boxShadow && r.boxShadow !== 'none');

// ---- the checks ----
async function screenChecks(browser, base, vp, tag) {
  const context = await browser.newContext({ viewport: vp, reducedMotion: 'no-preference' });
  const page = await context.newPage();
  const sink = watch(page, base);
  const size = `${vp.width}`;

  // Home
  await step(tag, 'Home loads with the recorded answer', async () => {
    await page.goto(`${base}/#/home`);
    await page.waitForSelector('.home-run[data-run="r1"]', { timeout: WAIT });
    await page.waitForSelector('[data-testid="answer-chart"] svg', { timeout: WAIT });
    await page.waitForSelector('.home-panel .verdict:not([aria-busy])', { timeout: WAIT });
    check(tag, 'Home shows the recorded run with a chart', (await page.$$('[data-testid="answer-chart"] rect.bar')).length > 0);
    const sql = await page.$eval('#home-sql-r1', (e) => e.value);
    check(tag, 'Home shows the SQL of the recorded run', /SELECT/i.test(sql), sql.slice(0, 40).replace(/\s+/g, ' '));
    const intro = await page.textContent('.home-intro');
    check(tag, 'Home says in its first lines what the tool does and for whom', /managers and analysts/.test(intro) && /governed metric/.test(intro) && (await page.isVisible('.home-intro')));
    check(tag, 'Home labels the run as recorded model decisions with live tools', (await page.textContent('.recorded-badge')).includes('Recorded model decisions, live tools'));
    check(tag, 'Home: 6 claim chips bound to result cells', (await page.$$('.home-chip')).length === 6);
    await noOverflow(page, tag, 'on Home');
    await textContrast(page, tag, 'on Home');
    clean(tag, 'Home', sink);
    await shot(page, `home-${size}`);
    if (DOCS_SHOT && vp.width === 1280) {
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.waitForTimeout(400);
      await page.screenshot({ path: DOCS_SHOT });
      console.log('INFO wrote the Home screenshot for the README');
    }
  });

  await step(tag, 'guard shows the rejection for each hostile statement', async () => {
    // the first view already holds SELECT * FROM parcels
    await page.waitForSelector('.home-panel .verdict[data-state="rejected"]', { timeout: WAIT });
    check(tag, 'guard: SELECT * FROM parcels shows restricted_column', (await reasonCodes(page)).join() === 'restricted_column', (await reasonCodes(page)).join());
    check(tag, 'guard: Run is disabled for a rejected statement', await page.isDisabled('#guard-run'));
    await typeSql(page, 'SELECT p FROM parcels p');
    await page.waitForFunction(() => document.querySelector('.home-panel .reason__code')?.textContent === 'table_as_value', null, { timeout: WAIT });
    check(tag, 'guard: SELECT p FROM parcels p shows table_as_value', (await reasonCodes(page)).join() === 'table_as_value', (await reasonCodes(page)).join());
    await typeSql(page, 'SELECT 1; DROP TABLE parcels');
    await page.waitForFunction(() => document.querySelector('.home-panel .reason__code')?.textContent === 'multiple_statements', null, { timeout: WAIT });
    check(tag, 'guard: stacked statements show multiple_statements', (await reasonCodes(page)).join() === 'multiple_statements', (await reasonCodes(page)).join());
    check(tag, 'guard: Run stays disabled', await page.isDisabled('#guard-run'));
  });

  await step(tag, 'keyboard-only path: reach Run, see the ring, run with Enter and Space', async () => {
    // Tab from the top of the page reaches the SQL box
    await page.evaluate(() => {
      document.activeElement?.blur?.();
      window.scrollTo(0, 0);
    });
    let stops = -1;
    await page.focus('a.skip-link').catch(() => {});
    for (let i = 0; i < 120; i += 1) {
      await page.keyboard.press('Tab');
      if ((await page.evaluate(() => document.activeElement?.id)) === 'guard-sql') {
        stops = i + 1;
        break;
      }
    }
    check(tag, 'keyboard: Tab from the top reaches the SQL box', stops > 0, `${stops} tabs`);
    await page.keyboard.press('Control+A');
    await page.keyboard.type('SELECT carrier_name FROM carriers', { delay: 10 });
    check(tag, 'keyboard: Run is off while the verdict is pending', await page.isDisabled('#guard-run'));
    await page.waitForSelector('.home-panel .verdict[data-state="accepted"]:not([aria-busy])', { timeout: WAIT });
    check(tag, 'guard: an accepted statement shows a door number', /^[A-H]-\d\d$/.test(await page.textContent('.home-panel .door-number')));
    await page.keyboard.press('Tab');
    const id = await page.evaluate(() => document.activeElement?.id);
    check(tag, 'keyboard: Tab from the SQL box reaches the guard Run button', id === 'guard-run', id);
    const ring = await focusRing(page);
    check(tag, 'keyboard: the focused Run button has a visible focus ring', ringVisible(ring), `${ring.outlineStyle} ${ring.outlineWidth} / ${ring.boxShadow}`);
    await page.keyboard.press('Enter');
    await page.waitForSelector('.home-guard-result .q-result', { timeout: WAIT });
    check(tag, 'keyboard: Enter runs the accepted statement and shows rows', (await page.$$('.home-guard-result tbody tr')).length > 0);
    await page.evaluate(() => document.querySelector('.home-guard-result')?.replaceChildren());
    await page.focus('#guard-run');
    await page.keyboard.press('Space');
    await page.waitForSelector('.home-guard-result .q-result', { timeout: WAIT });
    check(tag, 'keyboard: Space runs it again', (await page.$$('.home-guard-result tbody tr')).length > 0);
    await noOverflow(page, tag, 'after a guard run');
    clean(tag, 'guard run', sink);
  });

  await step(tag, 'clicking an option of the clarifying run shows a live result', async () => {
    await page.click('.home-try-chip[data-run="r2"]');
    await page.waitForSelector('.home-run[data-run="r2"] .home-option', { timeout: WAIT });
    await page.click('.home-option[data-metric="lockers_in_service"]');
    await page.waitForSelector('[data-testid="option-result"] [data-testid="single-number"]', { timeout: WAIT });
    const live = await page.textContent('[data-testid="option-result"]');
    check(tag, 'R2: the live result is labelled as no model', live.includes('no model: governed query for the option you chose'));
    check(tag, 'R2: the live result shows a number, its SQL and an accepted verdict', /^\d[\d,]*$/.test(await page.textContent('[data-testid="single-number"]')) && /SELECT/i.test(await page.$eval('[data-testid="option-result"] textarea', (e) => e.value)) && (await page.$$('[data-testid="option-result"] .verdict[data-state="accepted"]')).length === 1);
    await noOverflow(page, tag, 'with the option result open');
    clean(tag, 'R2', sink);
  });

  // Query
  await step(tag, 'Query shows a governed result with chart and SQL', async () => {
    await page.goto(`${base}/#/query`);
    await page.waitForSelector('.q-result[data-rows="8"]', { timeout: WAIT });
    await page.waitForSelector('[data-testid="result-chart"] svg', { timeout: WAIT });
    await page.waitForSelector('.verdict[data-state="accepted"]:not([aria-busy])', { timeout: WAIT });
    check(tag, 'Query: governed result has a chart', (await page.$$('[data-testid="result-chart"] rect.bar')).length === 8);
    const sql = await page.$eval('#q-compiled', (e) => e.value);
    check(tag, 'Query: compiled SQL is shown', /SELECT/i.test(sql), sql.slice(0, 40).replace(/\s+/g, ' '));
    check(tag, 'Query: definition card is shown', (await page.textContent('.defcard')).includes('Pickup rate'));
    await noOverflow(page, tag, 'on Query');
    await textContrast(page, tag, 'on Query');
    clean(tag, 'Query', sink);
    await shot(page, `query-${size}`);
    if (vp.width < 960) {
      await page.click('.q-builder > summary');
      await noOverflow(page, tag, 'on Query with the builder open');
      await shot(page, `query-${size}-builder`);
    }
  });

  // Runs
  await step(tag, 'Runs list and one run open', async () => {
    await page.goto(`${base}/#/runs`);
    await page.waitForSelector('.run-item', { timeout: WAIT });
    check(tag, 'Runs: the three recorded runs are listed', (await page.$$('.run-item')).length === 3);
    await noOverflow(page, tag, 'on the Runs list');
    await textContrast(page, tag, 'on the Runs list');
    clean(tag, 'Runs list', sink);
    await shot(page, `runs-${size}`);
    await page.click('.run-item a');
    await page.waitForSelector('.timeline .step', { timeout: WAIT });
    await page.waitForSelector('.outcome', { timeout: WAIT });
    await page.waitForSelector('.result-block', { timeout: WAIT });
    check(tag, 'Run detail: steps and outcome are shown', (await page.$$('.timeline .step')).length >= 2);
    check(tag, 'Run detail: the live check ran against the tools', (await page.$$('.live-check')).length > 0, `${(await page.$$('.live-check')).length} marks`);
    await page.evaluate(() => document.querySelectorAll('details').forEach((d) => (d.open = true)));
    await noOverflow(page, tag, 'on a run, details open');
    await textContrast(page, tag, 'on a run');
    clean(tag, 'Run detail', sink);
    await shot(page, `run-${size}`);
  });

  // Evals
  await step(tag, 'Evals shows the model results with the sample size and scoring rule', async () => {
    await page.goto(`${base}/#/evals`);
    await page.waitForSelector('.ev-arm', { timeout: WAIT });
    await page.waitForFunction(() => !document.querySelector('main[aria-busy="true"]'), null, { timeout: WAIT });
    const body = await page.textContent('main');
    check(tag, 'Evals: both arms report their score', (await page.$$('.ev-arm[data-state="pass"], .ev-arm[data-state="fail"]')).length >= 2);
    const score = await page.textContent('[data-score="summary"]');
    check(tag, 'Evals: the score of each arm is stated as passed of cases run', /Arm A passed 12 of 14/.test(score) && /arm B passed 4 of 14/.test(score), score.slice(0, 60));
    check(tag, 'Evals: the sample size is stated next to the score', /14 of the 27 gold cases/.test(score) && /one run per case/.test(score));
    check(tag, 'Evals: the strict scoring rule is stated next to the score', /Scoring is strict/.test(score) && /same columns by position/.test(score));
    check(tag, 'Evals: says the cut arm was not run', /Arm C was not run/.test(score));
    check(tag, 'Evals: says replays are not scores', /Replays are not scores/.test(body) && /Replays of recorded runs are not scores/.test(body));
    await noOverflow(page, tag, 'on Evals');
    await textContrast(page, tag, 'on Evals');
    clean(tag, 'Evals', sink);
    await shot(page, `evals-${size}`);
  });

  // Page metadata, favicon, no external requests
  await step(tag, 'head metadata and favicon', async () => {
    await page.goto(`${base}/#/home`);
    await page.waitForSelector('.home-run[data-run="r1"]', { timeout: WAIT });
    const meta = await page.evaluate(() => ({
      title: document.title,
      description: document.querySelector('meta[name="description"]')?.content ?? '',
      ogTitle: document.querySelector('meta[property="og:title"]')?.content ?? '',
      ogDescription: document.querySelector('meta[property="og:description"]')?.content ?? '',
      icon: document.querySelector('link[rel="icon"]')?.getAttribute('href') ?? '',
      lang: document.documentElement.lang,
    }));
    check(tag, 'head: title, description and OG title and description are set', meta.title.length > 10 && meta.description.length > 40 && meta.ogTitle.length > 10 && meta.ogDescription.length > 20, meta.title);
    check(tag, 'head: the page language is set', meta.lang === 'en');
    const res = await context.request.get(new URL(meta.icon, base).href);
    const body = await res.text();
    check(tag, 'head: the favicon loads as an SVG', res.ok() && /svg/.test(res.headers()['content-type'] ?? '') && body.includes('<svg'), `${res.status()} ${res.headers()['content-type']}`);
  });
  check(tag, 'no request went outside the local server', sink.external.length === 0, sink.external.slice(0, 3).join(' '));
  console.log(`INFO [${tag}] requests the app cancelled itself when leaving a screen: ${sink.aborted}`);
  await context.close();
}

async function reducedMotionChecks(browser, base, tag) {
  const leaf = async (reduced) => {
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, reducedMotion: reduced ? 'reduce' : 'no-preference' });
    const page = await context.newPage();
    try {
      await page.goto(`${base}/#/home`);
      await page.waitForSelector('.home-panel .verdict[data-state="rejected"]:not([aria-busy])', { timeout: WAIT });
      await page.click('.home-sample[data-expect="accepted"]');
      await page.waitForSelector('.home-panel .verdict[data-state="accepted"]:not([aria-busy])', { timeout: WAIT });
      return await page.$eval('.home-panel .door-leaf.is-open', (el) => ({ animation: getComputedStyle(el).animationName, transition: getComputedStyle(el).transitionProperty }));
    } finally {
      await context.close();
    }
  };
  await step(tag, 'reduced motion', async () => {
    const normal = await leaf(false);
    const reduced = await leaf(true);
    check(tag, 'door swings by default (so the next check can fail)', normal.animation !== 'none', normal.animation);
    check(tag, 'prefers-reduced-motion: reduce sets the door animation to none', reduced.animation === 'none', reduced.animation);
  });
}

// The Content-Security-Policy the hosted site is meant to send. The test serves every response with
// it and fails on any violation, so the policy and the pages cannot drift apart.
export const CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";

async function cspChecks(browser, base, tag) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, acceptDownloads: true });
  await context.route('**/*', async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, headers: { ...response.headers(), 'content-security-policy': CSP } });
  });
  const page = await context.newPage();
  const violations = [];
  page.on('console', (msg) => {
    if (/Content Security Policy|Refused to/i.test(msg.text())) violations.push(msg.text().slice(0, 160));
  });
  const sink = watch(page, base);
  await step(tag, 'every screen works under the Content-Security-Policy', async () => {
    await page.goto(`${base}/#/home`);
    await page.waitForSelector('[data-testid="answer-chart"] svg', { timeout: WAIT });
    await page.waitForSelector('.home-panel .verdict:not([aria-busy])', { timeout: WAIT });
    await page.click('.home-try-chip[data-run="r2"]');
    await page.click('.home-option[data-metric="lockers_in_service"]');
    await page.waitForSelector('[data-testid="option-result"] [data-testid="single-number"]', { timeout: WAIT });
    await page.goto(`${base}/#/query`);
    await page.waitForSelector('[data-testid="result-chart"] svg', { timeout: WAIT });
    await page.goto(`${base}/#/runs`);
    await page.click('.run-item a');
    await page.waitForSelector('.result-block', { timeout: WAIT });
    await page.goto(`${base}/#/evals`);
    await page.waitForSelector('.ev-arm', { timeout: WAIT });
    check(tag, 'the policy reached the page', (await page.evaluate(async () => (await fetch('/api/health')).headers.get('content-security-policy'))) === CSP);
    check(tag, 'no Content-Security-Policy violation on Home, Query, Runs and Evals', violations.length === 0, violations.slice(0, 2).join(' | '));
    const errors = drain(sink);
    check(tag, 'no console errors or failed requests under the policy', errors.length === 0, errors.slice(0, 2).join(' | '));
    // control: the listener really sees a violation, so the two checks above can fail
    await page.evaluate(() => document.head.insertAdjacentHTML('beforeend', '<style>body{color:red}</style>'));
    await page.waitForTimeout(300);
    check(tag, 'control: an inline style is reported as a violation', violations.length === 1, `${violations.length} reports`);
  });
  await context.close();
}

async function main() {
  if (SHOT_DIR) fs.mkdirSync(SHOT_DIR, { recursive: true });
  let browser = null;
  let base = '';
  try {
    try {
      base = await startServer();
    } catch (err) {
      console.error(`CANNOT RUN: ${err.message}`);
      return 2;
    }
    console.log(`INFO server pid ${server.pid} on port ${serverPort}`);
    try {
      browser = await chromium.launch({ channel: 'chrome', headless: true });
    } catch (err) {
      console.error(`CANNOT RUN: Chrome could not be started (${String(err.message).split('\n')[0]}).`);
      return 2;
    }
    for (const vp of [{ width: 360, height: 740 }, { width: 1280, height: 800 }]) {
      await screenChecks(browser, base, vp, `${vp.width}x${vp.height}`);
    }
    await reducedMotionChecks(browser, base, 'reduced-motion');
    await cspChecks(browser, base, 'csp');
    return failures ? 1 : 0;
  } catch (err) {
    failures += 1;
    console.log(`FAIL smoke test crashed: ${err.stack}`);
    return 1;
  } finally {
    if (browser) await browser.close().catch(() => {});
    stopServer();
    if (server) {
      await new Promise((resolve) => (server.exitCode !== null ? resolve() : server.once('exit', resolve)));
      const closed = await portIsClosed(serverPort);
      check('cleanup', 'the server this test started is stopped and its port is closed', closed, `port ${serverPort}`);
    }
  }
}

const code = await main();
console.log(failures ? `FAILURES: ${failures}` : 'ALL CHECKS PASSED');
process.exit(code === 2 ? 2 : failures ? 1 : 0);
