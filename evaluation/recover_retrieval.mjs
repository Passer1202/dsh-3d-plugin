import { constants } from 'node:fs';
import { chmod, copyFile, mkdir, open, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { pathToFileURL } from 'node:url';
import { isDeepStrictEqual, parseArgs } from 'node:util';
import { BM25_UNAVAILABLE, makeSchedule, readJson, readJsonLines, readPartialTrace } from './run.mjs';

const tools = ['search', 'get_document'];
const statuses = ['completed', 'budget_exhausted', 'failed', 'cancelled', 'timeout', 'interrupted'];
const transportMessages = ['fetch failed', BM25_UNAVAILABLE];

function missingFile(error) {
  if (error.code !== 'ENOENT') throw error;
}

async function newPath(path) {
  const absolute = resolve(path);
  return join(await realpath(dirname(absolute)), basename(absolute));
}

function contains(directory, path) {
  const child = relative(directory, path);
  return !isAbsolute(child) && child !== '..' && !child.startsWith(`..${sep}`);
}

async function inspectTrial(source, trial) {
  const resultPath = join(`repeat-${trial.repeat}`, trial.condition, `${trial.queryId}.json`);
  const tracePath = `traces/${trial.id}.jsonl`;
  const record = await readJson(join(source, resultPath)).catch(missingFile);
  const hasResult = record !== undefined;
  if (hasResult && (record?.trial_id !== trial.id || record.query_id !== trial.queryId
      || record.condition !== trial.condition || record.repeat !== trial.repeat
      || record.metadata?.trace !== tracePath || !statuses.includes(record.status))) {
    throw new Error(`Run record does not match the schedule: ${trial.id}`);
  }
  const events = !hasResult || record.status === 'interrupted'
    ? await readPartialTrace(join(source, tracePath))
    : await readJsonLines(join(source, tracePath)).catch(missingFile);
  const hasTrace = events != null;
  if (hasResult && !hasTrace) throw new Error(`Missing trace for run record: ${trial.id}`);
  if ((hasResult || events?.length)
      && (events?.[0]?.type !== 'start' || !isDeepStrictEqual(events[0].trial, trial))) {
    throw new Error(`Trace does not match the schedule: ${trial.id}`);
  }
  const toolEvents = (events ?? []).filter(event => event.type === 'tool' && tools.includes(event.tool));
  if (hasResult) {
    for (const tool of tools) {
      if (record.tool_call_counts?.[tool] !== toolEvents.filter(event => event.tool === tool).length) {
        throw new Error(`Trace does not match recorded tool counts: ${trial.id}`);
      }
    }
  }
  const failures = toolEvents.filter(event => event.error === true && transportMessages.includes(event.failure?.message)).length;
  return { trial, resultPath: hasResult ? resultPath : null, tracePath: hasTrace ? tracePath : null, failures };
}

export async function recoverRetrieval({ source, destination, planOutput }) {
  const from = await realpath(source);
  const to = await newPath(destination);
  const planPath = await newPath(planOutput);
  if (contains(from, to) || contains(from, planPath) || contains(to, planPath)) {
    throw new Error('Destination and recovery plan must be outside the source and distinct');
  }
  const manifest = await readFile(join(from, 'manifest.json'));
  const { stage, split, schedule } = JSON.parse(manifest);
  if (!['formal', 'dev'].includes(stage) || !Array.isArray(split?.[stage]) || split[stage].length === 0
      || split[stage].some(id => typeof id !== 'string' || !/^[0-9]+$/u.test(id))
      || new Set(split[stage]).size !== split[stage].length || !isDeepStrictEqual(schedule, makeSchedule(split, stage))) {
    throw new Error('Source manifest does not match the planned A/B/C schedule');
  }

  const inspected = [];
  for (const trial of schedule) inspected.push(await inspectTrial(from, trial));
  const blocks = new Map();
  for (const row of inspected) {
    const key = `${row.trial.queryId}:${row.trial.repeat}`;
    if (!blocks.has(key)) blocks.set(key, []);
    blocks.get(key).push(row);
  }
  const withheld = [...blocks.values()].filter(rows => rows.some(row => row.failures > 0));
  const withheldIds = new Set(withheld.flatMap(rows => rows.map(row => row.trial.id)));
  const retained = inspected.filter(row => row.tracePath && !withheldIds.has(row.trial.id));
  const plan = {
    source: from,
    destination: to,
    criterion: { type: 'tool', names: tools, error: true, failureMessages: transportMessages },
    plannedTrials: schedule.length,
    neverStartedTrials: inspected.filter(row => !row.tracePath).length,
    transportErrors: inspected.reduce((total, row) => total + row.failures, 0),
    directlyAffectedTrials: inspected.filter(row => row.failures > 0).length,
    retainedTrials: retained.filter(row => row.resultPath).length,
    retainedTraceOnlyTrials: retained.filter(row => !row.resultPath).length,
    withheldTrials: withheldIds.size,
    affectedBlocks: withheld.map(rows => ({
      queryId: rows[0].trial.queryId,
      repeat: rows[0].trial.repeat,
      trials: rows.map(({ trial, failures }) => ({ id: trial.id, transportErrors: failures })),
    })),
  };

  await mkdir(to, { mode: 0o700 });
  let createdPlan = false;
  try {
    await writeFile(join(to, 'manifest.json'), manifest, { flag: 'wx', mode: 0o600 });
    for (const row of retained) {
      for (const path of [row.resultPath, row.tracePath].filter(Boolean)) {
        const target = join(to, path);
        await mkdir(dirname(target), { recursive: true, mode: 0o700 });
        await copyFile(join(from, path), target, constants.COPYFILE_EXCL | constants.COPYFILE_FICLONE);
        await chmod(target, 0o600);
      }
    }
    const planFile = await open(planPath, 'wx', 0o600);
    createdPlan = true;
    try {
      await planFile.writeFile(JSON.stringify(plan, null, 2) + '\n');
    } finally {
      await planFile.close();
    }
  } catch (error) {
    await rm(to, { recursive: true, force: true });
    if (createdPlan) await rm(planPath, { force: true });
    throw error;
  }
  return plan;
}

async function main() {
  const { values } = parseArgs({ options: {
    source: { type: 'string' }, destination: { type: 'string' }, 'plan-output': { type: 'string' },
  } });
  if (!values.source || !values.destination || !values['plan-output']) {
    throw new Error('Provide --source, --destination and --plan-output');
  }
  const plan = await recoverRetrieval({
    source: values.source, destination: values.destination, planOutput: values['plan-output'],
  });
  console.log(`Retained ${plan.retainedTrials}/${plan.plannedTrials} results and ${plan.retainedTraceOnlyTrials} trace-only runs. Withheld ${plan.affectedBlocks.length} full A/B/C blocks.`);
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  try {
    await main();
  } catch (error) {
    console.error(error instanceof SyntaxError ? 'Invalid JSON in recovery input' : error.message);
    process.exitCode = 1;
  }
}
