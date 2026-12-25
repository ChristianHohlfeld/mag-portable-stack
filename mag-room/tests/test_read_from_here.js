#!/usr/bin/env node
'use strict';
// Test the real speak.js with a synchronous system-voice mock. A single tap
// on Vorlesen reads from that message on, including a message that arrives later,
// and stays open until Stop.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '..', 'web', 'app', 'speak.js'), 'utf8');
const read = [];
let cancelled = 0;
const synth = {
  getVoices: () => [{ name: 'Deutsch', lang: 'de-DE', localService: true }],
  speak: (u) => { read.push(u); },
  cancel: () => { cancelled++; }
};
function SpeechSynthesisUtterance(text) { this.text = text; }
const fence = String.fromCharCode(96).repeat(3);
const messages = [
  { id: '0001', role: 'user', from: 'chris', text: 'Chris beginnt.' },
  { id: '0002', role: 'bot', from: 'lena', text: 'Gemma antwortet.' },
  { id: '0003', role: 'bot', from: 'lena', text: 'Gemma fährt fort.' },
  { id: '0004', role: 'bot', from: 'lena', text: fence + 'js\nconsole.log(1)\n' + fence },
  { id: '0005', role: 'service', from: 'idol', text: 'Ein Dienst.' },
  { id: '0006', role: 'user', from: 'chris', text: 'Chris beendet die Folge.' },
  { id: '0007', role: 'bot', from: 'lena', state: 'streaming', text: 'Unfertig.' }
];
const state = { messages: new Map(messages.slice().reverse().map(m => [m.id, m])), bots: [] };
const listeners = {};
const window = {
  speechSynthesis: synth,
  SpeechSynthesisUtterance,
  MAG: {
    state,
    on(type, handler) { (listeners[type] ||= []).push(handler); },
    icons: { stop: '■', speak: '▶' },
    tidy: (text) => text,
    toast: () => {}
  },
  addEventListener() {}
};
const document = {
  visibilityState: 'visible',
  documentElement: { dataset: {}, style: { setProperty() {} } },
  querySelectorAll: () => [],
  addEventListener() {}
};
const storage = new Map();
const localStorage = {
  getItem: key => storage.get(key) || null,
  setItem: (key, val) => storage.set(key, val),
  removeItem: key => storage.delete(key)
};
const ctx = {
  window, document, localStorage, navigator: {},
  SpeechSynthesisUtterance, performance: { now: () => 0 },
  setTimeout, clearTimeout, console
};
vm.runInNewContext(source, ctx, { filename: 'speak.js' });
const speak = window.MAG.speaking;
const flush = async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); };
(async () => {
const voices = window.MAG.voices;
// Every start uses the ONE saved tempo; Vorlesen reads on from its message.
const from = (id, rate) => { voices.set({ rate }); return window.MAG.speak(state.messages.get(id)); };
assert.equal(JSON.stringify(voices.get()), JSON.stringify({ voice: 'f1', rate: 1 }), 'one default voice and tempo');
voices.set({ voice: 'm2' });
voices.set({ rate: 1.5 });
assert.equal(JSON.stringify(voices.get()), JSON.stringify({ voice: 'm2', rate: 1.5 }), 'either is set by itself');
voices.set({ voice: 'gone', rate: 9 });
assert.equal(JSON.stringify(voices.get()), JSON.stringify({ voice: 'f1', rate: 1 }), 'an unknown choice is the default');
assert.equal(from('0002', 1.5), true);
assert.equal(speak.readingFrom(), true);
assert.equal(read.length, 1);
assert.equal(read[0].text, 'Gemma antwortet.');
assert.equal(read[0].rate, 1.5);
read[0].onend();
assert.equal(read[1].text, 'Gemma fährt fort.', 'correct order despite reversed Map insertion');
assert.equal(read[1].rate, 1.5);
read[1].onend();
assert.equal(read[2].text, 'Chris beendet die Folge.', 'code-only and service are skipped');
assert.equal(read[2].rate, 1.5);
read[2].onend();
assert.equal(read.length, 3, 'a streaming message with no finished sentence waits');
assert.equal(speak.readingFrom(), true, 'the chain stays open on a streaming message');
messages[6].state = 'done';
listeners.message.forEach((fn) => fn(messages[6]));
await flush();
assert.equal(read[3].text, 'Unfertig.', 'the finished stream is then spoken');
read[3].onend();
assert.equal(speak.readingFrom(), true, 'the chain waits for whatever arrives next');
assert.equal(speak.busy(), true);
const later = { id: '0008', role: 'bot', from: 'lena', text: 'Gemma macht weiter.' };
state.messages.set(later.id, later);
listeners.message.forEach((fn) => fn(later));
assert.equal(read[4].text, 'Gemma macht weiter.', 'a message that arrives later is spoken');
assert.equal(read[4].rate, 1.5);
speak.stop();
assert.equal(speak.readingFrom(), false);

assert.equal(from('0003', 1.25), true);
assert.equal(read[5].text, 'Gemma fährt fort.');
assert.equal(read[5].rate, 1.25);
read[5].onend();
assert.equal(read[6].text, 'Chris beendet die Folge.');
assert.equal(read[6].rate, 1.25);
read[6].onend();
await flush();
assert.equal(read[7].text, 'Unfertig.');
speak.stop();

assert.equal(from('0002', 2), true);
assert.equal(read[8].rate, 2);
speak.stop();
assert.equal(speak.readingFrom(), false);
const lengthAfterStop = read.length;
read[8].onend();
assert.equal(read.length, lengthAfterStop, 'stale completion cannot restart stopped queue');
assert.equal(speak.busy(), false);

assert.equal(from('0002', 1.75), true);
assert.equal(read[9].rate, 1.75);
window.MAG.speak(messages[2]);
assert.equal(speak.readingFrom(), true, 'a normal Vorlesen is the same open chain');
assert.equal(read[10].text, 'Gemma fährt fort.');
read[10].onend();
assert.equal(read[11].text, 'Chris beendet die Folge.', 'Vorlesen continues into the following messages');
speak.stop();

assert.equal(from('0002', 1), true);
read[12].onerror();
assert.equal(read[13].text, 'Gemma fährt fort.', 'voice error skips a message without stranding queue');
read[13].onend();
assert.equal(read[14].text, 'Chris beendet die Folge.');
speak.stop();
assert.equal(speak.readingFrom(), false);

assert.equal(from('0006', 2), true);
assert.equal(read[15].text, 'Chris beendet die Folge.');
read[15].onend();
await flush();
speak.stop();
assert.equal(from('0007', 1), true, 'a streaming message is read, not treated as finished text');
assert.equal(speak.readingFrom(), true);
speak.stop();
assert.equal(speak.readingFrom(), false);
assert(cancelled >= 4, 'starting or stopping a queue cancels prior speech');

const actionSource = fs.readFileSync(path.join(__dirname, '..', 'web', 'app', 'messages.js'), 'utf8');
assert(actionSource.includes("button('speak', 'Vorlesen'"), 'one way to read aloud, at every message with words');
assert(!/startFrom|Talk Speed|Play from here/.test(actionSource), 'no second entry and no speeds per message');
assert(actionSource.includes("label: 'Vorlesen stoppen'"), 'dots menu stops the sequence');
console.log('Read aloud: order, later messages, one tempo, stop and interruption OK');
})().catch((e) => { console.error(e); process.exitCode = 1; });
