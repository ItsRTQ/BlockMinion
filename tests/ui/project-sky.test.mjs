import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

test('the background reuses the active map and grows without moving existing stars', async t => {
  const server = await startServer();
  t.after(() => server.stop());
  const data = {cards:[], edges:[]};
  const card = (id,kind='item',status='generated') => ({id, title:id, kind, status});
  const page = await loadPage(server, {overrides:{
    '/api/project/infect/map':data, '/api/project/quiet/map':data
  }});
  t.after(() => page.close());
  await page.eval('openProject("infect")');
  const sky = page.$('#project-sky');
  const stars = () => [...sky.querySelectorAll('circle')];
  const snapshot = () => stars().map(node => node.outerHTML);
  const refresh = () => page.eval('renderMap(lastProject)');
  assert.equal(sky.closest('[aria-hidden=true]').className,'hud-bg');
  assert.equal(sky.getAttribute('focusable'),'false');
  assert.equal(stars().length,0);
  data.cards.push(card('shield'),card('shield'),card('torch','vanilla'),card('__tab','tab'),
    card('boss','mob','planned'),card('shard','material','verified'));
  const cursor = page.calls.length;
  await refresh();
  assert.deepEqual(page.calls.slice(cursor).map(c=>c.path),['/api/project/infect/map']);
  assert.equal(stars().length,2);
  assert.equal(sky.querySelectorAll('line').length,1);
  assert.equal(sky.textContent.trim(),'');
  assert.equal(page.eval('mapState.index.cards.size'),4);
  const first = stars()[0], original = snapshot();
  await refresh();
  assert.equal(stars()[0],first);
  data.cards.push(...Array.from({length:49},(_,i) => card('feature_'+i)));
  await refresh();
  assert.deepEqual(snapshot().slice(0,2),original);
  assert.equal(stars().length,36);
  assert.equal(sky.querySelectorAll('line').length,35);
  data.cards.length = 6;
  await refresh();
  assert.deepEqual(snapshot(),original);

  // Delay one map response until a different project has fully opened.
  const delayed = page.eval(`(async () => {
    const original = api;
    api = () => new Promise(resolve => { window.finishOldMap = () => resolve({cards:[],edges:[]}); });
    const pending = renderMap(lastProject);
    api = original;
    await pending;
  })()`);
  await page.eval('openProject("quiet")');
  const other = snapshot();
  assert.equal(other.length,2);
  assert.notDeepEqual(other,original);
  page.w.finishOldMap();
  await delayed;
  assert.deepEqual(snapshot(),other);
  assert.equal(page.eval('mapState.pid'),'quiet');
  // A stale caller must not invalidate a newer project's in-flight render.
  const newer = page.eval(`(async () => {
    const original = api;
    api = () => new Promise(resolve => { window.finishNewMap = () => resolve({
      cards:[{id:'gem',title:'Gem',kind:'item',status:'generated'}],edges:[]}); });
    const pending = renderMap(lastProject);
    api = original;
    await pending;
  })()`);
  await page.eval('renderMap({id:"infect"})');
  page.w.finishNewMap();
  await newer;
  assert.equal(stars().length,1);
  const updated = snapshot();
  page.click(page.$('#project-settings'));
  assert.equal(stars().length,0);
  await page.idle();
  page.click(page.$('#env-back'));
  await page.idle();
  assert.deepEqual(snapshot(),updated);
  page.click(page.$('#nav-new'));
  assert.equal(stars().length,0);
  assert.ok(!page.calls.some(call => call.method === 'POST'));
});
