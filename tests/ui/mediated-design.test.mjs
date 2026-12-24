import test from 'node:test';
import assert from 'node:assert/strict';
import {loadPage, startServer} from './harness.mjs';

// The seeded project supplies read-only content. All requests that could create,
// requeue or dispatch a task are intercepted here. No CLI or MCP runs in these tests.
let server, page, seed, project, settings;
const root = '/api/project/quiet';
const task = (id, extra = {}) => ({id: 'quiet:' + id, role: 'designer', state: 'READY', title: 'Ruby sword',
  design_mediated: true, design_revision: 'shown-' + id, ...extra});
const posts = path => page.calls.filter(c => c.method === 'POST' && c.path.endsWith(path));
const dialog = () => page.waitFor(() => !page.hidden('#dlg'), 'design review');
const click = selector => page.click(page.$(selector));
const button = (root, label) => [...root.querySelectorAll('button')].find(b => b.textContent === label);
const open = async () => {
  await page.eval('api("/api/settings").then(useRuntime)');
  await page.eval('openProject("quiet", true)');
};
test.before(async () => {
  server = await startServer();
  seed = await (await fetch(server.base + root, {headers: {Authorization: 'Bearer ' + server.token}})).json();
  page = await loadPage(server, {overrides: {
    '/api/projects': [seed],
    [root + '/dispatch']: {started: true}, [root + '/orchestrate']: {}, [root + '/chat-launch']: {},
    [root + '/item3d']: {}, [root + '/animate']: {}, [root + '/block3d']: {}, [root + '/armor3d-design']: {},
    [root + '/proj3d']: {},
  }});
});
test.after(async () => { if (page) await page.close(); server?.stop(); });
test.beforeEach(async () => {
  await page.idle();
  page.eval('setLanguage("en")');
  settings = {provider: 'gemini-cli', planning_only: ['gemini-cli', 'antigravity-cli'], designer_model: 'design-example',
    dispatch_blocked: {}, design_available: true, available: {'gemini-cli': true, 'antigravity-cli': true}};
  project = {...seed, tasks: [], guidance: {...seed.guidance, stage: 'model', steps: []}};
  page.overrides['/api/settings'] = settings;
  page.overrides[root] = project;
  page.overrides[root + '/dispatch'] = {started: true};
  page.calls.length = 0;
});

test('a saved model stays pending until the provider, model and four-call review is accepted', async () => {
  const model = task('MODEL:runner');
  project.tasks = [model];
  project.guidance.steps = [{action: 'dispatch', who: 'agent', label: 'Design runner', payload: {task: model.id}}];
  await open();
  for (const section of ['#project-next', '#now-steps', '#task-list']) {
    assert.equal(page.$$(section + ' [data-design-task]').length, 1, section);
  }
  assert.equal(posts('/dispatch').length, 0);
  click('#project-next [data-design-task]'); await dialog();
  assert.match(page.$('#dlg-body').textContent, /Gemini CLI · design-example.*Up to 4 calls.*cost is unknown/);
  assert.match(page.$('#dlg-body').textContent, /cannot access files, the shell or MCP tools directly/);
  click('#dlg-actions .secondary'); await page.idle();
  assert.equal(posts('').length, 0);
  page.eval('setLanguage("es")');
  click('.tab[data-tab="activity"]'); click('#now-steps [data-design-task]'); await dialog();
  assert.match(page.$('#dlg-body').textContent, /hasta 4 llamadas.*coste es desconocido/);
  assert.equal(page.$('#dlg-actions .primary').textContent, 'Iniciar diseño');
  click('#dlg-actions .primary'); await page.idle();
  assert.deepEqual(posts('/dispatch').map(c => c.body), [
    {task: model.id, provider: 'gemini-cli', designer_model: 'design-example', design_rounds: 4, design_revision: model.design_revision},
  ]);
});

test('Antigravity retries the same failed task only after approval and reports the rejection', async () => {
  settings.provider = 'antigravity-cli'; settings.designer_model = null;
  const model = task('BLOCK3D:ruby_lamp:2', {state: 'FAILED', last_error: 'Missing face'});
  project.tasks = [model];
  const retry = '/api/task/' + encodeURIComponent(model.id) + '/requeue';
  page.overrides[retry] = () => { model.state = 'READY'; model.version = 2; return {state: model.state}; };
  page.overrides[root + '/dispatch'] = () => { throw new Error('Model changed during review'); };
  await open();
  assert.match(page.$('#now-steps').textContent, /Missing face/);
  click('#tabs-more'); click('.tab[data-tab="tasks"]');
  click('#task-list [data-design-task]'); await dialog();
  assert.match(page.$('#dlg-body').textContent, /Antigravity CLI · Provider default model/);
  assert.equal(posts('').length, 0);
  click('#dlg-actions .primary'); await page.idle();
  assert.deepEqual(posts('').map(c => c.path), [retry, root + '/dispatch']);
  assert.equal(posts('/requeue')[0].body.design_revision, model.design_revision);
  assert.deepEqual(posts('/dispatch')[0].body, {provider: 'antigravity-cli', task: model.id, designer_model: null, design_rounds: 4, design_revision: model.design_revision});
  assert.match(page.toasts(), /Model changed during review/);
  assert.equal(page.$('#task-list [data-design-task]').dataset.designTask, model.id);
});

test('only the exact supported designer tasks receive a control and indirect dispatch stays blocked', async () => {
  const allowed = ['MODEL:runner', 'ITEM3D:gem:2', 'BLOCK3D:stone', 'ARMOR3D:steel', 'PROJ3D:arrow', 'ANIMATE:mob:runner:3'];
  project.tasks = [...allowed.map(id => task(id)),
    task('MODEL:wrong', {role: 'coder'}), task('PROJ3D:disabled', {design_mediated: false}), task('MODEL:no_digest', {design_revision: null}),
    task('ANIMATE:item:player', {design_mediated: false}), task('ANIMATE:mob:wait', {state: 'BACKLOG'}),
    task('MODEL:done', {state: 'DONE'}), task('ITEM3DWIRE:gem'), task('SPRITES:gem'), task('ARMOR:steel')];
  await open();
  assert.deepEqual(page.$$('#task-list [data-design-task]').map(b => b.dataset.designTask), allowed.map(id => 'quiet:' + id));
  assert.equal(button(page.$('#task-list'), 'Run agent'), undefined);
  for (const [path, payload] of [['dispatch', {task: 'quiet:MODEL:runner'}],
    ['dispatch', {task: 'quiet:MODEL:runner', designer_model: null, design_rounds: 4, design_revision: 'other'}],
    ['dispatch', {task: 'quiet:ITEM3DWIRE:gem', designer_model: null, design_rounds: 4}],
    ['orchestrate', {}], ['chat-launch', {turn: 'quiet:CHAT:1'}]]) {
    await assert.rejects(page.eval(`api("${root}/${path}",${JSON.stringify(payload)})`), /another provider/);
  }
  assert.equal(posts('').length, 0);
  settings.dispatch_blocked['gemini-cli'] = 'configuration';
  await open();
  assert.equal(page.$$('[data-design-task]').length, 0);
});

test('saving an item asks separately, declining and reopening never enqueue a duplicate', async () => {
  const item = task('ITEM3D:ruby_steel_sword');
  page.overrides[root + '/item3d'] = () => { project.tasks.push(item); return {task: item.id}; };
  const row = () => page.$$('#features-list .feature').find(n => n.querySelector('.fid')?.textContent === 'quiet:ruby_steel_sword');
  await open();
  click('.tab[data-tab="features"]'); click('.subtab[data-sub="items"]');
  page.click(button(row(), 'Make it 3D')); await dialog();
  page.$('#dlg textarea').value = 'A green hilt';
  page.click(button(page.$('#dlg'), 'Save request'));
  await page.waitFor(() => !page.hidden('#dlg') && page.$('#dlg-body').textContent.includes('Request saved.'));
  assert.deepEqual(posts('/item3d').map(c => c.body), [{item: 'ruby_steel_sword', notes: 'A green hilt'}]);
  assert.equal(posts('/dispatch').length, 0);
  click('#dlg-actions .secondary'); await page.idle();
  page.click(button(row(), 'Saved 3D request')); await dialog();
  assert.match(page.$('#dlg-body').textContent, /Gemini CLI/);
  click('#dlg-actions .secondary'); await page.idle();
  assert.equal(posts('/item3d').length, 1);
  assert.equal(posts('/dispatch').length, 0);
});

test('a saved Antigravity design cannot be run after switching to Claude', async () => {
  settings.provider = 'claude-code';
  const model = task('MODEL:cyborg_alien', {design_provider:'antigravity-cli'});
  project.tasks = [model];
  await open();
  assert.match(page.$('#task-list').textContent,/Return to Antigravity CLI/);
  assert.equal(page.$('#task-list button'),null);
  assert.equal(posts('/dispatch').length,0);
});

test('a provider change in another window cannot silently reroute a design', async () => {
  project.tasks = [task('ARMOR3D:ruby_steel')];
  await open();
  settings.provider = 'claude-code';
  click('#project-next [data-design-task]'); await page.idle();
  assert.match(page.toasts(), /provider or design changed/);
  assert.ok(page.hidden('#dlg'));
  assert.equal(posts('').length, 0);
});

test('missing Node, MCP or CLI leads to settings before any requeue or paid approval', async () => {
  project.tasks = [task('ARMOR3D:steel', {state: 'FAILED'})];
  await open();
  for (const missingNode of [true, false]) {
    settings.design_available = !missingNode;
    settings.available['gemini-cli'] = missingNode;
    click('#project-next [data-design-task]'); await dialog();
    assert.match(page.$('#dlg-body').textContent, missingNode ? /Node.js.*Blockbench MCP/ : /Gemini CLI was not detected/);
    assert.equal(page.$('#dlg-actions .primary').textContent, 'Open settings');
    click('#dlg-actions .secondary'); await page.idle();
  }
  assert.equal(posts('').length, 0);
});

test('a changed design brief blocks submission even if the visible task version stays the same', async () => {
  project.tasks = [task('MODEL:runner', {version: 1})];
  await open();
  click('#project-next [data-design-task]'); await dialog();
  page.eval('lastProject.tasks[0].design_revision = "new-feedback"');
  click('#dlg-actions .primary'); await page.idle();
  assert.match(page.toasts(), /design changed/);
  assert.equal(posts('').length, 0);
});

test('a requeue cannot silently substitute the design revision returned by a refresh', async () => {
  const old = task('MODEL:runner', {state: 'FAILED'});
  project.tasks = [old];
  page.overrides['/api/task/' + encodeURIComponent(old.id) + '/requeue'] = () => {
    project.tasks = [{...old, state: 'READY', design_revision: 'other-feedback'}];
    return {state: 'READY'};
  };
  await open();
  click('#project-next [data-design-task]'); await dialog();
  click('#dlg-actions .primary'); await page.idle();
  assert.equal(posts('/requeue')[0].body.design_revision, old.design_revision);
  assert.equal(posts('/dispatch').length, 0);
  assert.match(page.toasts(), /design changed/);
});

test('a failed animation can be replaced with a fresh model and new motion without duplicating an active request', async () => {
  const old = task('ANIMATE:item:ruby', {state: 'FAILED'}), next = task('ANIMATE:item:ruby:2');
  project.tasks = [old];
  page.overrides[root + '/animate'] = () => {
    project.tasks = [{...old, state: 'CANCELLED'}, next];
    return {task: next.id};
  };
  await open();
  click('.tab[data-tab="features"]'); click('.subtab[data-sub="items"]');
  const panel = () => page.$('.animate-panel[data-target="item:ruby"]');
  panel().open = true;
  assert.match(panel().textContent, /Retry uses the original request.*current model/);
  assert.ok(button(panel(), 'Retry 3D design'));
  panel().querySelector('.anim-name').value = 'shine';
  panel().querySelector('.anim-what').value = 'Glow green';
  panel().querySelector('.anim-when').value = 'idle';
  page.click(button(panel(), 'Save replacement')); await dialog();
  const body = posts('/animate')[0].body;
  assert.equal(body.replace_task, old.id);
  assert.equal(body.design_revision, old.design_revision);
  assert.equal(body.anims[0].what, 'Glow green');
  click('#dlg-actions .secondary'); await page.idle();
  assert.equal(posts('/dispatch').length + posts('/requeue').length, 0);
  assert.equal(panel().querySelector('[data-design-task]').dataset.designTask, next.id);
  assert.equal(panel().querySelector('.anim-rows'), null);
  page.eval('void saveDesign(lastProject, "ANIMATE:item:ruby", "animate", {})');
  await dialog(); click('#dlg-actions .secondary'); await page.idle();
  assert.equal(posts('/animate').length, 1);
});

for (const provider of ['gemini-cli','antigravity-cli']) {
  test(provider + ' reviews a texture plan, cancel costs nothing, incompatible steps are blocked', async () => {
    settings.provider = provider;
    const model = task('MODEL:cyborg_alien', {title:'Generic model',design_provider:provider});
    project.gallery = [{mob:'cyborg_alien',identifier:'cyborg_alien',label:'Alien',task:model.id,previews:[],
      feedback:[{task:model.id,scope:'skin',design_provider:provider,skin_revision:'original',text:'Green skin only'}]}];
    project.tasks = [model];
    const plan = {turn:'quiet:CHAT:1', steps:[{step:1,action:'modify_model', target:'cyborg_alien',text:'Green skin only'}],
      launch:{mode:'mediated',revision:'reviewed'}};
    page.overrides[root + '/chat'] = {messages:[],plan};
    page.overrides[root + '/chat-launch'] = {first:model.id};
    await open();
    assert.equal(page.$('#chat-launch').disabled, false);
    assert.equal(page.$('#chat-launch').parentNode.querySelector('p'), null);
    click('#chat-launch'); await dialog();
    assert.deepEqual(posts('/chat-launch')[0].body, {turn:plan.turn, provider, plan_revision:'reviewed'});
    assert.match(page.$('#dlg-body').textContent,/Texture only · cyborg_alien[\s\S]*Green skin only[\s\S]*4 calls/);
    assert.ok(page.$('#dlg-body').textContent.includes(project.name));
    click('#dlg-actions button:not(.primary)'); await page.idle();
    assert.equal(posts('/dispatch').length, 0);
    plan.steps.push({step:2,action:'change'});
    plan.launch = {mode:'blocked',reason:'unsupported'};
    await page.eval('chatRefresh("quiet")');
    assert.ok(page.$('#chat-launch').disabled);
    assert.match(page.$('#chat-plan').textContent,/cannot run/);
    delete page.overrides[root + '/chat'];
  });
}
