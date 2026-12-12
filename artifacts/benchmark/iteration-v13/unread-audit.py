"""Post-scoring diagnostic. Never imported into the agent or the trial runner."""
from collections import Counter
from hashlib import sha1, sha256
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
archive = HERE.parent / 'iteration-v12/flash'
protocol = json.loads((archive / 'protocol.json').read_bytes())
raw = (HERE.parent / 'upstream/topics-qrels/qrel_evidence.txt').read_bytes()
if sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() != protocol['sourceGitBlob']:
    raise ValueError('Expected the frozen evidence file')
evidence = {q: set() for q in protocol['cohorts']['development']}
for row in raw.decode().splitlines():
    q, _, docid, score = row.split()
    if q in evidence and float(score) > 0:
        evidence[q].add(docid)


def inspect(root, side, label):
    data = json.loads((root / 'analysis.json').read_bytes())
    diag = json.loads((root / 'diagnostics.json').read_bytes())
    if diag['analysisSha256'] != sha256((root / 'analysis.json').read_bytes()).hexdigest():
        raise ValueError('Changed reviewed data')
    stats = Counter(wrong=0, noHit=0, noOpen=0, someOpened=0, allHitsOpened=0,
                    reminders=0, withUnreadEvidence=0, recoveries=0, recommended=0, relevantRecommendations=0,
                    newEvidenceAfterRecovery=0)
    for qid, known in evidence.items():
        path = root / 'runs/traces' / f'{qid}-{side}-1.jsonl'
        if sha256(path.read_bytes()).hexdigest() != diag['questions'][qid][label]['traceSha256']:
            raise ValueError('Trial changed')
        found, opened, at_retry = set(), set(), None
        with path.open() as log:
            for event in map(json.loads, log):
                if event['type'] == 'reminder':
                    stats['reminders'] += 1
                    stats['withUnreadEvidence'] += bool(found - opened)
                if event['type'] == 'recovery_start':
                    stats['recoveries'] += 1
                    at_retry = found.copy()
                    stats['recommended'] += len(event['unread'])
                    stats['relevantRecommendations'] += len(known.intersection(event['unread']))
                if event['type'] != 'tool' or event.get('error'):
                    continue
                if event['tool'] == 'search':
                    found.update(known.intersection(hit['docid'] for hit in event['result']))
                elif event['tool'] == 'get_document' and event.get('result'):
                    opened.add(event['result']['docid'])
        stats['newEvidenceAfterRecovery'] += at_retry is not None and bool(found - at_retry)
        if data['questions'][qid][label]['correct']:
            continue
        stats['wrong'] += 1
        key = 'noHit' if not found else 'noOpen' if not found & opened else 'someOpened' if found - opened else 'allHitsOpened'
        stats[key] += 1
    return stats


results = {'official': inspect(archive, 'A', 'official'), 'v12': inspect(archive, 'C', 'current')}
for profile in ['lean', 'balanced', 'recovery']:
    results[profile] = inspect(HERE / profile, 'C', 'candidate')
print(json.dumps(results, indent=2))
