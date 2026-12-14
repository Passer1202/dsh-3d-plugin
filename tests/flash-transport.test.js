import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readJson } from '../evaluation/run.mjs';
import { createFlashTransport, flashCny, flashConfig, verifyDispatches, interruptedReserve } from '../evaluation/flash-transport.mjs';

const usage = { prompt_tokens: 1_000_000, completion_tokens: 5_000, prompt_cache_hit_tokens: 500_000 };
const weekend = Date.parse('2026-12-12T04:00:00Z');

test('replication reserves the full outstanding context before dispatching', async ()=>{
  const pacer=createFlashTransport({stopCny:1,journal:{starts:[],fingerprint:'1',hardCny:1,
    onDispatch:()=>assert.fail('no charge')},onAttempt:()=>assert.fail('no charge')});
  await assert.rejects(pacer.fetch('https://fixture.invalid',{body:'{}'},'1-C-1/attempt-1'),/reserve/);
});

test('one transient outage reissues identical bytes and bounds the first charge separately',async t=>{
  t.mock.method(Date,'now',()=>weekend);
  const starts=[],extra=[],paid=[],calls=[];
  const channel=createFlashTransport({offPeakOnly:true,stopCny:3,onAttempt:r=>paid.push({...r,at:Date.now()}),
    journal:{starts:[],fingerprint:'abc',onDispatch:r=>starts.push(r),onInterrupt:r=>extra.push(r)},
    fetchImpl:async(url,opts)=>{
      calls.push(opts.body);
      if (calls.length===1)return new Response('gateway',{status:522});
      assert.equal(extra.length,1);
      return Response.json({model:'deepseek-flash',id:'receipt',system_fingerprint:'abc',usage});
    }});
  await channel.fetch('https://fixture.invalid',{body:JSON.stringify({max_tokens:4096})},'8-A-1/attempt-1');
  assert.equal(calls.length,2);
  assert.equal(calls[0],calls[1]);
  assert.equal(paid[0].estimatedCny,.53);
  assert.equal(extra[0].chargeCny,null);
  assert.equal(interruptedReserve(extra,paid),1.016384);
  assert.ok(Math.abs(channel.snapshot().estimatedCny-1.546384)<1e-10);
  verifyDispatches(starts,paid,'abc');
  for (const e of [[],[...extra,...extra],[{...extra[0],bodySha256:'x'}],[{...extra[0],http:200}]]){
    assert.throws(()=>interruptedReserve(e,paid));
  }
  assert.throws(()=>interruptedReserve(extra,[]));
  assert.throws(()=>interruptedReserve(extra,[{...paid[0],extraChargeUpperCny:0}]));
});

test('a journal rejects ambiguous cache counts and accepts an explicit zero', async () => {
  const flat={prompt_tokens:100,completion_tokens:10};
  for (const [fragment,ok] of [[{},false],
    [{prompt_cache_hit_tokens:33,prompt_tokens_details:{cached_tokens:77}},false],
    [{prompt_tokens_details:{cached_tokens:0}},true],
    [{prompt_cache_hit_tokens:33,prompt_tokens_details:{cached_tokens:33}},true]]) {
    const sent=[],paid=[];
    const channel=createFlashTransport({onAttempt:r=>paid.push(r),
      journal:{starts:[],fingerprint:'stable',onDispatch:r=>sent.push(r)},
      fetchImpl:async()=>Response.json({id:'fixture',model:'deepseek-flash',
        system_fingerprint:'stable',usage:{...flat,...fragment}})});
    const call=channel.fetch('https://fixture.invalid',{body:'ok'},'1-C-1/attempt-test');
    if (ok) {
      await call;
      verifyDispatches(sent,paid,'stable');
      assert.throws(()=>verifyDispatches(sent,[{...paid[0],tokens:flat}],'stable'),/Unmatched/);
    } else {
      await assert.rejects(call,/Unknown Flash charge/);
      assert.equal(paid[0].estimatedCny,null);
      assert.throws(()=>verifyDispatches(sent,paid,'stable'),/Unmatched/);
    }
  }
});

test('a gateway error or broken rejection leaves the price unknown',async () => {
  for (const status of [502,504,429]) {
    const rows=[];
    const channel=createFlashTransport({onAttempt:e=>rows.push(e),
      journal:{starts:[],fingerprint:'stable',onDispatch(){}},
      fetchImpl:async()=>new Response('lost response',{status})});
    await assert.rejects(channel.fetch('https://fixture.invalid',{body:'x'},'1-C-1/attempt-test'),/Unknown Flash charge/);
    assert.equal(rows[0].estimatedCny,null);
    assert.ok(channel.snapshot().stopped);
  }
});

test('reconcile a resumed Flash journal, including empty and locally refused sends', async t => {
  t.mock.method(Date,'now',()=>weekend);
  const sent = [], paid = [];
  const journal = {starts:[],fingerprint:'stable',onDispatch:r=>sent.push({...r})};
  const args = {journal,stopCny:.5,offPeakOnly:true,onAttempt:r=>paid.push(r),
    fetchImpl:async ()=>{
      assert.equal(sent.length,1);
      return Response.json({id:'x',model:'deepseek-flash',system_fingerprint:'stable',usage});
    }};
  const pacer = createFlashTransport(args);
  const request = {body:'private'};
  const url = 'https://fixture.invalid';
  await assert.rejects(pacer.fetch(url,request),/Missing trial/);
  assert.equal(sent.length,0);
  await pacer.fetch(url,request,'12-A-1/attempt-xY6');
  verifyDispatches(sent,paid,'stable');
  assert.doesNotMatch(JSON.stringify([sent,paid]),/private/);
  assert.throws(()=>verifyDispatches(sent,[],'stable'),/incomplete/);
  for (const change of [{attempt:'another'},{estimatedCny:0},{model:'unknown'},{tokens:null}]) {
    assert.throws(()=>verifyDispatches(sent,[{...paid[0],...change}],'stable'),/Unmatched/);
  }
  const resumed = createFlashTransport({...args,prior:paid,journal:{...journal,starts:sent}});
  await assert.rejects(resumed.fetch(url,request,'12-A-1/attempt-next'),/threshold/);
  assert.equal(sent.length,1);
  assert.equal(paid.length,1);
});

test('model drift or unknown charge blocks spending and cannot be cleared by resuming',async () => {
  for (const response of [()=>Response.json({id:'y',model:'deepseek-flash',system_fingerprint:'new',usage}),
    ()=>{throw new Error('offline');}]) {
    const starts=[],ends=[];
    const journal={fingerprint:'stable',starts:[],onDispatch:row=>starts.push({...row})};
    const args={journal,fetchImpl:response,onAttempt:r=>ends.push(r)};
    const channel=createFlashTransport(args);
    const send=()=>channel.fetch('https://fixture.invalid',{body:'example'},'1-C-1/attempt-scope');
    await assert.rejects(send(),/version|offline/);
    await assert.rejects(send(),/version|usage/);
    assert.equal(starts.length,1);
    assert.throws(()=>createFlashTransport({...args,prior:ends,journal:{...journal,starts}}),/Unmatched/);
  }
});

test('Flash charges cache hits once, uses Beijing time and rejects impossible usage', () => {
  assert.equal(flashCny(usage, weekend), 0.53);
  assert.equal(flashCny(usage, Date.parse('2026-12-11T03:00:00Z')), 1.06);
  assert.equal(flashCny(usage, Date.parse('2026-12-11T04:00:00Z')), 0.53);
  assert.equal(flashCny({ ...usage, prompt_tokens: 42 }, weekend), null);
});

test('Flash uses a separate model, endpoint and fixed prices for both roles', async () => {
  const cfg = await readJson(new URL('../evaluation/config.json', import.meta.url));
  const { agent, checker, pricingUsdPerMillion } = cfg;
  const plan = { model: 'deepseek-flash', timeoutMs: 900_000, flashSettings: { agent, checker, pricingUsdPerMillion } };
  assert.equal(flashConfig(cfg, plan).timeoutMs, 900_000);
  for (const change of [{ model: 'gpt-6-luna' }, { flashSettings: {} }, { timeoutMs: 10 }]) {
    assert.throws(() => flashConfig(cfg, { ...plan, ...change }));
  }
  const other = { ...agent, baseUrl: 'https://example.invalid' };
  assert.throws(() => flashConfig({ ...cfg, agent: other }, { ...plan, flashSettings: { ...plan.flashSettings, agent: other } }));
});

test('Flash counts previous attempts, preserves the response and stops starting requests at threshold', async () => {
  const log = [];
  const transport = createFlashTransport({ stopCny: 1, prior: [{ estimatedCny: 0.5 }],
    onAttempt: event => log.push(event), fetchImpl: async () => Response.json({ usage }) });
  const r = await transport.fetch('https://example.invalid', { body: 'private question' });
  assert.deepEqual((await r.json()).usage, usage);
  await assert.rejects(transport.fetch('https://example.invalid', {}), /threshold/u);
  assert.equal(log.length, 1);
  assert.equal(log[0].id, 2);
  assert.doesNotMatch(JSON.stringify(log), /private|question|https/u);
});

test('missing usage and payment failures stop Flash requests across workers', async () => {
  for (const status of [200, 402]) {
    let count = 0;
    const transport = createFlashTransport({ onAttempt() {}, fetchImpl: async () => {
      count++;
      return Response.json({}, { status });
    } });
    await transport.fetch('https://example.invalid', {});
    await assert.rejects(transport.fetch('https://example.invalid', {}), /usage|account/u);
    assert.equal(count, 1);
  }
});

test('a locked study never sends during peak hours and binds each request to its response', async t => {
  const now = t.mock.method(Date, 'now', () => Date.parse('2026-12-14T01:00:00Z'));
  const log = [];
  const channel = createFlashTransport({ offPeakOnly:true, onAttempt:e=>log.push(e),
    fetchImpl: async () => Response.json({ id:'private-id', usage }) });
  const request = {body:'private prompt'};
  await assert.rejects(channel.fetch('https://example.invalid', request), /peak pricing/);
  assert.equal(log.length, 0);
  now.mock.mockImplementation(() => Date.parse('2026-12-14T10:00:00Z'));
  await channel.fetch('https://example.invalid', request);
  assert.equal(log[0].estimatedCny, 0.53);
  const hash = text => createHash('sha256').update(text).digest('hex');
  assert.equal(log[0].bodySha256, hash(request.body));
  assert.equal(log[0].responseIdSha256, hash('private-id'));
  assert.doesNotMatch(JSON.stringify(log), /private/);
});
