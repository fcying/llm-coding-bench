"""OpenAI-compatible chat completions over the standard library HTTP stack."""

from __future__ import annotations

import http.client
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_MAX_LINE_BYTES = 1024 * 1024


class APIError(Exception):
    """A request or response failure; ``attempts`` counts network attempts."""

    def __init__(self, message: str, attempts: int = 0):
        super().__init__(f"{message} (attempts: {attempts})")
        self.attempts = attempts


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _decode_json(data: str, attempts: int) -> dict[str, Any]:
    try:
        result = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise APIError("Invalid JSON in API response", attempts) from exc
    if not isinstance(result, dict):
        raise APIError("API response must be a JSON object", attempts)
    if "error" in result:
        # Server-supplied text can contain request credentials; do not echo it.
        raise APIError("API returned an error object", attempts)
    return result


def _merge_chunk(result: dict[str, Any], chunk: dict[str, Any], attempts: int) -> bool:
    """Merge a streaming chunk and report whether it contains generated content."""
    for key, value in chunk.items():
        if key not in ("choices", "usage", "object"):
            result[key] = value
    if "usage" in chunk and chunk["usage"] is not None:
        result["usage"] = chunk["usage"]
    choices = chunk.get("choices", [])
    if not isinstance(choices, list):
        raise APIError("Invalid choices in streaming response", attempts)
    has_content = False
    for choice in choices:
        if not isinstance(choice, dict) or not isinstance(choice.get("index"), int) or choice["index"] < 0:
            raise APIError("Invalid choice in streaming response", attempts)
        index = choice["index"]
        existing = next((item for item in result["choices"] if item["index"] == index), None)
        if existing is None:
            existing = {"index": index, "message": {"role": "assistant", "content": None}, "finish_reason": None}
            result["choices"].append(existing)
        if choice.get("finish_reason") is not None:
            existing["finish_reason"] = choice["finish_reason"]
        if "logprobs" in choice and choice["logprobs"] is not None:
            existing["logprobs"] = choice["logprobs"]
        delta = choice.get("delta", {})
        if not isinstance(delta, dict):
            raise APIError("Invalid delta in streaming response", attempts)
        message = existing["message"]
        if delta.get("role") is not None:
            message["role"] = delta["role"]
        for field in ("content", "refusal"):
            part = delta.get(field)
            if part is not None:
                if not isinstance(part, str):
                    raise APIError("Invalid text delta in streaming response", attempts)
                message[field] = (message.get(field) or "") + part
                has_content |= bool(part)
        tool_calls = delta.get("tool_calls", [])
        if not isinstance(tool_calls, list):
            raise APIError("Invalid tool calls in streaming response", attempts)
        for tool in tool_calls:
            if not isinstance(tool, dict) or not isinstance(tool.get("index"), int) or tool["index"] < 0:
                raise APIError("Invalid tool call in streaming response", attempts)
            calls = message.setdefault("tool_calls", [])
            current = next((item for item in calls if item["index"] == tool["index"]), None)
            if current is None:
                current = {"index": tool["index"]}
                calls.append(current)
            for field in ("id", "type"):
                if field in tool and tool[field] is not None:
                    if not isinstance(tool[field], str):
                        raise APIError("Invalid tool call field in streaming response", attempts)
                    current[field] = (current.get(field) or "") + tool[field] if field == "id" else tool[field]
                    has_content |= bool(tool[field])
            if "function" in tool:
                function = tool["function"]
                if not isinstance(function, dict):
                    raise APIError("Invalid function delta in streaming response", attempts)
                target = current.setdefault("function", {})
                for field in ("name", "arguments"):
                    if function.get(field) is not None:
                        if not isinstance(function[field], str):
                            raise APIError("Invalid function field in streaming response", attempts)
                        target[field] = target.get(field, "") + function[field]
                        has_content |= bool(function[field])
    return has_content


def _read_stream(response, started: float, attempts: int) -> tuple[dict[str, Any], str, float | None]:
    raw = bytearray()
    event: list[str] = []
    result: dict[str, Any] = {"object": "chat.completion", "choices": []}
    first = None
    done = False

    def process_event() -> bool:
        nonlocal first
        if not event:
            return False
        data = "\n".join(event)
        event.clear()
        if data == "[DONE]":
            return True
        chunk = _decode_json(data, attempts)
        if _merge_chunk(result, chunk, attempts) and first is None:
            first = time.monotonic() - started
        return False

    while True:
        line = response.readline(_MAX_LINE_BYTES + 1)
        if not line:
            break
        if len(line) > _MAX_LINE_BYTES:
            raise APIError("Streaming response line exceeds size limit", attempts)
        raw.extend(line)
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise APIError("API response exceeds size limit", attempts)
        try:
            text = line.decode("utf-8").rstrip("\r\n")
        except UnicodeDecodeError as exc:
            raise APIError("API response is not UTF-8", attempts) from exc
        if not text:
            if process_event():
                done = True
                break
        elif text.startswith("data:"):
            value = text[5:]
            event.append(value[1:] if value.startswith(" ") else value)
        elif text == "data":
            event.append("")
    if not done:
        done = process_event()
    if not done:
        raise APIError("Streaming response ended before [DONE]", attempts)
    result["choices"].sort(key=lambda item: item["index"])
    for choice in result["choices"]:
        calls = choice["message"].get("tool_calls", [])
        calls.sort(key=lambda item: item["index"])
        for call in calls:
            del call["index"]
    return result, raw.decode("utf-8"), first


def request_chat(base_url: str, api_key: str, payload: dict[str, Any], timeout: float, retries: int = 2) -> dict[str, Any]:
    """Send a chat completion request. Retries apply only before response headers.

    ``base_url`` is an API root (typically ending in /v1), or the complete
    /chat/completions URL. Streaming is selected by payload["stream"]. Response
    bodies and SSE lines are capped at 16 MiB and 1 MiB respectively.
    """
    if not isinstance(base_url, str):
        raise APIError("base_url must be an HTTP(S) URL")
    try:
        parsed = urllib.parse.urlsplit(base_url)
        hostname = parsed.hostname
        _ = parsed.port  # Validate the optional port.
    except ValueError:
        raise APIError("base_url must be a valid HTTP(S) URL") from None
    if parsed.scheme not in ("http", "https") or not hostname or parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise APIError("base_url must be an HTTP(S) URL without credentials, query, or fragment")
    if not isinstance(api_key, str) or "\n" in api_key or "\r" in api_key:
        raise APIError("api_key must be a valid header value")
    try:
        api_key.encode("latin-1")
    except UnicodeEncodeError:
        raise APIError("api_key must be a valid header value") from None
    if not isinstance(payload, dict):
        raise APIError("payload must be a dictionary")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout < float("inf"):
        raise APIError("timeout must be a positive finite number")
    if not isinstance(retries, int) or isinstance(retries, bool) or retries < 0:
        raise APIError("retries must be a non-negative integer")
    try:
        body = json.dumps(payload, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise APIError("payload must be JSON serializable") from exc
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream" if payload.get("stream") else "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    opener = urllib.request.build_opener(_NoRedirect())
    started = time.monotonic()
    for attempt in range(1, retries + 2):
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            response = opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            exc.close()
            raise APIError(f"HTTP error {exc.code}", attempt) from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            if attempt <= retries:
                continue
            raise APIError(f"Transport error ({type(exc).__name__})", attempt) from None
        try:
            with response:
                if payload.get("stream"):
                    result, raw, first = _read_stream(response, started, attempt)
                else:
                    data = response.read(_MAX_RESPONSE_BYTES + 1)
                    if len(data) > _MAX_RESPONSE_BYTES:
                        raise APIError("API response exceeds size limit", attempt)
                    try:
                        raw = data.decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise APIError("API response is not UTF-8", attempt) from exc
                    result = _decode_json(raw, attempt)
                    # A buffered response cannot reveal when its first token arrived.
                    first = None
        except (OSError, http.client.HTTPException) as exc:
            raise APIError(f"Transport error while reading response ({type(exc).__name__})", attempt) from None
        return {"response": result, "duration_seconds": time.monotonic() - started,
                "first_content_seconds": first, "attempts": attempt, "raw_response": raw}
    raise AssertionError("unreachable")
