import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

const root = '/api/project/infect';
const gate = {enabled:true, reason:'NONE'};
const release = {version:'1.0.0', revision:'current', artifact_sha256:'a'.repeat(64), test:gate, package:gate};

test('Installation kit is optional, localized and bound to the reviewed release', async t => {
  const server = await startServer();
  t.after(() => server.stop());
  const page = await loadPage(server);
  try {
    const project = await page.eval('api("/api/project/infect")');
    const show = async changes => {
      page.overrides[root] = {...project, version:release.version, status:'BUILD_PASSED_GAME_UNTESTED', release, ...changes};
      await page.eval('openProject("infect", true)');
    };
    await show({release:{...release, package:{enabled:false,reason:'STALE'}}});
    const button = page.$('#package-bundle');
    assert.ok(button.disabled);
    await show();
    page.eval('setLanguage("es")');
    assert.match(button.getAttribute('aria-label'), /Kit de instalación/);
    const {w} = page, original = w.fetch, requests = [], downloads = [];
    w.fetch = async (url, init) => {
      if (url !== root + '/package-bundle') return original(url, init);
      requests.push(init);
      return new Response(new Uint8Array([80, 75, 3, 4]), {headers:{
        'Content-Type':'application/zip', 'Content-Disposition':'attachment; filename="infect-1.0.0.zip"'
      }});
    };
    w.URL.createObjectURL = () => 'blob:local';
    w.URL.revokeObjectURL = () => {};
    w.HTMLAnchorElement.prototype.click = function () { downloads.push(this.download); };
    const open = async () => {
      page.click(button);
      await page.waitFor(() => !page.hidden('#dlg'));
    };
    await open();
    assert.match(page.$('#dlg-title').textContent, /Kit de instalación.*1.0.0/);
    assert.match(page.$('#dlg-body').textContent, /sin verificar/);
    page.click(page.$('#dlg-actions .secondary'));
    await page.waitFor(() => !button.disabled);
    assert.equal(requests.length, 0);
    await open();
    page.click(page.$('#dlg-actions .primary'));
    await page.waitFor(() => downloads.length);
    assert.deepEqual(downloads, ['infect-1.0.0.zip']);
    assert.equal(requests.length, 1);
    assert.equal(requests[0].headers.Authorization, 'Bearer ' + server.token);
    assert.deepEqual(JSON.parse(requests[0].body), {version:release.version, revision:'current', language:'es'});
    assert.equal(page.calls.filter(c => c.method === 'POST').length, 0);
    assert.equal(page.popups.length, 0);
  } finally { await page.close(); }
});