/**
 * home.js: the Home screen. Two panels (stacked on a phone).
 *
 * Left, "A question, answered with checked numbers": the recorded pickup-rate run shown in place. It comes
 * from POST /api/runs/r1/replay, so the SQL is run again for real and every tool step carries a
 * live check mark. Under it, chips for a clarifying question (clicking an option runs a
 * governed query live, no model) and a decline.
 *
 * Right, "Ask the guard": a SQL box with line numbers. Every change, 300 ms after the last
 * keystroke, goes to POST /api/guard. Run is on only while the text on screen is the text the
 * guard accepted; if the guard cannot be reached, Run stays off (it never fails open).
 *
 * Nothing is faked in the browser. Highlighting a claim's cell is the only client-side lookup and
 * it only points at a cell of the data the API returned.
 */
import { announce, clear, h, loadCss, setBusy } from '../lib/dom.js';
import { recordedBadge, liveCheckMark } from '../lib/badges.js';
import { barChart, lineChart } from '../lib/charts.js';
import { dataTable } from '../lib/datatable.js';
import { definitionCard } from '../lib/definition-card.js';
import { formatInt } from '../lib/format.js';
import { copyButton, sqlBox } from '../lib/sqlbox.js';
import { emptyState, errorState, loadingRows } from '../lib/states.js';
import { updateVerdict, verdictPending, verdictUnavailable, verdictStrip } from '../lib/verdict.js';
import { errorView, loadCatalog, queryLabel, resultView } from './query.js';

export const title = 'Home';

const FEATURED = 'r1';
const TRY_IDS = ['r2', 'r3'];
const STARTER_SQL = 'SELECT * FROM parcels';

function wrap(err) {
  return err?.name === 'AbortError';
}

// ---- left panel: recorded runs -----------------------------------------------------------------

function provenance(item) {
  return recordedBadge({ driver: item.driver, model: item.model, date: item.date, runsMade: item.runs_made, runsDiscarded: item.runs_discarded });
}

/** Which table cells does a claim point at? A lookup in the returned data, only used to highlight. */
export function cellsFor(ref, results) {
  const at = (c) => ({ rid: c.result_id, row: c.row + 1, col: c.column });
  if (ref.cell) return [at(ref.cell)];
  if (ref.delta) return [at(ref.delta.a), at(ref.delta.b)];
  if (!ref.agg) return [];
  const { fn, result_id: rid, column } = ref.agg;
  const rv = results[rid];
  if (!rv) return [];
  const ci = rv.columns.findIndex((c) => c.name === column);
  if (ci < 0) return [];
  if (fn === 'argmax' || fn === 'argmin' || fn === 'max' || fn === 'min') {
    const wantMax = fn.endsWith('max');
    let best = -1;
    rv.rows.forEach((r, i) => {
      if (typeof r[ci] !== 'number') return;
      if (best < 0 || (wantMax ? r[ci] > rv.rows[best][ci] : r[ci] < rv.rows[best][ci])) best = i;
    });
    return best < 0 ? [] : [{ rid, row: best + 1, col: column }];
  }
  return rv.rows.map((_, i) => ({ rid, row: i + 1, col: column }));
}

function stepList(replay) {
  const items = replay.steps.map((step) =>
    h(
      'li',
      { class: 'home-step' },
      h('p', { class: 'home-step__head' }, h('span', { class: 'label' }, `Step ${step.index + 1}`)),
      step.note ? h('p', { class: 'home-step__note' }, h('span', { class: 'sr-only' }, 'Model note: '), step.note) : null,
      step.calls.length
        ? h(
            'ul',
            { class: 'home-calls' },
            step.calls.map((c) =>
              h(
                'li',
                { class: 'home-call', dataset: { tool: c.name, live: c.live ?? '' } },
                h('span', { class: 'mono home-call__name' }, c.name),
                h('span', { class: 'home-call__summary' }, c.ok ? c.result_summary : `error: ${c.result_summary || 'the tool refused the call'}`),
                c.live === 'match' ? liveCheckMark() : null,
                c.live === 'diverged' ? h('span', { class: 'home-diverged' }, 'result differs from the recording') : null,
              ),
            ),
          )
        : step.final
          ? h('p', { class: 'note' }, `Final: ${step.final.kind}.`)
          : null,
    ),
  );
  return h('ol', { class: 'home-steps' }, items);
}

/** A warning block above the answer when the live tools or the prompts no longer match the recording. */
function replayNotes(replay) {
  const notes = [];
  if (replay.diverged) notes.push('At least one tool result differs from what was recorded. The steps below say which.');
  if (replay.prompt_stale) notes.push('The prompts changed after this run was recorded. The recorded decisions are shown unchanged.');
  if (!notes.length) return null;
  return h(
    'div',
    { class: 'home-warning', role: 'note', dataset: { testid: 'replay-warning' } },
    h('p', { class: 'home-warning__title' }, h('span', { class: 'home-warning__icon', 'aria-hidden': 'true' }, '!'), 'Differs from the recording'),
    notes.map((n) => h('p', { class: 'home-warning__text' }, n)),
  );
}

function callLabels(replay, catalog) {
  const labels = {};
  for (const step of replay.steps) {
    for (const c of step.calls) {
      if (c.result_id && c.name === 'run_metric') labels[c.result_id] = queryLabel(c.input, catalog);
      else if (c.result_id) labels[c.result_id] = c.result_summary;
    }
  }
  return labels;
}

/** The answer view: question, provenance, answer with claim chips, chart, results with SQL, definition, steps. */
function answerView(item, replay, catalog) {
  const root = h('div', { class: 'home-run stack', dataset: { run: item.id, outcome: replay.outcome.kind } });
  const results = Object.fromEntries(replay.results.map((r) => [r.result_id, r]));
  const labels = callLabels(replay, catalog);
  const out = replay.outcome;
  const destroyers = [];

  root.append(
    h('div', {}, h('span', { class: 'label' }, 'Question'), h('blockquote', { class: 'home-question' }, item.question)),
    provenance(item),
  );
  const notes = replayNotes(replay);
  if (notes) root.append(notes);

  if (out.text) {
    const hit = h('p', { class: 'note home-hit', role: 'status' });
    const tables = h('div', { class: 'home-results stack' });
    const chips = out.claims.map((c) => {
      const btn = h(
        'button',
        { type: 'button', class: 'chip home-chip', 'aria-pressed': 'false', dataset: { claim: c.id } },
        h('span', {}, c.label),
        h('span', { class: 'home-chip__value' }, c.value_text),
      );
      btn.addEventListener('click', () => {
        const on = btn.getAttribute('aria-pressed') !== 'true';
        for (const other of root.querySelectorAll('.home-chip')) other.setAttribute('aria-pressed', 'false');
        for (const td of root.querySelectorAll('td[data-hit]')) td.removeAttribute('data-hit');
        hit.textContent = '';
        if (!on) return;
        btn.setAttribute('aria-pressed', 'true');
        const cells = cellsFor(c.ref, results);
        const found = [];
        for (const cell of cells) {
          const td = tables.querySelector(`[data-result="${CSS.escape(cell.rid)}"] td[data-row="${cell.row}"][data-col="${CSS.escape(cell.col)}"]`);
          if (td) {
            td.setAttribute('data-hit', '');
            found.push(`result ${cell.rid}, row ${cell.row}, ${cell.col}`);
          }
        }
        hit.textContent = found.length ? `Highlighted in the tables below: ${found.join('; ')}.` : 'This claim has no single cell to highlight.';
        const first = tables.querySelector('td[data-hit]');
        first?.scrollIntoView({ block: 'nearest', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
      });
      return btn;
    });
    const ch = out.chart;
    const chartResult = ch && ch.type !== 'none' ? results[ch.result_id] : null;
    const chartHolder = chartResult ? h('div', { class: 'chart-holder', dataset: { testid: 'answer-chart' } }) : null;
    root.append(
      h(
        'div',
        { class: 'home-answer' },
        h('span', { class: 'label' }, 'Answer'),
        h('p', { class: 'home-answer__text', dataset: { testid: 'answer-text' } }, out.text),
        chartHolder,
        chips.length ? h('div', { class: 'chips', role: 'group', 'aria-label': 'Checked numbers in the answer' }, chips) : null,
        chips.length ? h('p', { class: 'note' }, 'Each chip is a number in the answer, bound to a cell of a result below. Select one to highlight the cell.') : null,
        hit,
      ),
    );

    if (chartResult) {
      const xi = chartResult.columns.findIndex((c) => c.name === ch.x);
      const yi = chartResult.columns.findIndex((c) => c.name === ch.y);
      if (xi >= 0 && yi >= 0) {
        const holder = chartHolder;
        const spec = {
          title: `${labels[ch.result_id] ?? chartResult.metric_ref?.name ?? ch.y} (result ${ch.result_id})`,
          unit: chartResult.unit_by_column[ch.y] ?? null,
        };
        const rows = chartResult.rows;
        queueMicrotask(() => {
          destroyers.push(
            ch.type === 'line'
              ? lineChart(holder, { ...spec, x: rows.map((r) => String(r[xi])), series: [{ name: ch.y, values: rows.map((r) => r[yi]) }] })
              : barChart(holder, { ...spec, categories: rows.map((r) => String(r[xi])), series: [{ name: ch.y, values: rows.map((r) => r[yi]) }] }),
          );
        });
      }
    }

    const order = [...new Set([...(ch?.result_id ? [ch.result_id] : []), ...out.result_ids, ...replay.results.map((r) => r.result_id)])].filter((id) => results[id]);
    order.forEach((rid, i) => {
      const rv = results[rid];
      const caption = `Result ${rid}: ${labels[rid] ?? rv.metric_ref?.name ?? 'query'}`;
      const sql = sqlBox({ value: rv.sql, readOnly: true, label: `SQL behind result ${rid}`, id: `home-sql-${rid}`, rows: 7 });
      tables.append(
        h(
          'section',
          { class: 'home-result', dataset: { result: rid }, 'aria-label': caption },
          dataTable({
            columns: rv.columns.map((c) => ({ name: c.name, label: c.name, unit: rv.unit_by_column[c.name] ?? null, type: c.type })),
            rows: rv.rows,
            caption,
            truncatedNote: rv.truncated ? `Showing ${formatInt(rv.rows.length)} of ${formatInt(rv.row_count)} rows.` : null,
          }),
          h('details', { class: 'q-executed', open: i === 0 }, h('summary', {}, `SQL for result ${rid}`), h('div', { class: 'home-sql' }, sql, h('div', { class: 'row' }, copyButton(() => rv.sql)))),
        ),
      );
    });
    root.append(tables);
  } else {
    root.append(emptyState('This recording has no answer text.'));
  }

  const ref = replay.results.find((r) => r.metric_ref)?.metric_ref;
  const detail = ref ? catalog.metrics.find((m) => m.ref.id === ref.id) : null;
  if (detail) root.append(definitionCard(detail));
  root.append(h('div', {}, h('h3', { class: 'label panel__title' }, 'How it was checked'), stepList(replay)));
  root.destroy = () => destroyers.forEach((d) => d?.destroy?.());
  return root;
}

/** Clarify and decline views. */
function otherView(item, replay, catalog, ctx) {
  const out = replay.outcome;
  const root = h('div', { class: 'home-run stack', dataset: { run: item.id, outcome: out.kind } });
  root.append(
    h('div', {}, h('span', { class: 'label' }, 'Question'), h('blockquote', { class: 'home-question' }, item.question)),
    provenance(item),
    replayNotes(replay) ?? '',
    h('div', { class: 'home-answer' }, h('span', { class: 'label' }, out.kind === 'clarify' ? 'The model asks' : out.kind === 'decline' ? 'The model declines' : out.kind), h('p', { class: 'home-answer__text', dataset: { testid: 'answer-text' } }, out.text ?? '')),
  );
  if (out.kind === 'decline' && out.reason) root.append(h('p', { class: 'home-reason' }, h('span', { class: 'label' }, 'Reason'), ' ', out.reason));

  if (out.kind === 'clarify') {
    const live = h('div', { class: 'home-live stack', 'aria-live': 'polite', dataset: { testid: 'option-result' } });
    let seq = 0;
    let handle = null;
    const buttons = out.options.map((opt) => {
      const range = opt.time_range ? ` (${opt.time_range.from} to ${opt.time_range.to}, end not included)` : '';
      const btn = h('button', { type: 'button', class: 'btn btn--quiet home-option', 'aria-pressed': 'false', dataset: { metric: opt.metric_id } }, h('span', {}, opt.label), h('span', { class: 'note home-option__range' }, range.trim()));
      btn.addEventListener('click', async () => {
        const mine = ++seq;
        for (const b of buttons) b.setAttribute('aria-pressed', String(b === btn));
        const query = { metric_id: opt.metric_id };
        if (opt.time_range) query.time_range = { from: opt.time_range.from, to: opt.time_range.to, grain: 'none' };
        setBusy(live, true);
        handle?.destroy?.();
        clear(live).append(loadingRows({ rows: 3, label: 'Running the governed query' }));
        try {
          const res = await ctx.api('/run', { method: 'POST', body: { metric_query: query }, signal: ctx.signal });
          if (mine !== seq) return;
          const block = resultView(res, { caption: queryLabel(query, catalog), csvName: `plainquery-${opt.metric_id}` });
          handle = block;
          const sql = sqlBox({ value: res.sql, readOnly: true, label: 'SQL that ran', id: `home-option-sql-${opt.metric_id}`, rows: 6 });
          clear(live).append(
            h('p', { class: 'home-live__label' }, h('strong', {}, 'no model: governed query for the option you chose')),
            verdictStrip(res.guard, { limit: res.limit }),
            sql,
            block,
          );
          announce(`Live result for ${opt.label}.`);
        } catch (err) {
          if (wrap(err) || mine !== seq) return;
          clear(live).append(errorView(err, { onRetry: () => btn.click(), label: 'The governed query could not be run' }));
        } finally {
          if (mine === seq) setBusy(live, false);
        }
      });
      return btn;
    });
    root.append(
      h('div', { class: 'stack-s' }, h('span', { class: 'label' }, 'Pick one'), h('div', { class: 'home-options', role: 'group', 'aria-label': 'Clarifying options' }, buttons), h('p', { class: 'note' }, 'A click runs the governed query for that option now, through the real compiler, guard and database. No model is called.')),
      live,
    );
    root.destroy = () => handle?.destroy?.();
  }
  if (replay.steps.some((s) => s.calls.length)) root.append(h('div', {}, h('h3', { class: 'label panel__title' }, 'How it was checked'), stepList(replay)));
  return root;
}

async function mountRecorded(host, ctx) {
  const { signal } = ctx;
  const items = new Map();
  let current = null; // destroy() of what is shown
  const tryOut = h('div', { class: 'home-try-out', id: 'home-try-out', 'aria-live': 'polite' });
  const featured = h('div', { class: 'home-featured' });
  const tryBox = h('div', { class: 'home-try stack-s' });
  host.append(featured, tryBox);

  const fetchReplay = (id) => ctx.api(`/runs/${encodeURIComponent(id)}/replay`, { method: 'POST', signal });

  async function showFeatured() {
    clear(featured).append(loadingRows({ rows: 6, label: 'Loading the recorded run' }));
    setBusy(featured, true);
    try {
      const [catalog, list, replay] = await Promise.all([loadCatalog(ctx.api), ctx.api('/runs', { signal }), fetchReplay(FEATURED)]);
      if (signal.aborted) return;
      for (const it of list) items.set(it.id, it);
      const item = items.get(FEATURED);
      if (!item) throw Object.assign(new Error('The recorded run is not in the list.'), { code: 'not_found' });
      const view = answerView(item, replay, catalog);
      clear(featured).append(view);
      signal.addEventListener('abort', () => view.destroy?.(), { once: true });
      paintTry(catalog);
    } catch (err) {
      if (wrap(err) || signal.aborted) return;
      clear(featured).append(errorView(err, { onRetry: showFeatured, label: 'The recorded run could not be shown' }));
    } finally {
      setBusy(featured, false);
    }
  }

  function paintTry(catalog) {
    clear(tryBox);
    const available = TRY_IDS.filter((id) => items.has(id));
    if (!available.length) return;
    let open = null;
    const buttons = available.map((id) => {
      const btn = h('button', { type: 'button', class: 'chip home-try-chip', 'aria-expanded': 'false', 'aria-controls': 'home-try-out', dataset: { run: id } }, items.get(id).question);
      btn.addEventListener('click', async () => {
        const wasOpen = open === id;
        open = wasOpen ? null : id;
        for (const b of buttons) b.setAttribute('aria-expanded', String(b.dataset.run === open));
        current?.destroy?.();
        current = null;
        clear(tryOut);
        if (wasOpen) return;
        setBusy(tryOut, true);
        tryOut.append(loadingRows({ rows: 3, label: 'Loading the recorded run' }));
        try {
          const replay = await fetchReplay(id);
          if (open !== id) return;
          const view = otherView(items.get(id), replay, catalog, ctx);
          current = view;
          clear(tryOut).append(view);
          // the answer opens below the buttons, often below the fold: bring it into view
          tryOut.scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
          announce(`${items.get(id).question} Recorded outcome: ${replay.outcome.kind}.`);
        } catch (err) {
          if (wrap(err) || open !== id) return;
          clear(tryOut).append(errorView(err, { onRetry: () => { open = null; btn.click(); }, label: 'The recorded run could not be shown' }));
        } finally {
          if (open === id) setBusy(tryOut, false);
        }
      });
      return btn;
    });
    tryBox.append(h('h3', { class: 'label' }, 'Try another question'), h('div', { class: 'chips' }, buttons), tryOut);
    signal.addEventListener('abort', () => current?.destroy?.(), { once: true });
  }

  await showFeatured();
}

// ---- right panel: ask the guard ----------------------------------------------------------------

function guardMessage(err) {
  if (err?.code === 'network') return 'The guard could not be reached, so nothing can be run. Check the connection and try again.';
  if (err?.code === 'body_too_large') return 'That statement is too large to send (the limit is 8 KB), so it cannot be checked or run.';
  return `The guard answered with an error (${err?.message || 'unknown'}), so nothing can be run.`;
}

async function mountGuard(host, ctx) {
  const { signal } = ctx;
  const state = { seq: 0, ctl: null, accepted: false, checkedText: null, running: false, runSeq: 0, runCtl: null, unavailable: false };
  const strip = verdictPending();
  const runBtn = h('button', { type: 'button', class: 'btn', id: 'guard-run', disabled: true }, 'Run');
  const retry = h('button', { type: 'button', class: 'btn btn--quiet', id: 'guard-retry', hidden: true }, 'Check again');
  const resultHost = h('div', { class: 'home-guard-result' });
  const samples = h('div', { class: 'home-samples' }, loadingRows({ rows: 3, label: 'Loading the samples' }));
  let box;

  function syncRun() {
    runBtn.disabled = !(state.accepted && state.checkedText === box.getValue()) || state.running;
    runBtn.textContent = state.running ? 'Running...' : 'Run';
    retry.hidden = !state.unavailable;
  }

  async function check(text) {
    if (signal.aborted) return;
    const seq = ++state.seq;
    state.ctl?.abort();
    const ctl = (state.ctl = new AbortController());
    const onAbort = () => ctl.abort();
    signal.addEventListener('abort', onAbort, { once: true });
    strip.setAttribute('aria-busy', 'true');
    try {
      const verdict = await ctx.api('/guard', { method: 'POST', body: { sql: text }, signal: ctl.signal });
      if (seq !== state.seq) return;
      state.unavailable = false;
      state.accepted = verdict.ok;
      state.checkedText = text;
      updateVerdict(strip, verdict, { limit: state.limit });
    } catch (err) {
      if (wrap(err) || seq !== state.seq) return;
      state.accepted = false;
      state.checkedText = null;
      state.unavailable = true;
      const un = verdictUnavailable(guardMessage(err));
      strip.replaceChildren(...un.childNodes);
      strip.dataset.state = 'unavailable';
      strip.removeAttribute('aria-busy');
    } finally {
      signal.removeEventListener('abort', onAbort);
      if (seq === state.seq) syncRun();
    }
  }

  box = sqlBox({ value: STARTER_SQL, label: 'SQL to check (DuckDB)', id: 'guard-sql', rows: 7, onChange: (text) => check(text) });
  box.querySelector('textarea').addEventListener('input', () => {
    // the text no longer matches what the guard saw: Run goes off at once
    state.accepted = false;
    strip.setAttribute('aria-busy', 'true');
    syncRun();
  });

  async function run() {
    const text = box.getValue();
    if (!(state.accepted && state.checkedText === text)) return;
    const seq = ++state.runSeq;
    state.runCtl?.abort();
    const ctl = (state.runCtl = new AbortController());
    const onAbort = () => ctl.abort();
    signal.addEventListener('abort', onAbort, { once: true });
    state.running = true;
    syncRun();
    setBusy(resultHost, true);
    resultHost.querySelector('.q-result')?.destroy?.();
    clear(resultHost).append(loadingRows({ rows: 3, label: 'Running the statement' }));
    try {
      const res = await ctx.api('/run', { method: 'POST', body: { sql: text }, signal: ctl.signal });
      if (seq !== state.runSeq) return;
      state.limit = res.limit;
      const block = resultView(res, { caption: 'Result of your statement', csvName: 'plainquery-sql' });
      clear(resultHost).append(block);
      announce(`Result: ${formatInt(res.row_count)} ${res.row_count === 1 ? 'row' : 'rows'}.`);
    } catch (err) {
      if (wrap(err) || seq !== state.runSeq) return;
      clear(resultHost).append(errorView(err, { onRetry: run, label: 'The statement could not be run' }));
    } finally {
      signal.removeEventListener('abort', onAbort);
      if (seq === state.runSeq) {
        state.running = false;
        setBusy(resultHost, false);
        syncRun();
      }
    }
  }
  runBtn.addEventListener('click', run);
  retry.addEventListener('click', () => {
    clear(strip).append(h('div', { class: 'verdict__body' }, h('p', { class: 'verdict__title' }, 'Checking with the guard...')));
    strip.dataset.state = 'pending';
    check(box.getValue());
  });
  signal.addEventListener('abort', () => {
    state.ctl?.abort();
    state.runCtl?.abort();
  });

  host.append(
    h('p', { class: 'note home-lede' }, 'Type DuckDB SQL. The real guard checks it 300 ms after you stop typing and lists every problem it finds. Run is only on for a statement the guard accepted.'),
    box,
    strip,
    h('div', { class: 'row' }, runBtn, retry),
    resultHost,
    h('div', {}, h('h3', { class: 'label panel__title' }, 'Samples'), samples),
  );
  check(STARTER_SQL);

  // the sample list needs the catalog; the guard itself does not
  async function loadSamples() {
    clear(samples).append(loadingRows({ rows: 3, label: 'Loading the samples' }));
    try {
      const catalog = await loadCatalog(ctx.api);
      if (signal.aborted) return;
      const list = h(
        'ul',
        { class: 'home-sample-list' },
        catalog.guard_samples.map((smp) => {
          const label = smp.label.replace(/^(Accepted|Rejected):\s*/i, '');
          const btn = h(
            'button',
            { type: 'button', class: 'home-sample', dataset: { sample: smp.id, expect: smp.expect } },
            h('span', { class: ['home-sample__tag', smp.expect === 'accepted' ? 'is-ok' : 'is-bad'] }, smp.expect === 'accepted' ? 'accepted' : 'rejected'),
            h('span', { class: 'home-sample__label' }, label),
            h('code', { class: 'mono home-sample__sql' }, smp.sql.replace(/\s+/g, ' ')),
          );
          btn.addEventListener('click', () => {
            state.accepted = false;
            strip.setAttribute('aria-busy', 'true');
            box.setValue(smp.sql);
            syncRun();
            box.focus();
          });
          return h('li', {}, btn);
        }),
      );
      clear(samples).append(list, h('p', { class: 'note' }, 'The tag is what the guard is expected to say. Pick one and the guard checks it for real.'));
    } catch (err) {
      if (wrap(err) || signal.aborted) return;
      clear(samples).append(errorState({ title: 'The samples could not be loaded', message: err?.message || 'Try again.', onRetry: loadSamples }));
    }
  }
  await loadSamples();
}

// ---- the screen --------------------------------------------------------------------------------

export async function render(root, ctx) {
  await Promise.all([loadCss('/css/query.css'), loadCss('/css/home.css')]).catch(() => {});
  const left = h('div', { class: 'home-panel__body' });
  const right = h('div', { class: 'home-panel__body' });
  root.append(
    h('h1', { class: 'page-title' }, 'Questions answered with numbers you can check'),
    h(
      'p',
      { class: 'home-intro' },
      'For managers and analysts who need one definition per number: a business question answered from a governed metric, with its SQL, a chart and numbers checked against the result, plus a SQL guard you can try yourself.',
    ),
    h(
      'p',
      { class: 'home-next' },
      'Next: ',
      h('a', { href: '#/query' }, 'build your own query'),
      ', ',
      h('a', { href: '#/runs' }, 'open the recorded runs'),
      ' or ',
      h('a', { href: '#/evals' }, 'read the evaluation results'),
      '.',
    ),
    h(
      'p',
      { class: 'home-jump' },
      h('button', { type: 'button', class: 'btn btn--quiet btn--small', onClick: () => document.getElementById('guard-sql')?.focus() }, 'Go to the SQL guard'),
    ),
    h(
      'div',
      { class: 'grid-2 home-grid' },
      h('section', { class: 'panel home-panel', 'aria-labelledby': 'home-left' }, h('h2', { class: 'home-h2', id: 'home-left' }, 'A question, answered with checked numbers'), left),
      h('section', { class: 'panel home-panel', 'aria-labelledby': 'home-right' }, h('h2', { class: 'home-h2', id: 'home-right' }, 'Ask the guard'), right),
    ),
  );
  await Promise.all([mountRecorded(left, ctx), mountGuard(right, ctx)]);
}
