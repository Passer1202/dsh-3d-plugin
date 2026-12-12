"""Issue separate, content-bound IDs for independent reviews of a private blind packet."""

from hashlib import sha256
import json
from pathlib import Path

import blind_judge as blind


def rows(path):
    with path.open(encoding="utf-8") as source:
        for line in source:
            if line.strip():
                yield json.loads(line, object_pairs_hook=blind.unique_object)


def issue(directory, name, originals):
    # Each canonical ID is already a fresh 128-bit nonce. Keep it private.
    directory.mkdir(mode=0o700, exist_ok=True)
    inputs = directory / "input.jsonl"
    mapping = {}
    items = []
    for row in originals:
        if set(row) != {"id", "question", "reference_answer", "model_answer"} or not blind.OPAQUE_ID.fullmatch(row["id"]):
            raise ValueError("Invalid canonical review packet")
        encoded = json.dumps([name, row], sort_keys=True, ensure_ascii=False).encode("utf-8")
        key = sha256(encoded).hexdigest()[:32]
        mapping[key] = row["id"]
        items.append({**row, "id": key})
    if len(set(mapping.values())) != len(items):
        raise ValueError("Non-unique IDs in review packet")
    expected = blind.json_lines(sorted(items, key=lambda row: row["id"]))
    if not inputs.exists():
        blind.write_private(inputs, expected)
    elif inputs.read_bytes() != expected.encode("utf-8"):
        raise ValueError(f"Changed inputs for {name}")
    return mapping


def collect(directory, mapping):
    decisions = {}
    for row in rows(directory / "votes.jsonl"):
        if (not isinstance(row, dict) or set(row) != {"id", "correct"}
                or not isinstance(row["id"], str) or row["id"] not in mapping or type(row["correct"]) is not bool):
            raise ValueError(f"Invalid verdict or wrong review in {directory.name}")
        key = mapping[row["id"]]
        if key in decisions:
            raise ValueError("Duplicate review ID")
        decisions[key] = row["correct"]
    if len(decisions) != len(mapping):
        raise ValueError("Incomplete review")
    return decisions


def prepare_reviews(root, packet, *, collect_votes=False):
    """Return votes keyed by canonical ID. Only disputed items enter a third packet."""
    root = Path(root)
    root.mkdir(mode=0o700, exist_ok=True)
    originals = list(rows(packet))
    votes = {}
    for name in ("review-1", "review-2"):
        mapping = issue(root / name, name, originals)
        if collect_votes:
            votes[name] = collect(root / name, mapping)
    if not collect_votes:
        return
    disputed = [row for row in originals if votes["review-1"][row["id"]] != votes["review-2"][row["id"]]]
    name = "adjudicated"
    if disputed:
        mapping = issue(root / name, name, disputed)
        if not (root / name / "votes.jsonl").is_file():
            raise ValueError(f"Prepared {len(disputed)} disputed answers for independent adjudication")
        votes[name] = collect(root / name, mapping)
    elif (root / name).exists():
        raise ValueError("Unexpected adjudication without disagreement")
    return votes
