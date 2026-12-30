import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

let server, page, seed;
const root = '/api/project/infect';
const request = {project:'infect', job:'dispatch', id:'queued-1', queued:true, started:false, running:false,
  started_at:null, elapsed_s:0, reason_code:'memory', position:2};
const posts = path => page.calls.filter(c => c.method === 'POST' && c.path === root + path);
const click = selector => page.click(page.$(selector));
const openProject = async changes => {
  page.overrides[root] = {...seed, ...changes};
  await page.eval('openProject("infect", true)');
};

test.before(async () => {
  server = await startServer();
  page = await loadPage(server, {overrides:{'/api/doctor':{}}});
  seed = await page.eval('api("/api/project/infect")');
});
test.after(async () => {
  if (page) await page.close();
  if (server) await server.stop();
});
test.beforeEach(async () => {
  await page.idle();
  page.calls.length = 0;
  page.eval('setLanguage("en")');
  for (const path of Object.keys(page.overrides)) if (path !== '/api/doctor') delete page.overrides[path];
  // Always intercept work requests, even if an assertion fails.
  for (const path of ['/dispatch','/chat-send','/cancel-job','/request-build','/build-bg','/request-client','/decide','/run-client'])
    page.overrides[root + path] = {};
});

test('Minions in action saves independently of model drafts and restores the last value on failure', async () => {
  await openProject({});
  page.$('#chat-text').value = 'Keep my draft';
  click('#project-settings');
  const select = page.$('#env-minions');
  await page.waitFor(() => !select.disabled, 'minion limit');
  assert.equal(select.value, '1');
  const model = page.$('#env-model');
  model.value = 'Unsaved model'; model.oninput();
  select.value = '3'; await select.onchange();
  assert.match(page.$('#minion-note').textContent, /Saved/);
  assert.equal(model.value, 'Unsaved model');
  assert.deepEqual(page.calls.filter(c => c.method === 'POST').map(c => c.body), [{minion_limit:3}]);
  await page.$('#env-back').onclick();
  assert.equal(page.$('#chat-text').value, 'Keep my draft');
  page.$('#chat-text').value = '';
  select.value = '2';
  click('#project-settings');
  await page.waitFor(() => select.value === '3', 'saved limit after reopening Settings');
  assert.equal(model.value, 'Unsaved model');
  select.value = ''; await select.onchange();
  assert.equal(select.value, '3');
  assert.match(page.$('#minion-note').textContent, /Could not save/);
  page.eval('setLanguage("es")');
  assert.match(select.selectedOptions[0].textContent, /3 agentes/);
  assert.match(page.$('#minion-help').textContent, /dos llamadas de pago/);
  assert.match(page.$('#minion-note').textContent, /No se pudo guardar/);
  await page.$('#env-back').onclick();
});

test('budget review explains overlapping charges before consent in both languages', async () => {
  for (const [lang, warning] of [['en', /two paid calls/], ['es', /dos llamadas de pago/]]) {
    page.eval(`setLanguage("${lang}")`);
    for (const limit of [1, 2, undefined]) {
      const result = page.eval(`askAutopilotBudget(5, 4, "OK", ${limit})`);
      await page.waitFor(() => !page.hidden('#dlg'), 'budget dialog');
      assert.equal(warning.test(page.$('#dlg-body').textContent), limit !== 1);
      click('#dlg-actions .secondary');
      assert.equal(await result, null);
    }
  }
  assert.equal(page.calls.filter(c => c.method === 'POST').length, 0);
});

test('a live pair shows both roles in the project, sidebar and Activity', async () => {
  const job = {job:'orchestrate', id:'together', running:true, paired:true, pair_reserved:true,
    name:'Crystal', step:{role:'designer', target:{tab:'activity'}}, elapsed_s:4};
  await openProject({dispatching:true, job});
  page.overrides['/api/activity'] = {projects:{infect:job}, recent:[]};
  await page.eval('Activity.poll()');
  click('#activity-pill');
  for (const selector of ['#now-busy-text', '#activity-panel', '#activity-pill', '.proj[data-pid="infect"] .pwork'])
    assert.match(page.$(selector).textContent, /Coder \+ Designer/);
  page.eval('setLanguage("es")');
  assert.match(page.$('#activity-panel').textContent, /Programador \+ Diseñador/);
  click('#activity-pill');
  page.overrides['/api/activity'] = {projects:{}, recent:[]};
  await page.eval('Activity.poll()');
});

test('queued chat shows why it waits, cancels the exact request and resumes only on a click', async () => {
  const task = 'infect:CHAT:5';
  const chat = {messages:[], pending_revision:'chat-v1'};
  page.overrides[root + '/chat'] = chat;
  page.overrides[root + '/chat-send'] = () => {
    Object.assign(chat, {pending_turn:task, pending_state:'READY', messages:[{id:1, role:'user', text:'Add a shield'}]});
    page.overrides[root] = {...seed, dispatching:true, job:request};
    return {...request, task, saved:true};
  };
  page.overrides[root + '/cancel-job'] = () => { page.overrides[root] = seed; return {cancelled:true}; };
  await openProject({});
  page.$('#chat-text').value = 'Add a shield';
  await page.eval('submitChat()');
  assert.equal(posts('/chat-send').length, 1);
  assert.equal(page.$('#chat-text').value, '');
  assert.match(page.$('#p-status').textContent, /Queued.*#2/);
  assert.match(page.$('#release-reason').textContent, /memory/);
  assert.doesNotMatch(page.$('#chat-warning').textContent, /uncertain/);
  assert.ok(page.$('#chat-send').disabled && !page.$('#chat-ask'));
  assert.equal(page.$('#chat-messages .thinking'), null);
  click('#project-next button');
  assert.equal(page.$('.tab.active').dataset.tab, 'activity');
  assert.equal(page.$('#now-steps').children.length, 0);
  page.eval('setLanguage("es")');
  assert.match(page.$('#now-busy-text').textContent, /Tarea del agente.*memoria/);
  assert.match(page.$('#now-busy button').textContent, /Cancelar/);
  click('#now-busy button');
  await page.waitFor(() => page.hidden('#now-busy') && page.$('#chat-ask:enabled'), 'explicit resume');
  assert.deepEqual(posts('/cancel-job')[0].body, {id:request.id});
  assert.equal(posts('/chat-send').length, 1);
  assert.equal(posts('/dispatch').length, 0);
  page.overrides[root + '/chat-send'] = {started:true, saved:true};
  click('#chat-ask'); await page.idle();
  assert.equal(posts('/chat-send').length, 2);
  assert.equal(posts('/chat-send')[1].body.task, task);
});

test('a waiting game job has no running timer or result and cancellation cannot inherit an older completion', async () => {
  const job = {...request, job:'run-client', name:'Cyan moon', reason_code:'slot', step:{target:{tab:'activity'}}};
  await openProject({dispatching:true, job});
  assert.equal(page.hidden('#now-job'), true);
  assert.ok(page.$('#test-mod').disabled);
  assert.match(page.$('#test-mod').textContent, /Queued/);
  page.overrides['/api/activity'] = {projects:{infect:job}, recent:[]};
  await page.eval('Activity.poll()');
  assert.match(page.$('#activity-pill').textContent, /Cyan moon.*Queued/);
  assert.match(page.$('.proj[data-pid="infect"] .pwork').textContent, /Queued/);
  click('#activity-pill');
  assert.match(page.$('#activity-panel').textContent, /QUEUED.*#2.*Minecraft launch.*another project/);
  assert.match(page.$('#now-busy-text').textContent, /Minecraft launch.*another project/);
  assert.doesNotMatch(page.$('#activity-panel').textContent, /\d+s|RUNNING|FAILED|FINISHED/);
  page.eval('setLanguage("es")');
  assert.match(page.$('#activity-panel').textContent, /EN COLA.*#2.*Inicio de Minecraft.*otro proyecto/);
  assert.match(page.$('#now-busy-text').textContent, /Inicio de Minecraft.*otro proyecto/);
  click('#activity-pill');
  page.$('#toast').textContent = 'unchanged';
  page.overrides['/api/activity'] = {projects:{}, recent:[{...job, id:'older', state:'done', queued:false, finished_at:2}]};
  await page.eval('Activity.poll()');
  assert.equal(page.$('#toast').textContent, 'unchanged');
  assert.equal(posts('/run-client').length, 0);
});

test('a queued build offers a separate Test approval only for the same completed job', async () => {
  const gate = reason => ({reason, enabled:reason === 'NONE'});
  const release = {version:'1.0.0', test:gate('STALE'), package:gate('STALE'),
    build:{...gate('NONE'), rebuild:true, revision:'source', review:{root:'test', java:'test', gradle:'test'}}};
  const build = {...request, job:'build'};
  const generated = {...seed, tasks:[], version:release.version, release, status:'SOURCE_GENERATED_UNVERIFIED'};
  const approval = {id:'permit', kind:'execute_gradle_build', description:'Check project and toolchain.', state:'PENDING', current:true};
  page.overrides[root + '/request-build'] = approval;
  page.overrides[root + '/decide'] = init => ({id:JSON.parse(init.body).approval_id, status:'GRANT'});
  page.overrides[root + '/request-client'] = {id:'game', kind:'run_minecraft_client', description:'Separate permission'};
  page.overrides[root + '/build-bg'] = () => {
    page.overrides[root] = {...generated, job:build, dispatching:true};
    return build;
  };
  for (const id of ['another-job', build.id]) {
    await openProject(generated);
    const artifact_sha256 = 'a'.repeat(64);
    const job = {job:'build', id, queued:false, running:false, started_at:251,
      result:{status:'BUILD_PASS', exit_code:0, evidence:{artifact_sha256}}};
    page.overrides[root + '/job'] = () => {
      page.overrides[root] = {...seed, job, version:release.version, status:'BUILD_PASSED_GAME_UNTESTED',
        release:{version:release.version, revision:'verified', artifact_sha256, test:gate('NONE'), package:gate('NONE')}};
      return job;
    };
    const action = page.eval('runPrimary(lastProject)');
    await page.waitFor(() => !page.hidden('#dlg'), 'build review');
    click('#dlg-actions .primary');
    await page.waitFor(() => page.$('#now-busy button'), 'queued build');
    assert.match(page.$('#now-busy-text').textContent, /Build.*memory/);
    assert.equal(posts('/request-client').length, 0);
    if (id === build.id) {
      await page.waitFor(() => posts('/request-client').length && !page.hidden('#dlg'), 'separate game review');
      click('#dlg-actions .secondary');
    }
    await action;
    assert.equal(posts('/request-client').length, id === build.id ? 1 : 0);
    assert.equal(posts('/run-client').length, 0);
  }
});
