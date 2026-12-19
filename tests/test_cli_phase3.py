"""Phase 3 selection, resume, and repeat behavior."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llm_coding_bench.cli import main
from llm_coding_bench.results import compare_results, score_details


def fake_task(task, connection, sandbox_runner):
    return {"id": task["id"], "version": task["version"], "kind": task["kind"],
            "language": task["language"], "category": task["category"],
            "difficulty": task["difficulty"], "status": "Passed"}


class Phase3CliTests(unittest.TestCase):
    def test_repeat_and_resume_do_not_regenerate_completed_tasks(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict("os.environ", {"UNIT_KEY": "test-secret"}):
            config = Path(temp) / "config.toml"
            config.write_text('[models.test]\nid="fixture"\nbase_url="http://localhost:1/v1"\napi_key_env="UNIT_KEY"\n')
            result_path = Path(temp) / "result.json"
            args = ["run", "--config", str(config), "--model", "test", "--task", "go-reverse-words",
                    "--repeat", "2", "--output", str(result_path)]
            with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task) as run:
                self.assertEqual(main(args), 0)
                self.assertEqual(run.call_count, 2)
            result = json.loads(result_path.read_text())
            self.assertEqual(result["dataset"]["suite"], "full")
            self.assertEqual(result["details"]["repeats"]["statistics"]["overall"]["mean"], 100)
            result["tasks"][1]["status"] = "Skipped"
            result["tasks"][1]["reason"] = "not_started"
            result_path.write_text(json.dumps(result))
            with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task) as run:
                self.assertEqual(main(args + ["--resume"]), 0)
                self.assertEqual(run.call_count, 1)
            self.assertTrue(all(item["status"] == "Passed" for item in json.loads(result_path.read_text())["tasks"]))
            config.write_text(config.read_text() + '[models.test.parameters]\ntemperature=0.5\n')
            with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task) as run:
                self.assertEqual(main(args + ["--resume"]), 2)
                self.assertEqual(run.call_count, 0)

    def test_repeat_statistics_and_incomplete_are_separate(self):
        tasks = [{"id": "a", "kind": "coding", "status": "Passed", "repeat_index": 0},
                 {"id": "a", "kind": "coding", "status": "Failed", "repeat_index": 1}]
        stats = score_details(tasks, 2)["repeats"]
        self.assertEqual(stats["statistics"]["overall"], {"mean": 50, "stddev": 50, "min": 0, "max": 100})
        self.assertFalse(stats["per_task"]["a"]["all_passed"])
        tasks[1]["status"] = "Infrastructure Error"
        stats = score_details(tasks, 2)["repeats"]
        self.assertIsNone(stats["statistics"]["overall"])
        self.assertIsNone(stats["per_task"]["a"]["all_passed"])

    def test_declared_unsupported_tool_is_not_evaluated(self):
        item = {"id": "tool", "kind": "tool", "status": "Unsupported", "repeat_index": 0,
                "tool_metrics": {"calls": 0, "correct_tool": 0, "correct_arguments": 0,
                                 "successful_calls": 0, "invalid_calls": 0, "repeated_calls": 0,
                                 "task_completed": False}}
        details = score_details([item], 1)
        self.assertEqual(details["tool_calling"]["evaluated"], 0)
        self.assertEqual(details["tool_calling"]["total"], 1)
        self.assertIsNone(details["repeats"]["statistics"]["overall"])

    def test_compare_separates_datasets_and_coverage(self):
        def result(model, dataset, status):
            return {"benchmark_version": "1", "dataset": {"sha256": dataset, "task_ids": ["a"]},
                    "model": {"id": model, "requested_parameters": {}}, "repeat": 1,
                    "system_prompt": "same", "environment": {},
                    "tasks": [{"id": "a", "kind": "coding", "status": status, "repeat_index": 0}]}
        text = compare_results([result("first", "one", "Passed"), result("second", "two", "Passed"),
                                result("unfinished", "one", "Infrastructure Error")])
        self.assertEqual(text.count("## Group"), 2)
        self.assertIn("Incomplete (0/1)", text)
        invalid = result("bad", "one", "Passed")
        invalid["tasks"][0]["id"] = "different"
        with self.assertRaises(ValueError):
            compare_results([invalid])
