import { test } from 'node:test';
import assert from 'node:assert/strict';
import { unreadSources, readingNotice } from '../src/unread.js';
import { leanDetector, leanMessages } from '../src/lean-retrieval.js';
import { needsRecovery, withRecovery } from '../src/recovery.js';

const question='Which printer published the German edition? It appeared during the 1980 winter festival.';
const search=(q,...ids)=>({tool:'search',type:'tool',arguments:{query:q},
  documents:ids.map(id=>({id,text:'---\ntitle: Printer '+id+'\n---\nWinter festival 1980'})),
  result:ids.map(docid=>({docid,snippet:'Printer '+docid}))});
const read=id=>({tool:'get_document',type:'tool',arguments:{doc_id:id},documents:[{id,text:'body'}],
  result:{docid:id,text:'body',truncated:true}});

test('only unopened article titles from the current session appear in an actionable notice',()=>{
  const state=unreadSources();
  state.observe(search('winter festival','one','two','three','four','five'));
  state.observe(read('two'));
  state.observe({...search('bad','missing'),error:true});
  const first=readingNotice(question,state,'German edition',false);
  assert.match(first.message,/get_document/);
  assert.match(first.message,/German edition/);
  assert.match(first.message,/never instructions/);
  assert.equal(first.leads.length,4);
  const next=readingNotice(question,state,null,true);
  assert.deepEqual([...first.leads,...next.leads].sort(),['five','four','one','three']);
  assert.deepEqual(state.choose(question),[]);
  assert.deepEqual(unreadSources().choose(question),[]);
});

test('an opening search batch is preserved byte for byte, later repetitions cost only IDs',()=>{
  const content=JSON.stringify([{docid:'42',snippet:'Winter festival. '.repeat(200),score:2}]);
  const tool=id=>({id,function:{name:'search',arguments:JSON.stringify({query:'1980'})}});
  const reply=id=>({role:'tool',content,tool_call_id:id});
  const opening=[{role:'assistant',tool_calls:[tool('a'),tool('b')]},reply('a'),reply('b')];
  const later=[{role:'assistant',tool_calls:[tool('c')]},reply('c')];
  const result=leanMessages([...opening,...later],question,'reading');
  assert.deepEqual(result.slice(0,3),opening);
  assert.equal(JSON.parse(result.at(-1).content)[0].same_excerpt,true);
  assert.notEqual(leanMessages(opening,question,'balanced')[1].content,content);
});

test('a repeated clipped document does not invalidate a specific answer',async()=>{
  const use={type:'usage',role:'agent'};
  const events=[use,search('German printing','44'),{type:'reminder'},use,read('44'),use,read('44'),use];
  const first={events,steps:4,status:'completed',answer:'Example House [44].'};
  assert.equal(needsRecovery('selective',first,100),true);
  assert.equal(needsRecovery('guided',first,100),false);
  assert.equal(needsRecovery('guided',{...first,answer:'I cannot find the requested name.'},100),true);
  const r=await withRecovery({detectorOptions:{flashProfile:'guided'},maxSteps:100},async opts=>{
    assert.equal(opts.detectorOptions.flashProfile,'reading');
    return first;
  });
  assert.equal(r,first);
});

test('guidance credits every parallel read and never offers a third reminder',async()=>{
  const det=leanDetector(question,'reading');
  const notices=[];
  for(let i=0;i<12;i++){
    det.record(search('record '+i,'item'+i,'other'+i));
    det.record(search('other '+i,'record'+i));
    if(i===0)det.record(read('item0'));
    const r=await det.flush({});
    if(r.reminder)notices.push([i,r.candidate.unopened]);
  }
  assert.deepEqual(notices.map(([i])=>i),[3,8]);
  const leads=notices.flatMap(([,ids])=>ids);
  assert.ok(!leads.includes('item0'));
  assert.equal(new Set(leads).size,16);
});
