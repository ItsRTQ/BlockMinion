import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

let server, page, seed, draft;
const path = '/api/project/quiet';
const posts = op => page.calls.filter(c => c.method === 'POST' && c.path === path + '/' + op);
const view = {matched:true, revision:'gear-review', stat:'durability', draft:true, ambiguous:true, rows:[
  {label:'Alien Shield', id:'alien_shield', before:672, after:806, custom:true},
  {label:'Moon Shield', id:'moon_shield', before:672, after:806, custom:true},
  {label:'Custom Shield', id:'custom_shield', before:null, after:null}
]};
const show = async project => {
  page.overrides[path] = project;
  await page.eval('openProject("quiet",true)');
  await page.idle();
};
const send = text => {
  page.$('#chat-text').value = text;
  page.click(page.$('#chat-send'));
};
const confirm = () => page.click(page.$('#dlg-actions .primary'));
const comparison = () => page.waitFor(() => !page.hidden('#dlg') && page.$('.gear-row'), 'gear comparison');
test.before(async () => { server = await startServer(); });
test.beforeEach(async () => {
  page = await loadPage(server);
  seed = await page.eval('api("/api/project/quiet")');
  draft = {...seed, version:'1.0.1', update:{key:'workspace',base_version:'1.0.0',version:'1.0.1',base_revision:'stable', revision:'draft'}};
  page.overrides[path + '/chat'] = {messages:[],pending_revision:'current'};
  page.overrides[path + '/gear-preview'] = view;
  page.overrides[path + '/gear-apply'] = {changes:[]};
  page.overrides[path + '/chat-send'] = {started:true};
});
test.afterEach(async () => { if (page) await page.close(); });
test.after(() => server?.stop());

test('ambiguous chat targets require an exact selection, cancel preserves text, no paid calls', async () => {
  await show(draft);
  assert.ok(!page.hidden('#gear-edit'));
  const text = 'Increase the durability of the shield by 20%';
  send(text);
  await comparison();
  assert.equal(page.$$('.gear-row input:checked').length, 0);
  assert.ok(page.$('.gear-row input[value="custom_shield"]').disabled);
  assert.ok(page.$('#dlg-actions .primary').disabled);
  assert.match(page.$('#dlg-body').textContent, /672 → 806/);
  page.click(page.$('#dlg-actions .secondary'));
  await page.idle();
  assert.equal(page.$('#chat-text').value, text);
  assert.equal(posts('gear-apply').length, 0);
  page.eval('setLanguage("es")');
  send(text);
  await comparison();
  assert.match(page.$('#dlg-title').textContent, /Durabilidad/);
  page.$('.gear-row input[value="moon_shield"]').click();
  assert.match(page.$('#dlg-body').textContent, /consumen durabilidad/);
  assert.equal(page.$('#dlg-actions .primary').disabled, false);
  confirm();
  await page.idle();
  assert.deepEqual(posts('gear-apply').map(call => call.body), [
    {text, ids:['moon_shield'], revision:'gear-review', confirmed:true}
  ]);
  assert.equal(posts('chat-send').length, 0);
  assert.equal(page.$('#chat-text').value, '');
  assert.deepEqual(page.popups, []);
});

test('Edit gear opens a local comparison, selects available rows and names unaffected siblings', async () => {
  page.overrides[path + '/gear-preview'] = {...view, ambiguous:false, stat:'damage', rows:[
    {label:'Ruby Sword', id:'ruby_sword', before:7.5, after:9.5, shared:['ruby_axe']},
    {label:'Ruby Axe', id:'ruby_axe', before:10.5, after:12.5, shared:['ruby_sword']}
  ]};
  await show(draft);
  page.click(page.$('#gear-edit'));
  await page.waitFor(() => !page.hidden('#dlg'), 'gear request');
  page.$('#dlg-f-0').value = 'Increase all tools damage by 2';
  confirm();
  await comparison();
  assert.equal(page.$$('.gear-row input:checked').length, 2);
  page.$('.gear-row input[value="ruby_axe"]').click();
  assert.match(page.$('#dlg-body').textContent, /unchanged.*@ruby_axe/);
  confirm();
  await page.idle();
  assert.deepEqual(posts('gear-apply')[0].body.ids, ['ruby_sword']);
  assert.equal(posts('chat-send').length, 0);
});

test('local requests survive unsupported text, failed calls and cancellation without replacing chat', async () => {
  await show(draft);
  const edit = async () => {
    page.click(page.$('#gear-edit'));
    await page.waitFor(() => !page.hidden('#dlg') && page.$('#dlg-f-0'), 'gear request');
    return page.$('#dlg-f-0');
  };
  const original = 'My other chat draft';
  page.$('#chat-text').value = original;
  (await edit()).value = 'Something complicated';
  page.overrides[path + '/gear-preview'] = {matched:false};
  confirm();
  await page.idle();
  const retry = await edit();
  assert.equal(retry.value, 'Something complicated');
  const text = 'Increase the durability of all shields by 20%';
  retry.value = text;
  page.overrides[path + '/gear-preview'] = () => { throw new Error('offline'); };
  confirm();
  await page.idle();
  assert.equal((await edit()).value, text);
  page.overrides[path + '/gear-preview'] = view;
  confirm();
  await comparison();
  page.click(page.$('#dlg-actions .secondary'));
  await page.idle();
  assert.equal((await edit()).value, text);
  page.click(page.$('#dlg-actions .secondary'));
  assert.equal(page.$('#chat-text').value, original);
  await show({...draft, update:{...draft.update, key:'other'}});
  assert.notEqual((await edit()).value, text);
  assert.equal(posts('chat-send').length, 0);
  assert.equal(posts('gear-apply').length, 0);
});

test('stable version requires a separate draft and fresh review before any gear edit', async () => {
  const gate = {enabled:true,reason:'NONE'};
  const stable = {...seed, version:'1.0.0', status:'BUILD_PASSED_GAME_UNTESTED', update:{next_version:'1.0.1'},
    release:{version:'1.0.0', revision:'stable', artifact_sha256:'a'.repeat(64), package:gate, test:gate}};
  page.overrides[path + '/gear-preview'] = {...view,draft:false,revision:'original'};
  page.overrides[path + '/start-update'] = () => {
    page.overrides[path] = draft;
    page.overrides[path + '/gear-preview'] = {...view,ambiguous:false};
    return {};
  };
  await show(stable);
  const text = 'Increase all shields durability by 20%';
  send(text);
  await page.waitFor(() => !page.hidden('#dlg'), 'start draft');
  assert.match(page.$('#dlg-body').textContent, /separate copy/);
  assert.equal(posts('start-update').length, 0);
  confirm();
  await comparison();
  assert.equal(posts('gear-preview').length, 2);
  assert.equal(posts('gear-apply').length, 0);
  confirm();
  await page.idle();
  assert.deepEqual(posts('gear-apply')[0].body, {
    text, revision:'gear-review', ids:['alien_shield','moon_shield'], confirmed:true
  });
  assert.equal(posts('chat-send').length, 0);
});

test('unsupported gear does not create a new draft or hide current stats', async () => {
  const gate = {enabled:true,reason:'NONE'};
  page.overrides[path + '/gear-preview'] = {...view, draft:false, rows:[view.rows[2]]};
  await show({...seed, version:'1.0.0', status:'BUILD_PASSED_GAME_UNTESTED', update:{next_version:'1.0.1'},
    release:{version:'1.0.0', revision:'stable', artifact_sha256:'a'.repeat(64), package:gate, test:gate}});
  send('Increase @custom_shield durability by 20%');
  await comparison();
  assert.match(page.$('#dlg-body').textContent, /Needs review/);
  assert.equal(page.$('#dlg-actions .primary').textContent, 'Close');
  confirm();
  await page.idle();
  assert.equal(posts('start-update').length, 0);
  assert.equal(posts('gear-apply').length, 0);
  assert.equal(posts('chat-send').length, 0);
});

test('mixed requests continue to the coordinator without committing a local change', async () => {
  await show(draft);
  page.overrides[path + '/gear-preview'] = {matched:false};
  const text = 'Increase the damage of the sword by 1 and add a new color';
  send(text);
  await page.idle();
  assert.equal(posts('gear-preview').length, 1);
  assert.equal(posts('chat-send')[0].body.text, text);
  assert.equal(posts('gear-apply').length, 0);
});
