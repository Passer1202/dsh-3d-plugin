"""Build the question-only online input from the pinned, obfuscated dataset."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess

HERE = Path(__file__).resolve().parent


def checked_upstream(path, config):
    upstream = path.resolve()
    actual = subprocess.check_output(
        ["git", "-C", str(upstream), "rev-parse", "HEAD"], text=True
    ).strip()
    changes = subprocess.check_output(
        ["git", "-C", str(upstream), "status", "--porcelain", "--untracked-files=no"],
        text=True,
    )
    if actual != config["upstream"]["commit"] or changes:
        raise ValueError("Use the pinned, clean BrowseComp-Plus checkout.")
    return upstream


def evidence_path(upstream, split):
    return upstream / split["source"]


def verify_split(upstream, split):
    qrel = evidence_path(upstream, split).read_bytes()
    git_blob = hashlib.sha1(f"blob {len(qrel)}\0".encode() + qrel).hexdigest()
    if git_blob != split["source_git_blob"]:
        raise ValueError("Evidence qrels do not match the pinned source blob.")
    ids = {line.split()[0] for line in qrel.decode().splitlines() if line.strip()}
    rank = lambda question_id: (
        hashlib.sha256(f'{split["seed"]}:{question_id}'.encode()).digest(),
        question_id,
    )
    ranked = sorted(ids, key=rank)
    if (len(ranked), ranked[:6], ranked[6:30], ranked[30:130]) != (
        split["pool_size"], split["dev"], split["formal"], split["replay_pool"]
    ):
        raise ValueError("Frozen split cannot be reproduced from official query IDs.")


def load_selected_queries(upstream, config, ids, *, include_answer=False):
    from datasets import load_dataset

    decrypt = runpy.run_path(str(upstream / "scripts_build_index/decrypt_dataset.py"))
    columns = ["query_id", "query"]
    if include_answer:
        columns.append("answer")
    source = load_dataset(
        "Tevatron/browsecomp-plus",
        revision=config["upstream"]["datasetRevision"],
        split="test",
        streaming=True,
        columns=columns,
        token=os.getenv("HF_TOKEN"),
    )
    remaining = set(ids)
    for encrypted in source:
        question_id = encrypted["query_id"]
        if question_id not in remaining:
            continue
        clear = decrypt["transform_decrypt"](
            encrypted, decrypt["DEFAULT_CANARY"], {"query_id"}
        )
        remaining.remove(question_id)
        yield clear
        if not remaining:
            break
    if remaining:
        raise ValueError(f"Dataset missing selected query IDs: {sorted(remaining)}")


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as output:
        for row in rows:
            output.write(json.dumps(row, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--verify-split-only", action="store_true")
    parser.add_argument("--replay-pool", action="store_true", help="Prepare question-only inputs for replay source runs.")
    args = parser.parse_args()
    config = json.loads((HERE / "config.json").read_text())
    split = json.loads((HERE / "split.json").read_text())
    upstream = checked_upstream(args.upstream, config)
    verify_split(upstream, split)
    if args.verify_split_only:
        print(f"Verified {split['pool_size']} official IDs and frozen split.")
        return
    if args.output is None:
        parser.error("--output is required unless --verify-split-only is set")
    ids = split["replay_pool"] if args.replay_pool else split["dev"] + split["formal"]
    questions = list(load_selected_queries(upstream, config, ids))
    if any(not re.fullmatch(r"[0-9]+", question["query_id"]) for question in questions):
        raise ValueError("Unexpected nonnumeric official query ID.")
    write_jsonl(args.output, questions)
    print(f"Prepared {len(questions)} questions.")


if __name__ == "__main__":
    main()
