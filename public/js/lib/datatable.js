/**
 * datatable.js: result tables.
 *
 * Exports
 *   dataTable({ columns, rows, caption, truncatedNote, doorGutter, rowOffset }) -> HTMLElement
 *
 * columns: [{ name, label?, unit?, type?, align?, mono?, wrap? }]
 *   unit   'ratio' | 'count' | 'hours', formats numbers.
 *   A column is numeric (right aligned, tabular numerals) when it has a numeric unit, a numeric SQL
 *   `type`, `align: 'right'`, or every non-null cell is a number.
 *   mono   true sets ids in the mono face (cells that look like ids get it automatically).
 *   wrap   true lets a long text column wrap; other cells stay on one line and the table scrolls sideways.
 * rows: array of arrays in column order (the shape of RunResponse.rows).
 * caption: visible table caption, also the accessible name of the scroll region.
 * truncatedNote: string or node shown under the table (for example from states.truncatedNote()).
 * doorGutter: true (default) puts a 1-based, zero-padded row number in a gutter column, so
 *   "row 3" in a verified-claim chip matches the table.
 * Every body cell carries data-row (1-based) and data-col (column name) so a screen can find the
 * cell a claim points at. The table scrolls sideways inside its own container only.
 */
import { h } from './dom.js';
import { formatValue } from './format.js';

const NUMERIC_TYPE = /int|float|double|decimal|numeric|real|number/i;

function isNumericColumn(col, values) {
  if (col.align === 'right') return true;
  if (col.align === 'left') return false;
  if (col.unit === 'ratio' || col.unit === 'count' || col.unit === 'hours') return true;
  if (col.type && NUMERIC_TYPE.test(String(col.type))) return true;
  const present = values.filter((v) => v !== null && v !== undefined);
  return present.length > 0 && present.every((v) => typeof v === 'number');
}

/**
 * Build a table inside its own horizontal scroll container.
 * @param {{columns: object[], rows: any[][], caption?: string, truncatedNote?: string|Node|null, doorGutter?: boolean, rowOffset?: number}} spec
 * @returns {HTMLElement}
 */
export function dataTable({ columns, rows, caption = 'Result', truncatedNote = null, doorGutter = true, rowOffset = 0 }) {
  const numeric = columns.map((c, i) => isNumericColumn(c, rows.map((r) => r[i])));
  const width = Math.max(2, String(rows.length + rowOffset).length);
  const head = h(
    'tr',
    {},
    doorGutter ? h('th', { scope: 'col', class: 'gutter' }, h('span', { class: 'sr-only' }, 'Row')) : null,
    columns.map((c, i) => h('th', { scope: 'col', class: numeric[i] ? 'num' : null }, c.label ?? c.name)),
  );
  const body = rows.length
    ? rows.map((row, ri) =>
        h(
          'tr',
          {},
          doorGutter ? h('th', { scope: 'row', class: 'gutter mono' }, String(ri + 1 + rowOffset).padStart(width, '0')) : null,
          columns.map((c, ci) =>
            h(
              'td',
              { class: [numeric[ci] ? 'num' : null, c.wrap ? 'wrap' : null, c.mono || (typeof row[ci] === 'string' && /^(?=.*\d)[\w-]{5,}$/.test(row[ci])) ? 'mono' : null], dataset: { row: ri + 1 + rowOffset, col: c.name } },
              formatValue(row[ci], c.unit),
            ),
          ),
        ),
      )
    : [h('tr', {}, h('td', { colspan: columns.length + (doorGutter ? 1 : 0), class: 'empty-cell' }, 'No rows.'))];
  const table = h('table', { class: 'data-table' }, h('caption', { class: 'label' }, caption), h('thead', {}, head), h('tbody', {}, body));
  const wrap = h('div', { class: 'table-wrap', tabindex: '0', role: 'region', 'aria-label': `${caption} (scrollable table)` }, table);
  return h('div', { class: 'table-block' }, wrap, truncatedNote ? h('p', { class: 'note' }, truncatedNote) : null);
}
