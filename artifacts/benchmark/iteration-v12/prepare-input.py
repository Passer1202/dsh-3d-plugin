"""Freeze and verify the question-only BrowseComp-Plus v12 development input."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
from tempfile import TemporaryFile


HERE = Path(__file__).resolve().parent
BENCHMARK = HERE.parent
EVALUATION = HERE.parents[2] / "evaluation"
sys.path.insert(0, str(EVALUATION))
from confirmation import load_protocol, previous_ids, rank_ids, write_json
from prepare import checked_upstream, evidence_path, verify_split, write_jsonl


HOST = "https://huggingface.co/datasets/Tevatron/browsecomp-plus"
SEED = "dsh-iteration-v12-development-v1"
COLUMNS = ["query_id", "query"]
NEW_COUNT = 12
REUSED_COUNT = 24
PROTOCOL = HERE / "protocol.json"
QUESTIONS = HERE / "development-questions.jsonl"
RECEIPT = HERE / "question-provenance.json"
V10_PROTOCOL = BENCHMARK / "iteration-v10/protocol.json"
V10_QUESTIONS = BENCHMARK / "iteration-v10/development-questions.jsonl"


def read_json(path):
    return json.loads(path.read_bytes())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def question_map(rows):
    questions = {}
    for row in rows:
        if (row.keys() != set(COLUMNS) or not isinstance(row["query_id"], str)
                or not re.fullmatch(r"[0-9]+", row["query_id"]) or not isinstance(row["query"], str)
                or not row["query"].strip() or row["query_id"] in questions):
            raise ValueError("Invalid or duplicate question-only row.")
        questions[row["query_id"]] = row
    return questions


def read_questions(path):
    return question_map(map(json.loads, path.read_bytes().splitlines()))


def read_slice(session, url, pin, lfs, size, start, stop):
    from requests import RequestException

    if not 0 <= start < stop <= size or stop - start > 4 * 1024 * 1024:
        raise ValueError("Unexpected Parquet byte span.")
    span = f"{start}-{stop - 1}"
    for attempt in range(3):
        try:
            with session.get(url, params={"download": "true", "dsh_range": span},
                             headers={"Range": f"bytes={span}"}, timeout=(10, 18), stream=True) as response:
                response.raise_for_status()
                origin = response.history[0].headers if response.history else response.headers
                if origin.get("x-repo-commit") != pin or origin.get("x-linked-etag", "").strip('"') != lfs:
                    raise ValueError("Parquet source revision or LFS fingerprint changed.")
                if response.status_code != 206 or response.headers.get("content-range") != f"bytes {span}/{size}":
                    raise ValueError("Parquet source did not return just the requested byte span.")
                data = response.content
                if len(data) != stop - start:
                    raise ValueError("Parquet data span is incomplete.")
                return data
        except RequestException:
            if attempt == 2:
                raise RuntimeError("Public Parquet range request failed three times.") from None


def load_shard(name, git, pin, selected, decrypt, *, columns=COLUMNS):
    import pyarrow.parquet as parquet
    import requests

    pointer = subprocess.check_output(git + ["show", f"{pin}:data/{name}"], text=True)
    lfs, size = re.fullmatch(
        r"version https://git-lfs.github.com/spec/v1\noid sha256:([a-f0-9]{64})\nsize (\d+)\n", pointer
    ).groups()
    size = int(size)
    url = f"{HOST}/resolve/{pin}/data/{name}"
    spans = []
    with requests.Session() as session, TemporaryFile() as sparse:
        def fetch(start, stop, column):
            data = read_slice(session, url, pin, lfs, size, start, stop)
            sparse.seek(start)
            sparse.write(data)
            spans.append({"field": column, "start": start, "endExclusive": stop})
            return data

        tail = fetch(size - 8, size, "footer-length")
        if tail[4:] != b"PAR1":
            raise ValueError("Unexpected Parquet footer marker.")
        footer_start = size - 8 - int.from_bytes(tail[:4], "little")
        footer = fetch(footer_start, size - 8, "footer")
        # Parquet's initial footer probe normally fetches the last 64 KiB, which can
        # include data from other columns. Parse only the footer in an in-memory file.
        metadata = parquet.read_metadata(BytesIO(b"PAR1" + footer + tail))
        for group_index in range(metadata.num_row_groups):
            group = metadata.row_group(group_index)
            for index in range(group.num_columns):
                column = group.column(index)
                if column.path_in_schema not in columns:
                    continue
                start = column.dictionary_page_offset if column.has_dictionary_page else column.data_page_offset
                stop = start + column.total_compressed_size
                if not 4 <= start < stop <= footer_start:
                    raise ValueError("Invalid projected column span in Parquet footer.")
                fetch(start, stop, column.path_in_schema)
        reader = parquet.ParquetFile(sparse, metadata=metadata, pre_buffer=False)
        rows = reader.read(columns=columns, use_threads=False).to_pylist()
    questions = [decrypt["transform_decrypt"](row, decrypt["DEFAULT_CANARY"], {"query_id"})
                 for row in rows if row["query_id"] in selected]
    receipt = {"path": f"data/{name}", "lfsSha256": lfs, "bytes": size, "ranges": spans,
               "selectedQuestionIds": [row["query_id"] for row in questions]}
    print(f"Verified Parquet ranges for {name}.", flush=True)
    return questions, receipt


def load_new(upstream, pin, ids):
    git = ["git", "-C", str(BENCHMARK / "provenance/dataset-git")]
    names = subprocess.check_output(git + ["ls-tree", "--name-only", f"{pin}:data"], text=True).splitlines()
    if names != [f"test-{i:05d}-of-00006.parquet" for i in range(6)]:
        raise ValueError("Unexpected set of pinned dataset shards.")
    decrypt = runpy.run_path(str(upstream / "scripts_build_index/decrypt_dataset.py"))
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda name: load_shard(name, git, pin, set(ids), decrypt), names))
    return question_map(row for rows, _ in results for row in rows), [receipt for _, receipt in results]


def verify_input(official, reused, reused_rows, v10):
    protocol = load_protocol(PROTOCOL, "development")
    receipt = read_json(RECEIPT)
    rows = read_questions(QUESTIONS)
    selection = protocol["developmentSelection"]
    historical = set(receipt["historicalAndReservedQuestionIds"])
    reserved = read_json(BENCHMARK / "iteration-v9/protocol.json")["cohorts"]["confirmation"]
    fresh = rank_ids(official - historical, SEED)[:NEW_COUNT]
    if (protocol["seed"] != SEED or len(historical) != receipt["excludedCount"]
            or len(official) != receipt["officialPoolSize"] or len(reserved) != 80
            or not set(reserved + reused + v10["excludedQuestionIds"]) <= historical <= official
            or set(protocol["excludedQuestionIds"]) != historical - set(reused)
            or selection["newQuestionIds"] != fresh or selection["reusedQuestionIds"] != reused
            or list(rows) != fresh + reused or protocol["cohorts"]["development"] != list(rows)
            or any(rows[qid] != reused_rows[qid] for qid in reused)
            or selection["questionSha256"] != digest(QUESTIONS)
            or receipt["protocolSha256"] != digest(PROTOCOL)
            or sorted(qid for shard in receipt["shards"] for qid in shard["selectedQuestionIds"]) != sorted(fresh)
            or any(span["field"] not in COLUMNS + ["footer", "footer-length"]
                   for shard in receipt["shards"] for span in shard["ranges"])):
        raise ValueError("Development input differs from the frozen selection or question receipt.")
    print(f"Verified {len(fresh)} new and {len(reused)} reused question-only rows.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="Verify the frozen input offline.")
    args = parser.parse_args()
    config = read_json(EVALUATION / "config.json")
    split = read_json(EVALUATION / "split.json")
    upstream = checked_upstream(BENCHMARK / "upstream", config)
    verify_split(upstream, split)
    official = {line.split()[0] for line in evidence_path(upstream, split).read_text().splitlines() if line.strip()}
    v10 = load_protocol(V10_PROTOCOL, "development")
    reused = v10["cohorts"]["development"]
    reused_rows = read_questions(V10_QUESTIONS)
    if (len(official) != 830 or len(reused) != REUSED_COUNT or reused_rows.keys() != set(reused)
            or digest(V10_QUESTIONS) != v10["developmentSelection"]["questionSha256"]):
        raise ValueError("Original v10 development input or official question pool changed.")
    if args.verify:
        verify_input(official, reused, reused_rows, v10)
        return
    if any(path.exists() for path in (PROTOCOL, QUESTIONS, RECEIPT)):
        raise FileExistsError("Use --verify for an already frozen v12 input.")
    historical = previous_ids(BENCHMARK, split) & official
    reserved = read_json(BENCHMARK / "iteration-v9/protocol.json")["cohorts"]["confirmation"]
    if len(reserved) != 80 or not set(reserved + reused + v10["excludedQuestionIds"]) <= historical:
        raise ValueError("Historical exclusions must cover the prior development set and 80 reserved questions.")
    new_ids = rank_ids(official - historical, SEED)[:NEW_COUNT]
    pin = v10["datasetRevision"]
    if config["upstream"]["datasetRevision"] != pin:
        raise ValueError("Dataset revision differs from v10.")
    new_rows, shards = load_new(upstream, pin, new_ids)
    if new_rows.keys() != set(new_ids):
        raise ValueError("Pinned dataset is missing a newly sampled question.")
    write_jsonl(QUESTIONS, [new_rows[qid] for qid in new_ids] + [reused_rows[qid] for qid in reused])
    protocol = {
        **v10,
        "seed": SEED,
        "selection": "Exclude previous or reserved IDs from the 830 pinned evidence-qrels IDs. Take the first 12 in ascending SHA-256 of UTF-8 seed:question ID, breaking ties by question ID. Then append the 24 retained v10 development IDs in their original order.",
        "excludedQuestionIds": sorted(historical - set(reused)),
        "cohorts": {"development": new_ids + reused},
        "developmentSelection": {
            "newQuestionIds": new_ids, "reusedQuestionIds": reused, "officialPoolSize": len(official),
            "newSelectionExcludedCount": len(historical), "newSelectionEligibleCount": len(official - historical),
            "sourceV10ProtocolSha256": digest(V10_PROTOCOL), "sourceV10QuestionsSha256": digest(V10_QUESTIONS),
            "datasetParquetColumns": COLUMNS, "questionSha256": digest(QUESTIONS),
        },
        "developmentGate": {
            "comparison": "question-focused long-document C versus same-batch current C",
            "minimumAdditionalCorrectAnswers": 1, "maximumIncreaseInMeanCostUsdPerQuestion": 0,
            "requiredPairedQuestions": len(new_ids + reused),
        },
        "decision": "Fixed development-only comparison. Use the same 36 questions for official A, current C and question-focused long-document C. Report all 36 questions, the 12 new questions and the 24 retained questions. Apply the development gate to the two C arms over all 36; official A provides a descriptive benchmark.",
    }
    write_json(PROTOCOL, protocol)
    write_json(RECEIPT, {
        "dataset": HOST, "datasetRevision": pin, "questionColumns": COLUMNS, "shards": shards,
        "officialPoolSize": len(official), "excludedCount": len(historical),
        "historicalAndReservedQuestionIds": sorted(historical), "protocolSha256": digest(PROTOCOL),
    })
    verify_input(official, reused, reused_rows, v10)


if __name__ == "__main__":
    main()
