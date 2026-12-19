import json
import tempfile
import unittest
from pathlib import Path

from llm_coding_bench.results import dataset_hash, performance_totals, report, score_details, score_groups, write_json


class ResultsTests(unittest.TestCase):
    def test_hash_includes_paths_and_content(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            (path / "a").write_text("one")
            initial = dataset_hash(path)
            (path / "a").write_text("two")
            self.assertNotEqual(dataset_hash(path), initial)
            (path / "a").rename(path / "b")
            self.assertNotEqual(dataset_hash(path), initial)
            try:
                (path / "link").symlink_to(path / "b")
            except OSError:
                return
            with self.assertRaises(ValueError):
                dataset_hash(path)

    def test_report_summarizes_metrics_without_raw_answers(self):
        tasks = [{"id": "go-one", "kind": "coding", "language": "Go", "category": "bugfix",
                  "difficulty": "easy", "status": "Failed", "reason": "incorrect_output",
                  "raw_answer": "private model answer", "responses": [{"raw": "private raw response"}],
                  "metrics": {"request_attempts": 1, "request_count": 1, "api_duration_seconds": 2.0,
                              "sandbox_duration_seconds": 0.4, "first_token_seconds": [0.2],
                              "first_content_seconds": [0.4], "prompt_tokens": 10, "completion_tokens": 5,
                              "reasoning_tokens": 2, "total_tokens": 15, "task_completion_seconds": 2.4}}]
        result = {"model": {"id": "fixture", "base_url": "http://example/v1"},
                  "dataset": {"sha256": "hash"}, "tasks": tasks,
                  "mode": "go", "filters": {"language": "go", "task": None}, "status": "Complete",
                  "environment": {"docker": {"build_hash": "build-hash", "image_id": "image-id",
                                             "base_digest": "base-digest", "toolchains": {"go": "go version"}}},
                  "scores": score_groups(tasks), "details": score_details(tasks),
                  "performance": performance_totals(tasks)}
        text = report(result)
        for value in ("Go", "bugfix", "easy", "go-one", "incorrect_output", "mean_first_token_seconds", "prompt_tokens"):
            self.assertIn(value, text)
        for value in ("Run mode: `go`", "Status: **Complete**", "Language filter: `go`",
                      "Task filter: `N/A`", "http://example/v1", "build-hash", "image-id",
                      "base-digest", "go version"):
            self.assertIn(value, text)
        self.assertNotIn("| Repeat |", text)
        self.assertNotIn("repeats", result["details"])
        self.assertNotIn("private model answer", text)
        self.assertNotIn("private raw response", text)
        self.assertEqual(result["performance"]["total_tokens"], 15)

    def test_json_saves_unpaired_surrogates_without_aborting(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "result.json"
            write_json(path, {"raw": "broken\ud800text"})
            self.assertEqual(json.loads(path.read_text())["raw"], "broken\ud800text")

    def test_results_are_atomic_and_incomplete(self):
        tasks = [{"kind": "coding", "status": "Passed"}, {"kind": "tool", "status": "Unsupported"}]
        scores = score_groups(tasks)
        self.assertIsNone(scores["overall"]["percent"])
        result = {"model": {"id": "example"}, "dataset": {"sha256": "hash"}, "scores": scores,
                  "mode": "full", "filters": {"language": None, "task": None}, "status": "Incomplete",
                  "tasks": [{"id": "a", **tasks[0]}, {"id": "b", **tasks[1]}]}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "results" / "run.json"
            write_json(path, result)
            self.assertEqual(json.loads(path.read_text()), result)
        text = report(result)
        self.assertIn("N/A", text)
        self.assertIn("Status: **Incomplete**", text)
        self.assertIn("Run mode: `full`", text)
