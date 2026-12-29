import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

const project = '/api/project/infect';
const provider = 'antigravity-cli';
const turn = 'infect:CHAT:1';
const steps = Array.from({length:9}, (_, i) => ({step:i + 1, action:'feature', title:'Shield part ' + (i + 1)}));
const offer = {provider, revision:'first', max_runs:9, coding:true, bounded:true};
const started = {started:true, project:'infect', job:'orchestrate', started_at:1};
const reviewed = {execution:'reviewed', coding:'reviewed', design:'reviewed', actions:['change','feature','modify_model'], attachments:false};

test('the capability report controls review, includes actionable preflight failures and denies unknown providers', async t => {
  const server = await startServer();
  t.after(() => server.stop());
  const settings = {provider, capabilities:{[provider]:{...reviewed}}};
  const plan = {turn, steps, result:'Shield', launch:{mode:'coding', revision:'plan-v1'}, run:offer};
  const page = await loadPage(server, {overrides:{'/api/settings':settings, [project + '/chat']:{messages:[], plan}}});
  t.after(() => page.close());
  const refresh = async () => {
    await page.eval('api("/api/settings").then(useRuntime)');
    await page.eval('chatRefresh("infect")');
    await page.idle();
  };
  await page.eval('openProject("infect")');
  await page.idle();
  assert.equal(page.$('#chat-launch').disabled, false);
  assert.match(page.$('#chat-plan').textContent, /9 Antigravity runs/);
  assert.equal(page.eval('canDispatch("infect:FEATURE:shield")'), false);
  assert.equal(page.eval('acceptsFiles()'), false);
  settings.capabilities[provider].coding = 'none';
  await refresh();
  assert.equal(page.$('#chat-launch').disabled, true);
  settings.provider = 'unknown-cli';
  await refresh();
  assert.equal(page.$('#chat-launch').disabled, true);
  assert.equal(page.$('#chat-send').disabled, true);
  assert.equal(page.eval('canDispatch("infect:CHAT:1")'), false);
  settings.provider = provider;
  settings.capabilities[provider] = reviewed;
  delete plan.run;
  for (const [reason, note] of [
    ['mixed', /separate plans/], ['unavailable', /CLI is unavailable/], ['source_changed', /outside BlockMinion/],
    ['source_unsafe', /trusted backup/], ['source_sensitive', /private data/], ['source_limit', /size limit/]
  ]) {
    plan.launch = {mode:'blocked', reason};
    await refresh();
    assert.equal(page.$('#chat-launch').disabled, true);
    assert.match(page.$('#chat-plan').textContent, note);
  }
  delete plan.launch;
  plan.launched = {automatic:true};
  plan.progress = {state:'ready', done:0, total:9, steps:[]};
  plan.resume_blocked = 'unavailable';
  await refresh();
  assert.equal(page.$('#chat-resume'), null);
  assert.match(page.$('#chat-plan').textContent, /CLI is unavailable/);
  const language = page.$('#language-projects');
  language.value = 'es';
  language.dispatchEvent(new page.w.Event('change', {bubbles:true}));
  await page.idle();
  assert.match(page.$('#chat-plan').textContent, /No se detecta la CLI/);
  assert.equal(page.calls.some(c => c.method === 'POST' && c.path.startsWith(project)), false);
});

test('one click approves only the displayed Antigravity plan and requires fresh consent to resume', async t => {
  const server = await startServer();
  t.after(() => server.stop());
  const view = {messages:[], designer_cost:{runs:1, avg_usd:8}, plan:{turn, steps, result:'Alien Shield',
    launch:{mode:'coding', revision:'plan-v1'}, run:offer}};
  const page = await loadPage(server, {overrides:{
    '/api/settings':{provider}, [project + '/chat']:view, [project + '/chat-launch']:started,
    [project + '/chat-resume']:started, [project + '/chat-stop']:{stop_requested:true}
  }});
  t.after(() => page.close());
  await page.eval('openProject("infect")');
  await page.idle();
  const posts = () => page.calls.filter(c => c.method === 'POST' && c.path.startsWith(project));
  const refresh = async () => { await page.eval('chatRefresh("infect")'); await page.idle(); };
  assert.equal(page.$$('#chat-plan .plan-steps li').length, 9);
  assert.equal(page.$('#chat-launch').textContent, 'Launch plan');
  const text = page.$('#chat-plan').textContent;
  for (const detail of [/Google/, /Java/, /JSON/, /paths/, /quota/, /charges/, /9 Antigravity runs/]) assert.match(text, detail);
  assert.doesNotMatch(text, /\$|Fabric hooks|threshold|Average design/);
  assert.equal(posts().length, 0);
  page.eval('useRuntime({provider:"claude-code"})');
  page.click(page.$('#chat-launch'));
  await page.idle();
  assert.equal(posts().length, 0, 'provider mismatch blocks a stale launch');
  await page.eval('api("/api/settings").then(useRuntime)');
  await refresh();
  page.click(page.$('#chat-launch'));
  await page.idle();
  assert.equal(page.hidden('#dlg'), true);
  const consent = {turn, provider, automatic:true, bounded:true, share_source:true};
  assert.equal(posts().length, 1);
  assert.equal(posts()[0].path, project + '/chat-launch');
  assert.deepEqual(posts()[0].body, {...consent, max_runs:9, plan_revision:'plan-v1', run_revision:'first'});
  view.plan = {turn, steps, launched:{automatic:true},
    progress:{state:'running', busy:true, done:1, total:9, steps:steps.map(s => ({...s,
      status:s.step === 1 ? 'done' : 'running'}))}};
  const original = JSON.parse(page.eval('JSON.stringify(lastProject)'));
  const job = {running:true, job:'orchestrate', run_revision:'first'};
  page.overrides[project] = {...original, dispatching:true, job};
  await refresh();
  assert.match(page.$('#chat-plan').textContent, /1 of 9 steps complete/);
  job.stop_requested = true;
  page.click(page.$('#chat-stop'));
  await page.idle();
  assert.equal(posts()[1].path, project + '/chat-stop');
  assert.deepEqual(posts()[1].body, {run_revision:'first'});
  assert.equal(page.$('#chat-stop'), null);
  assert.match(page.$('#chat-plan').textContent, /Stopping after this step/);
  delete page.overrides[project];
  view.plan.run = {...offer, revision:'next', max_runs:8};
  Object.assign(view.plan.progress, {state:'ready', busy:false});
  await refresh();
  assert.equal(posts().length, 2);
  assert.match(page.$('#chat-plan').textContent, /8 Antigravity runs/);
  page.click(page.$('#chat-resume'));
  await page.idle();
  assert.equal(posts()[2].path, project + '/chat-resume');
  assert.deepEqual(posts()[2].body, {...consent, max_runs:8, run_revision:'next'});
  assert.deepEqual(page.popups, []);
});

test('special permissions show only for the requested retry, escape the reason, and can be paused without a call', async t => {
  const server = await startServer();
  t.after(() => server.stop());
  const settings = {provider, capabilities:{[provider]:{...reviewed, fabric_hooks:true}}};
  const run = {...offer, fabric_hooks:true, step:7, retry:true, max_runs:3, revision:'retry7',
    hook_request:{side:'common', reason:'Shield blocks <img src=x> damage.'}};
  const plan = {turn, steps, result:'Alien Shield', run, launched:{automatic:true},
    progress:{state:'stopped', done:6, total:9, steps:[{step:7, status:'stopped', error:'technical', retry:'task7'}]}};
  const page = await loadPage(server, {overrides:{
    '/api/settings':settings, [project + '/chat']:{messages:[], plan}, [project + '/chat-resume']:started,
  }});
  t.after(() => page.close());
  await page.eval('openProject("infect")');
  await page.idle();
  const posts = () => page.calls.filter(c => c.method === 'POST' && c.path.startsWith(project));
  assert.equal(page.$('#chat-plan select, #chat-plan img, #chat-plan .plan-error'), null);
  assert.equal(page.$('#chat-resume').textContent, 'Allow for this step');
  const message = page.$('#coding-disclosure').textContent;
  for (const re of [/Shield part 7/, /Shield blocks <img/, /conflicts/, /crashes/, /3 Antigravity runs/, /then continue/]) assert.match(message, re);
  page.click(page.$('#chat-plan .actions .secondary'));
  await page.idle();
  assert.equal(page.$('#chat-resume'), null);
  assert.equal(posts().length, 0);
  page.click(page.$('#chat-plan .actions .secondary'));
  const language = page.$('#language-projects');
  language.value = 'es';
  language.dispatchEvent(new page.w.Event('change', {bubbles:true}));
  assert.equal(page.$('#chat-resume').textContent, 'Permitir para este paso');
  assert.match(page.$('#coding-disclosure').textContent, /conflictos/);
  page.click(page.$('#chat-resume'));
  await page.idle();
  assert.equal(posts().length, 1);
  assert.deepEqual(posts()[0].body, {turn, provider, automatic:true, bounded:true, share_source:true,
    max_runs:3, run_revision:'retry7', hook_side:'common'});
  run.hook_request.side = 'invalid';
  await page.eval('chatRefresh("infect")');
  assert.equal(page.$('#chat-resume'), null);
  delete run.hook_request;
  run.revision = 'new-retry';
  await page.eval('chatRefresh("infect")');
  page.click(page.$('#chat-resume'));
  await page.idle();
  assert.equal(posts().length, 2);
  assert.equal('hook_side' in posts()[1].body, false);
  assert.equal(page.hidden('#dlg'), true);
});
