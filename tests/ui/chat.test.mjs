import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

let server, page;
test.before(async () => { server = await startServer(); });
test.beforeEach(async () => {
  page = await loadPage(server, {overrides:{
    '/api/project/infect/chat-send': {started:true},
    '/api/project/infect/dispatch': {started:true}
  }});
  await page.eval('openProject("infect")'); await page.idle();
});
test.afterEach(async () => { if (page) await page.close(); });
test.after(() => server?.stop());
const posts = (path) => page.calls.filter((c) => c.method === 'POST' && c.path.endsWith(path));
const btnOf = (root, label) => [...root.querySelectorAll('button')].find((b) => b.textContent.trim() === label);

test('restricted providers preserve waiting attachments and require a deliberate text-only send', async () => {
  const root = '/api/project/infect';
  const provider = 'antigravity-cli';
  page.overrides['/api/settings'] = {provider, planning_only:[provider]};
  page.overrides[root + '/chat'] = {messages:[],waiting_files:[{id:'att-7',name:'sample.txt',kind:'text',path:'attachments/att-7.txt'}],pending_revision:'current'};
  await page.eval('api("/api/settings").then(useRuntime)'); await page.eval('openProject("infect")');
  assert.ok(page.hidden('#chat-attach'));
  assert.match(page.$('#chat-consent').textContent, /Files stay local/);
  assert.equal(page.$('#chat-send').textContent, 'Send text only');
  await page.eval('chatAttach([new File(["secret"],"never.txt")])');
  assert.equal(posts('/chat-attach').length,0);
  page.$('#chat-text').value = 'use text';
  page.click(page.$('#chat-send')); await page.idle();
  const body = posts('/chat-send').at(-1).body;
  assert.deepEqual([body.provider, body.text_only, body.attachments, body.revision], [provider,true,[],'current']);
  assert.ok(page.$('#chat-files .chat-file'));
});

test('network uncertainty keeps the prompt and retry id, never charges on refresh', async () => {
  const root = '/api/project/infect';
  page.overrides[root + '/chat'] = {messages:[],pending_revision:'v2'};
  page.overrides[root + '/chat-send'] = () => { throw new Error('offline'); };
  await page.eval('openProject("infect")');
  const count = posts('/chat-send').length;
  page.$('#chat-text').value = 'edit texture';
  page.click(page.$('#chat-send'));
  await page.waitFor(() => /uncertain/.test(page.$('#chat-warning').textContent));
  page.overrides[root + '/chat'].pending_revision = 'v3';
  await page.eval('chatRefresh("infect")');
  assert.equal(page.$('#chat-text').value, 'edit texture');
  assert.equal(posts('/chat-send').length,count + 1);
  page.overrides[root + '/chat-send'] = {saved:true,started:false};
  page.click(page.$('#chat-send')); await page.idle();
  assert.equal(posts('/chat-send').length,count + 2);
  assert.equal(posts('/chat-send').at(-1).body.request_id,posts('/chat-send').at(-2).body.request_id);
  assert.equal(page.$('#chat-text').value, '');
  assert.match(page.$('#chat-warning').textContent, /Saved.*uncertain/);
});
// Chat sends one explicit turn and never executes the proposed plan on its own.
test('a receipt after losing the response clears the saved text without a duplicate', async () => {
  const root = '/api/project/infect';
  page.overrides[root + '/chat-send'] = init => {
    const request = JSON.parse(init.body);
    page.overrides[root + '/chat'] = {messages:[{role:'user',text:request.text}],
      pending_revision:'advanced', last_request_id:request.request_id};
    throw new Error('response lost after persistence');
  };
  page.$('#chat-text').value = 'recolor only skin';
  page.click(page.$('#chat-send'));
  await page.waitFor(() => /Message saved/.test(page.$('#chat-warning').textContent));
  await page.eval('chatRefresh("infect")');
  assert.equal(page.$('#chat-text').value,'');
  page.click(page.$('#chat-send')); await page.idle();
  assert.equal(posts('/chat-send').length,1);
  assert.match(page.$('#chat-messages').textContent,/recolor only skin/);
});

test('Send asks once, without a dialog or automatic plan execution', async () => {
  page.overrides['/api/project/infect/dispatch'] = {started:true};
  page.overrides['/api/project/infect/chat-send'] = {started:true};
  page.overrides['/api/project/infect/chat'] = {messages: [{role:'user', text:'acid pools'}], thinking:true};
  assert.match(page.$('#chat-consent').textContent, /Coordinator.*Claude Code.*quota/);
  page.$('#chat-text').value = 'acid pools';
  page.click(page.$('#chat-send')); page.click(page.$('#chat-send'));
  await page.waitFor(() => page.$('.chat-msg.thinking'));
  assert.equal(posts('/chat-send').length, 1);
  assert.equal(posts('/chat-send')[0].body.text, 'acid pools');
  assert.match(posts('/chat-send')[0].body.request_id, /^[a-f0-9]{32}$/);
  assert.ok(page.hidden('#dlg'));
  await page.eval('openProject("quiet")'); await page.eval('openProject("infect")');
  assert.match(page.$('#chat-messages').textContent, /acid pools/);
  assert.equal(posts('/dispatch').length + posts('/chat-launch').length, 0);
  assert.equal(posts('/chat-send').length, 1);
});

test('a message acknowledged while Settings is open cannot return as a draft', async () => {
  const root = '/api/project/infect';
  let acknowledge;
  page.overrides[root + '/chat-send'] = () => new Promise(resolve => { acknowledge = resolve; });
  assert.doesNotMatch(page.$('#chat-consent').textContent,/Includes attached files/);
  page.$('#chat-text').value = 'silver horns';
  page.click(page.$('#chat-send'));
  await page.waitFor(() => !!acknowledge);
  await page.eval('openSettings()');
  page.overrides[root + '/chat'] = {messages:[{role:'user', text:'silver horns'}]};
  acknowledge({saved:true,started:true});
  await page.waitFor(() => !page.$('#chat-text').value);
  await page.eval('qs("env-back").onclick()');
  await page.idle();
  assert.equal(page.$('#chat-text').value, '');
  assert.match(page.$('#chat-messages').textContent,/silver horns/);
  assert.equal(posts('/chat-send').length, 1);
});

test('the conversation exposes the proposed plan; Launch runs it and dispatches the first task', async () => {
  page.overrides['/api/project/infect/chat'] = {messages: [{id: 1, role: 'user', text: 'pools'}, {id: 2, role: 'coordinator', text: 'An acid pool for 5 seconds. Launch when ready.'}],
    plan: {turn: 'infect:CHAT:1', result: 'Runner spit leaves acid pools.', steps: [{step: 1, action: 'change', card: 'runner', text: 'acid pool entity, 5 s, 1 dmg/s'}], problems: [], launched: null}, thinking: false, designer_cost: {runs: 2, avg_usd: 1.2}};
  page.overrides['/api/project/infect/chat-launch'] = {applied: [{step: 1, action: 'change', tasks: ['infect:CHANGE:runner:1']}], skipped: [], first: 'infect:CHANGE:runner:1'};
  await page.eval('chatRefresh("infect")'); await page.waitFor(() => /Runner spit leaves acid pools/.test(page.$('#chat-plan').textContent), 'the plan');
  assert.match(page.$('#chat-plan').textContent, /1 step · Code 1/);
  page.click(btnOf(page.$('#chat-plan'), 'Launch')); await page.waitFor(() => posts('/chat-launch').length === 1, 'launch');
  assert.deepEqual(posts('/chat-launch')[0].body, {turn: 'infect:CHAT:1', provider:'claude-code'});
  await page.waitFor(() => posts('/dispatch').some((r) => r.body.task === 'infect:CHANGE:runner:1'), 'first task dispatched');
});

test('a research step shows as a researcher run, and the step that uses it says which sheet its worker is given', async () => {
  page.overrides['/api/project/infect/chat'] = {messages: [{id: 1, role: 'user', text: 'make it 3D'}, {id: 2, role: 'coordinator', text: 'I added a research step first.'}],
    plan: {result: 'A 3D runner claw.', steps: [{step: 1, action: 'research', text: 'the shape of the claw and how it opens'}, {step: 2, action: 'make_3d', kind: 'item', target: 'claw', text: 'like the sheet', references: [1]}], problems: [], launched: null}, thinking: false, designer_cost: {runs: 0}};
  await page.eval('chatRefresh("infect")'); await page.waitFor(() => /A 3D runner claw/.test(page.$('#chat-plan').textContent), 'the plan');
  const text = page.$('#chat-plan').textContent;
  assert.match(text, /2 steps · Design 1 · Research 1/); assert.match(text, /Research ·/);
  assert.match(text, /The worker is given the reference sheet of step 1/);
});

test('the navbar sits under the header; the stages and Now live in Activity; generated projects open in chat', async () => {
  const head = page.$('#view-project .project-head'); assert.equal(head.nextElementSibling.id, 'tabs', 'tabs right after the header');
  assert.ok(page.$('#tab-activity #stepper') && page.$('#tab-activity #now'), 'stages and Now inside Activity');
  assert.equal(page.$('.brand-name').textContent, 'BlockMinion');
  await page.eval('openProject("quiet")'); await page.idle();   // generated: chat
  assert.equal(page.$('.tab.active').dataset.tab, 'chat');
});

test('tools stay reachable and chat edits survive a poll, a language switch and changing projects', async () => {
  await page.eval('openProject("infect", true)');
  const editor = page.$('#chat-text');
  editor.value = 'Rename the runner'; editor.setSelectionRange(4, 8);
  page.click(page.$('#tabs-more'));
  assert.deepEqual(page.$$('#advanced-tabs button').map(b => b.dataset.tab), ['map', 'features', 'verify', 'tasks']);
  page.key(page.$('#tabs-more'), 'Escape');
  assert.ok(page.hidden('#advanced-tabs'));
  await page.eval('refreshProject("infect", true)');
  page.eval('setLanguage("es")');
  assert.match(page.$('#test-mod').textContent, /Compilar/); // generated, no verified JAR
  assert.equal(page.$('#package-mod').textContent.trim(), 'Empaquetar');
  assert.equal(page.$('#chat-send').textContent, 'Enviar');
  assert.equal(page.$('#chat-text').value, editor.value);
  await page.eval('openProject("quiet")');
  assert.equal(editor.value, '');
  await page.eval('openProject("infect")');
  assert.equal(editor.value, 'Rename the runner');
  assert.deepEqual([editor.selectionStart, editor.selectionEnd], [4, 8]);
  editor.value = ''; page.eval('setLanguage("en")');
});

test('planning-only providers can retry a stopped turn but cannot launch the existing plan', async () => {
  const settings = {provider: 'gemini-cli', planning_only: ['gemini-cli'], dispatch_blocked: {}};
  const tid = 'infect:CHAT:7', retry = '/api/task/' + encodeURIComponent(tid) + '/requeue';
  page.overrides['/api/settings'] = settings;
  page.overrides[retry] = {state: 'READY'};
  page.overrides['/api/project/infect/chat'] = {messages: [], thinking: false, pending_turn: tid, pending_state: 'FAILED',
    plan: {result: 'Earlier plan', steps: [{step: 1, action: 'change', card: 'runner'}]}};
  await page.eval('api("/api/settings").then(useRuntime)'); await page.eval('openProject("infect")');
  assert.match(page.$('#chat-consent').textContent, /Gemini CLI.*Text only/);
  assert.ok(page.$('#chat-launch').disabled);
  assert.equal(page.$('#chat-ask').textContent, 'Try again');
  const count = posts('/chat-send').length;
  page.click(page.$('#chat-ask')); await page.idle();
  assert.equal(posts('/chat-send').length, count + 1);
  const {task, provider, retry: retrying} = posts('/chat-send').at(-1).body;
  assert.deepEqual([task, provider, retrying], [tid, 'gemini-cli', true]);
  assert.equal(posts(retry).length, 0);
  settings.dispatch_blocked['gemini-cli'] = 'incompatible';
  await page.eval('api("/api/settings").then(useRuntime)'); await page.eval('openProject("infect")');
  assert.ok(page.$('#chat-ask').disabled && page.$('#chat-send').disabled);
  assert.match(page.$('#chat-consent').textContent, /another provider in Settings/);
});
