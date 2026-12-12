"""Describe intervention timing after Flash blind scoring, without storing any text."""
from collections import Counter
from hashlib import sha1, sha256
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNS = HERE / 'runs'
BENCHMARK = HERE.parents[1]


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def inspect(tid, evidence, record):
    path = RUNS / 'traces' / f'{tid}.jsonl'
    step, observed, direct = 0, set(), set()
    interventions = []
    pivot_calls = 0
    checker_cost = 0
    with path.open() as log:
        for line in log:
            event = json.loads(line)
            kind = event['type']
            if kind == 'usage':
                if event['model'] != 'deepseek-flash':
                    raise ValueError('Unexpected model')
                if event['role'] == 'agent':
                    step += 1
                else:
                    checker_cost += (event['inputTokens'] - 0.98 * event['cachedInputTokens']
                                     + 4 * event['outputTokens']) / 1e6
            elif kind == 'tool' and not event.get('error'):
                records = event['result'] if event['tool'] == 'search' else [event['result']]
                hits = {row['docid'] for row in records if row} & evidence
                if event.get('source') == 'pivot':
                    pivot_calls += 1
                    direct.update(hits - observed)
                observed.update(hits)
            elif kind in ('reminder', 'draft_review', 'answer_audit', 'route_reset', 'draft_checkpoint'):
                interventions.append({'step': step, 'event': kind, 'status': event.get('status')})
    if step != record['steps']:
        raise ValueError('Usage events differ from published steps')
    return {'traceSha256': digest(path), 'interventions': interventions, 'pivotCalls': pivot_calls,
            'evidenceSeen': len(observed), 'newEvidenceFromPivots': len(direct),
            'checkerCny': round(checker_cost, 12)}


analysis = read(HERE / 'analysis.json')
for name, expected in analysis['hashes'].items():
    if digest(HERE / name) != expected:
        raise ValueError(f'Scoring file changed: {name}')
protocol = read(HERE / 'protocol.json')
data = (BENCHMARK / 'upstream/topics-qrels/qrel_evidence.txt').read_bytes()
if sha1(f'blob {len(data)}\0'.encode() + data).hexdigest() != protocol['sourceGitBlob']:
    raise ValueError('Wrong evidence file')
annotations = {qid: set() for qid in analysis['questions']}
for line in data.decode().splitlines():
    qid, _, docid, relevance = line.split()
    if qid in annotations and float(relevance) > 0:
        annotations[qid].add(docid)
questions = {}
for qid, pair in analysis['questions'].items():
    signals = {name: inspect(f'{qid}-{side}-1', annotations[qid], pair[name])
               for name, side in [('official', 'A'), ('current', 'C')]}
    questions[qid] = {'evidenceCount': len(annotations[qid]), **signals,
                      'deltaCny': round(pair['current']['estimatedWeekendCny'] - pair['official']['estimatedWeekendCny'], 12)}
requests = list(map(json.loads, (RUNS / 'requests.jsonl').read_bytes().splitlines()))
events = Counter(e['event'] for r in questions.values() for e in r['current']['interventions'])
summary = {'requestSpanMs': max(r['at'] for r in requests) - min(r['startedAtMs'] for r in requests),
           'maxInFlight': max(r['activeAtStart'] for r in requests), 'currentEvents': dict(events),
           'currentTotals': {k: round(sum(r['current'][k] for r in questions.values()), 12)
                             for k in ('checkerCny', 'pivotCalls', 'newEvidenceFromPivots')}}
(HERE / 'diagnostics.json').write_text(json.dumps({'analysisSha256': digest(HERE / 'analysis.json'),
                                                  'summary': summary, 'questions': questions}, indent=2) + '\n')
print(summary)
for qid, r in questions.items():
    print(qid, 'A/C hits', r['official']['evidenceSeen'], r['current']['evidenceSeen'], 'of', r['evidenceCount'],
          'pivot gains', r['current']['newEvidenceFromPivots'], 'delta CNY', round(r['deltaCny'], 4))
