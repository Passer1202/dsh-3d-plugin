// Offline 3-way demonstration: Official (A) vs Contrast (C) vs Native Guided-v2 (C2).
// Runs entirely on native DSH with zero API calls.

import assert from 'node:assert/strict';
import { runHarnessTask } from '../src/runner.js';

const question = 'A waterfront exhibition took place in a former salt warehouse in 2011. Who organized it and what was the hall area?';
const filler = 'General civic calendar notice regarding seasonal harbor ferry timetables and bridge lighting. '.repeat(40);
const longBody = [
  '# Harbor Archive Exhibition Records',
  filler,
  '## 2011 Waterfront Exhibition',
  'The Harbor Archive organized the 2011 waterfront exhibition inside the restored former salt warehouse.',
  'Its main display hall covered 1,850 square meters along the old quay.',
  '## Earlier Maritime Shows',
  filler,
  '## Funding & Sponsors',
  'Municipal cultural grants covered maintenance costs for the building.',
].join('\n\n');

const batches = [
  [['search', { query: 'New York waterfront exhibition 2011' }], ['search', { query: 'New York salt warehouse show' }]],
  [['search', { query: 'New York canal gallery organizer' }], ['search', { query: 'New York warehouse hall' }]],
  [['search', { query: 'New York harbor archive 2011' }], ['search', { query: 'New York old quay exhibition' }]],
  [['get_document', { doc_id: 'warehouse' }]],
];

const snippets = [
  { docid: 'gallery', snippet: 'Canal Gallery directory.\n' + filler + ' Waterside venues overview.' },
  { docid: 'warehouse', snippet: '---\ntitle: Archive of Salt Warehouses\n---\n' + filler + ' Exhibition calendar for 2011.' },
];

async function runArm(mode, flashProfile) {
  const requests = [];
  const events = [];
  const result = await runHarnessTask({
    mode,
    question,
    provider: 'deepseek',
    model: 'demo',
    maxSteps: 100,
    maxTokens: 4096,
    baseUrl: 'https://demo.invalid',
    apiKey: 'local-demo',
    detectorOptions: flashProfile ? { flashProfile, finalizeAtLimit: true } : undefined,
    onEvent: e => events.push(e),
    checkProgress: async () => assert.fail('Local profile must not call a paid checker'),
    retrieval: {
      async search() { return snippets; },
      async getDocument() { return { docid: 'warehouse', text: longBody, truncated: true }; },
    },
    async fetchImpl(_, req) {
      const idx = requests.length;
      requests.push(JSON.parse(req.body).messages);
      const calls = batches[idx];
      const message = calls
        ? { tool_calls: calls.map(([name, args], j) => ({ id: `call_${idx}_${j}`, type: 'function', function: { name, arguments: JSON.stringify(args) } })) }
        : { content: 'The Harbor Archive; 1,850 square meters [warehouse].' };
      return Response.json({
        id: `step_${idx}`,
        model: 'demo',
        usage: { prompt_tokens: 10, prompt_cache_hit_tokens: 0, completion_tokens: 10 },
        choices: [{ finish_reason: calls ? 'tool_calls' : 'stop', message }],
      });
    },
  });
  const finalTools = requests.at(-1).filter(m => m.role === 'tool');
  const totalToolBytes = finalTools.reduce((s, m) => s + Buffer.byteLength(m.content), 0);
  const reminders = events.filter(e => e.type === 'reminder').map(e => e.message);
  const docMsg = JSON.parse(finalTools.at(-1).content);
  return { result, totalToolBytes, reminders, docMsg };
}

const armA = await runArm('A');
const armC = await runArm('C', 'contrast');
const armV2 = await runArm('C', 'guided-v2');

console.log('=== 离线三组对比演示（Official A vs Contrast C vs Native Guided-v2）===');
console.log(`工具上下文总字节：Official A = ${armA.totalToolBytes} B | Contrast C = ${armC.totalToolBytes} B | Guided-v2 = ${armV2.totalToolBytes} B`);
console.log(`触发提醒次数　　：Official A = ${armA.reminders.length} | Contrast C = ${armC.reminders.length} | Guided-v2 = ${armV2.reminders.length}`);
console.log(`长正文 omitted_sections 目录（Guided-v2）：${JSON.stringify(armV2.docMsg.omitted_sections ?? [])}`);
console.log('\n--- Contrast C 提醒文案（字符数:', armC.reminders[0]?.length ?? 0, '）---');
console.log(armC.reminders[0] ?? '(无)');
console.log('\n--- Guided-v2 提醒文案（字符数:', armV2.reminders[0]?.length ?? 0, '）---');
console.log(armV2.reminders[0] ?? '(无)');
