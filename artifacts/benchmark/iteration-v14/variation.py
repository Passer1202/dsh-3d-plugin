"""Explore query removal and cross-query combinations in prior development traces only."""
from collections import defaultdict
from functools import lru_cache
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


def words(text):
    return [t for t in re.findall(r'[^\W_]+(?:\.\d+)?',text) if t.lower() not in stop and len(t)>1]


@lru_cache(maxsize=None)
def retrieve(q):
    return [h.docid for h in s.search(q, k=5)]


def variations(terms, main, other):
    for length in (1,2,3):
        for k in range(len(terms)-length+1):
            yield f'remove{length}', terms[:k] + terms[k+length:]
    for k in range(2):
        yield 'alternating', terms[k::2]
    if terms:
        low = [w for w in part if w[0].islower()]
        derived = [w for w in part if w.lower() not in main]
        literal = [w for w in part if w.lower() in main]
        caps = [w for w in part if w[0].isupper()]
        nums = [w for w in part if w[0].isdigit()]
        for line in (low, derived, literal, caps + nums, low+nums):
            yield 'type',line
        for suffix in ['wiki', 'Wikipedia', 'biography', 'history','list','statistics','profile','name']:
            yield 'genre', part+[suffix]
        for other_terms in other:
            if part == other_terms: continue
            for first, second in [(part[:2],other_terms[-3:]),(part[-3:],other_terms[-3:]),
                                  (low,other_terms[:2]), (derived,other_terms[:3])]:
                yield 'cross',first+second
        for size in [2,3,4]:
            if len(part)>=size:
                for k in range(len(part)-size+1):
                    yield 'sliding',part[k:k+size]


records = {}
groups = {}
for q in protocol['cohorts']['development']:
    path = folder/'runs/traces'/f'{q}-C-1.jsonl'
    assert sha256(path.read_bytes()).hexdigest() == diag['questions'][q]['candidate']['traceSha256']
    hist = list(map(json.loads, path.read_bytes().splitlines()))
    pos = next((i for i,e in enumerate(hist) if e['type']=='recovery_start'),len(hist))
    seq = [e for e in hist[pos:] if e['type']=='tool' and not e.get('source')]
    queries = [e['arguments']['query'] for e in seq if e['tool']=='search']
    if not queries:continue
    main = {w.lower() for w in words(hist[0]['question'])}
    tokens = [words(raw) for raw in queries]
    groups = defaultdict(dict)
    for index, terms in enumerate(tokens[:32]):
        for kind, terms2 in variations(terms, main, tokens[:min(index+1,12)]):
            key = ' '.join(dict.fromkeys(w.lower() for w in terms2))
            if len(key.split())<2:continue
            if key not in groups[kind]:
                groups[kind][key]=(index+1,retrieve(key))
    records[q] = groups
    print(q, retrieve.cache_info(), flush=True)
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
        matches = [(index, rank, query) for query,(index,batch) in batches.items() for rank,d in enumerate(batch,1)
                   if d in labels[q]]
        report[q][name] = dict(queries=len(batches),matches=len(matches),first=min((i for i,r,t in matches),default=None))
        if matches and not diag['questions'][q]['candidate']['evidenceRecall']:
            print(q,name,len(matches),sorted((i,r) for i,r,_ in matches)[:2])
path = HERE/'variation.json'
text = json.dumps(report, indent=2)+'\n'
if not path.exists(): path.write_text(text)
assert path.read_text()==text
