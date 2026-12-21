"""Single-turn and controlled tool-dialogue benchmark execution."""

import json
import math
import re
import time

from .api import APIError, DEFAULT_TIMEOUT, MAX_RETRIES, request_chat
from .exercises import assemble_project, regression_cases
from .results import reasoning_token_ratio
from .scoring import score_diagnosis, score_review, unique_object

SYSTEM_PROMPT = "Follow the task instructions exactly. Do not assume access to external resources."


def _equal_json(left, right):
    # bool and int compare equal in Python, but are different JSON types.
    return json.dumps(left, sort_keys=True, separators=(",", ":")) == json.dumps(
        right, sort_keys=True, separators=(",", ":"))


def _message(response):
    if not isinstance(response, dict):
        raise ValueError("response is not an object")
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ValueError("response has no completion choice")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise ValueError("response has no message")
    return message, choices[0].get("finish_reason")


def _conversation_message(message):
    saved = {}
    for key in ("role", "content", "refusal", "reasoning_content", "reasoning", "tool_call_id"):
        if key in message and (message[key] is None or isinstance(message[key], str)):
            saved[key] = message[key]
    if isinstance(message.get("tool_calls"), list):
        saved["tool_calls"] = []
        for call in message["tool_calls"]:
            if not isinstance(call, dict):
                continue
            entry = {}
            for key in ("id", "type"):
                if isinstance(call.get(key), str):
                    entry[key] = call[key]
            function = call.get("function")
            if isinstance(function, dict):
                entry["function"] = {}
                for key in ("name", "arguments"):
                    if isinstance(function.get(key), str):
                        entry["function"][key] = function[key]
            saved["tool_calls"].append(entry)
    return saved


def _candidate_source(content):
    fences = list(re.finditer(r"(?m)^[ \t]{0,3}```[^\r\n]*", content))
    if not fences:
        return content
    if len(fences) != 2:
        raise ValueError("ambiguous markdown fences")
    opening, closing = fences
    if (not re.fullmatch(r"[ \t]{0,3}```[^`\r\n]*", opening.group())
            or not re.fullmatch(r"[ \t]{0,3}```[ \t]*", closing.group())):
        raise ValueError("ambiguous markdown fences")
    start = opening.end()
    if content[start:start + 2] == "\r\n":
        start += 2
    elif content[start:start + 1] == "\n":
        start += 1
    else:
        raise ValueError("ambiguous markdown fences")
    end = closing.start()
    if end > start and content[end - 1:end] == "\n":
        end -= 1
        if end > start and content[end - 1:end] == "\r":
            end -= 1
    return content[start:end]


def _usage(response):
    usage = response.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    details = usage.get("completion_tokens_details")
    if not isinstance(details, dict):
        details = {}
    values = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = usage.get(key)
        values[key] = None
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2 ** 63 - 1:
            values[key] = value
    value = details.get("reasoning_tokens", usage.get("reasoning_tokens"))
    values["reasoning_tokens"] = None
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2 ** 63 - 1:
        if values["completion_tokens"] is None or value <= values["completion_tokens"]:
            values["reasoning_tokens"] = value
    values["reasoning_token_ratio"] = reasoning_token_ratio(values)
    return values


def _ready_calls(fixtures, completed):
    # Snapshot prerequisites before the batch: a sibling cannot consume a result
    # that has not yet been sent back to the model.
    for step in fixtures:
        if step["id"] in completed or not completed.issuperset(step["requires"]):
            continue
        if step.get("requires_any") and completed.isdisjoint(step["requires_any"]):
            continue
        yield step, step
        for alternative in step.get("alternatives", ()):
            yield step, alternative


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

    def finite_number(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("non-finite tool number")
        return number

    return json.loads(text, parse_constant=reject_constant, parse_float=finite_number,
                      object_pairs_hook=unique_object)


def execute_task(task, connection, sandbox_runner=None, *, request=request_chat):
    """Evaluate one task with isolated conversation and explicit error states."""
    started = time.monotonic()
    result = {"id": task["id"], "version": task["version"], "kind": task["kind"],
              "language": task["language"], "category": task["category"],
              "difficulty": task["difficulty"], "status": "Infrastructure Error",
              "reason": None, "responses": [], "requests": [], "metrics": {}}
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": task["prompt"]}]
    result["conversation"] = [dict(message) for message in messages]
    calls = []
    completed = set()
    used_ids = set()
    seen_calls = set()
    tool_metrics = {"calls": 0, "correct_tool": 0, "correct_arguments": 0,
                    "successful_calls": 0, "invalid_calls": 0, "repeated_calls": 0,
                    "task_completed": False}
    failed_attempts = 0
    request_failed = False
    last_failure = {}
    failed_duration = 0.0
    sandbox_duration = 0.0
    try:
        if task["kind"] == "tool":
            fixtures = task["tool"]["fixtures"]
        while True:
            payload = {"model": connection["model"], "messages": list(messages), "stream": True}
            if connection.get("reasoning_effort"):
                payload["reasoning_effort"] = connection["reasoning_effort"]
            if connection.get("stream_options_supported") is not False:
                payload["stream_options"] = {"include_usage": True}
            if task["kind"] == "tool":
                payload["tools"] = task["tool"]["schemas"]
            request_started = time.monotonic()
            timeout = connection.get("timeout", DEFAULT_TIMEOUT)
            deadline = request_started + timeout
            previous_attempts = 0
            fallback_elapsed = 0.0
            fallback = False
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    failed_duration += time.monotonic() - request_started
                    raise APIError("Total request timeout", previous_attempts, "total_timeout")
                record = {"stream": True, "stream_options_fallback": fallback,
                          "timeout_seconds": remaining, "max_retries": MAX_RETRIES - previous_attempts}
                if "stream_options" in payload:
                    record["stream_options"] = dict(payload["stream_options"])
                if "reasoning_effort" in payload:
                    record["reasoning_effort"] = payload["reasoning_effort"]
                result["requests"].append(record)
                try:
                    reply = request(connection["base_url"], connection["api_key"], payload,
                                    remaining, MAX_RETRIES - previous_attempts)
                except APIError as exc:
                    record.update(attempts=exc.attempts, reason=exc.reason)
                    if exc.failed_attempts:
                        record["failed_attempts"] = exc.failed_attempts
                    previous_attempts += exc.attempts
                    if (exc.reason == "unsupported_stream_options"
                            and "stream_options" in payload):
                        connection["stream_options_supported"] = False
                        if previous_attempts <= MAX_RETRIES:
                            payload = dict(payload)
                            del payload["stream_options"]
                            fallback = True
                            fallback_elapsed = time.monotonic() - request_started
                            continue
                    if exc.failed_attempts:
                        last_failure = exc.failed_attempts[-1]
                    failed_duration += time.monotonic() - request_started
                    raise APIError("API request failed", previous_attempts, exc.reason) from None
                record.update(attempts=reply["attempts"], reason=None)
                if reply.get("failed_attempts"):
                    record["failed_attempts"] = reply["failed_attempts"]
                reply = dict(reply)
                reply["attempts"] += previous_attempts
                reply["duration_seconds"] += fallback_elapsed
                for field in ("first_token_seconds", "first_content_seconds"):
                    if reply.get(field) is not None:
                        reply[field] += fallback_elapsed
                break
            response = reply["response"]
            if isinstance(response, dict):
                usage = _usage(response)
            else:
                usage = _usage({})
            server_rate = None
            if isinstance(response, dict) and isinstance(response.get("timings"), dict):
                rate = response["timings"].get("predicted_per_second")
                if isinstance(rate, (int, float)) and not isinstance(rate, bool):
                    try:
                        if math.isfinite(rate) and rate > 0:
                            server_rate = rate
                    except OverflowError:
                        pass
            result["responses"].append({"raw": reply.get("raw_response"),
                                        "raw_response_redacted": reply.get("raw_response_redacted", False),
                                        "duration_seconds": reply["duration_seconds"],
                                        "first_token_seconds": reply.get("first_token_seconds"),
                                        "first_content_seconds": reply.get("first_content_seconds"),
                                        "max_stream_idle_seconds": reply.get("max_stream_idle_seconds"),
                                        "reasoning_seconds": reply.get("reasoning_seconds"),
                                        "attempts": reply["attempts"], "usage": usage,
                                        "server_tokens_per_second": server_rate})
            try:
                message, finish_reason = _message(response)
            except ValueError:
                result.update(status="Failed", reason="invalid_model_response")
                break
            messages.append(message)
            result["conversation"].append(_conversation_message(message))
            if task["kind"] in ("coding", "test_generation") and isinstance(message.get("content"), str):
                result["raw_answer"] = message["content"]
            if finish_reason == "length":
                if task["kind"] == "coding" and "project" not in task and isinstance(message.get("content"), str):
                    try:
                        result["candidate_source"] = _candidate_source(message["content"])
                    except ValueError:
                        pass
                result.update(status="Truncated Response", reason="length")
                break
            if finish_reason not in (None, "stop", "tool_calls"):
                result.update(status="Failed", reason="unexpected_finish_reason")
                break
            tool_calls = message.get("tool_calls")
            if tool_calls is None:
                tool_calls = []
            if not isinstance(tool_calls, list):
                result.update(status="Failed", reason="invalid_tool_call")
                break
            if (finish_reason == "tool_calls" and not tool_calls) or (finish_reason == "stop" and tool_calls):
                result.update(status="Failed", reason="invalid_finish_reason")
                break
            if task["kind"] != "tool" and tool_calls:
                result.update(status="Failed", reason="unexpected_tool_call")
                break
            if task["kind"] == "tool" and tool_calls:
                tool_metrics["calls"] += len(tool_calls)
                if tool_metrics["calls"] > task["tool"]["max_calls"]:
                    tool_metrics["invalid_calls"] += len(tool_calls)
                    result.update(status="Failed", reason="invalid_tool_sequence")
                    break
                available = list(_ready_calls(fixtures, completed))
                matched = []
                batch = set()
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
                    by_name = [(step, option) for step, option in available
                               if step["id"] not in batch and option["name"] == name]
                    if by_name:
                        tool_metrics["correct_tool"] += 1
                    for step, option in by_name:
                        if _equal_json(option["arguments"], arguments):
                            batch.add(step["id"])
                            matched.append((call_id, option))
                            tool_metrics["correct_arguments"] += 1
                            break
                    else:
                        tool_metrics["invalid_calls"] += 1
                        result.update(status="Failed", reason="unexpected_tool_call")
                if len(matched) != len(tool_calls):
                    break
                groups = {step["parallel"] for step in fixtures if step["id"] in batch and "parallel" in step}
                if any(step.get("parallel") in groups and step["id"] not in batch for step in fixtures):
                    tool_metrics["invalid_calls"] += len(batch)
                    result.update(status="Failed", reason="invalid_tool_sequence")
                    break
                completed.update(batch)
                for call_id, fixture in matched:
                    tool_message = {"role": "tool", "tool_call_id": call_id,
                                    "content": json.dumps(fixture["result"], separators=(",", ":"))}
                    messages.append(tool_message)
                    result["conversation"].append(dict(tool_message))
                    if isinstance(fixture["result"], dict) and "error" in fixture["result"]:
                        tool_metrics["encountered_error"] = True
                    else:
                        tool_metrics["successful_calls"] += 1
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
                result.update(score_review(content, review["answer_ids"], [c["id"] for c in review["candidates"]],
                                           review.get("witnesses")))
            elif task["kind"] == "diagnosis":
                result.update(score_diagnosis(content, task["diagnosis"]["answer"]))
            elif task["kind"] == "tool":
                try:
                    final = _json_value(content)
                except (ValueError, RecursionError):
                    result.update(status="Failed", reason="invalid_final_json")
                    break
                goals = task["tool"].get("goals")
                if goals is None:
                    goals = [step["id"] for step in fixtures]
                if completed.issuperset(goals) and _equal_json(final, task["tool"]["finish"]):
                    tool_metrics["task_completed"] = True
                    result.update(status="Passed", reason=None)
                else:
                    result.update(status="Failed", reason="incorrect_tool_result")
            elif task["kind"] in ("coding", "test_generation"):
                try:
                    if task["kind"] == "test_generation":
                        failure = "invalid_test_cases"
                        submission = regression_cases(task["test_generation"], _json_value(content))
                    elif "project" in task:
                        failure = "invalid_project_files"
                        submission = assemble_project(task["project"], _json_value(content))
                        submission.encode("utf-8")
                    else:
                        failure = "ambiguous_markdown_fences"
                        submission = _candidate_source(content)
                except (ValueError, RecursionError):
                    result.update(status="Failed", reason=failure)
                    break
                if task["kind"] == "coding":
                    result["candidate_source"] = submission
                if sandbox_runner is None:
                    result.update(status="Infrastructure Error", reason="sandbox_unavailable")
                else:
                    sandbox_started = time.monotonic()
                    try:
                        result.update(sandbox_runner(task, submission))
                    finally:
                        sandbox_duration += time.monotonic() - sandbox_started
            else:
                result.update(status="Infrastructure Error", reason="unknown_task_kind")
            break
    except APIError as exc:
        request_failed = True
        failed_attempts = exc.attempts
        result.update(status="API Error", reason=exc.reason, api_attempts=exc.attempts)
        if task["kind"] == "tool" and exc.reason == "unsupported_tool_calling":
            result.update(status="Unsupported", reason="backend_tool_calling_unsupported")
    except UnicodeEncodeError:
        result.update(status="Failed", reason="invalid_model_output")
    except RecursionError:
        result.update(status="Failed", reason="invalid_model_output")
    except (ValueError, TypeError, KeyError) as exc:
        result.update(status="Infrastructure Error", reason="invalid_api_response", error=str(exc))
    finally:
        result["tool_calls"] = calls
        if task["kind"] == "test_generation" and result["status"] == "Failed" and "mutation_metrics" not in result:
            result["mutation_metrics"] = {"killed": 0, "total": len(task["test_generation"]["mutants"])}
        if task["kind"] == "tool":
            result["tool_metrics"] = tool_metrics
        metrics = result["metrics"]
        metrics["task_completion_seconds"] = time.monotonic() - started
        metrics["sandbox_duration_seconds"] = sandbox_duration
        responses = result["responses"]
        metrics["api_duration_seconds"] = sum(item["duration_seconds"] for item in responses) + failed_duration
        metrics["request_attempts"] = sum(item["attempts"] for item in responses) + failed_attempts
        complete_usage = not request_failed and all(item["attempts"] == 1 for item in responses)
        metrics["request_count"] = len(responses)
        if request_failed:
            metrics["request_count"] += 1
        metrics["first_token_seconds"] = [item["first_token_seconds"] for item in responses]
        metrics["first_content_seconds"] = [item["first_content_seconds"] for item in responses]
        metrics["max_stream_idle_seconds"] = [item["max_stream_idle_seconds"] for item in responses]
        if request_failed:
            # Interrupted streams are diagnostic only, not samples of a completed response.
            metrics["max_stream_idle_seconds"].append(None)
            for field in ("first_token_seconds", "first_content_seconds"):
                observed = last_failure.get(field)
                if observed is not None:
                    observed += fallback_elapsed
                metrics[field].append(observed)
        for key in ("prompt_tokens", "completion_tokens", "reasoning_tokens", "total_tokens"):
            values = [item["usage"][key] for item in responses]
            metrics[key] = None
            if values and all(value is not None for value in values) and complete_usage:
                metrics[key] = sum(values)
        metrics["reasoning_token_ratio"] = reasoning_token_ratio(metrics)
        observed_seconds = 0.0
        observed_requests = 0
        for item in responses:
            if item["reasoning_seconds"] is not None:
                observed_seconds += item["reasoning_seconds"]
                observed_requests += 1
        metrics["reasoning_requests_observed"] = observed_requests
        metrics["reasoning_seconds_observed"] = None
        metrics["reasoning_seconds"] = None
        if observed_requests:
            metrics["reasoning_seconds_observed"] = observed_seconds
            if observed_requests == metrics["request_count"]:
                metrics["reasoning_seconds"] = observed_seconds
        metrics["client_tokens_per_second"] = None
        generation_window = 0.0
        valid_windows = bool(responses) and not request_failed
        for item in responses:
            first = item["first_token_seconds"]
            duration = item["duration_seconds"]
            if (not isinstance(first, (int, float)) or isinstance(first, bool)
                    or not math.isfinite(first) or first < 0 or first >= duration):
                valid_windows = False
                break
            generation_window += duration - first
        if metrics["completion_tokens"] is not None and valid_windows:
            try:
                rate = metrics["completion_tokens"] / generation_window
                if math.isfinite(rate):
                    metrics["client_tokens_per_second"] = rate
            except OverflowError:
                pass
        metrics["server_tokens_per_second"] = None
        if len(responses) == 1 and complete_usage:
            metrics["server_tokens_per_second"] = responses[0]["server_tokens_per_second"]
    return result
