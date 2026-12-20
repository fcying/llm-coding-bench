"""CLI mapping of container results to task status and saved evidence."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from llm_coding_bench.cli import _sandbox, load_dataset
from llm_coding_bench.sandbox import CaseResult, SandboxResult

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "benchmarks"


class SandboxScoringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, tasks = load_dataset(DATASET)
        cls.task = next(task for task in tasks if task["id"] == "python-log-level")
        cls.vectors = json.loads((ROOT / cls.task["vectors"]).read_text(encoding="utf-8"))["cases"]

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
