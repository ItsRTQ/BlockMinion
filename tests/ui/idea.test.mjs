import test from 'node:test';
import assert from 'node:assert/strict';
import {existsSync} from 'node:fs';
import {startServer, loadPage} from './harness.mjs';

// Even the explicit consent test intercepts dispatch. The real server only stores local drafts.
let server;
test.before(async () => { server = await startServer(); });
test.after(() => server?.stop());
const submit = (page) => page.$('#new-form').dispatchEvent(new page.w.Event('submit', {cancelable: true}));
const posts = (page, suffix) => page.calls.filter(c => c.method === 'POST' && c.path.endsWith(suffix));
const messages = (page) => page.$$('#chat-messages .chat-text').map(n => n.textContent);
const activeIdea = (page, name, idea) => messages(page).includes(idea) && page.$('.proj.active .pname')?.textContent === name;
const enterName = (page, name) => {
  page.$('#new-name').value = name;
  page.$('#new-name').dispatchEvent(new page.w.Event('input', {bubbles: true}));
};
const project = async (pid) => (await fetch(server.base + '/api/project/' + pid, {headers: {Authorization: 'Bearer ' + server.token}})).json();

test('Advanced options read the active profile on demand and keep Java Package editable', async t => {
  const page = await loadPage(server, {overrides: {'/api/projects': []}, settle: false});
  t.after(() => page.close());
  await page.waitFor(() => !page.hidden('#view-new'));
  await page.idle();
  const advanced = page.$('#new-advanced');
  const profile = selector => page.$$('#new-profile ' + selector).map(n => n.textContent);
  assert.ok(!page.calls.some(c => c.path === '/api/profile'));
  const start = page.calls.length;
  advanced.open = true;
  await page.waitFor(() => page.$('#new-loader').textContent === 'Fabric 0.19.5', 'the active profile');
  assert.deepEqual(profile('dt'), ['Minecraft Version', 'Mod Loader']);
  assert.deepEqual(profile('dd'), ['1.21.1', 'Fabric 0.19.5']);
  assert.deepEqual(page.$$('#new-advanced input, #new-advanced select').map(n => n.id), ['new-package']);
  assert.doesNotMatch(advanced.textContent, /Fabric API|Required Libraries/i);
  const pkg = page.$('#new-package');
  assert.ok(!pkg.readOnly && !pkg.disabled && !pkg.required);
  pkg.value = 'org.example.custom';
  const language = page.$('#language-home');
  language.value = 'es'; language.dispatchEvent(new page.w.Event('change', {bubbles: true}));
  assert.deepEqual(profile('dt'), ['Versión de Minecraft', 'Cargador de mods']);
  assert.deepEqual(profile('dd'), ['1.21.1', 'Fabric 0.19.5']);
  assert.deepEqual(page.calls.slice(start).filter(c => c.path !== '/api/activity').map(c => [c.method, c.path]), [['GET', '/api/profile']]);

  advanced.open = false;
  await page.idle();
  page.overrides['/api/profile'] = () => { throw new Error('Offline'); };
  advanced.open = true;
  await page.waitFor(() => page.$('#new-loader').textContent === 'No disponible');
  assert.deepEqual(profile('dd'), ['No disponible', 'No disponible']);
  assert.equal(pkg.value, 'org.example.custom');
  assert.equal(page.$('#new-name').value, '');
  assert.equal(posts(page, '/projects').length, 0);
});

test('first visit, clarification and reopening use the same identity and version without an agent or generated files', async (t) => {
  const page = await loadPage(server, {overrides: {'/api/projects': []}, settle: false});
  t.after(() => page.close());
  await page.waitFor(() => !page.hidden('#view-new'));
  assert.equal(page.$('#new-advanced').open, false);
  assert.ok(page.$('#new-name').required && !page.$('#new-name').closest('details'));
  assert.ok(page.$('#new-id').readOnly && !page.$('#new-id').closest('details'));
  assert.deepEqual(page.$$('#new-advanced input').map(n => n.id), ['new-package']);
  assert.ok(!page.$('#new-package').required);
  assert.ok(!page.calls.some(c => c.path === '/api/doctor'));
  delete page.overrides['/api/projects'];
  const name = 'Luz de Luna', idea = 'Un zorro que brilla bajo la luna', extra = 'Que también baile cuando llueva.';
  page.$('#new-idea').value = idea;
  submit(page);
  assert.equal(page.doc.activeElement.id, 'new-name');
  assert.equal(posts(page, '/projects').length, 0);
  enterName(page, name);
  submit(page); submit(page);
  await page.waitFor(() => activeIdea(page, name, idea), 'the first idea');
  assert.deepEqual(posts(page, '/preview').map(c => c.body), [{name}]);
  assert.deepEqual(posts(page, '/projects').map(c => c.body), [{name, idea, preview_id: 'luz_de_luna'}]);
  const pid = page.$('.proj.active').dataset.pid;
  assert.equal(pid, 'luz_de_luna');
  const p = await project(pid);
  assert.equal(p.spec.package, 'local.blockminion.luz_de_luna');
  assert.equal(p.name, name);
  assert.equal(p.spec_pending, true);
  assert.equal(page.$('.tab.active').dataset.tab, 'chat');
  assert.ok(page.$('.proj.active').textContent.includes('v' + p.version));
  assert.deepEqual(messages(page), [idea]);
  await page.idle();
  let finishList;
  page.overrides['/api/projects'] = () => new Promise(resolve => { finishList = resolve; });
  page.$('#chat-text').value = extra;
  page.click(page.$('#chat-save')); page.click(page.$('#chat-save'));
  await page.waitFor(() => messages(page).includes(extra) && finishList, 'the clarification');
  assert.ok(page.$('#idea-next button').disabled);
  delete page.overrides['/api/projects'];
  finishList([p]);
  await page.waitFor(() => !page.$('#idea-next button').disabled, 'the completed refresh');
  assert.equal(posts(page, '/answer').length, 1);
  assert.ok(!posts(page, '/chat-send').length && !posts(page, '/dispatch').length && !posts(page, '/generate').length && !posts(page, '/approve').length);
  assert.equal(existsSync(p.root), false);

  const reopened = await loadPage(server);
  t.after(() => reopened.close());
  await reopened.eval('openProject("quiet")');
  reopened.click(reopened.$('#nav-toggle'));
  assert.equal(reopened.$('#nav-toggle').getAttribute('aria-expanded'), 'true');
  reopened.click(reopened.$(`.proj[data-pid="${pid}"]`));
  await reopened.waitFor(() => messages(reopened).includes(extra));
  assert.equal(reopened.$('#nav-toggle').getAttribute('aria-expanded'), 'false');
  assert.deepEqual(messages(reopened), [idea, extra]);
  assert.equal(reopened.$('#p-name').textContent, p.name);
  assert.ok(reopened.$('#p-id').textContent.includes('v' + p.version));
  assert.ok(!posts(reopened, '/dispatch').length);
  const path = '/api/project/' + pid + '/chat-send';
  reopened.overrides[path] = {started: true};
  assert.equal(posts(reopened, '/chat-send').length, 0);
  reopened.click(reopened.$('#idea-next button'));
  await reopened.waitFor(() => posts(reopened, '/chat-send').length);
  assert.ok(reopened.hidden('#dlg'));
  assert.deepEqual(posts(reopened, '/chat-send').map(({body}) => [body.task, body.provider]), [[pid + ':SPEC', 'claude-code']]);
  assert.equal(posts(reopened, '/dispatch').length, 0);
  assert.equal((await project(pid)).spec_state, 'DRAFT');
  assert.equal(existsSync(p.root), false);
});

test('failed saves keep typed text and late responses cannot replace another conversation', async (t) => {
  const page = await loadPage(server);
  t.after(() => page.close());
  page.click(page.$('#nav-new'));
  const name = 'Starlight', idea = 'An enchanted telescope';
  enterName(page, name);
  page.$('#new-idea').value = idea;
  page.overrides['/api/projects'] = () => { throw new Error('Offline'); };
  submit(page);
  await page.waitFor(() => page.$('#new-error').textContent.includes('Offline'));
  assert.equal(page.$('#new-idea').value, idea);
  assert.ok(!page.$('#new-send').disabled);
  delete page.overrides['/api/projects'];
  submit(page);
  await page.waitFor(() => activeIdea(page, name, idea));
  const pid = page.$('.proj.active').dataset.pid;
  page.overrides['/api/project/' + pid + '/answer'] = () => { throw new Error('Connection failed'); };
  page.$('#chat-text').value = 'With night vision';
  page.click(page.$('#chat-save'));
  await page.waitFor(() => page.toasts().includes('Connection failed'));
  assert.equal(page.$('#chat-text').value, 'With night vision');
  // A polling refresh can overlap the manual one. Release every waiter together.
  let finish, requested = false;
  const delayed = new Promise(resolve => { finish = resolve; });
  const chat = '/api/project/' + pid + '/chat';
  page.overrides[chat] = () => { requested = true; return delayed; };
  let late;
  try {
    late = page.eval(`chatRefresh("${pid}")`);
    await page.waitFor(() => requested, 'the delayed chat request');
    await page.eval('openProject("quiet")');
    assert.equal(page.$('#chat-text').value, '');
  } finally {
    delete page.overrides[chat];
    finish({messages: [{role: 'user', text: 'stale'}]});
  }
  await late;
  assert.ok(!messages(page).includes('stale'));
  await page.eval(`openProject("${pid}")`);
  assert.equal(page.$('#chat-text').value, 'With night vision');
  assert.deepEqual(page.popups, []);
});

test('only an invalid name marks the input, and editing it clears the error', async t => {
  const page = await loadPage(server);
  t.after(() => page.close());
  page.click(page.$('#nav-new'));
  const field = page.$('#new-name');
  enterName(page, 'a'.repeat(81));
  await page.waitFor(() => /1–80/.test(page.$('#new-error').textContent));
  assert.equal(field.getAttribute('aria-invalid'), 'true');
  page.overrides['/api/projects/preview'] = () => { throw new Error('Offline'); };
  enterName(page, 'Lighthouse');
  assert.equal(field.hasAttribute('aria-invalid'), false);
  await page.waitFor(() => page.$('#new-error').textContent === 'Offline');
  assert.equal(field.hasAttribute('aria-invalid'), false);
  assert.equal(posts(page, '/projects').length, 0);
});

test('server preview debounces input, ignores a late response and keeps a custom package across names', async t => {
  const page = await loadPage(server);
  t.after(() => page.close());
  page.click(page.$('#nav-new'));
  const preview = '/api/projects/preview';
  let finish;
  page.overrides[preview] = () => new Promise(resolve => { finish = resolve; });
  enterName(page, 'Q'); enterName(page, 'Qu'); enterName(page, 'Quiet');
  await page.waitFor(() => finish, 'the first preview request');
  assert.deepEqual(posts(page, '/preview').map(c => c.body), [{name: 'Quiet'}]);
  delete page.overrides[preview];
  enterName(page, '¡🦊!');
  await page.waitFor(() => /^mod_[0-9a-f]{8}$/.test(page.$('#new-id').value), 'an ID for a non-ASCII name');
  const id = page.$('#new-id').value;
  finish({id: 'quiet_2', package: 'local.blockminion.quiet_2'});
  await page.idle();
  assert.equal(page.$('#new-id').value, id);
  assert.equal(page.$('#new-package').placeholder, 'local.blockminion.' + id);
  assert.equal(posts(page, '/projects').length, 0);
  page.$('#new-advanced').open = true;
  page.$('#new-package').value = 'com.invalid.Name';
  const name = 'Quiet', idea = 'items: opal';
  page.$('#new-idea').value = idea;
  enterName(page, name);
  await page.waitFor(() => page.$('#new-id').value === 'quiet_2', 'avoid an existing ID');
  assert.equal(page.$('#new-package').value, 'com.invalid.Name');
  assert.equal(page.$('#new-package').placeholder, 'local.blockminion.quiet_2');
  submit(page);
  await page.waitFor(() => /Java package/.test(page.$('#new-error').textContent));
  assert.equal(page.$('#new-idea').value, idea);
  assert.equal(page.$('#new-name').value, name);
  const override = 'com.example.quiet';
  page.$('#new-package').value = override;
  submit(page);
  await page.waitFor(() => activeIdea(page, name, idea));
  assert.deepEqual(posts(page, '/projects').at(-1).body, {name, idea, preview_id: 'quiet_2', package: override});
  const p = await project('quiet_2');
  assert.equal(p.spec.package, override);
  assert.ok(p.spec_pending && !p.spec.features.length, 'the package override still uses conversational SPEC');
  assert.ok(!posts(page, '/dispatch').length && !posts(page, '/generate').length);
});

test('an ID taken after preview needs a second explicit submit and namesakes remain distinguishable', async t => {
  const a = await loadPage(server), b = await loadPage(server);
  t.after(async () => { await a.close(); await b.close(); });
  const name = 'Echo Stones', idea = 'Stones that replay sounds';
  for (const page of [a, b]) {
    page.click(page.$('#nav-new'));
    enterName(page, name);
    page.$('#new-idea').value = idea;
    await page.waitFor(() => page.$('#new-id').value === 'echo_stones');
  }
  submit(a);
  await a.waitFor(() => activeIdea(a, name, idea));
  submit(b);
  await b.waitFor(() => b.$('#new-error').textContent.includes('echo_stones_2'));
  assert.equal(b.$('#new-id').value, 'echo_stones_2');
  assert.equal(b.$('#new-idea').value, idea);
  assert.equal(b.$('#new-name').value, name);
  assert.equal(posts(b, '/projects').length, 1);
  assert.ok(!b.hidden('#view-new'));
  submit(b);
  await b.waitFor(() => activeIdea(b, name, idea) && b.$('.proj.active').dataset.pid === 'echo_stones_2');
  assert.deepEqual(posts(b, '/projects').map(c => c.body.preview_id), ['echo_stones', 'echo_stones_2']);
  for (const id of ['echo_stones', 'echo_stones_2']) {
    const row = b.$(`.proj[data-pid="${id}"]`);
    assert.equal(row.querySelector('.pname').textContent, name);
    assert.equal(row.querySelector('.project-id').textContent, id);
  }
});

test('a clarification to an approved draft needs confirmation, and the interpreter question survives refresh', async (t) => {
  const page = await loadPage(server);
  t.after(() => page.close());
  await page.eval('openProject("draft")');
  assert.equal((await project('draft')).spec_state, 'APPROVED');
  const extra = 'Let one gem glow';
  page.$('#chat-text').value = extra;
  page.click(page.$('#chat-save'));
  await page.waitFor(() => !page.hidden('#dlg'));
  page.click(page.$('#dlg-actions button'));
  await page.waitFor(() => !page.$('#chat-save').disabled);
  assert.equal(posts(page, '/answer').length, 0);
  assert.equal(page.$('#chat-text').value, extra);
  page.click(page.$('#chat-save'));
  await page.waitFor(() => !page.hidden('#dlg'));
  page.click(page.$('#dlg-actions .primary'));
  await page.waitFor(() => messages(page).includes(extra) && !page.$('#chat-save').disabled);
  const draft = await project('draft');
  assert.equal(draft.spec_state, 'DRAFT');
  assert.equal(draft.spec_pending, true);
  assert.equal(posts(page, '/answer').length, 1);
  assert.ok(!posts(page, '/dispatch').length && !posts(page, '/generate').length);

  // Simulate an interpreter response without invoking a provider.
  draft.spec_pending = false;
  draft.tasks.find(t => t.id === 'draft:SPEC').state = 'WAITING_USER';
  const question = 'Which gem should glow?';
  draft.spec.questions = [question];
  page.overrides['/api/project/draft'] = draft;
  page.overrides['/api/project/draft/chat'] = {messages: [{role: 'user', text: extra}, {role: 'interpreter', text: question}]};
  const ta = page.$('#chat-text');
  ta.focus(); ta.value = 'Opal';
  await page.eval('refreshProject("draft")');
  assert.equal(ta.value, 'Opal');
  assert.equal(page.$('#chat-messages .interpreter .chat-text').textContent, question);
  assert.equal(page.$('#idea-next button'), null);
  assert.ok(!page.$('#chat-send').disabled);
});

test('approval and Autopilot both use the revision shown before any budget dialog', async (t) => {
  const page = await loadPage(server);
  t.after(() => page.close());
  const draft = await project('draft');
  draft.guidance.steps = [{who: 'user', action: 'approve', label: 'Review draft'}];
  draft.spec_state = 'DRAFT';
  draft.spec_pending = false;
  draft.spec_revision = 'displayed';
  page.overrides['/api/project/draft'] = draft;
  // Reject both approvals in the mock. The test cannot start an Autopilot session.
  page.overrides['/api/project/draft/approve'] = () => { throw new Error('Draft changed'); };
  await page.eval('openProject("draft")');
  page.click(page.$('.tab[data-tab="activity"]'));
  page.click(page.$('#now-steps button.primary'));
  await page.waitFor(() => page.toasts().includes('Draft changed'));
  page.click(page.$('#now-steps button.secondary'));
  await page.waitFor(() => !page.hidden('#dlg'));
  assert.match(page.$('#dlg-body').textContent, /Claude Code/);
  page.eval('lastProject.spec_revision = "replaced"; runtimeId = "gemini-cli"');
  page.click(page.$('#dlg-actions .primary'));
  await page.waitFor(() => posts(page, '/approve').length === 2);
  assert.deepEqual(posts(page, '/approve').map(c => c.body), [
    {spec_revision: 'displayed'},
    {spec_revision: 'displayed', autopilot: true, provider: 'claude-code', max_runs: 5, max_cost_usd: 5},
  ]);
  assert.ok(!posts(page, '/dispatch').length && !posts(page, '/generate').length);
});
