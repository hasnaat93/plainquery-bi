/**
 * sqlbox.js: the SQL editor box and the copy button.
 *
 * Exports
 *   sqlBox({ value, onChange, readOnly, label, id, rows, delay }) -> HTMLElement
 *       element methods: getValue(), setValue(text) (fires onChange at once), flush(), focus()
 *   copyButton(getText, { label }) -> HTMLButtonElement
 *   debounce(fn, ms) -> function with .cancel() and .flush()
 *
 * sqlBox is a plain labelled <textarea> (so it is keyboard and screen reader friendly) with a line
 * number gutter that scrolls with it. onChange(value) is called 300 ms after the last keystroke.
 * The text never leaves the page until the caller sends it.
 */
import { announce, h } from './dom.js';

/**
 * Trailing debounce. flush() runs a pending call now, cancel() drops it.
 * @param {(...args: any[]) => void} fn
 * @param {number} ms
 */
export function debounce(fn, ms) {
  let timer = null;
  let pending = null;
  const run = () => {
    timer = null;
    const args = pending;
    pending = null;
    if (args) fn(...args);
  };
  const wrapped = (...args) => {
    pending = args;
    if (timer) clearTimeout(timer);
    timer = setTimeout(run, ms);
  };
  wrapped.cancel = () => {
    if (timer) clearTimeout(timer);
    timer = null;
    pending = null;
  };
  wrapped.flush = () => {
    if (timer) clearTimeout(timer);
    run();
  };
  return wrapped;
}

let boxCounter = 0;

/**
 * A labelled SQL text area with line numbers.
 * @param {{value?: string, onChange?: (value: string) => void, readOnly?: boolean, label?: string, hideLabel?: boolean, id?: string, rows?: number, delay?: number}} [opts]
 * @returns {HTMLElement} wrapper element with getValue/setValue/flush/focus
 */
export function sqlBox({ value = '', onChange = () => {}, readOnly = false, label = 'SQL (DuckDB)', hideLabel = false, id, rows = 8, delay = 300 } = {}) {
  const inputId = id ?? `sqlbox-${++boxCounter}`;
  const gutter = h('div', { class: 'sqlbox__gutter mono', 'aria-hidden': 'true' });
  const input = h('textarea', {
    class: 'sqlbox__input mono',
    id: inputId,
    rows,
    wrap: 'off',
    spellcheck: 'false',
    autocapitalize: 'off',
    autocomplete: 'off',
    autocorrect: 'off',
    readonly: readOnly,
  });
  input.value = value;
  const notify = debounce(() => onChange(input.value), delay);
  const paintGutter = () => {
    const n = input.value.split('\n').length;
    const width = String(n).length;
    gutter.textContent = Array.from({ length: n }, (_, i) => String(i + 1).padStart(width, ' ')).join('\n');
    gutter.scrollTop = input.scrollTop;
  };
  input.addEventListener('input', () => {
    paintGutter();
    if (!readOnly) notify();
  });
  input.addEventListener('scroll', () => {
    gutter.scrollTop = input.scrollTop;
  });
  const el = h('div', { class: ['sqlbox', readOnly ? 'sqlbox--readonly' : null] }, h('label', { class: hideLabel ? 'sr-only' : 'label', for: inputId }, label), h('div', { class: 'sqlbox__editor' }, gutter, input));
  paintGutter();
  el.getValue = () => input.value;
  el.setValue = (text) => {
    input.value = text;
    paintGutter();
    notify.cancel();
    onChange(text);
  };
  el.flush = () => notify.flush();
  el.focus = () => input.focus();
  return el;
}

async function writeClipboard(text) {
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = h('textarea', { class: 'sr-only', 'aria-hidden': 'true', tabindex: '-1' });
  area.value = text;
  document.body.appendChild(area);
  area.select();
  const ok = document.execCommand('copy');
  area.remove();
  if (!ok) throw new Error('copy failed');
}

/**
 * A "Copy" button. Reads the text when clicked, says "Copied" for 1.5 s and announces it.
 * @param {() => string} getText
 * @param {{label?: string}} [opts] label is the idle button text (default "Copy")
 * @returns {HTMLButtonElement}
 */
export function copyButton(getText, { label = 'Copy' } = {}) {
  const btn = h('button', { type: 'button', class: 'btn btn--quiet btn--small' }, label);
  let timer = null;
  btn.addEventListener('click', async () => {
    let message = 'Copied to clipboard';
    try {
      await writeClipboard(getText());
      btn.textContent = 'Copied';
    } catch {
      message = 'Copy failed. Select the text and copy it by hand.';
      btn.textContent = 'Copy failed';
    }
    announce(message);
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      btn.textContent = label;
    }, 1500);
  });
  return btn;
}
