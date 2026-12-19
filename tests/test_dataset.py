"""Validate the published dataset and execute only its trusted reference artifacts."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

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

    def test_trusted_references_and_mutants(self):
        # These are repository-authored programs, not model-generated submissions.
        for task in self.tasks:
            if task["kind"] != "coding":
                continue
            with self.subTest(task=task["id"]):
                commands = [task["run"]]
                if task["compile"]:
                    commands.append(task["compile"])
                missing = [argv[0] for argv in commands
                           if not argv[0].startswith("{") and not shutil.which(argv[0])]
                if missing:
                    self.skipTest("missing toolchain: " + ", ".join(missing))
                cases = load_json(ROOT / task["vectors"])["cases"]
                with tempfile.TemporaryDirectory() as tmp:
                    for role in ("reference", "mutant"):
                        substitutions = {"source": str(ROOT / task[role]),
                                         "artifact": str(Path(tmp) / role), "workspace": tmp}
                        def expand(argv):
                            return [part.format(**substitutions) for part in argv]
                        if task["compile"]:
                            compiled = subprocess.run(expand(task["compile"]), cwd=tmp,
                                                      capture_output=True, timeout=60)
                            self.assertEqual(compiled.returncode, 0, compiled.stderr.decode(errors="replace"))
                        matches = []
                        for case in cases:
                            result = subprocess.run(expand(task["run"]), cwd=tmp,
                                                    input=case["input"].encode(), capture_output=True,
                                                    timeout=task["limits"]["time_seconds"])
                            matches.append(result.returncode == 0 and
                                           result.stdout == case["expected"].encode())
                        if role == "reference":
                            self.assertTrue(all(matches), task["id"] + " reference fails vectors")
                        else:
                            self.assertFalse(all(matches), task["id"] + " mutant survives vectors")


if __name__ == "__main__":
    unittest.main()
