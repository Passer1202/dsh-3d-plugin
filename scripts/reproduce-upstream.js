import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { registerHooks } from 'node:module';
import { dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { cases } from './fixture-cases.js';

const revision = '841f76d3c51966375ebed9b25512ebce4ac02079';
const expectedSha256 = '0407eaea2ebbbcf3c3af86b088fe31cba874261339f33968e3a91688666d8b32';

async function verifySource(path) {
  const bytes = await readFile(path);
  const digest = createHash('sha256').update(bytes).digest('hex');
  assert.equal(digest, expectedSha256, 'Upstream source differs from the pinned commit');
}

export async function loadPublishedGuard() {
  const source = import.meta.resolve('@deepseek-ai/dsh-repeat-tool-reminder/src/index.ts');
  await verifySource(fileURLToPath(source));
  return import('@deepseek-ai/dsh-repeat-tool-reminder');
}

// Only the schema and message constructor are substituted when loading the
// unchanged TypeScript source on a machine that lacks the published package.
export async function loadPinnedGuard(path) {
  await verifySource(path);
  const upstreamUrl = pathToFileURL(path).href;
  const dependencies = new Map([
    ['@deepseek-ai/schemastery', 'const shape = {default: () => shape}; export default {object: () => shape, array: () => shape, string: () => shape, number: () => shape};'],
    ['@deepseek-ai/dsh-llm', 'export const createUserMessage = options => ({role: "user", ...options});'],
  ]);
  const hooks = registerHooks({
    resolve(specifier, context, nextResolve) {
      const substitute = context.parentURL === upstreamUrl && dependencies.get(specifier);
      return substitute
        ? { url: `data:text/javascript,${encodeURIComponent(substitute)}`, shortCircuit: true }
        : nextResolve(specifier, context);
    },
  });
  try {
    return await import(upstreamUrl);
  } finally {
    hooks.deregister();
  }
}

export function createUpstreamReplay(guard) {
  const listeners = new Map();
  const agent = {};
  guard.apply({ on: (name, listener) => listeners.set(name, listener) }, {
    thresholds: [3, 5, 8], include: ['search', 'get_document'], exclude: [],
    restartCountAfter: [], argumentsPreviewChars: 500,
  });
  let index = 0;
  return async (calls, messages = []) => {
    await listeners.get('agent/pre-step')({ agent, messages }, async () => ({}));
    const reminders = [];
    for (const call of calls) {
      index += 1;
      const result = await listeners.get('tools/post-execute')(
        { agent, name: call.tool, arguments: call.arguments },
        { isError: call.error ?? false, value: call.documents },
        async () => ({}),
      );
      for (const notice of result.additionalContexts ?? []) {
        assert.equal(notice.source.kind, 'repeat-tool-reminder');
        reminders.push({ callId: index, message: notice.content[0].text });
      }
    }
    return reminders;
  };
}

async function main() {
  const source = process.argv[2] ? resolve(process.argv[2]) : null;
  const output = resolve(process.argv[3] ?? 'artifacts/offline/upstream-replay.json');
  const guard = source ? await loadPinnedGuard(source) : await loadPublishedGuard();
  const replayed = [];
  for (const item of cases) {
    const replay = createUpstreamReplay(guard);
    const reminders = [];
    for (const batch of item.batches) reminders.push(...await replay(batch));
    assert.deepEqual(reminders.map(({ callId }) => callId), item.expectedUpstream, item.id);
    replayed.push({ ...item, reminders });
  }
  const report = {
    kind: 'synthetic-upstream-hook-replay',
    execution: source ? 'source-with-dependency-stubs' : 'published-guard-with-real-dependencies',
    revision,
    sourceSha256: expectedSha256,
    cases: replayed,
  };
  await mkdir(dirname(output), { recursive: true });
  await writeFile(output, `${JSON.stringify(report, null, 2)}\n`);
  for (const item of replayed) {
    console.log(`${item.id}: ${item.reminders.map(({ callId }) => callId).join(', ') || 'no reminders'}`);
  }
  console.log(output);
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await main();
}
