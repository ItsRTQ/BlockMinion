import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

const project = '/api/project/infect';
const turn = 'infect:CHAT:1';
const steps = Array.from({length: 9}, (_, i) => ({step:i + 1, action:'change', card:'runner', text:'Part ' + (i + 1)}));
const offer = {provider:'claude-code', revision:'first', max_runs:12};
const plan = {turn, steps, result:'Acid pools', run:offer, launch:{mode:'direct', revision:'plan-v1'}};
const started = {started:true, project:'infect', job:'orchestrate', started_at:1};

test('a reviewed plan starts once, pauses and needs another budget review to resume', async t => {
  const server = await startServer();
  t.after(() => server.stop());
  const view = {messages:[], plan, waiting_files:[]};
  const page = await loadPage(server, {overrides:{
    [project + '/chat']:view, [project + '/chat-launch']:started, [project + '/chat-resume']:started,
    [project + '/dispatch']:{}, [project + '/orchestrate']:{}
  }});
  t.after(() => page.close());
  await page.eval('openProject("infect")');
  await page.idle();
  const posts = () => page.calls.filter(c => c.method === 'POST' && c.path.startsWith(project));
  const review = async selector => {
    page.click(page.$(selector));
    await page.waitFor(() => !page.hidden('#dlg'), 'budget confirmation');
    assert.match(page.$('#dlg-body').textContent, /12 calls/);
  };
  assert.equal(page.$$('#chat-plan .plan-steps li').length, 9);
  await review('#chat-launch');
  page.click(page.$('#dlg-actions .secondary'));
  await page.idle();
  assert.equal(posts().length, 0);
  await review('#chat-launch');
  page.$('#dlg-f-0').value = '0,50';
  page.click(page.$('#dlg-actions .primary'));
  await page.waitFor(() => posts().length);
  await page.idle();
  const consent = {turn, provider:'claude-code', automatic:true, max_runs:12, max_cost_usd:0.5};
  assert.equal(posts()[0].path, project + '/chat-launch');
  assert.deepEqual(posts()[0].body, {...consent, plan_revision:'plan-v1', run_revision:'first'});
  view.plan = {...plan, launch:undefined, run:{...offer, revision:'next'}, launched:{automatic:true},
    progress:{state:'ready', busy:false, done:8, total:9, steps:steps.map(s => ({...s,
      status:s.step === 9 ? 'ready' : 'done', start:s.step === 9 ? 'infect:CHANGE:runner:9' : null}))}};
  await page.eval('chatRefresh("infect")');
  await page.idle();
  assert.equal(posts().length, 1, 'render and polling never authorize another run');
  await review('#chat-resume');
  page.$('#dlg-f-0').value = '0.50';
  page.click(page.$('#dlg-actions .primary'));
  await page.waitFor(() => posts().length > 1);
  await page.idle();
  assert.equal(posts()[1].path, project + '/chat-resume');
  assert.deepEqual(posts()[1].body, {...consent, run_revision:'next'});
  assert.equal(posts().length, 2, 'no extra worker, general Autopilot, build or game request');
  const stale = view.plan.progress.steps.at(-1);
  Object.assign(stale, {status:'stopped', start:null, stale_edit:true, can_skip:true,
    error:'The original model edit changed. Skip this step and request a new plan.'});
  view.plan.run = undefined;
  view.plan.progress.state = 'stopped';
  await page.eval('chatRefresh("infect")');
  await page.idle();
  assert.equal(page.$('#chat-resume'), null);
  assert.match(page.$('#chat-plan').textContent, /Skip this step and request a new plan/);
  assert.deepEqual(page.$$('#chat-plan .plan-run button').map(b => b.textContent), ['Skip']);
  page.click(page.$('#chat-plan .plan-run button'));
  await page.waitFor(() => !page.hidden('#dlg'), 'old edit removal confirmation');
  assert.match(page.$('#dlg-body').textContent, /newer design request stays intact/);
  page.click(page.$('#dlg-actions .secondary'));
  await page.idle();
  assert.equal(posts().length, 2);
  assert.deepEqual(page.popups, []);
});
