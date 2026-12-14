// Retrospective routing checks on completed development observations.
// The policy only receives the answer and events of the first pass.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createHash } from 'node:crypto';
import assert from 'node:assert/strict';
import { needsRecovery, unresolvedDraft, declinedAnswer } from '../../src/recovery.js';
import { recoverySignal } from '../../src/selective.js';

const base = fileURLToPath(new URL('../../artifacts/benchmark/',import.meta.url));
const json = name => JSON.parse(readFileSync(join(base,name)));
const pilot = 'iteration-v16';
const study=json(pilot+'/protocol-study.json');
const allowed=new Set([...study.excludedQuestionIds,...study.cohorts.pilot,...study.cohorts.tuning.slice(0,12)]);
const observations={};
for (const [name,root,record,field] of [
  ['luna','iteration-v10/development','iteration-v10/metrics.json','C'],
  ['flash1017','iteration-v13/balanced/runs','iteration-v13/balanced/analysis.json','candidate'],
  ['pilot',pilot+'/runs',pilot+'/analysis.json','initial'],
  ['transfer1',pilot+'/stages/transfer1/runs',pilot+'/stages/transfer1/diagnostics.json','candidate'],
]) {
  const data=json(record);
  const ids=name==='luna' ? data.rows.filter(r=>r.condition==='C').map(r=>r.queryId) : Object.keys(data.questions);
  const summary={cases:0,correct:0,weak:[0,0],broad:[0,0],selective:[0,0],reasons:{}};
  for (const id of ids) {
    assert.ok(allowed.has(id));
    const saved=json(root+'/repeat-1/C/'+id+'.json');
    const path=join(base,root+'/traces/'+id+'-C-1.jsonl');
    const events=readFileSync(path,'utf8').trim().split('\n').map(JSON.parse);
    const cut=events.findIndex(e=>e.type==='recovery_start');
    const steps=cut<0?saved.steps:events[cut].previousSteps;
    const messages=saved.session_log.filter(e=>e.type==='assistant/message');
    const answer= cut<0 ? saved.result[0]?.output : messages[steps-1].data.message.content.filter(b=>b.type==='text').map(b=>b.text).join('');
    const first={status:cut<0?saved.status:'completed',answer,steps,events:events.slice(1,cut<0?events.length:cut)};
    assert.equal(first.status,'completed');
    const weak=unresolvedDraft(answer);
    const broad=needsRecovery('split-focus',first,100);
    const selective=needsRecovery('selective',first,100);
    const reason=recoverySignal(first,weak||declinedAnswer(answer));
    assert.equal(selective,reason!==null && steps<=98);
    const correct=Number(name==='luna'?data.rows.find(row=>row.queryId===id&&row.condition==='C').correct:data.questions[id][field].correct);
    summary.cases++;
    summary.correct+=correct;
    for (const [label,on] of Object.entries({weak,broad,selective})) if(on) summary[label][correct]++;
    if (selective) (summary.reasons[reason]??=[0,0])[correct]++;
  }
  summary.scoresSha256=createHash('sha256').update(readFileSync(join(base,record))).digest('hex');
  observations[name]=summary;
}
console.log(JSON.stringify({description:'Each count pair is [incorrect, correct] among drafts that would be rechecked. No recovery answers were generated. Historical cohorts can overlap.',observations},null,2));
