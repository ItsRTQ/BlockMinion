import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

// Only read seeded projects. All execution, approvals and binary downloads are simulated.
let server, page, seed;
const root = '/api/project/infect';
const selection = {version: '1.0.0', revision: 'current-source'};
const gate = reason => ({enabled: reason === 'NONE', reason});
const release = (reason = 'NONE') => ({
  ...selection, artifact_sha256: 'a'.repeat(64), test: gate(reason), package: gate(reason),
});
const posts = suffix => page.calls.filter(c => c.method === 'POST' && c.path.endsWith(suffix));
const click = selector => page.click(page.$(selector));
const dialog = () => page.waitFor(() => !page.hidden('#dlg'), 'a permission dialog');
function checkReview(description, language, action) {
  const lines = page.$$('#dlg-body .dlg-line').map(line => line.textContent);
  assert.match(lines[1], action);
  assert.ok(lines[1].includes(language === 'es' ? 'sin sandbox' : 'without a sandbox'));
  assert.equal(lines[2], language === 'es' ? 'Detalles técnicos' : 'Technical details');
  assert.deepEqual(lines.slice(3), description.split('\n'));
}
async function show(changes = {}) {
  page.overrides[root] = {...seed, version: selection.version, status: 'BUILD_PASSED_GAME_UNTESTED', release: release(), ...changes};
  await page.eval('openProject("infect", true)');
}
const step = (action, payload = {}) => ({who: 'user', label: 'Review', action, payload});
test.before(async () => {
  server = await startServer();
  const overrides = {};
  for (const name of ['request-client', 'request-build', 'request-smoke', 'request-gametest', 'request-assets', 'prepare-assets', 'decide',
    'run-client', 'package', 'gametest', 'server-smoke', 'build-bg', 'reconcile-execution', 'dispatch', 'chat-launch', 'evidence']) {
    overrides[root + '/' + name] = {};
  }
  page = await loadPage(server, {overrides});
  seed = await page.eval('api("/api/project/infect")');
});
test.after(async () => { if (page) await page.close(); if (server) server.stop(); });
test.beforeEach(async () => {
  await page.idle();
  page.calls.length = 0;
  page.eval('setLanguage("en")');
});

test('all release locks are explained and block both header actions even on synthetic clicks', async () => {
  for (const reason of ['NO_SOURCE', 'NO_BUILD', 'FAILED', 'BUSY', 'STALE', 'MISSING', 'UNVERIFIED', 'UNSAFE']) {
    await show({release: release(reason)});
    assert.ok(page.$('#test-mod').disabled && page.$('#package-mod').disabled, reason);
    assert.ok(page.$('#release-reason').textContent.trim(), reason);
    if (reason === 'STALE') assert.doesNotMatch(page.$('#p-status').textContent, /Built/);
    click('#test-mod'); click('#package-mod');
  }
  for (const invalid of [null, {...release(), revision: null}, {...release(), artifact_sha256: null}, {...release(), version: 'older'}]) {
    await show({release: invalid});
    assert.ok(page.$('#test-mod').disabled && page.$('#package-mod').disabled);
  }
  assert.equal(posts('').length, 0);
});

test('review is bound to the current version, decline does not launch and a grant is used once', async () => {
  const description = 'Toolchain 21, isolated client, project location and SHA-256\nReview this entire text.';
  let n = 0;
  page.overrides[root + '/request-client'] = () => ({id: 'client-' + ++n, kind: 'run_minecraft_client', description});
  await show();
  assert.equal(page.$('#test-mod').textContent.trim(), 'Test ' + seed.name);
  click('#test-mod'); click('#test-mod'); await dialog();
  assert.deepEqual(posts('/request-client').map(c => c.body), [selection]);
  checkReview(description, 'en', /once with this build and a separate save/);
  assert.match(page.$('#dlg-body').textContent, /Gradle uses cached dependencies in offline mode/);
  assert.equal(posts('/decide').length + posts('/run-client').length, 0);
  click('#dlg-actions .secondary'); await page.idle();
  assert.equal(posts('/run-client').length, 0);
  assert.deepEqual(posts('/decide')[0].body, {approval_id: 'client-1', grant: false});
  page.eval('setLanguage("es")');
  page.overrides[root + '/decide'] = {id:'client-2', status:'GRANT'};
  click('#test-mod'); await dialog();
  checkReview(description, 'es', /una vez con esta compilación y una partida separada.*Comprueba.*cierra el juego/);
  assert.match(page.$('#dlg-body').textContent, /Gradle usa las dependencias en caché en modo sin conexión/);
  click('#dlg-actions .primary'); await page.idle();
  assert.deepEqual(posts('/decide')[1].body, {approval_id: 'client-2', grant: true});
  assert.deepEqual(posts('/run-client').map(c => c.body), [{approval_id: 'client-2'}]);
  assert.equal(posts('/evidence').length, 0);
});

test('Package uses an authenticated POST, a current revision and the returned JAR name', async () => {
  await show({release: {...release(), test: gate('UNSAFE')}});
  assert.ok(page.$('#test-mod').disabled && !page.$('#package-mod').disabled);
  const {w} = page, original = w.fetch, originalClick = w.HTMLAnchorElement.prototype.click;
  const requests = [], downloads = [];
  w.fetch = async (url, init) => {
    if (url !== root + '/package') return original(url, init);
    requests.push(init);
    return new Response(new Uint8Array([80, 75, 3, 4]), {headers: {
      'Content-Type': 'application/java-archive', 'Content-Disposition': 'attachment; filename="infect-1.0.0.jar"',
    }});
  };
  w.URL.createObjectURL = blob => 'blob:size-' + blob.size;
  w.URL.revokeObjectURL = () => {};
  w.HTMLAnchorElement.prototype.click = function () { downloads.push([this.href, this.download]); };
  try {
    click('#package-mod'); await page.waitFor(() => downloads.length); await page.idle();
    assert.deepEqual(downloads, [['blob:size-4', 'infect-1.0.0.jar']]);
    assert.equal(requests.length, 1);
    assert.equal(requests[0].method, 'POST');
    assert.equal(requests[0].headers.Authorization, 'Bearer ' + server.token);
    assert.deepEqual(JSON.parse(requests[0].body), selection);
    assert.equal(posts('/request-client').length, 0);
  } finally {
    w.fetch = original; w.HTMLAnchorElement.prototype.click = originalClick;
  }
});

test('requesting a build displays the full review, including the toolchain, before deciding', async () => {
  const description = 'Path C:/preview, Gradle and Java toolchain, source abc, no sandbox.';
  page.overrides[root + '/request-build'] = {id: 'build', kind: 'execute_gradle_build', description};
  await show({guidance: {...seed.guidance, steps: [step('request-build')]}});
  click('#now-steps button'); await dialog();
  checkReview(description, 'en', /one build attempt.*download dependencies/);
  assert.equal(posts('/decide').length, 0);
  click('#dlg-actions .primary'); await page.idle();
  assert.deepEqual(posts('/decide').map(c => c.body), [{approval_id: 'build', grant: true}]);
  assert.equal(posts('/build-bg').length, 0);
});

test('Activity and Tasks require an extra explicit EULA decision for each server permission', async () => {
  for (const [kind, route, accept] of [['run_gametests', '#now-steps', true], ['run_dedicated_server_smoke', '#approvals-list', false]]) {
    const ap = {id: kind, kind, description: 'Source, isolated world, tools and paths: ' + kind, current: true, state: 'PENDING'};
    if (!accept) page.eval('setLanguage("es")');
    await show({approvals: [ap], guidance: {...seed.guidance, steps: [step('decide', {approval_id: kind})]}});
    click(route + ' .primary'); await dialog();
    checkReview(ap.description, accept ? 'en' : 'es', accept
      ? /GameTests once.*temporary world.*EULA separately/
      : /inicio del servidor local.*mundo temporal.*EULA de Minecraft por separado/);
    const before = posts('/decide').length;
    click('#dlg-actions .primary');
    await page.waitFor(() => !page.hidden('#dlg') && page.$('#dlg').textContent.includes('minecraft.net/eula'));
    assert.equal(posts('/decide').length, before);
    click('#dlg-actions ' + (accept ? '.primary' : '.secondary')); await page.idle();
    assert.deepEqual(posts('/decide').at(-1).body, {approval_id: kind, grant: accept, ...(accept && {eula: true})});
  }
  assert.equal(posts('/server-smoke').length + posts('/gametest').length, 0);
});

test('interrupted executions need an explicit recovery action, and never restart automatically', async () => {
  await show({release: {...release(), recovery: true}});
  assert.ok(page.$('#test-mod').disabled && page.$('#package-mod').disabled);
  click('#project-recovery button'); await dialog(); click('#dlg-actions .secondary'); await page.idle();
  assert.equal(posts('').length, 0);
  click('#project-recovery button'); await dialog(); click('#dlg-actions .primary'); await page.idle();
  assert.deepEqual(posts('').map(c => [c.path, c.body]), [[root + '/reconcile-execution', {confirmed_stopped: true}]]);
});

test('compatibility requires both versions and verification, and expired approvals cannot be granted', async () => {
  const pair = {source_version: '1.0.0', target_version: '1.0.1'};
  await show({compatibility: {...pair, compatible: false}});
  assert.match(page.$('#compatibility').textContent, /unverified/);
  await show({compatibility: {source_version: pair.source_version, compatible: true}});
  assert.match(page.$('#compatibility').textContent, /unverified/);
  const ap = {id: 'expired', kind: 'run_gametests', description: 'Older review', state: 'PENDING'};
  await show({compatibility: {...pair, compatible: true}, approvals: [{...ap, expires_at: 1}, {...ap, id: 'stale', current: false}]});
  assert.match(page.$('#compatibility').textContent, /1\.0\.0 → 1\.0\.1/);
  assert.equal(page.$$('#approvals-list button').length, 0);
});

test('an unfinished observation cannot be attached to a different build during refresh', async () => {
  await show();
  click('.tab[data-tab="verify"]');
  const form = page.$('#evidence-form'), note = page.$('#evidence-note');
  const write = text => { note.value = text; note.dispatchEvent(new page.w.Event('input')); };
  const submit = () => form.dispatchEvent(new page.w.Event('submit', {cancelable: true}));
  write('First build');
  const changed = {...release(), revision: 'replacement'};
  page.overrides[root].release = changed;
  await page.eval('refreshProject("infect", true)');
  assert.equal(note.value, 'First build');
  assert.match(page.$('#evidence-context').textContent, /earlier build/);
  assert.ok(form.querySelector('button').disabled);
  submit(); await page.idle();
  assert.equal(posts('/evidence').length, 0);
  write(''); write('New observation');
  submit(); await page.idle();
  assert.deepEqual(posts('/evidence').map(c => c.body), [{
    version: selection.version, revision: changed.revision, level: 'CLIENT_BOOT_PASS', note: 'New observation',
  }]);
});

test('missing provider costs stay unknown in both languages', async () => {
  await show({guidance: {...seed.guidance, runs: 1, cost_usd: null},
    job: {job: 'orchestrate', running: false, result: {runs: [{}], total_cost_usd: 0, cost_unknown: true, stopped_because: 'unknown'}}});
  for (const [lang, message] of [['en', /Cost unknown/], ['es', /Coste desconocido/]]) {
    page.eval('setLanguage("' + lang + '")');
    for (const selector of ['#now-job', '#p-cost']) {
      assert.match(page.$(selector).textContent, message);
      assert.doesNotMatch(page.$(selector).textContent, /\$0\.00/);
    }
  }
});

const buildRelease = (reason = 'STALE', fields = {}) => ({
  version: selection.version, test: gate(reason), package: gate(reason),
  build: {...gate('NONE'), rebuild: reason !== 'NO_BUILD', revision: 'texture-change',
    review:{root:'<projects>/infect', java:'jdk/bin/java.exe', minecraft:'1.21.1', loader:'0.19.5', gradle:'9.7.1', loom:'1.18.4', jdk:25}, ...fields},
});
const permission = {id: 'fresh-build', kind: 'execute_gradle_build', description: 'Check project, Gradle and toolchain.',
  state: 'PENDING', current: true};
const mainLabel = () => page.$('#test-mod').textContent.trim();
const mascot = () => page.$('#release-mascot img')?.getAttribute('src');
const decision = {id: permission.id, status: 'GRANT'};
const generated = {status: 'SOURCE_GENERATED_UNVERIFIED', tasks: [{id:'infect:BUILD', state:'DONE', role:'build'}]};
const missingAssets = (reason = 'DOWNLOAD_ASSETS') => ({...release(), build: buildRelease().build,
  client:{phase:'assets_required', reason, attempt:51}});
const assetGrant = {...permission, id:'assets-5', kind:'prepare_minecraft_assets', description:'Review the current JAR, assets and Fabric launch libraries.'};

test('a recorded offline asset failure offers only an explicit online preparation, keeping Package and a separate launch', async () => {
  const locked = missingAssets();
  page.overrides[root + '/request-assets'] = assetGrant;
  page.overrides[root + '/decide'] = {id:assetGrant.id, status:'GRANT'};
  page.overrides[root + '/prepare-assets'] = {started:true, started_at:12345};
  await show({release:locked});
  assert.equal(mainLabel(),'Prepare game files');
  assert.equal(mascot(), '/mascot-repair.png');
  assert.ok(!page.$('#package-mod').disabled && page.$('#verify-actions [data-test-client]').disabled);
  assert.equal(posts('').length,0);
  click('#test-mod'); click('#test-mod'); await dialog();
  assert.deepEqual(posts('/request-assets').map(c=>c.body),[selection]);
  assert.match(page.$('#dlg-body').textContent,/one online attempt.*project and plugin code without a sandbox.*Minecraft assets.*executable Fabric launch libraries.*dependencies.*repositories.*local cache.*disk space.*No build.*stay closed.*approve Test separately/);
  assert.equal(page.$('#dlg-actions .primary').textContent,'Allow once and prepare');
  assert.equal(page.doc.activeElement.id,'dlg-body');
  page.key(page.doc.activeElement,'Enter');
  assert.equal(posts('/decide').length,0);
  click('#dlg-actions .secondary'); await page.idle();
  assert.deepEqual(posts('/decide')[0].body,{approval_id:assetGrant.id,grant:false});
  assert.equal(posts('/prepare-assets').length,0);
  await show({release:locked, approvals:[assetGrant]});
  page.eval('setLanguage("es")');
  assert.equal(mainLabel(),'Preparar archivos del juego');
  page.calls.length=0;
  click('#test-mod'); await dialog();
  assert.equal(page.$('#dlg-actions .primary').textContent,'Permitir una vez y preparar');
  assert.match(page.$('#dlg-body').textContent,/en línea.*sin sandbox.*recursos de Minecraft.*bibliotecas ejecutables de Fabric.*dependencias.*disco.*No se compilará.*Probar por separado/);
  click('#dlg-actions .primary'); await page.idle();
  assert.deepEqual(posts('').map(c=>c.path),[root+'/decide',root+'/prepare-assets']);
  assert.deepEqual(posts('/decide')[0].body,{approval_id:assetGrant.id,grant:true,network:true});
  assert.deepEqual(posts('/prepare-assets')[0].body,{approval_id:assetGrant.id});
  await show({release:{...release('BUSY'),operation:'downloadAssets',client:{phase:'preparing'}}});
  assert.equal(mainLabel(),'Preparando Minecraft…');
  assert.ok(page.$('#test-mod').disabled);
  await show({release:release(),job:{job:'prepare-assets',running:false,result:{status:'ASSETS_READY',exit_code:0,revision:selection.revision}}});
  assert.equal(mainLabel(),'Probar '+seed.name);
  assert.match(page.$('#now-job').textContent,/Archivos listos.*Elige Probar/);
  assert.equal(posts('/request-client').length+posts('/run-client').length+posts('/build-bg').length,0);
});

test('a reclassified launch points to Fabric library preparation in the header and Activity without taking action', async () => {
  const job = {job:'run-client',running:false,result:{reason:'CLIENT_FAILED',status:'CLIENT_FAILED',exit_code:1}};
  await show({release:missingAssets('DOWNLOAD_RUNTIME'), job});
  assert.equal(mainLabel(),'Prepare game files');
  assert.ok(!page.$('#test-mod').disabled && !page.$('#package-mod').disabled);
  assert.ok(page.$('#verify-actions [data-test-client]').disabled);
  for (const lang of ['en','es']) {
    page.eval('setLanguage("' + lang + '")');
    const hint = lang === 'es' ? /bibliotecas.*Fabric.*Preparar archivos del juego.*Probar/ : /Fabric.*launch libraries.*Prepare game files.*Test/;
    for (const selector of ['#release-reason','#now-detail','#now-job']) {
      assert.match(page.$(selector).textContent, hint);
    }
    assert.equal(page.$('#now-steps .primary').textContent,mainLabel());
  }
  await show({release:missingAssets('RUNTIME_FAILED'),job:{job:'prepare-assets',running:false,
    result:{status:'ASSETS_FAILED',reason:'RUNTIME_FAILED',exit_code:0}}});
  assert.match(page.$('#now-job').textContent,/verificar las bibliotecas de Fabric.*Preparar archivos del juego/);
  page.eval('setLanguage("en")');
  assert.match(page.$('#release-reason').textContent,/launch libraries couldn’t be verified.*Prepare game files/);
  assert.equal(posts('').length,0);
});

test('a previous preparation cannot recommend Test for an edited or different release', async () => {
  const job = {job:'prepare-assets', running:false, result:{status:'ASSETS_READY',exit_code:0,revision:selection.revision}};
  await show({...generated, release:buildRelease(), job});
  assert.equal(mainLabel(), 'Test '+seed.name);
  assert.match(page.$('#now-job').textContent, /Previous game file preparation completed/);
  page.eval('setLanguage("es")');
  assert.doesNotMatch(page.$('#now-job').textContent, /Archivos listos|Elige Probar/);
  await show({release:{...release(), revision:'other-build'}, job});
  assert.doesNotMatch(page.$('#now-job').textContent, /Archivos listos|Elige Probar/);
  assert.equal(posts('').length, 0);
});

test('reloading a grant, stale decisions, unrelated projects and stale asset attempts cannot start downloads', async () => {
  const locked = missingAssets('ASSETS_TIMEOUT');
  const granted = {...assetGrant,state:'GRANTED'};
  await show({release:locked,approvals:[granted]});
  await page.eval('refreshProject("infect", true)');
  assert.equal(posts('').length,0);
  click('#test-mod'); click('#test-mod'); await page.idle();
  assert.deepEqual(posts('').map(c=>c.path),[root+'/prepare-assets']);
  page.calls.length=0;
  await show({release:locked,approvals:[{...granted,expires_at:1}]});
  assert.match(page.$('#release-reason').textContent,/timed out/);
  page.overrides[root+'/request-assets'] = assetGrant;
  page.overrides[root+'/decide'] = {id:'other',status:'GRANT'};
  click('#test-mod'); await dialog(); click('#dlg-actions .primary'); await page.idle();
  assert.equal(posts('/prepare-assets').length,0);
  assert.equal(posts('/request-assets').length,1);
  page.calls.length=0;
  await show({release:locked, approvals:[assetGrant]});
  click('#test-mod'); await dialog();
  page.overrides[root].release = {...locked,client:{...locked.client,attempt:53}};
  await page.eval('refreshProject("infect", true)');
  click('#dlg-actions .primary'); await page.idle();
  assert.equal(posts('').length,0);
  await show({release:locked, approvals:[assetGrant]});
  click('#test-mod'); await dialog(); await page.eval('openProject("quiet")');
  click('#dlg-actions .primary'); await page.idle();
  assert.equal(posts('').length,0);
});

test('non-asset failures surface retries without suggesting downloads or claiming a verified game', async () => {
  for (const reason of ['CLIENT_FAILED','CLIENT_TIMEOUT','CLIENT_EARLY_EXIT']) {
    await show({release:{...release(),client:{phase:'failed',reason}},
      job:{job:'run-client',running:false,result:{reason,status:'CLIENT_FAILED',exit_code:reason==='CLIENT_EARLY_EXIT'?0:1}}});
    assert.equal(mainLabel(),'Test '+seed.name);
    assert.equal(mascot(),'/mascot-repair.png');
    assert.match(page.$('#release-reason').textContent,/failed|timed out|stopped/);
    assert.ok(page.$('#now-job').classList.contains('bad'));
    assert.doesNotMatch(page.$('#now-job').textContent,/record|observed|prepare/i);
  }
  await show({release:missingAssets('ASSETS_FAILED'),job:{job:'prepare-assets',running:false,error:''}});
  assert.ok(page.$('#now-job').classList.contains('bad'));
  assert.match(page.$('#now-job').textContent,/disk space/);
  assert.equal(posts('').length,0);
});

test('header rebuild after a texture change needs one explicit grant and never opens the game', async () => {
  page.eval('useRuntime({provider:"antigravity-cli", planning_only:["antigravity-cli"]})');
  page.overrides[root + '/request-build'] = permission;
  page.overrides[root + '/decide'] = decision;
  const release = buildRelease();
  await show({...generated, release});
  assert.equal(mainLabel(), 'Test ' + seed.name);
  assert.equal(mascot(), '/mascot-planning.png');
  assert.ok(page.hidden('#project-next') && page.$('#package-mod').disabled);
  assert.equal(page.$('#build-mod').textContent, 'Rebuild');
  assert.ok(!page.hidden('#build-mod') && !page.$('#build-mod').disabled);
  click('#build-mod'); click('#test-mod'); await dialog();
  assert.deepEqual(posts('/request-build').map(c => c.body), [{revision: 'texture-change'}]);
  assert.equal(page.doc.activeElement.id, 'dlg-body');
  page.key(page.doc.activeElement, 'Enter');
  assert.equal(posts('/decide').length, 0);
  assert.match(page.$('#dlg-body').textContent, /one build attempt.*without a sandbox.*download dependencies.*Minecraft 1\.21\.1.*JDK 25/);
  const visible = page.$$('#dlg-body .dlg-line').map(line => line.textContent).join(' ');
  assert.match(visible, /<projects>\/infect.*jdk\/bin\/java\.exe.*texture-chan/);
  const technical = page.$('#dlg-body details');
  assert.equal(technical.open, false);
  click('#dlg-body summary');
  assert.ok(technical.open);
  assert.equal(technical.querySelector('p').textContent, permission.description);
  assert.equal(page.$('#dlg-actions .primary').textContent, 'Approve and build');
  click('#dlg-actions .primary'); await page.idle();
  assert.deepEqual(posts('').map(c => c.path), ['request-build','decide','build-bg'].map(s => root + '/' + s));
  assert.deepEqual(posts('/build-bg')[0].body, {approval_id: permission.id});
  assert.equal(page.$('.tab.active').dataset.tab, 'chat');
  assert.ok(!page.popups.length);
  page.eval('useRuntime({provider:"claude-code"})');
});

test('Test prepares changes then offers separate consent only for the artifact of this build', async () => {
  const started = {started:true, project:'infect', job:'build', started_at:251};
  const finished = {job:'build', started_at:251, running:false,
    result:{status:'BUILD_PASS', exit_code:0, evidence:{artifact_sha256:release().artifact_sha256}}};
  const saved = {...page.overrides};
  try {
    page.overrides[root + '/request-build'] = permission;
    page.overrides[root + '/request-client'] = {id:'client-8', kind:'run_minecraft_client', description:'Separate save'};
    page.overrides[root + '/decide'] = init => {
      const body = JSON.parse(init.body);
      return {id:body.approval_id, status:body.grant ? 'GRANT' : 'DENY'};
    };
    page.overrides[root + '/request-assets'] = assetGrant;
    for (const outcome of ['failed', 'superseded', 'different-jar', 'stale', 'build-only', 'cold', 'cancel', 'allow']) {
      page.calls.length = 0;
      await show({...generated, release:buildRelease()});
      const ready = outcome === 'cold' ? missingAssets('GAME_FILES_MISSING') : release();
      if (outcome === 'different-jar') ready.artifact_sha256 = 'b'.repeat(64);
      const job = outcome === 'failed' ? {...finished, error:'failed'} :
        outcome === 'superseded' ? {...finished, started_at:252} : finished;
      const project = {...seed, job, status:'BUILD_PASSED_GAME_UNTESTED', version:selection.version,
        release:outcome === 'stale' ? buildRelease() : ready};
      page.overrides[root + '/build-bg'] = () => {
        page.overrides[root] = outcome === 'allow' ? {...project, job:{...job, running:true, result:null}} : project;
        return started;
      };
      page.overrides[root + '/job'] = () => { page.overrides[root] = project; return job; };
      click(outcome === 'build-only' ? '#build-mod' : '#test-mod');
      await dialog(); click('#dlg-actions .primary');
      if (outcome === 'cold') {
        await page.waitFor(() => posts('/request-assets').length, 'game file preparation review');
        await dialog();
        assert.match(page.$('#dlg-body').textContent, /one online attempt/);
        assert.match(page.$('#release-reason').textContent, /before testing this mod/);
        click('#dlg-actions .secondary');
      } else if (['allow','cancel'].includes(outcome)) {
        await page.waitFor(() => posts('/request-client').length, 'client request');
        await dialog();
        assert.deepEqual(posts('/request-client').map(c => c.body), [selection]);
        assert.equal(posts('/run-client').length, 0);
        click('#dlg-actions ' + (outcome === 'allow' ? '.primary' : '.secondary'));
      }
      await page.idle();
      assert.equal(posts('/build-bg').length, 1, outcome);
      assert.equal(posts('/prepare-assets').length, 0, outcome);
      assert.equal(posts('/request-client').length, ['allow','cancel'].includes(outcome) ? 1 : 0, outcome);
      assert.equal(posts('/run-client').length, outcome === 'allow' ? 1 : 0, outcome);
      assert.ok(page.hidden('#dlg'), outcome);
    }
  } finally {
    delete page.overrides[root + '/job'];
    Object.assign(page.overrides, saved);
  }
});

test('pending and granted build reviews survive refresh without running, expired or consumed ones never run', async () => {
  const release = buildRelease('NO_BUILD');
  const grant = {...permission, state:'GRANTED'};
  await show({...generated, release, approvals: [{...grant, expires_at:1}, {...grant, current:false},
    {...grant, state:'CONSUMED'}, {...grant, project_id:'quiet'}]});
  assert.equal(mainLabel(), 'Test ' + seed.name);
  assert.equal(mascot(), '/mascot-planning.png');
  await show({...generated, release, approvals: [permission]});
  assert.equal(mainLabel(), 'Test ' + seed.name);
  assert.equal(mascot(), '/mascot-planning.png');
  click('#test-mod'); await dialog(); click('#dlg-actions .secondary'); await page.idle();
  assert.deepEqual(posts('/decide').map(c => c.body), [{approval_id: permission.id, grant:false}]);
  await show({...generated, release, approvals: [grant]});
  await page.eval('refreshProject("infect", true)');
  page.eval('setLanguage("es")');
  assert.equal(mainLabel(), 'Probar ' + seed.name);
  assert.equal(mascot(), '/mascot-planning.png');
  assert.equal(posts('/request-build').length + posts('/build-bg').length, 0);
  click('#test-mod'); click('#test-mod'); await page.idle();
  assert.equal(posts('/build-bg').length, 1);
  assert.equal(posts('/decide').length, 1);
});

test('only a live build shows animated art, preserved through polling, with a still fallback', async () => {
  const running = {...generated, dispatching:true, job:{running:true,job:'build'}, release:buildRelease('BUSY')};
  await show(running);
  assert.equal(mainLabel(), 'Building…');
  const picture = page.$('#release-mascot picture');
  assert.equal(picture.querySelector('source').media, '(prefers-reduced-motion: no-preference)');
  assert.equal(picture.querySelector('source').srcset, '/building-192.webp');
  assert.equal(picture.querySelector('img').getAttribute('src'), '/building-still.png');
  await page.eval('refreshProject("infect", true)');
  assert.equal(picture, page.$('#release-mascot picture'));
  page.eval('setLanguage("es")'); assert.equal(mainLabel(), 'Compilando…');
  await show();
  assert.equal(mainLabel(), 'Probar ' + seed.name);
  assert.equal(page.$('#release-mascot img').getAttribute('src'), '/mascot-ready.png');
  assert.ok(!page.$('#package-mod').disabled);
  await show({release:{...buildRelease('BUSY'), operation:'runClient'}});
  assert.equal(mainLabel(), 'Iniciando Minecraft…');
  await show({release:{...buildRelease('BUSY'), operation:'runClient', client:{phase:'running'}}});
  assert.equal(mainLabel(), 'Juego en curso');
  assert.equal(page.$('#project-progress [aria-current]').textContent, 'Pruebas');
  assert.ok(!page.$('#release-mascot img') && page.$('#test-mod').disabled);
  click('#test-mod');
  page.overrides[root].release = release();
  await page.eval('lastRefreshAt = 0; Activity.poll()');
  await page.waitFor(() => mainLabel() === 'Probar ' + seed.name, 'completed external client reflected in the header');
  assert.equal(posts('').length, 0);
});

test('failure shows its diagnostic and a fresh review before retry, with no grant on an invalid response', async () => {
  const release = buildRelease('FAILED', {error:'Gradle exit code 1.'});
  page.overrides[root + '/request-build'] = permission;
  page.overrides[root + '/decide'] = {id:'unrelated', status:'GRANT'};
  await show({status:'BUILD_FAILED', release, job:{job:'build', running:false, result:{status:'BUILD_FAILED'}}});
  assert.equal(mainLabel(), 'Review error');
  assert.ok(page.$('#now-job').classList.contains('bad'));
  assert.equal(page.$('#release-mascot img').getAttribute('src'), '/mascot-repair.png');
  click('#test-mod'); await dialog();
  assert.match(page.$('#dlg-body').textContent, /Gradle exit code 1/);
  assert.equal(posts('').length, 0);
  click('#dlg-actions .primary'); await dialog();
  assert.equal(page.$('#dlg-actions .primary').textContent, 'Approve and build');
  click('#dlg-actions .primary'); await page.idle();
  assert.equal(posts('/request-build').length, 1);
  assert.equal(posts('/build-bg').length, 0);
  assert.match(page.$('#release-error').textContent, /not confirmed/);
  await show({...generated, release:buildRelease(), job:{job:'build', running:false, error:'old build'}});
  assert.equal(mainLabel(), 'Test ' + seed.name);
});

test('file drift opens a read-only review, then only an explicit recheck can show the resolved rebuild', async () => {
  const path = 'src/main/resources/assets/infect/textures/entity/spitter.png';
  const release = buildRelease('STALE', {...gate('STALE'), revision:null, issues:[
    {kind:'CHANGED', path}, {kind:'UNEXPECTED', path:'src/other.json'}, {kind:'MISSING',path:'models/first.bbmodel'},
    {kind:'INVALID_JSON',path:'src/data.json'}, {kind:'MORE',path:null},
  ]});
  await show({...generated, release, approvals:[{...permission, state:'GRANTED'}]});
  assert.equal(mainLabel(), 'Review changes');
  assert.equal(mascot(), '/mascot-repair.png');
  assert.ok(!page.$('#test-mod').disabled && page.$('#package-mod').disabled && page.hidden('#project-next'));
  click('#test-mod'); click('#test-mod'); await dialog();
  const body = page.$('#dlg-body');
  assert.equal(page.doc.activeElement, body);
  assert.ok(body.textContent.includes(path));
  assert.match(body.textContent, /Changed file.*Unexpected file.*Missing file.*Invalid JSON.*More issues/);
  assert.equal(page.$('#dlg-actions .primary').textContent, 'Check again');
  page.key(body, 'Enter');
  assert.ok(!page.hidden('#dlg'));
  page.key(body, 'Escape'); await page.idle();
  assert.ok(page.hidden('#dlg'));
  click('#test-mod'); await dialog(); click('#dlg-actions .primary'); await page.idle();
  assert.equal(mainLabel(), 'Review changes');
  assert.match(page.$('#release-reason').textContent, /Still blocked/);
  click('#test-mod'); await dialog();
  page.overrides[root].release = buildRelease();
  page.overrides[root].approvals = [];
  click('#dlg-actions .primary'); await page.idle();
  assert.equal(mainLabel(), 'Test ' + seed.name);
  assert.equal(mascot(), '/mascot-planning.png');
  assert.ok(!page.$('#test-mod').disabled && page.$('#package-mod').disabled);
  assert.equal(page.$('.tab.active').dataset.tab, 'chat');
  assert.equal(posts('').length, 0);
});

test('unsafe files can be reviewed in Spanish even without a version, without exposing paths or acting across projects', async () => {
  const release = buildRelease('UNSAFE', {...gate('UNSAFE'), revision:null, issues:[
    {kind:'GRADLE', path:'build.gradle'}, {kind:'UNSAFE_PATH',path:'src/linked'},
    {kind:'UNSAFE_PATH',path:'../outside'}, {kind:'UNSAFE_PATH',path:'C:/private'},
    {kind:'UNREADABLE',path:'src/<img>.json'}, {kind:'UNSAFE',path:null},
  ]});
  release.version = null;
  page.eval('setLanguage("es")');
  await show({...generated, release, status:'BUILD_FAILED'});
  assert.equal(mainLabel(), 'Revisar cambios');
  assert.equal(mascot(), '/mascot-repair.png');
  click('#test-mod'); await dialog();
  const body = page.$('#dlg-body');
  assert.match(body.textContent, /Evita abrir enlaces.*build\.gradle.*Ruta o enlace no seguro.*src\/linked/);
  assert.doesNotMatch(body.textContent, /outside|private|undefined/);
  assert.equal(body.querySelector('img'), null);
  assert.equal(page.$('#dlg-actions .primary').textContent, 'Volver a comprobar');
  await page.eval('openProject("quiet")');
  page.calls.length = 0;
  click('#dlg-actions .primary'); await page.idle();
  assert.equal(page.eval('selected'), 'quiet');
  assert.ok(!page.calls.some(c => c.path === root));
  assert.equal(posts('').length, 0);
});

test('blocked edits and project changes during build review do not dispatch', async () => {
  for (const reason of ['PENDING','NO_JAVA']) {
    await show({...generated, release: buildRelease('STALE', gate(reason))});
    assert.ok(page.$('#test-mod').disabled);
    if (reason === 'NO_JAVA') {
      page.eval('setLanguage("es")');
      assert.match(page.$('#release-reason').textContent, /necesita JDK 25/);
    }
    click('#test-mod');
  }
  assert.equal(posts('').length, 0);
  await show({...generated, release:buildRelease(), approvals:[permission]});
  click('#test-mod'); await dialog();
  await page.eval('openProject("quiet")');
  click('#dlg-actions .primary'); await page.idle();
  assert.equal(posts('').length, 0);
  assert.equal(page.eval('selected'), 'quiet');
});

test('a saved plan blocks rebuild through a refresh until the completed design is known', async () => {
  const plan = {steps:[{step:1, action:'modify_model', card:'spitter', text:'Change the texture'}]};
  const view = {messages:[], plan};
  page.overrides[root + '/chat'] = view;
  try {
    await show({...generated, release:buildRelease()});
    assert.ok(page.$('#test-mod').disabled);
    let resume;
    page.overrides[root + '/chat'] = () => new Promise(resolve => { resume = resolve; });
    const refresh = page.eval('refreshProject("infect", true)');
    await page.waitFor(() => resume, 'chat refresh');
    assert.ok(page.$('#test-mod').disabled);
    click('#test-mod');
    plan.launched = {applied:['spitter']};
    plan.progress = {done:1,total:1,state:'done',steps:[]};
    resume(view); await refresh;
    assert.equal(mainLabel(), 'Test ' + seed.name);
    assert.ok(!page.$('#test-mod').disabled);
    assert.equal(posts('').length, 0);
  } finally { delete page.overrides[root + '/chat']; }
});
