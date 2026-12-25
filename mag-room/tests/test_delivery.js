#!/usr/bin/env node
// Lost responses, editing while a request is in flight, reconnect races.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const read = f => fs.readFileSync(path.join(__dirname, '../web/app', f), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));
const dom = new JSDOM('<div id="staged"></div><textarea id="input"></textarea><button id="send"></button><button id="attach"></button>', {
  runScripts: 'outside-only', url: 'https://mag.test/'
});
const w = dom.window, d = w.document;
w.matchMedia = () => ({ matches: false });
w.eval(read('core.js'));
const mag = w.MAG, input = d.querySelector('#input'), send = d.querySelector('#send');
const edit = text => { input.value = text; input.dispatchEvent(new w.Event('input')); };
const errors = [];
mag.toast = text => errors.push(text);
mag.scrollToEnd = () => {};
w.eval(read('composer.js').replace('  MAG.takeShare = takeShare;', '  MAG.takeShare = takeShare; MAG.choosePhoto = choose;'));

async function run() {
  await tick();
  const posts = [];
  let respond;
  w.fetch = async (_, options) => {
    const body = JSON.parse(options.body);
    posts.push(body);
    if (posts.length === 1) return Response.json({}); // no receipt
    if (posts.length === 2) throw Error('lost');
    return new Promise(resolve => {
      respond = () => resolve(Response.json({ message: { id: 'm1', client_id: body.client_id } }));
    });
  };
  edit('Erste Nachricht');
  send.click();
  await tick();
  assert.equal(input.value, 'Erste Nachricht');
  send.click();
  await tick();
  assert.equal(errors.length, 2);
  assert.equal(input.value, 'Erste Nachricht');
  send.click();
  send.click();
  assert.equal(posts.length, 3);
  assert.equal(new Set(posts.map(b => b.client_id)).size, 1);
  edit('Nächster Entwurf');
  respond();
  await tick();
  assert.equal(input.value, 'Nächster Entwurf');
  assert.equal(w.sessionStorage.getItem('mag-draft'), input.value);
  send.click();
  assert.notEqual(posts[3].client_id, posts[0].client_id);
  respond();
  await tick();
  assert.equal(input.value, '');

  // Every object by itself, two of them, connection lost after sending the second.
  // Resume must keep the original file and delivery ID.
  const posted = [], api = mag.api;
  let uploads = 0;
  Object.defineProperty(w, 'Image', { value: class {
    set src(value) { this.naturalHeight = this.naturalWidth = 2; queueMicrotask(() => this.onload()); }
  } });
  w.HTMLCanvasElement.prototype.getContext = () => ({
    drawImage() {}, putImageData() {}, getImageData: () => ({ data: new Uint8Array(16) })
  });
  w.HTMLCanvasElement.prototype.toDataURL = () => 'data:,';
  w.HTMLCanvasElement.prototype.toBlob = cb => cb(new w.Blob(['test']));
  mag.api = async (_, url, body) => {
    if (url === '/api/3d/select') return { width: 2, height: 2,
      masks: [0, 1].map(x => ({ png: 'AA==', box: [x, 0, 2, 2] })) };
    if (url.startsWith('/api/upload')) return { file: 'file' + ++uploads };
    assert.equal(url, '/api/message');
    posted.push(body);
    if (posted.length === 2) throw Error('lost');
    return { message: { id: 'm' + posted.length, client_id: body.client_id } };
  };
  mag.choosePhoto({ url: 'photo', att: { name: 'Foto', file: 'original' } });
  [...d.querySelectorAll('.sheet .pill')].find((b) => b.textContent === 'Alle einzeln').click();
  await tick();
  d.querySelector('.sheet .row .on').click();
  await tick();
  assert.match(d.querySelector('.sheet .row').textContent, /Ab Objekt 2/);
  d.querySelector('.sheet .row .on').click();
  await tick();
  assert.equal(uploads, 2);
  assert.deepEqual(posted.map(b => b.attachments[0]), ['file1', 'file2', 'file2']);
  assert(posted.every(b => b.mode === '3d' && !('scene' in b)), 'each object is an order of its own');
  assert.equal(posted[1].client_id, posted[2].client_id);
  assert.equal(d.querySelector('.sheet'), null);

  mag.api = api;
  let finish, stream;
  mag.dictation = { active: () => true, finish: () => new Promise(resolve => { finish = resolve; }) };
  edit('Diktat');
  send.click();
  assert.equal(send.disabled, true);
  input.dispatchEvent(new w.KeyboardEvent('keydown', { key: 'Enter' }));
  finish();
  await tick();
  assert.equal(posts.length, 5);
  respond();
  await tick();

  const snapshots = [];
  w.EventSource = class { constructor() { stream = this; } close() {} };
  mag.api = async () => new Promise(resolve => snapshots.push(resolve));
  mag.connect();
  const old = stream;
  old.onopen();
  mag.connect();
  stream.onopen();
  const snap = seq => ({ seq, bots: [], messages: [{ id: String(seq) }] });
  stream.onmessage({ data: JSON.stringify({ seq: 11, t: 'message', m: { id: '11' } }) });
  snapshots[1](snap(10));
  await tick();
  snapshots[0](snap(9));
  old.onmessage({ data: JSON.stringify({ seq: 12, t: 'cleared' }) });
  await tick();
  assert.deepEqual([...mag.state.messages.keys()], ['10', '11']);
  assert.equal(mag.state.online, true);
  stream.onopen();
  stream.onerror();
  snapshots[2](snap(1));
  await tick();
  assert.equal(mag.state.online, false);
  assert.equal(mag.state.seq, 11);
  console.log('delivery and reconnect ok');
}
run().catch(err => { console.error(err); process.exitCode = 1; }).finally(() => w.close());
