"""Serve the pinned official BM25 searcher over loopback for DSH native tools."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace
import sys

from prepare import HERE, checked_upstream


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
            if self.path not in {"/search", "/get_document"}:
                self.write_json({"error": "Unknown route"}, 404)
                return
            field = "query" if self.path == "/search" else "docid"
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384:
                    raise ValueError("Invalid request size")
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict) or set(payload) != {field}:
                    raise ValueError("Unexpected fields")
                value = payload[field]
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("Invalid request argument")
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
                    text, truncated = clip(result["text"], config["documentTokens"])
                    result = {"docid": result["docid"], "text": text, "truncated": truncated}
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
    with ThreadingHTTPServer(
        ("127.0.0.1", args.port), make_handler(searcher, tokenizer, retrieval, provenance)
    ) as server:
        print(f"Listening at http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
