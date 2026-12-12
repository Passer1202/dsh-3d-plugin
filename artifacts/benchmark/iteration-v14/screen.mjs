// Question-only query generation. No qrels, judgments or previous answers in this process.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { appendFileSync } from 'node:fs';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { createOpenAIProgressChecker } from '../../../src/checker.js';
import { entityQueries, leadQueries } from '../../../src/search-leads.js';
import { createFlashTransport, flashConfig } from '../../../evaluation/flash-transport.mjs';
import { questionMap } from '../../../evaluation/run.mjs';

const here = new URL('.', import.meta.url);
const read = path => readFile(new URL(path, here), 'utf8');
const parse = async path => JSON.parse(await read(path));
const sha = text => createHash('sha256').update(text).digest('hex');
const [action, name = 'leads'] = process.argv.slice(2);
const phases = {leads: 'search_leads', entities: 'entity_leads', bridge: 'bridge_leads'};
assert.ok(['freeze', 'sample'].includes(action) && Object.hasOwn(phases, name));
const dir = new URL(name + '/', here);
const save = (file, data) => writeFile(new URL(file, dir), JSON.stringify(data, null, 2) + '\n', {flag: 'wx', mode: 0o600});
const original = await parse('../iteration-v12/flash/protocol.json');
const config = flashConfig(await parse('../../../evaluation/config.json'), original);
const raw = await read('../iteration-v12/flash/questions.jsonl');
const questions = questionMap(raw.trim().split('\n').map(line => JSON.parse(line)));
assert.equal(sha(raw), original.questionSha256);
assert.deepEqual([...questions.keys()], original.cohorts.development);
const files = ['src/checker.js', 'src/search-leads.js', 'src/openai-request.js', 'evaluation/config.json',
  'evaluation/run.mjs', 'evaluation/flash-transport.mjs', 'artifacts/benchmark/iteration-v14/screen.mjs',
  'artifacts/benchmark/iteration-v14/screen-recall.py'];
const plan = { phase: phases[name], cohort: [...questions.keys()], questionSha256: sha(raw),
  indexRevision: original.indexRevision, qrelsGitBlob: original.sourceGitBlob, model: config.checker, topK: 5,
  stopCny: 0.045, maxQueries: name === 'leads' ? 8 : 14, concurrency: 3,
  admission: { minimumPreviouslyMissedQuestions: 2, compare: 'v13 balanced', developmentOnly: true },
  hashes: Object.fromEntries(await Promise.all(files.map(async path => [path, sha(await read('../../../' + path))]))) };
if (action === 'freeze') {
  await mkdir(dir, { recursive: true });
  await save('plan.json', plan);
  console.log('Frozen', questions.size, 'question-only requests');
} else {
  assert.deepEqual(await parse(name + '/plan.json'), plan);
  const key = process.env.DEEPSEEK_API_KEY?.trim();
  if (!key) throw new Error('Missing DeepSeek key');
  await mkdir(new URL('private/', dir), { mode: 0o700 });
  const ledger = new URL('private/requests.jsonl', dir);
  const transport = createFlashTransport({ stopCny: plan.stopCny,
    onAttempt(e) { appendFileSync(ledger, JSON.stringify({at:Date.now(), ...e}) + '\n', {mode:0o600}); } });
  const check = createOpenAIProgressChecker({ ...config.checker, apiKey: key, fetchImpl: transport.fetch });
  const queue = [...questions];
  let failure;
  async function worker() {
    while (queue.length && !failure) {
      const [id, question] = queue.shift();
      const started = Date.now();
      const proposal = await check({phase:plan.phase, question});
      const elapsedMs = Date.now() - started;
      const queries = (name === 'entities' ? entityQueries : leadQueries)(proposal, plan.maxQueries);
      const { model, usage } = proposal;
      await save('private/' + id + '.json', { model, usage, elapsedMs, queries, questionSha256:sha(question) });
      if (!usage || model !== plan.model.model || proposal.issue) throw new Error(proposal.issue ?? 'Invalid planner usage');
    }
  }
  await Promise.all(Array.from({length:plan.concurrency}, () => worker().catch(e => { failure ??= e; })));
  console.log(transport.snapshot());
  if (failure) throw failure;
  await save('private/complete.json', {recorded:questions.size});
}
