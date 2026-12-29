import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

const checks = [{id:'anvil', why:['Repair can spend levels.', 'Reparar puede gastar niveles.'],
  check:['Try to repair the <axe>.', 'Intenta reparar el hacha.']}];

test('gameplay checks stay optional, localized, and scoped to the proposal', async t => {
  const server = await startServer();
  t.after(() => server.stop());
  const plan = {turn:'xp', result:'Add RPG levels.', game_design:checks,
    steps:[{step:1,action:'feature',title:'Levels',text:'Separate progression.'}]};
  const state = {plan, messages:[]};
  const page = await loadPage(server,{overrides:{'/api/project/infect/chat':state,
    '/api/project/draft/chat':{messages:[{id:7,role:'interpreter',text:'Plan',meta:{game_design:checks}}]}}});
  t.after(() => page.close());
  await page.eval('openProject("infect")'); await page.idle();
  const fold = () => page.$('#chat-plan .gameplay-checks');
  assert.equal(fold().open,false);
  assert.match(fold().textContent,/Repair can spend levels.*Try to repair the <axe>/);
  assert.equal(fold().querySelector('axe'),null);
  assert.ok(!fold().contains(page.$('#chat-launch')));
  fold().querySelector('summary').click();
  await page.eval('chatRefresh("infect")');
  assert.ok(fold().open);
  page.eval('setLanguage("es")');
  assert.match(fold().textContent,/Reparar puede gastar niveles.*Intenta reparar el hacha/);
  state.review = {revision:'v2',candidate:{...plan,turn:'v2',game_design:[]}};
  await page.eval('chatRefresh("infect")');
  assert.ok(fold().closest('.plan-compare'));
  assert.equal(page.$('#chat-plan').querySelectorAll('.gameplay-checks').length,1);
  await page.eval('openProject("draft")'); await page.idle();
  assert.match(page.$('#chat-messages .gameplay-checks').textContent,/Intenta reparar el hacha/);
  assert.equal(page.calls.filter(c => c.method==='POST').length,0);
});
