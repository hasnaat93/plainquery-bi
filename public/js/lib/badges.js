/**
 * badges.js: provenance badges.
 *
 * Exports
 *   recordedBadge({ driver, model, date, runsMade, runsDiscarded }) -> HTMLElement
 *       "Recorded model decisions, live tools" plus the provenance of the recording
 *   liveCheckMark() -> HTMLElement   small "live check" mark for a tool step that was run again for real
 *
 * Provenance fields that are missing are left out; nothing is invented.
 */
import { h, s } from './dom.js';

function plural(n, word) {
  return `${n} ${word}${n === 1 ? '' : 's'}`;
}

/**
 * @param {{driver?: string, model?: string, date?: string, runsMade?: number, runsDiscarded?: number}} [info]
 * @returns {HTMLElement}
 */
export function recordedBadge({ driver, model, date, runsMade, runsDiscarded } = {}) {
  const facts = [];
  if (driver) facts.push(['driver', driver]);
  if (model) facts.push(['model', model]);
  if (date) facts.push(['date', date]);
  if (Number.isInteger(runsMade)) {
    const discarded = Number.isInteger(runsDiscarded) ? `, ${runsDiscarded} discarded` : '';
    facts.push(['runs', `${runsMade} made${discarded}`]);
  }
  return h(
    'div',
    { class: 'recorded-badge' },
    h('p', { class: 'recorded-badge__title' }, 'Recorded model decisions, live tools'),
    facts.length
      ? h('dl', { class: 'recorded-badge__facts' }, facts.map(([k, v]) => h('div', {}, h('dt', { class: 'label' }, k), h('dd', { class: 'mono' }, v))))
      : null,
  );
}

/**
 * The per-step "live check" mark.
 * @returns {HTMLElement}
 */
export function liveCheckMark() {
  return h(
    'span',
    { class: 'live-check', title: 'This tool step was run again against the real tools when you opened the run.' },
    s('svg', { viewBox: '0 0 12 12', width: 12, height: 12, 'aria-hidden': 'true', focusable: 'false' }, s('path', { d: 'M2 6.5 L5 9.5 L10 3', class: 'live-check__tick' })),
    'live check',
  );
}
