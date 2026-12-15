import test from 'node:test';
import assert from 'node:assert/strict';
import { Context } from '@deepseek-ai/cordis';
import AgentRegistry from '@deepseek-ai/dsh-agent';
import AgentLoop from '@deepseek-ai/dsh-agent-loop';
import LlmRuntime, { LlmAdapter, createUserMessage } from '@deepseek-ai/dsh-llm';
import SessionStore from '@deepseek-ai/dsh-session';
import SessionProjectionRegistry from '@deepseek-ai/dsh-session-projection';
import SystemPrompt from '@deepseek-ai/dsh-system-prompt';
import * as nativeToolRegistry from '@deepseek-ai/dsh-tool-registry-native';
import ToolsService, { defineTool } from '@deepseek-ai/dsh-tools';

import { extractPassagesV2, PASSAGE_GAP } from '../src/passage-extract.js';
import { extractRecurringAssumptions, createGuidedDetector, createUnreadTracker } from '../src/guided-v2.js';
import * as progressRetrievalGuard from '../src/dsh-plugin.js';
import { runHarnessTask } from '../src/runner.js';

test('extractPassagesV2 aligns sentence boundaries, aggregates multi-query hits, preserves dates/units and lists omitted headings', () => {
  const question = 'Which engineer designed the river suspension bridge? What was its main span length?';
  const fillerA = 'Routine municipal maintenance notes about streetlamps and paving stones. '.repeat(75);
  const fillerB = 'Additional archival records concerning regional railway timetables and ticket pricing. '.repeat(75);
  const fillerC = 'Quarterly harbor weather logs and lighthouse lamp oil inventory sheets. '.repeat(75);
  const docText = [
    '# Municipal Infrastructure Archive',
    fillerA,
    '## Bridge Design',
    'The river suspension bridge project was approved by the council. Engineer Clara Lindholm led the structural blueprint.',
    'The main deck measured 412.5 meters across the gorge and opened in 1928 under budget.',
    '## Financial Ledger',
    fillerB,
    '## References',
    fillerB,
    '## External Links',
    fillerB,
    '## Ceremonial Awards',
    fillerC,
    '## Later Renovations',
    fillerA,
  ].join('\n\n');

  const res = extractPassagesV2(docText, question, ['Clara Lindholm blueprint', 'suspension bridge'], { body: true });
  assert.equal(res.truncated, true);
  assert.ok(res.text.length < docText.length);
  // Keeps key multi-hop factual sentence with exact unit + year + engineer name intact
  assert.match(res.text, /Clara Lindholm led the structural blueprint\./u);
  assert.match(res.text, /412\.5 meters across the gorge and opened in 1928 under budget\./u);
  // Every extracted span is an exact verbatim substring in ascending order
  let cursor = 0;
  for (const span of res.text.split(PASSAGE_GAP).filter(Boolean)) {
    const pos = docText.indexOf(span, cursor);
    assert.ok(pos >= cursor, `Span must appear verbatim in original order: ${span.slice(0, 60)}`);
    cursor = pos + span.length;
  }
  // Lists substantive headings from skipped sections while filtering boilerplate ("References", "External Links")
  assert.ok(Array.isArray(res.omittedSections));
  assert.ok(res.omittedSections.length >= 1);
  assert.ok(res.omittedSections.some(h => /Financial Ledger|Later Renovations|Ceremonial Awards/u.test(h)));
  assert.ok(!res.omittedSections.some(h => /^References$|^External Links$/iu.test(h)));
});

test('extractRecurringAssumptions captures multi-word phrases and stems plurals while excluding question words', () => {
  const question = 'Which museum hosted an exhibition in 1997? The public balcony overlooks a canal.';
  const queries = [
    'New York museums 1997 exhibition',
    'New York museum balcony canal',
    'New York art gallery 1997',
    'Delft gallery 1997',
  ];
  const assumptions = extractRecurringAssumptions(question, queries);
  // Captures multi-word proper phrase "new york" without repeating "new" and "york" separately
  assert.ok(assumptions.includes('new york'));
  assert.ok(!assumptions.includes('new'));
  assert.ok(!assumptions.includes('york'));
  // Captures stemmed recurring term "gallery" (appeared in 2 of 4 >= ceil(4/3)=2)
  assert.ok(assumptions.includes('gallery'));
  // Does not flag question term "museum" / "museums"
  assert.ok(!assumptions.includes('museum'));
  assert.ok(!assumptions.includes('museums'));
});

test('guided-v2 avoids premature step-2 firing on fresh exploratory hits and prioritizes low-novelty stagnation', async () => {
  const question = 'Which botanist discovered the alpine fern in 1894?';
  const detector = createGuidedDetector(question, { earlyLeadScoreThreshold: 99 });

  // Step 1 & Step 2: 100% fresh results with weak boilerplate titles -> should NOT prematurely burn notice at step 2
  for (let step = 1; step <= 2; step++) {
    for (let i = 0; i < 2; i++) {
      detector.record({
        tool: 'search',
        arguments: { query: `Switzerland flora ${step}-${i}` },
        documents: [{ id: `fresh-${step}-${i}`, text: 'Unrelated travel note' }],
      });
    }
    const r = await detector.flush({ step });
    assert.equal(r.reminder, null, `Step ${step} should not prematurely fire on fresh low-score hits`);
  }

  // Step 3 & Step 4: low-novelty recycling of previously seen IDs -> low-novelty takes priority!
  for (let step = 3; step <= 4; step++) {
    detector.record({
      tool: 'search',
      arguments: { query: `Switzerland alpine plant ${step}` },
      documents: [
        { id: 'fresh-1-0', text: 'Unrelated travel note' },
        { id: 'fresh-1-1', text: 'Unrelated travel note' },
        { id: 'fresh-2-0', text: 'Unrelated travel note' },
        { id: 'fresh-2-1', text: 'Unrelated travel note' },
      ],
    });
    const r = await detector.flush({ step });
    if (step === 3) {
      assert.equal(r.reminder, null);
    } else {
      assert.ok(r.reminder);
      assert.equal(r.candidate.reason, 'low-novelty');
      assert.match(r.reminder.message, /switzerland/u);
      assert.match(r.reminder.message, /falsifying query/u);
    }
  }
});

test('guided-v2 reserves a late-opportunity slot for newly discovered high-value unread docs and supports late convergence', async () => {
  const question = 'Which architect designed the 1928 Baltic salt warehouse in Riga?';
  const detector = createGuidedDetector(question, {
    maxGeneralNotices: 1,
    maxLateOpportunityNotices: 1,
    earlyLeadScoreThreshold: 99,
    lateLeadScoreThreshold: 3.0,
    lateConvergenceStep: 10,
  });

  // Burn the 1 general notice via low-novelty loop
  detector.record({ tool: 'search', arguments: { query: 'warehouse 1' }, documents: [{ id: 'd1', text: 'Old note' }] });
  await detector.flush({ step: 1 });
  detector.record({ tool: 'search', arguments: { query: 'warehouse 2' }, documents: [{ id: 'd1', text: 'Old note' }] });
  await detector.flush({ step: 2 });
  detector.record({ tool: 'search', arguments: { query: 'warehouse 3' }, documents: [{ id: 'd1', text: 'Old note' }] });
  const firstNotice = await detector.flush({ step: 3 });
  assert.equal(firstNotice.candidate.reason, 'low-novelty');

  // Later, a brand-new high-relevance document appears across 2 distinct queries and goes unread during a stall
  const goldSnippet = '---\ntitle: Riga Baltic Salt Warehouse 1928\n---\nArchitect history for the 1928 Baltic salt warehouse in Riga.';
  detector.record({
    tool: 'search',
    arguments: { query: 'Baltic harbor buildings' },
    documents: [{ id: 'gold-doc', text: goldSnippet }],
  });
  assert.equal((await detector.flush({ step: 4 })).reminder, null);

  detector.record({
    tool: 'search',
    arguments: { query: 'Riga port storage' },
    documents: [
      { id: 'gold-doc', text: goldSnippet },
      { id: 'd1', text: 'Old note' },
    ],
  });
  const lateNotice = await detector.flush({ step: 5 });
  assert.ok(lateNotice.reminder);
  assert.equal(lateNotice.candidate.reason, 'late-unread-lead');
  assert.ok(lateNotice.candidate.unopened.includes('gold-doc'));

  // Now agent reads the doc, then later stalls at step >= 10 -> triggers late-convergence once
  detector.record({ tool: 'get_document', arguments: { doc_id: 'gold-doc' }, documents: [{ id: 'gold-doc', text: 'Full text' }] });
  assert.equal((await detector.flush({ step: 6 })).reminder, null);

  detector.record({ tool: 'search', arguments: { query: 'extra check 1' }, documents: [{ id: 'd1', text: 'Old note' }] });
  assert.equal((await detector.flush({ step: 10 })).reminder, null);
  detector.record({ tool: 'search', arguments: { query: 'extra check 2' }, documents: [{ id: 'd1', text: 'Old note' }] });
  const conv = await detector.flush({ step: 11 });
  assert.ok(conv.reminder);
  assert.equal(conv.candidate.reason, 'late-convergence');
});

test('unread tracker resurfaces a previously offered document when later distinct queries boost its support', () => {
  const question = 'Which composer wrote the 1912 cello concerto in Prague?';
  const tracker = createUnreadTracker();
  tracker.observe({
    tool: 'search',
    arguments: { query: 'Prague cello' },
    documents: [{ id: 'docA', text: '---\ntitle: Prague Cello Concerto 1912\n---\nPerformed in Prague in 1912.' }],
  });
  const first = tracker.choose(question);
  assert.deepEqual(first.map(([id]) => id), ['docA']);
  // Without new support, docA is not repeated
  assert.deepEqual(tracker.choose(question), []);
  // After a second distinct query hits docA again, its cross-query support increases so it can resurface
  tracker.observe({
    tool: 'search',
    arguments: { query: '1912 concerto composer' },
    documents: [{ id: 'docA', text: '---\ntitle: Prague Cello Concerto 1912\n---\nPerformed in Prague in 1912.' }],
  });
  const second = tracker.choose(question);
  assert.deepEqual(second.map(([id]) => id), ['docA']);
});

test('guided-v2 runs natively inside DSH tools/post-execute with prefix stability, reversible reads, and 2x2 ablation switches', async () => {
  const question = 'What year did the harbor tramway close?';
  const longFiller = 'General coastal tourism brochure text with unrelated descriptions. '.repeat(120);
  const snippet = 'Harbor Transit History\n' + longFiller.slice(0, 4000) + ' The harbor tramway closed in 1964 after storm damage.';
  const body = [
    '# Harbor Transit',
    longFiller,
    '## Tramway Closure',
    'The harbor tramway closed permanently in 1964.',
    '## Ferry Schedules',
    longFiller,
    '## Ticket Tariffs',
    longFiller,
  ].join('\n\n');
  const hit = { docid: 'tram-1', snippet, score: 5, truncated: true };
  const fullDoc = { docid: 'tram-1', text: body, truncated: true };

  // Scripted 5-step trajectory:
  // Step 1: search (opening -> preserved verbatim)
  // Step 2: search same doc (later -> compressed to same_excerpt)
  // Step 3: get_document (1st read -> compressed with omitted_sections)
  // Step 4: get_document same doc (2nd read -> full text reversible)
  // Step 5: get_document same doc (3rd read -> same_body: true) -> Step 6: final answer
  const scriptedCalls = [
    [['search', { query: 'harbor tramway' }]],
    [['search', { query: 'harbor tramway close' }]],
    [['get_document', { doc_id: 'tram-1' }]],
    [['get_document', { doc_id: 'tram-1' }]],
    [['get_document', { doc_id: 'tram-1' }]],
  ];

  const requests = [];
  const result = await runHarnessTask({
    mode: 'C',
    question,
    model: 'mock',
    baseUrl: 'https://example.invalid',
    apiKey: 'mock',
    detectorOptions: { flashProfile: 'guided-v2', compress: true, enableGuidance: true },
    retrieval: {
      async search() { return [hit]; },
      async getDocument() { return fullDoc; },
    },
    async fetchImpl(_, options) {
      const idx = requests.length;
      const parsed = JSON.parse(options.body);
      requests.push(parsed.messages);
      const calls = scriptedCalls[idx];
      const message = calls
        ? { tool_calls: calls.map(([name, args], j) => ({ id: `c_${idx}_${j}`, type: 'function', function: { name, arguments: JSON.stringify(args) } })) }
        : { content: '1964 [tram-1]' };
      return Response.json({
        id: `resp_${idx}`,
        model: 'mock',
        choices: [{ message, finish_reason: calls ? 'tool_calls' : 'stop' }],
      });
    },
  });

  assert.equal(result.status, 'completed');
  assert.equal(result.answer, '1964 [tram-1]');

  // Verify strict prefix stability across all 6 requests (KV-Cache guarantee!)
  for (let i = 1; i < requests.length; i++) {
    assert.deepEqual(
      requests[i].slice(0, requests[i - 1].length),
      requests[i - 1],
      `Request ${i} must preserve exact byte-identical prefix of request ${i - 1}`
    );
  }

  const finalToolMsgs = requests.at(-1).filter(m => m.role === 'tool').map(m => JSON.parse(m.content));
  assert.equal(finalToolMsgs.length, 5);
  // Step 1 search preserved verbatim
  assert.equal(finalToolMsgs[0][0].snippet, snippet);
  // Step 2 search collapsed to same_excerpt
  assert.deepEqual(finalToolMsgs[1], [{ docid: 'tram-1', same_excerpt: true }]);
  // Step 3 1st get_document compressed with omitted_sections & reversible note
  assert.equal(finalToolMsgs[2].docid, 'tram-1');
  assert.equal(finalToolMsgs[2].truncated, true);
  assert.ok(finalToolMsgs[2].text.length < body.length);
  assert.match(finalToolMsgs[2].text, /1964/u);
  assert.ok(Array.isArray(finalToolMsgs[2].omitted_sections) && finalToolMsgs[2].omitted_sections.length >= 1);
  assert.ok(finalToolMsgs[2].omitted_sections.some(h => h === 'Ferry Schedules' || h === 'Ticket Tariffs'));
  // Step 4 2nd get_document returns complete text (reversible!)
  assert.equal(finalToolMsgs[3].text, body);
  // Step 5 3rd get_document collapses to same_body
  assert.deepEqual(finalToolMsgs[4], { docid: 'tram-1', same_body: true });

  // Raw tool observations in runner events still contain un-compressed docid/snippet for recall scoring
  const toolEvents = result.events.filter(e => e.type === 'tool');
  assert.equal(toolEvents.length, 5);
  assert.equal(toolEvents[1].documents[0].id, 'tram-1');
  assert.equal(toolEvents[1].documents[0].text, snippet);

  // Also test 2x2 ablation switch: compress: false keeps full payloads untouched
  const uncompressedReqs = [];
  await runHarnessTask({
    mode: 'C',
    question,
    model: 'mock',
    baseUrl: 'https://example.invalid',
    apiKey: 'mock',
    detectorOptions: { flashProfile: 'guided-v2', compress: false, enableGuidance: true },
    retrieval: {
      async search() { return [hit]; },
      async getDocument() { return fullDoc; },
    },
    async fetchImpl(_, options) {
      const idx = uncompressedReqs.length;
      uncompressedReqs.push(JSON.parse(options.body).messages);
      const calls = scriptedCalls.slice(0, 3)[idx];
      const message = calls
        ? { tool_calls: calls.map(([name, args], j) => ({ id: `u_${idx}_${j}`, type: 'function', function: { name, arguments: JSON.stringify(args) } })) }
        : { content: '1964 [tram-1]' };
      return Response.json({ choices: [{ message, finish_reason: calls ? 'tool_calls' : 'stop' }] });
    },
  });
  const uncompTools = uncompressedReqs.at(-1).filter(m => m.role === 'tool').map(m => JSON.parse(m.content));
  assert.equal(uncompTools[1][0].snippet, snippet);
  assert.equal(uncompTools[2].text, body);
});

test('standalone DSH plugin with coding adapter deduplicates identical file ranges, permits pagination, compacts verbose shell logs, and flags repeated failing tests', async () => {
  const ctx = new Context();
  const seenRequests = [];
  const detections = [];

  await ctx.plugin(SessionProjectionRegistry);
  await ctx.plugin(SessionStore);
  await ctx.plugin(AgentRegistry);
  await ctx.plugin(LlmRuntime);
  await ctx.plugin(SystemPrompt, { includeHarnessIdentity: false, includeRuntimeContext: false, personaPrefix: 'Fix the failing unit test.' });
  await ctx.plugin(ToolsService);
  await ctx.plugin(nativeToolRegistry);
  await ctx.plugin(AgentLoop, { maxParallelToolCalls: 2 });
  await ctx.plugin(progressRetrievalGuard, {
    compress: true,
    enableGuidance: true,
    enableCodingAdapter: true,
    onEvent: e => detections.push(e),
  });

  ctx.tools.register(defineTool({
    name: 'read_file',
    description: 'Read a line range of a file.',
    parameters: {
      path: { type: 'string', required: true },
      start_line: { type: 'number', required: true },
      end_line: { type: 'number', required: true },
    },
    output: { schema: { type: 'string' }, render: (_a, v) => [{ type: 'text', text: v }] },
    async execute({ path, start_line, end_line }) {
      return `Content of ${path} lines ${start_line}-${end_line}`;
    },
  }));

  ctx.tools.register(defineTool({
    name: 'bash',
    description: 'Run shell command.',
    parameters: { command: { type: 'string', required: true } },
    output: { schema: { type: 'string' }, render: (_a, v) => [{ type: 'text', text: v }] },
    async execute() {
      return 'START LOG\n' + 'ok test line\n'.repeat(350) + 'FAILED: AssertionError expected 200 got 500 in 12ms';
    },
  }));

  const steps = [
    [['read_file', { path: 'app.js', start_line: 1, end_line: 50 }]],
    [['read_file', { path: 'app.js', start_line: 51, end_line: 100 }]], // pagination -> NOT duplicate!
    [['read_file', { path: 'app.js', start_line: 1, end_line: 50 }]],  // exact repeat -> collapsed!
    [['bash', { command: 'npm test' }]],
    [['bash', { command: 'npm test' }]],
    [['bash', { command: 'npm test' }]], // 3rd identical failing test -> triggers coding-error-loop!
  ];

  // Minimal native DSH LLM adapter (proves plugin works with ANY standard LlmAdapter!)
  class MockNativeAdapter extends LlmAdapter {
    async *stream({ messages }) {
      const idx = seenRequests.length;
      seenRequests.push(messages);
      const calls = steps[idx];
      if (calls) {
        for (const [j, [toolName, args]] of calls.entries()) {
          const block = { type: 'tool-call', id: `m_${idx}_${j}`, name: toolName, arguments: JSON.stringify(args) };
          yield { type: 'block-start', index: j, blockType: 'tool-call' };
          yield { type: 'tool-call-delta', index: j, id: block.id, name: block.name, argumentsDelta: block.arguments };
          yield { type: 'block-end', index: j, block };
        }
        yield { type: 'finish', reason: { kind: 'tool-calls' } };
      } else {
        const block = { type: 'text', text: 'Done investigating.' };
        yield { type: 'block-start', index: 0, blockType: 'text' };
        yield { type: 'text-delta', index: 0, text: block.text };
        yield { type: 'block-end', index: 0, block };
        yield { type: 'finish', reason: { kind: 'stop' } };
      }
    }
  }
  ctx.llm.registerAdapter(['mock-native'], new MockNativeAdapter());

  const handle = await ctx.agents.create({ sessionId: 'coding-demo', agentOptions: { provider: 'mock-native', model: 'm' } });
  try {
    handle.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'Fix failing test in app.js' }], source: { kind: 'user' } }));
    await handle.agent.whenIdle();

    const finalMsgs = seenRequests.at(-1);
    const toolTexts = finalMsgs.filter(m => m.role === 'tool').map(m => m.content.map(b => b.text).join(''));
    // First read and paginated second read both preserved
    assert.match(toolTexts[0], /lines 1-50/u);
    assert.match(toolTexts[1], /lines 51-100/u);
    // Repeated identical read collapsed to same_content
    assert.deepEqual(JSON.parse(toolTexts[2]), { path: 'app.js', range: [1, 50], same_content: true });
    // Verbose bash output compacted while preserving head & failure tail
    assert.match(toolTexts[3], /START LOG/u);
    assert.match(toolTexts[3], /omitted \d+ chars/u);
    assert.match(toolTexts[3], /AssertionError expected 200 got 500/u);
    // Coding error loop reminder injected after 3rd failing test
    const codingReminder = detections.find(d => d.domain === 'coding' && d.reminder);
    assert.ok(codingReminder);
    assert.equal(codingReminder.candidate.reason, 'coding-error-loop');
    assert.match(codingReminder.reminder.message, /Repeated failing command detected/u);
  // Cleanup & test early-refusal guard via runHarnessTask
  } finally {
    await handle.dispose();
    await ctx.fiber.dispose();
  }
});

test('guided-v2 early-refusal guard steers premature give-ups while leaving concrete cited answers untouched', async () => {
  const question = 'What was the original title of the pre-2017 drama series?';
  const requests = [];
  let turnPhase = 0;

  const result = await runHarnessTask({
    mode: 'C',
    question,
    model: 'mock',
    baseUrl: 'https://example.invalid',
    apiKey: 'mock',
    detectorOptions: { flashProfile: 'guided-v2', compress: true, enableGuidance: true, enableRefusalGuard: true },
    retrieval: {
      async search() {
        return [{ docid: 'd-series', snippet: 'Winter Sun (Kis Gunesi) is a Turkish drama.', score: 5, truncated: false }];
      },
      async getDocument() {
        return { docid: 'd-series', text: 'Winter Sun (Kis Gunesi)', truncated: false };
      },
    },
    async fetchImpl(_, options) {
      const parsed = JSON.parse(options.body);
      requests.push(parsed.messages);
      turnPhase += 1;
      let message;
      if (turnPhase === 1) {
        message = {
          tool_calls: [
            { id: 'r1', type: 'function', function: { name: 'search', arguments: JSON.stringify({ query: 'drama 1' }) } },
            { id: 'r2', type: 'function', function: { name: 'search', arguments: JSON.stringify({ query: 'drama 2' }) } },
          ],
        };
      } else if (turnPhase === 2) {
        // Premature give-up at step 2 -> should be steered!
        message = { content: 'I could not verify the answer from the corpus and cannot determine the original title.' };
      } else if (turnPhase === 3) {
        // After steering, agent searches concrete candidate
        message = {
          tool_calls: [
            { id: 'r3', type: 'function', function: { name: 'search', arguments: JSON.stringify({ query: 'Kis Gunesi Winter Sun' }) } },
          ],
        };
      } else {
        message = { content: 'The original title is Kis Gunesi [d-series].' };
      }
      return Response.json({
        id: `ref_${turnPhase}`,
        model: 'mock',
        choices: [{ message, finish_reason: message.tool_calls ? 'tool_calls' : 'stop' }],
      });
    },
  });

  assert.equal(result.status, 'completed');
  assert.match(result.answer, /Kis Gunesi/u);
  assert.ok(result.events.some(e => e.type === 'refusal_guard'));
  // Prefix stability still holds across all requests including after refusal steering!
  for (let i = 1; i < requests.length; i++) {
    assert.deepEqual(requests[i].slice(0, requests[i - 1].length), requests[i - 1]);
  }
});
