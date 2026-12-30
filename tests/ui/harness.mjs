// Starts the real `craftctl ui` server on a seeded home and loads the real page (index.html + kit.js + app.js) into jsdom.
import {spawn, execFileSync} from 'node:child_process';
import {lstatSync, mkdtempSync, readFileSync, rmSync, unlinkSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import net from 'node:net';
import path from 'node:path';
import {JSDOM} from 'jsdom';

const ROOT = path.resolve(import.meta.dirname, '../..');
const STATIC = path.join(ROOT, 'src/mod_orchestra/static');
const PY = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const SLOW = process.env.CI ? 4 : 1;   // a 2-CPU runner is several times slower than a laptop

const freePort = () => new Promise((resolve, reject) => { const s = net.createServer(); s.listen(0, '127.0.0.1', () => { const {port} = s.address(); s.close(() => resolve(port)); }); s.on('error', reject); });

export async function startServer() {
  const home = mkdtempSync(path.join(tmpdir(), 'orchestra-ui-'));
  const original = lstatSync(home, {bigint: true});
  const ownsHome = () => {
    const current = lstatSync(home, {bigint: true, throwIfNoEntry: false});
    return current?.isDirectory() && current.dev === original.dev && current.ino === original.ino;
  };
  const clean = () => {
    if (ownsHome()) rmSync(home, {recursive: true, maxRetries: 5, retryDelay: 100});
  };
  const marker = path.join(home, '.ui-running');
  const env = {...process.env, CRAFTCTL_HOME: home, PYTHONUNBUFFERED: '1', BM_TEST_PARENT: String(process.pid)};
  let child, port;
  // Keep the real CLI and server, but never open a browser for a disposable jsdom home.
  // A file marker reaches the actual interpreter behind a Windows venv launcher.
  // Blocking on stdin here can deadlock subprocess launches during diagnostics.
  const start = `import os, threading, time, webbrowser
webbrowser.open = lambda *a, **kw: False
from mod_orchestra.cli import main
from mod_orchestra.execution import _alive
def wait_for_parent():
    marker = os.path.join(os.environ['CRAFTCTL_HOME'], '.ui-running')
    parent = int(os.environ['BM_TEST_PARENT'])
    while os.path.exists(marker) and _alive(parent):
        time.sleep(0.1)
    os._exit(0)
threading.Thread(target=wait_for_parent, daemon=True).start()
raise SystemExit(main())`;
  try {
    execFileSync(PY, [path.join(ROOT, 'tests/ui/seed.py')], {env, cwd: ROOT, stdio: ['ignore', 'inherit', 'inherit']});
    port = await freePort();
    writeFileSync(marker, '', {flag: 'wx'});
    child = spawn(PY, ['-c', start, 'ui', '--port', String(port)], {env, cwd: ROOT, stdio: ['ignore', 'pipe', 'pipe']});
  } catch (error) {
    clean();
    throw error;
  }
  // Many callers do not await stop(). Always release SQLite handles before cleanup.
  const closed = new Promise(resolve => child.once('close', () => { clean(); resolve(); }));
  let stopped = false;
  const stop = () => {
    if (!stopped && ownsHome()) {
      try { unlinkSync(marker); } catch (error) { if (error.code !== 'ENOENT') throw error; }
    }
    stopped = true;
    return closed;
  };
  let log = '', timer;
  try {
    const url = await new Promise((resolve, reject) => {
      timer = setTimeout(() => reject(new Error('the UI server did not start:\n' + log)), 30000 * SLOW);
      child.once('error', reject);
      child.stdout.on('data', (d) => { log += d; const m = log.match(/Local app URL: (\S+)/); if (m) resolve(m[1]); });
      child.stderr.on('data', (d) => { log += d; });
      child.once('exit', (c) => reject(new Error(`the UI server exited (${c}):\n${log}`)));
    });
    return {base: `http://127.0.0.1:${port}`, token: url.split('#')[1], home, stop};
  } catch (error) {
    await stop();
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

// Loads the page. `overrides` maps an API path to a JSON body (or a function returning one) and is read on every request, so a test can change it later;
// every other request goes to the real server. `calls` records what the page asked for. Native popups are recorded and must stay at zero.
export async function loadPage(server, {overrides = {}, settle = true, beforeApp} = {}) {
  const calls = [], popups = []; let pending = 0;
  let html = readFileSync(path.join(STATIC, 'index.html'), 'utf8').replace(/<link[^>]*style\.css[^>]*>/, '').replace(/<script src="[^"]*"><\/script>/g, '');
  const dom = new JSDOM(html, {
    url: `${server.base}/#${server.token}`, runScripts: 'dangerously', pretendToBeVisual: true,
    beforeParse(w) {
      w.fetch = async (input, init = {}) => {
        pending++; try { return await request(input, init); } finally { pending--; }
      };
      const request = async (input, init = {}) => {
        const u = String(input), key = u.split('?')[0];
        calls.push({path: key, method: init.method || 'GET', body: init.body ? JSON.parse(init.body) : null});
        if (key in overrides) {
          const body = typeof overrides[key] === 'function' ? await overrides[key](init) : overrides[key];
          return new Response(JSON.stringify(body), {status: 200, headers: {'Content-Type': 'application/json'}});
        }
        // a browser adds the Origin header to a POST by itself; the server refuses a POST without it
        const headers = {...(init.headers || {})}; if (init.method && init.method !== 'GET') headers.Origin = server.base;
        return fetch(server.base + u, {...init, headers});
      };
      w.HTMLCanvasElement.prototype.getContext = () => null;   // jsdom has no canvas: the map then draws its SVG layers only
      w.scrollTo = (x, y) => { w.__x = x; w.__y = y; };
      Object.defineProperty(w, 'scrollY', {get: () => w.__y || 0, configurable: true}); Object.defineProperty(w, 'scrollX', {get: () => w.__x || 0, configurable: true});
      w.Element.prototype.scrollIntoView = function () { w.__scrolledTo = this; };
      for (const name of ['confirm', 'prompt', 'alert']) w[name] = (...a) => { popups.push([name, a[0]]); return name === 'prompt' ? null : false; };
    },
  });
  const w = dom.window, doc = w.document;
  beforeApp?.(w);
  for (const file of ['kit.js', 'mapcore.js', 'mapview.js', 'quota.js', 'app.js']) { const s = doc.createElement('script'); s.textContent = readFileSync(path.join(STATIC, file), 'utf8'); doc.body.append(s); }
  const page = {
    dom, w, doc, calls, popups, overrides,
    $: (sel) => doc.querySelector(sel), $$: (sel) => [...doc.querySelectorAll(sel)],
    eval: (code) => w.eval(code),
    hidden: (sel) => doc.querySelector(sel).classList.contains('hidden'),
    click: (el) => el.dispatchEvent(new w.MouseEvent('click', {bubbles: true, cancelable: true})),
    key: (el, key, extra = {}) => el.dispatchEvent(new w.KeyboardEvent('keydown', {key, bubbles: true, cancelable: true, ...extra})),
    waitFor: async (cond, what = 'the page', ms = 6000 * SLOW) => { const end = Date.now() + ms; for (;;) { const v = cond(); if (v) return v; if (Date.now() > end) throw new Error('timed out waiting for ' + what); await sleep(25); } },
    toasts: () => { const t = doc.getElementById('toast'); return t.classList.contains('hidden') ? '' : t.textContent; },
    // wait until the page has no request in flight (and stays that way a moment), so closing the window and stopping the server cannot race with it
    idle: async (ms = 8000 * SLOW) => { const end = Date.now() + ms; let quiet = 0; while (Date.now() < end && quiet < 3) { quiet = pending === 0 ? quiet + 1 : 0; await sleep(60); } },
    close: async () => { await page.idle(); w.close(); },
  };
  if (settle) await page.waitFor(() => page.$('#p-name') && page.$('#p-name').textContent && !page.$('#project-list .dim'), 'the first project to render');
  return page;
}
