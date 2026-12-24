import test from 'node:test';
import assert from 'node:assert/strict';
import {startServer, loadPage} from './harness.mjs';

let server, page;
test.before(async () => { server = await startServer(); page = await loadPage(server); await page.eval('openProject("infect")'); });
test.after(async () => { if (page) await page.close(); if (server) server.stop(); });
const tab = (name) => page.click(page.$(`.tab[data-tab="${name}"]`));
const sub = (name) => page.click(page.$(`.subtab[data-sub="${name}"]`));
const dlgOpen = () => !page.hidden('#dlg');
const post = (path) => page.calls.filter((c) => c.method === 'POST' && c.path.endsWith(path));
const buttonOf = (root, label) => [...root.querySelectorAll('button')].find((b) => b.textContent.trim() === label);

test('the page boots against the real server with no error toast', () => { assert.ok(!page.toasts().includes('failed to render'), page.toasts()); assert.equal(page.$('#p-name').textContent, 'Infectious Zombies'); });

test('the Spec tab lists the behaviors, and the capability shows who carries it as toggles', async () => {
  tab('spec'); const box = page.$('#spec-body'); assert.match(box.textContent, /Behaviors the coder builds after generation \(5\)/);
  const infection = [...box.querySelectorAll('.behavior')].find((b) => b.textContent.includes('Infection') && b.textContent.includes('capability'));
  assert.ok(infection, 'the Infection capability is shown'); assert.deepEqual([...infection.querySelectorAll('.carriers button')].map((b) => b.textContent), ['✓ Runner', '✓ Spitter', '✓ Brute']);
});

test('the Mobs tab shows each mob with its body plan, its art direction and a working Art button', async () => {
  tab('features'); sub('mobs'); await page.waitFor(() => page.$$('[data-focus^="mob:"]').length === 3, 'three mob cards');
  const brute = page.$('[data-focus="mob:brute"]'); assert.match(brute.querySelector('h4').textContent, /Brute\s*·\s*hostile\s*·\s*primate/);
  assert.match(brute.querySelector('.art-concept').textContent, /chimpanzee/); assert.ok(buttonOf(brute, 'Art'));
  assert.match(page.$('[data-focus="mob:runner"] h4').textContent, /biped/);
});

test('Art opens one form in the page style; Cancel changes nothing and Save writes it', async () => {
  const brute = page.$('[data-focus="mob:brute"]'); const before = post('/set-art').length;
  page.click(buttonOf(brute, 'Art')); await page.waitFor(dlgOpen, 'the art form');
  assert.match(page.$('#dlg-title').textContent, /Art direction: Brute/); assert.equal(page.$$('#dlg-body .dlg-field').length, 4);
  page.click(buttonOf(page.$('#dlg'), 'Cancel')); await page.waitFor(() => !dlgOpen()); assert.equal(post('/set-art').length, before);
  page.click(buttonOf(brute, 'Art')); await page.waitFor(dlgOpen);
  page.$('#dlg-f-0').value = 'A hulking chimpanzee zombie with a cracked tusk'; page.$('#dlg-f-1').value = 'knuckle-walking, cracked tusk, scarred hide';
  page.$('#dlg-f-2').value = 'the Tank from Left 4 Dead'; page.$('#dlg-f-3').value = 'cartoon, bright saturated colours';
  page.click(buttonOf(page.$('#dlg'), 'Save art direction')); await page.waitFor(() => post('/set-art').length === before + 1, 'the save');
  const sent = post('/set-art').at(-1).body; assert.deepEqual([sent.kind, sent.identifier, sent.tags], ['mob', 'brute', ['knuckle-walking', 'cracked tusk', 'scarred hide']]);
  assert.equal(sent.reference, 'the Tank from Left 4 Dead'); assert.deepEqual(sent.avoid, ['cartoon', 'bright saturated colours']);
  await page.waitFor(() => /cracked tusk/.test(page.$('[data-focus="mob:brute"] .art-tags')?.textContent || ''), 'the card to show the new art');
  assert.match(page.$('[data-focus="mob:brute"] .art-source').textContent, /written/);
  await page.waitFor(() => /like: the Tank from Left 4 Dead/.test(page.$('[data-focus="mob:brute"] .art-line')?.textContent || ''), 'the reference under the art line');
  assert.match(page.$('[data-focus="mob:brute"] .art-avoid').textContent, /not: cartoon, bright saturated colours/);
});

test('running an agent asks in the page style, names the runtime in use, and Cancel starts nothing', async () => {
  tab('activity'); const run = await page.waitFor(() => buttonOf(page.$('#now'), 'Run agent') || buttonOf(page.$('#now'), 'Run'), 'a Run button in Now');
  const before = post('/dispatch').length; page.click(run); await page.waitFor(dlgOpen, 'the confirmation');
  assert.match(page.$('#dlg-title').textContent, /Run an agent/); assert.match(page.$('#dlg-body').textContent, /Start ONE Claude Code worker for/);
  page.click(buttonOf(page.$('#dlg'), 'Cancel')); await page.waitFor(() => !dlgOpen()); assert.equal(post('/dispatch').length, before);
});

test('the runtime named in that question follows the runtime selector', async () => {
  page.eval('runtimeId = "antigravity-cli"'); tab('activity'); await page.eval('refreshProject("infect")');
  const run = buttonOf(page.$('#now'), 'Run agent') || buttonOf(page.$('#now'), 'Run'); page.click(run); await page.waitFor(dlgOpen);
  assert.match(page.$('#dlg-body').textContent, /Start ONE Antigravity CLI worker/); assert.match(page.$('#dlg-body').textContent, /Uses your installed Antigravity CLI/);
  page.click(buttonOf(page.$('#dlg'), 'Cancel')); await page.waitFor(() => !dlgOpen());
});

test('removing an item asks first, and the question looks dangerous', async () => {
  page.click(page.$('#project-list .proj[data-pid="draft"]')); await page.waitFor(() => page.$('#p-name').textContent === 'Draft Opal');
  tab('features'); sub('items'); const remove = await page.waitFor(() => buttonOf(page.$('#sub-items'), 'Remove'), 'a Remove button');
  const before = post('/remove-feature').length; page.click(remove); await page.waitFor(dlgOpen);
  assert.ok(page.$('#dlg-actions .danger')); assert.match(page.$('#dlg-body').textContent, /Remove (opal|jade) from the spec/);
  page.click(buttonOf(page.$('#dlg'), 'Cancel')); await page.waitFor(() => !dlgOpen()); assert.equal(post('/remove-feature').length, before);
});

test('every item row has Art and Redesign buttons and its art direction line', async () => {
  page.click(page.$('#project-list .proj[data-pid="quiet"]')); await page.waitFor(() => page.$('#p-name').textContent === 'Quiet Gems'); tab('features'); sub('items');
  await page.waitFor(() => page.$$('#sub-items .feature').length >= 2, 'the item rows'); const rows = page.$$('#sub-items .feature');
  for (const r of rows) { assert.ok(buttonOf(r, 'Art'), 'Art'); assert.ok(buttonOf(r, 'Redesign'), 'Redesign'); assert.ok(r.querySelector('.art-concept').textContent.length > 10, 'the art line'); }
});

test('the Environment view still draws, with the runtime selector', async () => {
  page.click(page.$('#nav-env')); await page.waitFor(() => page.$('#env-provider') && page.$('#env-provider').options.length >= 3, 'the runtime options');
  assert.ok([...page.$('#env-provider').options].some((o) => /Antigravity/.test(o.textContent)));
});

test('Activity never hands the user a command: a worker\'s commands are not shown, its questions are, in words', async () => {
  const run = (id, needs_user) => ({id, state: 'DONE', role: 'coder', task_id: 'infect:CHANGE:x:' + id, created_at: 10 + id, finished_at: 20 + id, duration_s: 5, handoff: {scope: 'did it', needs_user}});
  await page.eval(`renderRuns({runs_all: ${JSON.stringify([run(1, ['craftctl build infect', 'craftctl gametest infect']), run(2, ['python -m mod_orchestra.cli build infect', 'Which block should it drop from?']), run(3, [])])}, evidence: []})`);
  const cards = [...page.$('#runs-list').querySelectorAll('.run')], of = (id) => cards.find((c) => c.dataset.run === String(id));
  assert.equal(cards.length, 3);
  assert.equal(of(1).querySelector('.needs'), null, 'a run that only listed commands shows no box at all');
  assert.equal(of(3).querySelector('.needs'), null);
  const box = of(2).querySelector('.needs');
  assert.match(box.textContent, /The worker asked you:/); assert.match(box.textContent, /Which block should it drop from\?/);
  assert.doesNotMatch(page.$('#runs-list').textContent, /craftctl|mod_orchestra\.cli|see Now for the button/);
  assert.equal(box.querySelector('button'), null, 'nothing to copy: it is a question, not a command'); assert.equal(box.querySelector('code'), null);
});

test('a worker that stopped to ask can be answered where the question is', async () => {
  const run = {id: 7, state: 'WAITING_USER', role: 'coder', task_id: 'infect:CHANGE:x:7', created_at: 30, finished_at: 40, duration_s: 5, handoff: {scope: 'stopped', needs_user: ['Which block should it drop from?']}};
  const old = {...run, id: 6, created_at: 10, finished_at: 20};
  await page.eval(`renderRuns({id: 'infect', runs_all: ${JSON.stringify([old, run])}, evidence: [], tasks: [{id: 'infect:CHANGE:x:7', role: 'coder', state: 'WAITING_USER', title: 'Change x'}]})`);
  const cards = [...page.$('#runs-list').querySelectorAll('.run')];
  const latest = cards.find((c) => c.dataset.run === '7'), earlier = cards.find((c) => c.dataset.run === '6');
  assert.equal(earlier.querySelector('.answer-form'), null, 'only the newest run of the task offers the answer');
  const form = latest.querySelector('.answer-form'); assert.ok(form, 'the answer box sits under the question');
  const box = form.querySelector('textarea'), send = form.querySelector('button');
  const before = page.calls.length; page.click(send);
  await page.waitFor(() => /Write your answer first/.test(form.textContent), 'an empty answer is refused in place');
  assert.equal(page.calls.slice(before).filter((c) => c.method === 'POST').length, 0);
  box.value = ' from the ruby ore '; box.dispatchEvent(new page.w.Event('input')); assert.doesNotMatch(form.textContent, /Write your answer first/);
  page.click(send);
  await page.waitFor(() => page.calls.slice(before).some((c) => c.method === 'POST' && /\/api\/task\/.*\/answer$/.test(c.path)), 'the answer is sent');
  const sent = page.calls.slice(before).find((c) => c.method === 'POST' && /\/answer$/.test(c.path));
  assert.equal(sent.body.text, 'from the ruby ore'); assert.match(decodeURIComponent(sent.path), /infect:CHANGE:x:7/);
  await page.eval(`renderRuns({id: 'infect', runs_all: ${JSON.stringify([run])}, evidence: [], tasks: [{id: 'infect:CHANGE:x:7', role: 'coder', state: 'READY', title: 'Change x'}]})`);
  assert.equal(page.$('#runs-list').querySelector('.answer-form'), null, 'answered: the task is ready and the box is gone');
});

test('each project in the sidebar has a three-dot menu, and Delete lives there', async () => {
  await page.eval('renderProjectList()'); await page.waitFor(() => page.$$('#project-list .proj-wrap').length >= 2, 'the list');
  assert.equal(page.$('#p-delete'), null, 'the Delete button left the project header');
  const wraps = page.$$('#project-list .proj-wrap'), wrap = wraps.find((w) => w.querySelector('.proj').dataset.pid === 'draft'), other = wraps.find((w) => w !== wrap);
  const more = wrap.querySelector('.proj-more'), menu = wrap.querySelector('.proj-menu');
  assert.equal(more.textContent, '\u22EE'); assert.match(more.getAttribute('aria-label'), /More options for /); assert.equal(more.getAttribute('aria-expanded'), 'false'); assert.ok(menu.hidden);
  assert.ok(more.compareDocumentPosition(wrap.querySelector('.proj .dot')) & 2, 'the dots come after the status light');
  const open = page.$('#p-name').textContent;
  page.click(more);
  assert.equal(more.getAttribute('aria-expanded'), 'true'); assert.ok(!menu.hidden); assert.equal(page.$('#p-name').textContent, open, 'opening the menu does not open the project');
  assert.deepEqual([...menu.querySelectorAll('[role=menuitem]')].map((b) => b.textContent), ['Make a backup', 'Backups\u2026', 'Delete project\u2026']);
  page.click(other.querySelector('.proj-more'));
  assert.ok(menu.hidden, 'one menu at a time'); assert.ok(!other.querySelector('.proj-menu').hidden);
  page.click(page.$('#p-name')); assert.ok(other.querySelector('.proj-menu').hidden, 'a click elsewhere closes it');
  const del = menu.querySelector('[data-action=delete]');
  assert.ok(del.classList.contains('is-risky') && !del.classList.contains('danger'), 'red text in the menu, never the filled red button of the dialogs');
  page.click(more); page.click(menu.querySelector('[data-action=delete]'));
  assert.ok(menu.hidden); assert.ok(!page.hidden('#modal-delete'));
  assert.equal(page.$('#del-id').textContent, 'draft', 'the dialog is about the project whose menu was used, not the open one'); assert.notEqual(page.$('#del-name').textContent, '');
  await page.eval('closeModal("modal-delete")');
});

test('backups from the project menu: make one, see it, restore it, delete it (against the real server)', async () => {
  await page.eval('renderProjectList()'); await page.waitFor(() => page.$$('#project-list .proj-wrap').length >= 2, 'the list');
  const wrap = page.$$('#project-list .proj-wrap').find((w) => w.querySelector('.proj').dataset.pid === 'draft');
  page.click(wrap.querySelector('.proj-more')); page.click(wrap.querySelector('[data-action=backups]'));
  await page.waitFor(() => !page.hidden('#modal-backups') && /No backups yet/.test(page.$('#bk-list').textContent), 'the empty list');
  page.$('#bk-note').value = 'before the big change'; page.click(page.$('#bk-make'));
  await page.waitFor(() => page.$$('#bk-list .bk-row').length === 1, 'the new backup in the list');
  const row = () => page.$('#bk-list .bk-row');
  assert.match(row().textContent, /before the big change/); assert.match(row().textContent, /files/); assert.equal(page.$('#bk-note').value, '');
  const button = (label) => row() && [...row().querySelectorAll('button')].find((b) => b.textContent === label);
  page.click(button('Restore'));
  assert.match(row().textContent, /Replace the project with this backup\? A backup of now is made first\./, 'asked in place, no popup');
  page.click(button('Cancel')); await page.waitFor(() => button('Restore') && !/Replace the project/.test(row().textContent), 'cancelled');
  page.click(button('Restore')); page.click(button('Yes, restore'));
  await page.waitFor(() => page.$$('#bk-list .bk-row').length === 2, 'the restore made its own backup of the present first');
  assert.match(page.$('#bk-list').textContent, /before restoring/); assert.match(page.$('#bk-list').textContent, /made automatically/);
  for (let left = 2; left > 0; left--) {
    await page.waitFor(() => button('Delete'), 'the row is drawn'); page.click(button('Delete')); page.click(button('Yes, delete'));
    // drawBackups empties the list while the GET is in flight, before drawing the empty state.
    await page.waitFor(() => page.$$('#bk-list .bk-row').length === left - 1 &&
      (left > 1 || page.$('#bk-list > .muted')), 'one fewer backup after the list reloads');
  }
  assert.match(page.$('#bk-list').textContent, /No backups yet/);
  await page.eval('closeModal("modal-backups")');
});

test('Environment: a model for every role and one per role, saved for the runtime in force', async () => {
  page.click(page.$('#nav-env')); await page.waitFor(() => page.$('#env-role-rows') && page.$('#env-role-rows').querySelectorAll('input').length >= 6, 'a box per role');
  assert.ok(!page.hidden('#env-model-row'), 'the model for every role is offered for Claude Code too');
  const boxes = [...page.$('#env-role-rows').querySelectorAll('input')], of = (role) => boxes.find((b) => b.dataset.role === role);
  assert.ok(of('coordinator') && of('coder') && of('designer') && of('researcher')); assert.match(page.$('#env-roles-note').textContent, /every role uses the model above/);
  of('coordinator').value = ' light-one ';
  const before = page.calls.length; page.click(page.$('#env-roles-save'));
  await page.waitFor(() => page.calls.slice(before).some((c) => c.method === 'POST' && c.path === '/api/settings'), 'the save');
  const sent = page.calls.slice(before).find((c) => c.method === 'POST' && c.path === '/api/settings').body.role_models;
  assert.equal(sent.coordinator, 'light-one'); assert.equal(sent.coder, '');
  await page.waitFor(() => /1 role on a model of its own/.test(page.$('#env-roles-note').textContent), 'the note');
  assert.equal([...page.$('#env-role-rows').querySelectorAll('input')].find((b) => b.dataset.role === 'coordinator').value, 'light-one');
  for (const b of page.$('#env-role-rows').querySelectorAll('input')) b.value = '';
  page.click(page.$('#env-roles-save')); await page.waitFor(() => /every role uses the model above/.test(page.$('#env-roles-note').textContent), 'cleared');
});

test('across the whole tour the page used no native popup and raised no render error', () => { assert.deepEqual(page.popups, []); assert.ok(!/failed to render/.test(page.toasts()), page.toasts()); });
