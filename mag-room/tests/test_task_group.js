#!/usr/bin/env node
// Browser timeline regression: the steps of an answer are ONE expandable
// history, with its live browser outside the fold. jsdom also checks a
// 390px mobile content surface (real Chrome layout is a separate smoke run).
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const { JSDOM } = require('jsdom');
const root = path.join(__dirname, '..', 'web', 'app');
const read = (f) => fs.readFileSync(path.join(root, f), 'utf8');
const messages = read('messages.js').replace(/\}\)\(\);\s*$/, 'window.__testGoalTimeline = {renderAll, upsert, refreshGroup};})();');
assert(messages.includes('__testGoalTimeline'), 'test hooks must load inside the timeline closure');
const html = `<!doctype html><html><head><style>${read('app.css')}</style></head><body>
<main id="scroll" style="width:390px"><button id="older" hidden></button>
<div id="empty" hidden></div><div id="list"></div><div id="activity"></div></main>
<button id="jump" hidden><span></span></button>
<script>
window.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
window.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
</script>
<script>${read('core.js').replace(/<\/script/gi, '<\\/script')}</script>
<script>${messages.replace(/<\/script/gi, '<\\/script')}</script>
</body></html>`;
const dom = new JSDOM(html, { url: 'https://mag.test/', pretendToBeVisual: true, runScripts: 'dangerously' });
const { window } = dom, { document, MAG } = window;
if (document.readyState !== 'complete') document.dispatchEvent(new window.Event('DOMContentLoaded'));
const S = MAG.state, test = window.__testGoalTimeline;
assert(test && typeof test.renderAll === 'function', 'timeline test hook not installed');
S.you = { role: 'owner', name: 'Chris' };
S.bots = [{ id: 'lena', name: 'Gemma' }];
MAG.liveView = (bot) => {
  const node = document.createElement('div');
  node.className = 'live'; node.dataset.bot = bot;
  return {node, stop() {}};
};
const t = 1731770000000;
const step = (tool, title, state, started, ended, approval) =>
  ({ k: 'step', tool, title, state, t0: started, t1: ended,
      input: {}, output: '', ...(approval ? { approval } : {}) });
const first = {
  id: '0002', from: 'lena', role: 'bot',
  ts: t, state: 'streaming', parts: [
    step('browser_open', 'Öffnet eine Seite', 'ok', t, t + 3000),
    step('browser_type', 'Tippt Suchbegriff', 'running', t + 3000, null),
  ], text: '',
};
S.messages.set(first.id, first);
test.renderAll();
let groups = document.querySelectorAll('.goal-group');
assert.strictEqual(groups.length, 1, 'one answer -> one group, not two cards');
assert(groups[0].open, 'live task defaults expanded');
assert(groups[0].classList.contains('running'));
assert.strictEqual(groups[0].querySelector('.goal-count').textContent, '2 Schritte');
assert.strictEqual(groups[0].querySelectorAll('.goal-steps > .step').length, 2);
assert.strictEqual(groups[0].querySelectorAll('.goal-steps > .step.current').length, 1);
assert.strictEqual(groups[0].querySelector('.step.current .title').textContent, 'Tippt Suchbegriff');
assert.strictEqual(window.getComputedStyle(groups[0].querySelector('.step:not(.current)')).display, 'none',
                   'while running, old steps must not fill the chat');
assert.strictEqual(document.querySelectorAll('.goal-browser').length, 1);
assert.strictEqual(groups[0].contains(document.querySelector('.goal-browser')), false,
                   'live browser must be available BELOW the foldable step history');
assert(document.querySelector('.goal-browser').open, 'live browser available while working');

groups[0].querySelector('summary').click();
assert(!groups[0].open);
// A human approval is inside the current step and must remain actionable.
first.parts.push(step('consent', 'Braucht Freigabe', 'running', t + 4000, null, {
  id: 'approval1', server: 'example', tool: 'write', args: '{}',
}));
test.upsert(first, false);
assert(document.querySelector('.goal-group .step.current.asking .ask'),
       'approval card cannot be hidden by collapsing old work');

assert(document.querySelector('.goal-group').open, 'a new approval reopens collapsed work');
assert.equal(document.querySelector('.goal-status').textContent, 'Freigabe nötig');
const allow = document.querySelector('.goal-group .ask .yes');
MAG.api = async () => { throw Error('offline'); };
allow.click();
assert(allow.disabled);
const approvalRestored = new Promise(resolve => setImmediate(resolve)).then(() => assert(!allow.disabled, 'can decide after transport failure'));

// A later answer has a group of its own; the first one stays as it was.
first.state = 'done';
first.parts[1].state = 'ok'; first.parts[1].t1 = t + 6000;
first.parts[2].state = 'ok'; first.parts[2].t1 = t + 7000;
const second = {id: '0003', from: 'lena', role: 'bot', ts: t + 7000,
  state: 'streaming', parts: [step('browser_scroll','Scrollt auf der Seite','running',t+7000,null)], text: ''};
S.messages.set(second.id, second);
test.upsert(first, false);
test.upsert(second, true);
const group = (m) => document.querySelector('[data-id="' + m.id + '"] .goal-group');
const status = (m) => group(m).querySelector('.goal-status').textContent;
assert.strictEqual(document.querySelectorAll('.goal-group').length, 2, 'one group per answer');
assert.strictEqual(group(first).querySelector('.goal-count').textContent, '3 Schritte');
assert.strictEqual(group(second).querySelector('.step.current .title').textContent, 'Scrollt auf der Seite');
assert.strictEqual(status(first), 'Ausgeführt');
assert.strictEqual(status(second), 'Läuft');
assert.strictEqual(group(first).open, false, 'a finished answer is collapsed');

// Once finished, the history is collapsed, but the browser remains.
second.parts[0].state = 'ok'; second.parts[0].t1 = t + 8000;
second.state = 'done';
test.upsert(second, false);
assert.strictEqual(group(second).open, false, 'finished work auto-collapses');
assert(group(second).querySelector('.goal-duration').textContent, 'duration not visible');
const launcher = () => document.querySelector('[data-id="0003"] .goal-browser');
assert(launcher(), 'collapsed history must not hide browser launcher');
group(second).querySelector('summary').click();
assert(group(second).open && group(second).classList.contains('history-open'), 'history is expandable on tap');
test.upsert(second, false);
assert(group(second).open, 'user expansion survives a refreshed message');

// "Live bedienen" holds: Chris opens the browser of finished work, and
// later step updates neither close it nor move the live node he touches.
const browser = launcher();
assert.strictEqual(browser.open, false, 'finished work: browser launcher closed');
browser.querySelector('summary').click();
assert(browser.open, 'a tap opens the live browser');
browser.dispatchEvent(new window.Event('toggle'));
const live = browser.querySelector('.live');
assert(live, 'opening attaches the live view');
test.refreshGroup(second);
assert.strictEqual(launcher(), browser, 'a step update keeps the browser in place');
assert(browser.open, 'a step update does not close what Chris opened');
assert.strictEqual(browser.querySelector('.live'), live, 'the live node is not moved');
test.upsert(second, false);
assert(launcher().open, 'his choice survives a rebuilt message');

// Mobile: stable narrow layout, no forced minimum widths or hidden live controls.
assert(read('app.css').includes('@media (max-width: 430px)'), 'phone-specific compact group style missing');
assert(read('app.css').includes('.goal-browser-slot > .live { width: 100%; max-width: 100%'),
       'live browser must remain inside available phone width');
assert.strictEqual(document.getElementById('scroll').style.width, '390px');

// A reader only 20px above the end must never be forcibly re-pinned by a
// 2px layout/scroll-anchoring correction, including within the old 70px zone.
const scroll = document.getElementById('scroll'), jump = document.getElementById('jump');
Object.defineProperty(scroll, 'scrollHeight', { configurable: true, get: () => 1000 });
Object.defineProperty(scroll, 'clientHeight', { configurable: true, get: () => 400 });
scroll.scrollTop = 600;
scroll.dispatchEvent(new window.Event('scroll'));
scroll.dispatchEvent(new window.WheelEvent('wheel', { deltaY: -20, bubbles: true }));
scroll.scrollTop = 580;
scroll.dispatchEvent(new window.Event('scroll'));
assert.strictEqual(jump.hidden, false, 'deliberate UP gesture must unpin within 70px');
test.upsert(first, false);
assert.strictEqual(scroll.scrollTop, 580, 'incoming updates must not yank the reader to the bottom');
scroll.scrollTop = 582; // DOM layout/scroll anchoring, NOT new user input
scroll.dispatchEvent(new window.Event('scroll'));
assert.strictEqual(jump.hidden, false, 'programmatic +2px cannot auto-attach the reader');
// Real user wheel DOWN reaches within 2px but not the actual end yet.
scroll.dispatchEvent(new window.WheelEvent('wheel', { deltaY: 15, bubbles: true }));
scroll.scrollTop = 598;
scroll.dispatchEvent(new window.Event('scroll'));
assert.strictEqual(jump.hidden, false, 'must reach actual end, not just near-bottom tolerance');
scroll.scrollTop = 600;
scroll.dispatchEvent(new window.Event('scroll'));
assert.strictEqual(jump.hidden, true, 'explicit down gesture at true bottom may reattach');
scroll.dispatchEvent(new window.WheelEvent('wheel', { deltaY: -20, bubbles: true }));
scroll.scrollTop = 580;
scroll.dispatchEvent(new window.Event('scroll'));
jump.click();
assert.strictEqual(jump.hidden, true, 'jump arrow always explicitly restores following');
for (const [state, text] of [['stopped', 'Gestoppt'], ['error', 'Fehlgeschlagen']]) {
  second.state = state;
  test.refreshGroup(second);
  assert.equal(status(second), text);
}
approvalRestored.finally(() => window.close());
console.log('goal group timeline ok (desktop state + 390px mobile rules)');
