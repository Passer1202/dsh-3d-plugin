import test from 'node:test';
import assert from 'node:assert/strict';
import { commonOpening, decisions, fixedActions, followThrough, shadow } from '../research/flash1214/notice_effects.mjs';

const call=(tool,args,result)=>({type:'tool',tool,arguments:args,result,error:false,
  content:[{type:'text',text:JSON.stringify(result)}],
  documents:(Array.isArray(result)?result:[result]).map(x=>({id:x.docid,text:x.snippet??x.text}))});
const query=(q,id)=>call('search',{query:q},[{docid:id,snippet:'Small canal gallery, opening on Thursday.'}]);
const read=id=>call('get_document',{doc_id:id},{docid:id,text:'Sources'});
const step={type:'usage',role:'agent'};
const ask='Who ran the gallery?';
const prefix=[step,query('Venice artist','1'),query('Venice gallery','2'),
  step,query('Venice show','3'),query('Venice opening','4')];

test('the control simulation never changes an observation or uses later results as a lead',async ()=>{
  const turns=decisions([...prefix,step,query('Amsterdam','5'),step,read('5'),step]);
  const copy=structuredClone(turns);
  const study=await shadow(ask,turns);
  assert.deepEqual(turns,copy);
  assert.equal(study[1].notices.length,1);
  assert.ok(!study[1].notices[0].unopened.includes('5'));
  const stats=followThrough(ask,study);
  assert.equal(stats.delivered,1);
  assert.equal(stats.readSuggestionWithinTwo,0);
  assert.equal(stats.changedAndFoundNewWithinTwo,1);
});

test('two-decision window counts successful suggested reads only',async ()=>{
  const initial=await shadow(ask,decisions([...prefix,step,step,step]));
  const id=initial[1].notices[0].unopened[0];
  const sample=async end=>followThrough(ask,await shadow(ask,decisions([...prefix,...end])));
  const included=await sample([step,query('Venice','2'),step,read(id),step]);
  assert.equal(included.readSuggestionNext,0);
  assert.equal(included.readSuggestionWithinTwo,1);
  assert.equal(included.omittedAssumptionsWithinTwo,0);
  assert.equal(included.newDocumentWithinTwo,0);
  const late=await sample([step,query('Venice','3'),step,read('other'),step,read(id),step]);
  assert.equal(late.readSuggestionWithinTwo,0);
});

test('a different query or raw result rules out a common first opportunity',async ()=>{
  const a=await shadow(ask,decisions([...prefix,step,query('other','8'),step]));
  const c=await shadow(ask,decisions([...prefix,step,read('1'),step]));
  const matched=commonOpening(ask,a,c);
  assert.equal(matched.A.delivered,1);
  assert.equal(matched.C.delivered,1);
  assert.equal(matched.A.immediateSearch,1);
  assert.equal(matched.C.immediateRead,1);
  c[0].tools=structuredClone(c[0].tools);
  c[0].tools[0].result[0].snippet+='different';
  assert.equal(commonOpening(ask,a,c),null);
});

test('holding tool actions fixed produces a byte estimate, including only successful tool results',()=>{
  const opening=query('visit gallery','A');
  const first=fixedActions(ask,decisions([step,opening,step]));
  assert.equal(first.fullBytes,first.compressedBytes);
  const later=fixedActions(ask,decisions([step,opening,step,opening,{...opening,error:true},step]));
  assert.equal(later.tools,2);
  assert.equal(later.fullBytes,first.fullBytes*2);
  assert.ok(later.compressedBytes<later.fullBytes);
});
