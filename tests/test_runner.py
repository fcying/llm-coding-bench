import json
import unittest
from pathlib import Path

from llm_coding_bench.runner import execute_task


MANIFEST = json.loads(Path("benchmarks/manifest.json").read_text())
TOOL = next(t for t in MANIFEST["tasks"] if t["kind"] == "tool")
REVIEW = next(t for t in MANIFEST["tasks"] if t["kind"] == "review")
CONNECTION = {"base_url": "http://localhost", "model": "test", "api_key": "key"}


def fake_request(messages):
    replies = iter(messages)

    def request(base_url, key, payload, timeout, retries):
        message = next(replies)
        return {"response": {"choices": [{"message": message}]}, "raw_response": json.dumps(message),
                "duration_seconds": 0.1, "first_content_seconds": None, "attempts": 1}
    return request


def call(name, arguments, id):
    return {"role": "assistant", "content": None, "tool_calls": [{"id": id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}]}


class RunnerTests(unittest.TestCase):
    def test_tool_dialogue_uses_returned_data(self):
        replies = [call("get_inventory", {"sku": "MUG-7"}, "1"),
                   call("quote_shipping", {"weight_grams": 350, "country": "US"}, "2"),
                   {"role": "assistant", "content": json.dumps(TOOL["tool"]["finish"])}]
        result = execute_task(TOOL, CONNECTION, request=fake_request(replies))
        self.assertEqual(result["status"], "Passed")
        self.assertEqual(len(result["tool_calls"]), 2)
        self.assertEqual(len(result["responses"]), 3)

    def test_tool_wrong_argument_type_and_final_early_fail(self):
        replies = [call("get_inventory", {"sku": "MUG-7"}, "1"),
                   call("quote_shipping", {"weight_grams": True, "country": "US"}, "2")]
        self.assertEqual(execute_task(TOOL, CONNECTION, request=fake_request(replies))["status"], "Failed")
        self.assertEqual(execute_task(TOOL, CONNECTION, request=fake_request([
            {"role": "assistant", "content": json.dumps(TOOL["tool"]["finish"])}]))["status"], "Failed")

    def test_declared_tool_capabilities_are_unsupported_not_model_failures(self):
        tasks = json.loads(Path("benchmarks/phase3_tools/tasks.json").read_text())
        parallel = next(item for item in tasks if item["id"] == "tool-p3-balances-parallel")
        connection = dict(CONNECTION, capabilities={"parallel_tool_calls": False})
        result = execute_task(parallel, connection, request=fake_request([]))
        self.assertEqual(result["status"], "Unsupported")
        self.assertEqual(result["reason"], "declared_parallel_tool_calls_unsupported")
        connection = dict(CONNECTION, capabilities={"tool_calling": False})
        result = execute_task(TOOL, connection, request=fake_request([]))
        self.assertEqual(result["status"], "Unsupported")
        self.assertEqual(result["reason"], "declared_tool_calling_unsupported")

    def test_parallel_invalid_json_counts_all_calls(self):
        tasks = json.loads(Path("benchmarks/phase3_tools/tasks.json").read_text())
        task = next(item for item in tasks if item["id"] == "tool-p3-balances-parallel")
        fixture = task["tool"]["rounds"][0]
        calls = [{"id": str(index), "type": "function", "function": {
            "name": item["name"], "arguments": json.dumps(item["arguments"])}}
                 for index, item in enumerate(fixture)]
        calls[0]["function"]["arguments"] = '[' * 65 + '0' + ']' * 65
        response = {"role": "assistant", "tool_calls": calls}
        result = execute_task(task, CONNECTION, request=fake_request([response]))
        self.assertEqual(result["status"], "Failed")
        self.assertEqual(result["reason"], "invalid_tool_call")
        self.assertEqual(result["tool_metrics"]["calls"], 2)
        self.assertEqual(result["tool_metrics"]["invalid_calls"], 1)
        self.assertEqual(result["tool_metrics"]["correct_arguments"], 1)

    def test_review_and_missing_sandbox(self):
        response = {"role": "assistant", "content": '{"selected_ids":["A"]}'}
        self.assertEqual(execute_task(REVIEW, CONNECTION, request=fake_request([response]))["status"], "Passed")
        coding = next(t for t in MANIFEST["tasks"] if t["kind"] == "coding")
        result = execute_task(coding, CONNECTION, request=fake_request([{"content": "source"}]))
        self.assertEqual((result["status"], result["reason"]), ("Infrastructure Error", "sandbox_unavailable"))
