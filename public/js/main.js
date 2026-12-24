// Hash router. Contract by the lead: each screen module exports `render(root, ctx)`.
// Routes: #/home, #/query, #/runs, #/runs/<id>, #/evals. Default #/home.
// ctx = { api, navigate(hash), params: string[] }   (params are the path parts after the screen name)
import { api } from './lib/api.js';

const SCREENS = { home: './screens/home.js', query: './screens/query.js', runs: './screens/runs.js', evals: './screens/evals.js' };

async function route() {
  const [screen = 'home', ...params] = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean);
  const root = document.getElementById('app');
  const path = SCREENS[screen] ?? SCREENS.home;
  root.setAttribute('aria-busy', 'true');
  try {
    const mod = await import(path);
    root.replaceChildren();
    await mod.render(root, { api, navigate: (h) => { location.hash = h; }, params });
  } finally {
    root.removeAttribute('aria-busy');
  }
}
window.addEventListener('hashchange', route);
route();
