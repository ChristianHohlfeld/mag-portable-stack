#!/usr/bin/env node
'use strict';
// Real jsdom timeline + native request-routing contract for single-part H3 retry.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const root = path.join(__dirname, '..');
const read = p => fs.readFileSync(path.join(root, p), 'utf8');
const pause = () => new Promise(resolve => setTimeout(resolve, 0));
const message = (id, state, extra = {}) => ({
  id, from:'idol', role:'service', state: state === 'done' ? 'done' : 'streaming',
  ts:Date.now(), text:'', parts:[], attachments:[],
  model3d:{kind:'video',model:'h3',state,job:'j-'+id,prompt:'Original prompt '+id,seconds:5,...extra}
});
(async () => {
  const api = read('native/api.hpp');
  const idol = read('native/idol.hpp');
  assert.match(api,/p == "\/api\/video\/retry"/);
  assert.match(api,/if \(!who\.owner\(\)\).*403/);
  assert.match(api,/const std::string prompt = trim\(straight_quotes\(jstr\(changed \? in : m3, "prompt"\)\)\)/);
  assert.match(api,/const std::string predecessor = jstr\(m3, "continues"\)/);
  assert.match(api,/idol_\.extend\(predecessor, jstr\(m3, "continues_file"\), prompt, "chris", error, seconds\)/);
  assert.match(api,/idol_\.film\(chat, image, prompt, "chris", error, seconds, jstr\(m3, "use", "first"\)\)/);
  assert.match(api,/Ursprungsbild nicht mehr vorhanden/);
  // Retry idempotence is server-side, not merely a disabled DOM button.
  assert.match(api,/std::mutex video_retry_mu_/);
  assert.match(api,/std::lock_guard<std::mutex> retry_guard\(video_retry_mu_\)/);
  assert.match(api,/room_\.get\(previous_id, previous\)/);
  assert.match(api,/jstr\(previous\["model3d"\], "state"\) == "queued"/);
  assert.match(api,/jstr\(previous\["model3d"\], "state"\) == "running"/);
  assert.match(api,/m\["video_retry_id"\] = id/);
  assert.match(api,/m\["video_retry_at"\] = \(double\)now_ms\(\)/);
  assert.doesNotMatch(api,/elapsed\s*<\s*60000/, 'completed retries must never be deduplicated by a time window');
  assert.doesNotMatch(api,/retry_at\s*>\s*0\s*&&/, 'no grace period for finished requests');

  assert.match(idol,/m3\["continues"\] = message_id/);

  const original=message('vid1','done',{image:'source.png',use:'ref',seconds:10});
  const continuation=message('vid2','done',{continues:'vid1',seconds:5,total_seconds:15});
  const failed=message('vid3','error',{continues:'vid1'});
  const cancelled=message('vid4','cancelled');
  const pending=message('vid5','running');
  const picture={...message('img','done'),model3d:{kind:'image',state:'done',prompt:'Image'}};
  const msgs=[original,continuation,failed,cancelled,pending,picture];
  const dom=new JSDOM(read('web/index.html'), {url:'https://mag.test/',runScripts:'outside-only',pretendToBeVisual:true});
  const w=dom.window,d=w.document;
  w.ResizeObserver=class{observe(){}disconnect(){}};
  w.IntersectionObserver=class{observe(){}disconnect(){}};
  w.matchMedia=()=>({matches:false,addEventListener(){},removeEventListener(){}});
  w.HTMLMediaElement.prototype.play=function(){return Promise.resolve()};
  w.HTMLMediaElement.prototype.pause=function(){};
  w.EventSource=class{static OPEN=1;constructor(){this.readyState=1;w.stream=this}close(){}};
  w.eval(read('web/app/core.js'));
  let calls=[], rejectRequest=false, resolveRequest=null;
  w.MAG.api=async(method,url,body)=>{
    if(url.startsWith('/api/state'))return {messages:msgs,bots:[],you:{role:'owner',name:'Chris'},settings:{},features:{},seq:1,more:false};
    calls.push({method,url,body});
    if(rejectRequest)throw Error('Retry abgelehnt');
    return new Promise(resolve=>{resolveRequest=resolve});
  };
  w.MAG.scrollToEnd=()=>{};
  w.MAG.toast=()=>{};
  w.eval(read('web/app/messages.js'));
  if(d.readyState==='loading')await new Promise(resolve=>d.addEventListener('DOMContentLoaded',resolve,{once:true}));
  w.MAG.connect();w.stream.onopen();
  await pause();
  const button=id=>d.querySelector('[data-id="'+id+'"] .video-retry');
  for(const id of ['vid1','vid2','vid3','vid4']){
    assert(button(id),'retry visible for '+id);
    assert.equal(button(id).getAttribute('aria-label'),'Videoteil erneut generieren');
    assert(button(id).querySelector('svg'),'minimal icon instead of text');
  }
  assert.equal(button('vid5'),null,'no retry while original job is running');
  assert.equal(button('img'),null,'no video retry on images');
  // The button opens a sheet with the text of this part; nothing is ordered yet.
  const field=()=>d.querySelector('.video-ask textarea');
  const submit=()=>d.querySelector('.video-ask').dispatchEvent(new w.Event('submit',{cancelable:true}));
  button('vid2').click();
  assert.equal(calls.length,0,'opening orders nothing');
  assert.equal(field().value,'Original prompt vid2','its own text, ready to change');
  field().value='  ';submit();
  assert.equal(calls.length,0,'an empty text is not sent');
  field().value='Sie sagt: „Neu!“';
  submit();submit();
  assert.equal(calls.length,1,'double submit must start only one job');
  assert.deepEqual([calls[0].method,calls[0].url],['POST','/api/video/retry']);
  assert.deepEqual({...calls[0].body},{message:'vid2',prompt:'Sie sagt: "Neu!"'},'exact selected continuation and the new text');
  resolveRequest({});
  await pause();
  assert.equal(field(),null,'the sheet closes when it is ordered');
  // A refusal (another text while one is being made) keeps the sheet and the text.
  rejectRequest=true;
  button('vid1').click();
  field().value='Anders';submit();
  await pause();
  assert.equal(field().value,'Anders','nothing typed is lost');
  assert.equal(d.querySelector('.video-ask [type="submit"]').disabled,false,'re-enable on error');
  assert.equal(calls.at(-1).body.message,'vid1','independent initial part');
  // The suggestion fills the field, and the owner's own text comes back.
  rejectRequest=false;
  const idea=d.querySelector('.video-ask .idea button');
  idea.click();idea.click();
  assert.equal(calls.filter(c=>c.url==='/api/video/suggest').length,1,'one suggestion at a time');
  assert.deepEqual({...calls.at(-1).body},{message:'vid1',again:true});
  resolveRequest({text:'Vorschlag eins'});
  await pause();
  assert.equal(field().value,'Vorschlag eins');
  d.querySelectorAll('.video-ask .idea button')[1].click();
  assert.equal(field().value,'Anders');
  // A part that is being made anew says so when it is opened.
  original.video_retry_id='vid5';
  w.MAG.state.messages.set('vid1',original);
  button('vid1').click();
  assert.match(d.querySelector('.video-ask .hint').textContent,/gerade schon neu generiert/);
  // Every video goes on, also one Chris uploaded and one that is a continuation: with exactly that file.
  const clip=(file)=>({file,name:file,kind:'video',size:9});
  w.stream.onmessage({data:JSON.stringify({t:'message',seq:2,m:{id:'up1',from:'chris',role:'user',ts:Date.now(),text:'',attachments:[clip('a.webm'),clip('b.mp4')]}})});
  w.stream.onmessage({data:JSON.stringify({t:'message',seq:3,m:{...continuation,attachments:[clip('lang.mp4')]}})});
  w.stream.onmessage({data:JSON.stringify({t:'message',seq:4,m:{...pending,attachments:[clip('halb.mp4')]}})});
  const on=id=>[...d.querySelectorAll('[data-id="'+id+'"] .go-on')];
  assert.equal(on('up1').length,2);
  assert.equal(on('vid2').length,1,'one button, at the video');
  assert.equal(on('vid5').length,0,'not while it is being made');
  on('up1')[1].click();
  d.querySelector('.video-ask .idea button').click();
  assert.deepEqual({...calls.at(-1).body},{message:'up1',video:'b.mp4',seconds:5,use:'first'});
  resolveRequest({text:'Er sagt: „Los!“'});
  await pause();
  assert.equal(field().value,'Er sagt: "Los!"','straight marks, whatever comes');
  // What Chris typed goes along; another suggestion is asked for his words, not for the last suggestion.
  field().value='Sie ruft: „Halt!“';
  d.querySelector('.video-ask .idea button').click();
  assert.equal(calls.at(-1).body.text,'Sie ruft: "Halt!"');
  resolveRequest({text:'Anders.'});
  await pause();
  d.querySelector('.video-ask .idea button').click();
  assert.equal(calls.at(-1).body.text,'Sie ruft: "Halt!"');
  resolveRequest({text:'Weiter.'});
  await pause();
  submit();
  assert.deepEqual([calls.at(-1).url,{...calls.at(-1).body}],['/api/video/continue',{message:'up1',video:'b.mp4',prompt:'Weiter.',seconds:5}]);
  dom.window.close();
  console.log('video part retry: initial + continuation, error/cancel states, editable text, suggestion, no double submit OK');
})().catch(err=>{console.error(err);process.exit(1)});
