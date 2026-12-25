/**
 * dom.js: small DOM helpers shared by every screen and component.
 *
 * Exports
 *   h(tag, attrs?, ...children)  build an HTML element
 *   s(tag, attrs?, ...children)  build an SVG element (SVG namespace)
 *   clear(node)                  remove all children, return the node
 *   loadCss(href)                add a stylesheet link once, resolves when loaded
 *   announce(message)            speak a message through one shared aria-live region
 *   setBusy(node, busy)          set or remove aria-busy
 *
 * There is no innerHTML anywhere in the UI: text always goes in as text nodes.
 */

const HTML_NS = 'http://www.w3.org/1999/xhtml';
const SVG_NS = 'http://www.w3.org/2000/svg';

function applyAttrs(el, attrs) {
  if (!attrs) return;
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class' || key === 'className') {
      el.setAttribute('class', Array.isArray(value) ? value.filter(Boolean).join(' ') : String(value));
    } else if (key === 'dataset') {
      for (const [k, v] of Object.entries(value)) if (v !== undefined && v !== null) el.dataset[k] = String(v);
    } else if (key === 'style' && typeof value === 'object') {
      for (const [k, v] of Object.entries(value)) el.style.setProperty(k, String(v));
    } else if (key.startsWith('on') && typeof value === 'function') {
      el.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (value === true) {
      el.setAttribute(key, '');
    } else {
      el.setAttribute(key, String(value));
    }
  }
}

function appendChildren(el, children) {
  for (const child of children) {
    if (child === undefined || child === null || child === false || child === true) continue;
    if (Array.isArray(child)) appendChildren(el, child);
    else if (child instanceof Node) el.appendChild(child);
    else el.appendChild(document.createTextNode(String(child)));
  }
}

/**
 * Build an HTML element.
 * @param {string} tag element name, for example 'div'
 * @param {Record<string, any>|null} [attrs] attributes. `class` may be a string or array, `dataset` and
 *   `style` take objects, `onClick`-style keys add listeners, `true` sets a boolean attribute,
 *   `false`/null/undefined skip the attribute.
 * @param {...any} children strings, numbers, nodes or arrays of them. null and false are skipped.
 * @returns {HTMLElement}
 */
export function h(tag, attrs, ...children) {
  const el = document.createElementNS(HTML_NS, tag);
  applyAttrs(el, attrs);
  appendChildren(el, children);
  return el;
}

/**
 * Build an SVG element. Same argument rules as h().
 * @param {string} tag for example 'svg', 'rect', 'text'
 * @param {Record<string, any>|null} [attrs]
 * @param {...any} children
 * @returns {SVGElement}
 */
export function s(tag, attrs, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  applyAttrs(el, attrs);
  appendChildren(el, children);
  return el;
}

/**
 * Remove every child of a node.
 * @param {Node} node
 * @returns {Node} the same node
 */
export function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
}

const cssLoads = new Map();

/**
 * Add a stylesheet once. Calling it again with the same href returns the same promise.
 * @param {string} href
 * @returns {Promise<void>}
 */
export function loadCss(href) {
  const existing = cssLoads.get(href);
  if (existing) return existing;
  const already = Array.from(document.querySelectorAll('link[rel="stylesheet"]')).find(
    (l) => l.getAttribute('href') === href,
  );
  const promise = new Promise((resolve, reject) => {
    if (already) {
      resolve();
      return;
    }
    const link = h('link', { rel: 'stylesheet', href });
    link.addEventListener('load', () => resolve());
    link.addEventListener('error', () => reject(new Error(`Could not load ${href}`)));
    document.head.appendChild(link);
  });
  cssLoads.set(href, promise);
  return promise;
}

let liveRegion = null;

/**
 * Speak a message to screen readers through one polite live region (created on first use).
 * The region is emptied first so the same message can be announced twice in a row.
 * @param {string} message
 */
export function announce(message) {
  if (!liveRegion || !liveRegion.isConnected) {
    liveRegion = h('div', { class: 'sr-only', id: 'live-region', role: 'status', 'aria-live': 'polite', 'aria-atomic': 'true' });
    document.body.appendChild(liveRegion);
  }
  const region = liveRegion;
  region.textContent = '';
  setTimeout(() => {
    region.textContent = message;
  }, 30);
}

/**
 * Mark a container as loading (aria-busy="true") or done (attribute removed).
 * @param {Element} node
 * @param {boolean} busy
 */
export function setBusy(node, busy) {
  if (busy) node.setAttribute('aria-busy', 'true');
  else node.removeAttribute('aria-busy');
}
