import test from 'node:test';
import assert from 'node:assert/strict';
import {writeFileSync} from 'node:fs';
import path from 'node:path';
import {startServer, loadPage} from './harness.mjs';

test('adopted blocks appear once in Items with only map and chat actions', async t => {
  const server = await startServer();
  t.after(() => server.stop());
  writeFileSync(path.join(server.home, 'projects/infect/src/main/java/NewBlock.java'), `
    Registry.register(BuiltInRegistries.ITEM, id("moon_block"), item);
    Registry.register(BuiltInRegistries.BLOCK, id("moon_block"), block);
  `);
  const page = await loadPage(server);
  t.after(() => page.close());
  await page.eval('openProject("infect")'); await page.idle();
  page.click(page.$('.tab[data-tab="features"]'));
  page.click(page.$('.subtab[data-sub="made"]'));
  page.click(page.$('#made-scan'));
  const found = '#made-found [data-id="moon_block"]';
  await page.waitFor(() => page.$(found), 'discovered block');
  page.click(page.$(found + ' button.primary'));
  await page.idle();
  page.click(page.$('.subtab[data-sub="items"]'));
  const search = page.$('#features-search');
  const reads = () => page.calls.filter(c => c.path.endsWith('/features')).length;
  const before = reads();
  search.value = 'moon_block'; search.oninput();
  const selector = '#features-list .feature[data-id="moon_block"]';
  await page.waitFor(() => page.$(selector), 'adopted block in Items');
  await page.idle();
  assert.equal(reads(), before);
  assert.equal(page.$$(selector).length, 1);
  assert.equal(page.$('#made-list [data-id="moon_block"]'), null);
  assert.equal(page.$(selector + ' .fk').textContent, 'block');
  assert.equal(page.$(selector + ' .fname').draggable, true);
  const actions = [...page.$$(selector + ' button')];
  assert.deepEqual(actions.map(b => b.textContent), ['Show on the map', 'Send to chat']);
  page.click(actions[1]); await page.idle();
  assert.equal(page.$('#chat-text').value, '@moon_block ');
});

test('late Features responses cannot append duplicate results or retarget another project', async t => {
  const server = await startServer();
  t.after(() => server.stop());
  const page = await loadPage(server);
  t.after(() => page.close());
  await page.eval('openProject("infect")');
  const pending = page.eval(`(async () => {
    const original = api;
    api = url => new Promise(resolve => {
      if (url.endsWith('/made')) window.releaseMade = () => resolve({entries: [], ignored: []});
      else window.releaseItems = () => resolve([{identifier: "old_item", label: "Old", kind: "item", made: true}]);
    });
    const tasks = [renderMade(lastProject), window.oldItems = renderFeatures(lastProject)];
    api = original;
    await Promise.all(tasks);
  })()`);
  await page.eval('renderFeatures(lastProject)');
  page.w.releaseItems();
  await page.w.oldItems;
  assert.equal(page.$('#features-list [data-id="old_item"]'), null);
  await page.eval('openProject("quiet")');
  const scan = page.$('#made-scan').onclick;
  page.w.releaseMade();
  await pending;
  assert.equal(page.$('#made-scan').onclick, scan);
  assert.equal(page.$('#features-list [data-id="old_item"]'), null);
});
