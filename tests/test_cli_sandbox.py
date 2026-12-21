"""CLI mapping of container results to task status and saved evidence."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from llm_coding_bench.cli import _sandbox, load_dataset
from llm_coding_bench.runner import execute_task
from llm_coding_bench.sandbox import CaseResult, SandboxResult

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "benchmarks"


class SandboxScoringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, tasks = load_dataset(DATASET)
        cls.task = next(task for task in tasks if task["id"] == "python-log-level")
        cls.vectors = json.loads((ROOT / cls.task["vectors"]).read_text(encoding="utf-8"))["cases"]

    def test_regression_vectors_are_data_not_executable_source(self):
        _, tasks = load_dataset(DATASET)
        for task in tasks:
            if task["kind"] != "test_generation":
                continue
            spec = task["test_generation"]
            first = spec["answer"]["cases"][0]
            answer = json.dumps({"cases": [first]})
            value = first["expected"]
            correct = [value, value]
            faulty = [value + 1] * len(spec["mutants"])
            for row, reason in ((correct + faulty, None), (correct + [value] + faulty[1:], "surviving_mutants"),
                                (faulty + correct, "incorrect_test_expectation"),
                                ([value, value + 1] + faulty, "invalid_test_harness"), ([], "invalid_test_harness")):
                output = " ".join(map(str, row)) + "\n"
                outcome = SandboxResult("ok", (CaseResult("ok", output),))
                with self.subTest(task=task["id"], reason=reason), patch(
                        "llm_coding_bench.cli.run_candidate", return_value=outcome) as run:
                    result = self.submit(task, answer)
                    self.assertEqual(result["reason"], reason)
                    self.assertEqual(run.call_args.args[0], (ROOT / spec["harness"]).read_text(encoding="utf-8"))
                    self.assertEqual(run.call_args.args[2], [" ".join(map(str, first["args"])) + "\n"])
                    if reason == "invalid_test_harness":
                        self.assertEqual(result["status"], "Infrastructure Error")
                    elif reason == "incorrect_test_expectation":
                        self.assertEqual(result["mutation_metrics"]["killed"], 0)

    def submit(self, task, content):
        def request(*args):
            return {"response": {"choices": [{"message": {"content": content}}]},
                    "duration_seconds": 0.1, "attempts": 1, "first_content_seconds": None}

        return execute_task(task, {"model": "fixture", "base_url": "", "api_key": ""},
                            lambda t, answer: _sandbox(t, answer, DATASET, "fixture"), request=request)

    def test_invalid_structured_answers_never_reach_sandbox(self):
        _, tasks = load_dataset(DATASET)
        with patch("llm_coding_bench.cli.run_candidate") as run:
            for task in tasks:
                if "project" in task:
                    files = task["project"]["files"]
                    for data in ({}, dict(files, extra="code"), {"../outside": "code"},
                                 dict.fromkeys(files, False), dict.fromkeys(files, "")):
                        self.assertEqual(self.submit(task, json.dumps(data))["reason"], "invalid_project_files")
                if "test_generation" in task:
                    spec = task["test_generation"]
                    case = spec["answer"]["cases"][0]
                    valid = case["args"]
                    for cases in ([], [case, case], [dict(case, expected=True)], [dict(case, args=valid[1:])],
                                  [dict(case, args=[False, *valid[1:]])], [dict(case, expected=0.0)],
                                  [dict(case, args=[spec["bounds"][0][1] + 1, *valid[1:]])],
                                  [dict(case, extra=1)], [case] * (spec["max_cases"] + 1)):
                        result = self.submit(task, json.dumps({"cases": cases}))
                        self.assertEqual(result["reason"], "invalid_test_cases")
            run.assert_not_called()

    def test_compile_timeout_is_model_failure_with_input_and_logs(self):
        outcome = SandboxResult("compile_timeout", compile_stderr="compiler stuck", compile_duration_seconds=1.0)
        with patch("llm_coding_bench.cli.run_candidate", return_value=outcome):
            result = _sandbox(self.task, "source", DATASET, "sha256:" + "a" * 64)
        self.assertEqual(result["status"], "Compile Timeout")
        self.assertEqual(result["execution"]["failed_input"], self.vectors[0]["input"])
        self.assertEqual(result["execution"]["failed_expected"], self.vectors[0]["expected"])
        self.assertEqual(result["execution"]["compile_stderr"], "compiler stuck")

    def test_runtime_error_retains_expected_actual_and_stderr(self):
        case = CaseResult("runtime_error", "incorrect", "trace", 0.1, None)
        outcome = SandboxResult("runtime_error", (case,))
        with patch("llm_coding_bench.cli.run_candidate", return_value=outcome):
            result = _sandbox(self.task, "source", DATASET, "sha256:" + "a" * 64)
        self.assertEqual(result["status"], "Runtime Error")
        evidence = result["execution"]["cases"][0]
        self.assertEqual(evidence["input"], self.vectors[0]["input"])
        self.assertEqual(evidence["expected"], self.vectors[0]["expected"])
        self.assertEqual(evidence["stdout"], "incorrect")
        self.assertEqual(evidence["stderr"], "trace")

    def test_infrastructure_failure_is_unresolved(self):
        with patch("llm_coding_bench.cli.run_candidate", return_value=SandboxResult("sandbox_error", error="daemon")):
            result = _sandbox(self.task, "source", DATASET, "sha256:" + "a" * 64)
        self.assertEqual(result["status"], "Infrastructure Error")
