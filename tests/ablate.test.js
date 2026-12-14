import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import test from 'node:test';
import { junction, omitGuidance } from '../research/flash1214/ablate.mjs';

const sha=s=>createHash('sha256').update(s).digest('hex');
const msg=(role,content)=>({role,content});
const body=messages=>JSON.stringify({messages,model:'dummy',tool_choice:'none',max_tokens:4096});
const prompt=[msg('system','base'),msg('user','query')];
const offer=message=>({type:'reminder',source:'progress-repeat-reminder',message});

test('muting removes every delivered hint and preserves all other messages and options',()=>{
  const withText=[...prompt,msg('tool','look'),msg('user','look'),msg('assistant','look'),
    msg('user','look again'),msg('user','budget')];
  assert.equal(omitGuidance(body(withText),['look','look again']),
    body([...prompt,msg('tool','look'),msg('assistant','look'),msg('user','budget')]));
  assert.throws(()=>omitGuidance(body(prompt),['query']),/mismatch/);
  assert.throws(()=>omitGuidance(body(withText),['look again','look']),/mismatch/);
  assert.equal(omitGuidance(body(withText),[]),body(withText));
});

test('only unchanged pre-intervention tool replies are shared, even if a future hash matches',async()=>{
  const initial=body(prompt), later=body([...prompt,msg('user','notice')]);
  const base=[initial,later,later].map(x=>({hash:sha(x),content:[{type:'tool-call',id:'c',name:'search',arguments:'{}'}],
    usage:{responseId:'old'}}));
  const copied=[],paid=[];
  const j=junction({base,onReuse:r=>copied.push(r),send:async (url,o)=>paid.push(o.body)});
  await j.request(null,{body:initial});
  j.watch(offer('notice'));
  await j.request(null,{body:later});
  await j.request(null,{body:later});
  assert.deepEqual(j.info(),{requests:3,reused:1,masked:1,split:2});
  assert.deepEqual(paid,[initial,initial]);
  assert.equal(copied.length,1);
});

test('abort on prefix drift, changed split request, pure answer continuation or foreign notice',async()=>{
  const initial=body(prompt);
  const base=[{hash:sha(initial),content:[msg('text','nothing')],usage:{}},{}];
  const j=junction({base,onReuse:assert.fail,send:assert.fail});
  await assert.rejects(j.request(null,{body:initial}),/tool decisions/);
  const k=junction({base,onReuse:assert.fail,send:assert.fail});
  await assert.rejects(k.request(null,{body:body([])}),/difference/);
  const h=junction({base,onReuse:assert.fail,send:assert.fail});
  assert.throws(()=>h.watch({...offer('text'),source:'budget'}));
  h.watch(offer('notice'));
  await assert.rejects(h.request(null,{body:body([...prompt,msg('user','notice')])}),/difference/);
});
