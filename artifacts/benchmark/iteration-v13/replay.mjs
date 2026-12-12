// Only examine tool responses, never labels, scores or the final answer.
import { readFile } from 'node:fs/promises';
import { strict as assert } from 'node:assert';
import { leanMessages, localFlashProfile } from '../../../src/lean-retrieval.js';

const dir = new URL('../iteration-v12/flash/', import.meta.url);
const read = file => readFile(new URL(file, dir), 'utf8');
const ids = JSON.parse(await read('protocol.json')).cohorts.development;
const empty = () => ({ calls: 0, documents: 0, reused: 0, originalBytes: 0, projectedBytes: 0 });
const profile = process.argv[2] ?? 'lean';
assert.ok(localFlashProfile(profile));
const report = { profile, original: 'v12 Flash A', trials: ids.length, search: empty(), get_document: empty() };
for (const id of ids) {
  const events = (await read('runs/traces/' + id + '-A-1.jsonl')).trim().split('\n').map(line => JSON.parse(line));
  const question = events[0].question;
  const history = [];
  const prior = new Set();
  for (const item of events.filter(e => e.type === 'tool' && !e.source && !e.error)) {
    const call = { id: item.callId, function: { name: item.tool, arguments: JSON.stringify(item.arguments) } };
    history.push({ role: 'assistant', tool_calls: [call] },
      { role: 'tool', tool_call_id: call.id, content: JSON.stringify(item.result) });
  }
  const projected = leanMessages(history, question, profile);
  const middle = 2 * Math.floor(history.length / 4);
  assert.deepEqual(projected.slice(0, middle), leanMessages(history.slice(0, middle), question, profile));
  for (let i = 1; i < projected.length; i += 2) {
    const kind = history[i - 1].tool_calls[0].function.name;
    const stats = report[kind];
    const value = JSON.parse(history[i].content);
    const result = JSON.parse(projected[i].content);
    assert.equal(history[i].tool_call_id, projected[i].tool_call_id);
    stats.calls++;
    stats.originalBytes += Buffer.byteLength(history[i].content);
    stats.projectedBytes += Buffer.byteLength(projected[i].content);
    if (!value) { assert.equal(result, value); continue; }
    const raw = [value].flat();
    const docs = [result].flat();
    assert.equal(raw.length, docs.length);
    for (const [index, doc] of docs.entries()) {
      stats.documents++;
      assert.equal(doc.docid, raw[index].docid);
      if (doc.same_excerpt) {
        assert.ok(prior.has(doc.docid));
        stats.reused++;
        continue;
      }
      const key = kind === 'search' ? 'snippet' : 'text';
      if (kind === 'search') prior.add(doc.docid);
      let pos = 0;
      for (const chunk of doc[key].split('\n[…]\n').filter(Boolean)) {
        const start = raw[index][key].indexOf(chunk, pos);
        assert.ok(start >= pos);
        pos = start + chunk.length;
      }
    }
  }
}
console.log(JSON.stringify(report, null, 2));
