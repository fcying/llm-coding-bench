"""OpenAI-compatible chat completions using the standard library."""

from __future__ import annotations

import http.client
import json
import re
import socket
import sys
import threading
import time
import urllib.parse
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Any

DEFAULT_TIMEOUT = 600
CONNECT_TIMEOUT = 10
STREAM_IDLE_TIMEOUT = 120
MAX_RETRIES = 2

_RETRYABLE_HTTP = {408, 429, 500, 502, 503, 504}
_TRANSIENT_ERRORS = {"server_error", "internal_server_error", "overloaded_error", "server_overloaded",
                     "temporarily_unavailable", "service_unavailable", "rate_limit_exceeded",
                     "rate_limit_error", "request_timeout", "upstream_timeout", "gateway_timeout"}
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_MAX_LINE_BYTES = 1024 * 1024
_DNS_LOCK = threading.Lock()
_DNS_SLOTS = threading.BoundedSemaphore(8)
_DNS_INFLIGHT: dict[tuple[str, int], dict[str, Any]] = {}


def _resolve(host: str, port: int, deadline: float):
    key = (host, port)
    with _DNS_LOCK:
        entry = _DNS_INFLIGHT.get(key)
    if entry is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not _DNS_SLOTS.acquire(timeout=remaining):
            raise TimeoutError("DNS resolution timed out")
        with _DNS_LOCK:
            entry = _DNS_INFLIGHT.get(key)
            if entry is None:
                entry = {"event": threading.Event()}
                _DNS_INFLIGHT[key] = entry
                start = True
            else:
                start = False
        if start:
            def resolve():
                try:
                    entry["addresses"] = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
                except (OSError, UnicodeError, ValueError):
                    entry["error"] = OSError("DNS resolution failed")
                finally:
                    with _DNS_LOCK:
                        _DNS_INFLIGHT.pop(key, None)
                        entry["event"].set()
                    _DNS_SLOTS.release()

            threading.Thread(target=resolve, daemon=True).start()
        else:
            _DNS_SLOTS.release()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("DNS resolution timed out")
        completed = entry["event"].wait(remaining)
        if completed:
            break
    if "error" in entry:
        raise entry["error"]
    return entry["addresses"]


def _connect_resolved(address, timeout, source_address, deadline):
    host, port = address
    addresses = _resolve(host, port, deadline)
    last_error = None
    for family, kind, proto, _, sockaddr in addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Connection timed out")
        sock = None
        try:
            sock = socket.socket(family, kind, proto)
            sock.settimeout(remaining)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Connection timed out")
            sock.settimeout(remaining)
            return sock
        except OSError as exc:
            last_error = exc
            if sock is not None:
                sock.close()
    if last_error is not None:
        raise last_error
    raise OSError("DNS resolution returned no addresses")


class APIError(Exception):
    """A sanitized request failure and the number of network attempts."""

    def __init__(self, message: str, attempts: int = 0, reason: str = "invalid_response"):
        super().__init__(f"{message} (attempts: {attempts})")
        self.attempts = attempts
        self.reason = reason
        self.failed_attempts: list[dict[str, Any]] = []


def _retry_delay(retry_after: str | None, attempt: int) -> float:
    if retry_after:
        value = retry_after.strip()
        if value.isascii() and value.isdigit():
            return float(value)
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return max(0.0, when.timestamp() - time.time())
        except (ValueError, OverflowError, OSError):
            pass
    return 2 ** (attempt - 1)


def _record_error(progress, data, error):
    # Copy only diagnostic fields, never the failed response, input or reasoning.
    if isinstance(error, str):
        error = {"message": error}
    if not isinstance(error, dict):
        return
    details = {}
    for key in ("type", "code", "param", "message"):
        value = error.get(key)
        if isinstance(value, str) and value:
            details[key] = value
        elif key == "code" and type(value) is int:
            details[key] = str(value)
    if details:
        progress["upstream_error"] = details
    request_id = error.get("request_id") or data.get("request_id")
    if isinstance(request_id, str) and request_id:
        progress.setdefault("request_id", request_id)


def _sanitize_diagnostics(progress, secret):
    def clean(value, limit):
        value = _redact(value, secret)
        value = re.sub(r"(?i)\b(?:bearer|basic)\s+[^\s,;]+|\bsk-[\w-]+", "[redacted]", value)
        value = re.sub(r'''(?i)\b(?:api[_-]?key|access_token|token|password)\b["']?\s*[:=]\s*["']?[^\s,;"']+''',
                       "[redacted]", value)
        value = " ".join(value.split())
        value = "".join(char for char in value if char.isprintable())
        return _redact(value[:limit], secret)

    for field in ("request_id", "last_event_type"):
        if field in progress:
            progress[field] = clean(progress[field], 128)
    details = progress.get("upstream_error", {})
    for key, value in details.items():
        limit = 96
        if key == "message":
            limit = 320
        details[key] = clean(value, limit)


def _http_error_reason(response, progress, started) -> str:
    body = bytearray()
    try:
        while len(body) <= 65536:
            part = response.read1(min(8192, 65537 - len(body)))
            if not part:
                break
            body.extend(part)
            progress["bytes_received"] = len(body)
            progress["last_data_seconds"] = time.monotonic() - started
    except TimeoutError:
        raise
    except (OSError, http.client.HTTPException):
        return "http_error"
    if len(body) > 65536:
        return "http_error"
    try:
        data = json.loads(body)
    except (ValueError, UnicodeError):
        return "http_error"
    if not isinstance(data, dict):
        return "http_error"
    error = data.get("error")
    _record_error(progress, data, error)
    if response.status in _RETRYABLE_HTTP or not isinstance(error, dict):
        return "http_error"
    if error.get("param") == "reasoning_effort":
        return "reasoning_effort_rejected"
    code = error.get("code")
    if (error.get("param") == "stream_options"
            and code in ("unsupported_feature", "unsupported_parameter", "unknown_parameter", "invalid_parameter")):
        return "unsupported_stream_options"
    if code == "tool_calls_not_supported":
        return "unsupported_tool_calling"
    if code == "unsupported_feature" and error.get("param") == "tools":
        return "unsupported_tool_calling"
    return "http_error"


def _decode_json(data, attempts, progress, *, event=None, pre_answer=True):
    try:
        result = json.loads(data)
    except (ValueError, UnicodeError):
        raise APIError("Invalid JSON in API response", attempts) from None
    if not isinstance(result, dict):
        raise APIError("API response must be a JSON object", attempts)
    kind = event
    if not kind or kind == "message":
        kind = result.get("type")
    if event is not None:
        name = kind or result.get("object")
        if not name and "error" in result:
            name = "error"
        if isinstance(name, str) and name:
            progress["last_event_type"] = name
    nested = result.get("response")
    if kind == "response.incomplete" and isinstance(nested, dict):
        incomplete = nested.get("incomplete_details")
        error = {"type": "response.incomplete"}
        if isinstance(incomplete, dict):
            error["code"] = incomplete.get("reason")
        pre_answer = False
    elif kind == "response.failed" and isinstance(nested, dict):
        error = nested.get("error")
        if nested.get("output"):
            pre_answer = False
    elif "error" in result:
        error = result["error"]
    elif kind == "error":
        error = result
    else:
        return result
    _record_error(progress, result, error)
    details = progress.get("upstream_error", {})
    if details.get("param") == "reasoning_effort":
        raise APIError("API rejected reasoning_effort", attempts, "reasoning_effort_rejected")
    # Even an error event can carry output. Do not replay an ambiguous turn.
    output_fields = ("choices", "output", "delta", "content", "refusal", "tool_calls", "function_call", "finish_reason")
    progress["pre_answer"] = pre_answer and not any(result.get(key) for key in output_fields)
    raise APIError("API returned an error object", attempts, "model_error")


def _merge_chunk(result: dict[str, Any], chunk: dict[str, Any], attempts: int) -> tuple[bool, bool, bool, bool]:
    for key, value in chunk.items():
        if key not in ("choices", "usage", "object"):
            result[key] = value
    if chunk.get("usage") is not None:
        result["usage"] = chunk["usage"]
    choices = chunk.get("choices", [])
    if not isinstance(choices, list):
        raise APIError("Invalid choices in streaming response", attempts)
    generated = False
    visible = False
    reasoning = False
    end_reasoning = False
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
            end_reasoning = True
        if choice.get("logprobs") is not None:
            existing["logprobs"] = choice["logprobs"]
        delta = choice.get("delta", {})
        if not isinstance(delta, dict):
            raise APIError("Invalid delta in streaming response", attempts)
        message = existing["message"]
        if delta.get("role") is not None:
            message["role"] = delta["role"]
        for field in ("content", "refusal", "reasoning_content", "reasoning"):
            part = delta.get(field)
            if part is not None:
                if not isinstance(part, str):
                    raise APIError("Invalid text delta in streaming response", attempts)
                message[field] = (message.get(field) or "") + part
                if part:
                    generated = True
                    if field in ("content", "refusal"):
                        visible = True
                    else:
                        reasoning = True
        if delta.get("function_call") is not None:
            end_reasoning = True
        tools = delta.get("tool_calls", [])
        if not isinstance(tools, list):
            raise APIError("Invalid tool calls in streaming response", attempts)
        for tool in tools:
            end_reasoning = True
            if not isinstance(tool, dict) or not isinstance(tool.get("index"), int) or tool["index"] < 0:
                raise APIError("Invalid tool call in streaming response", attempts)
            calls = message.setdefault("tool_calls", [])
            current = next((item for item in calls if item["index"] == tool["index"]), None)
            if current is None:
                current = {"index": tool["index"]}
                calls.append(current)
            for field in ("id", "type"):
                if tool.get(field) is not None:
                    if not isinstance(tool[field], str):
                        raise APIError("Invalid tool call field in streaming response", attempts)
                    if field == "id":
                        current[field] = current.get(field, "") + tool[field]
                    else:
                        current[field] = tool[field]
            if "function" in tool:
                function = tool["function"]
                if not isinstance(function, dict):
                    raise APIError("Invalid function delta in streaming response", attempts)
                target = current.setdefault("function", {})
                for field in ("name", "arguments"):
                    part = function.get(field)
                    if part is not None:
                        if not isinstance(part, str):
                            raise APIError("Invalid function field in streaming response", attempts)
                        target[field] = target.get(field, "") + part
                        if part:
                            generated = True
    return generated, visible, reasoning, visible or end_reasoning


def _read_response(response, started: float, attempts: int, stream: bool, progress=None):
    raw = bytearray()
    pending = bytearray()
    event: list[str] = []
    result: dict[str, Any] = {"object": "chat.completion", "choices": []}
    first_token = None
    first_content = None
    reasoning_start = None
    reasoning_seconds = None
    done = False
    pre_answer = True
    measure_reads = progress is not None
    if progress is None:
        progress = {}
    if stream:
        progress["stream_events_received"] = 0
    event_name = ""

    def process_line(line: bytes, *, complete=True) -> bool:
        nonlocal first_token, first_content, reasoning_start, reasoning_seconds, pre_answer, event_name
        try:
            text = line.decode("utf-8").rstrip("\r\n")
        except UnicodeDecodeError:
            raise APIError("API response is not UTF-8", attempts) from None
        if not text:
            name = event_name
            event_name = ""
            if not event:
                return False
            data = "\n".join(event)
            event.clear()
            if data == "[DONE]":
                return True
            progress["stream_events_received"] += 1
            progress["last_event_type"] = name or "message"
            chunk = _decode_json(data, attempts, progress, event=name, pre_answer=pre_answer and complete)
            kind = chunk.get("type") or name
            if isinstance(kind, str) and kind.startswith(("response.output_", "response.refusal.",
                                                          "response.function_call_", "response.completed")):
                pre_answer = False
            generated, visible, reasoning, end_reasoning = _merge_chunk(result, chunk, attempts)
            # End markers include refusals and even ID-only tool call fragments.
            if end_reasoning:
                pre_answer = False
            now = time.monotonic() - started
            # Measure explicit reasoning spans only, not prefill, keepalives or the usage trailer.
            if reasoning and reasoning_start is None:
                reasoning_start = now
            # A single event can both start and end a span, with zero observable elapsed time.
            if end_reasoning and reasoning_start is not None:
                reasoning_seconds = (reasoning_seconds or 0.0) + (now - reasoning_start)
                reasoning_start = None
            if generated and first_token is None:
                first_token = now
                progress["first_token_seconds"] = now
            if visible and first_content is None:
                first_content = now
                progress["first_content_seconds"] = now
        elif text.startswith("event:"):
            event_name = text[6:].strip()
        elif text.startswith("data:"):
            value = text[5:]
            if value.startswith(" "):
                value = value[1:]
            event.append(value)
        elif text == "data":
            event.append("")
        return False

    while not done:
        try:
            data = response.read1(8192)
        except TimeoutError:
            # An unfinished SSE event could already contain answer or tool data.
            if stream and raw:
                progress["pre_answer_idle"] = pre_answer and not pending and not event and not event_name
            raise
        if not data:
            break
        raw.extend(data)
        if measure_reads:
            progress["bytes_received"] = len(raw)
            received = time.monotonic() - started
            previous = progress["last_data_seconds"]
            if stream and previous is not None:
                gap = received - previous
                peak = progress["max_stream_idle_seconds"]
                if peak is None or gap > peak:
                    progress["max_stream_idle_seconds"] = gap
            progress["last_data_seconds"] = received
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise APIError("API response exceeds size limit", attempts)
        if not stream:
            continue
        pending.extend(data)
        while b"\n" in pending:
            pos = pending.index(b"\n") + 1
            if pos > _MAX_LINE_BYTES:
                raise APIError("Streaming response line exceeds size limit", attempts)
            line = bytes(pending[:pos])
            del pending[:pos]
            if process_line(line):
                done = True
                break
        if len(pending) > _MAX_LINE_BYTES:
            raise APIError("Streaming response line exceeds size limit", attempts)
    if stream:
        if not done and pending:
            done = process_line(bytes(pending))
        if not done:
            done = process_line(b"", complete=False)
        if not done:
            # Some gateways return a single JSON error instead of starting SSE.
            if not progress["stream_events_received"] and raw.lstrip().startswith(b"{"):
                _decode_json(raw, attempts, progress)
            raise APIError("Streaming response ended before [DONE]", attempts)
        result["choices"].sort(key=lambda item: item["index"])
        for choice in result["choices"]:
            calls = choice["message"].get("tool_calls", [])
            calls.sort(key=lambda item: item["index"])
            for call in calls:
                del call["index"]
    try:
        raw_text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise APIError("API response is not UTF-8", attempts) from None
    if not stream:
        result = _decode_json(raw_text, attempts, progress)
    if reasoning_start is not None:
        reasoning_seconds = None
    return result, raw_text, first_token, first_content, reasoning_seconds


def _redact_text(value: str, secret: str) -> str:
    marker = "\n"
    for candidate in "*#~!@%^&+=:;,.?_-":
        if candidate not in secret:
            marker = candidate
            break
    return value.replace(secret, marker)


def _redact(value: Any, secret: str) -> Any:
    if not secret:
        return value
    if isinstance(value, str):
        return _redact_text(value, secret)
    if isinstance(value, list):
        return [_redact(item, secret) for item in value]
    if isinstance(value, dict):
        return {_redact(key, secret): _redact(item, secret) for key, item in value.items()}
    return value


def _safe_raw_response(raw: str, result: dict[str, Any], secret: str, stream: bool):
    if not secret:
        return raw, False
    if _redact(result, secret) != result:
        return None, True
    if not stream:
        original = json.loads(raw)
        safe = _redact(original, secret)
        if safe != original:
            return json.dumps(safe, ensure_ascii=False), True
        sanitized = _redact_text(raw, secret)
        return sanitized, sanitized != raw

    output = []
    lines = []
    fragments = {}
    changed = False
    unsafe = False

    def collect(value, path):
        if isinstance(value, str):
            fragments.setdefault(path, []).append(value)
        elif isinstance(value, dict):
            for key, item in value.items():
                collect(item, path + (key,))
        elif isinstance(value, list):
            for index, item in enumerate(value):
                collect(item, path + (index,))

    def flush_event():
        nonlocal changed, unsafe
        data = []
        for line in lines:
            text = line.rstrip("\r\n")
            if text.startswith("data:"):
                value = text[5:]
                if value.startswith(" "):
                    value = value[1:]
                data.append(value)
            elif text == "data":
                data.append("")
        original = "\n".join(data)
        replacement = None
        if data and original != "[DONE]":
            try:
                decoded = json.loads(original)
            except (ValueError, UnicodeError):
                unsafe = True
                lines.clear()
                return
            safe = _redact(decoded, secret)
            collect(safe, ())
            if safe != decoded:
                replacement = json.dumps(safe, ensure_ascii=False)
                changed = True
        for line in lines:
            text = line.rstrip("\r\n")
            if replacement is not None and (text.startswith("data:") or text == "data"):
                if replacement:
                    output.append("data: " + replacement + "\n")
                    replacement = ""
                continue
            sanitized = _redact_text(line, secret)
            if sanitized != line:
                changed = True
            output.append(sanitized)
        lines.clear()

    for line in raw.splitlines(keepends=True):
        if not line.rstrip("\r\n"):
            flush_event()
            output.append(line)
        else:
            lines.append(line)
    if lines:
        flush_event()
    if unsafe:
        return None, True
    for parts in fragments.values():
        if secret in "".join(parts):
            return None, True
    sanitized = "".join(output)
    if secret in sanitized:
        return None, True
    return sanitized, changed


def request_chat(base_url: str, api_key: str, payload: dict[str, Any], timeout: float = DEFAULT_TIMEOUT, retries: int = MAX_RETRIES) -> dict[str, Any]:
    """Retry transient failures before answer output within one total budget."""
    if not isinstance(payload, dict):
        raise APIError("payload must be a dictionary", reason="validation")
    return _request(base_url, api_key, payload, timeout, retries)


def list_models(base_url: str, api_key: str, timeout: float = CONNECT_TIMEOUT) -> list[str]:
    """Discover the server's model IDs without sending a completion request."""
    response = _request(base_url, api_key, None, timeout, 0)
    data = response.get("data")
    if not isinstance(data, list):
        raise APIError("Invalid /models response: expected a data array", 1)
    ids = {}
    for item in data:
        if not isinstance(item, dict):
            raise APIError("Invalid /models entry", 1)
        model = item.get("id")
        if not isinstance(model, str) or not model.strip() or not model.isprintable():
            raise APIError("Invalid /models entry: expected a model ID", 1)
        ids[model] = None
    return list(ids)


def _request(base_url: str, api_key: str, payload: dict[str, Any] | None, timeout: float, retries: int) -> dict[str, Any]:
    """Share connection, authentication, response limits and deadlines across both routes."""
    started = time.monotonic()
    try:
        parsed = urllib.parse.urlsplit(base_url)
        hostname = parsed.hostname
        port = parsed.port
    except (ValueError, TypeError, AttributeError):
        raise APIError("base_url must be a valid HTTP(S) URL", reason="validation") from None
    if parsed.scheme not in ("http", "https") or not hostname or parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise APIError("base_url must be an HTTP(S) URL without credentials, query, or fragment", reason="validation")
    if not isinstance(api_key, str) or "\n" in api_key or "\r" in api_key:
        raise APIError("api_key must be a valid header value", reason="validation")
    try:
        api_key.encode("latin-1")
    except UnicodeEncodeError:
        raise APIError("api_key must be a valid header value", reason="validation") from None
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout < float("inf"):
        raise APIError("timeout must be a positive finite number", reason="validation")
    if not isinstance(retries, int) or isinstance(retries, bool) or not 0 <= retries <= MAX_RETRIES:
        raise APIError(f"retries must be an integer between 0 and {MAX_RETRIES}", reason="validation")
    base_path = parsed.path.rstrip("/").removesuffix("/chat/completions")
    headers = {"Accept": "application/json"}
    stream = False
    if payload is None:
        method = "GET"
        path = base_path + "/models"
        body = None
    else:
        method = "POST"
        path = base_path + "/chat/completions"
        try:
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, UnicodeError):
            raise APIError("payload must be JSON serializable", reason="validation") from None
        headers["Content-Type"] = "application/json"
        stream = bool(payload.get("stream"))
        if stream:
            headers["Accept"] = "text/event-stream"
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    deadline = started + timeout
    failures = []
    for attempt in range(1, retries + 2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            error = APIError("Total request timeout", attempt - 1, "total_timeout")
            error.failed_attempts = failures
            raise error
        progress = {"attempt": attempt, "http_status": None, "bytes_received": 0,
                    "first_token_seconds": None, "first_content_seconds": None, "last_data_seconds": None,
                    "max_stream_idle_seconds": None}
        retry_after = None
        idle_limit = False
        cls = http.client.HTTPConnection
        if parsed.scheme == "https":
            cls = http.client.HTTPSConnection
        conn = cls(hostname, port, timeout=min(CONNECT_TIMEOUT, remaining))
        connect_deadline = min(deadline, time.monotonic() + CONNECT_TIMEOUT)

        def create_connection(address, socket_timeout, source_address):
            return _connect_resolved(address, socket_timeout, source_address, connect_deadline)

        conn._create_connection = create_connection
        timer = None
        phase = "connect"
        try:
            conn.connect()
            sock = conn.sock
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise APIError("Total request timeout", attempt, "total_timeout")
            sock.settimeout(remaining)
            expired = threading.Event()

            def stop_request(sock=sock, expired=expired):
                expired.set()
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            timer = threading.Timer(remaining, stop_request)
            timer.daemon = True
            timer.start()
            phase = "send"
            conn.request(method, path, body=body, headers=headers)
            phase = "headers"
            if stream and deadline - time.monotonic() > STREAM_IDLE_TIMEOUT:
                sock.settimeout(STREAM_IDLE_TIMEOUT)
                idle_limit = True
            with conn.getresponse() as response:
                progress["http_status"] = response.status
                request_id = response.getheader("X-Request-ID") or response.getheader("Request-ID")
                if request_id:
                    progress["request_id"] = request_id
                retry_after = response.getheader("Retry-After")
                if not 200 <= response.status < 300:
                    phase = "http_error"
                    reason = "http_error"
                    if payload is None and response.status in (404, 405, 501):
                        reason = "unsupported_model_listing"
                    elif response.status in _RETRYABLE_HTTP:
                        # Don't block retries waiting for an unbounded error body.
                        if response.length and response.length <= 65536:
                            sock.settimeout(min(1, remaining))
                            try:
                                _http_error_reason(response, progress, started)
                            except TimeoutError:
                                pass
                    elif 400 <= response.status < 500:
                        reason = _http_error_reason(response, progress, started)
                    raise APIError(f"HTTP error {response.status}", attempt, reason)
                phase = "response"
                result, raw, first_token, first_content, reasoning_seconds = _read_response(
                    response, started, attempt, stream, progress)
            if expired.is_set() or time.monotonic() >= deadline:
                raise APIError("Total request timeout", attempt, "total_timeout")
            if payload is None:
                return result
            safe_raw, raw_redacted = _safe_raw_response(raw, result, api_key, stream)
            return {"response": result, "raw_response": safe_raw, "raw_response_redacted": raw_redacted,
                    "duration_seconds": time.monotonic() - started, "first_token_seconds": first_token,
                    "first_content_seconds": first_content, "reasoning_seconds": reasoning_seconds, "attempts": attempt,
                    "max_stream_idle_seconds": progress["max_stream_idle_seconds"], "failed_attempts": failures}
        except APIError as exc:
            error = exc
        except (OSError, http.client.HTTPException) as exc:
            error = APIError("API transport failure", attempt, "transport_error")
            if isinstance(exc, TimeoutError):
                if phase == "connect":
                    error = APIError("Connection timeout", attempt, "connect_timeout")
                elif idle_limit and phase in ("headers", "response"):
                    if progress["bytes_received"]:
                        error = APIError("Stream idle timeout", attempt, "stream_idle_timeout")
                    else:
                        error = APIError("Initial response timeout", attempt, "response_timeout")
                elif phase == "http_error" and idle_limit:
                    error = APIError(f"HTTP error {progress['http_status']}", attempt, "http_error")
                else:
                    error = APIError("Total request timeout", attempt, "total_timeout")
        finally:
            if timer is not None:
                timer.cancel()
            conn.close()

        now = time.monotonic()
        if now >= deadline or (timer is not None and expired.is_set()):
            error = APIError("Total request timeout", attempt, "total_timeout")
        progress.update(reason=error.reason, elapsed_seconds=now - started)
        delay = 0.0
        cause = error.reason
        retry = phase == "connect" and error.reason in ("connect_timeout", "transport_error")
        if error.reason == "response_timeout":
            retry = True
        elif error.reason == "stream_idle_timeout":
            retry = progress.get("pre_answer_idle", False)
        elif error.reason == "model_error" and progress.get("pre_answer"):
            details = progress.get("upstream_error", {})
            # A specific code such as insufficient_quota overrides a generic error type.
            code = details.get("code") or details.get("type", "")
            retry = not details.get("param") and code.lower() in _TRANSIENT_ERRORS
            if retry:
                delay = _retry_delay(retry_after, attempt)
                cause = f"model_error ({code})"
        elif error.reason == "http_error" and progress["http_status"] in _RETRYABLE_HTTP:
            retry = True
            delay = _retry_delay(retry_after, attempt)
            cause = f"HTTP {progress['http_status']}"
        _sanitize_diagnostics(progress, api_key)
        failures.append(progress)
        error.failed_attempts = failures
        if not retry or attempt > retries or delay >= deadline - now:
            raise error from None
        message = f"API retry {attempt}/{retries}: {cause}, waiting {delay:g}s"
        print(_redact(message, api_key), file=sys.stderr, flush=True)
        if delay:
            time.sleep(delay)
    raise AssertionError("unreachable")
