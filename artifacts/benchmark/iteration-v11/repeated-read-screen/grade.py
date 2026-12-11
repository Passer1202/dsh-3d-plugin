"""Offline blind review of the matched single-document answers, after sampling."""

import argparse
import hashlib
import json
import secrets
from pathlib import Path


HERE = Path(__file__).resolve().parent
HISTORY = HERE.parent.parent / "iteration-v10"
PACKET = HERE / "blind.jsonl"
MAPPING = HERE / "private-map.json"


def read(path):
    return json.loads(path.read_text())


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def write_new(path, text):
    if path.exists():
        if path.read_text() != text:
            raise ValueError(f"Existing data differ: {path.name}")
        return
    with path.open("x") as stream:
        stream.write(text)


def load_pairs():
    source = (HERE / "input.json").read_bytes()
    input_hash = hashlib.sha256(source).hexdigest()
    items = json.loads(source)["items"]
    labels = {}
    for r in rows(HISTORY / "blind/shard-01.jsonl"):
        label = r["reference_answer"]
        if labels.setdefault(r["question"], label) != label:
            raise ValueError("Inconsistent archived reference for a question")
    expected = {}
    for item in items:
        for arm in ("standard", "candidate"):
            qid = item["queryId"]
            trial = f"{qid}-{arm}"
            r = read(HERE / "responses" / (trial + ".json"))
            if (r["queryId"], r["arm"], r["rawDocumentId"]) != (qid, arm, item["rawDocumentId"]):
                raise ValueError(f"Response does not match scheduled document: {trial}")
            if (r["inputSha256"] != input_hash
                    or r["questionSha256"] != hashlib.sha256(item["question"].encode()).hexdigest()
                    or r["excerptSha256"] != hashlib.sha256(item[arm].encode()).hexdigest()):
                raise ValueError(f"Response receipt does not match the original request material: {trial}")
            answer = r["answer"] or r.get("refusal")
            if not isinstance(answer, str) or not answer.strip():
                raise ValueError(f"No answer to review: {trial}")
            expected[trial] = dict(question=item["question"], reference_answer=labels[item["question"]],
                                   model_answer=answer)
    if len(expected) != 2 * len(items):
        raise ValueError("Duplicate question or arm")
    return expected, items


def validated_packet(expected):
    mapping = read(MAPPING)
    packet = rows(PACKET)
    if (len(mapping) != len(expected) or set(mapping.values()) != set(expected)
            or len(packet) != len(mapping) or {r["id"] for r in packet} != set(mapping)):
        raise ValueError("Incomplete anonymous packet")
    for row in packet:
        if row != {"id": row["id"], **expected[mapping[row["id"]]]}:
            raise ValueError("Blind packet does not match completed samples")
    return mapping


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "reveal"])
    args = parser.parse_args()
    expected, items = load_pairs()
    if args.action == "prepare" and not PACKET.exists():
        pending = list(expected)
        secrets.SystemRandom().shuffle(pending)
        ids = {secrets.token_hex(16): trial for trial in pending}
        write_new(MAPPING, json.dumps(ids, indent=2) + "\n")
        write_new(PACKET, "".join(json.dumps({"id": key, **expected[tid]}) + "\n" for key, tid in ids.items()))
    mapping = validated_packet(expected)
    if args.action == "prepare":
        print(f"Prepared {len(mapping)} anonymous single-document responses.")
        return
    votes = []
    for name in ("review-1.jsonl", "review-2.jsonl"):
        records = rows(HERE / name)
        verdicts = {r["id"]: r["correct"] for r in records}
        if len(records) != len(mapping) or verdicts.keys() != mapping.keys() or any(type(v) is not bool for v in verdicts.values()):
            raise ValueError(f"Incomplete review: {name}")
        votes.append(verdicts)
    disputes = {key for key in mapping if votes[0][key] != votes[1][key]}
    decision = {}
    if disputes:
        tie_file = HERE / "adjudicated.jsonl"
        if not tie_file.exists():
            raise ValueError("Blind adjudication required for " + ", ".join(sorted(disputes)))
        adjudicated = rows(tie_file)
        decision = {r["id"]: r["correct"] for r in adjudicated}
        if len(adjudicated) != len(disputes) or decision.keys() != disputes or any(type(v) is not bool for v in decision.values()):
            raise ValueError("Invalid adjudication")
    correct = {trial: decision.get(opaque, votes[0][opaque]) for opaque, trial in mapping.items()}
    summary = []
    for item in items:
        qid = item["queryId"]
        arms = {}
        for arm in ("standard", "candidate"):
            tid = f"{qid}-{arm}"
            answer = read(HERE / "responses" / (tid + ".json"))
            arms[arm] = dict(correct=correct[tid], estimatedUsd=answer["estimatedUsd"],
                             inputTokens=answer["usage"]["prompt_tokens"], outputTokens=answer["usage"]["completion_tokens"])
        summary.append(dict(queryId=qid, documentId=item["rawDocumentId"],
                            identicalInput=item["standard"] == item["candidate"], **arms))
    names = ["input.json", "blind.jsonl", "review-1.jsonl", "review-2.jsonl"]
    result = dict(questions=summary, answersJudged=len(correct), disagreements=len(disputes),
                  sha256={name: hashlib.sha256((HERE / name).read_bytes()).hexdigest() for name in names})
    write_new(HERE / "analysis.json", json.dumps(result, indent=2) + "\n")
    print("Verified paired results for", len(summary), "questions.")


if __name__ == "__main__":
    main()
