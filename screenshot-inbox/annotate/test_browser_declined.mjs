// A pin the agent declines, with its reason: how the overlay and the inbox
// page show it, and how the user reopens it. See browser.mjs for the set-up;
// run with:
//
//   node --test screenshot-inbox/annotate/test_browser_declined.mjs

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { after, before, test } from 'node:test';
import { ROOT, loadPlaywright, overlay, skipUnless, startRig } from './browser.mjs';

const { pw, why } = await loadPlaywright();
const opts = skipUnless(why);
let rig;
before(async () => { if (pw) rig = await startRig(pw); });
after(async () => { if (rig) await rig.stop(); });

const shadow = 'document.querySelector("inbox-annotate").shadowRoot';
const ghosts = page => page.evaluate(`[...${shadow}.querySelectorAll('.ghosts .pin')].map(n => ({text: n.textContent, cls: n.className, bg: getComputedStyle(n).backgroundColor}))`);
const waitGhost = (page, text, timeout = 6000) => page.waitForFunction(t => [...document.querySelector('inbox-annotate').shadowRoot.querySelectorAll('.ghosts .pin')].some(n => n.textContent === t), text, { timeout });
const waitToast = (page, re, timeout = 6000) => page.waitForFunction(src => {
  const t = document.querySelector('inbox-annotate').shadowRoot.querySelector('.toast');
  return !t.hidden && new RegExp(src).test(t.textContent);
}, re.source, { timeout });
const hideToast = page => page.evaluate(`${shadow}.querySelector('.toast').hidden = true`);
// The pin's stored status and thread.
const stored = (label, n) => JSON.parse(readFileSync(path.join(rig.data, 'feedback', label, 'status.json'), 'utf8')).pins[n];

// Calls to the status endpoint over a stretch of time: the overlay's polling.
async function polls(page, ms) {
  let n = 0;
  const on = r => { if (r.url().includes('/api/feedback/status')) n++; };
  page.on('request', on);
  await page.waitForTimeout(ms);
  page.off('request', on);
  return n;
}

test('a declined pin is announced once with its reason, looks closed, and stops the polling', opts, async () => {
  const page = await rig.page('routes#/a');
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin: rig.appUrl });
  await overlay.toggle(page);
  await overlay.pinAndWrite(page, '#item', 'make it blue');
  await overlay.pinAndWrite(page, '#title', 'bigger title');
  const label = (await overlay.send(page)).match(/F\d+/)[0];
  await hideToast(page);

  rig.cli('feedback', label, '--pin', '1', '--status', 'declined', '--reply', 'Blue is reserved for links in this design system.');
  await waitToast(page, new RegExp(`${label}\\.1 ✕ declined by the agent.*Blue is reserved for links`));
  assert.doesNotMatch(await overlay.toast(page), /\bdone\b/);
  await waitGhost(page, `${label}.1 ✕`);
  await hideToast(page);

  rig.cli('feedback', label, '--pin', '2', '--status', 'done', '--reply', 'Now 32px.');
  await waitToast(page, new RegExp(`${label}\\.2 ✓ done`));
  await waitGhost(page, `${label}.2 ✓`);
  const [declined, done] = await ghosts(page);
  assert.match(declined.cls, /\bdeclined\b/);
  assert.notEqual(declined.bg, done.bg, 'declined does not look done');
  assert.match(await page.evaluate(`${shadow}.querySelector('.replies').textContent`), /1✓ 1✕/);

  // Every pin is closed: no more polling, and no second announcement after a reload.
  assert.equal(await polls(page, 6000), 0, 'stops polling when every pin is done or declined');
  await page.reload();
  await page.waitForFunction(() => window.__inboxAnnotate);
  await overlay.toggle(page);
  await waitGhost(page, `${label}.1 ✕`);
  await page.waitForTimeout(3000);
  assert.doesNotMatch(await overlay.toast(page), /declined|done/, 'announced once');
  assert.deepEqual(page.errors, []);
  await page.context().close();
});

for (const deliver of [true, false]) {
  test(`reopening a declined pin needs a reason, keeps the thread and resumes polling (delivery ${deliver ? 'on' : 'off'})`, opts, async () => {
    const page = await rig.page('routes#/a');
    await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin: rig.appUrl });
    await page.evaluate(d => { window.__inboxAnnotate.state.deliver = d; }, deliver);
    await overlay.toggle(page);
    await overlay.pinAndWrite(page, '#item', 'make it blue');
    const label = (await overlay.send(page)).match(/F\d+/)[0];
    rig.cli('feedback', label, '--pin', '1', '--status', 'declined', '--reply', 'Blue is for links.');
    await waitGhost(page, `${label}.1 ✕`);
    await hideToast(page);

    await page.locator('inbox-annotate .ghosts .pin', { hasText: `${label}.1` }).click();
    const pop = page.locator('inbox-annotate .pop');
    await assert.doesNotReject(pop.waitFor());
    assert.match(await pop.locator('h4').textContent(), /Declined/);
    assert.match(await pop.textContent(), /Blue is for links\./);
    const btn = pop.locator('[data-act="answer"]');
    assert.match(await btn.textContent(), /^Reopen/);

    // No reason: nothing sent.
    const answers = [];
    page.on('request', r => { if (r.url().includes('/api/feedback/answer')) answers.push(r.url()); });
    await btn.click();
    await waitToast(page, /Say why it should be done, to reopen it/);
    assert.equal(answers.length, 0);
    assert.equal(stored(label, 1).status, 'declined');

    await pop.locator('textarea').fill('It is a primary action, not a link.');
    await page.keyboard.press('Enter');
    await waitToast(page, new RegExp(`Answer saved on ${label}\\.1`));
    assert.equal(answers.length, 1);
    assert.equal(answers[0].endsWith('?deliver=0'), !deliver);
    // --no-deliver on the server: the prompt goes to the clipboard either way.
    assert.match(await overlay.toast(page), /prompt copied|copy the prompt/);
    const pin = stored(label, 1);
    assert.equal(pin.status, 'open');
    assert.deepEqual(pin.thread.map(m => [m.from, m.text]), [['agent', 'Blue is for links.'], ['user', 'It is a primary action, not a link.']]);
    await waitGhost(page, `${label}.1`);

    // Open again: the overlay watches for the agent's next answer.
    assert.ok(await polls(page, 6000) >= 1, 'polls again after reopening');
    rig.cli('feedback', label, '--pin', '1', '--status', 'done', '--reply', 'Made it primary.');
    await waitToast(page, new RegExp(`${label}\\.1 ✓ done`));
    assert.deepEqual(page.errors, []);
    await page.context().close();
  });
}

test('the inbox page counts and filters done, declined, open and older batches', opts, async () => {
  const pin = n => ({ n, note: `pin ${n}`, selector: '#item', tag: 'button', point: { x: 10, y: 10 } });
  const at = (...states) => ({ pins: Object.fromEntries(states.map((s, i) => [String(i + 1), { status: s, reply: s === 'open' ? '' : 'r', thread: s === 'open' ? [] : [{ from: 'agent', text: 'r' }] }])) });
  const meta = n => ({ url: `${rig.appUrl}/routes#/a`, origin: rig.appUrl, context: { root: ROOT, project: 'fixture', worktree: 'main' }, pins: Array.from({ length: n }, (_, i) => pin(i + 1)) });
  rig.writeBatch('F50', meta(2), at('done', 'done'));
  rig.writeBatch('F51', meta(2), at('declined', 'declined'));
  rig.writeBatch('F52', meta(2), at('done', 'declined'));
  rig.writeBatch('F53', meta(3), at('open', 'question', 'declined'));
  rig.writeBatch('F54', meta(2));                       // older: no status at all

  const page = await rig.page();
  await page.goto(`${rig.inboxUrl}/#f`);
  const card = l => page.locator('.fcard', { has: page.locator('.lbl', { hasText: new RegExp(`^${l}$`) }) });
  await card('F54').waitFor();
  const shown = async () => (await page.locator('#v-feedback .fcard .lbl').allTextContents()).filter(l => /^F5[0-4]$/.test(l)).sort();
  const status = async l => (await card(l).locator('.fst').textContent()).trim();

  assert.equal(await status('F50'), '2 ✓');
  assert.equal(await status('F51'), '2 ✕');
  assert.equal(await status('F52'), '1 ✓ · 1 ✕');
  assert.equal(await status('F53'), '1 ✕ · 1 ? · 1 open');
  assert.equal(await status('F54'), '2 open');
  assert.match(await card('F51').locator('.fst .declined').getAttribute('title'), /declined by the agent/);

  const want = {
    '': ['F50', 'F51', 'F52', 'F53', 'F54'],
    open: ['F53', 'F54'],
    question: ['F53'],
    done: ['F50'],
    declined: ['F51', 'F52', 'F53'],
    closed: ['F50', 'F51', 'F52'],
  };
  for (const [k, labels] of Object.entries(want)) {
    await page.locator(`.bar2:not([hidden]) [data-status="${k}"]`).click();
    await page.waitForFunction(k => document.querySelector(`.bar2:not([hidden]) [data-status="${k}"]`).getAttribute('aria-selected') === 'true', k);
    assert.deepEqual(await shown(), labels, `filter ${k || 'All'}`);
  }
  // Every refused batch is under some filter, and none is called done.
  for (const l of ['F51', 'F52', 'F53']) assert.ok(!want.done.includes(l));
  // A worktree's count of pins not yet settled leaves the declined and done ones out.
  await page.locator('.bar2:not([hidden]) [data-status=""]').click();
  assert.match(await page.locator('#v-feedback .wsec .wcount').first().textContent(), /· 4 open pins/);
  assert.deepEqual(page.errors, []);
  await page.context().close();
});
