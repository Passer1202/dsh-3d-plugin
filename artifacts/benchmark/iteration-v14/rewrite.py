"""Can automated secondary searches expose extra evidence before changing the agent?"""
from functools import lru_cache
from hashlib import sha1
import json
from pathlib import Path
import re

from pyserini.search.lucene import LuceneSearcher

HERE = Path(__file__).resolve().parent
B = HERE.parent
P = json.loads((B / 'iteration-v13/balanced/protocol.json').read_bytes())
K = 5
PATTERN = re.compile(r"[^\W_]+(?:\.\d+)?", re.UNICODE)
STOP = set("a an the of or and with to had has in on at by been above between year years before after as is than who what where from were for this into there why some using same that he they she it only their its her his was out certain does do did whose based when are under which".split())


def variants(text, history):
    tokens = [t for t in PATTERN.findall(text) if t.lower() not in STOP and len(t) > 1]
    if len(tokens) < 5:
        return {}
    cap = [w for w in tokens if w[0].isupper()]
    numbers = [i for i, w in enumerate(tokens) if w[0].isdigit()]
    focused = [w for i, w in enumerate(tokens) if any(abs(i-n) <= 1 for n in numbers)]
    prev = list(dict.fromkeys(w for q in history[-3:] for w in PATTERN.findall(q)
                             if w.lower() not in STOP and w.lower() not in text.lower()))
    other = [w for w in prev if w[0].isupper()]
    terms = {'start':tokens[:4], 'end':tokens[-4:], 'middle':tokens[len(tokens)//2-2:len(tokens)//2+2],
             'numbers':focused, 'noNumbers':[w for w in tokens if w not in [tokens[i] for i in numbers]],
             'noCap':[w for w in tokens if w not in cap], 'names':cap,
             'otherArea':other[-3:] + [w for w in tokens if w not in cap][:4] if other else [],
             'mix':tokens[:3]+prev[-3:] if prev else [],
             'edges':tokens[:2] + tokens[-2:]}
    return {key: ' '.join(words).lower() for key, words in terms.items() if 2 <= len(words) and words != tokens}


s = LuceneSearcher(str(B / 'huggingface/hub/datasets--Tevatron--browsecomp-plus-indexes/snapshots' / P['indexRevision'] / 'bm25'))
s.set_bm25(0.9, 0.4)


@lru_cache(maxsize=None)
def search(q):
    return frozenset(hit.docid for hit in s.search(q, k=K))


def collect(qid, kind):
    if kind == 'flash':
        path = B / 'iteration-v13/balanced/runs/traces' / f'{qid}-C-1.jsonl'
    elif kind == 'luna':
        path = B / 'iteration-v10/development/traces' / f'{qid}-A-1.jsonl'
    else:
        return json.loads((HERE / kind / 'private' / f'{qid}.json').read_bytes())['queries']
    events = map(json.loads, path.read_bytes().splitlines())
    return [r['arguments']['query'] for r in events if r['type'] == 'tool' and not r.get('error')
            and r['tool'] == 'search' and not r.get('source')][:16]


groups = {}
primary = P['cohorts']['development']
supplement = json.loads((B / 'iteration-v10/protocol.json').read_bytes())['developmentSelection']['newQuestionIds']
for kind in ['flash', 'bridge', 'entities', 'luna']:
    rows = {}
    for qid in primary if kind != 'luna' else supplement:
        qs = collect(qid, kind)
        trials = {q.lower(): search(q) for q in qs}
        sets = {}
        for i,q in enumerate(qs):
            for key, query in variants(q, qs[:i]).items():
                if query not in trials:
                    sets.setdefault(key, {})[query] = search(query)
        rows[qid] = {'base': trials, **sets}
    groups[kind] = rows
    print('searched', kind, search.cache_info(), flush=True)

raw = (B / 'upstream/topics-qrels/qrel_evidence.txt').read_bytes()
assert sha1(f'blob {len(raw)}\0'.encode() + raw).hexdigest() == P['sourceGitBlob']
labels = {q:set() for q in primary + supplement}
for row in raw.decode().splitlines():
    qid,_,docid,rel = row.split()
    if qid in labels and float(rel)>0:
        labels[qid].add(docid)
summary = {}
for kind, rows in groups.items():
    result = {}
    for key in sorted(set().union(*(r.keys() for r in rows.values()))):
        hits = {}
        misses = []
        count = 0
        for qid, groups in rows.items():
            sources = set().union(*groups.get(key,{}).values()) & labels[qid]
            orig = set().union(*groups['base'].values()) & labels[qid]
            if sources:
                hits[qid] = len(sources)
            if sources and not orig:
                misses.append(qid)
            count += len(groups.get(key, {}))
        result[key] = dict(additionalQueries=count, hitQuestions=len(hits), recoveredFromZero=misses)
    print(kind, 'initial',result['base']['hitQuestions'],'improvements',
          {k:v['recoveredFromZero'] for k,v in result.items() if v['recoveredFromZero']})
    summary[kind] = result
output = HERE / 'rewrite.json'
encoded = json.dumps(summary, indent=2) + '\n'
if not output.exists():
    output.write_text(encoded)
assert output.read_text() == encoded
