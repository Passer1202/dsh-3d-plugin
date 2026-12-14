import { createHash } from 'node:crypto';
import assert from 'node:assert/strict';
import test from 'node:test';
import { runHarnessTask } from '../src/runner.js';
import { replayTrial } from '../research/flash1214/replay-trial.mjs';

const sha = value => createHash('sha256').update(value).digest('hex');

async function fixture(mode, respond) {
  const question = 'Who printed the winter edition?';
  const agent = {model:'mock', provider:'deepseek', thinking:'disabled', maxSteps:12};
  const detector = {flashProfile:'split-fast'};
  const retrieval = { async search() {return [];}, async getDocument() {return null;} };
  const receipts = new Map();
  const run = await runHarnessTask({ ...agent, mode, question, retrieval, detectorOptions:detector,
    baseUrl:'https://fixture.invalid', apiKey:'dummy',
    async fetchImpl(url, options) {
      assert.equal(url.hostname,'fixture.invalid');
      const n = receipts.size+1;
      const id = 'fixture-'+n;
      receipts.set(sha(id),sha(options.body));
      return Response.json({id,model:'mock',system_fingerprint:'mock',choices:[respond(n)],
        usage:{prompt_tokens:12,completion_tokens:4,prompt_cache_hit_tokens:0}});
    }
  });
  const saved = {steps:run.steps, end_reason:run.reason, status:run.status, session_log:run.sessionLog,
    result:run.answer ? [{type:'output_text',output:run.answer}] : [], usage:run.events.filter(e=>e.type==='usage')};
  const events = JSON.parse(JSON.stringify(run.events));
  return {run, saved, receipts, replay:(arm=mode, profile='split-fast')=>replayTrial(
    {plan:{config:{agent,detector}},retrieval,receipts},saved,{question},events,arm,profile)};
}

test('length exhaustion stays an incorrect, priced trial through native replay', async () => {
  const {run,replay} = await fixture('A',()=>({message:{content:'unfinished'},finish_reason:'length'}));
  assert.equal(run.status,'budget_exhausted');
  assert.equal(run.reason.kind,'max-tokens');
  assert.deepEqual(await replay(),{matched:1,firstMismatch:null});
  assert.deepEqual(await replay('N'),{matched:1,firstMismatch:null});
});

test('an empty follow-up keeps the draft even if the last message was a tool call', async () => {
  const draft = 'I cannot provide a reliable answer.';
  const {run,replay,saved} = await fixture('C',n=>n===1 ? {message:{content:draft},finish_reason:'stop'} :
    {message:{tool_calls:['North Sea printer winter edition','Austrian author born 1980'].map((query,i)=>({
      id:'tool-'+n+'-'+i, type:'function', function:{name:'search',arguments:JSON.stringify({query})}
    }))},finish_reason:'tool_calls'});
  assert.equal(run.status,'completed');
  assert.equal(run.answer,draft);
  assert.equal(run.steps,7);
  assert.ok(run.events.some(e=>e.type==='followup_start'));
  assert.deepEqual(await replay(),{matched:7,firstMismatch:null});
  assert.deepEqual(await replay('C','balanced'),{matched:1,firstMismatch:null});
  saved.result[0].output='altered';
  await assert.rejects(replay(),{code:'ERR_ASSERTION'});
});

test('no-reminder replay will not substitute a response for a different request', async () => {
  const {receipts,replay} = await fixture('A',()=>({message:{content:'done'},finish_reason:'stop'}));
  receipts.clear();
  assert.deepEqual(await replay('N'),{matched:0,firstMismatch:1});
  await assert.rejects(replay(),/Request mismatch/);
});
