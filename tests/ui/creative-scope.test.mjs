import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

let server;
test.before(async () => { server = await startServer(); });
test.after(() => server?.stop());
const posts = page => page.calls.filter(c => c.method === 'POST');
function change(page, selector, value) {
  const field = page.$(selector);
  assert.ok(!field.disabled);
  field.value = value;
  field.dispatchEvent(new page.w.Event('change', {bubbles:true}));
}

test('scope persists per project without dispatching a worker or overwriting a draft', async t => {
  const page = await loadPage(server, {overrides:{'/api/projects':[]}, settle:false});
  t.after(() => page.close());
  await page.waitFor(() => !page.hidden('#view-new'));
  delete page.overrides['/api/projects'];
  assert.equal(page.$('#new-scope').value, 'medium');
  change(page, '#new-scope', 'custom');
  page.$('#new-name').value = 'Blue Star';
  page.$('#new-idea').value = 'Four classes with armor powers';
  page.$('#new-form').dispatchEvent(new page.w.Event('submit', {cancelable:true}));
  await page.waitFor(() => !page.$('#chat-scope').disabled && page.$('#chat-scope').value === 'custom', 'custom scope');
  await page.idle();
  assert.equal(page.$('#new-scope').value, 'medium');
  page.$('#chat-text').value = 'Only at night';
  change(page, '#chat-scope', 'minimal');
  assert.ok(page.$('#chat-send').disabled && page.$('#chat-save').disabled);
  await page.idle();
  assert.equal(page.$('#chat-text').value, 'Only at night');
  await page.eval('openProject("infect")'); await page.idle();
  assert.equal(page.$('#chat-scope').value, 'medium');
  await page.eval('openProject("blue_star")'); await page.idle();
  assert.equal(page.$('#chat-scope').value, 'minimal');
  assert.equal(page.$('#chat-text').value, 'Only at night');
  assert.deepEqual(posts(page).map(c => c.path), ['/api/projects/preview', '/api/projects', '/api/project/blue_star/chat-scope']);
});

const choice = {kind:'decision', question:'What grants powers?', a:'Your class', b:'Your gear', both:true};

test('a simple player outcome stays one sentence across multiple steps, with separate launch and disclosure', async t => {
  const summary = 'Press Jump in midair to jump a second time.';
  const reply = 'Original explanation. '.repeat(18) + 'Warning: this replaces existing data.';
  const plan = {turn:'jump', result:'Developer overview', outcomes:[{summary, details:[], steps:[1,2]}],
    steps:[{step:1, action:'feature', title:'Handler', text:'Airborne detection'},
           {step:2, action:'feature', title:'State', text:'Landing reset', attachments:['moves.png']}]};
  const state = {plan, messages:[{id:8,role:'coordinator',text:reply,meta:{plan:true}}]};
  const page = await loadPage(server, {overrides:{'/api/project/infect/chat':state}});
  t.after(() => page.close());
  await page.eval('openProject("infect")'); await page.idle();
  assert.equal(page.$('.plan-result').textContent, summary);
  assert.equal(page.$('.plan-facts'), null);
  assert.equal(page.$('.plan-development').open,false);
  assert.match(page.$('.plan-development').textContent,/Airborne detection.*Landing reset/);
  assert.match(page.$('.plan-development').textContent,/2 steps · Code 2/);
  assert.equal(page.$('.plan-files').closest('details'), null);
  assert.equal(page.$('#chat-launch').closest('details'), null);
  assert.equal(page.$('.coordinator .chat-text').textContent, reply);
  assert.equal(page.$('.plan-message'),null, 'a unique warning stays visible');
  assert.match(page.$('.plan-development').textContent,/Developer overview/);
  page.$('.plan-development summary').click();
  await page.eval('chatRefresh("infect")');
  assert.equal(page.$('.plan-development').open,true);
  plan.turn = 'different';
  plan.outcomes[0].steps = [1];
  await page.eval('chatRefresh("infect")');
  assert.equal(page.$('.plan-result').textContent, plan.result, 'incomplete coverage falls back');
  assert.equal(page.$('.plan-development').open,false);
  delete plan.outcomes;
  plan.result = reply;
  await page.eval('chatRefresh("infect")');
  assert.equal(page.$('.plan-result').textContent,reply);
  assert.equal(page.$('.plan-message .chat-text').textContent,reply);
  page.$('.plan-message summary').click();
  await page.eval('chatRefresh("infect")');
  assert.equal(page.$('.plan-message').open,true);
  assert.equal(posts(page).length, 0);
});

test('disclosures use real step numbers and partial goals never read as finished', async t => {
  const steps = [{step:2,action:'feature',text:'Inputs'},{step:5,action:'change',text:'Render',attachments:['ring.png']}];
  const plan = {turn:'shield',steps,outcomes:[
    {summary:'Raise a shield.',details:[],steps:[2]},
    {summary:'Draw the field.',details:[],steps:[2,5]}]};
  const state = {plan,messages:[]};
  const page = await loadPage(server, {overrides:{'/api/project/infect/chat':state}});
  t.after(() => page.close());
  await page.eval('openProject("infect")'); await page.idle();
  assert.deepEqual(page.$$('.plan-steps li').map(li => li.value), [2,5]);
  assert.match(page.$('.plan-sharing').textContent,/Step 5 .*ring.png/);
  plan.launched = {applied:[]};
  plan.progress = {state:'done',done:1,total:1,steps:[
    {step:2,status:'done'}, {step:5,status:'skipped',error:'Missing texture'}]};
  state.messages.push({role:'system',text:'One step finished. Skipped 5.',meta:{completion:{
    done:1,skipped:[5],checks:['Raise a shield.'],model:false}}});
  await page.eval('chatRefresh("infect")');
  assert.equal(page.$$('.plan-outcome .plan-problems').length,1);
  assert.match(page.$$('.plan-outcome')[1].textContent,/Incomplete/);
  assert.match(page.$('.plan-progress').textContent,/Partial.*Skipped: 5/);
  assert.equal(page.$('.plan-error').closest('details'),null);
  change(page,'#language-projects','es');
  assert.match(page.$('.plan-progress').textContent,/Plan parcial/);
  assert.match(page.$('.chat-msg.system').textContent,/Pasos omitidos · 5/);
  assert.equal(posts(page).length,0);
});

test('review compares outcomes in both languages with safe, independently expandable facts', async t => {
  const steps = [{step:1,action:'feature',text:'private implementation'}];
  const shield = {summary:'Right-click to toggle protection.',details:['Repair at an anvil.'],steps:[1]};
  const state = {messages:[], plan:{turn:'old',steps,outcomes:[shield]},
    review:{revision:'pending',candidate:{turn:'new',steps,outcomes:[shield,
      {summary:'New <img src=x> effect.',details:['<b>Invisible while idle.</b>'],steps:[1]}]}}};
  const page = await loadPage(server, {overrides:{'/api/project/infect/chat':state}});
  t.after(() => page.close());
  await page.eval('openProject("infect")'); await page.idle();
  assert.equal(page.$$('.plan-review .plan-facts').length,3);
  assert.equal(page.$('.plan-review img, .plan-facts b, #chat-launch'), null);
  page.$$('.plan-facts summary')[2].click();
  await page.eval('chatRefresh("infect")');
  change(page, '#language-projects', 'es');
  assert.deepEqual(page.$$('.plan-facts').map(e => e.open), [false,false,true]);
  assert.equal(page.$('.plan-facts[open] summary').textContent,'Detalles');
  assert.match(page.$('.plan-facts[open] li').textContent,/^<b>/);
  assert.match(page.$('.plan-development summary').textContent,/Ver 1 paso/);
  assert.equal(posts(page).length, 0);
});
test('chat and plan keep their own places across refreshes, revisions and follow-up questions', async t => {
  const steps = [{step:1,action:'feature',text:'Ability implementation'}];
  const state = {messages:[{role:'user',id:1,text:'Add a barrier.'}]};
  const page = await loadPage(server, {overrides:{'/api/project/infect/chat':state}});
  t.after(() => page.close());
  await page.eval('openProject("infect")');
  await page.idle();
  const refresh = async () => { await page.eval('chatRefresh("infect")'); await page.idle(); };
  const selected = () => page.$('#chat-panes [aria-pressed=true]').getAttribute('aria-controls');
  assert.ok(page.$('.chat-right.hidden'));
  const draft = page.$('#chat-text');
  draft.focus();
  draft.value = 'Can I change it?';
  draft.setSelectionRange(2,6);
  state.plan = {turn:'initial',result:'Barrier',steps};
  await refresh();
  assert.ok(page.$('.chat-right:not(.hidden) #chat-launch'));
  assert.equal(page.$('#chat-plan-title').textContent,'Current plan');
  page.$('#chat-panes button:last-child').click();
  for (let i=1; i<=3; i++) {
    const result = 'Barrier duration ' + i;
    state.review = {revision:'change-' + i,candidate:{turn:'next',result,steps}};
    await refresh();
    assert.equal(page.$('#chat-plan-title').textContent,'Revised plan');
    assert.equal(page.$('.plan-scroll').scrollTop,0);
    assert.equal(page.$('.plan-compare').open,false);
    assert.equal(page.$('.plan-scroll > .plan-brief .plan-result').textContent,result);
    assert.equal(page.$('#chat-launch'),null);
    assert.equal(page.doc.activeElement,draft);
    assert.equal(draft.value,'Can I change it?');
    assert.deepEqual([draft.selectionStart,draft.selectionEnd],[2,6]);
    page.$('.plan-compare summary').click();
    page.$('.plan-scroll').scrollTop = 130;
    await refresh();
    assert.equal(page.$('.plan-scroll').scrollTop,130);
    assert.ok(page.$('.plan-compare').open);
    assert.equal(selected(),'chat-plan');
  }
  state.messages.push({role:'coordinator',id:2,text:'Cooldown means waiting to use it again.'});
  await refresh();
  assert.equal(selected(),'chat-messages');
  assert.match(page.$('#chat-messages').textContent,/Cooldown/);
  page.$('#chat-panes button:last-child').click();
  await refresh();
  assert.equal(selected(),'chat-plan');
  state.review = null;
  state.plan = null;
  await refresh();
  assert.ok(page.$('.chat-right.hidden'));
  assert.equal(selected(),'chat-messages');
  assert.equal(posts(page).length,0);
});

function view(options, role='coordinator') {
  return {messages:[{role, id:12, text:options.question, meta:{choice:options}}], pending_revision:'current'};
}

test('ship buttons stage an editable response and preserve notes until explicit Send', async t => {
  const root = '/api/project/infect';
  const page = await loadPage(server, {overrides:{
    [root + '/chat']:view(choice), [root + '/chat-send']:{started:true}
  }});
  t.after(() => page.close());
  await page.eval('openProject("infect")'); await page.idle();
  const group = page.$('#chat-choice'), ta = page.$('#chat-text');
  assert.equal(group.getAttribute('aria-labelledby'), 'choice-question');
  assert.deepEqual(page.$$('#chat-choice img').map(i => i.getAttribute('src')), ['/ship-scout.png', '/ship-orbiter.png']);
  for (const img of page.$$('#chat-choice img')) {
    const res = await fetch(img.src);
    assert.equal(res.headers.get('content-type'), 'image/png');
    assert.ok((await res.arrayBuffer()).byteLength > 100);
  }
  const pick = key => page.$('#chat-choice [data-answer=' + key + ']');
  ta.value = 'Only at night';
  for (const button of group.querySelectorAll('button')) {
    assert.equal(button.type, 'button');
    assert.equal(button.tabIndex, 0);
  }
  pick('a').click();
  assert.equal(ta.value, 'Your class\nOnly at night');
  assert.equal(pick('a').getAttribute('aria-pressed'), 'true');
  await page.eval('chatRefresh("infect")');
  assert.equal(pick('a').getAttribute('aria-pressed'), 'true');
  pick('b').click();
  assert.equal(ta.value, 'Your gear\nOnly at night');
  assert.equal(page.$('#chat-choice').dataset.pick, 'b');
  change(page, '#language-home', 'es');
  assert.equal(pick('both').textContent, 'Ambas');
  assert.equal(pick('other').textContent, 'Otra idea');
  assert.deepEqual(page.$$('#chat-scope option').map(n => n.textContent), ['Mínimo','Medio','A medida']);
  pick('other').click();
  assert.equal(page.doc.activeElement, ta);
  assert.equal(ta.value, 'Only at night');
  pick('both').click();
  assert.equal(ta.value, 'Your class + Your gear\nOnly at night');
  assert.equal(posts(page).length, 0);
  ta.value += ' with a torch';
  page.$('#chat-send').click(); await page.idle();
  assert.deepEqual(posts(page).map(c => c.path), [root + '/chat-send']);
  assert.equal(posts(page)[0].body.text, 'Your class + Your gear\nOnly at night with a torch');
});

test('incompatible options omit Both, render untrusted text safely, and retire after an answer', async t => {
  const route = '/api/project/infect/chat';
  const state = view({...choice, both:false, a:'<img src=x onerror=bad()>'}, 'interpreter');
  const page = await loadPage(server, {overrides:{[route]:state}});
  t.after(() => page.close());
  await page.eval('openProject("infect")'); await page.idle();
  assert.equal(page.$('#chat-choice [data-answer=both]'), null);
  assert.equal(page.$$('#chat-choice img').length, 2);
  assert.match(page.$('#chat-choice').textContent, /<img src=x/);
  state.messages.push({role:'user', id:13, text:'Only the first', meta:{}});
  await page.eval('chatRefresh("infect")');
  assert.equal(page.$('#chat-choice'), null);
  assert.match(page.$('#chat-messages').textContent, /Your gear/);
  assert.equal(posts(page).length, 0);
});

test('a local draft clarification credits BlockMinion and stages notes without sending', async t => {
  const page = await loadPage(server, {overrides:{
    '/api/project/draft/chat':view({...choice, fallback:true}, 'interpreter')
  }});
  t.after(() => page.close());
  await page.eval('openProject("draft")'); await page.idle();
  assert.equal(page.$('#chat-messages .chat-who').textContent, 'BlockMinion');
  assert.equal(page.$$('.choice-ship').length, 2);
  page.$('#chat-text').value = 'Only at night';
  page.$('#chat-choice [data-answer=b]').click();
  assert.equal(page.$('#chat-text').value, 'Your gear\nOnly at night');
  assert.equal(posts(page).length, 0);
});

test('clarifying protects the original and a new plan requires a separate decision before launch', async t => {
  const root = '/api/project/infect';
  const state = view({...choice, fallback:true});
  state.plan = {turn:'original', result:'A night shield', steps:[{step:1, action:'feature', title:'Barrier'}]};
  state.review = {revision:'pending', candidate:null};
  const page = await loadPage(server, {overrides:{
    [root + '/chat']:state, [root + '/chat-review']:{reviewed:true}, [root + '/chat-discard']:{}
  }});
  t.after(() => page.close());
  await page.eval('openProject("infect")'); await page.idle();
  const refresh = async () => { await page.eval('chatRefresh("infect")'); await page.idle(); };
  assert.equal(page.$('#chat-messages .chat-who').textContent, 'BlockMinion');
  assert.ok(page.$('#chat-choice'));
  assert.equal(page.$('#chat-launch'), null);
  assert.equal(page.$$('.plan-review button').length, 1);
  assert.match(page.$('.plan-review').textContent, /A night shield/);
  state.review = {revision:'second', candidate:{result:'Shield <img src=x>', steps:[{step:1, action:'feature', title:'Moonlight'}]}};
  state.pending_turn = 'another';
  await refresh();
  assert.ok(page.$$('.plan-review button').every(b => b.disabled));
  state.pending_turn = null;
  await refresh();
  assert.deepEqual(page.$$('.plan-review .plan-result').map(e => e.textContent), ['A night shield','Shield <img src=x>']);
  assert.equal(page.$('#chat-plan img, #chat-launch'), null);
  assert.equal(page.$$('.plan-review .plan-development').length, 2);
  assert.equal(page.$('.plan-compare .plan-result').textContent, 'A night shield');
  const old = page.$('.plan-review .primary');
  await refresh();
  old.click();
  assert.equal(posts(page).length, 0);
  change(page, '#language-projects', 'es');
  assert.equal(page.$('.plan-review .primary').textContent, 'Usar plan revisado');
  page.$('.plan-review .primary').click(); await page.idle();
  state.review.revision = 'third';
  await refresh();
  page.$('.plan-review .secondary').click(); await page.idle();
  assert.deepEqual(posts(page).map(c => [c.path,c.body]), [
    [root + '/chat-review',{revision:'second',decision:'replace'}],
    [root + '/chat-review',{revision:'third',decision:'keep'}]
  ]);
  delete state.review;
  state.plan.discard_revision = 'current';
  await refresh();
  assert.ok(page.$('#chat-launch'));
  page.$('#chat-plan .secondary').click(); await page.idle();
  assert.deepEqual(posts(page).at(-1).body, {revision:'current'});
});

test('incomplete animation and card fields cannot hide either plan decision', async t => {
  const root = '/api/project/infect';
  const state = {
    messages:[
      {role:'system',text:'Kept the current plan.',meta:{plan_decision:'keep'}},
      {role:'system',text:'Selected the revised plan. Nothing has started.',meta:{plan_decision:'replace'}}
    ],
    plan:{result:'Original',steps:[{action:'animate',cards:'shield',anims:{},attachments:'file'}]},
    review:{revision:'checked',candidate:{result:'Next',steps:[
      {action:'animate',cards:[null,'shield'],anims:[null,{name:'shine'}],references:'bad'}, null
    ]}}
  };
  const page = await loadPage(server, {overrides:{[root + '/chat']:state,[root + '/chat-review']:{reviewed:true}}});
  t.after(() => page.close());
  await page.eval('openProject("infect")'); await page.idle();
  assert.match(page.$('.plan-review').textContent, /shield.*shine/);
  assert.deepEqual(page.$$('.plan-review button').map(b => b.textContent), ['Use revised plan','Keep current plan']);
  assert.equal(page.$('#chat-launch'), null);
  change(page, '#language-projects', 'es');
  assert.match(page.$('#chat-messages').textContent, /conservó el plan actual.*seleccionó el plan revisado/);
  page.$('.plan-review .secondary').click(); await page.idle();
  assert.deepEqual(posts(page).map(c => c.body), [{revision:'checked',decision:'keep'}]);
});
