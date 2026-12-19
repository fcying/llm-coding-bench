import json
import tempfile
import unittest
from pathlib import Path

from llm_coding_bench.results import dataset_hash, report, score_groups, write_json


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
            (path / "link").symlink_to(path / "b")
            with self.assertRaises(ValueError):
                dataset_hash(path)

    def test_results_are_atomic_and_incomplete(self):
        tasks = [{"kind": "coding", "status": "Passed"}, {"kind": "tool", "status": "Unsupported"}]
        scores = score_groups(tasks)
        self.assertIsNone(scores["overall"]["percent"])
        result = {"model": {"id": "example"}, "dataset": {"sha256": "hash"}, "scores": scores}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "results" / "run.json"
            write_json(path, result)
            self.assertEqual(json.loads(path.read_text()), result)
        self.assertIn("Incomplete", report(result))
