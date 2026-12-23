#!/usr/bin/env node
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const root = path.join(__dirname, '..', 'web');
const read = p => fs.readFileSync(path.join(root,p),'utf8');
const dom = new JSDOM(read('index.html'), {
  url: 'https://mag.test/', pretendToBeVisual: true, runScripts: 'outside-only'
});
const w = dom.window, d = w.document;
w.matchMedia = () => ({matches:false,addEventListener(){},removeEventListener(){}});
w.eval(read('app/core.js'));
const S=w.MAG.state;
S.you={role:'owner',name:'Chris'};
S.bots=[
  {id:'lena',name:'Gemma',enabled:true,busy:true,phase:'writing',model:{state:'ready'}}
];
const calls=[];
w.MAG.api=async (method,url,body)=>{calls.push({method,url,body});return {}};
w.MAG.toast=()=>{};
w.MAG.connect=()=>{};
const handlers={};
const on=w.MAG.on;
w.MAG.on=(type,fn)=>{handlers[type]=fn;on(type,fn)};
w.eval(read('app/panels.js'));
d.dispatchEvent(new w.Event('DOMContentLoaded'));
handlers.bots();
const top=d.querySelector('#top'),chips=d.querySelector('#chips');
const chip=id=>d.querySelector('.chip[data-bot="'+id+'"]');
const ptr=(node,type,pointerType='touch')=>{
  const event=new w.Event(type,{bubbles:true,cancelable:true});
  Object.defineProperty(event,'pointerType',{value:pointerType});
  node.dispatchEvent(event);
};
(async()=>{
  const bot=chip('lena');
  assert(bot,'the chip should be mounted');
  assert.equal(chips.children.length,1,'one bot, one chip');
  const dot=bot.querySelector('.tog');
  ptr(dot,'pointerdown');
  S.bots[0].phase='tool';
  handlers.bots(); handlers.settings();
  assert.strictEqual(chip('lena'),bot,'status must not replace the chip between down and click');
  dot.click();
  await Promise.resolve();
  assert.equal(calls.length,1);
  assert.equal(calls[0].url,'/api/bot/lena');
  assert.equal(calls[0].body.enabled,false);

  // A click that lands on another button cannot turn the press on the pause dot into a Stop.
  const current=chip('lena');
  ptr(current.querySelector('.tog'),'pointerdown');
  current.querySelector('.chip-stop').click();
  assert.equal(calls.length,1,'switched target must not run an action');
  ptr(top,'pointerleave','mouse');

  // Hover makes the header structurally stable across frequent bot events;
  // when pointer leaves, one fresh paint catches the latest model state.
  ptr(top,'pointerenter','mouse');
  const stable=chip('lena');
  S.bots[0].enabled=false;
  handlers.bots();
  assert.strictEqual(chip('lena'),stable);
  ptr(top,'pointerleave','mouse');
  assert.notStrictEqual(chip('lena'),stable,'deferred repaint happens after hover');
  assert(chip('lena').classList.contains('paused'));
  // Keyboard clicks (no pointerdown) run their own action: the paused bot is brought back.
  chip('lena').querySelector('.tog').click();
  await Promise.resolve();
  assert.equal(calls[1].url,'/api/bot/lena');
  assert.equal(calls[1].body.enabled,true);
  // Stop names the bot.
  S.bots[0].enabled=true;
  handlers.bots();
  chip('lena').querySelector('.chip-stop').click();
  await Promise.resolve();
  assert.equal(calls[2].url,'/api/stop');
  assert.equal(calls[2].body.bot,'lena');
  dom.window.close();
  console.log('bot chip: frozen during pointer, safe wrong target, hover and keyboard OK');
})().catch(e=>{console.error(e);process.exitCode=1});
