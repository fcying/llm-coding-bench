"""Single-turn and controlled tool-dialogue benchmark execution."""

import json
import time

from .api import APIError, request_chat
from .scoring import score_review

SYSTEM_PROMPT = "Follow the task instructions exactly. Do not assume access to external resources."


def _equal_json(left, right):
    # bool and int compare equal in Python, but are different JSON types.
    return json.dumps(left, sort_keys=True, separators=(",", ":")) == json.dumps(
        right, sort_keys=True, separators=(",", ":"))


def _message(response):
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ValueError("response has no completion choice")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise ValueError("response has no message")
    return message


def _tool_rounds(tool):
    if "rounds" in tool:
        return tool["rounds"]
    rounds = []
    for expected in tool["expected_calls"]:
        matches = [fixture for fixture in tool["fixtures"]
                   if fixture["name"] == expected["name"]
                   and _equal_json(fixture["arguments"], expected["arguments"])]
        if len(matches) != 1:
            raise ValueError("invalid tool fixture")
        rounds.append(matches)
    return rounds


def _json_value(text):
    if not isinstance(text, str):
        raise TypeError("JSON must be text")
    depth = 0
    quoted = False
    escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > 64:
                raise ValueError("JSON nesting limit exceeded")
        elif char in "]}":
            depth -= 1
    def reject_constant(value):
        raise ValueError("invalid JSON constant")
    return json.loads(text, parse_constant=reject_constant)


def execute_task(task, connection, sandbox_runner=None, *, request=request_chat):
    """Evaluate one task with isolated conversation and explicit error states."""
    started = time.monotonic()
    result = {"id": task["id"], "version": task["version"], "kind": task["kind"],
              "language": task["language"], "category": task["category"],
              "difficulty": task["difficulty"], "status": "Infrastructure Error",
              "reason": None, "responses": [], "metrics": {}}
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": task["prompt"]}]
    calls = []
    tool_rounds = []
    round_index = 0
    used_ids = set()
    seen_calls = set()
    tool_metrics = {"calls": 0, "correct_tool": 0, "correct_arguments": 0,
                    "successful_calls": 0, "invalid_calls": 0, "repeated_calls": 0,
                    "task_completed": False}
    try:
        if task["kind"] == "tool":
            capabilities = connection.get("capabilities", {})
            if capabilities.get("tool_calling") is False:
                result.update(status="Unsupported", reason="declared_tool_calling_unsupported")
                return result
            tool_rounds = _tool_rounds(task["tool"])
            if capabilities.get("parallel_tool_calls") is False and any(len(group) > 1 for group in tool_rounds):
                result.update(status="Unsupported", reason="declared_parallel_tool_calls_unsupported")
                return result
        while True:
            payload = dict(connection.get("parameters", {}))
            payload.update({"model": connection["model"], "messages": list(messages)})
            if task["kind"] == "tool":
                payload["tools"] = task["tool"]["schemas"]
            reply = request(connection["base_url"], connection["api_key"], payload,
                            connection.get("timeout", 60), connection.get("retries", 2))
            result["responses"].append({"raw": reply["raw_response"],
                                        "duration_seconds": reply["duration_seconds"],
                                        "first_content_seconds": reply["first_content_seconds"],
                                        "attempts": reply["attempts"]})
            message = _message(reply["response"])
            tool_calls = message.get("tool_calls") or []
            if task["kind"] != "tool" and tool_calls:
                result.update(status="Failed", reason="unexpected_tool_call")
                break
            if task["kind"] == "tool" and tool_calls:
                limit = task["tool"].get("max_calls", task["tool"].get("scoring", {}).get("max_calls", 0))
                if not isinstance(tool_calls, list) or len(calls) + len(tool_calls) > limit or round_index >= len(tool_rounds):
                    count = len(tool_calls) if isinstance(tool_calls, list) else 1
                    tool_metrics["calls"] += count
                    tool_metrics["invalid_calls"] += count
                    result.update(status="Failed", reason="invalid_tool_sequence")
                    break
                available = list(tool_rounds[round_index])
                matched = []
                if len(tool_calls) != len(available):
                    tool_metrics["calls"] += len(tool_calls)
                    tool_metrics["invalid_calls"] += len(tool_calls)
                    result.update(status="Failed", reason="invalid_tool_sequence")
                    break
                tool_metrics["calls"] += len(tool_calls)
                for call in tool_calls:
                    try:
                        function = call["function"]
                        name = function["name"]
                        arguments = _json_value(function["arguments"])
                        call_id = call["id"]
                        if (call.get("type") != "function" or not isinstance(name, str)
                                or not isinstance(call_id, str) or not call_id or call_id in used_ids):
                            raise ValueError("invalid tool call")
                    except (KeyError, TypeError, ValueError, RecursionError):
                        tool_metrics["invalid_calls"] += 1
                        result.update(status="Failed", reason="invalid_tool_call")
                        continue
                    used_ids.add(call_id)
                    actual = {"name": name, "arguments": arguments}
                    calls.append(actual)
                    fingerprint = json.dumps(actual, sort_keys=True, separators=(",", ":"))
                    if fingerprint in seen_calls:
                        tool_metrics["repeated_calls"] += 1
                    seen_calls.add(fingerprint)
                    if any(item["name"] == name for item in available):
                        tool_metrics["correct_tool"] += 1
                    matches = [item for item in available if item["name"] == name
                               and _equal_json(item["arguments"], arguments)]
                    if not matches:
                        tool_metrics["invalid_calls"] += 1
                        result.update(status="Failed", reason="unexpected_tool_call")
                        continue
                    fixture = matches[0]
                    available.remove(fixture)
                    matched.append((call_id, fixture))
                    tool_metrics["correct_arguments"] += 1
                if len(matched) != len(tool_calls):
                    break
                messages.append(message)
                for call_id, fixture in matched:
                    messages.append({"role": "tool", "tool_call_id": call_id,
                                     "content": json.dumps(fixture["result"], separators=(",", ":"))})
                    if not (isinstance(fixture["result"], dict) and "error" in fixture["result"]):
                        tool_metrics["successful_calls"] += 1
                round_index += 1
                continue
            content = message.get("content")
            if not isinstance(content, str):
                result.update(status="Failed", reason="missing_content")
                break
            if len(content.encode("utf-8")) > task["limits"]["output_bytes"]:
                result.update(status="Failed", reason="response_too_large")
                break
            if task["kind"] == "review":
                review = task["review"]
                result.update(score_review(content, review["answer_ids"], [c["id"] for c in review["candidates"]]))
            elif task["kind"] == "tool":
                try:
                    final = _json_value(content)
                except (ValueError, RecursionError):
                    result.update(status="Failed", reason="invalid_final_json")
                    break
                if round_index == len(tool_rounds) and _equal_json(final, task["tool"]["finish"]):
                    tool_metrics["task_completed"] = True
                    result.update(status="Passed", reason=None)
                else:
                    result.update(status="Failed", reason="incorrect_tool_result")
            elif task["kind"] == "coding":
                result["candidate_source"] = content
                if content.strip().startswith("```"):
                    result.update(status="Failed", reason="unexpected_markdown_fence")
                elif sandbox_runner is None:
                    result.update(status="Infrastructure Error", reason="sandbox_unavailable")
                else:
                    result.update(sandbox_runner(task, content))
            else:
                result.update(status="Infrastructure Error", reason="unknown_task_kind")
            break
    except APIError as exc:
        result.update(status="Infrastructure Error", reason="api_error", error=str(exc))
    except RecursionError:
        result.update(status="Failed", reason="invalid_model_output")
    except (ValueError, TypeError, KeyError) as exc:
        result.update(status="Infrastructure Error", reason="invalid_api_response", error=str(exc))
    finally:
        result["tool_calls"] = calls
        if task["kind"] == "tool":
            result["tool_metrics"] = tool_metrics
        result["metrics"]["task_completion_seconds"] = time.monotonic() - started
    return result
