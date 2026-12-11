"""Read the historical v9 development traces and the local pinned index only."""
import argparse
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
BENCH = HERE.parents[1]
ROOT = BENCH.parents[1]
DEVELOPMENT = BENCH / "iteration-v9" / "development"
os.environ.setdefault("HF_HOME", str(BENCH / "huggingface"))
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
sys.path.insert(0, str(ROOT / "evaluation"))
from prepare import checked_upstream
from retriever import load_bm25_searcher, load_tokenizer
from types import SimpleNamespace

WORD = re.compile(r"[a-z0-9]+")
STOP = set("a an and are as at be been between by can certain did do does for from had has have how i in into is it its of on or please same than that the their them there they this to was were what when where which who will with would year years".split())
PREFIX = 2048
WINDOW = 512
STRIDE = 384


def words(text):
    return [word for word in WORD.findall(text.casefold()) if word not in STOP and len(word) > 1]


def focus(question):
    sentences = re.split(r"[?.!]\s+", question.strip())
    return sentences[-1] or sentences[-2]


def select(text, ids, offsets, question, query, limit, tokenizer, strategy):
    if len(ids) <= limit:
        return text, [(0, len(text))]
    prefix_length = PREFIX if strategy == "v1" else 1024
    candidates = []
    focus_words = words(focus(question))
    query_words = words(query)
    question_words = words(question)
    bigrams = set(zip(focus_words, focus_words[1:]))

    def char_span(start, end):
        return offsets[start][0], offsets[end - 1][1]

    for start in range(prefix_length, len(ids), STRIDE):
        end = min(start + WINDOW, len(ids))
        lo, hi = char_span(start, end)
        tokens = words(text[lo:hi])
        candidates.append((start, end, set(tokens), set(zip(tokens, tokens[1:]))))
    df = Counter(word for _, _, terms, _ in candidates for word in terms)
    weighted = {}
    for term in set(question_words + query_words):
        weight = 3 if term in focus_words else 1
        weight += term in query_words
        weighted[term] = weight * math.log1p(len(candidates) / (1 + df[term]))

    def order(candidate):
        start, _, terms, pairs = candidate
        score = math.fsum(weighted[term] for term in sorted(terms & weighted.keys()))
        score += 3 * len(pairs & bigrams)
        return -score, start

    spans = [(0, offsets[prefix_length - 1][1])]
    body = text[:spans[0][1]]
    for start, end, *_ in sorted(candidates, key=order):
        lo, hi = char_span(start, end)
        if any(lo < last and hi > first for first, last in spans):
            continue
        if strategy == "v1":
            proposed = sorted([*spans, (lo, hi)])
        else:
            # Put the highest scoring complete window before the retained opening.
            proposed = [(lo, hi), *spans] if len(spans) == 1 else [*spans, (lo, hi)]
        new_body = "\n\n[… ]\n\n".join(text[first:last] for first, last in proposed)
        if len(tokenizer.encode(new_body, add_special_tokens=False)) <= limit:
            spans = proposed
            body = new_body
    return body, spans


def historical_reads(path):
    events = [json.loads(line) for line in path.read_text().splitlines()]
    question = events[0]["question"]
    current_queries = {}
    pending_queries = {}
    seen = set()
    for event in events:
        if event["type"] == "usage" and event.get("role") == "agent":
            current_queries.update(pending_queries)
            pending_queries.clear()
        if event["type"] != "tool":
            continue
        if event["tool"] == "search" and isinstance(event.get("result"), list):
            for hit in event["result"]:
                if "docid" in hit:
                    pending_queries[hit["docid"]] = event.get("arguments", {}).get("query", "")
        if event["tool"] == "get_document" and isinstance(event.get("result"), dict):
            result = event["result"]
            docid = result["docid"]
            if docid in seen:
                continue
            seen.add(docid)
            yield question, current_queries.get(docid) or "", event["callId"], result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--strategy", choices=("v1", "v2"), default="v1")
    strategy = parser.parse_args().strategy
    config = json.loads((ROOT / "evaluation/config.json").read_text())
    retrieval = config["retrieval"]
    limit = retrieval["documentTokens"]
    upstream = checked_upstream(BENCH / "upstream", config)
    index = BENCH / "huggingface/hub/datasets--Tevatron--browsecomp-plus-indexes/snapshots" / config["upstream"]["indexRevision"] / "bm25"
    searcher = load_bm25_searcher(upstream)(SimpleNamespace(index_path=str(index)))
    tokenizer = load_tokenizer(retrieval)
    raw_cache = {}

    def response_tokens(docid, body):
        payload = json.dumps({"docid": docid, "text": body, "truncated": True}, ensure_ascii=False, separators=(",", ":"))
        return len(tokenizer.encode(payload, add_special_tokens=False))

    for path in sorted((DEVELOPMENT / "traces").glob("*.jsonl")):
        for question, query, call_id, result in historical_reads(path):
            docid = result["docid"]
            if docid not in raw_cache:
                raw = searcher.get_document(docid)["text"]
                encoded = tokenizer(raw, add_special_tokens=False, return_offsets_mapping=True, verbose=False)
                raw_cache[docid] = raw, encoded["input_ids"], encoded["offset_mapping"]
            raw, ids, offsets = raw_cache[docid]
            truncated = len(ids) > limit
            prefix = tokenizer.decode(ids[:limit], skip_special_tokens=True) if truncated else raw
            assert prefix == result["text"] and truncated == result["truncated"], (path, docid)
            # Count the actual JSON wrapper and gap markers against the old response's footprint.
            if strategy == "v2" and truncated and len(ids) - limit <= WINDOW:
                passage, spans = prefix, [(0, offsets[limit - 1][1])]
            else:
                passage_limit = limit
                while True:
                    passage, spans = select(raw, ids, offsets, question, query, passage_limit, tokenizer, strategy)
                    excess = response_tokens(docid, passage) - response_tokens(docid, prefix)
                    if excess <= 0:
                        break
                    passage_limit -= excess
            row = {"trial": path.stem, "traceSha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                   "callId": call_id, "docid": docid, "question": question, "query": query,
                   "truncated": truncated, "sourceTokens": len(ids), "prefixTokens": len(tokenizer.encode(prefix, add_special_tokens=False)),
                   "windowTokens": len(tokenizer.encode(passage, add_special_tokens=False)),
                   "prefixResponseTokens": response_tokens(docid, prefix), "windowResponseTokens": response_tokens(docid, passage),
                   "spans": spans, "prefix": prefix, "window": passage}
            print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
