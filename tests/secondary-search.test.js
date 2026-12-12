import test from 'node:test';
import assert from 'node:assert/strict';
import { secondarySearch, splitQueries } from '../src/secondary-search.js';
import { needsRecovery, withRecovery } from '../src/recovery.js';
import { reuseFirstPass } from '../evaluation/reuse-first-pass.mjs';

const question = 'Which European publisher released the winter edition in 1920?';
const call = query => ({ type:'tool', tool:'search', arguments:{ query }, result:[{docid:'1', snippet:'first'}] });
const events = [call('European publisher released the winter edition in 1920'), {type:'reminder'}];
const done = { status:'completed', answer:'Publisher [1]', steps:3, sessionLog:[], events };
const retrieval = {
  async search() {
    return [{docid:'1', snippet:'first'}, {docid:'2', snippet:'---\ntitle: Publishing history\n---\nWinter 1920 edition.'}];
  },
};
const options = { mode:'C', detectorOptions:{flashProfile:'split'}, question, maxSteps:9,
  signal:new AbortController().signal, retrieval };

test('select two short groups of terms per long query, deduplicate and bound extra actions', () => {
  assert.deepEqual(splitQueries([...events, ...events, call('short query')]), [
    'european publisher released winter', 'released winter edition 1920']);
  assert.deepEqual(splitQueries([...events, call('released winter edition 1920')]), ['european publisher released winter']);
  assert.equal(splitQueries(Array.from({length:22}, (_,i) => call('start ' + (100+i) + ' mid end ' + (200+i)))).length,32);
});

test('a confident response after a warning triggers split only with room to act and answer', () => {
  assert.equal(needsRecovery('recovery',done,8),false);
  assert.equal(needsRecovery('split',done,4),false);
  assert.equal(needsRecovery('split',done,5),true);
  assert.equal(needsRecovery('split',{...done,status:'failed'},6),false);
  assert.equal(needsRecovery('split',{...done,events:[]},6),false);
});

test('visible directory and charged tools match across fresh and replayed requests', async () => {
  const sent = [];
  async function task(opts) {
    if (opts.detectorOptions.flashProfile === 'balanced') {
      for (const event of events) opts.onEvent(event);
      return done;
    }
    assert.equal(opts.maxSteps,6);
    sent.push(opts.recoveryNotice);
    const usage = {type:'usage',role:'agent'};
    opts.onEvent(usage);
    return { ...done, answer:'Other publisher', events:[usage], steps:1 };
  }
  const live = [], cached = [];
  const a = await withRecovery({...options, onEvent:e=>live.push(e)},task);
  const replay = reuseFirstPass(task,{question,elapsedMs:7,completed:done},5000);
  const b = await replay({...options,onEvent:e=>cached.push(e)});
  assert.deepEqual(a,b);
  assert.deepEqual(a.events,live);
  assert.deepEqual(live,cached);
  assert.equal(a.steps,4);
  assert.equal(sent[0],sent[1]);
  assert.match(sent[0],/Publishing history/u);
  assert.equal((sent[0].match(/Publishing history/gu) ?? []).length,1);
  assert.ok(!sent[0].includes('Publisher [1]'));
  const probes = live.filter(e=>e.source === 'pivot');
  assert.equal(probes.length,2);
  assert.deepEqual(probes.flatMap(p=>p.result.map(h=>h.docid)),['2']);
});

test('a failure preserves each issued local retrieval without crediting unseen documents', async () => {
  const records = [];
  let count = 0;
  await assert.rejects(secondarySearch({question, events, onErrorRecord:r=>records.push(r),
    retrieval:{async search() { if (++count === 2) throw new Error('interrupted'); return retrieval.search(); }}}),
    /interrupted/u);
  assert.deepEqual(records.map(r=>r.error),[false,true]);
  assert.deepEqual(records.flatMap(r=>r.result),[]);
});

test('replay respects the shared deadline even before another HTTP call', async () => {
  const controller = new AbortController();
  controller.abort(new DOMException('timeout','TimeoutError'));
  const replay = reuseFirstPass(async ()=>assert.fail('unexpected request'), {question,elapsedMs:7,completed:done},5000);
  assert.equal((await replay({...options,signal:controller.signal,onEvent:()=>{}})).status,'timeout');
});

const decision = { type:'usage', role:'agent' };
const truncated = { type:'tool', tool:'get_document', arguments:{doc_id:'1'},
  result:{docid:'1', truncated:true, text:'Original opening'} };

test('repeat reads on distinct steps permit one focused excerpt, without a second search sweep', async () => {
  const history = [decision, ...events, decision, truncated, decision, truncated, decision];
  const first = { ...done, steps:4, events:history };
  const seen = [];
  const result = await withRecovery({...options, detectorOptions:{flashProfile:'split-focus'}, onEvent:e=>seen.push(e),
    retrieval:{async getFocusedDocument(id, {question:asked,query}){
      assert.equal(id, '1');
      assert.equal(asked,question);
      assert.equal(query,events[0].arguments.query);
      return {docid:id,truncated:true,text:'Later passage'};
    }}}, async input => {
      assert.equal(input.maxSteps,5);
      assert.match(input.recoveryNotice,/Later passage/u);
      return {...done,steps:1,events:[]};
    }, async ()=>first);
  assert.equal(result.steps,5);
  assert.equal(seen[1].tool,'get_document');
  assert.equal(seen[1].source,'focused');
  assert.equal(seen.length,2);
});

test('retention applies to exactly those trials in which the two routes agree', async () => {
  const { reusableAfterSplit } = await import('../evaluation/reuse-first-pass.mjs');
  const allowed = (extra, overrides={}) => reusableAfterSplit('split-focus',
    {...done,events:[...events, ...extra],...overrides},9);
  assert.ok(allowed([decision, truncated, truncated]));
  assert.ok(allowed([decision, truncated, decision, {...truncated,error:true}]));
  assert.ok(!allowed([decision,truncated,decision,truncated]));
  assert.ok(allowed([decision,truncated,decision,truncated],{steps:8}));
  assert.ok(allowed([decision,truncated,decision,truncated],{events:[]}));
});
