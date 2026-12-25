/**
 * Runs screen: the recorded agent runs (#/runs) and one run's step timeline (#/runs/<id>).
 *
 * The model's decisions in a recording were made once, by a real model, and stored. When a run is
 * opened, the page asks POST /api/runs/<id>/replay to feed those decisions through the real loop
 * again with the real tools. That gives:
 *   - a small "live check" mark on every tool step that was run again,
 *   - the result tables and the chart, drawn from the live result of the replay,
 *   - one plain sentence when a live result differed from the recording (field `diverged`).
 * A replay is never a score. Nothing here implies a model is running.
 *
 * Contract: export render(root, ctx), see public/js/main.js. Every request gets ctx.signal.
 */
import { clear, h, loadCss, announce } from '../lib/dom.js';
import { recordedBadge, liveCheckMark, liveDivergedMark } from '../lib/badges.js';
import { chartFigure } from '../lib/charts.js';
import { dataTable } from '../lib/datatable.js';
import { formatInt } from '../lib/format.js';
import { copyButton } from '../lib/sqlbox.js';
import { emptyState, errorState, loadingRows, truncatedNote } from '../lib/states.js';
import { verdictStrip } from '../lib/verdict.js';

export const title = 'Runs';

const OUTCOME_HELP = {
  answer: 'An answer whose numbers were checked against the results.',
  clarify: 'A clarifying question instead of a guess.',
  decline: 'The question was declined with a reason.',
  withheld: 'The answer was withheld because its numbers did not pass the checks.',
  stopped: 'The run stopped at a limit or after an error.',
};

const STOP_TEXT = {
  final_answer: 'The model gave a final answer and it was accepted.',
  final_clarify: 'The model asked a clarifying question.',
  final_decline: 'The model declined the question.',
  answer_withheld: 'The answer was withheld after two failed checks. The raw result is shown and its numbers were not verified.',
  max_steps: 'The run stopped at the step limit.',
  wall_time: 'The run stopped at the time limit.',
  repeated_tool_errors: 'The run stopped after repeated tool errors.',
  model_refusal: 'The model refused to continue.',
  max_tokens: 'The model reached its output length limit.',
  driver_error: 'The model driver reported an error.',
};

const FINAL_STATUS_TEXT = {
  accepted: 'Final accepted.',
  rejected_gate: 'Final not accepted by the policy gate.',
  rejected_verify: 'Final not accepted by the number check.',
};

const DRIVER_STOP_TEXT = {
  refusal: 'The model stopped this step with a refusal.',
  max_tokens: 'The model stopped this step at its output length limit.',
};

function isAbort(err) {
  return err?.name === 'AbortError';
}

function usd(value) {
  return Number.isFinite(value) ? `US$${value.toFixed(4)}` : null;
}

/** One labelled fact for a definition list. */
function fact(label, value, mono = false) {
  return h('div', { class: 'fact' }, h('dt', { class: 'label' }, label), h('dd', { class: mono ? 'mono' : null }, value));
}

// ---------------------------------------------------------------------------------------------
// List
// ---------------------------------------------------------------------------------------------

function runItem(run) {
  return h(
    'li',
    { class: 'run-item', dataset: { runId: run.id, outcome: run.outcome } },
    h('h2', { class: 'run-item__question' }, h('a', { href: `#/runs/${encodeURIComponent(run.id)}` }, run.question)),
    h('p', { class: 'run-item__tag' }, h('span', { class: 'outcome-tag', title: OUTCOME_HELP[run.outcome] ?? null }, run.outcome)),
    h(
      'dl',
      { class: 'facts' },
      fact('run', run.id, true),
      fact('date', run.date, true),
      fact('model', run.model, true),
      fact('driver', run.driver, true),
      fact('steps', String(run.steps)),
      fact('runs made', String(run.runs_made)),
      fact('runs discarded', String(run.runs_discarded)),
    ),
  );
}

async function renderList(root, ctx) {
  root.append(
    h('h1', { class: 'page-title' }, 'Runs'),
    h(
      'p',
      { class: 'lede' },
      'Recorded agent runs. A real model made each decision once and the run was stored. Opening a run feeds those decisions through the real loop again, with the real tools and checks. No model is running on this site.',
    ),
  );
  const body = h('div', { class: 'runs-body' });
  root.append(body);

  const load = async () => {
    clear(body);
    body.append(loadingRows({ rows: 3, label: 'Loading the recorded runs' }));
    let runs;
    try {
      runs = await ctx.api('/runs', { signal: ctx.signal });
    } catch (err) {
      if (isAbort(err)) return;
      clear(body);
      body.append(errorState({ title: 'The recorded runs could not be loaded', message: err.message, onRetry: load }));
      return;
    }
    clear(body);
    if (!Array.isArray(runs) || runs.length === 0) {
      body.append(emptyState('No recorded runs could be loaded.'));
      return;
    }
    body.append(h('ul', { class: 'run-list', 'aria-label': 'Recorded runs' }, runs.map(runItem)));
  };
  await load();
}

// ---------------------------------------------------------------------------------------------
// Detail: pieces
// ---------------------------------------------------------------------------------------------

function jsonText(value) {
  return JSON.stringify(value, null, 2);
}

/** Tool input as wrapped text: it never makes the page scroll sideways. */
function inputBlock(input) {
  return h('pre', { class: 'input-block mono', 'aria-label': 'Tool input' }, jsonText(input));
}

/** The guard verdict for a call the guard rejected. Only the codes were recorded, so only codes are shown. */
function guardVerdict(codes) {
  return verdictStrip({ ok: false, reasons: codes.map((code) => ({ code, message: '' })) });
}

function callBlock(call) {
  const head = h('div', { class: 'call__head' }, h('span', { class: 'call__name mono' }, call.name));
  const el = h('div', { class: 'call', dataset: { callId: call.id, ok: String(call.ok) } }, head, inputBlock(call.input));
  if (call.input_error) el.append(h('p', { class: 'call__line' }, h('span', { class: 'label' }, 'Input problem'), ' ', call.input_error));
  el.append(
    h(
      'p',
      { class: 'call__line' },
      h('span', { class: 'label' }, call.ok ? 'Result' : 'Tool error'),
      ' ',
      call.result_summary || 'no summary recorded',
      call.result_id ? [' ', h('span', { class: 'mono call__result-id' }, `(result ${call.result_id})`)] : null,
    ),
  );
  if (call.guard_codes?.length) el.append(guardVerdict(call.guard_codes));
  return el;
}

function finalBlock(step) {
  const f = step.final;
  const el = h('div', { class: 'final', dataset: { status: step.final_status ?? '' } });
  el.append(
    h(
      'p',
      { class: 'final__head' },
      h('span', { class: 'label' }, 'Final'),
      ' ',
      h('span', { class: 'mono' }, f.kind),
      step.final_status ? [' · ', FINAL_STATUS_TEXT[step.final_status] ?? step.final_status] : null,
    ),
  );
  if (step.final_issues?.length) {
    el.append(h('p', { class: 'label' }, 'Reported by the check'), h('ul', { class: 'issues' }, step.final_issues.map((issue) => h('li', { class: 'mono' }, issue))));
  }
  if (step.final_status && step.final_status !== 'accepted' && f.text) {
    el.append(h('p', { class: 'final__text' }, h('span', { class: 'label' }, 'Text as proposed (numbers are placeholders)'), ' ', f.text));
  }
  return el;
}

function stepItem(step) {
  const el = h('li', { class: 'step', dataset: { step: step.index } });
  el.append(h('p', { class: 'step__label label' }, `Step ${step.index + 1}`));
  if (step.note) el.append(h('p', { class: 'step__note' }, h('span', { class: 'label' }, 'Model note'), ' ', step.note));
  for (const call of step.calls ?? []) el.append(callBlock(call));
  if (step.final) el.append(finalBlock(step));
  if (step.driver_stop && step.driver_stop !== 'end') el.append(h('p', { class: 'note' }, DRIVER_STOP_TEXT[step.driver_stop] ?? step.driver_stop));
  return el;
}

function timeline(trace) {
  return h(
    'ol',
    { class: 'timeline', 'aria-label': 'Steps of the run' },
    h('li', { class: 'step step--question' }, h('p', { class: 'step__label label' }, 'Question'), h('p', { class: 'step__question' }, trace.header.question)),
    trace.steps.map(stepItem),
  );
}

function claimResultIds(ref) {
  if (ref.cell) return [ref.cell.result_id];
  if (ref.agg) return [ref.agg.result_id];
  if (ref.delta) return [...new Set([ref.delta.a.result_id, ref.delta.b.result_id])];
  return [];
}

/** Every cell a claim points at: [{resultId, row (0-based), column}]. */
function claimCells(ref) {
  if (ref.cell) return [{ resultId: ref.cell.result_id, row: ref.cell.row, column: ref.cell.column }];
  if (ref.delta) return [ref.delta.a, ref.delta.b].map((c) => ({ resultId: c.result_id, row: c.row, column: c.column }));
  return [];
}

function claimChip(claim) {
  const ids = claimResultIds(claim.ref);
  return h(
    'li',
    { class: 'claim', dataset: { claim: claim.id } },
    h('span', { class: 'claim__ref mono' }, `${ids.length ? `result ${ids.join(' and ')}, ` : ''}${claim.label}`),
    h('span', { class: 'claim__value' }, claim.value_text),
  );
}

function optionItem(option) {
  const range = option.time_range ? `${option.time_range.from ?? ''} to ${option.time_range.to ?? ''}` : null;
  return h(
    'li',
    { class: 'option' },
    h('span', { class: 'option__label' }, option.label),
    ' ',
    h('span', { class: 'mono option__id' }, option.metric_id),
    range ? [' ', h('span', { class: 'mono option__range' }, range)] : null,
  );
}

function outcomeSection(outcome) {
  const el = h('section', { class: 'panel outcome', 'aria-labelledby': 'outcome-title', dataset: { outcome: outcome.kind } });
  el.append(
    h('h2', { class: 'section-title', id: 'outcome-title' }, 'Outcome'),
    h(
      'p',
      { class: 'outcome__head' },
      h('span', { class: 'outcome-tag' }, outcome.kind),
      ' ',
      h('span', { class: 'outcome__stop' }, STOP_TEXT[outcome.stop_reason] ?? outcome.stop_reason),
      ' ',
      h('span', { class: 'mono outcome__code' }, `(${outcome.stop_reason})`),
    ),
  );
  if (outcome.text) el.append(h('p', { class: 'outcome__text' }, outcome.text));
  if (outcome.reason) el.append(h('p', { class: 'outcome__reason' }, h('span', { class: 'label' }, 'Reason'), ' ', outcome.reason));
  if (outcome.options?.length) {
    el.append(h('p', { class: 'label' }, 'Options offered'), h('ul', { class: 'options' }, outcome.options.map(optionItem)));
  }
  if (outcome.claims?.length) {
    el.append(
      h('p', { class: 'label claims-label' }, 'Numbers checked against the results'),
      h('ul', { class: 'claims', 'aria-label': 'Verified claims' }, outcome.claims.map(claimChip)),
    );
  }
  return el;
}

// ---------------------------------------------------------------------------------------------
// Detail: results from the replay (chart and tables)
// ---------------------------------------------------------------------------------------------

/**
 * Turn a ResultView plus the final's chart spec into a chart figure, or null when it cannot be drawn
 * honestly (no such columns, non-numeric values, more than three series).
 */
export function chartFromResult(spec, view) {
  if (!spec || !view || spec.type === 'none' || !spec.x || !spec.y) return null;
  const names = view.columns.map((c) => c.name);
  const xi = names.indexOf(spec.x);
  const yi = names.indexOf(spec.y);
  const si = spec.series ? names.indexOf(spec.series) : -1;
  if (xi < 0 || yi < 0 || (spec.series && si < 0) || view.rows.length === 0) return null;
  if (!view.rows.every((r) => r[yi] === null || typeof r[yi] === 'number')) return null;
  const categories = [...new Set(view.rows.map((r) => String(r[xi])))];
  const seriesNames = si < 0 ? [spec.y] : [...new Set(view.rows.map((r) => String(r[si])))];
  if (seriesNames.length > 3) return null;
  const series = seriesNames.map((name) => ({ name, values: categories.map(() => null) }));
  for (const row of view.rows) {
    const k = si < 0 ? 0 : seriesNames.indexOf(String(row[si]));
    series[k].values[categories.indexOf(String(row[xi]))] = row[yi];
  }
  const unit = view.unit_by_column?.[spec.y] ?? null;
  return chartFigure(spec.type === 'line' ? 'line' : 'bar', {
    title: `${spec.y} by ${spec.x}`,
    categories,
    x: categories,
    series,
    unit,
    categoryLabel: spec.x,
  });
}

function resultBlock(view, cells) {
  const columns = view.columns.map((c) => ({ name: c.name, type: c.type, unit: view.unit_by_column?.[c.name] ?? null }));
  const table = dataTable({
    columns,
    rows: view.rows,
    caption: `Result ${view.result_id}${view.metric_ref?.metric_id ? `: ${view.metric_ref.metric_id}` : ''}`,
    truncatedNote: view.truncated ? truncatedNote({ shown: view.rows.length }) : null,
  });
  for (const cell of cells.filter((c) => c.resultId === view.result_id)) {
    for (const td of table.querySelectorAll(`td[data-row="${cell.row + 1}"]`)) {
      if (td.dataset.col === cell.column) td.setAttribute('data-hit', '');
    }
  }
  const sql = view.sql;
  const el = h('div', { class: 'result-block', dataset: { resultId: view.result_id } }, table);
  if (sql) {
    el.append(
      h(
        'details',
        { class: 'sql-details' },
        h('summary', {}, `SQL of result ${view.result_id}`),
        h('pre', { class: 'sql-block mono', tabindex: '0', role: 'region', 'aria-label': `SQL of result ${view.result_id}` }, sql),
        copyButton(() => sql, { label: 'Copy SQL' }),
      ),
    );
  }
  for (const note of view.notes ?? []) el.append(h('p', { class: 'note' }, note));
  return el;
}

/**
 * Fill the results slot from the replay: the chart of the final answer and the result tables it
 * refers to, with the cells that claims point at highlighted.
 */
function fillResults(slot, trace, replay) {
  clear(slot);
  const outcome = trace.outcome;
  const byId = new Map((replay.results ?? []).map((v) => [v.result_id, v]));
  let ids = outcome.result_ids ?? [];
  if (ids.length === 0 && outcome.kind === 'withheld') ids = [...byId.keys()];
  const views = ids.map((id) => byId.get(id)).filter(Boolean);
  if (views.length === 0) return;
  const cells = (outcome.claims ?? []).flatMap((c) => claimCells(c.ref));
  slot.append(h('h3', { class: 'section-title' }, outcome.kind === 'withheld' ? 'Raw results (numbers not verified)' : 'Results behind the answer'));
  const chartSpec = outcome.chart;
  if (chartSpec && chartSpec.type !== 'none') {
    const figure = chartFromResult(chartSpec, byId.get(chartSpec.result_id));
    if (figure) slot.append(h('div', { class: 'chart-wrap', dataset: { chart: chartSpec.type } }, figure));
    else slot.append(h('p', { class: 'note' }, 'The chart could not be drawn from the live result. The tables show the numbers.'));
  }
  for (const view of views) slot.append(resultBlock(view, cells));
}

// ---------------------------------------------------------------------------------------------
// Detail: replay marks
// ---------------------------------------------------------------------------------------------

/**
 * Mark each tool call the replay ran again: the green "live check" mark when the live result matches
 * the recording, the red "differs from recording" mark when it does not. Returns how many calls were marked.
 */
function addLiveMarks(timelineEl, replay) {
  let checked = 0;
  for (const step of replay.steps ?? []) {
    const stepEl = timelineEl.querySelector(`li.step[data-step="${step.index}"]`);
    if (!stepEl) continue;
    for (const call of step.calls ?? []) {
      if (!call.live) continue;
      const callEl = [...stepEl.querySelectorAll('.call')].find((e) => e.dataset.callId === call.id);
      const head = callEl?.querySelector('.call__head');
      if (!head) continue;
      head.querySelector('.live-check, .live-diverged')?.remove();
      head.append(call.live === 'diverged' ? liveDivergedMark() : liveCheckMark());
      callEl.dataset.live = call.live === 'diverged' ? 'diverged' : 'match';
      checked += 1;
    }
  }
  return checked;
}

function countDiffering(replay) {
  let n = 0;
  for (const step of replay.steps ?? []) for (const call of step.calls ?? []) if (call.live === 'diverged') n += 1;
  return n;
}

// ---------------------------------------------------------------------------------------------
// Detail
// ---------------------------------------------------------------------------------------------

function notFound(root) {
  root.append(
    h('h1', { class: 'page-title' }, 'Run not found'),
    h('p', {}, 'There is no recording with that id. ', h('a', { href: '#/runs' }, 'Back to all runs'), '.'),
  );
}

function headerBlock(trace) {
  const hd = trace.header;
  const cost = usd(hd.tokens?.cost_usd);
  return h(
    'div',
    { class: 'run-head stack-s' },
    h('p', { class: 'run-question' }, hd.question),
    recordedBadge({ driver: hd.driver, model: hd.model, date: hd.date, runsMade: hd.runs_made, runsDiscarded: hd.runs_discarded }),
    h(
      'dl',
      { class: 'facts' },
      fact('steps', String(hd.steps)),
      fact('tokens in', formatInt(hd.tokens?.input_tokens ?? 0)),
      fact('tokens out', formatInt(hd.tokens?.output_tokens ?? 0)),
      cost ? fact('cost of the recorded run', cost) : null,
    ),
  );
}

async function renderDetail(root, ctx, id) {
  let trace;
  try {
    trace = await ctx.api(`/runs/${encodeURIComponent(id)}`, { signal: ctx.signal });
  } catch (err) {
    if (isAbort(err)) return;
    if (err.status === 404 || err.code === 'unknown_run') {
      notFound(root);
      return;
    }
    root.append(
      h('h1', { class: 'page-title' }, `Run ${id}`),
      errorState({
        title: 'This run could not be loaded',
        message: err.message,
        onRetry: () => {
          clear(root);
          return renderDetail(root, ctx, id);
        },
      }),
    );
    return;
  }
  ctx.setTitle(`Run ${trace.header.run_id}`);

  const replayStatus = h('div', { class: 'replay-status' });
  const timelineEl = timeline(trace);
  const resultsSlot = h('div', { class: 'results stack' });
  const footnotes = h('div', { class: 'footnotes' });
  const raw = h(
    'details',
    { class: 'raw-json' },
    h('summary', {}, 'Raw JSON of the recording'),
    h('pre', { class: 'raw-block mono', tabindex: '0', role: 'region', 'aria-label': 'Raw JSON of the recording' }, jsonText(trace)),
  );

  root.append(
    h('p', { class: 'back' }, h('a', { href: '#/runs' }, 'All runs')),
    h('h1', { class: 'page-title' }, `Run ${trace.header.run_id}`),
    headerBlock(trace),
    replayStatus,
    h(
      'div',
      { class: 'run-layout' },
      h('section', { class: 'run-steps', 'aria-labelledby': 'steps-title' }, h('h2', { class: 'section-title', id: 'steps-title' }, 'Steps'), timelineEl),
      h('div', { class: 'run-outcome stack' }, outcomeSection(trace.outcome), resultsSlot),
    ),
    raw,
    footnotes,
  );

  const replay = async () => {
    clear(replayStatus);
    clear(resultsSlot);
    replayStatus.append(
      loadingRows({ rows: 1, label: 'Running the recorded steps against the live tools' }),
      h('p', { class: 'note' }, 'Running the recorded steps against the live tools.'),
    );
    let result;
    try {
      result = await ctx.api(`/runs/${encodeURIComponent(trace.header.run_id)}/replay`, { method: 'POST', signal: ctx.signal });
    } catch (err) {
      if (isAbort(err)) return;
      clear(replayStatus);
      replayStatus.append(errorState({ title: 'The live check could not run', message: `${err.message} The recorded steps are shown without live results.`, onRetry: safeReplay }));
      return;
    }
    if (ctx.signal.aborted) return;
    clear(replayStatus);
    const checked = addLiveMarks(timelineEl, result);
    const differing = countDiffering(result);
    const recordedCalls = trace.steps.reduce((n, step) => n + (step.calls?.length ?? 0), 0);
    const doneText =
      recordedCalls === 0
        ? 'No tool calls in this run, so there was nothing to check live.'
        : `Live check done: ${checked} tool ${checked === 1 ? 'call was' : 'calls were'} run again against the real tools.`;
    replayStatus.append(h('p', { class: 'note replay-note', role: 'status' }, doneText));
    if (result.diverged || differing > 0) {
      replayStatus.append(
        h(
          'p',
          { class: 'note replay-note replay-diverged', dataset: { testid: 'replay-diverged' } },
          `The live result differed from the recorded result for ${differing || 'at least one'} tool ${differing === 1 ? 'call' : 'calls'}. The tables show the live results.`,
        ),
      );
    }
    clear(footnotes);
    if (result.prompt_stale) {
      footnotes.append(
        h(
          'p',
          { class: 'note footnote' },
          'Footnote: the prompt this run was recorded with differs from the prompt in the current code, so the model decisions above were made under earlier wording.',
        ),
      );
    }
    fillResults(resultsSlot, trace, result);
  };
  // not awaited: the recorded steps are on screen at once and the live check fills in when it returns
  const safeReplay = () =>
    replay().catch((err) => {
      if (isAbort(err) || ctx.signal.aborted) return;
      clear(replayStatus);
      replayStatus.append(errorState({ title: 'The live results could not be shown', message: err.message, onRetry: safeReplay }));
    });
  safeReplay();
}

export async function render(root, ctx) {
  await loadCss('/css/runs.css');
  if (ctx.params.length > 0) return renderDetail(root, ctx, ctx.params[0]);
  return renderList(root, ctx);
}
