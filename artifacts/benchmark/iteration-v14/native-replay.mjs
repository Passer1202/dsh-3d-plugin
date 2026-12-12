// Exercise the normal three-stage DSH loop with the recorded model responses
// and the actual fixed local retriever. No archived prefix loader or API keys.
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { isDeepStrictEqual } from 'node:util';
import { runHarnessTask, SYSTEM_PROMPT } from '../../../src/runner.js';
import { retrievalBridge, verifyRetrieval } from '../../../evaluation/run.mjs';

const read = path => readFile(new URL(path,import.meta.url),'utf8');
const json = async path => JSON.parse(await read(path));
const sha = s => createHash('sha256').update(s).digest('hex');
const plan = await json('split-fast/plan.json');
if (plan.systemPrompt !== SYSTEM_PROMPT) throw new Error('Changed system prompt');
const local = retrievalBridge(plan.config.retrieval.baseUrl);
await verifyRetrieval(local,plan.config);
const checked = new Map();
const memo = name => (key,options) => {
  const id = JSON.stringify([name,key,options?.question,options?.query]);
  if (!checked.has(id)) checked.set(id,local[name](key,options));
  return checked.get(id);
};
const common = { search:memo('search'), getDocument:memo('getDocument') };

function toResponse(content,usage) {
  const text = content.filter(block=>block.type==='text').map(block=>block.text).join('');
  const calls = content.filter(block=>block.type==='tool-call').map(b=>({
    id:b.id, type:'function', function:{name:b.name,arguments:b.arguments}
  }));
  const message = {role:'assistant', content:text||null, ...(calls.length && {tool_calls:calls})};
  return Response.json({model:usage.model, id:usage.responseId, system_fingerprint:usage.systemFingerprint,
    usage:usage.raw, choices:[{message,finish_reason:calls.length?'tool_calls':'stop'}]});
}

async function exercise(id, archive, enabled, condition) {
  const dir = archive+'/runs/';
  const saved = await json(dir+'repeat-1/'+condition+'/'+id+'.json');
  const raw = await read(dir+saved.metadata.trace);
  const [start,...reference] = raw.trim().split('\n').map(s=>JSON.parse(s));
  const replies = saved.session_log.filter(e=>e.type==='assistant/message');
  const events = [];
  let calls = 0;
  const result = await runHarnessTask({
    ...plan.config.agent, mode:condition, question:start.question, apiKey:'offline', baseUrl:'https://fixture.invalid',
    detectorOptions:plan.config.detector, onEvent:e=>events.push(e),
    retrieval:enabled ? {...common,getFocusedDocument:memo('getFocusedDocument')} : common,
    async fetchImpl(endpoint,init) {
      if (endpoint.hostname !== 'fixture.invalid' || calls >= replies.length) throw new Error('Unexpected model request');
      const request = JSON.parse(init.body);
      const index = calls++;
      const content = replies[index].data.message.content;
      if (request.model !== plan.config.agent.model || request.thinking.type !== 'disabled' ||
          !request.messages.some(m=>m.role==='user' && m.content===start.question) ||
          (request.tool_choice==='none' && content.some(b=>b.type==='tool-call'))) throw new Error('Changed request');
      return toResponse(content,saved.usage[index]);
    }
  });
  if (calls !== saved.steps || calls !== replies.length || result.steps !== saved.steps || result.status !== 'completed'
      || result.answer !== saved.result[0].output || events.length !== reference.length) {
    throw new Error('Incomplete replay for '+id+' '+condition+' '+calls+'/'+saved.steps+' events '+
      events.length+'/'+reference.length+' '+result.status);
  }
  for (const [i,{timeMs,...expected}] of reference.entries()) {
    if (!isDeepStrictEqual(JSON.parse(JSON.stringify(events[i])),expected)) {
      throw new Error('Replay differs for '+id+' '+condition+' event '+i+' ('+expected.type+')');
    }
  }
  return {traceSha256:sha(raw),steps:calls,tools:events.filter(e=>e.type==='tool').length};
}

const ids = plan.split.dev;
const results = {};
for (const [name,mode] of [['official','A'],['fast','C'],['openingOnly','C']]) {
  const group = results[name] = {};
  for (const id of ids) {
    // Choose by input history only. No judgments or answer keys are needed.
    let archive = 'split-fast';
    if (name==='openingOnly') {
      const full = await read('split-fast/runs/traces/'+id+'-C-1.jsonl');
      if (full.trim().split('\n').some(line=>JSON.parse(line).source==='focused')) archive = 'split';
    }
    group[id] = await exercise(id,archive,name==='fast',mode);
  }
}
console.log(JSON.stringify({modelRequests:0,localRetrievals:checked.size,results},null,2));
