"""Exercise the versioned tool scenarios through the real conversation scorer."""

import json
import unittest
from pathlib import Path

from llm_coding_bench.runner import SYSTEM_PROMPT, execute_task

TASKS = json.loads((Path(__file__).resolve().parents[1] / "benchmarks/tools/tasks.json").read_text(encoding="utf-8"))


def replay(task, rounds, finish, choices=None):
    fixtures = {step["id"]: step for step in task["tool"]["fixtures"]}
    if choices:
        fixtures.update(choices)
    replies = []
    expected = []
    for index, group in enumerate(rounds):
        calls = []
        for pos, step_id in enumerate(group):
            fixture = fixtures[step_id]
            call_id = f"{index}-{pos}"
            function = {"name": fixture["name"], "arguments": json.dumps(fixture["arguments"])}
            calls.append({"id": call_id, "type": "function", "function": function})
            expected.append((call_id, fixture["result"]))
        replies.append({"role": "assistant", "content": None, "tool_calls": calls})
    replies.append({"role": "assistant", "content": json.dumps(finish)})
    messages = iter(replies)

    def request(base_url, key, payload, timeout, retries):
        return {"response": {"choices": [{"message": next(messages)}]}, "duration_seconds": 0.1,
                "first_content_seconds": None, "attempts": 1}

    result = execute_task(task, {"model": "test", "api_key": "", "base_url": ""}, request=request)
    return result, expected


class ToolDatasetTests(unittest.TestCase):
    def test_schemas_and_call_dependencies(self):
        scenarios = [task["tool"]["scenario"] for task in TASKS]
        self.assertCountEqual(scenarios, ["basic", "code_search", "dependencies", "recovery", "repair"] * 2)
        types = {"integer": int, "boolean": bool, "string": str, "object": dict, "array": list}
        for task in TASKS:
            with self.subTest(task=task["id"]):
                tool = task["tool"]
                schemas = {s["function"]["name"]: s["function"]["parameters"] for s in tool["schemas"]}
                self.assertEqual(len(schemas), len(tool["schemas"]))
                ids = {step["id"] for step in tool["fixtures"]}
                self.assertEqual(len(ids), len(tool["fixtures"]))
                self.assertEqual(len(ids), tool["max_calls"])
                self.assertCountEqual([key for group in tool["reference_transcript"] for key in group], ids)
                for step in tool["fixtures"]:
                    self.assertTrue(set(step["requires"]) <= ids - {step["id"]})
                    for option in [step, *step.get("alternatives", [])]:
                        schema = schemas[option["name"]]
                        args = option["arguments"]
                        self.assertTrue(set(schema["required"]) <= args.keys() <= schema["properties"].keys())
                        for key, value in args.items():
                            spec = schema["properties"][key]
                            self.assertIs(type(value), types[spec["type"]])
                            if "enum" in spec:
                                self.assertIn(value, spec["enum"])
                            if "minimum" in spec:
                                self.assertGreaterEqual(value, spec["minimum"])
                            if "maximum" in spec:
                                self.assertLessEqual(value, spec["maximum"])

    def assert_valid(self, task, rounds, choices=None):
        tool = task["tool"]
        result, expected = replay(task, rounds, tool["finish"], choices)
        self.assertEqual(result["status"], "Passed", result.get("reason"))
        self.assertTrue(result["tool_metrics"]["task_completed"])
        self.assertEqual(result["metrics"]["request_count"], len(rounds) + 1)
        self.assertEqual(result["conversation"][:2], [{"role": "system", "content": SYSTEM_PROMPT},
                                                       {"role": "user", "content": task["prompt"]}])
        returned = [(m["tool_call_id"], json.loads(m["content"])) for m in result["conversation"] if m["role"] == "tool"]
        self.assertEqual(returned, expected)
        errors = sum("error" in data for _, data in expected)
        self.assertEqual(result["tool_metrics"]["successful_calls"], len(expected) - errors)

    def test_all_reference_paths_and_equivalent_calls(self):
        for task in TASKS:
            with self.subTest(task=task["id"]):
                tool = task["tool"]
                rounds = tool["reference_transcript"]
                self.assert_valid(task, rounds)
                if any(len(batch) > 1 for batch in rounds):
                    self.assert_valid(task, [list(reversed(group)) for group in rounds])
                for step in tool["fixtures"]:
                    for alternative in step.get("alternatives", []):
                        self.assert_valid(task, rounds, {step["id"]: alternative})

    def test_independent_steps_allow_serial_or_batched_calls(self):
        for task in TASKS:
            steps = task["tool"]["fixtures"]
            independent = [s["id"] for s in steps if not s["requires"] and "parallel" not in s]
            if len(independent) < 2:
                continue
            rest = [[key for key in group if key not in independent]
                    for group in task["tool"]["reference_transcript"]]
            rest = [group for group in rest if group]
            self.assert_valid(task, [independent, *rest])
            self.assert_valid(task, [[key] for key in reversed(independent)] + rest)
            return
        self.fail("No task exercises independent optional batching")

    def test_faulty_paths_and_inconsistent_or_premature_answers(self):
        for task in TASKS:
            with self.subTest(task=task["id"]):
                tool = task["tool"]
                self.assertGreaterEqual(len(tool["faulty_transcripts"]), 2)
                for faulty in tool["faulty_transcripts"]:
                    result, _ = replay(task, faulty["rounds"], faulty["finish"])
                    self.assertEqual(result["status"], "Failed", faulty["description"])
                for rounds, finish in ((tool["reference_transcript"][:-1], tool["finish"]),
                                       (tool["reference_transcript"], {})):
                    result, _ = replay(task, rounds, finish)
                    self.assertEqual(result["reason"], "incorrect_tool_result")
