import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

let server;
test.before(async () => { server = await startServer(); });
test.after(() => server?.stop());

const key = 'blockminion.language';
const getDraft = async () => (await fetch(server.base + '/api/project/draft', {headers: {Authorization: 'Bearer ' + server.token}})).json();
// jsdom windows don't share storage. Reuse the same preference across page loads.
async function visit(t, storage, overrides = {'/api/projects': []}) {
  const page = await loadPage(server, {
    settle: false, overrides: {'/api/doctor': {}, ...overrides},
    beforeApp(w) {
      Object.defineProperties(w.navigator, {language: {value: 'es-ES'}, languages: {value: ['es-ES', 'es']}});
      Object.defineProperty(w, 'localStorage', {
        get() {
          if (!storage) throw new w.DOMException('Storage unavailable', 'SecurityError');
          return {
            getItem: name => storage.get(name) ?? null,
            setItem: (name, value) => storage.set(name, String(value)),
            removeItem: name => storage.delete(name),
          };
        },
      });
    },
  });
  t.after(() => page.close());
  await page.waitFor(() => !page.hidden('#view-new') || !page.hidden('#view-project'), 'the initial view');
  return page;
}

function checkLanguage(page, language) {
  assert.equal(page.doc.documentElement.lang, language);
  for (const id of ['home', 'projects', 'env']) {
    const control = page.$('#language-' + id);
    assert.ok(control?.matches('select.language-select'), id);
    assert.equal(control.value, language, id);
    assert.deepEqual([...control.options].map(o => o.value).sort(), ['en', 'es']);
    assert.ok(control.labels.length || control.getAttribute('aria-label') || control.getAttribute('aria-labelledby'));
  }
  assert.deepEqual(page.calls.filter(c => c.method === 'POST'), []);
}

async function choose(page, id, language) {
  const control = page.$('#language-' + id);
  assert.ok(!control.disabled && !control.closest('.hidden, [hidden]'), 'available in ' + id);
  control.value = language;
  control.dispatchEvent(new page.w.Event('change', {bubbles: true}));
  await page.idle();
  checkLanguage(page, language);
}

test('a Spanish browser starts in English, stores an explicit choice and restores it on reload', async t => {
  const storage = new Map();
  const home = await visit(t, storage);
  checkLanguage(home, 'en');
  assert.equal(storage.has(key), false);
  assert.equal(home.$('#idea-title').textContent, 'What do you want to create?');
  assert.equal(home.$('#new-name').labels[0].textContent, 'Mod Name');
  assert.equal(home.$('#new-id').placeholder, 'Automatic');
  const idea = 'Un dragón llamado Save 🐉';
  home.$('#new-idea').value = idea;
  const hint = home.$('#new-idea').placeholder;
  await choose(home, 'home', 'es');
  assert.equal(storage.get(key), 'es');
  assert.equal(home.$('#idea-title').textContent, '¿Qué quieres crear?');
  assert.equal(home.$('#new-name').labels[0].textContent, 'Nombre del mod');
  assert.equal(home.$('#new-id').placeholder, 'Automático');
  assert.match(home.$('#new-package').labels[0].textContent, /Paquete Java \(opcional\)/);
  assert.equal(home.$('#new-send').textContent.trim(), 'Empezar chat');
  assert.notEqual(home.$('#new-idea').placeholder, hint);
  assert.equal(home.$('#new-idea').value, idea);
  assert.equal(home.$('#project-list').textContent.trim(), 'Aún no hay proyectos');

  const reload = await visit(t, storage, {
    '/api/projects': [],
    '/api/settings': {
      choices: ['claude-code', 'gemini-cli'], provider: 'gemini-cli', saved: 'gemini-cli',
      available: {'gemini-cli': true}, roles: ['interpreter'], model: 'previous-model',
    },
  });
  checkLanguage(reload, 'es');
  assert.equal(reload.$('#idea-title').textContent, '¿Qué quieres crear?');
  assert.equal(reload.$('#nav-env').textContent, 'Opciones y entorno');
  reload.click(reload.$('#nav-env'));
  await reload.waitFor(() => reload.$('#env-role-rows input'), 'provider and model settings');
  assert.equal(reload.$('#view-env h1').textContent, 'Opciones y entorno');
  assert.equal(reload.$('#env-provider').value, 'gemini-cli');
  reload.$('#env-model').value = 'unsaved-default';
  reload.$('#env-roles').open = true;
  reload.$('#env-role-rows input').value = 'unsaved-interpreter';
  await choose(reload, 'env', 'en');
  assert.equal(storage.get(key), 'en');
  assert.equal(reload.$('#view-env h1').textContent, 'Settings & environment');
  assert.equal(reload.$('#nav-env').textContent, 'Settings & environment');
  assert.equal(reload.$('#env-provider').value, 'gemini-cli');
  assert.equal(reload.$('#env-model').value, 'unsaved-default');
  assert.equal(reload.$('#env-model').getAttribute('aria-label'), 'Default model');
  assert.ok(reload.$('#env-roles').open);
  assert.equal(reload.$('#env-role-rows input').value, 'unsaved-interpreter');
  assert.equal(reload.$('#env-role-rows input').placeholder, 'same as above');
  assert.equal(reload.$('#new-send').textContent.trim(), 'Start chat');
  assert.equal(reload.$('#new-name').labels[0].textContent, 'Mod Name');
  assert.equal(reload.$('#new-id').placeholder, 'Automatic');
  assert.equal(reload.$('#new-idea').placeholder, hint);
  assert.match(reload.$('#env-back').textContent, /Back to home/);
  reload.click(reload.$('#env-back'));
  assert.ok(!reload.hidden('#view-new'));
  assert.equal(reload.doc.activeElement, reload.$('#new-name'));
  checkLanguage(await visit(t, storage), 'en');
});

test('a language switch keeps the server preview and the creator’s optional package', async t => {
  const page = await visit(t, new Map());
  page.$('#new-name').value = 'Cristal Mágico';
  page.$('#new-name').dispatchEvent(new page.w.Event('input', {bubbles: true}));
  await page.waitFor(() => page.$('#new-id').value === 'cristal_magico');
  page.$('#new-advanced').open = true;
  page.$('#new-package').value = 'org.example.magic';
  for (const lang of ['es', 'en']) {
    const selector = page.$('#language-home');
    selector.value = lang; selector.dispatchEvent(new page.w.Event('change', {bubbles: true}));
    assert.equal(page.$('#new-name').value, 'Cristal Mágico');
    assert.equal(page.$('#new-id').value, 'cristal_magico');
    assert.equal(page.$('#new-package').placeholder, 'local.blockminion.cristal_magico');
    assert.equal(page.$('#new-package').value, 'org.example.magic');
    assert.ok(page.$('#new-advanced').open);
  }
  assert.deepEqual(page.calls.filter(c => c.method === 'POST').map(c => c.path), ['/api/projects/preview']);
});

test('switching from the project panel updates draft controls without editing or sending chat', async t => {
  const draft = await getDraft();
  draft.spec_state = 'DRAFT';
  draft.spec_pending = true;
  const specTask = draft.tasks.find(task => task.id === 'draft:SPEC');
  specTask.state = 'READY';
  draft.guidance.autopilot = {generate: true};
  const question = 'Should the gem glow? ¿Cuándo?';
  const original = 'Draft ready for review. Un dragón llamado Save 🐉';
  const page = await visit(t, new Map(), {
    '/api/projects': [draft], '/api/project/draft': draft,
    '/api/project/draft/chat': {messages: [
      {role: 'system', text: 'Draft ready for review. Opal'},
      {role: 'interpreter', text: question},
      {role: 'user', text: original},
    ]},
  });
  await page.waitFor(() => page.$('#chat-messages .user .chat-text'), 'the chat history');
  await page.idle();
  const unsent = 'Keep the name Draft Opal';
  page.$('#chat-text').value = unsent;
  const placeholder = page.$('#chat-text').placeholder;
  for (const lang of ['es', 'en']) {
    if (page.$('#nav-toggle').getAttribute('aria-expanded') !== 'true') page.click(page.$('#nav-toggle'));
    await choose(page, 'projects', lang);
    const es = lang === 'es';
    assert.equal(page.$('#p-name').textContent, draft.name);
    assert.equal(page.$('#p-status').textContent, es ? 'Borrador' : 'Draft');
    assert.ok(page.$('.proj.active .pstage').textContent.includes(es ? 'Borrador' : 'Draft'));
    assert.equal(page.$('#idea-next button').textContent, es ? 'Planificar mi mod' : 'Plan my mod');
    assert.equal(page.$('#chat-send').textContent, es ? 'Enviar' : 'Send');
    assert.equal(page.$('#chat-save').textContent, es ? 'Guardar borrador' : 'Save draft');
    assert.equal(page.$('#chat-text').placeholder === placeholder, !es);
    assert.equal(page.$('#chat-text').value, unsent);
    assert.equal(page.$('#chat-messages .interpreter .chat-who').textContent, es ? 'Intérprete' : 'Interpreter');
    assert.equal(page.$('#chat-messages .interpreter .chat-text').textContent, question);
    assert.equal(page.$('#chat-messages .user .chat-text').textContent, original);
    assert.equal(page.$('#chat-messages .system .chat-text').textContent,
      es ? 'Borrador listo para revisar. Opal' : 'Draft ready for review. Opal');
    assert.equal(page.$$('#policy input').length, 0, 'a legacy policy cannot auto-grant permission');
    assert.match(page.$('#policy').textContent, es ? /permiso de un solo uso/ : /one-use approval/);
  }

  // A failed attempt can be retried, but changing language must never retry it.
  specTask.state = 'FAILED';
  await page.eval('openProject("draft")');
  assert.equal(page.$('#idea-next button').textContent, 'Try again');
  page.click(page.$('#nav-toggle'));
  await choose(page, 'projects', 'es');
  assert.equal(page.$('#idea-next button').textContent, 'Reintentar');
  assert.equal(page.$('#chat-text').value, unsent);
  assert.equal(page.$('#chat-messages .interpreter .chat-text').textContent, question);
});

test('the Spanish budget dialog only submits the reviewed revision and an explicit valid amount', async t => {
  const draft = await getDraft();
  draft.guidance.steps = [{who: 'user', action: 'approve', label: 'Review draft'}];
  draft.spec_state = 'DRAFT';
  draft.spec_revision = 'displayed';
  // Intercept before opening the page. No approval or agent request may reach the server.
  const blocked = () => { throw new Error('Intercepted by the test'); };
  const page = await visit(t, new Map([[key, 'es']]), {
    '/api/projects': [draft], '/api/project/draft': draft,
    '/api/project/draft/approve': blocked,
    '/api/project/draft/dispatch': blocked,
    '/api/project/draft/orchestrate': blocked,
  });
  await page.waitFor(() => page.$('#now-steps button.secondary'));
  page.click(page.$('.tab[data-tab="activity"]'));
  const posts = () => page.calls.filter(c => c.method === 'POST');
  async function openBudget() {
    page.click(page.$('#now-steps button.secondary'));
    await page.waitFor(() => !page.hidden('#dlg'), 'the budget dialog');
    assert.equal(page.$('#dlg-title').textContent, 'Presupuesto de Autopilot');
    assert.equal(page.$('#dlg-actions .primary').textContent, 'Aprobar y ejecutar');
  }
  await openBudget();
  assert.equal(page.$('#dlg-actions .secondary').textContent, 'Cancelar');
  page.click(page.$('#dlg-actions .secondary'));
  await page.idle();
  assert.deepEqual(posts(), []);
  for (const amount of ['abc', '0,49']) {
    await openBudget();
    page.$('#dlg-f-0').value = amount;
    page.click(page.$('#dlg-actions .primary'));
    await page.idle();
    assert.match(page.toasts(), /0,50 a 50 USD/);
    assert.deepEqual(posts(), [], amount);
  }
  await openBudget();
  page.eval('lastProject.spec_revision = "replaced"');
  page.$('#dlg-f-0').value = '0,50';
  page.click(page.$('#dlg-actions .primary'));
  await page.idle();
  assert.deepEqual(posts(), [{
    path: '/api/project/draft/approve', method: 'POST',
    body: {spec_revision: 'displayed', autopilot: true, provider: 'claude-code', max_runs: 5, max_cost_usd: 0.5},
  }]);
});

test('invalid or unavailable storage falls back to English and never blocks an explicit choice', async t => {
  for (const storage of [new Map([[key, 'invalid']]), null]) {
    const page = await visit(t, storage);
    checkLanguage(page, 'en');
    if (storage) assert.equal(storage.get(key), 'invalid');
    await choose(page, 'home', 'es');
    assert.equal(page.$('#idea-title').textContent, '¿Qué quieres crear?');
    assert.deepEqual(page.popups, []);
  }
});
