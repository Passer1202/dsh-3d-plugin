// Only development may import dated controls. A new question always gets a
// fresh pair. Never use a model response after the first changed request.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { appendFileSync } from 'node:fs';
import { link, mkdir, readFile, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { reply } from '../research/flash1214/replay-trial.mjs';

const sha=body=>createHash('sha256').update(body).digest('hex');
export const economyFiles=['evaluation/economy.mjs','research/flash1214/replay-trial.mjs',
  'artifacts/benchmark/iteration-v12/prepare-input.py',
  ...['blind_judge','confirmation','prepare'].map(name=>'evaluation/'+name+'.py'),
  ...['study','economy','accounting','audit','grade','statistics_paired','diagnostics','evidence','budget',
    'replication','close_replication','stages','stop_transfer','verify','verify_economy','verify_replication',
    'verify_stages'].map(name=>'research/flash1214/'+name+'.py')];

// A second dispatch witness lives outside runs/. Resume is allowed only if
// both ledgers and every physical dispatch (including resends) still agree.
export async function openEconomyJournal(output, resume, development) {
  const witness=join(output,'..','send-witness.txt');
  const files=['dispatches','requests','interrupted',...(development?['replayed']:[])];
  if (!resume) {
    for (const file of [witness,...files.map(k=>join(output,k+'.jsonl'))]) {
      await writeFile(file,'',{flag:'wx',mode:0o600,flush:true});
    }
  }
  const readLines=async file=>{
    const text=await readFile(file,'utf8');
    if (!text) return [];
    assert.ok(text.endsWith('\n'),'Incomplete journal');
    return text.slice(0,-1).split('\n');
  };
  const data={};
  for(const key of files) data[key]=await readLines(join(output,key+'.jsonl'));
  const digestLines=key=>data[key].map(line=>key+' '+sha(line));
  assert.deepEqual((await readLines(witness)).sort(),
    [...digestLines('dispatches'),...digestLines('interrupted')].sort(),'Missing Flash dispatches');
  const append=key=>entry=>{
    const line=JSON.stringify(entry);
    const flags={mode:0o600,flush:true};
    appendFileSync(witness,key+' '+sha(line)+'\n',flags);
    appendFileSync(join(output,key+'.jsonl'),line+'\n',flags);
  };
  return {starts:data.dispatches.map(JSON.parse),prior:data.requests.map(JSON.parse),
    interruptions:data.interrupted.map(JSON.parse),onDispatch:append('dispatches'),onInterrupt:append('interrupted')};
}

export function shareToolPrefix(exchange,send,remember) {
  let cursor=0, diverged=false;
  return async (url,options)=>{
    const item=exchange[cursor];
    if (!diverged && cursor<2 && item && typeof options.body==='string' && item.digest===sha(options.body)
        && item.blocks.some(b=>b.type==='tool-call')) {
      const response=reply(item.blocks,item.usage,false);
      remember({index:cursor+1,bodySha256:item.digest,responseIdSha256:sha(item.usage.responseId)});
      cursor++;
      return response;
    }
    diverged=true;
    return send(url,options);
  };
}

export async function loadEconomy(root,protocol,plan,questions) {
  const stage=protocol.studyPhase;
  if (!['screen1','screen2','confirmation'].includes(stage)) throw new Error('Unregistered stage');
  // Reconstruct the precommitted study, control selection, candidate hash and
  // limits without inheriting the credential or staging any private labels.
  execFileSync('python3',['-B','research/flash1214/economy.py','preflight',stage],{
    cwd:root,env:{PATH:process.env.PATH},stdio:['ignore','ignore','pipe']});
  if (stage==='confirmation') {
    assert.equal(protocol.lockedCohort,'confirmation');
    assert.equal(protocol.archive,null);
    return null;
  }
  assert.equal(protocol.lockedCohort,'development');
  const cache=new Map(), data=new Map();
  for(const trial of plan.schedule.filter(t=>t.condition==='A')) {
    const {queryId:q,id}=trial;
    const source=protocol.archive[q];
    assert.ok(['dev1','dev2','dev3'].includes(source.stage));
    const runs=join(root,'artifacts/benchmark/iteration-v17/stages',source.stage,'runs');
    if (!cache.has(runs)) {
      const ledger=await readFile(join(runs,'requests.jsonl'));
      assert.equal(sha(ledger),source.ledgerSha256);
      const entries=ledger.toString().trim().split('\n').map(line=>JSON.parse(line));
      cache.set(runs,new Map(entries.filter(e=>e.responseIdSha256).map(e=>[e.responseIdSha256,e])));
    }
    const result=await readFile(join(runs,'repeat-1/A',q+'.json'));
    const trace=await readFile(join(runs,'traces',id+'.jsonl'));
    assert.equal(sha(result),source.resultSha256);
    assert.equal(sha(trace),source.traceSha256);
    const saved=JSON.parse(result);
    const start=JSON.parse(trace.toString().split('\n',1)[0]);
    assert.equal(start.question,questions.get(q));
    assert.deepEqual(start.trial,trial);
    assert.equal(saved.trial_id,id);
    const messages=saved.session_log.filter(e=>e.type==='assistant/message');
    assert.equal(messages.length,saved.steps);
    const exchange=[];
    // Keep at most two common opening turns. Only tool decisions are eligible.
    // Exclude replies containing an answer as their only output.
    for (const [i,entry] of messages.slice(0,2).entries()) {
      const usage=saved.usage[i], record=cache.get(runs).get(sha(usage.responseId));
      assert.ok(record && record.attempt.startsWith(id+'/attempt-') && record.status===200);
      assert.equal(record.fingerprint,protocol.journalFingerprint);
      exchange.push({blocks:entry.data.message.content,usage,digest:record.bodySha256});
    }
    data.set(q,{result,trace,exchange});
  }
  assert.equal(data.size,questions.size);
  return data;
}

export async function copyOfficial(output,trial,original) {
  assert.equal(trial.condition,'A');
  const dir=join(output,'repeat-1','A');
  const log=join(output,'traces');
  await mkdir(dir,{mode:0o700,recursive:true});
  await mkdir(log,{mode:0o700,recursive:true});
  async function publish(path,contents) {
    const temp=path+'.tmp';
    await writeFile(temp,contents,{flag:'wx',mode:0o600,flush:true});
    await link(temp,path);
    await unlink(temp);
  }
  await publish(join(log,trial.id+'.jsonl'),original.trace);
  await publish(join(dir,trial.queryId+'.json'),original.result);
}
