"""Serve the pinned official BM25 searcher over loopback for DSH native tools."""

import argparse
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
import json
import math
from pathlib import Path
import re
from types import ModuleType, SimpleNamespace
import sys

from prepare import HERE, checked_upstream


FOCUSED_DOCUMENT_TOKENS = 8192
OPENING_TOKENS = 1024
PASSAGE_TOKENS = 512
PASSAGE_STRIDE = 384
PASSAGE_GAP = "\n\n[… ]\n\n"
WORD = re.compile(r"[a-z0-9]+")
STOP_WORDS = frozenset(
    "a an and are as at be been between by can certain did do does for from had has have how i in into is it "
    "its of on or please same than that the their them there they this to was were what when where which who "
    "will with would year years".split()
)


class RetrievalServer(ThreadingHTTPServer):
    request_queue_size = 64


def focus_words(text):
    return [word for word in WORD.findall(text.casefold()) if word not in STOP_WORDS and len(word) > 1]


def focus_document(source, standard, question, query, tokenizer):
    if not standard["truncated"]:
        return standard
    encoded = tokenizer(source, add_special_tokens=False, return_offsets_mapping=True, verbose=False)
    offsets = encoded["offset_mapping"]
    if len(offsets) <= FOCUSED_DOCUMENT_TOKENS + PASSAGE_TOKENS:
        return standard

    final_question = focus_words(re.split(r"[?.!]\s+", question.strip())[-1])
    question_terms = set(focus_words(question))
    final_terms = set(final_question)
    query_terms = set(focus_words(query))
    final_pairs = set(zip(final_question, final_question[1:]))

    passages = []
    frequencies = Counter()
    for start in range(OPENING_TOKENS, len(offsets), PASSAGE_STRIDE):
        end = min(start + PASSAGE_TOKENS, len(offsets))
        lo, hi = offsets[start][0], offsets[end - 1][1]
        tokens = focus_words(source[lo:hi])
        terms = set(tokens)
        frequencies.update(terms)
        passages.append((lo, hi, terms, set(zip(tokens, tokens[1:]))))
    weights = {
        term: ((3 if term in final_terms else 1) + (term in query_terms))
        * math.log1p(len(passages) / (1 + frequencies[term]))
        for term in question_terms | query_terms
    }

    def priority(passage):
        _, _, terms, pairs = passage
        score = math.fsum(weights[term] for term in sorted(terms & weights.keys()))
        return -(score + 3 * len(pairs & final_pairs))

    def count(text):
        return len(tokenizer.encode(text, add_special_tokens=False, verbose=False))

    spans = [(0, offsets[OPENING_TOKENS - 1][1])]
    body = source[:spans[0][1]]
    # Stable sorting breaks score ties by source position.
    for lo, hi, _, _ in sorted(passages, key=priority):
        if any(lo < end and hi > start for start, end in spans):
            continue
        proposed = [(lo, hi), *spans] if len(spans) == 1 else [*spans, (lo, hi)]
        excerpt = PASSAGE_GAP.join(source[start:end] for start, end in proposed)
        if count(excerpt) <= FOCUSED_DOCUMENT_TOKENS:
            spans = proposed
            body = excerpt

    candidate = {**standard, "text": body}

    def response_tokens(result):
        # The Native tool renders JSON.stringify, with compact separators and literal Unicode.
        return count(json.dumps(result, ensure_ascii=False, separators=(",", ":")))

    return candidate if response_tokens(candidate) <= response_tokens(standard) else standard


def load_bm25_searcher(upstream):
    # The upstream package initializer loads every backend, including the dense
    # search stack. Load the unchanged BM25 module and its relative base class.
    name = "_browsecomp_plus_bm25"
    package = ModuleType(name)
    package.__path__ = [str(upstream / "searcher" / "searchers")]
    sys.modules[name] = package
    return import_module(f"{name}.bm25_searcher").BM25Searcher


def load_tokenizer(config):
    from huggingface_hub import snapshot_download
    from transformers import AutoTokenizer

    snapshot = snapshot_download(
        config["tokenizer"], revision=config["tokenizerRevision"], local_files_only=True
    )
    return AutoTokenizer.from_pretrained(snapshot, local_files_only=True)


def make_handler(searcher, tokenizer, config, provenance):
    def clip(text, maximum):
        token_ids = tokenizer.encode(text, add_special_tokens=False)
        clipped = len(token_ids) > maximum
        return (
            tokenizer.decode(token_ids[:maximum], skip_special_tokens=True)
            if clipped
            else text
        ), clipped

    class Handler(BaseHTTPRequestHandler):
        def write_json(self, value, status=200):
            data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/health":
                self.write_json({"status": "ready", **provenance, "retrieval": config})
                return
            self.write_json({"error": "Unknown route"}, 404)

        def do_POST(self):
            if self.path not in {"/search", "/get_document", "/get_document/focused"}:
                self.write_json({"error": "Unknown route"}, 404)
                return
            field = "query" if self.path == "/search" else "docid"
            focused = self.path == "/get_document/focused"
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384:
                    raise ValueError("Invalid request size")
                payload = json.loads(self.rfile.read(size))
                fields = {"docid", "question", "query"} if focused else {field}
                if not isinstance(payload, dict) or set(payload) != fields:
                    raise ValueError("Unexpected fields")
                value = payload[field]
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("Invalid request argument")
                if focused and (not isinstance(payload["question"], str) or not payload["question"].strip()
                                or not isinstance(payload["query"], str)):
                    raise ValueError("Invalid focus context")
            except (TypeError, ValueError):
                self.write_json({"error": "Invalid tool request"}, 400)
                return
            if field == "query":
                result = []
                for hit in searcher.search(value, config["k"]):
                    snippet, truncated = clip(hit["text"], config["snippetTokens"])
                    result.append({
                        "docid": hit["docid"],
                        "score": hit["score"],
                        "snippet": snippet,
                        "truncated": truncated,
                    })
            else:
                result = searcher.get_document(value)
                if result is not None:
                    source = result["text"]
                    text, truncated = clip(source, config["documentTokens"])
                    result = {"docid": result["docid"], "text": text, "truncated": truncated}
                    if focused and config["documentTokens"] == FOCUSED_DOCUMENT_TOKENS:
                        try:
                            result = focus_document(source, result, payload["question"], payload["query"], tokenizer)
                        except Exception as error:
                            self.log_error("Document focus failed (%s)", type(error).__name__)
            self.write_json(result)

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    config = json.loads((HERE / "config.json").read_text())
    upstream = checked_upstream(args.upstream, config)
    index = args.index.resolve()
    if not index.is_dir() or index.name != "bm25" or index.parent.name != config["upstream"]["indexRevision"]:
        parser.error("Use the bm25 subdirectory of the pinned Hugging Face cache snapshot.")
    retrieval = config["retrieval"]
    BM25Searcher = load_bm25_searcher(upstream)
    searcher = BM25Searcher(SimpleNamespace(index_path=str(index)))
    searcher.searcher.set_bm25(retrieval["k1"], retrieval["b"])
    tokenizer = load_tokenizer(retrieval)
    provenance = {"upstreamCommit": config["upstream"]["commit"], "indexRevision": index.parent.name}
    with RetrievalServer(
        ("127.0.0.1", args.port), make_handler(searcher, tokenizer, retrieval, provenance)
    ) as server:
        print(f"Listening at http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
