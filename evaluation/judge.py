"""Apply BrowseComp-Plus's pinned OpenAI judge and save usage separately."""

import argparse
import json
import os
from pathlib import Path
import sys

from prepare import checked_upstream, load_selected_queries


def read_answers(path, selected):
    labels = {}
    with path.open(encoding="utf-8") as answers:
        for line in answers:
            row = json.loads(line)
            if (
                not isinstance(row, dict)
                or set(row) != {"query_id", "query", "answer"}
                or any(not isinstance(value, str) or not value.strip() for value in row.values())
                or row["query_id"] in labels
            ):
                raise ValueError("Invalid offline answer row")
            labels[row["query_id"]] = row
    if not selected <= labels.keys():
        raise ValueError("Offline answer file is missing completed-run IDs")
    return {query_id: labels[query_id] for query_id in selected}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--answers", type=Path, help="Use prepared offline labels for the fixed dataset revision.")
    args = parser.parse_args()
    config = json.loads((args.runs / "manifest.json").read_text())["config"]
    upstream = checked_upstream(args.upstream, config)
    if not os.getenv("OPENAI_API_KEY"):
        parser.error("OPENAI_API_KEY is required")
    sys.path.insert(0, str(upstream))
    import openai
    from scripts_evaluation.evaluate_with_openai import (
        call_openai_judge,
        create_judge_prompt,
        parse_judge_response,
    )

    client = openai.OpenAI(timeout=60, max_retries=0)
    run_files = sorted(args.runs.glob("repeat-*/*/*.json"))
    if not run_files:
        parser.error("No run JSON files in --runs")
    runs = [json.loads(path.read_text()) for path in run_files]
    selected = {
        run["query_id"]
        for run in runs
        if run["status"] == "completed" and run["result"]
    }
    labels = {}
    if selected and args.answers:
        labels = read_answers(args.answers, selected)
    elif selected:
        labels = {
            row["query_id"]: row
            for row in load_selected_queries(upstream, config, selected, include_answer=True)
        }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as output:
        for run in runs:
            query_id = run["query_id"]
            recorded = {"trial_id": run["trial_id"], "correct": False, "status": "incomplete"}
            if run["status"] == "completed" and run["result"]:
                label = labels[query_id]
                response = run["result"][-1]["output"]
                prompt = create_judge_prompt(label["query"], response, label["answer"])
                recorded = {"trial_id": run["trial_id"], "correct": None}
                try:
                    judge = call_openai_judge(
                        client,
                        prompt,
                        config["judge"]["model"],
                        config["judge"]["maxOutputTokens"],
                    )
                    parsed = parse_judge_response(judge.output_text)
                    recorded.update(
                        status="parse_error" if parsed["parse_error"] else "judged",
                        correct=parsed["correct"],
                        judge_model=judge.model,
                        usage=judge.usage.model_dump() if judge.usage else None,
                        verdict=parsed,
                        raw_response=judge.output_text,
                    )
                except openai.OpenAIError as error:
                    recorded.update(status="api_error", error=type(error).__name__)
            output.write(json.dumps(recorded, ensure_ascii=False) + "\n")
            output.flush()


if __name__ == "__main__":
    main()
