/**
 * states.js: loading, error, empty, timeout and truncated states, so every screen words them the same way.
 *
 * Exports
 *   loadingRows({ rows, label })          skeleton rows; role status, announced as loading
 *   errorState({ message, onRetry, title }) role alert with a "Try again" button when onRetry is given
 *   emptyState(text)                      plain empty message
 *   timeoutNote({ seconds })              "Stopped at 3 s. ..." note
 *   truncatedNote({ shown, total, limit }) "500 of 4,812 rows" or, without a total, "first 500 rows"
 */
import { h } from './dom.js';
import { formatInt } from './format.js';

/**
 * @param {{rows?: number, label?: string}} [opts]
 * @returns {HTMLElement}
 */
export function loadingRows({ rows = 4, label = 'Loading' } = {}) {
  return h(
    'div',
    { class: 'loading', role: 'status' },
    h('span', { class: 'sr-only' }, `${label}...`),
    Array.from({ length: rows }, (_, i) => h('div', { class: 'skeleton-row', 'aria-hidden': 'true', style: { '--w': `${92 - ((i * 17) % 40)}%` } })),
  );
}

/**
 * @param {{message?: string, onRetry?: () => void, title?: string}} [opts]
 * @returns {HTMLElement}
 */
export function errorState({ message = 'Something went wrong.', onRetry, title = 'This could not be shown' } = {}) {
  const box = h('div', { class: 'state state--error', role: 'alert' }, h('p', { class: 'state__title' }, title), h('p', {}, message));
  if (onRetry) {
    box.append(h('button', { type: 'button', class: 'btn', onClick: () => onRetry() }, 'Try again'));
  }
  return box;
}

/**
 * @param {string} text
 * @returns {HTMLElement}
 */
export function emptyState(text) {
  return h('div', { class: 'state state--empty' }, h('p', {}, text));
}

/**
 * Shown when the engine stopped a query at its time limit.
 * @param {{seconds?: number}} [opts]
 * @returns {HTMLElement}
 */
export function timeoutNote({ seconds = 3 } = {}) {
  return h('p', { class: 'note note--warn', role: 'status' }, `Stopped at ${seconds} s. The query ran past the time limit, so there is no result. Narrow the date range or add a filter.`);
}

/**
 * Text for a truncated result.
 * @param {{shown: number, total?: number|null, limit?: number}} info
 * @returns {string}
 */
export function truncatedNote({ shown, total = null, limit } = {}) {
  if (total) return `${formatInt(shown)} of ${formatInt(total)} rows shown.`;
  return `Showing the first ${formatInt(shown ?? limit ?? 0)} rows. The result has more.`;
}
