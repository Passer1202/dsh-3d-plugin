"""Freeze and assess a fresh BrowseComp-Plus A/C paired comparison."""

import argparse
import hashlib
import json
from math import comb, isclose, isfinite
from pathlib import Path
import random
import re
from statistics import fmean

import blind_judge
from prepare import HERE, checked_upstream, evidence_path, load_selected_queries, verify_split, write_jsonl

ROOT = HERE.parent / "artifacts" / "benchmark"
SEED = "dsh-paired-accuracy-and-usage-confirmation-v1"
CONDITIONS = ("A", "C")
COHORTS = ("development", "confirmation")
FLASH_PROFILES = ("lean", "balanced", "recovery", "split", "split-focus", "split-plus", "split-fast", "selective", "guided", "grounded", "hypotheses", "contrast", "targeted", "guided-v2")
USABLE = {"completed", "budget_exhausted"}
MODELS = {"openai": "gpt-6-luna", "deepseek": "deepseek-flash"}
MAX_STEPS = 100
TIMEOUT_MS = 900_000
FLASH_RATES = {"input": 0.3, "cachedInput": 0.006, "output": 1.2}
LUNA_RATES = {
    "input": 0.1, "cachedInput": 0.01, "cacheWrite": 0.125, "output": 0.5,
    "longContext": {"inputTokensAbove": 272_000, "inputMultiplier": 2, "outputMultiplier": 1.5},
}
CRITERIA = {
    "twoSidedAccuracyAlpha": 0.05,
    "minimumAccuracyGain": 0.10,
    "costBootstrapConfidence": 0.95,
    "minimumRelativeCostSaving": 0.10,
    "bootstrapDraws": 20_000,
    "bootstrapSeed": 124003,
}


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as out:
        json.dump(data, out, indent=2)
        out.write("\n")


def previous_ids(root, split):
    excluded = set(split["dev"] + split["formal"] + split["replay_pool"])
    for pattern in ("dev*/**/manifest.json", "formal*/**/manifest.json", "iteration-*/**/manifest.json"):
        for path in root.glob(pattern):
            excluded.update(trial["queryId"] for trial in blind_judge.read_json(path).get("schedule", []))
    for path in root.glob("iteration-*/protocol*.json"):
        plan = blind_judge.read_json(path)
        for key in ("ids", "excluded", "confirmationIds", "futureIds", "questionIds", "excludedQuestionIds"):
            excluded.update(plan.get(key, []))
        for ids in plan.get("cohorts", {}).values():
            excluded.update(ids)
    return excluded


def rank_ids(ids, seed):
    return sorted(ids, key=lambda qid: (hashlib.sha256(f"{seed}:{qid}".encode()).digest(), qid))


def exact_mcnemar(wins, losses):
    discordant = wins + losses
    tail = sum(comb(discordant, count) for count in range(min(wins, losses) + 1))
    return min(1.0, 2 * tail / 2**discordant)


def accuracy_power(size, discordance, gain):
    """Probability of attaining both the effect-size threshold and statistical significance."""
    win_probability = (discordance + gain) / (2 * discordance)
    probability = 0.0
    for discordant in range(1, size + 1):
        mass = comb(size, discordant) * discordance**discordant * (1-discordance)**(size-discordant)
        for wins in range(discordant + 1):
            losses = discordant - wins
            if (wins-losses) / size >= CRITERIA["minimumAccuracyGain"] and (
                exact_mcnemar(wins, losses) <= CRITERIA["twoSidedAccuracyAlpha"]
            ):
                probability += mass * comb(discordant, wins) * win_probability**wins * (1-win_probability)**losses
    return probability


def flash_settings(config):
    """Only publish model parameters and standard USD rates in the protocol."""
    # Preserve the original snapshot in historical protocols. Never mix two
    # documented releases in a single run or infer the version from the alias.
    agent_config = config.get("agent")
    version = agent_config.get("documentedVersion") if isinstance(agent_config, dict) else None
    if version not in ("DeepSeek-V4.1-Flash-1017", "DeepSeek-V4.1-Flash-1214"):
        raise ValueError("Invalid Flash release.")
    identity = {"baseUrl": "https://api.deepseek.com", "model": MODELS["deepseek"],
                "documentedVersion": version}
    agent = {**identity, "provider": "deepseek", "thinking": "disabled", "maxSteps": MAX_STEPS}
    checker = {**identity, "requestOptions": {"thinking": {"type": "disabled"}, "temperature": 0}}
    for role, required, limits in (
        ("agent", agent, {"maxParallelToolCalls", "maxTokens"}),
        ("checker", checker, {"timeoutMs", "maxOutputTokens"}),
    ):
        settings = config.get(role)
        if (not isinstance(settings, dict) or settings.keys() != required.keys() | limits
                or any(settings[key] != value for key, value in required.items())
                or any(type(settings[key]) is not int or settings[key] <= 0 for key in limits)):
            raise ValueError(f"Invalid Flash {role} settings.")
    if type(config["checker"]["requestOptions"]["temperature"]) is not int:
        raise ValueError("Invalid Flash checker temperature.")
    if config.get("pricingUsdPerMillion") != {"agent": FLASH_RATES, "checker": FLASH_RATES}:
        raise ValueError("Invalid Flash standard USD pricing.")
    return {key: config[key] for key in ("agent", "checker", "pricingUsdPerMillion")}


def validate_model(plan):
    if plan.get("maxSteps") != MAX_STEPS or plan.get("timeoutMs") != TIMEOUT_MS:
        raise ValueError("Invalid paired evaluation limits.")
    if plan.get("model") == MODELS["deepseek"]:
        settings = plan.get("flashSettings")
        if (plan.get("provider", "deepseek") != "deepseek" or not isinstance(settings, dict)
                or settings != flash_settings(settings)):
            raise ValueError("Invalid frozen Flash settings.")
    elif (plan.get("model") != MODELS["openai"] or plan.get("provider", "openai") != "openai"
          or "flashSettings" in plan):
        raise ValueError("Incompatible frozen model or provider.")


def freeze(root, output, development_count, confirmation_count, seed, provider="openai", flash_profile=None):
    config = blind_judge.read_json(HERE / "config.json")
    if provider not in MODELS:
        raise ValueError("Unsupported paired evaluation provider.")
    settings = {"flashSettings": flash_settings(config)} if provider == "deepseek" else {}
    if flash_profile is not None:
        if provider != "deepseek" or flash_profile not in FLASH_PROFILES:
            raise ValueError("A Flash profile requires --provider deepseek and a recognized profile.")
        settings["profile"] = flash_profile
    split = blind_judge.read_json(HERE / "split.json")
    upstream = checked_upstream(root / "upstream", config)
    verify_split(upstream, split)
    official = {line.split()[0] for line in evidence_path(upstream, split).read_text().splitlines() if line.strip()}
    excluded = previous_ids(root, split) & official
    ranked = rank_ids(official - excluded, seed)
    if min(development_count, confirmation_count) < 2 or development_count + confirmation_count > len(ranked):
        raise ValueError("Each cohort requires at least two questions and must fit the remaining pool.")
    write_json(output, {
        "version": 1,
        "seed": seed,
        "selection": "Ascending SHA-256 of UTF-8 seed:question ID, then question ID. Development takes the first block.",
        "groups": list(CONDITIONS),
        "model": MODELS[provider],
        **settings,
        "maxSteps": MAX_STEPS,
        "timeoutMs": TIMEOUT_MS,
        "datasetRevision": config["upstream"]["datasetRevision"],
        "indexRevision": config["upstream"]["indexRevision"],
        "sourceGitBlob": split["source_git_blob"],
        "excludedQuestionIds": sorted(excluded),
        "cohorts": {
            "development": ranked[:development_count],
            "confirmation": ranked[development_count:development_count + confirmation_count],
        },
        "criteria": CRITERIA,
        "accuracyPowerAssumptions": {
            "questionDiscordanceProbability": 0.30,
            "scenarios": [
                {"trueAccuracyGain": gain, "probabilityOfMeetingAccuracyCriterion": accuracy_power(
                    confirmation_count, discordance=0.30, gain=gain)}
                for gain in (0.10, 0.15, 0.20)
            ],
        },
        "decision": "Fixed confirmation sample. Both primary criteria must pass with all scheduled pairs. Development is descriptive.",
        "infrastructure": "Timeouts and transport failures invalidate the paired position until recovered. Normal exhaustion counts as incorrect. Missing cost data block a confirmatory cost win.",
        "grading": "Hide treatment and judge final answers against the fixed references. Accept a definite answer followed by an evidence caveat. Reject uncommitted mentions and enforce explicitly requested exact wording.",
    })


def load_protocol(path, cohort=None):
    plan = blind_judge.read_json(path)
    if plan["version"] != 1 or plan["groups"] != list(CONDITIONS) or plan["criteria"] != CRITERIA:
        raise ValueError("Incompatible frozen protocol.")
    validate_model(plan)
    development_only = plan.get("developmentOnly") is True
    if development_only and ("confirmation" in plan["cohorts"] or cohort == "confirmation"):
        raise ValueError("A development-only protocol cannot include or run confirmation questions.")
    cohorts = ("development",) if development_only else COHORTS
    blocks = [plan["cohorts"][name] for name in cohorts]
    ids = [qid for block in blocks for qid in block]
    if (any(len(block) < 2 for block in blocks) or
            any(not re.fullmatch(r"[0-9]+", qid) for qid in ids) or
            len(set(ids)) != len(ids) or set(ids).intersection(plan["excludedQuestionIds"])):
        raise ValueError("Invalid frozen cohorts.")
    return plan


def check_schedule(rows, plan, cohort):
    expected = {
        f"{qid}-{side}-1": (qid, side, 1)
        for qid in plan["cohorts"][cohort] for side in CONDITIONS
    }
    actual = {row["id"]: (row["queryId"], row["condition"], row["repeat"]) for row in rows}
    if len(rows) != len(expected) or actual != expected:
        raise ValueError("Rows do not match the complete frozen paired schedule.")


def verify_manifest(runs, protocol, plan, cohort):
    validate_model(plan)
    manifest = blind_judge.read_json(runs / "manifest.json")
    config = manifest["config"]
    if plan["model"] == MODELS["deepseek"]:
        matches = (flash_settings(config) == plan["flashSettings"]
                   and config.get("detector", {}).get("flashProfile") == plan.get("profile"))
    else:
        identity = {"provider": "openai", "model": MODELS["openai"], "baseUrl": "https://api.openai.com/v1"}
        matches = (all(isinstance(config.get(role), dict) and identity.items() <= config[role].items()
                       for role in ("agent", "checker"))
                   and config.get("pricingUsdPerMillion") == {"agent": LUNA_RATES, "checker": LUNA_RATES})
    if (not matches or manifest["confirmationProtocolSha256"] != hashlib.sha256(protocol.read_bytes()).hexdigest() or
            manifest["confirmationCohort"] != cohort or
            config["agent"]["maxSteps"] != plan["maxSteps"] or
            config["timeoutMs"] != plan["timeoutMs"] or
            config["upstream"]["datasetRevision"] != plan["datasetRevision"] or
            config["upstream"]["indexRevision"] != plan["indexRevision"] or
            manifest["split"]["source_git_blob"] != plan["sourceGitBlob"]):
        raise ValueError("Run manifest does not match the frozen protocol.")
    check_schedule(manifest["schedule"], plan, cohort)
    return manifest


def verify_completed_run(runs, protocol, plan, cohort):
    """Check the published pairs before opening labels or consuming judging results."""
    manifest = verify_manifest(runs, protocol, plan, cohort)
    schedule = blind_judge.planned_trials(manifest, conditions=CONDITIONS)
    active = runs / ".runner-active"
    marker = runs / "complete.json"
    if active.exists():
        raise ValueError("Wait for the paired runner to exit.")
    if not marker.is_file():
        raise ValueError("Missing completion marker for the frozen paired run.")
    completed = blind_judge.read_json(marker)
    if (not isinstance(completed, dict) or type(completed.get("recorded")) is not int
            or completed["recorded"] != len(schedule)):
        raise ValueError("Completion marker does not match the frozen paired schedule.")

    observed = {}
    for trial in schedule:
        trial_id = trial["id"]
        path = runs / f"repeat-{trial['repeat']}" / trial["condition"] / f"{trial['queryId']}.json"
        if not path.is_file() or not (runs / "traces" / f"{trial_id}.jsonl").is_file():
            raise ValueError(f"Missing published trial record or trace for {trial_id}.")
        record = blind_judge.read_json(path)
        if (not isinstance(record, dict) or record.get("trial_id") != trial_id
                or record.get("query_id") != trial["queryId"] or record.get("condition") != trial["condition"]
                or type(record.get("repeat")) is not int or record["repeat"] != trial["repeat"]
                or record.get("status") not in USABLE or not isinstance(record.get("usage"), list)
                or type(record.get("steps")) is not int or not 1 <= record["steps"] <= plan["maxSteps"]):
            raise ValueError(f"Invalid published trial record for {trial_id}.")
        result = record.get("result")
        if record["status"] == "completed":
            if (not isinstance(result, list) or len(result) != 1 or not isinstance(result[0], dict)
                    or result[0].get("type") != "output_text" or not isinstance(result[0].get("output"), str)
                    or not result[0]["output"].strip()):
                raise ValueError(f"Invalid completed answer for {trial_id}.")
        elif result != []:
            raise ValueError(f"Unexpected answer for exhausted trial {trial_id}.")
        observed[trial_id] = (record["status"], record["steps"])
    if active.exists():
        raise ValueError("Wait for the paired runner to exit.")
    return manifest, observed


def prepare_input(root, output, protocol, plan, cohort, runs):
    if runs is not None:
        verify_completed_run(runs, protocol, plan, cohort)
    config = blind_judge.read_json(HERE / "config.json")
    upstream = checked_upstream(root / "upstream", config)
    if config["upstream"]["datasetRevision"] != plan["datasetRevision"]:
        raise ValueError("Current dataset revision does not match the frozen protocol.")
    ids = plan["cohorts"][cohort]
    fields = {"query_id", "query", "answer"} if runs else {"query_id", "query"}
    questions = list(load_selected_queries(upstream, config, ids, include_answer=runs is not None))
    if any(row.keys() != fields for row in questions):
        raise ValueError("Pinned dataset returned unexpected input fields.")
    write_jsonl(output, questions)
    print(f"Prepared {len(questions)} {'scoring labels' if runs else 'question-only rows'}.")


def cost_interval(pairs):
    if len(pairs) < 2:
        return None
    randomizer = random.Random(CRITERIA["bootstrapSeed"])
    differences = [candidate - baseline for baseline, candidate in pairs]
    samples = sorted(fmean(randomizer.choices(differences, k=len(differences))) for _ in range(CRITERIA["bootstrapDraws"]))
    alpha = (1 - CRITERIA["costBootstrapConfidence"]) / 2
    return [samples[int(fraction * (len(samples)-1))] for fraction in (alpha, 1-alpha)]


def assess(rows, plan, cohort):
    check_schedule(rows, plan, cohort)
    paired = {qid: {} for qid in plan["cohorts"][cohort]}
    for row in rows:
        paired[row["queryId"]][row["condition"]] = row
    unresolved = []
    missing_cost = []
    accuracy_pairs = []
    costs = []
    known_spend = dict.fromkeys(CONDITIONS, 0.0)
    wins, losses = [], []
    correct_steps = {side: {} for side in CONDITIONS}
    for qid, pair in paired.items():
        baseline, candidate = (pair[side] for side in CONDITIONS)
        for side, row in pair.items():
            amount = row.get("estimatedUsdLowerBound", row["estimatedUsd"])
            if type(amount) in (int, float) and isfinite(amount) and amount >= 0:
                known_spend[side] += amount
        statuses_valid = all(item["status"] in USABLE for item in (baseline, candidate))
        if not statuses_valid or not all(type(item["correct"]) is bool for item in (baseline, candidate)):
            unresolved.append(qid)
        else:
            accuracy_pairs.append((baseline["correct"], candidate["correct"]))
            if candidate["correct"] and not baseline["correct"]:
                wins.append(qid)
            if baseline["correct"] and not candidate["correct"]:
                losses.append(qid)
            for item in (baseline, candidate):
                if item["correct"]:
                    if type(item["steps"]) is not int or not 1 <= item["steps"] <= plan["maxSteps"]:
                        raise ValueError("A correct answer is missing a valid decision round.")
                    correct_steps[item["condition"]][qid] = item["steps"]
        estimates = (baseline["estimatedUsd"], candidate["estimatedUsd"])
        if not statuses_valid or not all(type(cost) in (int, float) and isfinite(cost) and cost >= 0 for cost in estimates):
            missing_cost.append(qid)
        else:
            costs.append(estimates)
    gain = (len(wins) - len(losses)) / len(accuracy_pairs) if accuracy_pairs else None
    pvalue = exact_mcnemar(len(wins), len(losses)) if accuracy_pairs else None
    baseline_cost = fmean(baseline for baseline, _ in costs) if costs else None
    candidate_cost = fmean(candidate for _, candidate in costs) if costs else None
    saving = 1 - candidate_cost / baseline_cost if baseline_cost else None
    interval = cost_interval(costs)
    accuracy_met = not unresolved and gain >= CRITERIA["minimumAccuracyGain"] and pvalue <= CRITERIA["twoSidedAccuracyAlpha"]
    min_saving = CRITERIA["minimumRelativeCostSaving"]
    cost_met = (not missing_cost and interval is not None and interval[1] < 0 and
                saving is not None and (saving >= min_saving or isclose(saving, min_saving, abs_tol=1e-12)))
    return {
        "cohort": cohort,
        "scheduledPairs": len(paired),
        "confirmatorySuccess": cohort == "confirmation" and accuracy_met and cost_met,
        "criteria": CRITERIA,
        "accuracy": {
            "pairedQuestions": len(accuracy_pairs),
            "unresolvedQuestionIds": unresolved,
            "baselineCorrect": sum(baseline for baseline, _ in accuracy_pairs),
            "candidateCorrect": sum(candidate for _, candidate in accuracy_pairs),
            "winQuestionIds": wins,
            "lossQuestionIds": losses,
            "absoluteGain": gain,
            "exactMcNemarTwoSidedP": pvalue,
            "criterionMet": accuracy_met,
            "correctAnswerSteps": correct_steps,
        },
        "cost": {
            "pairedQuestions": len(costs),
            "missingCostQuestionIds": missing_cost,
            "baselineMeanUsd": baseline_cost,
            "candidateMeanUsd": candidate_cost,
            "observedUsdLowerBoundByCondition": known_spend,
            "relativeSaving": saving,
            "candidateMinusBaselineUsdInterval95": interval,
            "criterionMet": cost_met,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", type=Path, default=ROOT)
    subparsers = parser.add_subparsers(dest="action", required=True)
    freeze_command = subparsers.add_parser("freeze")
    freeze_command.add_argument("--provider", choices=MODELS, default="openai")
    freeze_command.add_argument("--flash-profile", choices=FLASH_PROFILES)
    freeze_command.add_argument("--development-count", type=int, default=12)
    freeze_command.add_argument("--confirmation-count", type=int, default=80)
    freeze_command.add_argument("--seed", default=SEED)
    freeze_command.add_argument("--output", type=Path, required=True)
    for action in ("questions", "answers", "blind", "assess"):
        command = subparsers.add_parser(action)
        command.add_argument("--protocol", type=Path, required=True)
        command.add_argument("--cohort", choices=COHORTS, required=True)
        command.add_argument("--output", type=Path, required=True)
        if action != "questions":
            command.add_argument("--runs", type=Path, required=True)
        if action == "blind":
            command.add_argument("--answers", type=Path, required=True)
            command.add_argument("--shards", type=int, default=3)
        if action == "assess":
            command.add_argument("--summary", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "freeze":
            freeze(args.benchmark, args.output, args.development_count, args.confirmation_count, args.seed,
                   args.provider, args.flash_profile)
            print(f"Froze {args.development_count} development and {args.confirmation_count} confirmation IDs.")
            return
        plan = load_protocol(args.protocol, args.cohort)
        if args.action in ("questions", "answers"):
            prepare_input(args.benchmark, args.output, args.protocol, plan, args.cohort, getattr(args, "runs", None))
        elif args.action == "blind":
            verify_completed_run(args.runs, args.protocol, plan, args.cohort)
            eligible, planned = blind_judge.prepare(args.runs, args.answers, args.output, args.shards, conditions=CONDITIONS)
            print(f"Prepared {eligible} of {planned} trials in {args.shards} blind shards.")
        else:
            manifest, observed = verify_completed_run(args.runs, args.protocol, plan, args.cohort)
            metrics = blind_judge.read_json(args.summary)
            if (metrics["runManifestSha256"] != hashlib.sha256((args.runs / "manifest.json").read_bytes()).hexdigest()
                    or metrics["pricingUsdPerMillion"] != manifest["config"]["pricingUsdPerMillion"]):
                raise ValueError("Metrics summary does not use the frozen run and pricing manifest.")
            for row in metrics["rows"]:
                if (type(row["steps"]) is not int or observed.get(row["id"]) != (row["status"], row["steps"])
                        or (row["status"] == "budget_exhausted" and row["correct"] is not False)):
                    raise ValueError("Metrics summary does not match the published trial records.")
            result = assess(metrics["rows"], plan, args.cohort)
            result.update(confirmationProtocolSha256=manifest["confirmationProtocolSha256"],
                          runManifestSha256=metrics["runManifestSha256"],
                          summarySha256=hashlib.sha256(args.summary.read_bytes()).hexdigest(),
                          sourceHashes=manifest.get("sourceHashes"))
            write_json(args.output, result)
            print(json.dumps(result, indent=2))
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
