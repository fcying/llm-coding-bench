import json
import tempfile
import unittest
from pathlib import Path

from llm_coding_bench.results import (
    _atomic_report,
    dataset_hash,
    performance_totals,
    report,
    score_details,
    score_groups,
    write_json,
    write_text,
)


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
                              "reasoning_tokens": 2, "reasoning_seconds": 0.2, "reasoning_token_ratio": 0.4,
                              "reasoning_seconds_observed": 0.2, "reasoning_requests_observed": 1,
                              "total_tokens": 15, "task_completion_seconds": 2.4}}]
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
                      "Task filter: `N/A`", "http://example/v1", "| Execution | Docker |", "| go | go version |"):
            self.assertIn(value, text)
        for value in ("build-hash", "image-id", "base-digest"):
            self.assertNotIn(value, text)
        self.assertNotIn("| Repeat |", text)
        self.assertNotIn("repeats", result["details"])
        self.assertNotIn("private model answer", text)
        self.assertNotIn("private raw response", text)
        self.assertEqual(result["performance"]["total_tokens"], 15)
        self.assertIn("| reasoning_token_ratio | 40.00% |", text)
        self.assertIn("| reasoning_seconds | 0.200 |", text)
        self.assertIn("| 0.200 | 2 | 40.00% | 0.200 | 1 |", text)
        self.assertIn("| reasoning_seconds_observed | 0.200 |", text)
        self.assertIn("| reasoning_requests_observed | 1 |", text)

    def test_partial_reasoning_aggregation_counts_requests_not_tasks(self):
        partial = {"metrics": {"request_attempts": 3, "request_count": 3, "reasoning_seconds": None,
                               "reasoning_seconds_observed": 30, "reasoning_requests_observed": 2}}
        complete = {"metrics": {"request_attempts": 1, "request_count": 1, "reasoning_seconds": 4,
                                "reasoning_seconds_observed": 4, "reasoning_requests_observed": 1}}
        missing = {"metrics": {"request_attempts": 1, "request_count": 1, "reasoning_seconds": None,
                               "reasoning_seconds_observed": None, "reasoning_requests_observed": 0}}
        totals = performance_totals([partial, complete, missing, {"status": "Skipped"}])
        self.assertIsNone(totals["reasoning_seconds"])
        self.assertEqual(totals["reasoning_seconds_observed"], 34)
        self.assertEqual(totals["reasoning_requests_observed"], 3)
        empty = performance_totals([missing])
        self.assertIsNone(empty["reasoning_seconds_observed"])
        self.assertEqual(empty["reasoning_requests_observed"], 0)

    def test_reasoning_aggregate_is_weighted_and_missing_is_unknown(self):
        first = {"metrics": {"request_attempts": 1, "completion_tokens": 10, "reasoning_tokens": 5, "reasoning_seconds": 2}}
        second = {"metrics": {"request_attempts": 1, "completion_tokens": 90, "reasoning_tokens": 5, "reasoning_seconds": 3}}
        totals = performance_totals([first, second, {"status": "Skipped"}])
        self.assertEqual(totals["reasoning_seconds"], 5)
        self.assertEqual(totals["reasoning_token_ratio"], 0.1)
        missing = {"metrics": {"request_attempts": 1, "completion_tokens": 0, "reasoning_tokens": 0}}
        self.assertIsNone(performance_totals([missing])["reasoning_token_ratio"])
        self.assertIsNone(performance_totals([first, missing])["reasoning_seconds"])
        del missing["metrics"]["reasoning_tokens"]
        self.assertIsNone(performance_totals([first, missing])["reasoning_token_ratio"])

    def test_json_saves_unpaired_surrogates_without_aborting(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "result.json"
            write_json(path, {"raw": "broken\ud800text"})
            self.assertEqual(json.loads(path.read_text())["raw"], "broken\ud800text")

    def test_report_stages_beside_target_and_keeps_previous_until_replace(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "results" / "run.md"
            write_text(path, "previous")
            with _atomic_report(path) as handle:
                handle.write("updated")
                self.assertEqual(path.read_text(), "previous")
                self.assertTrue(any(item != path for item in path.parent.iterdir()))
            self.assertEqual(path.read_text(), "updated")
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_failed_json_write_keeps_previous_and_removes_temporary_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "results" / "run.json"
            write_json(path, {"completed": 1})
            with self.assertRaises(ValueError):
                write_json(path, {"completed": 2, "score": float("nan")})
            self.assertEqual(json.loads(path.read_text()), {"completed": 1})
            self.assertEqual(list(path.parent.iterdir()), [path])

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
        self.assertIn("| Execution | N/A |", text)
        self.assertIn("Status: **Incomplete**", text)
        self.assertIn("Run mode: `full`", text)
