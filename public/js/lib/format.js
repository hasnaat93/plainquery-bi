/**
 * format.js: number formatting used by tables, charts and cards. One fixed locale (en-US style
 * separators) so output is the same on every machine and in every test.
 *
 * Exports
 *   formatInt(n)              1234567 -> "1,234,567"
 *   formatPercent(ratio, d=1) 0.8731 -> "87.3%"
 *   formatHours(h, d=1)       5.25 -> "5.3 h"
 *   formatMs(ms)              1234 -> "1.2 s", 85 -> "85 ms"
 *   formatValue(value, unit)  unit is 'ratio' | 'count' | 'hours' | null
 */

const INT = new Intl.NumberFormat('en-US', { maximumFractionDigits: 0 });
const DEC1 = new Intl.NumberFormat('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const DEC2 = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 });
const DASH = '\u2013';

/** @param {number} n @returns {string} an integer with thousands separators */
export function formatInt(n) {
  return INT.format(n);
}

/** @param {number} ratio a share between 0 and 1 @param {number} [digits=1] @returns {string} */
export function formatPercent(ratio, digits = 1) {
  const f = digits === 1 ? DEC1 : new Intl.NumberFormat('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return `${f.format(ratio * 100)}%`;
}

/** @param {number} hours @param {number} [digits=1] @returns {string} */
export function formatHours(hours, digits = 1) {
  const f = digits === 1 ? DEC1 : new Intl.NumberFormat('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
  return `${f.format(hours)} h`;
}

/** @param {number} ms elapsed milliseconds @returns {string} */
export function formatMs(ms) {
  return ms < 1000 ? `${INT.format(ms)} ms` : `${DEC1.format(ms / 1000)} s`;
}

/**
 * Format one result cell or chart value.
 * Numbers follow the unit; strings pass through; null becomes an en dash; non-finite numbers
 * and non-numeric values under a numeric unit are shown as text, never as a made-up number.
 * @param {unknown} value
 * @param {'ratio'|'count'|'hours'|string|null|undefined} [unit]
 * @returns {string}
 */
export function formatValue(value, unit) {
  if (value === null || value === undefined) return DASH;
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (typeof value === 'string') return value;
  if (typeof value === 'object') return JSON.stringify(value);
  if (typeof value !== 'number' || !Number.isFinite(value)) return String(value);
  if (unit === 'ratio') return formatPercent(value);
  if (unit === 'hours') return formatHours(value);
  if (unit === 'count') return Number.isInteger(value) ? formatInt(value) : DEC1.format(value);
  return Number.isInteger(value) ? formatInt(value) : DEC2.format(value);
}
