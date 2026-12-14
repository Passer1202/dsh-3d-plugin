import assert from 'node:assert/strict';
import test from 'node:test';
import { inspectSources, rankPassages, readingQueue } from '../src/grounding.js';
import { leanDetector, leanMessages } from '../src/lean-retrieval.js';
import { runHarnessTask } from '../src/runner.js';
import { withRecovery } from '../src/recovery.js';

const question='Which 1972 exhibition included the “Pacific murals”? A patron studied in Delft. The venue faces the river.';
const hit=(id,snippet='A museum')=>({docid:id,snippet});
const pack=(query,...hits)=>({query,hits});
const calls=[
  {type:'tool',tool:'search',arguments:{query:'Pacific murals'},result:[hit('o'),hit('x')]},
  {type:'tool',tool:'search',arguments:{query:'Museum Delft'},result:[hit('x'),hit('y')]},
  {type:'tool',tool:'get_document',arguments:{doc_id:'o'},result:{docid:'o',text:'Already inspected.'}},
  {type:'tool',tool:'search',error:true,arguments:{query:'Hidden lead'},result:[hit('invisible')]},
];

test('only observed, distinct and still unread IDs are eligible for automatic inspection',()=>{
  const prior=Array.from({length:50},(_,i)=>pack('murals '+i,hit('s'+i),hit('other')));
  const rows=readingQueue(question,prior,new Set(['s0']));
  const ids=rows.map(row=>row.hit.docid);
  assert.equal(ids.length,32);
  assert.equal(new Set(ids).size,32);
  assert.ok(ids.some(id=>Number(id.slice(1))>45) && !ids.includes('s0'));
  assert.deepEqual(readingQueue(question,[],new Set()),[]);
});

test('late evidence is kept intact and is marked off from unrelated passages',()=>{
  const text='Some opening. '+'Elsewhere '.repeat(300)+'Delft patron. 1972 Pacific murals. Catalogue 807.';
  const ranked=rankPassages(question,[{docid:'a',text:'A museum'}, {docid:'b',text}]);
  assert.equal(ranked[0].docid,'b');
  assert.match(ranked[0].excerpt,/1972 Pacific murals. Catalogue 807./u);
  assert.ok(ranked[0].excerpt.includes('[…]'));
  for(const piece of ranked[0].excerpt.split('\n[…]\n'))assert.ok(text.includes(piece));
});

test('the board uses only current-session searches, includes every read, and never repeats a document',async()=>{
  const log=[];
  const retrieval={
    async search(){ throw new Error('No added queries allowed') },
    async getDocument(docid){return {docid,text:'The Pacific murals, 1972. Delft.'}},
  };
  const packet=await inspectSources({question,events:calls,retrieval,emit:e=>log.push(e)});
  const reads=log.filter(e=>e.tool==='get_document');
  assert.deepEqual(reads.map(e=>e.arguments.doc_id).sort(),['x','y']);
  assert.equal(packet.excerpts.length,2);
  assert.doesNotMatch(JSON.stringify(packet),/invisible|Hidden/u);
  assert.equal(log.length,2);
  assert.ok(log.every(e=>!e.error && ['pivot','preview'].includes(e.source)));
});

test('local errors are logged and cancellation cannot start a fresh tool call',async()=>{
  const log=[];
  const opts={question,events:calls,emit:e=>log.push(e),retrieval:{
    async search(){return []},async getDocument(){return {docid:'wrong',text:'Wrong'}},
  }};
  await assert.rejects(inspectSources(opts),/identity mismatch/);
  assert.equal(log.at(-1).error,true);
  assert.equal(log.at(-1).result,null);
  const size=log.length;
  await assert.rejects(inspectSources({...opts,signal:AbortSignal.abort()}),{name:'AbortError'});
  assert.equal(log.length,size);
});

test('all successful previews even below rank six contribute source text, unavailable bodies stay out',async()=>{
  const events=Array.from({length:13},(_,i)=>({type:'tool',tool:'search',arguments:{query:'Delft '+i},
    result:[hit(String(i),'Catalog '+i)]}));
  const log=[];
  const retrieval={async getDocument(docid){
    if(docid==='11')return null;
    const text=docid==='12'?'   ':('Delft 1972 Pacific murals. '+'🎨'.repeat(99)).repeat(16)+' entry '+docid;
    return {docid,text};
  }};
  const {excerpts,expanded}=await inspectSources({question,events,retrieval,emit:e=>log.push(e)});
  assert.equal(log.length,13);
  assert.equal(excerpts.length,11);
  assert.ok(expanded.length<=6);
  assert.deepEqual(new Set(excerpts.map(r=>r[0])),new Set(log.filter(e=>e.result).map(e=>e.result.docid)));
  for (const [i,[id,excerpt]] of excerpts.entries()) {
    const body=log.find(e=>e.arguments.doc_id===id).result.text;
    assert.ok(excerpt.isWellFormed());
    if(i>=6)assert.ok(excerpt.length<830);
    for (const piece of excerpt.split(/\n\[…\]\n?/u))assert.ok(body.includes(piece));
  }
});

test('two initial search batches are lossless, then rank one is retained and prior results are compacted',()=>{
  const trace=[];
  const long='A summer exhibition in Delft. '.repeat(65);
  for (const id of ['1','2','3']) {
    const hits=[hit('p'+id,long),hit('q'+id,long),hit('p1',long)];
    const tool={id,function:{name:'search',arguments:JSON.stringify({query:'summer '+id})}};
    trace.push({role:'assistant',tool_calls:[tool]},{role:'tool',tool_call_id:id,content:JSON.stringify(hits)});
  }
  const projected=leanMessages(trace,question,'evidence');
  assert.deepEqual(projected.slice(0,4),trace.slice(0,4));
  const [first,second,last]=JSON.parse(projected[5].content);
  assert.equal(first.snippet,long);
  assert.ok(second.snippet.length<long.length);
  assert.deepEqual(last,{docid:'p1',same_excerpt:true});
});

test('the second nudge quantifies novelty only after the whole tool batch',async()=>{
  const d=leanDetector(question,'evidence');
  const prompts=[];
  for(let i=0;i<10;i++){
    for(let j=0;j<2;j++) d.record({tool:'search',documents:[{id:String(i)+'-'+j,text:'New'}],arguments:{query:'summer'}});
    const r=await d.flush({});
    if(r.reminder)prompts.push(r.reminder.message);
  }
  assert.equal(prompts.length,2);
  assert.match(prompts[1],/2 new document IDs out of 2/u);
  assert.match(prompts[1],/without the leading candidate/u);
});

test('a follow-up uses at most twelve of the remaining shared decisions and never discloses the draft',async()=>{
  for(const [spent,allowance] of [[19,0],[18,2],[3,12]]){
    const initial={steps:spent,status:'completed',answer:'I cannot find an answer. Hidden draft.',
      events:[...calls],sessionLog:[{first:true}]};
    let extra=0;
    const result=await withRecovery({question,maxSteps:20,detectorOptions:{flashProfile:'grounded'},
      retrieval:{async search(){return []},async getDocument(docid){return {docid,text:'Local evidence'}}}},
      async opts=>{
        if(!opts.recoveryNotice){assert.equal(opts.detectorOptions.flashProfile,'evidence');return initial}
        extra++;
        assert.equal(opts.maxSteps,allowance);
        assert.match(opts.recoveryNotice,/Local evidence/);
        assert.doesNotMatch(opts.recoveryNotice,/Hidden draft/);
        return {steps:allowance,status:'completed',answer:'A verified exhibit',events:[],sessionLog:[{second:true}]};
      });
    assert.equal(extra,Number(allowance>0));
    assert.equal(result.steps,spent+allowance);
    assert.equal(result.sessionLog.length,extra+1);
  }
});

test('a native DSH run sees the triggered packet and no hidden checker or answer input',async()=>{
  const requests=[],log=[];
  const options={mode:'C',question,detectorOptions:{flashProfile:'grounded'},maxSteps:10,
    baseUrl:'https://mock.invalid',apiKey:'test',model:'mock',onEvent:e=>log.push(e),
    retrieval:{async search(){return [hit('z')]},async getDocument(docid){return {docid,text:'Exhibit 807, Pacific murals.'}}},
    async fetchImpl(_,req){
      requests.push(JSON.parse(req.body));
      if(requests.length===1) {
        const call={id:'query1',type:'function',function:{name:'search',arguments:'{"query":"Delft"}'}};
        return Response.json({choices:[{message:{tool_calls:[call]},finish_reason:'tool_calls'}]});
      }
      const content=requests.length===2?'I cannot find the exhibition.':'Exhibit 807 [z].';
      return Response.json({choices:[{message:{content},finish_reason:'stop'}]});
    }};
  const result=await runHarnessTask(options);
  assert.equal(result.answer,'Exhibit 807 [z].');
  assert.equal(result.steps,3);
  assert.equal(requests.length,3);
  assert.match(requests[2].messages.at(-1).content,/807/);
  assert.equal(log.filter(e=>e.type==='tool' && e.source==='preview').length,1);
  assert.deepEqual(log.find(e=>e.type==='recovery_sources').shown,['z']);
  assert.deepEqual(result.events,log);
});
