"""Check the project's declared model routing independently of account defaults."""
import json
from pathlib import Path
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
CODEX = ROOT / ".codex"


class RolesTest(unittest.TestCase):
    def test_development_and_review_use_astra_and_only_blind_grading_uses_sol(self):
        cfg = tomllib.loads((CODEX / "config.toml").read_text())
        self.assertEqual(cfg["model"], "gpt-6.3-astra")
        self.assertEqual(cfg["agents"]["default_subagent_model"], cfg["model"])
        roles = {}
        for path in (CODEX / "agents").glob("*.toml"):
            role = tomllib.loads(path.read_text())
            self.assertNotIn(role["name"], roles)
            self.assertTrue(role["description"] and role["developer_instructions"])
            roles[role["name"]] = role
        self.assertIn("reviewer", roles)
        judge = roles.pop("blind_judge")
        self.assertEqual((judge["model"], judge["model_reasoning_effort"]), ("gpt-6.2-sol", "ultra"))
        for role in roles.values():
            self.assertEqual(role.get("model", cfg["model"]), cfg["model"])

    def test_benchmark_runtime_models_remain_separate_from_code_and_judge(self):
        root = ROOT / "artifacts/benchmark/iteration-v12"
        for name in ("current", "focused"):
            config = json.loads((root / f"{name}-plan.json").read_text())["config"]
            self.assertEqual(config["agent"]["model"], "gpt-6-luna")
            self.assertEqual(config["checker"]["model"], "gpt-6-luna")
