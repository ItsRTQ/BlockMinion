import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

let server, page;
const root = '/api/project/infect';
const posts = () => page.calls.filter(c => c.method === 'POST' && c.path.startsWith(root));
test.before(async () => { server = await startServer(); });
test.afterEach(async () => { await page?.close(); });
test.after(() => server?.stop());

async function review(provider, blocker = '') {
  const card = 'add_lunar_ink_recipe';
  const plan = {turn:'infect:CHAT:3', result:'Untrusted summary', steps:[{step:1,action:'remove',card}],
    discard_revision:'discard', removal:{provider, card, title:'Lunar ink', recipe:'lunar_ink',
      keep:['infect:scrap_ovis','minecraft:ink_sac'], delete:['recipe/lunar_ink.json'],
      edit:['advancement/recipes/shared.json'], revision:blocker ? null : 'reviewed', blocker}};
  page = await loadPage(server, {overrides:{
    '/api/settings':{provider}, [root+'/chat']:{messages:[],plan},
    [root+'/chat-remove']:() => {
      page.overrides[root+'/chat'] = {messages:[{role:'system',text:'Removed Lunar Ink.',meta:{removal:'lunar_ink'}}]};
      return {removed:'lunar_ink',card};
    }
  }});
  await page.eval('openProject("infect")');
  await page.idle();
}

test('review uses local impact, keeps IDs in details and sends only the reviewed local action', async () => {
  await review('antigravity-cli');
  const body = page.$('#removal-summary');
  assert.match(body.textContent, /Lunar Ink recipe and its recipe book unlock/);
  assert.match(body.textContent, /Scrap Ovis, Ink Sac/);
  assert.doesNotMatch(body.textContent, /Untrusted summary/);
  assert.match(body.querySelector('details').textContent, /Update · advancement\/recipes\/shared.json/);
  assert.equal(body.querySelector('details').open, false);
  assert.equal(page.$('#chat-launch').disabled, false);
  await page.eval('setLanguage("es")');
  assert.match(body.textContent, /Ingredientes que se conservan/);
  assert.equal(page.$('#chat-launch').textContent, 'Iniciar eliminación');
  const before = posts().length;
  page.click(page.$('#chat-launch'));
  await page.waitFor(() => /Se eliminó/.test(page.$('#chat-messages').textContent));
  const submitted = posts().slice(before);
  assert.deepEqual(submitted.map(c => c.path), [root+'/chat-remove']);
  assert.deepEqual(submitted[0].body, {turn:'infect:CHAT:3',revision:'reviewed'});
  assert.equal(page.$('#chat-launch'), null);
});

test('a dependency stops removal and leaves discard available even on a direct provider', async () => {
  await review('claude-code', 'dependency');
  assert.match(page.$('#removal-summary').textContent, /Another feature depends/);
  assert.equal(page.$('#chat-launch').disabled, true);
  assert.equal(page.$('#chat-plan .secondary').disabled, false);
  assert.equal(posts().filter(c => c.path.endsWith('/chat-remove')).length, 0);
});
