"""Dataset structure and deterministic tool dialogue contract."""

import json
import unittest
from collections import Counter
from pathlib import Path

from llm_coding_bench.cli import load_dataset, select_tasks
from llm_coding_bench.runner import execute_task

ROOT = Path(__file__).resolve().parents[1]
CONNECTION = {"base_url": "http://localhost", "model": "fixture", "api_key": "key"}


def transcript_request(transcript):
    messages = []
    for index, group in enumerate(transcript["rounds"]):
        calls = []
        for position, item in enumerate(group):
            calls.append({"id": f"{index}-{position}", "type": "function", "function": {
                "name": item["name"], "arguments": json.dumps(item["arguments"])}})
        messages.append({"role": "assistant", "content": None, "tool_calls": calls})
    messages.append({"role": "assistant", "content": json.dumps(transcript["finish"])})
    replies = iter(messages)

    def request(base_url, key, payload, timeout, retries, **kwargs):
        message = next(replies)
        return {"response": {"choices": [{"message": message}]},
                "raw_response": json.dumps(message), "duration_seconds": 0.1,
                "first_content_seconds": None, "attempts": 1}
    return request


class Phase3DatasetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest, cls.tasks = load_dataset(ROOT / "benchmarks")

    def test_distribution_and_fixed_suites(self):
        self.assertEqual(len(self.tasks), 60)
        self.assertEqual(len({task["id"] for task in self.tasks}), 60)
        for language in ("Go", "C", "Python", "Bash", "TypeScript"):
            tasks = [task for task in self.tasks if task["language"] == language]
            self.assertEqual(len(tasks), 10, language)
            self.assertEqual(Counter(task["category"] for task in tasks),
                             {"code_generation": 3, "bugfix": 3, "review": 2, "instruction_following": 2})
            self.assertEqual(Counter(task["difficulty"] for task in tasks), {"easy": 2, "medium": 5, "hard": 3})
        tools = [task for task in self.tasks if task["kind"] == "tool"]
        self.assertEqual(len(tools), 10)
        self.assertEqual(Counter(task["difficulty"] for task in tools), {"easy": 2, "medium": 5, "hard": 3})
        self.assertEqual(len(select_tasks(self.manifest, self.tasks, "smoke")), 6)
        self.assertEqual(len(select_tasks(self.manifest, self.tasks, "quick")), 13)
        self.assertEqual(len(select_tasks(self.manifest, self.tasks, "full", language="go")), 10)
        self.assertEqual(len(select_tasks(self.manifest, self.tasks, "full", category="review")), 10)
        with self.assertRaises(ValueError):
            select_tasks(self.manifest, self.tasks, "smoke", task_ids=["not-a-task"])

    def test_coding_fixtures_and_review_ids(self):
        for task in self.tasks:
            with self.subTest(task=task["id"]):
                self.assertTrue(task["version"] and task["prompt"] and task["difficulty"])
                if task["kind"] == "coding":
                    self.assertTrue((ROOT / task["reference"]).is_file())
                    self.assertTrue((ROOT / task["mutant"]).is_file())
                    vectors = json.loads((ROOT / task["vectors"]).read_text())["cases"]
                    self.assertTrue(vectors)
                    self.assertTrue(any(case["input"] == "" and case["expected"] == "" for case in vectors))
                    self.assertTrue(all(isinstance(case["input"], str) and isinstance(case["expected"], str) for case in vectors))
                elif task["kind"] == "review":
                    review = task["review"]
                    candidates = [candidate["id"] for candidate in review["candidates"]]
                    self.assertEqual(len(candidates), len(set(candidates)))
                    self.assertTrue(set(review["answer_ids"]) <= set(candidates))

    def test_reference_and_faulty_tool_transcripts(self):
        for task in self.tasks:
            if task["kind"] != "tool" or "rounds" not in task["tool"]:
                continue
            with self.subTest(task=task["id"]):
                tool = task["tool"]
                reference = tool["reference_transcript"]
                self.assertEqual(reference["rounds"], tool["rounds"])
                self.assertEqual(reference["finish"], tool["finish"])
                result = execute_task(task, CONNECTION, request=transcript_request(reference))
                self.assertEqual(result["status"], "Passed", result)
                self.assertTrue(tool["faulty_transcripts"])
                for faulty in tool["faulty_transcripts"]:
                    result = execute_task(task, CONNECTION, request=transcript_request(faulty))
                    self.assertEqual(result["status"], "Failed", (task["id"], faulty, result))

    def test_parallel_calls_accept_either_order(self):
        task = next(task for task in self.tasks if task["id"] == "tool-p3-balances-parallel")
        ref = task["tool"]["reference_transcript"]
        reversed_calls = {"rounds": [list(reversed(ref["rounds"][0]))], "finish": ref["finish"]}
        result = execute_task(task, CONNECTION, request=transcript_request(reversed_calls))
        self.assertEqual(result["status"], "Passed", result)
        self.assertEqual(result["tool_metrics"]["correct_arguments"], 2)
