/**
 * definition-card.js: the metric definition card (Query screen, Home screen).
 *
 * Exports
 *   definitionCard(metricDetail) -> HTMLElement
 *
 * metricDetail has the shape of MetricDetail in plainquery/semantic/contracts.py:
 *   { ref: {id, name, version, owner, unit, definition_hash}, description, grain, synonyms, expression,
 *     base, filters_applied: [{name, predicate, reason}], time_dimension, dimensions, caveats }.
 * Shows owner, grain, expression, each applied filter with its reason, caveats, version and the
 * first 12 characters of the definition hash.
 */
import { h } from './dom.js';

function row(term, ...desc) {
  return h('div', { class: 'defcard__row' }, h('dt', { class: 'label' }, term), h('dd', {}, ...desc));
}

/**
 * @param {object} detail a MetricDetail
 * @returns {HTMLElement}
 */
export function definitionCard(detail) {
  const { ref } = detail;
  const rows = [
    row('Owner', ref.owner),
    row('Grain', detail.grain),
    row('Expression', h('code', { class: 'mono defcard__expr' }, detail.expression)),
    detail.base ? row('Base table', h('span', { class: 'mono' }, detail.base)) : null,
    detail.time_dimension ? row('Time column', h('span', { class: 'mono' }, detail.time_dimension)) : null,
    row(
      'Filters applied',
      detail.filters_applied?.length
        ? h('ul', { class: 'defcard__filters' }, detail.filters_applied.map((f) => h('li', {}, h('strong', {}, f.name), ': ', h('code', { class: 'mono' }, f.predicate), h('span', { class: 'defcard__reason' }, f.reason))))
        : 'None',
    ),
    row('Caveats', detail.caveats?.length ? h('ul', {}, detail.caveats.map((c) => h('li', {}, c))) : 'None'),
    row('Version', `${ref.version}`, h('span', { class: 'defcard__hash' }, ' hash ', h('span', { class: 'mono' }, String(ref.definition_hash).slice(0, 12)))),
  ];
  return h(
    'section',
    { class: 'panel defcard', 'aria-label': `Definition of ${ref.name}` },
    h('h3', { class: 'label panel__title' }, 'Metric definition'),
    h('p', { class: 'defcard__name' }, h('strong', {}, ref.name), ' ', h('span', { class: 'mono defcard__id' }, ref.id)),
    detail.description ? h('p', { class: 'defcard__desc' }, detail.description) : null,
    h('dl', { class: 'defcard__list' }, rows),
  );
}
