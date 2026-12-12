"""Offline ability of shorter queries to recover documents missed in later search trajectories."""
from collections import defaultdict
from hashlib import sha1,sha256
import json
from pathlib import Path
import re
from pyserini.search.lucene import LuceneSearcher

HERE = Path(__file__).resolve().parent
folder = HERE / 'split-focus'
protocol = json.loads((folder / 'protocol.json').read_bytes())
diag = json.loads((folder / 'diagnostics.json').read_bytes())
s = LuceneSearcher(str(HERE.parent / 'huggingface/hub/datasets--Tevatron--browsecomp-plus-indexes/snapshots'
                       / protocol['indexRevision'] / 'bm25'))
s.set_bm25(0.9, 0.4)
stop = set(('a an the of or and with to had has in on at by been above between year years before after as is than who '
            'what where from were for this into there why some using same that he they she it only their its her his was '
            'out certain does do did whose based when are under which').split())
records = {}
for q in protocol['cohorts']['development']:
    path = folder/'runs/traces'/f'{q}-C-1.jsonl'
    assert sha256(path.read_bytes()).hexdigest() == diag['questions'][q]['candidate']['traceSha256']
    history = list(map(json.loads, path.read_bytes().splitlines()))
    start = next((i for i,e in enumerate(history) if e['type']=='recovery_start'), len(history))
    queries = [e['arguments']['query'] for e in history[start:]
               if e['type']=='tool' and e['tool']=='search' and not e.get('source')]
    if not queries:
        continue
    groups = defaultdict(dict)
    for index, query in enumerate(queries):
        groups['original'].setdefault(query, index)
        terms = [t for t in re.findall(r'[^\W_]+(?:\.\d+)?',query.lower()) if t not in stop and len(t)>1]
        for n in (3,4,5,6):
            if n >= len(terms): continue
            for k in [0,len(terms)-n,(len(terms)-n)//2]:
                groups[n].setdefault(' '.join(terms[k:k+n]),index)
    records[q] = {n:[(i, [h.docid for h in s.search(item,k=100 if n=='original' else 5)])
                       for item,i in group.items()] for n,group in groups.items()}
raw = (HERE.parent/'upstream/topics-qrels/qrel_evidence.txt').read_bytes()
assert sha1(f'blob {len(raw)}\0'.encode()+raw).hexdigest()==protocol['sourceGitBlob']
labels = defaultdict(set)
for line in raw.decode().splitlines():
    q,_,doc,rel = line.split()
    if float(rel)>0:
        labels[q].add(doc)
report = {}
for q,groups in records.items():
    report[q] = {}
    for name,batches in groups.items():
        matches = [(index+1, rank) for index,batch in batches for rank,d in enumerate(batch,1) if d in labels[q]]
        report[q][name] = dict(queries=len(batches),earliest=min(matches,default=None),bestRank=min((r for i,r in matches),default=None))
    print(q, {n: (v['earliest'], v['bestRank']) for n,v in report[q].items()})
path = HERE/'tail-screen.json'
text = json.dumps(report, indent=2)+'\n'
if not path.exists(): path.write_text(text)
assert path.read_text()==text
