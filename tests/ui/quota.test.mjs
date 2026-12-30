import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

const agy = 'antigravity-cli', claude = 'claude-code', gemini = 'gemini-cli';
const now = Math.floor(Date.now()/1000);
const reading = {group:'Gemini Models', window:'seven_day', checked_at:now, resets_at:now+3600,
  remaining_pct:96.57, remaining_count:null, status:'reported', source:'cli'};
let server, page, data;
const posts = () => page.calls.filter(c => c.method === 'POST');
const ui = id => page.$('#quota-' + id);
function browse(id) {
  ui('provider').value = id;
  ui('provider').dispatchEvent(new page.w.Event('change'));
}
test.before(async () => { server = await startServer(); });
test.after(async () => { if (server) await server.stop(); });
test.beforeEach(async () => {
  data = {current:agy, providers:{
    [agy]:{available:true,models:['gemini-test'],rows:[]},
    [claude]:{available:true,models:['opus','sonnet'],rows:[]},
    [gemini]:{available:false,models:[],rows:[]}
  }};
  page = await loadPage(server, {overrides:{'/api/doctor':{}, '/api/quota':() => data,
    '/api/quota/refresh':{...data,result:'failed'}, '/api/quota/manual':data}});
  await page.$('#nav-env').onclick();
  await page.waitFor(() => !page.hidden('#quota-card'), 'model quota');
});
test.afterEach(async () => { if (page) await page.close(); });

test('checking Antigravity is explicit, bounded to one request and preserves last readings on error', async () => {
  assert.equal(ui('provider').value, agy);
  assert.match(ui('models').textContent, /gemini-test/);
  assert.match(ui('readings').textContent, /No readings yet/);
  assert.ok(page.hidden('#quota-manual'));
  assert.deepEqual(posts(), []);
  let resolve;
  page.overrides['/api/quota/refresh'] = () => new Promise(done => { resolve = done; });
  const task = ui('check').onclick();
  assert.ok(ui('check').disabled && ui('provider').disabled);
  await ui('check').onclick();
  assert.equal(posts().length, 1);
  assert.deepEqual(posts()[0].body, {provider:agy});
  data.providers[agy].rows = [reading, {...reading,group:'Claude and GPT models',window:'five_hour',
    remaining_pct:null, remaining_count:0, resets_at:null}];
  data.providers[agy].partial = true;
  resolve({...data, result:'partial'}); await task;
  assert.equal(ui('check').disabled, false);
  assert.equal(page.hidden('#quota-partial'), false);
  assert.equal(page.$('#quota-readings meter').value, 96.57);
  assert.match(ui('readings').textContent, /96.6% left/);
  assert.match(ui('readings').textContent, /Claude and GPT models.*0 left.*Reset unknown/);
  assert.equal(page.$$('#quota-readings meter').length, 1);
  page.overrides['/api/quota/refresh'] = {...data, result:'timeout'};
  await ui('check').onclick();
  assert.match(ui('status').textContent, /timed out/);
  assert.match(ui('readings').textContent, /Last known/);
  assert.equal(page.$('#quota-readings meter').value, 96.57);
  page.eval('setLanguage("es")');
  assert.match(ui('status').textContent, /agotó/);
  assert.match(ui('readings').textContent, /Semanal.*96,6%/);
  assert.equal(posts().length, 2);
});

test('saved readings after a failed check stay labelled until a fresh check succeeds', async () => {
  data.providers[agy].rows = [reading];
  data.providers[agy].last_check_failed = true;
  await page.$('#env-back').onclick();
  await page.$('#nav-env').onclick();
  await page.waitFor(() => !page.hidden('#quota-card'), 'reopening quota');
  assert.match(ui('readings').textContent, /Last known.*96.6% left/);
  assert.deepEqual(posts(), []);
  data.providers[agy].last_check_failed = false;
  page.overrides['/api/quota/refresh'] = {...data,result:'ok'};
  await ui('check').onclick();
  assert.doesNotMatch(ui('readings').textContent, /Last known/);
});

test('Claude Code shows both remaining percentages and expires each window independently', async () => {
  const weekly = {...reading, group:'Claude Code', remaining_pct:62.5, resets_at:now+86400};
  const short = {...reading, group:'Claude Code', window:'five_hour', remaining_pct:100, status:'allowed'};
  data.providers[claude].rows = [short, weekly];
  browse(claude);
  await ui('check').onclick();
  const meters = () => page.$$('#quota-readings meter').map(el => el.value);
  assert.deepEqual(meters(), [100, 62.5]);
  assert.match(ui('readings').textContent, /5 hours.*100% left.*Weekly.*62\.5% left/);
  page.eval('setLanguage("es")');
  assert.match(ui('readings').textContent, /5 horas.*100%.*Semanal.*62,5%/);
  short.resets_at = now - 1;
  await ui('check').onclick();
  assert.deepEqual(meters(), [62.5]);
  assert.match(ui('readings').textContent, /Lectura vencida.*Semanal.*62,5%/);
  assert.deepEqual(posts(), []);
});

test('browsing other providers keeps model edits, hides expired balances and never invents a percentage', async () => {
  const actual = page.$('#env-provider').value;
  page.$('#env-model').value = 'draft'; page.$('#env-model').oninput();
  data.providers[claude].rows = [
    {...reading,group:'Claude Code',status:'rejected',remaining_pct:null},
    {...reading,group:'Opus',window:'five_hour',resets_at:now-10},
    {...reading,group:'Sonnet',checked_at:now-901,status:'allowed_warning',remaining_pct:9}
  ];
  browse(claude);
  await ui('check').onclick();  // local reload
  assert.match(ui('help').textContent, /\/usage/);
  assert.match(ui('readings').textContent, /Limit reached.*Opus.*Reading expired.*Sonnet.*Last known.*9%.*Near limit/);
  assert.equal(page.$$('#quota-readings meter').length, 1);
  assert.doesNotMatch(ui('readings').textContent, /96[.]6%/);
  browse(gemini);
  assert.match(ui('help').textContent, /\/stats model/);
  assert.equal(page.$('#env-provider').value, actual);
  assert.equal(page.$('#env-model').value, 'draft');
  assert.deepEqual(posts(), []);
});

test('local manual readings preserve drafts and pin the provider, model and period on save and clear', async () => {
  browse(claude); ui('manual').open = true;
  ui('group').value = 'opus'; ui('window').value = 'seven_day';
  ui('percent').value = '101';
  ui('form').requestSubmit();
  assert.equal(posts().length, 0);
  assert.match(ui('status').textContent, /0 to 100/);
  ui('percent').value = '0,5';
  page.eval('setLanguage("es")');
  browse(gemini); assert.equal(ui('percent').value, '');
  browse(claude); assert.equal(ui('percent').value, '0,5');
  assert.equal(ui('group').value, 'opus');
  assert.ok(ui('manual').open);
  page.overrides['/api/quota/manual'] = () => { throw new Error('connection lost'); };
  ui('form').requestSubmit(); await page.idle();
  assert.equal(ui('percent').value, '0,5');
  assert.match(ui('status').textContent, /No se pudo/);
  page.overrides['/api/quota/manual'] = init => {
    const input = JSON.parse(init.body);
    data.providers[claude].rows = input.clear ? [] : [{...reading,...input,source:'manual'}];
    return data;
  };
  ui('form').requestSubmit(); await page.idle();
  const which = {provider:claude,group:'opus',window:'seven_day'};
  assert.deepEqual(posts().at(-1).body,{...which, remaining_pct:0.5, resets_at:null});
  assert.match(ui('readings').textContent, /opus.*Manual.*0,5%/);
  assert.equal(ui('percent').value, '');
  await page.$('#quota-readings button').onclick({preventDefault(){}});
  assert.deepEqual(posts().at(-1).body,{...which,clear:true});
  assert.match(ui('readings').textContent, /no hay lecturas/);
});

test('a manual reading persists in the local server without using the CLI', async () => {
  delete page.overrides['/api/quota'];
  delete page.overrides['/api/quota/manual'];
  browse(gemini);
  ui('manual').open = true;
  ui('percent').value = '42';
  ui('window').value = 'daily';
  ui('reset').value = '2099-12-31T23:59';
  ui('form').requestSubmit();
  await page.idle();
  assert.equal(posts()[0].body.resets_at, Date.parse('2099-12-31T23:59') / 1000);
  await page.$('#env-back').onclick();
  await page.$('#nav-env').onclick();
  await page.waitFor(() => !page.hidden('#quota-card'), 'reopening quota');
  browse(gemini);
  assert.match(ui('readings').textContent, /All models.*Daily.*Manual.*42% left.*2099/);
  assert.deepEqual(posts().map(c => c.path), ['/api/quota/manual']);
});
