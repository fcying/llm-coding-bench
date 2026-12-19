"""Validate the dataset; exercise its fixtures only in Docker."""

import json
import os
import unittest
from pathlib import Path

from llm_coding_bench.cli import load_dataset
from llm_coding_bench.sandbox import ensure_image, run_candidate
from llm_coding_bench.scoring import output_matches

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "benchmarks" / "manifest.json"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


class DatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = load_json(MANIFEST)
        cls.tasks = cls.manifest["tasks"]

    def test_manifest_metadata_and_coverage(self):
        self.assertTrue(self.manifest["version"])
        self.assertEqual(len({task["id"] for task in self.tasks}), len(self.tasks))
        language_tasks = [task for task in self.tasks if task["kind"] != "tool"]
        self.assertEqual({task["language"] for task in language_tasks},
                         {"Go", "C", "Python", "Bash", "TypeScript"})
        self.assertEqual(len(language_tasks), 5)
        self.assertEqual(sum(task["kind"] == "review" for task in language_tasks), 1)
        self.assertEqual(sum(task["kind"] == "tool" for task in self.tasks), 1)
        self.assertTrue({"code_generation", "bugfix", "review", "instruction_following"}
                        <= {task["category"] for task in self.tasks})
        for task in self.tasks:
            with self.subTest(task=task["id"]):
                for field in ("id", "version", "language", "category", "difficulty", "prompt", "kind"):
                    self.assertIsInstance(task[field], str)
                    self.assertTrue(task[field].strip())
                self.assertIn(task["kind"], {"coding", "review", "tool"})
                self.assertGreater(task["limits"]["output_bytes"], 0)
                if task["kind"] == "coding":
                    self.assertGreater(task["limits"]["time_seconds"], 0)
                    self.assertGreater(task["limits"]["memory_mb"], 0)
                    self.assertEqual(Path(task["source_file"]).name, task["source_file"])
                    for field in ("reference", "mutant", "vectors"):
                        path = (ROOT / task[field]).resolve()
                        self.assertTrue(path.is_relative_to(ROOT / "benchmarks"))
                        self.assertTrue(path.is_file())
                    self.assertTrue(task["run"])
                    vectors = load_json(ROOT / task["vectors"])["cases"]
                    self.assertTrue(vectors)
                    for vector in vectors:
                        self.assertEqual(set(vector), {"input", "expected"})
                        self.assertIsInstance(vector["input"], str)
                        self.assertIsInstance(vector["expected"], str)

    def test_review_and_tool_contracts(self):
        review = next(t["review"] for t in self.tasks if t["kind"] == "review")
        candidate_ids = [candidate["id"] for candidate in review["candidates"]]
        self.assertEqual(len(candidate_ids), len(set(candidate_ids)))
        self.assertTrue(set(review["answer_ids"]) <= set(candidate_ids))
        self.assertEqual(review["scoring"]["method"], "exact_set")
        tool = next(t["tool"] for t in self.tasks if t["kind"] == "tool")
        schemas = {s["function"]["name"]: s["function"] for s in tool["schemas"]}
        self.assertEqual(len(schemas), len(tool["schemas"]))
        self.assertEqual(len(tool["expected_calls"]), tool["scoring"]["max_calls"])
        for call in tool["expected_calls"]:
            self.assertIn(call["name"], schemas)
            schema = schemas[call["name"]]["parameters"]
            self.assertEqual(set(call["arguments"]), set(schema["required"]))
            matches = [f for f in tool["fixtures"] if f["name"] == call["name"]
                       and f["arguments"] == call["arguments"]]
            self.assertEqual(len(matches), 1)
            self.assertIsInstance(matches[0]["result"], dict)
        self.assertEqual(tool["scoring"]["method"], "exact_sequence_and_finish")
        self.assertEqual(set(tool["finish"]), {"sku", "in_stock", "shipping_cents"})

    @unittest.skipUnless(os.environ.get("LCB_DOCKER_FULL") == "1", "Full Docker fixture validation is opt-in")
    def test_all_references_and_mutants_in_docker(self):
        _, tasks = load_dataset(ROOT / "benchmarks")
        image = ensure_image()
        for task in tasks:
            if task["kind"] != "coding":
                continue
            with self.subTest(task=task["id"]):
                print("Docker fixture:", task["id"], flush=True)
                cases = load_json(ROOT / task["vectors"])["cases"]
                options = {"image_id": image["image_id"], "memory_mib": task["limits"]["memory_mb"],
                           "case_timeout_seconds": task["limits"]["time_seconds"]}
                source = (ROOT / task["reference"]).read_text(encoding="utf-8")
                reference = run_candidate(source, task["language"].lower(),
                                          [case["input"] for case in cases], **options)
                self.assertEqual(reference.status, "ok", str(reference))
                self.assertEqual(len(reference.cases), len(cases))
                for actual, expected in zip(reference.cases, cases):
                    self.assertTrue(output_matches(actual.stdout, expected["expected"], task.get("comparison", "exact")), task["id"])
                source = (ROOT / task["mutant"]).read_text(encoding="utf-8")
                caught = False
                for case in sorted(cases, key=lambda item: not bool(item["input"])):
                    mutant = run_candidate(source, task["language"].lower(), [case["input"]], **options)
                    self.assertNotIn(mutant.status, {"sandbox_error", "compile_error", "compile_timeout"}, str(mutant))
                    caught = mutant.status != "ok" or len(mutant.cases) != 1
                    if not caught:
                        caught = not output_matches(mutant.cases[0].stdout, case["expected"], task.get("comparison", "exact"))
                    if caught:
                        break
                self.assertTrue(caught, task["id"] + " mutant survives all vectors")


if __name__ == "__main__":
    unittest.main()
