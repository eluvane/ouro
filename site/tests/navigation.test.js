import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { Script } from 'node:vm';

const source = readFileSync(new URL('../src/main.js', import.meta.url), 'utf8')
  .replace(/^import .*;$/gmu, '')
  .replace('import.meta.env.PROD', 'false')
  .replaceAll("import('./components/", "load_component('./components/");
const entry = new Script(`(async () => { ${source}\n })()`);
const home = 'Site_App';
const docs = 'Documentation_App';
const home_title = 'Ouro — dependently typed language and toolchain';
const docs_title = 'Ouro Documentation';
const docs_module = './components/documentation_app.js';

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

function flush() {
  return new Promise((resolve) => setImmediate(resolve));
}

function fixture({
  path = '/', initial = home, reduced_motion = true, view_transitions = false, ids = [],
} = {}) {
  const location = new URL(path, 'https://example.test');
  const handlers = new Map();
  const loaders = new Map();
  const boots = [];
  const renders = [];
  const scrolls = [];
  const fades = [];
  const transitions = [];
  const escaped_ids = new Map([['文:1', '文\\:1'], ['123:chapter', '\\31 23\\:chapter']]);
  const escape_id = (id) => escaped_ids.get(id) ?? id;
  const sections = new Map(ids.map((id) => [`#${escape_id(id)}`, {
    scrollIntoView: () => { scrolls.push(id); },
  }]));
  const make_app = (component) => ({
    dataset: { componentInitName: component },
    style: { opacity: '' },
    replaceWith(next_app) { app = next_app; },
  });
  let app = make_app(initial);
  const document = {
    fonts: { ready: Promise.resolve() },
    documentElement: { classList: { add() {}, remove() {} } },
    querySelector(selector) {
      if (selector === '#app') {
        return app;
      }
      return sections.get(selector) ?? null;
    },
    createElement() { return make_app(); },
    addEventListener(name, callback) { handlers.set(name, callback); },
  };
  if (view_transitions) {
    document.startViewTransition = (update) => {
      const finish = deferred();
      const transition = {
        finished: finish.promise,
        skipped: false,
        skipTransition() { this.skipped = true; },
        async complete() {
          await update();
          finish.resolve();
        },
      };
      transitions.push(transition);
      return transition;
    };
  }

  const ready = entry.runInNewContext({
    document, location, URL, CSS: { escape: escape_id },
    site_config: { home_url: '/', docs_url: '/docs/' },
    history: { pushState(_state, _title, url) { location.href = new URL(url, location).href; } },
    addEventListener(name, callback) { handlers.set(name, callback); },
    matchMedia: () => ({ matches: reduced_motion }),
    setTimeout: (callback) => { fades.push(callback); },
    requestIdleCallback() {},
    scrollTo: () => { scrolls.push('top'); },
    load_component: (name) => loaders.get(name) ?? Promise.resolve({ components: [] }),
    boot: () => {
      renders.push(app.dataset.componentInitName);
      return boots.shift();
    },
    init() {},
    register() {},
    $: () => ({ data: () => null }),
  });

  return {
    ready, document, location, loaders, boots, renders, scrolls, fades, transitions,
    get app() { return app; },
    click(pathname) {
      let prevented = false;
      const anchor = { href: new URL(pathname, location).href, hasAttribute: () => false };
      handlers.get('click')({
        button: 0,
        target: { closest: () => anchor },
        preventDefault() { prevented = true; },
      });
      return prevented;
    },
    back(pathname) {
      location.href = new URL(pathname, location).href;
      handlers.get('popstate')();
    },
  };
}

test('Back supersedes a pending lazy import', async () => {
  const site = fixture();
  await site.ready;
  const loading = deferred();
  site.loaders.set(docs_module, loading.promise);
  assert.equal(site.click('/docs/'), true);
  site.back('/');
  loading.resolve({ components: [] });
  await flush();
  assert.equal(site.location.pathname, '/');
  assert.equal(site.document.title, home_title);
  assert.deepEqual(site.renders, [home]);
});

test('Back during boot restores the latest page and skips stale scrolling', async () => {
  const site = fixture({ ids: ['outdated'] });
  await site.ready;
  const boot = deferred();
  site.boots.push(boot.promise);
  site.click('/docs/#outdated');
  await flush();
  assert.deepEqual(site.renders, [home, docs]);
  site.back('/');
  await flush();
  assert.deepEqual(site.renders, [home, docs]);
  boot.resolve();
  await flush();
  assert.equal(site.document.title, home_title);
  assert.deepEqual(site.renders, [home, docs, home]);
  assert.deepEqual(site.scrolls, ['top', 'top']);
});

test('Back cancels an outstanding fallback fade and keeps the current page visible', async () => {
  const site = fixture({ reduced_motion: false });
  await site.ready;
  site.click('/docs/');
  assert.equal(site.app.style.opacity, '0');
  site.back('/');
  assert.equal(site.app.style.opacity, '');
  site.fades.shift()();
  await flush();
  assert.deepEqual(site.renders, [home]);
  site.click('/docs/');
  site.fades.shift()();
  await flush();
  assert.equal(site.document.title, docs_title);
  assert.deepEqual(site.renders, [home, docs]);
});

test('Back skips a view transition even if its update callback still runs', async () => {
  const site = fixture({ reduced_motion: false, view_transitions: true });
  await site.ready;
  site.click('/docs/');
  const [transition] = site.transitions;
  site.back('/');
  assert.equal(transition.skipped, true);
  await transition.complete();
  assert.deepEqual(site.renders, [home]);
  assert.equal(site.document.title, home_title);
});

test('Initial and history navigation resolve fragments by decoded ID', async () => {
  const site = fixture({
    path: '/docs/#%E6%96%87%3A1', initial: docs, ids: ['文:1', '123:chapter'],
  });
  await site.ready;
  assert.equal(site.document.title, docs_title);
  assert.deepEqual(site.scrolls, ['文:1']);
  site.back('/docs/#123:chapter');
  await flush();
  assert.deepEqual(site.scrolls, ['文:1', '123:chapter']);
  assert.deepEqual(site.renders, [docs]);
});

test('A later fragment wins while the documentation page waits for fonts', async () => {
  const site = fixture({ ids: ['before', 'after'] });
  await site.ready;
  const fonts = deferred();
  site.document.fonts.ready = fonts.promise;
  site.click('/docs/#before');
  await flush();
  assert.deepEqual(site.renders, [home, docs]);
  assert.equal(site.click('/docs/#after'), false);
  site.location.hash = '#after';
  fonts.resolve();
  await flush();
  assert.deepEqual(site.scrolls, ['top', 'after']);
});

test('A malformed escape on initial navigation keeps the page usable', async () => {
  const site = fixture({ path: '/docs/#malformed%ZZ', initial: docs });
  await site.ready;
  assert.equal(site.document.title, docs_title);
  assert.equal(site.app.textContent, undefined);
  assert.deepEqual(site.scrolls, ['top']);
});
