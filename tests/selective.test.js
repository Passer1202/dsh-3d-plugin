import assert from 'node:assert/strict';
import test from 'node:test';
import { runHarnessTask } from '../src/runner.js';
import { needsRecovery, withRecovery } from '../src/recovery.js';
import { clueProbes, recoverySignal } from '../src/selective.js';

const question = 'Who printed the winter edition of this 1980 novel?';
const search = query => ({type:'tool',tool:'search',arguments:{query},result:[
  {docid:'d1',snippet:'Winter edition. Old paper.'}
]});
const attempts = [search('North Sea publisher winter edition 1980'),search('Viennese author born 1980 novel printing')];
const supported = {status:'completed',steps:4,sessionLog:[],answer:'Published in York [d1].',events:attempts};
const missing = {...supported,answer:'I could not substantiate this identification.'};
const options = {mode:'C',detectorOptions:{flashProfile:'selective'},question,maxSteps:20,
  retrieval:{async search(){return [{docid:'d2',snippet:'---\ntitle: Publisher diary\n---\nA novel was printed near York.'}];},
    async getDocument(id){return {docid:id,text:'York printing, 1980.'};}}};

test('an older warning alone cannot force an answer to be discarded', () => {
  const warned = {...supported,events:[...attempts,{type:'reminder'}]};
  assert.equal(needsRecovery('split-focus',warned,20),true);
  assert.equal(needsRecovery('selective',warned,20),false);
  assert.equal(needsRecovery('selective',missing,20),true);
  assert.equal(needsRecovery('selective',missing,5),false);
  assert.equal(needsRecovery('selective',{...missing,status:'budget_exhausted'},20),false);
  assert.equal(recoverySignal({...warned,answer:'York [d1]. '+ 'Additional context. '.repeat(25)+'No evidence for a side issue.'},false),null);
  const many = {...warned,events:[...warned.events,...attempts,...attempts,...attempts]};
  assert.equal(recoverySignal(many,false),'unread-sources');
  assert.equal(recoverySignal({...many,events:[...many.events,{type:'tool',tool:'get_document',result:{docid:'d1',text:'Text'}}]},false),null);
});

test('construct bounded and distinct probes only from successful, model-issued queries', () => {
  const more = [...attempts,search('Austrian traveller spring notebooks first press'),
    {...search('secret hidden phrase from plugin'),source:'pivot'},
    {...search('wrong invalid invisible text'),error:true}];
  const probes = clueProbes(question,more);
  assert.ok(probes.includes('north sea publisher viennese author born'));
  assert.ok(probes.includes('north sea publisher'));
  assert.ok(probes.includes('north sea publisher winter'));
  assert.equal(new Set(probes.map(q=>q.split(' ').sort().join(' '))).size,probes.length);
  assert.doesNotMatch(JSON.stringify(probes),/hidden|secret|invalid|invisible/);
  assert.deepEqual(clueProbes(question,more,2),probes.slice(0,2));
  assert.deepEqual(clueProbes(question,more,0),[]);
});

test('bounded selective check follows a new clue and preserves the native event ledger',async () => {
  const delivered=[];
  const result=await withRecovery({...options,onEvent:e=>delivered.push(e)}, async opts=>{
    assert.equal(opts.maxSteps,14);
    assert.equal(opts.detectorOptions.flashProfile,'lean');
    assert.match(opts.recoveryNotice,/Publisher diary/u);
    assert.match(opts.recoveryNotice,/independent route/u);
    assert.doesNotMatch(opts.recoveryNotice,/substantiate|private-alias/u);
    const e={type:'usage',role:'agent'};
    opts.onEvent(e);
    return {...supported,steps:1,events:[e],answer:'York [d2].',sessionLog:[{type:'turn/end'}]};
  },async ()=>({...missing,query_id:'private-alias',reference_answer:'private-alias'}));
  assert.equal(result.steps,5);
  assert.deepEqual(result.events.slice(attempts.length),delivered);
  assert.equal(result.events.filter(e=>e.source==='pivot'&&e.result.length).length,1);
  assert.equal(result.answer,'York [d2].');
});

test('a true DSH transcript reopens a refusal, quotes only actual sources, and honors the joint limit',async () => {
  const requests=[],events=[];
  const result=await runHarnessTask({...options,model:'mock',apiKey:'mock',baseUrl:'https://mock.invalid',maxSteps:4,
    onEvent:e=>events.push(e),
    async fetchImpl(_,req) {
      const body=JSON.parse(req.body);
      requests.push(body);
      const idx=requests.length;
      const message=idx===1||idx===3 ? {tool_calls:[{type:'function',id:'c'+idx,function:{name:'search',
        arguments:JSON.stringify({query:idx===1?'North Sea winter 1980 printer edition':'York winter'})}}]} :
        {content:idx===2?'I cannot identify the publisher.':'York [d2].'};
      return Response.json({choices:[{message,finish_reason:message.content?'stop':'tool_calls'}],
        usage:{prompt_tokens:100,completion_tokens:12}});
    }});
  assert.equal(result.answer,'York [d2].');
  assert.deepEqual(events,result.events);
  assert.equal(result.steps,4);
  assert.equal(requests.at(-1).tool_choice,'none');
  assert.match(JSON.stringify(requests[2].messages),/independent route/);
  assert.doesNotMatch(JSON.stringify(requests[2].messages),/cannot identify the publisher/);
  assert.equal(events.filter(e=>e.type==='usage').length,4);
});

test('local retrieval failure is charged to the tool log and cannot become a fabricated source',async () => {
  const events=[];
  await assert.rejects(withRecovery({...options,onEvent:e=>events.push(e),
    retrieval:{async search(){throw new Error('fixture retrieval failure');}}},
    async ()=>assert.fail('no model after outage'),async ()=>missing),/fixture retrieval failure/);
  assert.ok(events.at(-1).error);
  assert.equal(events.at(-1).tool,'search');
  assert.deepEqual(events.at(-1).result,[]);
});

test('a refusal on the second pass preserves a specific first answer and charges both passes',async () => {
  const old={...supported,events:[...attempts,...attempts,...attempts,...attempts,{type:'reminder'}]};
  const result=await withRecovery({...options,maxSteps:6},async opts=>{
    assert.equal(opts.maxSteps,2);
    return {...missing,steps:2,sessionLog:[{type:'turn/end'}]};
  },async ()=>old);
  assert.equal(result.steps,6);
  assert.equal(result.answer,old.answer);
  assert.equal(result.sessionLog.length,1);
  assert.equal(result.events.filter(e=>e.type==='recovery_start').length,1);
});

test('a redirected search skips old documents and shares the last two decisions',async () => {
  const use={type:'usage',role:'agent'};
  const old={...missing,events:[use,use,use,use,...attempts]};
  const pass=Array.from({length:3},(_,i)=>[use,...Array.from({length:4},(_,j)=>
    search('Coastal publisher archive '+i+' address '+j))]).flat();
  let calls=0;
  const result=await withRecovery({...options,maxSteps:9,retrieval:{...options.retrieval,
    async search(q){
      return [{docid:q==='coastal publisher'?'d3':'d2',snippet:'An independent source. Winter 1980.'}];
    }}},async opts=>{
    if (++calls===1) {
      assert.equal(opts.maxSteps,5);
      assert.equal(opts.redirectAfter(pass.slice(0,-1)),false);
      assert.equal(opts.redirectAfter(pass),true);
      return {...missing,status:'redirected',answer:'',steps:3,events:pass};
    }
    assert.match(opts.recoveryNotice,/d3/);
    assert.equal(opts.maxSteps,2);
    return {...supported,answer:'York [d3].',steps:2,events:[use,use]};
  },async ()=>old);
  assert.equal(result.steps,9);
  assert.equal(calls,2);
  assert.equal(result.answer,'York [d3].');
  assert.equal(result.events.filter(e=>e.source==='preview').length,1);
  assert.equal(result.events.filter(e=>e.type==='usage').length,9);
});
