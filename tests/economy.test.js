import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtemp, mkdir, readFile, rm, unlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { copyOfficial, openEconomyJournal, shareToolPrefix } from '../evaluation/economy.mjs';
import { createFlashTransport, verifyDispatches } from '../evaluation/flash-transport.mjs';

const hash = x=>createHash('sha256').update(x).digest('hex');
const action = {type:'tool-call',name:'search',id:'1',arguments:'{}'};
const fixture = (i,block=action)=>({digest:hash('request'+i),blocks:[block],
  usage:{model:'deepseek-flash',responseId:'reply'+i,systemFingerprint:'fixed',raw:{}}});

test('a cached tool action must match the whole request, stop at two and never restart',async ()=>{
  const history=[1,2,3].map(n=>fixture(n));
  for (const [order,expected] of [[[1,2,3],[1,2]],[[1,7,2],[1]],[[2,1,2],[]]]) {
    const paid=[],logged=[];
    const request=shareToolPrefix(history,async (_,o)=>{paid.push(o.body);return 'live';},e=>logged.push(e));
    for (const n of order) {
      const res=await request(null,{body:'request'+n});
      if (res!=='live') assert.equal((await res.json()).id,'reply'+n);
    }
    assert.deepEqual(logged,expected.map(index=>({index,bodySha256:hash('request'+index),responseIdSha256:hash('reply'+index)})));
    assert.deepEqual(paid,order.slice(expected.length).map(i=>'request'+i));
  }
});

test('a cached final answer never reaches the candidate',async ()=>{
  const request=shareToolPrefix([fixture(1,{type:'text',text:'answer'})],()=>42,assert.fail);
  assert.equal(await request(null,{body:'request1'}),42);
});

async function launch(t) {
  const temp=await mkdtemp(join(tmpdir(),'dsh-ledger-'));
  t.after(()=>rm(temp,{recursive:true,force:true}));
  const run=join(temp,'runs');
  await mkdir(run);
  return run;
}

test('a missing, truncated, or incompletely reconciled journal blocks resume',async t=>{
  const dir=await launch(t);
  const writer=await openEconomyJournal(dir,false,true);
  writer.onDispatch({id:1,attempt:'338-C-1/attempt-one',bodySha256:hash('x'),startedAtMs:77});
  const state=await openEconomyJournal(dir,true,true);
  assert.throws(()=>verifyDispatches(state.starts,state.prior,'fixed'),/incomplete/);
  await writeFile(join(dir,'dispatches.jsonl'),'');
  await assert.rejects(openEconomyJournal(dir,true,true),/Missing Flash dispatches/);
  await unlink(join(dir,'requests.jsonl'));
  await assert.rejects(openEconomyJournal(dir,true,true),/ENOENT/);
  await assert.rejects(openEconomyJournal(dir,false,true),/EEXIST/);
});

test('archived controls can only publish to A, with both files immutable',async t=>{
  const dir=await launch(t);
  const trial={condition:'A',id:'11-A-1',queryId:'11'};
  const original={trace:'log',result:'ok'};
  await assert.rejects(copyOfficial(dir,{...trial,condition:'C'},original));
  await copyOfficial(dir,trial,original);
  await assert.rejects(copyOfficial(dir,trial,{trace:'new',result:'new'}),/EEXIST/);
  assert.equal(await readFile(join(dir,'repeat-1/A/11.json'),'utf8'),'ok');
  assert.equal(await readFile(join(dir,'traces/11-A-1.jsonl'),'utf8'),'log');
});

test('low remaining reserves reduce concurrency without dropping eligible trials',async ()=>{
  let count=0;
  const pacer=createFlashTransport({journal:{hardCny:1.1,queueForReserve:true,fingerprint:'fixed',
    starts:[],onDispatch(){}}, onAttempt(){}, fetchImpl:async ()=>Response.json({
      model:'deepseek-flash',system_fingerprint:'fixed',id:String(++count),
      usage:{prompt_tokens:20,completion_tokens:1,prompt_cache_hit_tokens:0}})});
  await Promise.all([1,2].map(i=>pacer.fetch('https://mock.invalid',{body:'{}'},i+'-C-1/attempt-one')));
  assert.equal(pacer.snapshot().maxInFlight,1);
  assert.equal(count,2);
});
