import test, {before,after} from 'node:test';
import assert from 'node:assert/strict';
import {startServer,loadPage} from './harness.mjs';

let server;
before(async () => { server = await startServer(); });
after(() => server?.stop());
const path = '/api/project/quiet';
const posts = page => page.calls.filter(c => c.method === 'POST');
async function dialog(page, selector) {
  page.click(page.$(selector));
  await page.waitFor(() => !page.hidden('#dlg'));
}

test('recommend the playable sample before long plans and distinguish launching everything', async t => {
  const steps = Array.from({length:9}, (_,i)=>({step:i+1,action:'feature',title:'Feature '+i,text:'Create '+i}));
  const state = {messages:[],plan:{turn:'long',steps,result:'Add nine features.'},
    sample:{phase:'choose',recommended:true,total:9,revision:'nine',options:[{through:2,summary:'First pair'}]}};
  const page = await loadPage(server,{overrides:{[path+'/chat']:state}});
  t.after(()=>page.close());
  await page.eval('openProject("quiet")'); await page.idle();
  function check(label) {
    assert.equal(page.$('.plan-scroll').firstElementChild,page.$('.plan-sample'));
    assert.ok(page.$('.plan-sample #sample-split'));
    assert.equal(page.$('#chat-launch').textContent,label);
  }
  check('Launch full plan');
  page.eval('setLanguage("es")');
  check('Iniciar plan completo');
  page.$('.plan-scroll').scrollTop=350;
  state.plan={...state.plan,turn:'revised',result:'Update the nine features.'};
  state.sample={...state.sample,revision:'revised'};
  await page.eval('chatRefresh("quiet")');
  check('Iniciar plan completo');
  assert.equal(page.$('.plan-scroll').scrollTop,0);
  state.plan={...state.plan,turn:'small',steps:steps.slice(0,3)};
  state.sample={...state.sample,revision:'small',recommended:false,total:3};
  await page.eval('chatRefresh("quiet")');
  assert.equal(page.$('.plan-scroll').lastElementChild,page.$('.plan-sample'));
  assert.equal(page.$('#chat-launch').textContent,'Iniciar');
  state.sample={...state.sample,revision:'requested',recommended:true,sample_first:true};
  state.plan={...state.plan,turn:'dagger'};
  await page.eval('chatRefresh("quiet")');
  check('Iniciar plan completo');
  assert.match(page.$('.plan-sample strong').textContent,/Elige qué probar primero/);
  assert.ok(page.$('#sample-split').classList.contains('primary'));
  assert.ok(page.$('#chat-launch').classList.contains('secondary'));
  page.eval('setLanguage("en")');
  check('Launch full plan');
  assert.match(page.$('.plan-sample strong').textContent,/Choose what to try first/);
  assert.equal(posts(page).length,0);
});

test('preview a sample, keep the rest paused and explicitly review it without launching', async t => {
  const steps = [1,2,3].map(step => ({step,action:'feature',title:'Plan '+step,text:'Step '+step}));
  const plan = {turn:'first',steps,result:'Add a shield, a recipe and a new spell.'};
  const state = {messages:[], plan, sample:{phase:'choose',recommended:true,total:3,revision:'full',
    options:[{through:2,summary:'Shield and <recipe>'}]}};
  const page = await loadPage(server,{overrides:{
    [path+'/chat']:state,
    [path+'/chat-sample']:init=>{
      const body = JSON.parse(init.body);
      if (body.action === 'split') {
        state.plan = {...plan,turn:'short',steps:steps.slice(0,2),result:'Shield and recipe'};
        state.sample = {phase:'selected',through:2,total:3,remaining:['Spell'],revision:'short'};
      } else {
        state.plan = {...plan,turn:'rest',steps:[steps[2]],result:'Add a spell.'};
        state.sample = null;
      }
      return {ok:true};
    }
  }});
  t.after(()=>page.close());
  await page.eval('openProject("quiet")'); await page.idle();
  page.$('#chat-text').value='My unsent note';
  await dialog(page,'#sample-split');
  assert.ok(page.$('#dlg-actions .primary').disabled);
  assert.ok(!page.$('.sample-choices recipe'));
  page.click(page.$('#dlg-actions .secondary')); await page.idle();
  assert.equal(posts(page).length,0);
  await dialog(page,'#sample-split');
  page.$('.sample-choices input').click();
  page.click(page.$('#dlg-actions .primary')); await page.idle();
  assert.deepEqual(posts(page).map(c=>c.body),[{action:'split',through:2,revision:'full'}]);
  assert.match(page.$('#chat-launch').textContent,/Launch sample/);
  assert.ok(page.$('#sample-restore'));
  assert.ok(!page.$('#sample-accept'));
  assert.match(page.$('.plan-sample').textContent,/Spell/);
  state.sample = {...state.sample,phase:'build',revision:'needs-build'};
  await page.eval('chatRefresh("quiet")');
  assert.ok(!page.$('#sample-accept'));
  state.sample = {...state.sample,phase:'ready',revision:'current-build'};
  await page.eval('chatRefresh("quiet")');
  page.eval('setLanguage("es")');
  await dialog(page,'#sample-accept');
  assert.match(page.$('#dlg-body').textContent,/probaste/);
  page.click(page.$('#dlg-actions .secondary')); await page.idle();
  assert.equal(posts(page).length,1);
  await dialog(page,'#sample-accept');
  page.click(page.$('#dlg-actions .primary')); await page.idle();
  assert.deepEqual(posts(page).map(c=>c.path),[path+'/chat-sample',path+'/chat-sample']);
  assert.deepEqual(posts(page)[1].body,{action:'accept',revision:'current-build',confirmed:true});
  assert.equal(page.$('#chat-text').value,'My unsent note');
  assert.match(page.$('#chat-plan').textContent,/Add a spell/);
  assert.equal(page.popups.length,0);
});

test('draft world check, prepare and cancel do not start the game or grant a permission', async t=>{
  const page = await loadPage(server);
  t.after(()=>page.close());
  const seed = await page.eval('api("/api/project/quiet")');
  const check = {available:true, reason:'READY',revision:'check', kind:'client',source_version:'1.0.0',target_version:'1.0.1'};
  const gate = {enabled:true,reason:'NONE'};
  const draft = {...seed,version:'1.0.1',status:'BUILD_PASSED_GAME_UNTESTED',
    update:{key:'workspace',base_version:'1.0.0',version:'1.0.1',revision:'draft',rehearsal:check},
    release:{version:'1.0.1',revision:'verified',artifact_sha256:'a'.repeat(64),test:gate,package:gate}};
  page.overrides[path]=draft;
  page.overrides[path+'/rehearse-update']=init=>{
    const {action}=JSON.parse(init.body);
    check.prepared=action==='prepare';
    check.can_prepare=!check.prepared;
    check.revision=action==='check'?'checked':'updated';
    check.report={players:2,files:14,player_files_verified:true,restored:true,replays:0};
    return check.report;
  };
  await page.eval('openProject("quiet")'); await page.idle();
  await dialog(page,'#check-world');
  assert.match(page.$('#dlg-body').textContent,/still unverified/);
  assert.match(page.$('#dlg-body').textContent,/Singleplayer test world/);
  page.click(page.$('#dlg-actions .primary'));
  await page.waitFor(()=>page.$('#dlg-body').textContent.includes('14 files'),'copy results');
  assert.deepEqual(posts(page)[0].body,{action:'check',revision:'check',confirmed:true});
  page.click(page.$('#dlg-actions .primary'));
  await page.waitFor(()=>page.$('#dlg-title').textContent.includes('Copy ready'),'next test');
  page.click(page.$('#dlg-actions .primary')); await page.idle();
  assert.match(page.$('#test-mod').textContent,/Test world copy/);
  page.eval('setLanguage("es")');
  await dialog(page,'#check-world');
  assert.match(page.$('#dlg-actions .primary').textContent,/Cancelar/);
  page.click(page.$('#dlg-actions .primary')); await page.idle();
  check.report = {...check.report,replays:1,save_observed:false,progress_unchanged:null};
  check.can_prepare = false;
  await page.eval('openProject("quiet")'); await page.idle();
  await dialog(page,'#check-world');
  assert.match(page.$('#dlg-body').textContent,/No se detectó un nuevo guardado/);
  assert.match(page.$('#dlg-body').textContent,/archivos no admitidos/);
  page.click(page.$('#dlg-actions .primary')); await page.idle();
  check.report={...check.report,save_observed:true,progress_unchanged:true,recipe_unlocks:1};
  await page.eval('openProject("quiet")'); await page.idle();
  await dialog(page,'#check-world');
  assert.match(page.$('#dlg-body').textContent,/Recetas nuevas desbloqueadas: 1/);
  page.click(page.$('#dlg-actions .primary')); await page.idle();
  check.report={...check.report,identity_changed:true,progress_unchanged:false};
  await page.eval('openProject("quiet")'); await page.idle();
  await dialog(page,'#check-world');
  assert.match(page.$('#dlg-body').textContent,/jugadores originales/);
  assert.doesNotMatch(page.$('#dlg-body').textContent,/coinciden|desbloqueadas/);
  page.click(page.$('#dlg-actions .primary')); await page.idle();
  page.eval('setLanguage("en")');
  await dialog(page,'#check-world');
  assert.match(page.$('#dlg-body').textContent,/original players/);
  page.click(page.$('#dlg-actions .primary')); await page.idle();
  check.report={...check.report,identity_changed:false,progress_unchanged:true};
  await page.eval('openProject("quiet")'); await page.idle();
  await dialog(page,'#check-world');
  assert.match(page.$('#dlg-body').textContent,/New recipes unlocked: 1/);
  page.click(page.$('#dlg-actions .primary')); await page.idle();
  page.eval('setLanguage("es")');
  check.report = null;
  check.kind = 'server';
  await page.eval('openProject("quiet")'); await page.idle();
  await dialog(page,'#check-world');
  assert.match(page.$('#dlg-body').textContent,/mundo de prueba del servidor/);
  page.click(page.$('#dlg-actions .secondary')); await page.idle();
  check.prepared = true;
  draft.release.client = {phase:'assets_required'};
  draft.guidance = {...seed.guidance,stage:'client',steps:[{label:'Request a server smoke approval',who:'user',action:'request-smoke',payload:{}}]};
  await page.eval('openProject("quiet")'); await page.idle();
  assert.match(page.$('#now-headline').textContent,/copia preparada del mundo del servidor/);
  assert.ok(page.$('#now-steps button'));
  assert.deepEqual(posts(page).map(c=>[c.path,c.body.action]),['check','prepare','cancel'].map(a=>[path+'/rehearse-update',a]));
  assert.equal(page.popups.length,0);
});
