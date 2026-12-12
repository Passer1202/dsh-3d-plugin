import test from 'node:test';
import assert from 'node:assert/strict';
import { declinedAnswer, needsRecovery, withRecovery } from '../src/recovery.js';
import { followupQueries, secondarySearch } from '../src/secondary-search.js';
import { reuseFirstPass } from '../evaluation/reuse-first-pass.mjs';
import { runHarnessTask } from '../src/runner.js';

const decision = {type:'usage', role:'agent'};
const marker = {type:'recovery_start'};
const call = query => ({ type:'tool', tool:'search', arguments:{query}, result:[{docid:'0'}] });
const pair = [call('North Sea printer winter edition'), call('Austrian author born 1980')];
const events = [call('First publisher'), marker, decision, ...pair, decision];
const done = {status:'completed', answer:'I cannot provide a reliable answer.', steps:3, sessionLog:[], events};
const question = 'Who printed the winter edition?';
const retrieval = {
  async search() {return [{docid:'0', snippet:'Old'}, {docid:'1', snippet:'Winter edition'}];},
  async getDocument(docid) {return {docid, text:'New evidence'};},
};
const options = { mode:'C', detectorOptions:{flashProfile:'split-plus'}, question, maxSteps:100,
  signal:new AbortController().signal, retrieval };

test('refusals only reopen after a second search and with at least two decisions remaining', () => {
  assert.ok(declinedAnswer('After the search.\n\n**There is insufficient evidence to identify this.**'));
  assert.ok(declinedAnswer('Any specific title would be speculation.'));
  assert.ok(!declinedAnswer('It would be speculation.\n\nAfter verifying, I found the publisher [3].'));
  assert.ok(!declinedAnswer('The answer is R [3]. I could not verify one date.'));
  assert.ok(needsRecovery('split-plus', done, 5));
  assert.ok(!needsRecovery('split-plus', done, 4));
  assert.ok(!needsRecovery('split-plus', {...done, events:pair}, 9));
  assert.ok(!needsRecovery('split-plus', {...done, status:'timeout'}, 9));
});

test('draw distinct name pairs and cross only same-decision searches within bounds', () => {
  assert.deepEqual(followupQueries(events), ['sea printer', 'austrian author', 'austrian author printer winter edition']);
  const separate = [marker, decision, pair[0], decision, pair[1], decision,
    {...call('Spurious author'), error:true}, {...call('Secret paper'), source:'pivot'},
    {...call(123)}, decision, call('Sea paper'), decision, call('Rare printer')];
  assert.deepEqual(followupQueries(separate), ['sea printer','austrian author']);
  const long = [marker];
  for (let i = 0; i < 20; i++) long.push(decision, call('City'+i+' writer'+i+' biography'), call('newspaper '+i+'00'));
  assert.equal(followupQueries(long).length,16);
});

test('fresh and replayed prefixes require identical evidence and share a six-decision ceiling', async () => {
  const live = [], saved = [], notices = [];
  let prefix;
  const run = async input => {
    const first = input.detectorOptions.flashProfile === 'balanced';
    const middle = input.recoveryNotice?.includes('Recheck the original');
    const stage = first ? [decision] : middle ? [decision, ...pair, decision] : [decision];
    if (!first && !middle) {
      notices.push(input.recoveryNotice);
      assert.equal(input.maxSteps, 6);
      prefix = live.slice(0, live.findIndex(e=>e.type === 'followup_start'));
    }
    for (const e of stage) input.onEvent(e);
    return {...done,steps:middle?2:1, events:stage, answer:first || middle ? done.answer : 'Publisher [1]'};
  };
  const result = await withRecovery({...options, onEvent:e=>live.push(e)},run);
  assert.equal(result.steps,4);
  assert.deepEqual(result.events,live);
  const cached = reuseFirstPass(run, {question,elapsedMs:12,completed:{...done,events:prefix}},5000);
  const replay = await cached({...options,onEvent:e=>saved.push(e)});
  assert.deepEqual(replay,result);
  assert.deepEqual(live,saved);
  assert.equal(notices.length,2);
  assert.equal(notices[0],notices[1]);
  assert.match(notices[0],/New evidence/u);
  assert.ok(!notices[0].includes(done.answer));
  assert.equal(live.filter(e=>e.source==='preview').length,1);
});

test('skip paid decisions when local follow-up has no new documents', async () => {
  const records = [];
  const result = await withRecovery({...options, retrieval:{async search(){return [{docid:'0',snippet:'Old'}];}},
    onEvent:e=>records.push(e)}, async()=>assert.fail('no new sources'), async()=>done);
  assert.equal(result.answer,done.answer);
  assert.equal(result.steps,done.steps);
  assert.deepEqual(result.events,[...events,...records]);
  assert.equal(records.filter(e=>e.source==='pivot').length,3);
});

test('an unavailable document records each local call once and credits no unseen snippets', async () => {
  const records = [];
  await assert.rejects(secondarySearch({question, events, followup:true, onErrorRecord:r=>records.push(r),
    retrieval:{...retrieval, async getDocument(){throw new Error('offline');}}}),/offline/u);
  assert.deepEqual(records.map(e=>e.error),[false,false,false,true]);
  assert.ok(records.every(e=>!e.result?.length));
});

test('native DSH runs all three phases and carries only the last notice to the final request', async () => {
  const requests = [];
  const result = await runHarnessTask({...options, model:'mock', apiKey:'fake', baseUrl:'https://example.invalid',
    retrieval:{ ...retrieval, async search(query) {
      return pair.some(e=>e.arguments.query===query) ? [{docid:'0',snippet:'Old'}] : retrieval.search();
    } },
    maxSteps:5, async fetchImpl(_, input) {
      requests.push(JSON.parse(input.body));
      const message = requests.length === 2 ? {tool_calls:pair.map((e,i)=>({id:'c'+i, type:'function',
        function:{name:'search',arguments:JSON.stringify(e.arguments)}}))} :
        {content:requests.length === 4 ? 'Verified [1]' : done.answer};
      return Response.json({choices:[{message,finish_reason:message.content?'stop':'tool_calls'}]});
    }});
  assert.equal(result.status,'completed');
  assert.equal(result.steps,4);
  assert.equal(result.answer,'Verified [1]');
  assert.equal(result.events.filter(e=>e.type==='followup_start').length,1);
  assert.doesNotMatch(JSON.stringify(requests.at(-1)),/cannot provide|Recheck the original/u);
  assert.match(JSON.stringify(requests.at(-1)),/Combining distinct clues/u);
});
