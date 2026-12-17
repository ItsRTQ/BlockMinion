import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

test('Minions in action persists across Environment visits and restores the saved value after a failed save', async (t) => {
  const server = await startServer();
  t.after(() => server.stop());
  const page = await loadPage(server, {overrides: {'/api/doctor': {}}});
  t.after(() => page.close());
  const select = page.$('#env-minions');
  page.click(page.$('#nav-env'));
  await page.waitFor(() => !select.disabled);
  assert.equal(select.value, '1');
  select.value = '3';
  await select.onchange();
  assert.match(page.$('#minion-note').textContent, /Saved/);
  select.value = '2';
  page.click(page.$('#nav-env'));
  await page.waitFor(() => select.value === '3');
  select.value = '';
  await select.onchange();
  assert.equal(select.value, '3');
  assert.match(page.$('#minion-note').textContent, /Could not save/);
});

test('queued work shows why it waits and cancellation targets that job only', async (t) => {
  const server = await startServer();
  t.after(() => server.stop());
  const page = await loadPage(server);
  t.after(() => page.close());
  const project = await page.eval('api("/api/project/infect")');
  const job = {id: 'waiting-job', job: 'dispatch', queued: true, running: false, reason: 'Waiting for more available memory.'};
  page.overrides['/api/project/infect'] = {...project, dispatching: true, job};
  page.overrides['/api/project/infect/cancel-job'] = () => {
    delete page.overrides['/api/project/infect'];
    return {cancelled: true};
  };
  await page.eval('openProject("infect")');
  page.click(page.$('[data-tab="activity"]'));
  assert.match(page.$('#now-busy').textContent, /Queued .*memory/);
  assert.equal(page.$('#now-steps').children.length, 0);
  page.click(page.$('#now-busy button'));
  await page.waitFor(() => page.hidden('#now-busy'));
  assert.equal(page.calls.find((c) => c.path.endsWith('/cancel-job')).body.id, job.id);
  assert.equal(page.calls.filter((c) => c.path.endsWith('/dispatch')).length, 0);
});

test('a cancelled chat turn waits for Resume and reuses the same task', async (t) => {
  const server = await startServer();
  t.after(() => server.stop());
  const page = await loadPage(server);
  t.after(() => page.close());
  const path = '/api/project/infect';
  const project = await page.eval('api("/api/project/infect")');
  const task = 'infect:CHAT:5';
  page.overrides[path] = {...project, dispatching: false, job: null, tasks: [...project.tasks, {id: task, state: 'READY', role: 'coordinator', title: 'Chat'}]};
  page.overrides[path + '/chat'] = {messages: [], thinking: true, pending_turn: task};
  page.overrides[path + '/dispatch'] = {started: true};
  await page.eval('openProject("infect")');
  assert.match(page.$('#chat-messages').textContent, /paused/);
  assert.equal(page.$('#chat-messages .thinking'), null);
  assert.equal(page.calls.some((c) => c.path.endsWith('/dispatch')), false);
  page.click(page.$('#chat-messages button'));
  await page.waitFor(() => page.calls.some((c) => c.path.endsWith('/dispatch')));
  assert.equal(page.calls.find((c) => c.path.endsWith('/dispatch')).body.task, task);
});
