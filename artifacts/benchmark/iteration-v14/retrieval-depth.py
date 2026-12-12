"""Post hoc rank sensitivity only. No documents or extra search results are sent to the agent."""
import json
from collections import defaultdict
from hashlib import sha1, sha256
from pathlib import Path
from pyserini.search.lucene import LuceneSearcher

HERE = Path(__file__).resolve().parent
OLD = HERE.parent / 'iteration-v13/balanced'
protocol = json.loads((OLD / 'protocol.json').read_bytes())
config = json.loads((OLD / 'plan.json').read_bytes())['config']['retrieval']
diag = json.loads((OLD / 'diagnostics.json').read_bytes())['questions']
index = HERE.parent / 'huggingface/hub/datasets--Tevatron--browsecomp-plus-indexes/snapshots' / protocol['indexRevision'] / 'bm25'
searcher = LuceneSearcher(str(index))
searcher.set_bm25(config['k1'], config['b'])
records = {}
for qid in protocol['cohorts']['development']:
    path = OLD / 'runs/traces' / (qid + '-C-1.jsonl')
    assert sha256(path.read_bytes()).hexdigest() == diag[qid]['candidate']['traceSha256']
    logs = list(map(json.loads, path.read_bytes().splitlines()))
    events = [e for e in logs if e['type'] == 'tool' and e['tool'] == 'search' and not e['error']]
    groups = {'existingQueries':[e['arguments']['query'] for e in events], 'fullQuestion':[logs[0]['question']]}
    for kind in ('leads', 'entities'):
        groups[kind] = json.loads((HERE / kind / 'private' / (qid + '.json')).read_bytes())['queries']
    records[qid] = {kind:[[hit.docid for hit in searcher.search(q, k=100)] for q in queries]
                    for kind, queries in groups.items()}
    assert all(seen[:5] == [hit['docid'] for hit in e['result']]
               for seen, e in zip(records[qid]['existingQueries'], events, strict=True))
data = (HERE.parent / 'upstream/topics-qrels/qrel_evidence.txt').read_bytes()
assert sha1(f'blob {len(data)}\0'.encode() + data).hexdigest() == protocol['sourceGitBlob']
labels = defaultdict(set)
for line in data.decode().splitlines():
    q, _, docid, relevance = line.split()
    if float(relevance) > 0:
        labels[q].add(docid)
summary = {}
for qid, groups in records.items():
    summary[qid] = {kind:min((i for batch in results for i, docid in enumerate(batch, 1) if docid in labels[qid]),default=None)
                    for kind, results in groups.items()}
    print(qid, *summary[qid].values())
out = HERE / 'retrieval-depth.json'
encoded = json.dumps(dict(diagnosticOnly=True, maxRank=100, bestEvidenceRank=summary), indent=2) + '\n'
if not out.exists():
    out.write_text(encoded)
assert out.read_text() == encoded
