/**
 * Hash router and page shell.
 *
 * Routes: #/home (default), #/query, #/runs, #/runs/<id>, #/evals. Each screen is a module in
 * ./screens/<name>.js, imported on demand, that exports
 *     render(root, ctx)            may be async
 *     title                        optional string, the page title for the screen
 * ctx = { api, navigate(hash), params: string[], signal: AbortSignal, setTitle(text) }
 *   params   path parts after the screen name ("#/runs/r1" -> ["r1"])
 *   signal   aborted when the visitor leaves the screen: pass it to api() calls
 *   setTitle refine document.title once the screen knows more (a run id, for example)
 * `root` is a fresh element for this visit, already in the page when render() starts (so it can
 * measure and focus). When the visitor navigates away, the element is removed, so a slow screen
 * can never write into the next one; its ctx.signal is aborted at the same moment.
 *
 * The router also: shows a retryable error state when a screen fails to load or throws, sets
 * aria-busy on <main> while loading, updates document.title and the nav's aria-current, moves
 * focus to the screen's <h1> (or <main>) after a route change (not on the first load), and handles
 * the skip link.
 */
import { api } from './lib/api.js';
import { announce, h, setBusy } from './lib/dom.js';
import { doorBankMark } from './lib/doorbank.js';
import { errorState, loadingRows } from './lib/states.js';

const SCREENS = { home: './screens/home.js', query: './screens/query.js', runs: './screens/runs.js', evals: './screens/evals.js' };
const TITLES = { home: 'Home', query: 'Query', runs: 'Runs', evals: 'Evals' };
const SITE = 'plainquery';
const HOME_TITLE = 'plainquery: governed questions over synthetic parcel-locker data';
const LOADING_DELAY_MS = 150;

let token = 0;
let controller = null;
let firstLoad = true;

/** @returns {{screen: string, params: string[], known: boolean}|null} null when the hash is not a route (a skip-link anchor) */
function parseHash() {
  const raw = location.hash;
  if (raw && !raw.startsWith('#/')) return null;
  const [screen = 'home', ...params] = raw.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponentSafe);
  return { screen, params, known: Object.hasOwn(SCREENS, screen) };
}

function decodeURIComponentSafe(part) {
  try {
    return decodeURIComponent(part);
  } catch {
    return part;
  }
}

function setTitle(text, screen) {
  document.title = screen === 'home' && text === TITLES.home ? HOME_TITLE : `${text} · ${SITE}`;
}

function markNav(screen) {
  for (const link of document.querySelectorAll('nav [data-nav]')) {
    if (link.dataset.nav === screen) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
}

function focusScreen(root) {
  const heading = root.querySelector('h1');
  const target = heading ?? document.getElementById('app');
  if (heading && !heading.hasAttribute('tabindex')) heading.setAttribute('tabindex', '-1');
  target.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

let retries = 0;

function friendlyMessage(err) {
  const text = err?.message ? String(err.message) : '';
  if (!text || /dynamically imported module|Importing a module script failed|Failed to fetch/i.test(text)) return 'The code for this screen could not be loaded. Check the connection and try again.';
  return text;
}

async function route(retry = false) {
  const parsed = parseHash();
  if (!parsed) return;
  const { screen, params, known } = parsed;
  const main = document.getElementById('app');
  const mine = ++token;
  controller?.abort();
  controller = new AbortController();
  const { signal } = controller;
  const isCurrent = () => mine === token;

  setBusy(main, true);
  markNav(known ? screen : '');
  const holder = h('div', { class: 'screen', dataset: { screen: known ? screen : 'not-found' } });
  const loadingTimer = setTimeout(() => {
    if (isCurrent()) main.replaceChildren(loadingRows({ label: 'Loading the page' }));
  }, LOADING_DELAY_MS);

  let title = known ? TITLES[screen] : 'Not found';
  let failed = false;
  let screenTitle = null;
  // The holder is put in the page as soon as the screen's code is loaded, so render() can measure,
  // focus and look up elements. A later navigation replaces it, which also retires a slow render.
  const attach = () => {
    clearTimeout(loadingTimer);
    main.replaceChildren(holder);
  };
  try {
    if (!known) {
      holder.append(
        h('h1', { class: 'page-title' }, 'Page not found'),
        h('p', {}, 'There is no screen called ', h('span', { class: 'mono' }, screen), '. ', h('a', { href: '#/home' }, 'Go to Home'), '.'),
      );
      attach();
    } else {
      // a retry after a failed load asks for the file again under a new URL, so a cached failure cannot repeat
      const mod = await import(retry ? `${SCREENS[screen]}?retry=${++retries}` : SCREENS[screen]);
      if (!isCurrent()) return;
      if (typeof mod.title === 'string') title = mod.title;
      const ctx = {
        api,
        navigate: (hash) => {
          location.hash = hash;
        },
        params,
        signal,
        setTitle: (text) => {
          if (!isCurrent()) return;
          screenTitle = text;
          setTitle(text, '');
        },
      };
      attach();
      await mod.render(holder, ctx);
      if (!isCurrent()) return;
    }
  } catch (err) {
    if (!isCurrent() || err?.name === 'AbortError') return;
    failed = true;
    title = 'Error';
    holder.replaceChildren(
      h('h1', { class: 'page-title' }, 'This screen could not be shown'),
      errorState({ title: 'Something went wrong', message: friendlyMessage(err), onRetry: () => route(true) }),
    );
    attach();
  } finally {
    clearTimeout(loadingTimer);
    if (isCurrent()) setBusy(main, false);
  }
  if (!isCurrent()) return;
  setTitle(screenTitle ?? title, screenTitle === null && known && !failed ? screen : '');
  if (!firstLoad) {
    focusScreen(holder);
    announce(`${title} page`);
  }
  firstLoad = false;
}

function start() {
  const mark = document.querySelector('[data-mark]');
  if (mark && !mark.firstChild) mark.append(doorBankMark());
  document.querySelector('[data-skip]')?.addEventListener('click', (event) => {
    event.preventDefault();
    const main = document.getElementById('app');
    main.focus();
    main.scrollIntoView();
  });
  window.addEventListener('hashchange', () => route());
  route();
}

start();
