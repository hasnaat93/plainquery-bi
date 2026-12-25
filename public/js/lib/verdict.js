/**
 * verdict.js: the guard verdict strip. Lists EVERY reason a statement was rejected (code, message,
 * offending fragment, hint) or the accepted state with the row-limit note. It is a role="status"
 * region so a screen reader hears each new verdict.
 *
 * Exports
 *   verdictStrip(guardResult, { limit })        -> HTMLElement (role status)
 *   updateVerdict(stripEl, guardResult, opts)   re-render inside the SAME live region
 *   verdictUnavailable(message)                 the "guard unavailable" state; never reads as accepted
 *   verdictPending()                            "checking" placeholder while a request is in flight
 *
 * guardResult has the shape of GuardResult in plainquery/guard/reasons.py.
 */
import { clear, h } from './dom.js';
import { formatInt } from './format.js';
import { verdictDoor } from './doorbank.js';

function reasonItem(reason) {
  return h(
    'li',
    { class: 'reason' },
    h('div', { class: 'reason__head' }, h('span', { class: 'reason__code mono' }, reason.code), h('span', { class: 'reason__message' }, reason.message)),
    reason.fragment ? h('pre', { class: 'reason__fragment mono', 'aria-label': 'Offending fragment' }, reason.fragment) : null,
    reason.hint ? h('p', { class: 'reason__hint' }, h('span', { class: 'label' }, 'Hint'), ' ', reason.hint) : null,
  );
}

function fillStrip(el, guardResult, { limit } = {}) {
  clear(el);
  if (guardResult.ok) {
    el.dataset.state = 'accepted';
    el.append(verdictDoor({ ok: true, statementHash: guardResult.statement_hash }));
    const facts = h('ul', { class: 'verdict__facts' });
    if (guardResult.limit_note) facts.append(h('li', {}, guardResult.limit_note));
    if (limit) facts.append(h('li', {}, `Results are capped at ${formatInt(limit)} rows.`));
    if (guardResult.tables?.length) facts.append(h('li', {}, 'Tables: ', h('span', { class: 'mono' }, guardResult.tables.join(', '))));
    el.append(h('div', { class: 'verdict__body' }, h('p', { class: 'verdict__title' }, 'The guard accepted this statement.'), facts.childElementCount ? facts : null));
  } else {
    el.dataset.state = 'rejected';
    const reasons = guardResult.reasons ?? [];
    el.append(verdictDoor({ ok: false, reasonCodes: reasons.map((r) => r.code) }));
    el.append(
      h(
        'div',
        { class: 'verdict__body' },
        h('p', { class: 'verdict__title' }, `The guard rejected this statement: ${reasons.length} ${reasons.length === 1 ? 'problem' : 'problems'}.`),
        h('ol', { class: 'reasons' }, reasons.map(reasonItem)),
      ),
    );
  }
  return el;
}

/**
 * Render a guard result.
 * @param {object} guardResult GuardResult from the API ({ok, reasons[], statement_hash, limit_note, tables, ...})
 * @param {{limit?: number}} [opts] limit: the profile's max rows, shown as a note when accepted
 * @returns {HTMLElement}
 */
export function verdictStrip(guardResult, opts = {}) {
  const el = h('section', { class: 'verdict', role: 'status', 'aria-label': 'Guard verdict' });
  return fillStrip(el, guardResult, opts);
}

/**
 * Re-render an existing strip so a screen reader announces the change in the same live region.
 * @param {HTMLElement} el a strip made by verdictStrip, verdictUnavailable or verdictPending
 * @param {object} guardResult
 * @param {{limit?: number}} [opts]
 * @returns {HTMLElement} el
 */
export function updateVerdict(el, guardResult, opts = {}) {
  el.removeAttribute('aria-busy');
  return fillStrip(el, guardResult, opts);
}

/**
 * The state shown when the guard endpoint cannot be reached. It looks latched: nothing can run.
 * @param {string} [message]
 * @returns {HTMLElement}
 */
export function verdictUnavailable(message = 'The guard could not be reached, so nothing can be run.') {
  const el = h('section', { class: 'verdict', role: 'status', 'aria-label': 'Guard verdict', dataset: { state: 'unavailable' } });
  el.append(verdictDoor({ ok: false, reasonCodes: ['guard_unavailable'] }), h('div', { class: 'verdict__body' }, h('p', { class: 'verdict__title' }, 'Guard unavailable.'), h('p', {}, message)));
  return el;
}

/**
 * Placeholder while a guard request is in flight.
 * @returns {HTMLElement}
 */
export function verdictPending() {
  const el = h('section', { class: 'verdict', role: 'status', 'aria-label': 'Guard verdict', 'aria-busy': 'true', dataset: { state: 'pending' } });
  el.append(h('div', { class: 'verdict__body' }, h('p', { class: 'verdict__title' }, 'Checking with the guard...')));
  return el;
}
