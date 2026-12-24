#!/usr/bin/env node
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path');
const read = p => fs.readFileSync(path.join(__dirname, '..', p), 'utf8');
const ui = read('web/app/messages.js'), tts = read('web/app/tts-worker.js');
assert(ui.includes('const botNames = (S.bots || [])'), 'the page strips the name the bot has now');
assert(ui.includes('for (;;)'), 'all leading labels stripped in UI');
assert(!/Gemma|Lena/.test(tts), 'TTS must not hardcode the bot\'s name');
const {spoken} = require('../web/app/tts-worker.js');
for (const input of [
  '[Gemma]: **Gemma:** Hallo!',
  'Gemma: Gemma: Gemma: Hallo!',
  'Gemma:\nGemma:\tHallo!'
]) assert.equal(spoken(input, 'de'), 'Hallo!', input);
assert.equal(spoken('Hallo Gemma: und Chris.', 'de'), 'Hallo Gemma: und Chris.');
console.log('speaker labels: a repeated head of the bot is never shown or read aloud OK');
