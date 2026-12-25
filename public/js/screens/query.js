/**
 * query.js: the Query screen, and helpers that the Home screen reuses.
 *
 * Left (>= 960 px) a builder: metric, group-by chips limited to what the metric allows, time range
 * and grain, filters. Right: the guard verdict for the compiled SQL, the compiled SQL with a copy
 * button, then the result (chart, table, CSV) and the metric definition card.
 *
 * Every change to the builder is compiled by POST /api/compile (debounced 300 ms), which updates
 * the SQL and the verdict. "Run query" executes it through POST /api/run. The first visit runs the
 * scenario query, catalog.examples[0]. Nothing shown here is computed in the browser except
 * layout, number formatting, the chart geometry and the CSV text of the rows the API returned.
 *
 * Exports for other screens: render, title, loadCatalog, errorView, tableColumns, chartSpecFor,
 * resultView, csvText, downloadCsv, queryLabel.
 */
import { announce, clear, h, loadCss, setBusy } from '../lib/dom.js';
import { barChart, lineChart } from '../lib/charts.js';
import { dataTable } from '../lib/datatable.js';
import { definitionCard } from '../lib/definition-card.js';
import { formatInt, formatMs, formatValue } from '../lib/format.js';
import { copyButton, debounce, sqlBox } from '../lib/sqlbox.js';
import { emptyState, errorState, loadingRows, timeoutNote, truncatedNote } from '../lib/states.js';
import { updateVerdict, verdictPending, verdictStrip } from '../lib/verdict.js';

export const title = 'Query';

const CSS = '/css/query.css';
const COMPILE_DELAY_MS = 300;
const MAX_FILTERS = 5;
const MAX_DIMENSIONS = 3;
const MAX_CHART_CATEGORIES = 24;
const GRAINS = ['none', 'day', 'month', 'quarter'];
const OPS = [
  ['=', 'is'],
  ['!=', 'is not'],
  ['in', 'is one of'],
];

// ---- shared helpers (also used by home.js) ---------------------------------------------------

let catalogPromise = null;

/**
 * GET /api/catalog once per page load (the server caches it as well). The request is shared by
 * every caller and is not tied to one screen's abort signal; a failure is not remembered.
 * @param {Function} api the ctx.api function
 * @returns {Promise<object>}
 */
export function loadCatalog(api) {
  if (!catalogPromise) {
    catalogPromise = api('/catalog').catch((err) => {
      catalogPromise = null;
      throw err;
    });
  }
  return catalogPromise;
}

function dimensionNote(given, allowed, fallback) {
  const list = Array.isArray(allowed) && allowed.length ? allowed.join(', ') : null;
  return h(
    'p',
    { class: 'note note--warn', role: 'alert', dataset: { kind: 'disallowed-dimension' } },
    list ? `${given ? `"${given}" is not a dimension of this metric. ` : ''}Allowed dimensions: ${list}.` : fallback || 'That dimension is not allowed for this metric.',
  );
}

/**
 * Turn a failed API call into something to show. Never invents a result.
 * @param {any} err ApiFailure (status, code, message, detail) or any Error
 * @param {{onRetry?: () => void, label?: string}} [opts]
 * @returns {HTMLElement}
 */
export function errorView(err, { onRetry, label = 'This could not be run' } = {}) {
  const code = err?.code ?? 'error';
  const detail = err?.detail ?? {};
  if (code === 'timeout') {
    const seconds = Number(/(\d+)\s*s\b/.exec(err.message ?? '')?.[1] ?? 6);
    return timeoutNote({ seconds });
  }
  if (code === 'guard_rejected' && Array.isArray(detail.reasons)) return verdictStrip({ ok: false, reasons: detail.reasons });
  if (code === 'dimension_not_allowed') return dimensionNote(detail.given, detail.allowed, err.message);
  if (code === 'busy') return errorState({ title: 'The server is busy', message: 'All query slots were taken for a while. Try again in a moment.', onRetry });
  if (code === 'network') return errorState({ title: 'The server could not be reached', message: 'Check the connection, then try again.', onRetry });
  if (code === 'body_too_large') return errorState({ title: 'That is too large to send', message: 'The request body is limited to 8 KB. Shorten the statement.' });
  const retryable = code === 'internal_error' || code === 'http_error' || code === 'database_unavailable';
  return errorState({ title: label, message: err?.message || 'Something went wrong.', onRetry: retryable ? onRetry : undefined });
}

/**
 * Table column specs for a RunResponse: labels and units come from column_specs.
 * @param {{columns: {name: string, type: string}[], column_specs?: {name: string, label: string, unit?: string|null}[]}} res
 */
export function tableColumns(res) {
  const specs = new Map((res.column_specs ?? []).map((c) => [c.name, c]));
  return res.columns.map((c) => ({ name: c.name, label: specs.get(c.name)?.label ?? c.name, unit: specs.get(c.name)?.unit ?? null, type: c.type }));
}

function periodLabel(value, grain) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value));
  if (!m) return String(value);
  if (grain === 'quarter') return `${m[1]} Q${Math.floor((Number(m[2]) - 1) / 3) + 1}`;
  if (grain === 'month') return `${m[1]}-${m[2]}`;
  return String(value);
}

/**
 * Decide the chart for a governed result, or say why there is none.
 * One metric column; time and dimension columns come from column_specs. One dimension (or none with a
 * period) is charted; up to three periods are grouped bars, more become lines; more than 24
 * categories, or two or more dimensions next to a period, are left to the table.
 * @param {object} res RunResponse
 * @param {string} [grain] the grain that was asked for, only used to label periods
 * @returns {{kind: 'bar'|'line', spec: object}|{single: {label: string, text: string}}|{none: string}}
 */
export function chartSpecFor(res, grain = 'none') {
  const specs = res.column_specs ?? [];
  const metric = specs.find((c) => c.role === 'metric');
  if (!res.rows.length) return { none: '' };
  if (!metric) return { none: 'This result has no metric column to chart.' };
  const idx = (name) => res.columns.findIndex((c) => c.name === name);
  const mi = idx(metric.name);
  const time = specs.find((c) => c.role === 'time');
  const dims = specs.filter((c) => c.role === 'dimension');
  const ti = time ? idx(time.name) : -1;
  const di = dims.map((d) => idx(d.name));
  const unit = metric.unit ?? null;
  const catLabel = (row) => di.map((i) => formatValue(row[i], null)).join(' / ');
  if (!time && !dims.length) return { single: { label: metric.label, text: formatValue(res.rows[0][mi], unit) } };
  const chartTitle = `${metric.label}${dims.length ? ` by ${dims.map((d) => d.label.toLowerCase()).join(' and ')}` : ''}${time ? `, by ${grain === 'none' ? 'period' : grain}` : ''}`;
  if (!time) {
    if (res.rows.length > MAX_CHART_CATEGORIES) return { none: `Too many rows to chart (${formatInt(res.rows.length)}). The table has them all.` };
    return { kind: 'bar', spec: { title: chartTitle, categories: res.rows.map(catLabel), series: [{ name: metric.label, values: res.rows.map((r) => r[mi]) }], unit } };
  }
  if (dims.length > 1) return { none: 'A chart needs at most one dimension next to a time period. The table has everything.' };
  const periods = [...new Set(res.rows.map((r) => r[ti]))];
  const plabels = periods.map((p) => periodLabel(p, grain));
  const cats = dims.length ? [...new Set(res.rows.map(catLabel))] : [''];
  const valueAt = (p, c) => res.rows.find((r) => r[ti] === p && (!dims.length || catLabel(r) === c))?.[mi] ?? null;
  if (!dims.length) return { kind: 'line', spec: { title: chartTitle, x: plabels, series: [{ name: metric.label, values: periods.map((p) => valueAt(p, '')) }], unit } };
  if (periods.length <= 3 && cats.length <= MAX_CHART_CATEGORIES) {
    return { kind: 'bar', spec: { title: chartTitle, categories: cats, series: periods.map((p, i) => ({ name: plabels[i], values: cats.map((c) => valueAt(p, c)) })), unit } };
  }
  if (cats.length <= 3) {
    return { kind: 'line', spec: { title: chartTitle, x: plabels, series: cats.map((c) => ({ name: c, values: periods.map((p) => valueAt(p, c)) })), unit } };
  }
  return { none: 'Too many periods and categories for one chart. The table has everything.' };
}

function csvCell(value) {
  if (value === null || value === undefined) return '';
  let text = typeof value === 'object' ? JSON.stringify(value) : String(value);
  if (typeof value === 'string' && /^[=+\-@\t\r]/.test(text)) text = `'${text}`; // stop spreadsheet formulas
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

/**
 * CSV text of exactly the columns and rows the API returned.
 * @param {{columns: {name: string}[], rows: any[][]}} res
 * @returns {string}
 */
export function csvText(res) {
  const lines = [res.columns.map((c) => csvCell(c.name)).join(',')];
  for (const row of res.rows) lines.push(row.map(csvCell).join(','));
  return `${lines.join('\r\n')}\r\n`;
}

/** Download the rows of a result as a CSV file, built in the browser from the response. */
export function downloadCsv(res, name = 'plainquery-result') {
  const url = URL.createObjectURL(new Blob([csvText(res)], { type: 'text/csv;charset=utf-8' }));
  const a = h('a', { href: url, download: `${name}.csv`, class: 'sr-only', tabindex: '-1' });
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/**
 * The shown result of one run: facts line, single number or chart, table, truncated note, executed
 * SQL, CSV button. Call block.destroy() when it is removed.
 * @param {object} res RunResponse
 * @param {{grain?: string, caption?: string, csvName?: string, showNotes?: boolean}} [opts] showNotes: list the compiler notes under the table (the Query screen shows them with the SQL instead)
 * @returns {HTMLElement}
 */
export function resultView(res, { grain = 'none', caption = 'Result', csvName = 'plainquery-result', showNotes = true } = {}) {
  const handles = [];
  const facts = h(
    'p',
    { class: 'q-facts' },
    h('span', { dataset: { testid: 'row-count' } }, `${formatInt(res.row_count)} ${res.row_count === 1 ? 'row' : 'rows'}`),
    h('span', {}, formatMs(res.elapsed_ms)),
    res.truncated ? h('span', { class: 'q-flag' }, 'truncated') : null,
  );
  const body = h('div', { class: 'q-result__body stack' });
  if (res.metric_ref) {
    const plan = chartSpecFor(res, grain);
    if (plan.single) {
      body.append(h('div', { class: 'q-single', role: 'group', 'aria-label': 'Single number result' }, h('span', { class: 'label' }, plan.single.label), h('span', { class: 'q-single__value', dataset: { testid: 'single-number' } }, plan.single.text)));
    } else if (plan.kind) {
      const holder = h('div', { class: 'chart-holder', dataset: { testid: 'result-chart' } });
      body.append(holder);
      // drawn once the caller has put the block in the page, so the width can be measured
      queueMicrotask(() => handles.push((plan.kind === 'line' ? lineChart : barChart)(holder, plan.spec)));
    } else if (plan.none) {
      body.append(h('p', { class: 'note' }, plan.none));
    }
  }
  if (!res.rows.length) {
    body.append(emptyState('The query ran and returned no rows.'));
  } else {
    body.append(dataTable({ columns: tableColumns(res), rows: res.rows, caption, truncatedNote: res.truncated ? truncatedNote({ shown: res.row_count, limit: res.limit }) : null }));
  }
  const actions = h('div', { class: 'row q-actions' });
  if (res.rows.length) actions.append(h('button', { type: 'button', class: 'btn btn--quiet btn--small', onClick: () => downloadCsv(res, csvName) }, 'Download CSV'));
  const block = h('div', { class: 'q-result', dataset: { rows: res.row_count } }, h('div', { class: 'q-result__head' }, facts, actions), body);
  if (showNotes && res.notes?.length) block.append(h('ul', { class: 'q-notes note' }, res.notes.map((n) => h('li', {}, n))));
  block.append(h('details', { class: 'q-executed' }, h('summary', {}, 'SQL as executed (after the guard)'), h('pre', { class: 'mono q-sql-pre' }, res.sql)));
  block.destroy = () => handles.forEach((hd) => hd?.destroy?.());
  return block;
}

/** One-line description of a metric query, for headings. */
export function queryLabel(query, catalog) {
  const metric = catalog.metrics.find((m) => m.ref.id === query.metric_id);
  const dims = (query.dimensions ?? []).map((d) => catalog.dimensions.find((x) => x.id === d)?.label.toLowerCase() ?? d);
  const tr = query.time_range;
  return `${metric?.ref.name ?? query.metric_id}${dims.length ? ` by ${dims.join(', ')}` : ''}${tr ? `, ${tr.from} to ${tr.to}${tr.grain && tr.grain !== 'none' ? ` by ${tr.grain}` : ''}` : ''}`;
}

// ---- the Query screen ------------------------------------------------------------------------

function blankForm(catalog, example) {
  const q = example?.metric_query;
  const tr = q?.time_range;
  return {
    metric_id: q?.metric_id ?? catalog.metrics[0].ref.id,
    dimensions: [...(q?.dimensions ?? [])],
    useRange: Boolean(tr),
    from: tr?.from ?? '',
    to: tr?.to ?? '',
    grain: tr?.grain ?? 'none',
    filters: (q?.filters ?? []).map((f) => ({ dimension: f.dimension, op: f.op, values: f.values.join(', ') })),
  };
}

function toQuery(form) {
  const query = { metric_id: form.metric_id, dimensions: [...form.dimensions] };
  const filters = form.filters
    .filter((f) => f.values.trim() !== '')
    .map((f) => ({ dimension: f.dimension, op: f.op, values: f.values.split(',').map((v) => v.trim()).filter(Boolean) }));
  if (filters.length) query.filters = filters;
  if (form.useRange) query.time_range = { from: form.from, to: form.to, grain: form.grain };
  return query;
}

function formProblem(form) {
  if (form.useRange && (!form.from || !form.to)) return 'Choose both dates, or turn the time range off.';
  if (form.useRange && form.to <= form.from) return 'The end date must be after the start date. The end date is not included.';
  return null;
}

export async function render(root, ctx) {
  await loadCss(CSS).catch(() => {});
  const { signal } = ctx;
  root.append(h('h1', { class: 'page-title' }, 'Query'));
  const body = h('div', { class: 'q-body' });
  root.append(body);
  const start = async () => {
    clear(body).append(loadingRows({ rows: 5, label: 'Loading the metric catalog' }));
    setBusy(body, true);
    let catalog;
    try {
      catalog = await loadCatalog(ctx.api);
    } catch (err) {
      if (err?.name === 'AbortError') return;
      clear(body).append(errorView(err, { onRetry: start, label: 'The metric catalog could not be loaded' }));
      setBusy(body, false);
      return;
    }
    if (signal.aborted) return;
    clear(body);
    await mountBuilder(body, catalog, ctx);
    setBusy(body, false);
  };
  await start();
}

async function mountBuilder(host, catalog, ctx) {
  const { signal } = ctx;
  const scenario = blankForm(catalog, catalog.examples[0]);
  const form = structuredClone(scenario);
  const metricOf = (id) => catalog.metrics.find((m) => m.ref.id === id);
  const allowedDims = () => metricOf(form.metric_id)?.dimensions ?? [];
  const state = { compileSeq: 0, runSeq: 0, lastRunQuery: null, resultBlock: null, compileCtl: null, runCtl: null, limit: null, compiledOk: false, running: false, dimsMsg: '' };

  // ---- builder fields
  const message = h('p', { class: 'note q-message', 'aria-live': 'polite' });
  const metricSelect = h('select', { id: 'q-metric' }, catalog.metrics.map((m) => h('option', { value: m.ref.id }, m.ref.name)));
  const metricNote = h('p', { class: 'note' });
  const dimsBox = h('div', { class: 'chips q-dims', role: 'group', 'aria-labelledby': 'q-dims-label' });
  const dimsNote = h('p', { class: 'note', 'aria-live': 'polite', dataset: { testid: 'dims-note' } });
  const useRange = h('input', { type: 'checkbox', id: 'q-use-range' });
  const fromInput = h('input', { type: 'date', id: 'q-from' });
  const toInput = h('input', { type: 'date', id: 'q-to' });
  const grainSelect = h('select', { id: 'q-grain' }, GRAINS.map((g) => h('option', { value: g }, g === 'none' ? 'None (one row per group)' : `By ${g}`)));
  const grainNote = h('p', { class: 'note' });
  const filtersBox = h('div', { class: 'q-filters stack-s' });
  const addFilter = h('button', { type: 'button', class: 'btn btn--quiet btn--small' }, 'Add a filter');
  const runBtn = h('button', { type: 'button', class: 'btn', id: 'q-run', disabled: true }, 'Run query');
  const resetBtn = h('button', { type: 'button', class: 'btn btn--quiet', id: 'q-reset' }, 'Reset to the example');

  function syncRun() {
    runBtn.disabled = !state.compiledOk || state.running || Boolean(formProblem(form));
    runBtn.textContent = state.running ? 'Running...' : 'Run query';
  }

  function paintDims() {
    clear(dimsBox);
    const allowed = allowedDims();
    const atMax = form.dimensions.length >= MAX_DIMENSIONS;
    for (const d of allowed) {
      const on = form.dimensions.includes(d.id);
      dimsBox.append(
        h('button', {
          type: 'button',
          class: 'chip',
          'aria-pressed': String(on),
          disabled: !on && atMax,
          title: d.description || null,
          dataset: { dim: d.id },
          onClick: () => {
            const next = on ? form.dimensions.filter((x) => x !== d.id) : allowed.map((a) => a.id).filter((id) => id === d.id || form.dimensions.includes(id));
            form.dimensions = next;
            state.dimsMsg = '';
            paintDims();
            dimsBox.querySelector(`[data-dim="${d.id}"]`)?.focus();
            changed();
          },
        }, d.label),
      );
    }
    dimsNote.textContent = state.dimsMsg || (form.dimensions.length ? '' : 'No group: the result is a single number.');
  }

  function paintMetric() {
    const m = metricOf(form.metric_id);
    metricSelect.value = form.metric_id;
    metricNote.textContent = `${m.description} Unit: ${m.ref.unit}. Grain: ${m.grain}.`;
    const snapshot = m.time_dimension === null;
    if (snapshot) form.grain = 'none';
    grainNote.textContent = snapshot ? 'This metric is a point in time, so a time grain is not available. It is measured on the last day of the range.' : '';
  }

  function paintRange() {
    useRange.checked = form.useRange;
    fromInput.disabled = toInput.disabled = !form.useRange;
    grainSelect.disabled = !form.useRange || metricOf(form.metric_id).time_dimension === null;
    fromInput.value = form.from;
    toInput.value = form.to;
    grainSelect.value = form.grain;
  }

  function paintFilters() {
    clear(filtersBox);
    form.filters.forEach((f, i) => {
      const dimSel = h('select', { 'aria-label': `Filter ${i + 1} dimension` }, allowedDims().map((d) => h('option', { value: d.id }, d.label)));
      dimSel.value = f.dimension;
      const opSel = h('select', { 'aria-label': `Filter ${i + 1} operator` }, OPS.map(([v, t]) => h('option', { value: v }, t)));
      opSel.value = f.op;
      const val = h('input', { type: 'text', value: f.values, autocomplete: 'off' });
      const paintVal = () => {
        val.placeholder = f.op === 'in' ? 'a, b, c' : 'value';
        val.setAttribute('aria-label', `Filter ${i + 1} ${f.op === 'in' ? 'values, separated by commas' : 'value'}`);
      };
      paintVal();
      dimSel.addEventListener('change', () => { f.dimension = dimSel.value; changed(); });
      opSel.addEventListener('change', () => { f.op = opSel.value; paintVal(); changed(); });
      val.addEventListener('input', () => { f.values = val.value; changed(); });
      const remove = h('button', { type: 'button', class: 'btn btn--quiet btn--small', 'aria-label': `Remove filter ${i + 1}`, onClick: () => { form.filters.splice(i, 1); paintFilters(); addFilter.focus(); changed(); } }, 'Remove');
      filtersBox.append(h('div', { class: 'q-filter' }, dimSel, opSel, val, remove));
    });
    addFilter.disabled = form.filters.length >= MAX_FILTERS;
  }

  const builderBody = h(
    'div',
    { class: 'q-builder__body stack' },
    h('div', { class: 'field' }, h('label', { class: 'label', for: 'q-metric' }, 'Metric'), metricSelect, metricNote),
    h('div', { class: 'field' }, h('span', { class: 'label', id: 'q-dims-label' }, 'Group by'), dimsBox, dimsNote),
    h('fieldset', { class: 'q-fieldset' },
      h('legend', { class: 'label' }, 'Time range'),
      h('div', { class: 'q-check' }, useRange, h('label', { for: 'q-use-range' }, 'Limit to a time range')),
      h('div', { class: 'q-range' }, h('div', { class: 'field' }, h('label', { for: 'q-from' }, 'From'), fromInput), h('div', { class: 'field' }, h('label', { for: 'q-to' }, 'To (not included)'), toInput)),
      h('div', { class: 'field' }, h('label', { for: 'q-grain' }, 'Grain'), grainSelect, grainNote),
    ),
    h('fieldset', { class: 'q-fieldset' }, h('legend', { class: 'label' }, 'Filters'), filtersBox, addFilter),
    message,
    h('div', { class: 'row' }, runBtn, resetBtn),
  );
  const summaryText = h('span', { class: 'q-builder__summary-text' });
  const details = h('details', { class: 'panel q-builder' }, h('summary', {}, h('span', { class: 'label' }, 'Query builder'), summaryText), builderBody);
  const desktop = window.matchMedia('(min-width: 60rem)');
  const syncOpen = () => { if (desktop.matches) details.open = true; };
  details.open = desktop.matches;
  desktop.addEventListener('change', syncOpen);

  // ---- result column
  const verdict = verdictPending();
  const sqlView = sqlBox({ value: '', readOnly: true, label: 'Compiled SQL (DuckDB)', hideLabel: true, id: 'q-compiled', rows: 6 });
  const copyBtn = copyButton(() => sqlView.getValue());
  const compileNotes = h('ul', { class: 'note q-notes' });
  const compileError = h('div', { class: 'q-compile-error' });
  const stale = h('p', { class: 'note note--warn q-stale', hidden: true, role: 'status' }, 'The builder has changed since the last run. Press Run query to update the result.');
  const resultTitle = h('h2', { class: 'label panel__title', id: 'q-result-title', tabindex: '-1' }, 'Result');
  const resultHost = h('div', { class: 'q-result-host' });
  const defHost = h('div', { class: 'q-def' });
  host.append(
    h('div', { class: 'grid-query' }, details,
      h('div', { class: 'q-result-col stack' },
        verdict,
        h('section', { class: 'panel stack-s', 'aria-label': 'Compiled SQL' }, h('div', { class: 'row q-sql-head' }, h('h2', { class: 'label' }, 'Compiled SQL'), copyBtn), compileError, sqlView, compileNotes),
        h('section', { class: 'panel', 'aria-labelledby': 'q-result-title' }, resultTitle, stale, resultHost),
        defHost,
      ),
    ),
  );

  const currentQueryText = () => JSON.stringify(toQuery(form));
  function paintStale() {
    stale.hidden = !(state.lastRunQuery && JSON.stringify(state.lastRunQuery) !== currentQueryText());
  }
  function summarise() {
    summaryText.textContent = formProblem(form) ?? queryLabel(toQuery(form), catalog);
  }
  function paintDefinition() {
    clear(defHost).append(definitionCard(metricOf(form.metric_id)));
  }
  function paintAll() {
    paintMetric();
    paintRange();
    paintDims();
    paintFilters();
    paintDefinition();
    summarise();
  }

  // ---- compile (debounced) and run
  async function compileNow() {
    const seq = ++state.compileSeq;
    state.compileCtl?.abort();
    clear(compileError);
    const problem = formProblem(form);
    message.textContent = problem ?? '';
    if (problem) {
      state.compiledOk = false;
      showNoSql(`No compiled SQL for the dates as they stand. ${problem}`);
      syncRun();
      return;
    }
    const ctl = (state.compileCtl = new AbortController());
    const onAbort = () => ctl.abort();
    signal.addEventListener('abort', onAbort, { once: true });
    try {
      const out = await ctx.api('/compile', { method: 'POST', body: toQuery(form), signal: ctl.signal });
      if (seq !== state.compileSeq) return;
      showSql(true);
      sqlView.setValue(out.compiled.sql);
      updateVerdict(verdict, out.guard, { limit: state.limit });
      clear(compileNotes).append(...out.compiled.notes.map((n) => h('li', {}, n)));
      state.compiledOk = out.guard.ok;
    } catch (err) {
      if (err?.name === 'AbortError' || seq !== state.compileSeq) return;
      state.compiledOk = false;
      showNoSql(null, 'No verdict yet: the query could not be compiled.');
      clear(compileError).append(errorView(err, { onRetry: compileNow, label: 'The query could not be compiled' }));
    } finally {
      signal.removeEventListener('abort', onAbort);
      if (seq === state.compileSeq) syncRun();
    }
  }
  const compileSoon = debounce(compileNow, COMPILE_DELAY_MS);

  /** Show or hide the compiled SQL and its Copy button: an empty box with a live Copy button is misleading. */
  function showSql(on) {
    sqlView.hidden = !on;
    copyBtn.hidden = !on;
    compileNotes.hidden = !on;
  }

  /** The form has no compiled SQL right now: drop the old SQL and verdict instead of leaving them as if they matched. */
  function showNoSql(note, verdictText = 'No verdict yet: fix the time range first.') {
    showSql(false);
    sqlView.setValue('');
    clear(compileNotes);
    if (note) clear(compileError).append(h('p', { class: 'note note--warn' }, note));
    verdict.dataset.state = 'pending';
    verdict.removeAttribute('aria-busy');
    clear(verdict).append(h('div', { class: 'verdict__body' }, h('p', { class: 'verdict__title' }, verdictText)));
  }

  function changed() {
    state.compiledOk = false; // Run stays off until the new compile has a verdict
    summarise();
    paintStale();
    syncRun();
    compileSoon();
  }

  /** On a phone the builder sits above the result: after Run it folds away and focus moves to the result. */
  function foldBuilder() {
    if (desktop.matches) return;
    details.open = false;
    resultTitle.focus({ preventScroll: true });
    resultTitle.scrollIntoView({ block: 'start' });
  }

  async function runNow({ fold = false } = {}) {
    if (formProblem(form)) return;
    if (fold) foldBuilder();
    const seq = ++state.runSeq;
    state.runCtl?.abort();
    const ctl = (state.runCtl = new AbortController());
    const onAbort = () => ctl.abort();
    signal.addEventListener('abort', onAbort, { once: true });
    const query = toQuery(form);
    state.running = true;
    syncRun();
    setBusy(resultHost, true);
    state.resultBlock?.destroy?.();
    state.resultBlock = null;
    clear(resultHost).append(loadingRows({ rows: 4, label: 'Running the query' }));
    try {
      const res = await ctx.api('/run', { method: 'POST', body: { metric_query: query }, signal: ctl.signal });
      if (seq !== state.runSeq) return;
      state.lastRunQuery = query;
      state.limit = res.limit;
      if (JSON.stringify(query) === currentQueryText()) updateVerdict(verdict, res.guard, { limit: res.limit });
      const block = resultView(res, { grain: query.time_range?.grain ?? 'none', caption: queryLabel(query, catalog), csvName: `plainquery-${query.metric_id}`, showNotes: false });
      state.resultBlock = block;
      clear(resultHost).append(block);
      announce(`Result: ${formatInt(res.row_count)} ${res.row_count === 1 ? 'row' : 'rows'}.`);
    } catch (err) {
      if (err?.name === 'AbortError' || seq !== state.runSeq) return;
      state.lastRunQuery = null;
      clear(resultHost).append(errorView(err, { onRetry: () => runNow(), label: 'The query could not be run' }));
    } finally {
      signal.removeEventListener('abort', onAbort);
      if (seq === state.runSeq) {
        state.running = false;
        setBusy(resultHost, false);
        syncRun();
        paintStale();
      }
    }
  }

  // ---- wiring
  metricSelect.addEventListener('change', () => {
    const previous = form.dimensions;
    form.metric_id = metricSelect.value;
    const allowed = allowedDims().map((d) => d.id);
    const lost = [...previous.filter((d) => !allowed.includes(d)), ...form.filters.filter((f) => !allowed.includes(f.dimension)).map((f) => f.dimension)];
    form.dimensions = previous.filter((d) => allowed.includes(d));
    form.filters = form.filters.filter((f) => allowed.includes(f.dimension));
    const unique = [...new Set(lost)];
    state.dimsMsg = unique.length
      ? `${unique.join(', ')} ${unique.length === 1 ? 'is' : 'are'} not allowed for ${metricOf(form.metric_id).ref.name}, so ${unique.length === 1 ? 'it was' : 'they were'} removed. Allowed dimensions: ${allowed.join(', ')}.`
      : '';
    paintAll();
    changed();
  });
  useRange.addEventListener('change', () => {
    form.useRange = useRange.checked;
    if (form.useRange && !form.from) Object.assign(form, { from: scenario.from, to: scenario.to });
    paintRange();
    changed();
  });
  fromInput.addEventListener('input', () => { form.from = fromInput.value; changed(); });
  toInput.addEventListener('input', () => { form.to = toInput.value; changed(); });
  grainSelect.addEventListener('change', () => { form.grain = grainSelect.value; changed(); });
  addFilter.addEventListener('click', () => {
    form.filters.push({ dimension: allowedDims()[0]?.id ?? '', op: '=', values: '' });
    paintFilters();
    filtersBox.querySelector('.q-filter:last-child input')?.focus();
    changed();
  });
  runBtn.addEventListener('click', () => runNow({ fold: true }));
  resetBtn.addEventListener('click', () => {
    Object.assign(form, structuredClone(scenario));
    state.dimsMsg = '';
    paintAll();
    state.compiledOk = false;
    syncRun();
    compileNow();
    runNow(); // the builder stays open: its controls are what was just reset
  });
  signal.addEventListener('abort', () => {
    desktop.removeEventListener('change', syncOpen);
    compileSoon.cancel();
    state.compileCtl?.abort();
    state.runCtl?.abort();
    state.resultBlock?.destroy?.();
  });

  paintAll();
  // first visit: compile and run the scenario so the screen opens with a real result
  setBusy(resultHost, true);
  resultHost.append(loadingRows({ rows: 4, label: 'Running the example query' }));
  await Promise.all([compileNow(), runNow()]);
}
