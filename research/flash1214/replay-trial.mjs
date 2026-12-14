import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { runHarnessTask } from '../../src/runner.js';

const sha = data => createHash('sha256').update(data).digest('hex');

export function reply(content, usage, truncated) {
  const text = content.filter(b=>b.type==='text').map(b=>b.text).join('');
  const reasoning = content.filter(b=>b.type==='reasoning').map(b=>b.text).join('');
  const calls = content.filter(b=>b.type==='tool-call').map(b=>({
    id:b.id, type:'function', function:{name:b.name,arguments:b.arguments}
  }));
  const message = {role:'assistant', content:text||null, ...(reasoning && {reasoning_content:reasoning}), ...(calls.length && {tool_calls:calls})};
  return Response.json({model:usage.model, id:usage.responseId, system_fingerprint:usage.systemFingerprint,
    usage:usage.raw, choices:[{message,finish_reason:truncated?'length':calls.length?'tool_calls':'stop'}]});
}

export async function replayTrial({ plan, retrieval, receipts, firstPassOnly=false }, saved, start, events, mode, profile) {
  const replies = saved.session_log.filter(e=>e.type==='assistant/message');
  assert.equal(saved.steps, replies.length);
  const initial = firstPassOnly || profile === 'balanced';
  const stop = initial ? events.findIndex(e=>e.type==='recovery_start') : -1;
  const expected = stop < 0 ? events : events.slice(0,stop);
  const length = stop < 0 ? saved.steps : events[stop].previousSteps;
  const emitted = [];
  let calls = 0, mismatch = null;
  const result = await runHarnessTask({
    ...plan.config.agent, mode, question:start.question, retrieval,
    baseUrl:'https://replay.invalid', apiKey:'local-replay',
    detectorOptions:{...plan.config.detector,flashProfile:profile}, onEvent:e=>emitted.push(e),
    async fetchImpl(endpoint, request) {
      assert.equal(endpoint.hostname, 'replay.invalid');
      const usage = saved.usage[calls];
      if (!usage || calls>=length || receipts.get(sha(usage.responseId)) !== sha(request.body)) {
        mismatch = calls + 1;
        throw new Error('Replay stopped before a different request');
      }
      const truncated = calls+1===saved.steps && saved.end_reason?.kind==='max-tokens';
      return reply(replies[calls++].data.message.content,usage,truncated);
    }
  }).catch(error=>{ if (mode==='N' && mismatch) return null; throw error; });
  if (mode==='N' && mismatch) return {matched:calls, firstMismatch:mismatch};
  assert.ok(!mismatch && calls===length && result.steps===length, 'Request mismatch: '+saved.trial_id+' at '+(calls+1));
  assert.equal(result.status, stop < 0 ? saved.status : 'completed');
  if (result.status==='completed') {
    // The final search can yield no new sources. Native recovery then keeps
    // the first answer even when the last assistant message contains tools.
    const expectedAnswer = stop < 0 ? saved.result[0].output
      : replies[length-1].data.message.content.filter(b=>b.type==='text').map(b=>b.text).join('');
    assert.equal(result.answer,expectedAnswer);
  } else {
    assert.equal(result.status,'budget_exhausted');
    assert.equal(result.answer,'');
    assert.deepEqual(saved.result,[]);
    assert.equal(result.reason?.kind,saved.end_reason?.kind);
  }
  assert.equal(emitted.length,expected.length);
  for (const [i,{timeMs,...e}] of expected.entries()) {
    assert.deepEqual(JSON.parse(JSON.stringify(emitted[i])), e, 'Logged event mismatch '+saved.trial_id+' '+i);
  }
  return {matched:calls,firstMismatch:null};
}
