import json
import unittest
from pathlib import Path
from unittest.mock import patch

from llm_coding_bench.api import APIError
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

    def test_capability_config_does_not_short_circuit(self):
        connection = dict(CONNECTION, capabilities={"tool_calling": False})
        result = execute_task(TOOL, connection, request=fake_request([
            {"role": "assistant", "content": json.dumps(TOOL["tool"]["finish"])}]))
        self.assertEqual(result["status"], "Failed")
        self.assertEqual(result["reason"], "incorrect_tool_result")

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

    def test_payload_and_fenced_source(self):
        coding = next(t for t in MANIFEST["tasks"] if t["kind"] == "coding")
        seen = []
        def request(base_url, key, payload, timeout, retries):
            seen.append((payload, timeout, retries))
            return {"response": {"choices": [{"message": {"content": "```python\nprint(1)\n```"},
                                              "finish_reason": "stop"}]},
                    "raw_response": "raw", "duration_seconds": 2, "first_token_seconds": 0.2,
                    "first_content_seconds": 0.4, "attempts": 2}
        connection = dict(CONNECTION, parameters={"temperature": 0}, timeout=8)
        result = execute_task(coding, connection, lambda task, source: {"status": "Passed", "reason": None},
                              request=request)
        self.assertEqual(set(seen[0][0]), {"model", "messages", "stream", "stream_options"})
        self.assertTrue(seen[0][0]["stream"])
        self.assertEqual(seen[0][0]["stream_options"], {"include_usage": True})
        self.assertGreater(seen[0][1], 0)
        self.assertLessEqual(seen[0][1], 8)
        self.assertEqual(seen[0][2], 2)
        self.assertEqual(result["candidate_source"], "print(1)")
        self.assertEqual(result["raw_answer"], "```python\nprint(1)\n```")
        self.assertEqual(result["responses"][0]["raw"], "raw")
        self.assertEqual(result["metrics"]["request_attempts"], 2)
        self.assertIsNone(result["metrics"]["prompt_tokens"])

    def test_ambiguous_fences_rejected_without_sandbox(self):
        coding = next(t for t in MANIFEST["tasks"] if t["kind"] == "coding")
        for content in ("```python\npass", "```\na\n```\n```\nb\n```"):
            result = execute_task(coding, CONNECTION, request=fake_request([{"content": content}]))
            self.assertEqual(result["reason"], "ambiguous_markdown_fences")
            self.assertEqual(result["raw_answer"], content)

    def test_direct_source_with_inline_backticks_is_unchanged(self):
        coding = next(t for t in MANIFEST["tasks"] if t["kind"] == "coding")
        source = 'print("```")\n'
        result = execute_task(coding, CONNECTION, request=fake_request([{"content": source}]))
        self.assertEqual(result["candidate_source"], source)
        self.assertEqual(result["reason"], "sandbox_unavailable")

    def test_single_fence_with_prose_and_truncated_artifact(self):
        coding = next(t for t in MANIFEST["tasks"] if t["kind"] == "coding")
        content = "Here is the code:\n```python\nprint(1)\n```\nEnd."
        result = execute_task(coding, CONNECTION, request=fake_request([{"content": content}]))
        self.assertEqual(result["candidate_source"], "print(1)")
        self.assertEqual(result["raw_answer"], content)
        def request(base_url, key, payload, timeout, retries):
            return {"response": {"choices": [{"message": {"content": content}, "finish_reason": "length"}]},
                    "raw_response": "raw", "duration_seconds": 1, "first_content_seconds": None,
                    "attempts": 1}
        result = execute_task(coding, CONNECTION, request=request)
        self.assertEqual(result["status"], "Truncated Response")
        self.assertEqual(result["candidate_source"], "print(1)")
        self.assertEqual(result["raw_answer"], content)

    def test_finish_reasons_and_malformed_choices(self):
        coding = next(t for t in MANIFEST["tasks"] if t["kind"] == "coding")
        for reason, expected in (("length", "Truncated Response"), ("content_filter", "Failed"),
                                 ("other", "Failed"), ("tool_calls", "Failed")):
            def request(base_url, key, payload, timeout, retries):
                return {"response": {"choices": [{"message": {"content": "partial"}, "finish_reason": reason}]},
                        "raw_response": "raw", "duration_seconds": 1, "first_content_seconds": None,
                        "attempts": 1}
            result = execute_task(coding, CONNECTION, request=request)
            self.assertEqual(result["status"], expected)
            self.assertEqual(result["raw_answer"], "partial")
        def malformed(base_url, key, payload, timeout, retries):
            return {"response": {"choices": []}, "raw_response": "raw", "duration_seconds": 1,
                    "first_content_seconds": None, "attempts": 1}
        self.assertEqual(execute_task(coding, CONNECTION, request=malformed)["status"], "Failed")

    def test_saved_conversation_excludes_unknown_object_keys(self):
        first = call("get_inventory", {"sku": "MUG-7"}, "1")
        first["secret-key"] = "ignored"
        first["tool_calls"][0]["secret-key"] = "ignored"
        first["tool_calls"][0]["function"]["secret-key"] = "ignored"
        replies = [first, call("quote_shipping", {"weight_grams": 350, "country": "US"}, "2"),
                   {"role": "assistant", "content": json.dumps(TOOL["tool"]["finish"])}]
        result = execute_task(TOOL, CONNECTION, request=fake_request(replies))
        self.assertEqual(result["status"], "Passed")
        self.assertNotIn("secret-key", json.dumps(result["conversation"]))
        self.assertEqual(result["conversation"][2]["tool_calls"][0]["function"]["name"], "get_inventory")

    def test_multi_round_usage_and_attempts(self):
        messages = [call("get_inventory", {"sku": "MUG-7"}, "1"),
                    call("quote_shipping", {"weight_grams": 350, "country": "US"}, "2"),
                    {"role": "assistant", "content": json.dumps(TOOL["tool"]["finish"])}]
        requests = []
        def request(base_url, key, payload, timeout, retries):
            index = len(requests)
            requests.append(payload)
            response = {"choices": [{"message": messages[index]}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14,
                                  "completion_tokens_details": {"reasoning_tokens": 2}},
                        "timings": {"predicted_per_second": 7.5}}
            return {"response": response, "raw_response": str(index), "duration_seconds": 2,
                    "first_token_seconds": 0.1, "first_content_seconds": 0.2, "attempts": 1}
        result = execute_task(TOOL, CONNECTION, request=request)
        self.assertEqual(result["status"], "Passed")
        self.assertEqual(len(requests[2]["messages"]), 6)
        metrics = result["metrics"]
        self.assertEqual((metrics["request_count"], metrics["request_attempts"]), (3, 3))
        self.assertEqual((metrics["prompt_tokens"], metrics["completion_tokens"], metrics["reasoning_tokens"],
                          metrics["total_tokens"]), (30, 12, 6, 42))
        self.assertAlmostEqual(metrics["client_tokens_per_second"], 12 / 5.7)
        self.assertIsNone(metrics["server_tokens_per_second"])
        self.assertEqual(result["responses"][0]["server_tokens_per_second"], 7.5)
        self.assertEqual(metrics["first_token_seconds"], [0.1, 0.1, 0.1])
        self.assertEqual(metrics["first_content_seconds"], [0.2, 0.2, 0.2])

    def test_missing_usage_in_one_round_is_not_guessed(self):
        messages = [call("get_inventory", {"sku": "MUG-7"}, "1"),
                    call("quote_shipping", {"weight_grams": 350, "country": "US"}, "2"),
                    {"role": "assistant", "content": json.dumps(TOOL["tool"]["finish"])}]
        index = []
        def request(base_url, key, payload, timeout, retries):
            current = len(index)
            index.append(current)
            response = {"choices": [{"message": messages[current]}]}
            if current != 1:
                response["usage"] = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
            return {"response": response, "raw_response": "raw", "duration_seconds": 1,
                    "first_content_seconds": None, "attempts": 1}
        result = execute_task(TOOL, CONNECTION, request=request)
        self.assertEqual(result["status"], "Passed")
        for field in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "total_tokens",
                      "client_tokens_per_second"):
            self.assertIsNone(result["metrics"][field])

    def test_retry_keeps_final_usage_but_not_aggregate_usage_or_rates(self):
        def request(base_url, key, payload, timeout, retries):
            return {"response": {"choices": [{"message": {"content": '{"selected_ids":["A"]}'}}],
                                 "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5,
                                           "completion_tokens_details": {"reasoning_tokens": 1}},
                                 "timings": {"predicted_per_second": 13.5}},
                    "raw_response": "raw", "duration_seconds": 1, "first_token_seconds": 0.1,
                    "first_content_seconds": 0.2, "attempts": 2}
        result = execute_task(REVIEW, CONNECTION, request=request)
        self.assertEqual(result["responses"][0]["usage"]["completion_tokens"], 3)
        self.assertEqual(result["responses"][0]["server_tokens_per_second"], 13.5)
        for key in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "total_tokens",
                    "client_tokens_per_second", "server_tokens_per_second"):
            self.assertIsNone(result["metrics"][key])
        self.assertEqual(result["metrics"]["request_attempts"], 2)
        self.assertEqual(result["metrics"]["api_duration_seconds"], 1)

    def test_invalid_unicode_is_model_failure(self):
        result = execute_task(REVIEW, CONNECTION, request=fake_request([{"content": "\ud800"}]))
        self.assertEqual((result["status"], result["reason"]), ("Failed", "invalid_model_output"))
        self.assertEqual(result["conversation"][-1]["content"], "\ud800")

    def test_oversized_token_count_is_unknown(self):
        def request(base_url, key, payload, timeout, retries):
            return {"response": {"choices": [{"message": {"content": '{"selected_ids":["A"]}'}}],
                                 "usage": {"prompt_tokens": 2, "completion_tokens": 10 ** 400,
                                           "total_tokens": 10 ** 400}},
                    "raw_response": "raw", "duration_seconds": 1, "first_token_seconds": 0.1,
                    "first_content_seconds": 0.2, "attempts": 1}
        result = execute_task(REVIEW, CONNECTION, request=request)
        self.assertEqual(result["status"], "Passed")
        self.assertIsNone(result["metrics"]["completion_tokens"])
        self.assertIsNone(result["metrics"]["total_tokens"])
        self.assertIsNone(result["metrics"]["client_tokens_per_second"])
        self.assertEqual(result["responses"][0]["raw"], "raw")

    def test_oversized_server_timing_is_ignored(self):
        def request(base_url, key, payload, timeout, retries):
            return {"response": {"choices": [{"message": {"content": '{"selected_ids":["A"]}'}}],
                                 "timings": {"predicted_per_second": 10 ** 400}},
                    "raw_response": "raw", "duration_seconds": 1,
                    "first_content_seconds": None, "attempts": 1}
        result = execute_task(REVIEW, CONNECTION, request=request)
        self.assertEqual(result["status"], "Passed")
        self.assertIsNone(result["metrics"]["server_tokens_per_second"])

    def test_response_redaction_is_recorded(self):
        def request(base_url, key, payload, timeout, retries):
            return {"response": {"choices": [{"message": {"content": '{"selected_ids":["A"]}'}}]},
                    "raw_response": "", "raw_response_redacted": True, "duration_seconds": 1,
                    "first_content_seconds": None, "attempts": 1}
        result = execute_task(REVIEW, CONNECTION, request=request)
        self.assertTrue(result["responses"][0]["raw_response_redacted"])
        self.assertEqual(result["responses"][0]["raw"], "")

    def test_single_response_reports_server_throughput(self):
        def request(base_url, key, payload, timeout, retries):
            return {"response": {"choices": [{"message": {"content": '{"selected_ids":["A"]}'}}],
                                 "timings": {"predicted_per_second": 13.5}},
                    "raw_response": "raw", "duration_seconds": 1, "first_content_seconds": None,
                    "attempts": 1}
        result = execute_task(REVIEW, CONNECTION, request=request)
        self.assertEqual(result["metrics"]["server_tokens_per_second"], 13.5)
        self.assertEqual(result["responses"][0]["server_tokens_per_second"], 13.5)

    def test_missing_first_token_disables_client_throughput(self):
        def request(base_url, key, payload, timeout, retries):
            return {"response": {"choices": [{"message": {"content": '{"selected_ids":["A"]}'}}],
                                 "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}},
                    "raw_response": "raw", "duration_seconds": 1, "first_content_seconds": 0.2,
                    "attempts": 1}
        result = execute_task(REVIEW, CONNECTION, request=request)
        self.assertEqual(result["status"], "Passed")
        self.assertIsNone(result["metrics"]["client_tokens_per_second"])

    def test_parallel_round_and_output_limit(self):
        tasks = json.loads(Path("benchmarks/phase3_tools/tasks.json").read_text())
        task = next(item for item in tasks if item["id"] == "tool-p3-balances-parallel")
        group = task["tool"]["rounds"][0]
        calls = [{"id": str(index), "type": "function", "function": {
            "name": item["name"], "arguments": json.dumps(item["arguments"])}}
                 for index, item in enumerate(group)]
        replies = [{"role": "assistant", "tool_calls": calls},
                   {"role": "assistant", "content": json.dumps(task["tool"]["finish"])}]
        self.assertEqual(execute_task(task, CONNECTION, request=fake_request(replies))["status"], "Passed")
        coding = next(t for t in MANIFEST["tasks"] if t["kind"] == "coding")
        coding = dict(coding, limits=dict(coding["limits"], output_bytes=2))
        result = execute_task(coding, CONNECTION, request=fake_request([{"content": "abc"}]))
        self.assertEqual((result["status"], result["reason"]), ("Failed", "response_too_large"))

    def test_only_explicit_backend_tool_evidence_is_unsupported(self):
        def unsupported(base_url, key, payload, timeout, retries):
            raise APIError("safe", attempts=1, reason="unsupported_tool_calling")
        result = execute_task(TOOL, CONNECTION, request=unsupported)
        self.assertEqual((result["status"], result["reason"]),
                         ("Unsupported", "backend_tool_calling_unsupported"))
        result = execute_task(REVIEW, CONNECTION, request=unsupported)
        self.assertEqual(result["status"], "API Error")
        def ordinary_error(base_url, key, payload, timeout, retries):
            raise APIError("safe", attempts=1, reason="http_error")
        result = execute_task(TOOL, CONNECTION, request=ordinary_error)
        self.assertEqual((result["status"], result["reason"]), ("API Error", "http_error"))

    def test_stream_options_fallback_is_cached_across_tasks(self):
        connection = dict(CONNECTION, timeout=10)
        requests = []
        clock = [100.0]
        def request(base_url, key, payload, timeout, retries):
            requests.append((dict(payload), timeout, retries))
            if len(requests) == 1:
                clock[0] += 3
                raise APIError("unsupported", attempts=1, reason="unsupported_stream_options")
            return {"response": {"choices": [{"message": {"content": '{"selected_ids":["A"]}'}}]},
                    "raw_response": "raw", "duration_seconds": 1, "first_token_seconds": 0.1,
                    "first_content_seconds": 0.2, "attempts": 1}
        with patch("llm_coding_bench.runner.time.monotonic", side_effect=lambda: clock[0]):
            first = execute_task(REVIEW, connection, request=request)
            second = execute_task(REVIEW, connection, request=request)
        self.assertEqual((first["status"], second["status"]), ("Passed", "Passed"))
        self.assertEqual(requests[0][0]["stream_options"], {"include_usage": True})
        self.assertNotIn("stream_options", requests[1][0])
        self.assertNotIn("stream_options", requests[2][0])
        self.assertEqual((requests[0][1:], requests[1][1:]), ((10, 2), (7, 1)))
        self.assertEqual(first["metrics"]["request_count"], 1)
        self.assertEqual(first["metrics"]["request_attempts"], 2)
        self.assertEqual(first["metrics"]["api_duration_seconds"], 4)
        self.assertEqual(first["responses"][0]["first_token_seconds"], 3.1)
        self.assertEqual(first["requests"][0]["reason"], "unsupported_stream_options")
        self.assertTrue(first["requests"][1]["stream_options_fallback"])
        self.assertFalse(second["requests"][0]["stream_options_fallback"])

    def test_fallback_does_not_exceed_budget_or_attempt_limit(self):
        for elapsed, attempts, expected in ((10, 1, "total_timeout"),
                                             (1, 3, "unsupported_stream_options")):
            connection = dict(CONNECTION, timeout=10)
            clock = [0.0]
            seen = []
            def request(base_url, key, payload, timeout, retries):
                seen.append(payload)
                clock[0] += elapsed
                raise APIError("unsupported", attempts=attempts, reason="unsupported_stream_options")
            with patch("llm_coding_bench.runner.time.monotonic", side_effect=lambda: clock[0]):
                result = execute_task(REVIEW, connection, request=request)
            self.assertEqual(result["reason"], expected)
            self.assertEqual(result["metrics"]["request_attempts"], attempts)
            self.assertEqual(len(seen), 1)
            self.assertFalse(connection["stream_options_supported"])

    def test_tool_rounds_get_independent_budgets_and_share_fallback_state(self):
        clock = [0.0]
        seen = []
        messages = [call("get_inventory", {"sku": "MUG-7"}, "1"),
                    call("quote_shipping", {"weight_grams": 350, "country": "US"}, "2"),
                    {"role": "assistant", "content": json.dumps(TOOL["tool"]["finish"])}]
        def request(base_url, key, payload, timeout, retries):
            seen.append((dict(payload), timeout, retries))
            clock[0] += 2
            if len(seen) == 1:
                raise APIError("unsupported", attempts=1, reason="unsupported_stream_options")
            return {"response": {"choices": [{"message": messages[len(seen) - 2]}]},
                    "raw_response": "raw", "duration_seconds": 2,
                    "first_content_seconds": None, "attempts": 1}
        with patch("llm_coding_bench.runner.time.monotonic", side_effect=lambda: clock[0]):
            result = execute_task(TOOL, dict(CONNECTION, timeout=10), request=request)
        self.assertEqual(result["status"], "Passed")
        self.assertEqual([(item[1], item[2]) for item in seen], [(10, 2), (8, 1), (10, 2), (10, 2)])
        self.assertTrue(all("stream_options" not in item[0] for item in seen[1:]))
        self.assertEqual((result["metrics"]["request_count"], result["metrics"]["request_attempts"]), (3, 4))

    def test_fallback_failure_accounts_for_both_calls(self):
        seen = []
        def request(base_url, key, payload, timeout, retries):
            seen.append(dict(payload))
            if len(seen) == 1:
                raise APIError("unsupported", attempts=1, reason="unsupported_stream_options")
            raise APIError("failed", attempts=2, reason="transport_error")
        result = execute_task(REVIEW, dict(CONNECTION), request=request)
        self.assertEqual((result["status"], result["reason"]), ("API Error", "transport_error"))
        self.assertEqual(result["metrics"]["request_attempts"], 3)
        self.assertEqual(result["metrics"]["request_count"], 1)
        self.assertEqual([item["attempts"] for item in result["requests"]], [1, 2])

    def test_api_error_is_safe_and_not_retried_by_runner(self):
        attempts = []
        def request(base_url, key, payload, timeout, retries):
            attempts.append(1)
            raise APIError("model_error", attempts=2)
        result = execute_task(REVIEW, CONNECTION, request=request)
        self.assertEqual(result["status"], "API Error")
        self.assertEqual(result["metrics"]["request_attempts"], 2)
        self.assertEqual(len(attempts), 1)
