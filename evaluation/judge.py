"""Apply BrowseComp-Plus's pinned OpenAI judge and save usage separately."""

import argparse
import json
import os
from pathlib import Path
import sys

from prepare import HERE, checked_upstream, load_selected_queries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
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
    if selected:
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
