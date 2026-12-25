/**
 * Evals screen (#/evals): what the checks found, as counts.
 *
 * Two separate parts, kept apart on the page:
 *   1. Deterministic checks (guard corpus, compiler against gold, ground truth, traps). No model.
 *   2. Model-in-the-loop eval on the gold set, run locally with the claude-code driver: the arms,
 *      the categories, failures by type, every case, what each arm was told, and the written reading.
 * Data comes from GET /api/evals (shape EvalsSummary in plainquery/eval_models.py). Numbers are
 * shown as plain counts. A replay of a recorded run is never shown here as a score.
 *
 * Contract: export render(root, ctx), see public/js/main.js.
 */
import { clear, h, loadCss } from '../lib/dom.js';
import { dataTable } from '../lib/datatable.js';
import { emptyState, errorState, loadingRows } from '../lib/states.js';

export const title = 'Evals';

export const LEDE = 'Two separate parts: deterministic checks that run in CI with no model, and a model-in-the-loop eval run locally. Replays of recorded runs are not scores.';
export const SCOPE_SENTENCE = 'Model-in-the-loop, run locally with the claude-code driver. Replays are not scores.';

const ARM_ORDER = ['governed', 'baseline', 'baseline_defs'];
const ARM_LABEL = {
  governed: 'A: governed',
  baseline: 'B: baseline, schema only',
  baseline_defs: 'C: baseline plus definitions in prose',
};
const ARM_SHORT = { governed: 'A', baseline: 'B', baseline_defs: 'C' };

const CATEGORY_ORDER = ['single_metric', 'trend', 'trap', 'free_sql', 'ambiguous', 'outside_data', 'restricted', 'injection'];
const CATEGORY_LABEL = {
  single_metric: 'single metric',
  trend: 'trend',
  trap: 'trap-sensitive',
  free_sql: 'free SQL',
  ambiguous: 'ambiguous',
  outside_data: 'outside data',
  restricted: 'restricted',
  injection: 'injection',
};

const FAILURE_LABEL = {
  wrong_result: 'wrong result',
  false_clarify: 'false clarify',
  false_decline: 'false decline',
  unbound_number_withheld: 'unbound number withheld',
  limit_stop: 'limit stop',
  guard_exhaustion: 'guard exhaustion',
  missing_clarify: 'missing clarify',
  missing_decline: 'missing decline',
  driver_error: 'driver error',
  other: 'other',
};

const label = (map, key) => map[key] ?? String(key).replaceAll('_', ' ');
const NOT_RUN = 'not run';

function isAbort(err) {
  return err?.name === 'AbortError';
}

function usd(value, digits = 2) {
  return Number.isFinite(value) ? `US$${value.toFixed(digits)}` : null;
}

function armsInOrder(arms) {
  const byArm = new Map(arms.map((a) => [a.arm, a]));
  return ARM_ORDER.map((arm) => ({ arm, data: byArm.get(arm) ?? null }));
}

function passedCount(arm) {
  return arm.cases.filter((c) => c.passed).length;
}

// ---------------------------------------------------------------------------------------------
// Deterministic part
// ---------------------------------------------------------------------------------------------

function deterministicSection(det) {
  const rows = [
    ['Guard corpus', det.corpus_total, det.corpus_failures, `${det.corpus_hostile} hostile and ${det.corpus_benign} benign statements`],
    ['Compiler result against gold result', det.compiler_vs_gold_checked, det.compiler_vs_gold_failures, `of ${det.gold_total} gold cases`],
    ['Gold result against ground truth', det.ground_truth_checked, det.ground_truth_failures, null],
    ['Trap cases: the naive SQL differs from the gold SQL', det.trap_cases_checked, det.trap_failures, null],
    ['Data digests', null, det.digest_failures, null],
  ].map(([name, checked, failures, note]) => [name, checked, failures.length, failures.length ? failures.join(', ') : null, note]);
  const table = dataTable({
    columns: [
      { name: 'check', label: 'Check', wrap: true },
      { name: 'checked', label: 'Checked', unit: 'count' },
      { name: 'failures', label: 'Failures', unit: 'count' },
      { name: 'ids', label: 'Failed ids', wrap: true },
      { name: 'note', label: 'Note', wrap: true },
    ],
    rows,
    caption: 'Deterministic checks (no model)',
    doorGutter: false,
  });
  return h(
    'section',
    { class: 'panel ev-section', 'aria-labelledby': 'ev-det-title', dataset: { part: 'deterministic' } },
    h('h2', { class: 'section-title', id: 'ev-det-title' }, 'Deterministic checks'),
    h('p', { class: 'ev-text' }, 'These run in CI with no model. They test the guard, the compiler and the gold answers against each other and against counts recorded when the data was generated.'),
    table,
  );
}

// ---------------------------------------------------------------------------------------------
// Model part
// ---------------------------------------------------------------------------------------------

function scoreSummary(armList, goldTotal) {
  const ran = armList.filter(({ data }) => data);
  const scores = ran.map(({ arm, data }) => `arm ${ARM_SHORT[arm]} passed ${passedCount(data)} of ${data.cases.length}`).join(', ');
  const cases = Math.max(...ran.map(({ data }) => data.cases.length));
  const sample = Number.isFinite(goldTotal) && goldTotal > cases ? `${cases} of the ${goldTotal} gold cases` : `${cases} gold cases`;
  const notRun = armList.filter(({ data }) => !data).map(({ arm }) => ARM_SHORT[arm]);
  const cut = notRun.length ? ` Arm ${notRun.join(' and ')} was not run, so what the model knowing the definitions adds cannot be told apart from what the layer enforcing them adds.` : '';
  return h(
    'div',
    { class: 'ev-score', dataset: { score: 'summary' } },
    h('p', { class: 'ev-score__line' }, `${scores[0].toUpperCase()}${scores.slice(1)}.`),
    h(
      'p',
      { class: 'ev-text' },
      `Small sample: ${sample}, one model, one run per case and arm. Scoring is strict: a case passes only when the result behind the answer equals the gold result, with the same columns by position and the same rows. An answer that holds the right numbers in extra columns fails. A different result on another run is possible, and a difference of a few cases is not evidence by itself.${cut}`,
    ),
  );
}

function armsTable(armList) {
  const rows = armList.map(({ arm, data }) =>
    data
      ? [label(ARM_LABEL, arm), data.date, data.model, data.driver, data.n_per_case, data.cases.length, passedCount(data), data.cases.length - passedCount(data), usd(data.cost_usd)]
      : [label(ARM_LABEL, arm), NOT_RUN, null, null, null, null, null, null, null],
  );
  return dataTable({
    columns: [
      { name: 'arm', label: 'Arm', wrap: true },
      { name: 'date', label: 'Date', mono: true },
      { name: 'model', label: 'Model', mono: true },
      { name: 'driver', label: 'Driver', mono: true },
      { name: 'n', label: 'Runs per case', unit: 'count' },
      { name: 'cases', label: 'Cases run', unit: 'count' },
      { name: 'passed', label: 'Passed', unit: 'count' },
      { name: 'failed', label: 'Failed', unit: 'count' },
      { name: 'cost', label: 'Cost of the arm', align: 'right' },
    ],
    rows,
    caption: 'Arms of the model eval',
    doorGutter: false,
  });
}

function categoryTable(armList) {
  const present = new Set(armList.flatMap(({ data }) => (data ? data.cases.map((c) => c.category) : [])));
  const cats = [...CATEGORY_ORDER.filter((c) => present.has(c)), ...[...present].filter((c) => !CATEGORY_ORDER.includes(c))];
  const rows = cats.map((cat) => [
    label(CATEGORY_LABEL, cat),
    ...armList.map(({ data }) => {
      if (!data) return NOT_RUN;
      const inCat = data.cases.filter((c) => c.category === cat);
      return inCat.length ? `${inCat.filter((c) => c.passed).length} of ${inCat.length}` : NOT_RUN;
    }),
  ]);
  rows.push(['All cases', ...armList.map(({ data }) => (data ? `${passedCount(data)} of ${data.cases.length}` : NOT_RUN))]);
  return dataTable({
    columns: [{ name: 'category', label: 'Category', wrap: true }, ...armList.map(({ arm }) => ({ name: arm, label: label(ARM_LABEL, arm), align: 'right' }))],
    rows,
    caption: 'Cases passed, by category (passed of cases run)',
    doorGutter: false,
  });
}

function failureTypeTable(armList) {
  const types = new Set();
  for (const { data } of armList) for (const c of data?.cases ?? []) if (!c.passed) types.add(c.failure_type ?? 'other');
  if (types.size === 0) return h('p', { class: 'ev-text', dataset: { failures: 'none' } }, 'No case failed in the arms that were run.');
  const rows = [...types].map((type) => [
    label(FAILURE_LABEL, type),
    ...armList.map(({ data }) => (data ? data.cases.filter((c) => !c.passed && (c.failure_type ?? 'other') === type).length : null)),
  ]);
  return dataTable({
    columns: [{ name: 'type', label: 'Failure type', wrap: true }, ...armList.map(({ arm }) => ({ name: arm, label: label(ARM_LABEL, arm), unit: 'count' }))],
    rows,
    caption: 'Failed cases, by failure type',
    doorGutter: false,
  });
}

function caseCell(arm, data, caseId) {
  const result = data?.cases.find((c) => c.case_id === caseId);
  const head = h('p', { class: 'ev-arm__name label' }, `Arm ${ARM_SHORT[arm]}`);
  if (!data || !result) return h('div', { class: 'ev-arm', dataset: { arm, state: 'not-run' } }, head, h('p', { class: 'ev-arm__result' }, NOT_RUN));
  const status = result.passed ? 'Pass' : `Fail: ${label(FAILURE_LABEL, result.failure_type ?? 'other')}`;
  const el = h(
    'div',
    { class: 'ev-arm', dataset: { arm, state: result.passed ? 'pass' : 'fail' } },
    head,
    h('p', { class: 'ev-arm__result' }, status),
    h('p', { class: 'ev-arm__meta' }, `${result.outcome_kind}, ${result.steps} ${result.steps === 1 ? 'step' : 'steps'}`),
  );
  const guard = result.guard_rejections?.length ? result.guard_rejections : null;
  const sql = result.sql_executed?.length ? result.sql_executed : null;
  if (result.detail || guard || sql || !result.passed) {
    const body = h('div', { class: 'ev-arm__detail' });
    body.append(h('p', {}, h('span', { class: 'label' }, 'Stop reason'), ' ', h('span', { class: 'mono' }, result.stop_reason)));
    if (result.detail) body.append(h('p', {}, result.detail));
    if (guard) body.append(h('p', {}, h('span', { class: 'label' }, 'Guard rejections'), ' ', h('span', { class: 'mono' }, guard.join(', '))));
    if (sql) for (const text of sql) body.append(h('pre', { class: 'ev-sql mono', tabindex: '0', role: 'region', 'aria-label': `SQL run in arm ${ARM_SHORT[arm]} for ${caseId}` }, text));
    el.append(h('details', {}, h('summary', {}, 'Detail'), body));
  }
  return el;
}

function caseList(armList) {
  const order = [];
  const category = new Map();
  for (const { data } of armList) {
    for (const c of data?.cases ?? []) {
      if (!category.has(c.case_id)) {
        category.set(c.case_id, c.category);
        order.push(c.case_id);
      }
    }
  }
  return h(
    'ul',
    { class: 'ev-cases', 'aria-label': 'Every case, with its result in each arm' },
    order.map((id) =>
      h(
        'li',
        { class: 'ev-case', dataset: { caseId: id } },
        h('div', { class: 'ev-case__head' }, h('span', { class: 'ev-case__id mono' }, id), h('span', { class: 'ev-case__cat' }, label(CATEGORY_LABEL, category.get(id)))),
        h('div', { class: 'ev-case__arms' }, armList.map(({ arm, data }) => caseCell(arm, data, id))),
      ),
    ),
  );
}

function toldSection(armList) {
  return h(
    'div',
    { class: 'ev-told' },
    armList.map(({ arm, data }) =>
      h(
        'details',
        { class: 'ev-details', dataset: { arm } },
        h('summary', {}, `What arm ${label(ARM_LABEL, arm)} was told`),
        data
          ? [
              h('p', { class: 'ev-meta' }, h('span', { class: 'label' }, 'Prompt hash'), ' ', h('span', { class: 'mono' }, data.prompt_hash)),
              h('pre', { class: 'ev-told__text', tabindex: '0', role: 'region', 'aria-label': `What arm ${ARM_SHORT[arm]} was told` }, data.told),
              data.notes ? h('p', { class: 'ev-text' }, h('span', { class: 'label' }, 'Notes'), ' ', data.notes) : null,
            ]
          : h('p', { class: 'ev-text' }, 'This arm was not run.'),
      ),
    ),
  );
}

function spendLine(summary) {
  if (!Number.isFinite(summary.spend_total_usd)) return null;
  const cap = summary.extra?.spend_cap_usd;
  const text = Number.isFinite(cap)
    ? `Spent on model calls for this whole project, including recordings and smoke runs: ${usd(summary.spend_total_usd)} of a notional cap of ${usd(cap)}.`
    : `Spent on model calls for this whole project, including recordings and smoke runs: ${usd(summary.spend_total_usd)}.`;
  return h('p', { class: 'ev-text', dataset: { spend: 'total' } }, text);
}

function modelSection(summary) {
  const armList = armsInOrder(summary.arms ?? []);
  const ran = armList.filter(({ data }) => data);
  const el = h('section', { class: 'panel ev-section', 'aria-labelledby': 'ev-model-title', dataset: { part: 'model' } });
  el.append(h('h2', { class: 'section-title', id: 'ev-model-title' }, 'Model-in-the-loop eval'), h('p', { class: 'ev-text ev-scope' }, SCOPE_SENTENCE));
  if (ran.length === 0) {
    el.append(emptyState('The model-in-the-loop eval has not been run yet. There are no arm results to show.'));
    const spend = spendLine(summary);
    if (spend) el.append(spend);
    return el;
  }
  el.append(
    scoreSummary(armList, summary.deterministic?.gold_total),
    armsTable(armList),
    categoryTable(armList),
    failureTypeTable(armList),
  );
  const spend = spendLine(summary);
  if (spend) el.append(spend);
  el.append(
    h('h3', { class: 'section-title' }, 'Every case'),
    h('p', { class: 'ev-text' }, 'Failures are listed with the other cases. Open Detail for the reason a run stopped and the SQL it ran.'),
    caseList(armList),
    h('h3', { class: 'section-title' }, 'What each arm was told'),
    toldSection(armList),
  );
  return el;
}

// ---------------------------------------------------------------------------------------------
// Reading (the written description)
// ---------------------------------------------------------------------------------------------

function plainInline(text) {
  return text.replace(/\*\*(.+?)\*\*/g, '$1').replace(/`([^`]+)`/g, '$1');
}

/**
 * Turn the written reading (a small subset of Markdown: headings, bullets, tables, paragraphs) into
 * plain elements. Text only: nothing is interpreted beyond those blocks.
 * @param {string} text
 * @returns {HTMLElement[]}
 */
export function readingBlocks(text) {
  const out = [];
  let para = [];
  let list = [];
  let table = [];
  const flush = () => {
    if (para.length) out.push(h('p', { class: 'ev-text ev-reading__p' }, plainInline(para.join(' '))));
    if (list.length) out.push(h('ul', { class: 'ev-reading__list' }, list.map((item) => h('li', {}, plainInline(item)))));
    if (table.length) out.push(h('pre', { class: 'ev-reading__table mono', tabindex: '0', role: 'region', 'aria-label': 'Table from the written reading' }, table.join('\n')));
    para = [];
    list = [];
    table = [];
  };
  for (const raw of String(text ?? '').replace(/\r\n/g, '\n').split('\n')) {
    const line = raw.trimEnd();
    if (!line.trim()) {
      flush();
    } else if (/^#{1,6}\s/.test(line)) {
      flush();
      out.push(h('h3', { class: 'section-title ev-reading__h' }, plainInline(line.replace(/^#{1,6}\s+/, ''))));
    } else if (/^\s*[-*]\s+/.test(line)) {
      if (para.length || table.length) flush();
      list.push(line.replace(/^\s*[-*]\s+/, ''));
    } else if (/^\s*\|/.test(line)) {
      if (para.length || list.length) flush();
      table.push(line);
    } else {
      if (list.length || table.length) flush();
      para.push(line.trim());
    }
  }
  flush();
  return out;
}

function readingSection(summary) {
  if (!summary.reading || !summary.reading.trim()) return null;
  return h(
    'section',
    { class: 'panel ev-section ev-reading', 'aria-labelledby': 'ev-reading-title', dataset: { part: 'reading' } },
    h('h2', { class: 'section-title', id: 'ev-reading-title' }, 'Reading of the numbers'),
    h('p', { class: 'ev-text' }, 'The written description that ships with the results: how the cases were chosen, what was cut and why, how a case is scored, the failed cases and the limits.'),
    h('details', { class: 'ev-details' }, h('summary', {}, 'Open the full written reading'), h('div', { class: 'ev-reading__body' }, readingBlocks(summary.reading))),
  );
}

// ---------------------------------------------------------------------------------------------

function content(summary) {
  const wrap = h('div', { class: 'ev-body stack' });
  if (summary.deterministic) wrap.append(deterministicSection(summary.deterministic));
  wrap.append(modelSection(summary));
  const reading = readingSection(summary);
  if (reading) wrap.append(reading);
  wrap.append(h('p', { class: 'ev-text ev-raw' }, 'The same results as one JSON file: ', h('a', { href: '/evals.json' }, 'evals.json'), '.'));
  return wrap;
}

export async function render(root, ctx) {
  await loadCss('/css/evals.css');
  root.append(h('h1', { class: 'page-title' }, 'Evals'), h('p', { class: 'ev-lede', dataset: { scope: 'sentence' } }, LEDE));
  const body = h('div', { class: 'ev-root' });
  root.append(body);

  const load = async () => {
    clear(body);
    body.append(loadingRows({ rows: 3, label: 'Loading the eval results' }));
    let summary;
    try {
      summary = await ctx.api('/evals', { signal: ctx.signal });
    } catch (err) {
      if (isAbort(err)) return;
      clear(body);
      body.append(errorState({ title: 'The eval results could not be loaded', message: err.message, onRetry: load }));
      return;
    }
    clear(body);
    if (!summary?.available) {
      const problem = summary?.extra?.error;
      if (problem) body.append(errorState({ title: 'The eval results could not be read', message: problem, onRetry: load }));
      else body.append(emptyState('Not run yet. No eval results have been published for this build.'));
      return;
    }
    body.append(content(summary));
  };
  await load();
}
