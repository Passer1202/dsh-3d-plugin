// Descriptive analyses of a *closed* batch. Does not read references or votes.
// Never call an LLM or re-run retrieval for a counterfactual action sequence.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile, stat } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { repeatedAssumptions } from '../../src/hypotheses.js';
import { leanDetector, leanMessages } from '../../src/lean-retrieval.js';

const digest = data => createHash('sha256').update(data).digest('hex');
const tokens = s => new Set(s.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? []);
const union = rows => new Set(rows.flatMap(a=>[...a]));
const add = (x,k,n=1) => { x[k]=(x[k]??0)+n; };
const fields = ['delivered','withNextDecision','immediateRead','immediateSearch','immediateNoTool',
  'withUnopened','readSuggestionNext','readSuggestionWithinTwo','searchedWithinTwo','newDocumentWithinTwo',
  'withRecentAssumption','assumptionThenSearch','omittedAssumptionsWithinTwo','changedAndFoundNewWithinTwo'];
const empty = ()=>Object.fromEntries(fields.map(k=>[k,0]));

// A decision boundary is a successful model response. Account for all the
// parallel searches and reads before assessing any following notice.
export function decisions(events) {
  const turns=[];
  for (const e of events) {
    if(e.type==='usage') {
      assert.equal(e.role,'agent');
      turns.push({tools:[],queries:[],opened:[],found:[],notices:[]});
    } else if(e.type==='tool') {
      const step=turns.at(-1);
      step.tools.push(e);
      if (e.error) continue;
      if (e.tool==='search') {
        step.queries.push(e.arguments.query);
        step.found.push(...e.result.map(x=>x.docid));
      } else if (e.tool==='get_document' && e.result?.docid) {
        step.opened.push(e.result.docid);
      }
    } else if(e.type==='detection' && e.reminder) {
      turns.at(-1).notice=e;
    } else if(e.type==='reminder') {
      const last=turns.at(-1);
      if(last?.notice) {
        assert.equal(last.notice.reminder.message,e.message);
        last.notices.push(last.notice.candidate);
      }
    }
  }
  return turns;
}

export function followThrough(question,turns) {
  const seen=new Set(),history=[];
  const out=empty();
  for (const [i,turn] of turns.entries()) {
    history.push(...turn.queries);
    for (const id of [...turn.opened,...turn.found]) seen.add(id);
    for (const notice of turn.notices) {
      add(out,'delivered');
      const next=turns[i+1];
      if (!next) continue;
      add(out,'withNextDecision');
      const window=turns.slice(i+1,i+3);
      if(next.opened.length) add(out,'immediateRead');
      if(next.queries.length) add(out,'immediateSearch');
      if(!next.tools.length) add(out,'immediateNoTool');
      const offers=new Set(notice.unopened);
      if(offers.size) {
        add(out,'withUnopened');
        if (next.opened.some(id=>offers.has(id))) add(out,'readSuggestionNext');
        if (window.some(t=>t.opened.some(id=>offers.has(id)))) add(out,'readSuggestionWithinTwo');
      }
      const searches=window.flatMap(t=>t.tools.filter(e=>!e.error && e.tool==='search'));
      if (searches.length) add(out,'searchedWithinTwo');
      const novel=e=>e.result.some(hit=>!seen.has(hit.docid));
      if (searches.some(novel)) add(out,'newDocumentWithinTwo');
      const latest=union(turn.queries.map(tokens));
      const assumed=repeatedAssumptions(question,history).filter(term=>latest.has(term));
      if (!assumed.length) continue;
      add(out,'withRecentAssumption');
      if (!searches.length) continue;
      add(out,'assumptionThenSearch');
      const changed=searches.filter(e=>{
        const terms=tokens(e.arguments.query);
        return terms.size>0 && assumed.every(term=>!terms.has(term));
      });
      if (changed.length) add(out,'omittedAssumptionsWithinTwo');
      if (changed.some(novel)) add(out,'changedAndFoundNewWithinTwo');
    }
  }
  return out;
}

// In the control arm the signal is only computed offline. The model never
// saw these hints. This checks how often it takes a similar action unaided.
export async function shadow(question,turns,checkMessages=false) {
  const detector=leanDetector(question,'contrast');
  const result=[];
  for (const [i,turn] of turns.entries()) {
    for (const tool of turn.tools) detector.record(tool);
    const emission=i+1<turns.length ? await detector.flush({}) : null;
    const notices=emission?.reminder?[emission.candidate]:[];
    if (checkMessages) {
      assert.deepEqual(notices,turn.notices);
      assert.equal(emission?.reminder?.message,turn.notice?.reminder.message);
    }
    result.push({...turn,notices});
  }
  return result;
}

// Compare the very first opportunity only where both arms made the same
// ordered calls and received the same raw outputs through that opportunity.
// Later readings of the model context can differ (selection and compression).
export function commonOpening(question,a,c) {
  const fingerprint=t=>digest(JSON.stringify(t.tools.map(e=>[e.tool,e.arguments,e.result,e.error])));
  let k=0;
  while(k<Math.min(a.length,c.length)-1 && fingerprint(a[k])===fingerprint(c[k])) {
    if (a[k].notices.length || c[k].notices.length) {
      assert.deepEqual(a[k].notices,c[k].notices);
      const measure=xs=>followThrough(question,xs.slice(0,k+3).map((t,i)=>i===k?t:{...t,notices:[]}));
      return {A:measure(a),C:measure(c)};
    }
    k++;
  }
  return null;
}

// A fixed-action projection isolates the representation change in UTF-8 bytes.
// Each returned tool message is counted once, without multiplying by future
// turns. This is not a replayed answer, provider token count or cost estimate.
export function fixedActions(question,turns) {
  const input=[];
  for(const [i,turn] of turns.entries()) {
    const calls=turn.tools.map((e,j)=>({id:i+'-'+j,
      function:{name:e.tool,arguments:JSON.stringify(e.arguments)}}));
    input.push({role:'assistant',tool_calls:calls});
    for(const [j,e] of turn.tools.entries()) {
      if(e.error) continue;
      const content=e.content.map(b=>b.text).join('');
      assert.deepEqual(JSON.parse(content),e.result);
      input.push({role:'tool',tool_call_id:calls[j].id,content});
    }
  }
  const projected=leanMessages(input,question,'contrast');
  const bytes=messages=>messages.reduce((sum,m)=>sum+(m.role==='tool'?Buffer.byteLength(m.content):0),0);
  return {fullBytes:bytes(input),compressedBytes:bytes(projected),tools:input.filter(m=>m.role==='tool').length};
}

export async function audit(folder) {
  const read=path=>readFile(join(folder,path));
  const json=async path=>JSON.parse(await read(path));
  const plan=await json('plan.json');
  const bill=await json('closure.json');
  const protocol=await json('protocol.json');
  assert.equal(protocol.series,'economy-v1');
  assert.equal(plan.config.detector.flashProfile,'contrast');
  assert.equal(bill.complete,true);
  assert.equal(bill.planSha256,digest(await read('plan.json')));
  assert.equal(plan.confirmationProtocolSha256,digest(await read('protocol.json')));
  assert.equal((await json('runs/complete.json')).recorded,plan.schedule.length);
  await assert.rejects(stat(join(folder,'runs/.runner-active')),{code:'ENOENT'});
  const follow=empty(),withAction=empty(),unaided=empty();
  const paired={count:0,A:empty(),C:empty(),both:empty()};
  const pending=new Map();
  const projection={};
  for (const tag of ['A','C']) projection[tag]={fullBytes:0,compressedBytes:0,tools:0};
  for (const t of plan.schedule) {
    const meta=bill.attempts.filter(x=>x.trial===t.id && x.published);
    assert.equal(meta.length,1);
    const trace=await read('runs/traces/'+t.id+'.jsonl');
    assert.equal(digest(trace),meta[0].traceSha256);
    const [start,...events]=trace.toString().trim().split('\n').map(s=>JSON.parse(s));
    assert.deepEqual(start.trial,t);
    const turns=decisions(events);
    assert.equal(turns.length,meta[0].requests);
    const count=fixedActions(start.question,turns);
    for (const [key,n] of Object.entries(count)) add(projection[t.condition],key,n);
    const opportunity=await shadow(start.question,turns,t.condition==='C');
    if(pending.has(t.queryId)) {
      const both={...pending.get(t.queryId),[t.condition]:opportunity};
      const match=commonOpening(start.question,both.A,both.C);
      if(match) {
        paired.count++;
        for (const arm of ['A','C']) {
          for(const [key,n] of Object.entries(match[arm])) add(paired[arm],key,n);
        }
        for (const key of fields) add(paired.both,key,Number(match.A[key] && match.C[key]));
      }
      pending.delete(t.queryId);
    } else pending.set(t.queryId,{[t.condition]:opportunity});
    const observed=followThrough(start.question,opportunity);
    if(t.condition==='C') {
      assert.ok(observed.delivered<=2);
      assert.equal(observed.delivered,events.filter(e=>e.type==='reminder').length);
      for (const [key,n] of Object.entries(observed)) {
        add(follow,key,n);
        add(withAction,key,Number(n>0));
      }
    } else for(const [key,n] of Object.entries(observed)) add(unaided,key,n);
  }
  assert.equal(pending.size,0);
  return {stage:protocol.studyPhase,planSha256:bill.planSha256,closureSha256:digest(await read('closure.json')),
    providerRequests:0,pairs:plan.schedule.length/2,notices:follow,questions:withAction,projection,
    simulatedOpportunitiesA:unaided,sameOpeningFirstOpportunity:paired,
    scope:'Descriptive only. Within two decisions of a delivered notice. A new ID was unseen at notice time. '+
      'In A, delivered means an offline opportunity only. No guidance was shown. Same opening compares the first '+
      'opportunity given identical ordered raw tool calls and outputs. Compressed views may differ. '+
      'An omitted assumption is a recurring agent-added term present in the preceding search batch. '+
      'Every such term must be absent from the same subsequent query. '+
      'Projection holds successful tool outputs fixed and counts UTF-8 bytes once per tool, not billed tokens.'};
}

if(process.argv[1] && import.meta.url===pathToFileURL(process.argv[1]).href) {
  const stage=process.argv[2];
  assert.match(stage,/^(screen1|confirmation)$/);
  const root=dirname(fileURLToPath(import.meta.url));
  const folder=join(root,'../../artifacts/benchmark/iteration-v18/stages',stage);
  console.log(JSON.stringify(await audit(folder),null,2));
}
