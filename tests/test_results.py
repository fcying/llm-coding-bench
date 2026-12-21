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
        for value in ("Go", "bugfix", "easy", "go-one", "Incorrect output", "Avg. first token", "Prompt tokens",
                      "Run mode: `go`", "Status: **Complete**", "| Execution | Docker |", "| go | go version |"):
            self.assertIn(value, text)
        for value in ("build-hash", "image-id", "base-digest", "http://example/v1", "Language filter:", "Task filter:"):
            self.assertNotIn(value, text)
        self.assertNotIn("| Repeat |", text)
        self.assertNotIn("repeats", result["details"])
        self.assertNotIn("private model answer", text)
        self.assertNotIn("stream idle", text)
        self.assertNotIn("private raw response", text)
        self.assertEqual(result["performance"]["total_tokens"], 15)
        self.assertIn("| Reasoning share | 40.00% |", text)
        self.assertIn("| Observed reasoning time | 0.200 s (requests: 1/1) |", text)
        self.assertIn("| go-one | Failed | - | 2.40 | - | 5 | 40.00% |", text)
        self.assertLess(text.index("**Overall**"), text.index("| Coding |"))
        self.assertTrue(text.endswith("Dataset hash: `hash`\n"))

    def test_report_duration_uses_total_hours_and_keeps_precise_seconds(self):
        result = {"model": {"id": "fixture"}, "dataset": {"sha256": "hash"}, "scores": {}, "tasks": []}
        self.assertIn("Duration: `N/A`", report(result))
        result["performance"] = {"suite_duration_seconds": 3214.875}
        text = report(result)
        self.assertIn("Duration: `00:53:34`", text)
        self.assertIn("| Total duration | 3,214.875 s |", text)
        result["agent"] = "fixture"
        result["performance"]["suite_duration_seconds"] = 90061
        self.assertIn("Duration: `25:01:01`", report(result))

    def test_report_separates_unresolved_tasks_and_partial_metrics(self):
        tasks = [{"id": "code", "kind": "coding", "status": "Failed", "reason": "incorrect_output",
                  "execution": {"passed": 7, "total": 8, "cases": [{"expected": "hidden vector"}]},
                  "metrics": {"request_count": 2, "request_attempts": 3, "first_content_seconds": [None, 1.25]}},
                 {"id": "review", "kind": "review", "status": "Failed", "tp": 1, "fp": 0, "fn": 1},
                 {"id": "tool", "kind": "tool", "status": "Passed", "tool_metrics": {
                     "calls": 2, "correct_tool": 2, "correct_arguments": 1, "successful_calls": 1,
                     "invalid_calls": 1, "repeated_calls": 0, "task_completed": True}},
                 {"id": "error", "kind": "coding", "status": "Infrastructure Error", "reason": "docker_unavailable"},
                 {"id": "pending", "kind": "tool", "status": "Skipped"}]
        text = report({"model": {"id": "fixture"}, "dataset": {"sha256": "hash"}, "tasks": tasks,
                       "scores": score_groups(tasks), "details": score_details(tasks),
                       "performance": performance_totals(tasks)})
        failed, unresolved = text.split("## Unresolved Tasks")
        self.assertIn("| code | Incorrect output | 7/8 |", failed)
        self.assertIn("| review | Review mismatch | - |", failed)
        self.assertNotIn("Infrastructure Error", failed)
        self.assertNotIn("hidden vector", text)
        self.assertIn("| error | Infrastructure Error | Docker unavailable |", unresolved)
        self.assertIn("1 skipped or pending", unresolved)
        self.assertIn("| F1 | 66.67% |", text)
        self.assertIn("| Tasks evaluated | 1/2 |", text)
        self.assertIn("| Argument accuracy | 50.00% |", text)
        self.assertIn("1.25 s (requests: 1/2)", text)
        self.assertIn("| API attempts including retries | 3 |", text)

    def test_engineering_diagnostics_preserve_all_or_nothing_score(self):
        tasks = [{"kind": "test_generation", "status": "Failed", "mutation_metrics": {"total": 6, "killed": 5}},
                 {"kind": "coding", "language": "C", "status": "Compile Error",
                  "execution": {"passed": 0, "total": 4, "cases": []}},
                 {"kind": "coding", "language": "Go", "status": "Passed",
                  "execution": {"passed": 1, "total": 1, "cases": [{"status": "ok"}]}},
                 {"kind": "review", "status": "Failed", "tp": 2, "fp": 0, "fn": 0, "witnesses_correct": 1}]
        for task in tasks:
            task["metrics"] = {"request_attempts": 1, "completion_tokens": 100}
        self.assertEqual(score_groups(tasks)["overall"]["passed"], 1)
        rates = score_details(tasks)["engineering"]
        self.assertEqual(rates["compilation"], {"passed": 1, "total": 2})
        self.assertEqual(rates["runtime"], {"passed": 1, "total": 1})
        self.assertEqual(rates["cases"], {"passed": 1, "total": 5})
        self.assertEqual(rates["witnesses"], {"passed": 1, "total": 2})
        self.assertEqual(rates["mutants"], {"passed": 5, "total": 6})
        self.assertEqual(performance_totals(tasks)["completion_tokens_per_pass"], 400)
        tasks[0]["metrics"]["completion_tokens"] = None
        self.assertNotIn("completion_tokens_per_pass", performance_totals(tasks))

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

    def test_stream_idle_uses_one_peak_per_measured_request_and_nearest_rank(self):
        tasks = [{"metrics": {"request_count": 2, "max_stream_idle_seconds": [19, None]}},
                 {"metrics": {"request_count": 19, "max_stream_idle_seconds": list(range(19))}}]
        totals = performance_totals(tasks)
        text = report({"model": {"id": "test"}, "dataset": {"sha256": "hash"}, "scores": {}, "tasks": [],
                       "performance": totals})
        self.assertIn("| Avg. stream idle | 9.500 s (requests: 20/21) |", text)
        self.assertIn("| P95 stream idle | 18.000 s (requests: 20/21) |", text)
        self.assertIn("| Max stream idle | 19.000 s (requests: 20/21) |", text)
        self.assertEqual(performance_totals(tasks[:1])["p95_stream_idle_seconds"], 19)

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

    def test_report_shows_last_interrupted_response_progress(self):
        failure = {"http_status": 200, "bytes_received": 1500, "first_token_seconds": 4.2, "last_data_seconds": 6.1}
        task = {"id": "test", "kind": "coding", "status": "API Error", "reason": "stream_idle_timeout",
                "requests": [{"failed_attempts": [{"http_status": 502}, failure]}]}
        text = report({"model": {"id": "test"}, "dataset": {"sha256": "hash"}, "scores": {}, "tasks": [task]})
        self.assertIn("Stream idle timeout (HTTP 200); 1,500 bytes received", text)
        self.assertIn("first token at 4.20s; last data at 6.10s", text)

    def test_report_includes_safe_upstream_error_and_stream_context(self):
        failure = {"http_status": 200, "bytes_received": 500, "first_token_seconds": 0.5, "last_data_seconds": 3,
                   "request_id": "req-abc", "stream_events_received": 4, "last_event_type": "error",
                   "upstream_error": {"type": "server_error", "code": "upstream_timeout",
                                      "message": "busy | <tag> ![test](https://example.org)"}}
        task = {"id": "test", "kind": "coding", "status": "API Error", "reason": "model_error",
                "requests": [{"failed_attempts": [failure]}]}
        text = report({"model": {"id": "test"}, "dataset": {"sha256": "hash"}, "scores": {}, "tasks": [task]})
        self.assertIn("SSE events: 4; last event: error; request ID: req-abc", text)
        self.assertIn(r"type: server_error; code: upstream_timeout; message: busy \| &lt;tag&gt;", text)
        self.assertNotIn("![test]", text)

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
        self.assertNotIn("## Failed Tasks", text)
        self.assertIn("## Unresolved Tasks", text)
        self.assertIn("Status: **Incomplete**", text)
        self.assertIn("Run mode: `full`", text)
