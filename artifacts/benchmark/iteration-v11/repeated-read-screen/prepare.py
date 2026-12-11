"""Prepare paired single-document inputs from the completed v10 C traces offline."""

from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
BENCHMARK = HERE.parents[1]
ROOT = BENCHMARK.parents[1]
V10 = BENCHMARK / "iteration-v10"
DEVELOPMENT = V10 / "development"
SELECTOR = V10 / "long-document-pilot" / "pilot.py"
SELECTOR_SHA256 = "7c9126e57ccfdf95626742c475096dde0a5b799158592f0128c17e21837308bc"


def sha(data):
    return sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def native_response(docid, text):
    return json.dumps(
        {"docid": docid, "text": text, "truncated": True},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def event_pointer(line, event):
    return {"line": line, "callId": event["callId"], "timeMs": event["timeMs"]}


def repeated_read(trace, trial):
    """Native searches become visible at the next main-model decision boundary."""
    visible_queries = {}
    pending_queries = {}
    first_reads = {}
    decision_line = None
    with trace.open(encoding="utf-8") as source:
        start = json.loads(next(source))
        require(start["type"] == "start" and start["trial"] == trial, f"Wrong trial: {trace}")
        for line, raw_event in enumerate(source, start=2):
            event = json.loads(raw_event)
            if event["type"] in {"usage", "missing_usage"} and event.get("role") == "agent":
                visible_queries.update(pending_queries)
                pending_queries.clear()
                decision_line = line
            if event["type"] != "tool" or event.get("source") or event.get("error") is not False:
                continue
            result = event.get("result")
            if event["tool"] == "search" and isinstance(result, list):
                for hit in result:
                    pending_queries[hit["docid"]] = {
                        **event_pointer(line, event),
                        "query": event["arguments"]["query"],
                    }
            if event["tool"] != "get_document" or not isinstance(result, dict):
                continue
            if result.get("truncated") is not True or not isinstance(result.get("text"), str):
                continue
            docid = result["docid"]
            require(event["arguments"]["doc_id"] == docid, f"Mismatched document: {trace}:{line}")
            if docid not in first_reads:
                first_reads[docid] = (line, event)
                continue
            first_line, first = first_reads[docid]
            query = visible_queries.get(docid)
            require(decision_line and query and query["line"] < decision_line <= line,
                    f"No completed main-model search before {trace}:{line}")
            standard = "".join(block["text"] for block in event["content"] if block["type"] == "text")
            require(first["result"] == result and standard == native_response(docid, result["text"]),
                    f"Historical repeated response diverged: {trace}:{line}")
            return (
                {"queryId": trial["queryId"], "question": start["question"],
                 "rawDocumentId": docid, "standard": standard},
                {"queryId": trial["queryId"], "rawDocumentId": docid,
                 "trace": str(trace.relative_to(ROOT)), "traceSha256": sha(trace.read_bytes()),
                 "firstRead": event_pointer(first_line, first), "secondRead": event_pointer(line, event),
                 "secondReadDecisionLine": decision_line, "selectionQuery": query},
            )
    return None


def main():
    manifest_bytes = (DEVELOPMENT / "manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    schedule = manifest["schedule"]
    completed = json.loads((DEVELOPMENT / "complete.json").read_text(encoding="utf-8"))
    require(completed["recorded"] == len(schedule), "v10 development manifest is incomplete")
    trials = sorted((trial for trial in schedule if trial["condition"] == "C"),
                    key=lambda trial: int(trial["queryId"]))
    require(len(trials) == len({trial["queryId"] for trial in trials}) == 24,
            "Expected 24 distinct v10 development C questions")
    require(sha(SELECTOR.read_bytes()) == SELECTOR_SHA256, "Frozen pilot.py digest has changed")

    sys.dont_write_bytecode = True
    os.environ["HF_HOME"] = str(BENCHMARK / "huggingface")
    spec = spec_from_file_location("frozen_long_document_pilot", SELECTOR)
    pilot = module_from_spec(spec)
    spec.loader.exec_module(pilot)
    config = manifest["config"]
    retrieval = config["retrieval"]
    limit = retrieval["documentTokens"]
    revision = config["upstream"]["indexRevision"]
    index = BENCHMARK / "huggingface/hub/datasets--Tevatron--browsecomp-plus-indexes/snapshots" / revision / "bm25"
    upstream = pilot.checked_upstream(BENCHMARK / "upstream", config)
    searcher = pilot.load_bm25_searcher(upstream)(SimpleNamespace(index_path=str(index)))
    tokenizer = pilot.load_tokenizer(retrieval)

    def tokens(text):
        return len(tokenizer.encode(text, add_special_tokens=False, verbose=False))

    items = []
    provenance = []
    ineligible = []
    for trial in trials:
        trace = DEVELOPMENT / "traces" / f"{trial['id']}.jsonl"
        match = repeated_read(trace, trial)
        if match is None:
            ineligible.append(trial["queryId"])
            continue
        item, row = match
        docid = item["rawDocumentId"]
        raw = searcher.get_document(docid)["text"]
        encoded = tokenizer(raw, add_special_tokens=False, return_offsets_mapping=True, verbose=False)
        ids = encoded["input_ids"]
        offsets = encoded["offset_mapping"]
        prefix = tokenizer.decode(ids[:limit], skip_special_tokens=True)
        standard = item["standard"]
        require(len(ids) > limit and native_response(docid, prefix) == standard,
                f"Indexed prefix differs from historical response: {trial['id']}")
        prefix_spans = [(0, offsets[limit - 1][1])]
        fallback = None
        if len(ids) - limit <= pilot.WINDOW:
            body, spans = prefix, prefix_spans
            fallback = "frozen_v2_near_threshold"
        else:
            body, spans = pilot.select(raw, ids, offsets, item["question"],
                                       row["selectionQuery"]["query"], limit, tokenizer, "v2")
        candidate = native_response(docid, body)
        budget = tokens(standard)
        proposed_tokens = tokens(candidate)
        if proposed_tokens > budget:
            candidate, spans = standard, prefix_spans
            fallback = "complete_json_over_budget"
        item["candidate"] = candidate
        row.update(sourceTokens=len(ids), documentTokenLimit=limit, standardResponseTokens=budget,
                   proposedResponseTokens=proposed_tokens, candidateResponseTokens=tokens(candidate),
                   candidateSourceCharSpans=spans, fallback=fallback)
        items.append(item)
        provenance.append(row)

    input_bytes = (json.dumps({"items": items}, ensure_ascii=False, indent=2) + "\n").encode()
    receipt = {
        "v10ManifestSha256": sha(manifest_bytes),
        "selector": {"path": str(SELECTOR.relative_to(ROOT)), "sha256": SELECTOR_SHA256, "strategy": "v2"},
        "indexRevision": revision,
        "upstreamCommit": config["upstream"]["commit"],
        "tokenizer": retrieval["tokenizer"],
        "tokenizerRevision": retrieval["tokenizerRevision"],
        "inputSha256": sha(input_bytes),
        "screenedQuestions": len(trials),
        "ineligibleQueryIds": ineligible,
        "items": provenance,
    }
    (HERE / "input.json").write_bytes(input_bytes)
    (HERE / "provenance.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8")
    print(f"Prepared {len(items)} pairs across {len(trials)} questions.")
    for row in provenance:
        print(row["queryId"], row["rawDocumentId"], row["standardResponseTokens"],
              row["candidateResponseTokens"], row["fallback"] or "window")


if __name__ == "__main__":
    main()
