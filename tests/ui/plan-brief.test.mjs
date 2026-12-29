import test, {before, after} from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

let server;
before(async () => { server = await startServer(); });
after(() => server.stop());
const posts = page => page.calls.filter(c => c.method === 'POST');
function enter(page, key, value) {
  const input = page.$('.brief-editor [name="' + key + '"]');
  input.focus();
  input.value = value;
  input.dispatchEvent(new page.w.Event('input', {bubbles:true}));
  return input;
}

test('edit a proposal, defer one feature, review in Spanish and approve without starting', async t => {
  const targets = ['Jump twice.', 'Show <stars> on landing.'];
  const fields = {summary:'Jump and stars.', exclude:'', sample:'', criteria:''};
  const state = {messages:[], pending_revision:'turn1', plan:{turn:'original', result:fields.summary,
    outcomes:targets.map((summary,i) => ({summary, details:[], steps:[i+1]})),
    steps:[{step:1, action:'feature', text:'Jump'}, {step:2, action:'feature', text:'Stars'}]},
    editor:{revision:'edit1', fields, targets}};
  const page = await loadPage(server,{overrides:{
    '/api/project/infect/chat':state,
    '/api/project/infect/chat-brief':init => {
      const body = JSON.parse(init.body);
      state.editor = null;
      state.review = {revision:'decision1', unsent:true, brief:{...body.fields, omitted:[targets[1]]}};
      return {saved:true};
    },
    '/api/project/infect/chat-review':() => {
      state.plan = {...state.review.candidate, creator_brief:state.review.brief};
      state.review = null;
      return {reviewed:true};
    }
  }});
  t.after(() => page.close());
  await page.eval('openProject("infect")'); await page.idle();
  const composer = page.$('#chat-text');
  composer.value = 'Unsent notes'; composer.setSelectionRange(1,4);
  page.$('#edit-plan').focus();
  page.$('#edit-plan').click();
  await page.waitFor(() => !page.hidden('#dlg'));
  assert.equal(page.$('.brief-editor stars'),null);
  const save = page.$('#dlg-actions .primary');
  assert.ok(save.disabled);
  const [jump, stars] = page.$$('.brief-editor input');
  stars.click();
  assert.equal(page.$('.brief-editor [name=summary]').value, targets[0]);
  jump.click();
  assert.ok(save.disabled);
  jump.click();
  const input = enter(page, 'sample', 'One block.');
  await page.eval('chatRefresh("infect")');
  assert.equal(page.doc.activeElement,input);
  assert.equal(input.value,'One block.');
  enter(page, 'criteria','Land safely.');
  assert.ok(!save.disabled);
  save.click();
  await page.waitFor(() => page.$('#send-plan-edits'), 'send edits');
  await page.idle();
  assert.deepEqual(posts(page).map(c => c.path),['/api/project/infect/chat-brief']);
  assert.deepEqual(posts(page)[0].body, {revision:'edit1', fields:{...fields,summary:targets[0],sample:'One block.',
    criteria:'Land safely.'},omit:[1], language:'en'});
  assert.equal(page.$('#chat-launch'),null);
  assert.match(page.$('#brief-send-notice').textContent,/quota/);
  assert.match(page.$('.creator-summary').textContent,/Land safely/);
  page.$('#send-plan-edits').click(); await page.idle();
  assert.equal(posts(page).length,1);
  assert.equal(composer.value,'Unsent notes');
  assert.equal(composer.selectionStart,1);
  state.review.unsent = false;
  state.review.candidate = {turn:'revised',result:'Jump twice.',steps:state.plan.steps.slice(0,1)};
  state.review.conflict = 'omitted';
  await page.eval('chatRefresh("infect")');
  page.eval('setLanguage("es")');
  assert.equal(page.$('#approve-revision'),null);
  assert.match(page.$('.plan-problems').textContent,/otra revisión/);
  state.review.conflict = null;
  await page.eval('chatRefresh("infect")');
  assert.equal(page.$('#approve-revision').textContent,'Aprobar revisión');
  page.$('#approve-revision').focus();
  await page.eval('chatRefresh("infect")');
  assert.equal(page.doc.activeElement,page.$('#approve-revision'));
  page.$('#approve-revision').click();
  await page.waitFor(() => page.$('#chat-launch'));
  assert.deepEqual(posts(page).map(c=>c.path),['/api/project/infect/chat-brief','/api/project/infect/chat-review']);
  assert.deepEqual(posts(page)[1].body,{revision:'decision1',decision:'replace'});
  assert.match(page.$('.plan-facts').textContent,/Tus cambios aprobados.*Land safely/);
  assert.equal(composer.value,'Unsent notes');
});

test('editing an approved idea reopens the real draft locally, without running a worker', async t => {
  const page = await loadPage(server);
  t.after(() => page.close());
  await page.eval('openProject("draft")'); await page.idle();
  page.eval('setLanguage("es")');
  const edit = page.$('#edit-plan');
  assert.equal(edit.textContent,'Editar plan');
  edit.click(); await page.waitFor(() => !page.hidden('#dlg'));
  assert.match(page.$('#dlg-body').textContent,/vuelve a abrir/);
  enter(page, 'exclude','Sin jade.');
  page.$('#dlg-actions .primary').click();
  await page.waitFor(() => page.$('#idea-next').textContent.includes('Planificar mi mod'), 'draft reopened');
  assert.deepEqual(posts(page).map(c=>c.path),['/api/project/draft/chat-brief']);
  assert.equal(page.$('#approve-draft'),null);
  await page.eval('openProject("draft")'); await page.idle();
  assert.match(page.$('#chat-messages').textContent,/Excluir · Sin jade/);
  assert.equal(page.$('#edit-plan'),null);
});

test('the next Send requests a revision, separate from approval and execution', async t => {
  const view = {messages:[],pending_revision:'new',plan:{turn:'old',steps:[{step:1,action:'feature',text:'Fly'}]},
    review:{revision:'r',unsent:true,brief:{summary:'Glide briefly'}}};
  const page = await loadPage(server,{overrides:{'/api/project/infect/chat':view,
    '/api/project/infect/chat-send':() => {view.pending_turn='wait'; return {started:true};}}});
  t.after(() => page.close());
  await page.eval('openProject("infect")'); await page.idle();
  page.$('#send-plan-edits').click();
  await page.idle();
  assert.deepEqual(posts(page).map(c=>c.path),['/api/project/infect/chat-send']);
  assert.equal(posts(page)[0].body.text,'Revise this plan using my saved edits.');
  assert.equal(posts(page)[0].body.revision,'new');
  assert.equal(page.$('#chat-launch, #approve-revision, #send-plan-edits'),null);
});

for (const fail of [false,true]) {
  test('review actions recover after a ' + (fail ? 'failed Send' : 'synchronous revision'), async t => {
    const view = {messages:[], pending_revision:'turn1', plan:{turn:'old', steps:[{step:1, action:'feature',text:'Fly'}]},
      review:{revision:'r',unsent:true,brief:{summary:'Glide briefly'}}};
    const page = await loadPage(server,{overrides:{'/api/project/infect/chat':view,
      '/api/project/infect/chat-send':() => {
        if (fail) throw new Error('Connection dropped');
        view.review = {...view.review, revision:'r2', unsent:false,
          candidate:{turn:'new', steps:[{step:1, action:'feature', text:'Glide'}]}};
        return {started:true};
      }}});
    t.after(() => page.close());
    await page.eval('openProject("infect")'); await page.idle();
    let finishList;
    const before = page.$('#keep-plan');
    page.overrides['/api/projects'] = () => new Promise(resolve => { finishList = resolve; });
    page.$('#send-plan-edits').click();
    await page.waitFor(() => finishList && page.$('#keep-plan') && page.$('#keep-plan') !== before);
    const action = page.$(fail ? '#send-plan-edits' : '#approve-revision');
    assert.ok(page.$('#chat-send').disabled && action.disabled && page.$('#keep-plan').disabled);
    page.click(page.$('#chat-send'));
    page.click(action);
    assert.equal(posts(page).length,1);
    delete page.overrides['/api/projects'];
    finishList([]);
    await page.idle();
    assert.equal(posts(page).length,1);
    assert.equal(page.$('#keep-plan')?.disabled,false);
    assert.equal(page.$(fail ? '#send-plan-edits' : '#approve-revision')?.disabled,false);
    assert.equal(page.$('#chat-launch'),null);
  });
}

for (const stale of [false,true]) {
  test('a ' + (stale ? 'stale tab' : 'validation error') + ' preserves all edits without changing the chat draft', async t => {
    const view = {messages:[],pending_revision:'t1',plan:{turn:'old',steps:[{step:1, action:'feature',text:'Fly'}]},
      editor:{revision:'e1',fields:{summary:'Fly.',exclude:'',sample:'',criteria:''},targets:['Fly.','Jump.']}};
    const page = await loadPage(server,{overrides:{'/api/project/infect/chat':view,
      '/api/project/infect/chat-brief':() => {
        if (stale) view.editor = {...view.editor, revision:'e2'};
        throw new Error('Plan was rejected');
      }}});
    t.after(() => page.close());
    await page.eval('openProject("infect")'); await page.idle();
    page.$('#chat-text').value = 'My next question';
    page.$('#edit-plan').click(); await page.waitFor(() => !page.hidden('#dlg'));
    page.$$('.brief-editor input')[1].click();
    const values = {summary:'Glide.',exclude:'Height gain', sample:'First jump',criteria:'Land safely'};
    for (const [key, value] of Object.entries(values)) enter(page,key,value);
    page.$('#dlg-actions .primary').click(); await page.idle();
    assert.equal(page.hidden('#dlg'),false);
    assert.match(page.$('#dlg-body').textContent,/Plan was rejected/);
    assert.equal(page.$$('.brief-editor input')[1].checked,false);
    for (const [key, value] of Object.entries(values)) {
      const input = page.$('.brief-editor [name="' + key + '"]');
      assert.equal(input.value,value);
      assert.equal(input.readOnly,stale);
    }
    assert.equal(page.$('#chat-text').value,'My next question');
    assert.equal(posts(page).length,1);
    if (stale) page.$('#dlg-actions .primary').click();
    else page.$('#dlg-actions .secondary').click();
    await page.idle();
    assert.ok(page.hidden('#dlg'));
    assert.equal(posts(page).length,1);
  });
}
