import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llm_coding_bench.cli import _sandbox
from llm_coding_bench.sandbox import CaseResult, SandboxResult


class SandboxIntegrationTests(unittest.TestCase):
    def test_sandbox_results_use_host_expected_values(self):
        root = Path.cwd()
        manifest = json.loads((root / "benchmarks/manifest.json").read_text())
        task = next(t for t in manifest["tasks"] if t["id"] == "python-clamp-sum")
        vectors = json.loads((root / task["vectors"]).read_text())["cases"]
        seen = {}

        def run_candidate(source, language, cases, **kwargs):
            seen.update(cases=cases, kwargs=kwargs)
            return SandboxResult("ok", tuple(CaseResult("ok", v["expected"]) for v in vectors))

        with patch("llm_coding_bench.sandbox.run_candidate", side_effect=run_candidate):
            result = _sandbox(task, "source", root / "benchmarks", {"image_path": "image", "image_sha256": "a" * 64})
        self.assertEqual(result["status"], "Passed")
        self.assertEqual(seen["cases"], [v["input"] for v in vectors])
        self.assertEqual(seen["kwargs"]["memory_mib"], task["limits"]["memory_mb"])
        self.assertEqual(seen["kwargs"]["case_timeout_seconds"], task["limits"]["time_seconds"])

    def test_uses_selected_dataset_not_working_tree(self):
        root = Path.cwd()
        manifest = json.loads((root / "benchmarks/manifest.json").read_text())
        task = next(t for t in manifest["tasks"] if t["id"] == "python-clamp-sum")
        with tempfile.TemporaryDirectory() as temp:
            dataset = Path(temp)
            path = dataset / "python_clamp/vectors.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"cases": [{"input": "selected", "expected": "selected-output"}]}))
            with patch("llm_coding_bench.sandbox.run_candidate",
                       return_value=SandboxResult("ok", (CaseResult("ok", "selected-output"),))) as run:
                result = _sandbox(task, "source", dataset, {"image_path": "image", "image_sha256": "a" * 64})
            self.assertEqual(result["status"], "Passed")
            self.assertEqual(run.call_args.args[2], ["selected"])
            task = dict(task, vectors="benchmarks/../../outside.json")
            self.assertEqual(_sandbox(task, "source", dataset, {"image_path": "image", "image_sha256": "a" * 64})["reason"], "invalid_dataset_asset")

    def test_sandbox_infrastructure_timeout_is_not_model_failure(self):
        root = Path.cwd()
        manifest = json.loads((root / "benchmarks/manifest.json").read_text())
        task = next(t for t in manifest["tasks"] if t["kind"] == "coding")
        with patch("llm_coding_bench.sandbox.run_candidate", return_value=SandboxResult("timeout", error="guest did not start")):
            result = _sandbox(task, "source", root / "benchmarks", {"image_path": "image", "image_sha256": "a" * 64})
        self.assertEqual(result["status"], "Infrastructure Error")
