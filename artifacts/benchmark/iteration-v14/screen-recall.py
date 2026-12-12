"""Replay generated queries on the pinned BM25 corpus. Load labels only after searching."""
from hashlib import sha1, sha256
import json
from pathlib import Path
import sys

from pyserini.search.lucene import LuceneSearcher

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
DIR = HERE / sys.argv[1]


def read(name):
    return json.loads((DIR / name).read_bytes())


plan = read('plan.json')
assert read('private/complete.json') == {'recorded': len(plan['cohort'])}
assert all(sha256((ROOT / name).read_bytes()).hexdigest() == expected for name, expected in plan['hashes'].items())
config = json.loads((ROOT / 'evaluation/config.json').read_bytes())['retrieval']
index = HERE.parent / 'huggingface/hub/datasets--Tevatron--browsecomp-plus-indexes/snapshots' / plan['indexRevision'] / 'bm25'
searcher = LuceneSearcher(str(index))
searcher.set_bm25(config['k1'], config['b'])
assert config['k'] == plan['topK']
hits, charges, hashes = {}, [], {}
for qid in plan['cohort']:
    name = 'private/' + qid + '.json'
    row = read(name)
    hashes[qid] = sha256((DIR / name).read_bytes()).hexdigest()
    assert row['model'] == plan['model']['model'] and len(row['queries']) <= plan['maxQueries']
    usage = row['usage']
    charges.append(round((usage['inputTokens'] - usage['cachedInputTokens'] * .98 + usage['outputTokens'] * 4) / 1e6, 12))
    hits[qid] = [[hit.docid for hit in searcher.search(q, k=plan['topK'])] for q in row['queries']]
requests = list(map(json.loads, (DIR / 'private/requests.jsonl').read_bytes().splitlines()))
assert all(r['status'] == 200 for r in requests)
assert sorted(charges) == sorted(round(r['estimatedCny'], 12) for r in requests)
assert sum(charges) <= plan['stopCny']
data = (HERE.parent / 'upstream/topics-qrels/qrel_evidence.txt').read_bytes()
assert sha1(f'blob {len(data)}\0'.encode() + data).hexdigest() == plan['qrelsGitBlob']
evidence = {q: set() for q in hits}
for row in data.decode().splitlines():
    qid, _, docid, rel = row.split()
    if qid in hits and float(rel) > 0:
        evidence[qid].add(docid)
before = json.loads((HERE.parent / 'iteration-v13/balanced/diagnostics.json').read_text())['questions']
questions = {}
for qid, batches in hits.items():
    positions = [(index, rank) for index, batch in enumerate(batches, 1)
                 for rank, docid in enumerate(batch, 1) if docid in evidence[qid]]
    questions[qid] = dict(queries=len(batches), previousMiss=not before[qid]['candidate']['evidenceRecall'],
                          firstHit=min(positions, default=None),
                          hits=len({docid for batch in batches for docid in batch} & evidence[qid]))
gains = sum(bool(r['firstHit']) and r['previousMiss'] for r in questions.values())
report = dict(questions=questions, independentQueries=sum(map(len, hits.values())),
              hitQuestions=sum(bool(r['firstHit']) for r in questions.values()), newHitQuestions=gains,
              passed=gains >= plan['admission']['minimumPreviouslyMissedQuestions'],
              plannerCalls=len(charges), plannerCny=round(sum(charges), 12), resultSha256=hashes,
              ledgerSha256=sha256((DIR / 'private/requests.jsonl').read_bytes()).hexdigest())
result = DIR / 'recall.json'
text = json.dumps(report, indent=2) + '\n'
if not result.exists():
    result.write_text(text)
assert result.read_text() == text
print({k: v for k, v in report.items() if not isinstance(v, dict)})
print({q: r['firstHit'] for q, r in questions.items()})
