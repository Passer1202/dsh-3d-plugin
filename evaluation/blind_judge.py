"""Prepare anonymous answer shards and join offline verdicts to run IDs."""

import argparse
from collections import defaultdict
from glob import glob
import json
import os
from pathlib import Path
import re
import secrets

from judge import read_answers

CONDITIONS = ("A", "B", "C")
REPEATS = {"dev": (1,), "formal": (1, 2)}
RUN_STATUSES = (
    "completed", "budget_exhausted", "failed", "cancelled", "timeout", "interrupted",
)
OPAQUE_ID = re.compile(r"[0-9a-f]{32}")
TRIAL_ID = re.compile(r"[0-9]+-[ABC]-[1-9][0-9]*")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON object contains a duplicate key")
        result[key] = value
    return result


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)


def write_private(path, text):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            os.fchmod(file.fileno(), 0o600)
            file.write(text)
    except (OSError, UnicodeError):
        path.unlink()
        raise


def json_lines(rows):
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)


def planned_trials(manifest, *, conditions=None):
    if not isinstance(manifest, dict):
        raise ValueError("Invalid run manifest")
    stage = manifest.get("stage")
    split = manifest.get("split")
    schedule = manifest.get("schedule")
    if (
        not isinstance(stage, str) or stage not in REPEATS
        or not isinstance(split, dict) or not isinstance(schedule, list)
    ):
        raise ValueError("Blind answer judging requires a dev or formal run manifest")
    questions = split.get(stage)
    if (
        not isinstance(questions, list) or not questions
        or any(not isinstance(qid, str) or not re.fullmatch(r"[0-9]+", qid) for qid in questions)
        or len(set(questions)) != len(questions)
    ):
        raise ValueError("Invalid question IDs in run manifest")
    conditions = CONDITIONS if conditions is None else conditions
    expected = {
        (qid, condition, repeat)
        for qid in questions for condition in conditions for repeat in REPEATS[stage]
    }
    observed = set()
    for trial in schedule:
        if not isinstance(trial, dict):
            raise ValueError("Invalid run manifest schedule entry")
        qid, condition, repeat = (trial.get(field) for field in ("queryId", "condition", "repeat"))
        key = qid, condition, repeat
        if (
            not isinstance(qid, str) or not isinstance(condition, str) or type(repeat) is not int
            or key not in expected or key in observed
            or trial.get("id") != f"{qid}-{condition}-{repeat}"
        ):
            raise ValueError("Invalid or duplicate run manifest schedule entry")
        observed.add(key)
    if observed != expected:
        raise ValueError("Run manifest schedule does not cover the planned conditions and repeats")
    return schedule


def final_answer(runs, trial):
    qid, condition, repeat = (trial[field] for field in ("queryId", "condition", "repeat"))
    path = runs / f"repeat-{repeat}" / condition / f"{qid}.json"
    if not path.is_file():
        raise ValueError("A planned trial record is missing")
    record = read_json(path)
    if (
        not isinstance(record, dict) or record.get("trial_id") != trial["id"]
        or record.get("query_id") != qid or record.get("condition") != condition
        or type(record.get("repeat")) is not int or record["repeat"] != repeat
        or record.get("status") not in RUN_STATUSES
        or not isinstance(record.get("result"), list)
    ):
        raise ValueError("A trial record does not match the run manifest")
    if record["status"] != "completed" or not record["result"]:
        return None
    last = record["result"][-1]
    if (
        not isinstance(last, dict) or last.get("type") != "output_text"
        or not isinstance(last.get("output"), str)
    ):
        raise ValueError("A completed trial has an invalid final answer record")
    answer = last["output"]
    return answer if answer.strip() else None


def prepare(runs, answers, output, shards=3, *, conditions=None):
    if type(shards) is not int or shards < 1:
        raise ValueError("Shard count must be a positive integer")
    schedule = planned_trials(read_json(runs / "manifest.json"), conditions=conditions)
    eligible = []
    for trial in schedule:
        answer = final_answer(runs, trial)
        if answer is not None:
            eligible.append((trial, answer))
    selected = {trial["queryId"] for trial, _ in eligible}
    labels = read_answers(answers, selected) if selected else {}

    mapping = {}
    grouped = defaultdict(list)
    for trial, answer in eligible:
        opaque = secrets.token_hex(16)
        while opaque in mapping:
            opaque = secrets.token_hex(16)
        mapping[opaque] = trial["id"]
        qid = trial["queryId"]
        label = labels[qid]
        grouped[qid].append({
            "id": opaque,
            "question": label["query"],
            "reference_answer": label["answer"],
            "model_answer": answer,
        })

    assignments = list(grouped.values())
    generator = secrets.SystemRandom()
    generator.shuffle(assignments)
    packets = [[] for _ in range(shards)]
    for question_rows in assignments:
        smallest = min(packets, key=len)
        smallest.extend(question_rows)
    for packet in packets:
        generator.shuffle(packet)

    output.mkdir(mode=0o700)
    written = []
    try:
        output.chmod(0o700)
        entries = [(f"shard-{index:02d}.jsonl", json_lines(packet)) for index, packet in enumerate(packets, 1)]
        entries.append(("private-map.json", json.dumps({"version": 1, "trials": mapping}) + "\n"))
        for name, contents in entries:
            path = output / name
            write_private(path, contents)
            written.append(path)
    except (OSError, UnicodeError):
        for path in written:
            path.unlink()
        output.rmdir()
        raise
    return len(eligible), len(schedule)


def verdict_paths(patterns):
    files = []
    seen = set()
    for pattern in patterns:
        matches = sorted(glob(str(pattern)))
        if not matches:
            raise ValueError("A verdict path or glob matched no file")
        for match in matches:
            path = Path(match).resolve()
            if not path.is_file() or path in seen:
                raise ValueError("Verdict input must contain distinct files")
            files.append(path)
            seen.add(path)
    return files


def reveal(packet, verdicts, output):
    private = read_json(packet / "private-map.json")
    if (
        not isinstance(private, dict) or set(private) != {"version", "trials"}
        or type(private["version"]) is not int or private["version"] != 1
        or not isinstance(private["trials"], dict)
    ):
        raise ValueError("Invalid private blind-judging map")
    mapping = private["trials"]
    if any(
        not OPAQUE_ID.fullmatch(key) or not isinstance(trial, str) or not TRIAL_ID.fullmatch(trial)
        for key, trial in mapping.items()
    ) or len(set(mapping.values())) != len(mapping):
        raise ValueError("Invalid or duplicate identifiers in the private map")

    decisions = {}
    allowed = {"id", "correct", "note", "confidence"}
    for path in verdict_paths(verdicts):
        with path.open(encoding="utf-8") as file:
            for line in file:
                if not line.strip():
                    continue
                row = json.loads(line, object_pairs_hook=unique_object)
                if (
                    not isinstance(row, dict) or not {"id", "correct"} <= row.keys()
                    or not row.keys() <= allowed or not isinstance(row["id"], str)
                    or type(row["correct"]) is not bool
                    or ("note" in row and not isinstance(row["note"], str))
                    or ("confidence" in row and row["confidence"] not in ("low", "medium", "high"))
                ):
                    raise ValueError("Verdict must contain a strict Boolean decision")
                opaque = row["id"]
                if opaque not in mapping or opaque in decisions:
                    raise ValueError("Verdicts contain an unknown or duplicate blind ID")
                decisions[opaque] = row
    if decisions.keys() != mapping.keys():
        raise ValueError("Verdicts do not cover all blind IDs")

    rows = []
    for opaque, trial in sorted(mapping.items(), key=lambda entry: entry[1]):
        verdict = decisions[opaque]
        rows.append({
            "trial_id": trial,
            "correct": verdict["correct"],
            "status": "judged",
            "judge_model": "codex-session",
            **{key: verdict[key] for key in ("note", "confidence") if key in verdict},
        })
    write_private(output, json_lines(rows))
    return len(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_command = commands.add_parser("prepare", help="Build a private map and anonymous judging shards.")
    prepare_command.add_argument("--runs", type=Path, required=True)
    prepare_command.add_argument("--answers", type=Path, required=True)
    prepare_command.add_argument("--output", type=Path, required=True)
    prepare_command.add_argument("--shards", type=int, default=3)
    reveal_command = commands.add_parser("reveal", help="Join complete blind verdicts to trial IDs.")
    reveal_command.add_argument("--packet", type=Path, required=True)
    reveal_command.add_argument("--verdicts", action="append", nargs="+", required=True)
    reveal_command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            eligible, planned = prepare(args.runs, args.answers, args.output, args.shards)
            print(f"Prepared {eligible} of {planned} trials in {args.shards} blind shards")
        else:
            verdicts = [path for group in args.verdicts for path in group]
            print(f"Joined {reveal(args.packet, verdicts, args.output)} complete blind verdicts")
    except (OSError, UnicodeError, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
