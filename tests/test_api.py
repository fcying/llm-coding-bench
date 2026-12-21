import contextlib
import io
import json
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

from llm_coding_bench.api import APIError, _read_response, _redact_text, _resolve, list_models, request_chat


@contextlib.contextmanager
def server_for(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with patch.dict("os.environ", {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
            yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def handler_for(respond):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            respond(self, body)

        def log_message(self, *args):
            pass

    return Handler


def reply(handler, status, body, content_type="application/json"):
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class ChatClientTests(unittest.TestCase):
    def test_model_discovery_rejects_malformed_entries_and_distinguishes_unsupported(self):
        class ModelsHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/legacy/models":
                    reply(self, 404, b'not available')
                else:
                    reply(self, 200, b'{"data":[{"id":"ok"},{"id":null}]}')

        with server_for(ModelsHandler) as url:
            with self.assertRaises(APIError) as malformed:
                list_models(url, "")
            self.assertEqual(malformed.exception.reason, "invalid_response")
            with self.assertRaises(APIError) as unsupported:
                list_models(url.removesuffix("/v1") + "/legacy", "")
            self.assertEqual(unsupported.exception.reason, "unsupported_model_listing")

    def test_nonstream_request_and_usage(self):
        observed = []
        expected = {"id": "abc", "choices": [{"index": 0, "message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop"}], "usage": {"total_tokens": 12}}

        def respond(handler, body):
            observed.append((handler.path, handler.headers.get("Authorization"), json.loads(body)))
            reply(handler, 200, json.dumps(expected).encode())

        payload = {"model": "test", "messages": [{"role": "user", "content": "hi"}]}
        with server_for(handler_for(respond)) as url:
            result = request_chat(url, "secret", payload, 2)
        self.assertEqual(observed, [("/v1/chat/completions", "Bearer secret", payload)])
        self.assertEqual(result["response"], expected)
        self.assertEqual(json.loads(result["raw_response"]), expected)
        self.assertEqual(result["attempts"], 1)
        self.assertIsNone(result["first_content_seconds"])
        self.assertGreaterEqual(result["duration_seconds"], 0)

    def test_stream_aggregates_indexed_tools_and_usage(self):
        chunks = [
            {"id": "abc", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [{"index": 1, "id": "call_b", "type": "function", "function": {"name": "sub", "arguments": "{"}}, {"index": 0, "id": "call_a", "type": "function", "function": {"name": "ad", "arguments": "{"}}]}, "finish_reason": None}]},
            {"id": "abc", "choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"name": "d", "arguments": '"x":1}'}}, {"index": 1, "function": {"arguments": '"y":2}'}}]}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}},
        ]
        stream = (": keepalive\n\n" + "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n").encode()

        def respond(handler, body):
            reply(handler, 200, stream, "text/event-stream")

        with server_for(handler_for(respond)) as url:
            result = request_chat(url + "/chat/completions", "secret", {"stream": True}, 2)
        message = result["response"]["choices"][0]["message"]
        self.assertEqual(message["tool_calls"], [
            {"id": "call_a", "type": "function", "function": {"name": "add", "arguments": '{"x":1}'}},
            {"id": "call_b", "type": "function", "function": {"name": "sub", "arguments": '{"y":2}'}},
        ])
        self.assertEqual(result["response"]["usage"]["total_tokens"], 7)
        self.assertEqual(result["response"]["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(result["raw_response"], stream.decode())
        self.assertIsNotNone(result["first_token_seconds"])
        self.assertIsNone(result["first_content_seconds"])

    def test_stream_utf8_and_json_split_across_network_reads(self):
        stream = ('data: {"choices":\n'
                  'data: [{"index":0,"delta":{"content":"你好"},"finish_reason":"stop"}]}\n\n'
                  'data: [DONE]\n\n').encode("utf-8")

        def respond(handler, body):
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.end_headers()
            for byte in stream:
                handler.wfile.write(bytes([byte]))
                handler.wfile.flush()

        with server_for(handler_for(respond)) as url:
            result = request_chat(url, "", {"stream": True}, 2)
        self.assertEqual(result["response"]["choices"][0]["message"]["content"], "你好")
        self.assertIsNotNone(result["first_token_seconds"])
        self.assertIsNotNone(result["first_content_seconds"])
        self.assertIsNone(result["reasoning_seconds"])

    def test_reasoning_spans_exclude_prefill_and_stop_at_tool_or_content(self):
        events = [(1, {"role": "assistant"}), (5, {"reasoning_content": "first"}),
                  (6, {"reasoning_content": "more"}), (7, {"reasoning_content": ""}),
                  (8, {"tool_calls": [{"index": 0, "function": {"name": "read"}}]}),
                  (11, {"reasoning": "second"}), (13, {"content": "answer"}), (15, {"content": "!"})]
        response = Mock()
        response.read1.side_effect = [b'data: ' + json.dumps({"choices": [{"index": 0, "delta": delta}]}).encode()
                                      + b'\n\n' for _, delta in events] + [b'data: [DONE]\n\n']
        with patch("llm_coding_bench.api.time.monotonic", side_effect=[t for t, _ in events]):
            _, _, first, visible, reasoning = _read_response(response, 0, 1, True)
        self.assertEqual((first, visible, reasoning), (5, 13, 5))

    def test_reasoning_and_finish_in_same_event(self):
        final = b'data: {"choices":[{"index":0,"delta":{"reasoning_content":"last"},"finish_reason":"stop"}]}\n\n'
        first = b'data: {"choices":[{"index":0,"delta":{"reasoning_content":"first"}}]}\n\n'
        for chunks, times, expected in (([final], [5], 0.0), ([first, final], [2, 5], 3.0)):
            with self.subTest(times=times):
                response = Mock()
                response.read1.side_effect = chunks + [b'data: [DONE]\n\n']
                with patch("llm_coding_bench.api.time.monotonic", side_effect=times):
                    self.assertEqual(_read_response(response, 0, 1, True)[-1], expected)

    def test_reasoning_timing_requires_an_observable_boundary(self):
        for finish, duration in ((None, None), ("length", 3)):
            with self.subTest(finish=finish):
                response = Mock()
                response.read1.side_effect = [
                    b'data: {"choices":[{"index":0,"delta":{"reasoning":"partial"}}]}\n\n',
                    b'data: ' + json.dumps({"choices": [{"index": 0, "finish_reason": finish}]}).encode() + b'\n\n',
                    b'data: [DONE]\n\n']
                with patch("llm_coding_bench.api.time.monotonic", side_effect=[2, 5]):
                    self.assertEqual(_read_response(response, 0, 1, True)[-1], duration)

    def test_role_only_stream_has_no_first_token(self):
        stream = (b'data: {"choices":[{"index":0,"delta":{"role":"assistant"}}]}\n\n'
                  b'data: [DONE]\n\n')

        def respond(handler, body):
            reply(handler, 200, stream, "text/event-stream")

        with server_for(handler_for(respond)) as url:
            result = request_chat(url, "", {"stream": True}, 2)
        self.assertIsNone(result["first_token_seconds"])
        self.assertIsNone(result["first_content_seconds"])

    def test_tool_function_name_counts_as_first_token(self):
        chunks = [
            {"choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [{"index": 0, "id": "call_1", "type": "function"}]}}]},
            {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "function": {"name": "search"}}]}, "finish_reason": "tool_calls"}]},
        ]
        stream = ("".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n").encode()

        def respond(handler, body):
            reply(handler, 200, stream, "text/event-stream")

        with server_for(handler_for(respond)) as url:
            result = request_chat(url, "", {"stream": True}, 2)
        self.assertIsNotNone(result["first_token_seconds"])
        self.assertIsNone(result["first_content_seconds"])
        self.assertEqual(result["response"]["choices"][0]["message"]["tool_calls"][0]["function"]["name"], "search")

    def test_empty_key_omits_auth_and_preserves_payload(self):
        observed = []
        payload = {"model": "test", "stream": False, "temperature": 0.2, "messages": []}

        def respond(handler, body):
            observed.append((handler.headers.get("Authorization"), json.loads(body)))
            reply(handler, 200, b'{"choices": []}')

        with patch.dict("os.environ", {"OPENAI_API_KEY": "environment-secret"}):
            with server_for(handler_for(respond)) as url:
                request_chat(url, "", payload, 2)
        self.assertEqual(observed, [(None, payload)])

    def test_reasoning_precedes_visible_content_and_usage_is_not_summed(self):
        chunks = [
            {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]},
            {"choices": [{"index": 0, "delta": {"reasoning_content": "think"}}]},
            {"choices": [{"index": 0, "delta": {"reasoning": " more"}}]},
            {"choices": [{"index": 0, "delta": {"content": "answer"}, "finish_reason": "stop"}], "usage": {"total_tokens": 5}},
            {"choices": [], "usage": {"total_tokens": 5}},
        ]

        def respond(handler, body):
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.end_headers()
            for index, chunk in enumerate(chunks):
                if index == 3:
                    time.sleep(0.08)
                handler.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                handler.wfile.flush()
            handler.wfile.write(b"data: [DONE]\n\n")

        with server_for(handler_for(respond)) as url:
            result = request_chat(url, "", {"stream": True}, 2)
        message = result["response"]["choices"][0]["message"]
        self.assertEqual(message["reasoning_content"], "think")
        self.assertEqual(message["reasoning"], " more")
        self.assertEqual(message["content"], "answer")
        self.assertGreater(result["first_content_seconds"] - result["first_token_seconds"], 0.04)
        self.assertEqual(result["response"]["usage"]["total_tokens"], 5)

    def test_total_deadline_interrupts_continuous_stream(self):
        def respond(handler, body):
            handler.send_response(200)
            handler.end_headers()
            try:
                for _ in range(100):
                    handler.wfile.write(b": keepalive\n\n")
                    handler.wfile.flush()
                    time.sleep(0.02)
            except OSError:
                pass

        with server_for(handler_for(respond)) as url:
            with self.assertRaises(APIError) as caught:
                request_chat(url, "", {"stream": True}, 0.15)
        self.assertEqual(caught.exception.reason, "total_timeout")
        self.assertEqual(caught.exception.attempts, 1)

    def test_blocked_dns_obeys_deadlines_and_shares_lookup(self):
        release = threading.Event()
        calls = []

        def blocked_lookup(*args):
            calls.append(args)
            release.wait(2)
            return []

        try:
            with patch("llm_coding_bench.api.socket.getaddrinfo", blocked_lookup), patch("llm_coding_bench.api.CONNECT_TIMEOUT", 0.05):
                started = time.monotonic()
                with self.assertRaises(APIError) as caught:
                    request_chat("http://blocked.invalid", "", {}, 1, retries=1)
                elapsed = time.monotonic() - started
                self.assertEqual(caught.exception.reason, "connect_timeout")
                self.assertEqual(caught.exception.attempts, 2)
                self.assertEqual(len(calls), 1)
                self.assertLess(elapsed, 0.8)
                with self.assertRaises(APIError) as caught:
                    request_chat("http://blocked.invalid", "", {}, 0.04, retries=0)
                self.assertEqual(caught.exception.reason, "total_timeout")
                self.assertEqual(len(calls), 1)
        finally:
            release.set()

    def test_dns_wait_rechecks_deadline_after_early_timeout(self):
        event = Mock()
        event.wait.side_effect = [False, True]
        entry = {"event": event, "addresses": []}
        with patch.dict("llm_coding_bench.api._DNS_INFLIGHT", {("example.test", 80): entry}):
            self.assertEqual(_resolve("example.test", 80, time.monotonic() + 1), [])
        self.assertEqual(event.wait.call_count, 2)

    def test_stalled_headers_and_empty_stream_retry_before_data_only(self):
        calls = []
        release = threading.Event()

        def respond(handler, body):
            calls.append(body)
            attempt = len(calls)
            if attempt == 1:
                release.wait(2)
            elif attempt == 2:
                handler.send_response(200)
                handler.end_headers()
                release.wait(2)
            else:
                reply(handler, 200, b'data: {"choices":[{"index":0,"delta":{"content":"ok"}}]}\n\n'
                      b'data: [DONE]\n\n', "text/event-stream")

        with (server_for(handler_for(respond)) as url, patch("llm_coding_bench.api.STREAM_IDLE_TIMEOUT", 0.15),
              contextlib.redirect_stderr(io.StringIO()) as log):
            try:
                result = request_chat(url, "", {"stream": True}, 3)
            finally:
                release.set()
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(result["response"]["choices"][0]["message"]["content"], "ok")
        self.assertEqual([item["http_status"] for item in result["failed_attempts"]], [None, 200])
        self.assertIn("API retry 1/2: response_timeout", log.getvalue())
        self.assertIn("API retry 2/2: response_timeout", log.getvalue())
        self.assertGreaterEqual(result["first_token_seconds"], 0.29)

    def test_peak_idle_counts_heartbeats_not_wait_for_first_read(self):
        response = Mock()
        response.read1.side_effect = [b": start\n\n", b": ping\n\n", b": ping\n\n", b"data: [DONE]\n\n"]
        progress = {"last_data_seconds": None, "max_stream_idle_seconds": None}
        with patch("llm_coding_bench.api.time.monotonic", side_effect=[110, 112, 117, 118]):
            _read_response(response, 100, 1, True, progress)
        self.assertEqual(progress["max_stream_idle_seconds"], 5)

    def test_single_read_stream_has_no_measurable_idle(self):
        response = Mock()
        response.read1.return_value = b": ping\n\ndata: [DONE]\n\n"
        progress = {"last_data_seconds": None, "max_stream_idle_seconds": None}
        _read_response(response, 0, 1, True, progress)
        self.assertIsNone(progress["max_stream_idle_seconds"])

    def test_retry_does_not_mix_stream_gaps_across_attempts(self):
        def respond(handler, body):
            reply(handler, 200, b"", "text/event-stream")

        chunks = [b": start\n\n", b": ping\n\n", TimeoutError(), b"data: [DONE]\n\n"]
        with (server_for(handler_for(respond)) as url, patch("llm_coding_bench.api.STREAM_IDLE_TIMEOUT", 1),
              patch("http.client.HTTPResponse.read1", side_effect=chunks)):
            result = request_chat(url, "", {"stream": True}, 3)
        self.assertIsNone(result["max_stream_idle_seconds"])
        self.assertIsNotNone(result["failed_attempts"][0]["max_stream_idle_seconds"])

    def test_idle_after_heartbeat_then_reasoning_recovers_without_reusing_partial_data(self):
        calls = []
        release = threading.Event()
        heartbeat = b": ping\n\n"
        reasoning = b'data: {"choices":[{"index":0,"delta":{"reasoning":"secret"}}]}\n\n'
        answer = b'data: {"choices":[{"index":0,"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'

        def respond(handler, body):
            calls.append(body)
            attempt = len(calls)
            if attempt == 3:
                reply(handler, 200, answer, "text/event-stream")
                return
            handler.send_response(200)
            handler.end_headers()
            handler.wfile.write((heartbeat, reasoning)[attempt - 1])
            handler.wfile.flush()
            release.wait(2)

        with server_for(handler_for(respond)) as url, patch("llm_coding_bench.api.STREAM_IDLE_TIMEOUT", 0.15):
            try:
                result = request_chat(url, "secret", {"stream": True}, 3)
            finally:
                release.set()
        self.assertEqual(calls, [calls[0]] * 3)
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(result["response"]["choices"][0]["message"]["content"], "ok")
        self.assertNotIn("secret", json.dumps(result))
        for failure, data in zip(result["failed_attempts"], (heartbeat, reasoning), strict=True):
            self.assertEqual(failure["reason"], "stream_idle_timeout")
            self.assertEqual(failure["bytes_received"], len(data))
            self.assertEqual(failure["first_token_seconds"] is not None, data == reasoning)
            self.assertIsNone(failure["first_content_seconds"])
            self.assertGreater(failure["elapsed_seconds"], failure["last_data_seconds"])

    def test_idle_does_not_replay_answers_tools_finished_or_incomplete_events(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            reply(handler, 200, b"", "text/event-stream")

        reasoning = b'data: {"choices":[{"index":0,"delta":{"reasoning_content":"think"}}]}\n\n'
        events = [
            b'data: {"choices":[{"index":0,"delta":{"content":"partial"}}]}\n\n: ping\n\n',
            b'data: {"choices":[{"index":0,"delta":{"refusal":"no"}}]}\n\n',
            b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call"}]}}]}\n\n',
            b'data: {"choices":[{"index":0,"delta":{"function_call":{"arguments":"{"}}}]}\n\n',
            b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"length"}]}\n\n',
            b'data: {"choices":[{"index":0,"delta":{"content":"partial"}}]}\n',
            b'data: {"choices":[{"index":0,"delta":{"tool_calls":',
        ]
        with server_for(handler_for(respond)) as url, patch("llm_coding_bench.api.STREAM_IDLE_TIMEOUT", 1):
            for event in events:
                calls.clear()
                with self.subTest(event=event), patch("http.client.HTTPResponse.read1",
                                                       side_effect=[reasoning, event, TimeoutError()]):
                    with self.assertRaises(APIError) as caught:
                        request_chat(url, "", {"stream": True}, 3)
                    self.assertEqual(caught.exception.reason, "stream_idle_timeout")
                    self.assertEqual(len(calls), 1)

    def test_reasoning_stalls_share_the_retry_limit(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            reply(handler, 200, b"", "text/event-stream")

        reasoning = b'data: {"choices":[{"index":0,"delta":{"reasoning_content":"think"}}]}\n\n'
        with (server_for(handler_for(respond)) as url, patch("llm_coding_bench.api.STREAM_IDLE_TIMEOUT", 1),
              patch("http.client.HTTPResponse.read1", side_effect=[reasoning, TimeoutError()] * 3)):
            with self.assertRaises(APIError) as caught:
                request_chat(url, "", {"stream": True}, 3)
        self.assertEqual(caught.exception.reason, "stream_idle_timeout")
        self.assertEqual(caught.exception.attempts, 3)
        self.assertEqual(len(calls), 3)
        self.assertEqual([item["attempt"] for item in caught.exception.failed_attempts], [1, 2, 3])

    def test_continuous_stream_obeys_total_deadline_without_replay(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            handler.send_response(200)
            handler.end_headers()
            try:
                for _ in range(60):
                    handler.wfile.write(b": ping\n\n")
                    handler.wfile.flush()
                    time.sleep(0.01)
            except OSError:
                pass  # The client closes the socket at its deadline.

        with server_for(handler_for(respond)) as url, patch("llm_coding_bench.api.STREAM_IDLE_TIMEOUT", 0.15):
            with self.assertRaises(APIError) as caught:
                request_chat(url, "", {"stream": True}, 0.3)
        self.assertEqual(caught.exception.reason, "total_timeout")
        self.assertEqual(len(calls), 1)
        self.assertGreater(caught.exception.failed_attempts[0]["bytes_received"], len(b": ping\n\n"))

    def test_stalled_stream_obeys_total_timeout(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            handler.send_response(200)
            handler.end_headers()
            handler.wfile.write(b": ready\n\n")
            handler.wfile.flush()
            time.sleep(0.2)

        with server_for(handler_for(respond)) as url:
            with self.assertRaises(APIError) as caught:
                request_chat(url, "", {"stream": True}, 0.05, retries=2)
        self.assertEqual(caught.exception.reason, "total_timeout")
        self.assertEqual(len(calls), 1)

    def test_stalled_http_error_body_obeys_total_timeout(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            handler.send_response(400)
            handler.send_header("Content-Length", "100")
            handler.end_headers()
            handler.wfile.write(b'{"error":')
            handler.wfile.flush()
            time.sleep(0.2)

        with server_for(handler_for(respond)) as url:
            with self.assertRaises(APIError) as caught:
                request_chat(url, "", {"stream": True}, 0.05)
        self.assertEqual(caught.exception.reason, "total_timeout")
        self.assertEqual(caught.exception.attempts, 1)
        self.assertEqual(len(calls), 1)

    def test_early_socket_timeout_uses_total_budget_for_response(self):
        for status in (200, 400):
            with self.subTest(status=status):
                def respond(handler, body):
                    reply(handler, status, b'{}')

                with server_for(handler_for(respond)) as url, patch(
                        "http.client.HTTPResponse.read1", side_effect=TimeoutError("early timeout")):
                    with self.assertRaises(APIError) as caught:
                        request_chat(url, "", {}, 2)
                self.assertEqual(caught.exception.reason, "total_timeout")
                self.assertEqual(caught.exception.attempts, 1)

    def test_response_redacts_key(self):
        def respond(handler, body):
            reply(handler, 200, b'{"choices": [{"message": {"content": "secret-key"}}]}')

        with server_for(handler_for(respond)) as url:
            result = request_chat(url, "secret-key", {}, 2)
        self.assertIsNone(result["raw_response"])
        self.assertTrue(result["raw_response_redacted"])
        self.assertEqual(result["response"]["choices"][0]["message"]["content"], "secret-key")

    def test_escaped_and_fragmented_secrets_never_appear_in_raw_stream(self):
        key = "sécret123"
        chunks = [
            {"choices": [{"index": 0, "delta": {"content": "sécr"}}]},
            {"choices": [{"index": 0, "delta": {"content": "et123"}, "finish_reason": "stop"}]},
        ]
        stream = ("".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n").encode()

        def respond(handler, body):
            reply(handler, 200, stream, "text/event-stream")

        with server_for(handler_for(respond)) as url:
            result = request_chat(url, key, {"stream": True}, 2)
        self.assertEqual(result["response"]["choices"][0]["message"]["content"], key)
        self.assertIsNone(result["raw_response"])
        self.assertTrue(result["raw_response_redacted"])

    def test_escaped_secret_in_overwritten_stream_field_is_redacted(self):
        key = "sécret123"
        chunks = [
            {"id": key, "choices": []},
            {"id": "safe", "choices": []},
        ]
        stream = ("".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n").encode()

        def respond(handler, body):
            reply(handler, 200, stream, "text/event-stream")

        with server_for(handler_for(respond)) as url:
            result = request_chat(url, key, {"stream": True}, 2)
        self.assertTrue(result["raw_response_redacted"])
        self.assertNotIn(key, result["raw_response"])
        self.assertNotIn("\\u00e9", result["raw_response"])

    def test_short_key_redaction_does_not_expand_text(self):
        text = "x" * 4096
        redacted = _redact_text(text, "x")
        self.assertEqual(len(redacted), len(text))
        self.assertNotIn("x", redacted)
        self.assertEqual(_redact_text(redacted, "x"), redacted)

    def test_redaction_marker_never_contains_the_key(self):
        for key in ("REDACTED", "A"):
            with self.subTest(key=key):
                chunks = [{"id": key, "choices": []}, {"id": "safe", "choices": []}]
                stream = ("".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks) + "data: [DONE]\n\n").encode()

                def respond(handler, body):
                    reply(handler, 200, stream, "text/event-stream")

                with server_for(handler_for(respond)) as url:
                    result = request_chat(url, key, {"stream": True}, 2)
                self.assertTrue(result["raw_response_redacted"])
                self.assertNotIn(key, result["raw_response"])
                event = result["raw_response"].split("\n\n")[0]
                self.assertNotIn(key, json.dumps(json.loads(event[6:]), ensure_ascii=False))
                redacted = _redact_text("prefix" + key + "suffix", key)
                self.assertNotIn(key, redacted)
                self.assertEqual(_redact_text(redacted, key), redacted)

    def test_http_parameter_rejection_is_not_retried_or_echoed(self):
        requests = []

        def respond(handler, body):
            requests.append(body)
            reply(handler, 400, b'{"error":{"message":"invalid parameter secret"}}')

        with server_for(handler_for(respond)) as url:
            with self.assertRaises(APIError) as caught:
                request_chat(url, "secret", {"unsupported": True}, 2, retries=2)
        self.assertEqual(len(requests), 1)
        self.assertEqual(caught.exception.attempts, 1)
        self.assertIn("400", str(caught.exception))
        failure, = caught.exception.failed_attempts
        self.assertEqual(failure["upstream_error"]["message"], "invalid parameter *")
        self.assertNotIn("secret", str(caught.exception))

    def test_only_structured_tool_capability_errors_are_unsupported(self):
        examples = [
            ({"error": {"code": "tool_calls_not_supported", "message": "secret-key"}}, "unsupported_tool_calling"),
            ({"error": {"code": "unsupported_feature", "param": "tools"}}, "unsupported_tool_calling"),
            ({"error": {"code": "unsupported_feature", "param": "temperature"}}, "http_error"),
            ({"error": {"message": "tools are not supported"}}, "http_error"),
        ]
        for body, expected in examples:
            with self.subTest(body=body):
                calls = []

                def respond(handler, request_body):
                    calls.append(request_body)
                    reply(handler, 400, json.dumps(body).encode())

                with server_for(handler_for(respond)) as url:
                    with self.assertRaises(APIError) as caught:
                        request_chat(url, "secret-key", {}, 2, retries=2)
                self.assertEqual(caught.exception.reason, expected)
                self.assertEqual(caught.exception.attempts, 1)
                self.assertEqual(len(calls), 1)
                self.assertNotIn("secret-key", str(caught.exception))

    def test_transient_http_errors_retry_the_same_chat_turn(self):
        requests = []
        statuses = iter([502, 503, 200])

        def respond(handler, body):
            requests.append(json.loads(body))
            status = next(statuses)
            if status != 200:
                reply(handler, status, b'upstream error')
                return
            reply(handler, 200, b'data: {"choices":[{"index":0,"delta":{"content":"ok"}}]}\n\n'
                  b'data: [DONE]\n\n', "text/event-stream")

        payload = {"stream": True, "messages": [{"role": "tool", "tool_call_id": "x", "content": "done"}]}
        with (server_for(handler_for(respond)) as url, patch("llm_coding_bench.api.time.sleep") as sleep,
              contextlib.redirect_stderr(io.StringIO()) as log):
            result = request_chat(url, "", payload, 10)
        self.assertIn("API retry 1/2: HTTP 502", log.getvalue())
        self.assertIn("API retry 2/2: HTTP 503", log.getvalue())
        self.assertEqual([item["http_status"] for item in result["failed_attempts"]], [502, 503])
        self.assertEqual(requests, [payload] * 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(result["response"]["choices"][0]["message"]["content"], "ok")

    def test_retry_after_respects_remaining_request_budget(self):
        delays = iter(["4", "Thu, 01 Jan 1970 00:01:45 GMT", "0", "60"])

        def respond(handler, body):
            handler.send_response(429)
            handler.send_header("Retry-After", next(delays))
            handler.end_headers()

        with (server_for(handler_for(respond)) as url, patch("llm_coding_bench.api.time.sleep") as sleep,
              patch("llm_coding_bench.api.time.time", return_value=100)):
            with self.assertRaises(APIError) as exhausted:
                request_chat(url, "", {}, 20)
            self.assertEqual(exhausted.exception.attempts, 3)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [4, 5])
            sleep.reset_mock()
            with self.assertRaises(APIError) as too_long:
                request_chat(url, "", {}, 2)
            self.assertEqual(too_long.exception.attempts, 1)
            self.assertEqual(too_long.exception.reason, "http_error")
            sleep.assert_not_called()

    def test_http_retries_stop_at_budget_and_skip_permanent_errors(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            reply(handler, status, b'secret')

        with server_for(handler_for(respond)) as url, patch("llm_coding_bench.api.time.sleep"):
            for status, retries, expected in ((408, 1, 2), (500, 2, 3), (504, 1, 2), (503, 0, 1),
                                              (401, 2, 1), (403, 2, 1), (501, 2, 1)):
                with self.subTest(status=status, retries=retries):
                    calls.clear()
                    with self.assertRaises(APIError) as caught:
                        request_chat(url, "secret", {}, 10, retries=retries)
                    self.assertEqual(len(calls), expected)
                    self.assertEqual(caught.exception.attempts, expected)
                    self.assertNotIn("secret", str(caught.exception))

    def test_connection_failure_is_retried(self):
        from llm_coding_bench.api import _connect_resolved

        calls = []

        def connect(*args):
            calls.append(1)
            if len(calls) == 1:
                raise ConnectionRefusedError()
            return _connect_resolved(*args)

        def respond(handler, body):
            reply(handler, 200, b'{"choices": []}')

        with server_for(handler_for(respond)) as url, patch("llm_coding_bench.api._connect_resolved", connect):
            result = request_chat(url, "", {}, 2, retries=1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["attempts"], 2)
        self.assertIsNone(result["first_content_seconds"])

    def test_disconnect_after_request_is_not_retried(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            handler.connection.shutdown(socket.SHUT_RDWR)
            handler.connection.close()

        with server_for(handler_for(respond)) as url:
            with self.assertRaises(APIError) as caught:
                request_chat(url, "", {}, 2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(caught.exception.attempts, 1)

    def test_response_read_failure_is_not_retried(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            handler.send_response(200)
            handler.send_header("Content-Length", "100")
            handler.end_headers()
            handler.wfile.write(b'{"choices":')
            handler.wfile.flush()
            handler.connection.shutdown(socket.SHUT_RDWR)
            handler.connection.close()

        with server_for(handler_for(respond)) as url:
            with self.assertRaises(APIError) as caught:
                request_chat(url, "", {}, 2, retries=2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(caught.exception.attempts, 1)

    def test_invalid_response_is_not_retried(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            reply(handler, 200, b'not json')

        with server_for(handler_for(respond)) as url:
            with self.assertRaises(APIError) as caught:
                request_chat(url, "", {}, 2, retries=2)
        self.assertEqual(caught.exception.attempts, 1)
        self.assertEqual(len(calls), 1)

    def test_incomplete_stream_is_not_retried(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            reply(handler, 200, b'data: {"choices":[{"index":0,"delta":{"content":"partial"}}]}\n\n', "text/event-stream")

        with server_for(handler_for(respond)) as url:
            with self.assertRaises(APIError) as caught:
                request_chat(url, "", {"stream": True}, 2, retries=2)
        self.assertIn("[DONE]", str(caught.exception))
        self.assertEqual(caught.exception.attempts, 1)
        self.assertEqual(len(calls), 1)

    def test_transient_stream_error_before_answer_retries_with_safe_diagnostics(self):
        calls = []
        private = "private-key"
        reasoning = b'data: {"choices":[{"index":0,"delta":{"reasoning_content":"private thought"}}]}\n\n'
        error = {"error": {"type": "server_error", "code": "upstream_timeout", "debug": "private debug",
                           "message": "bad\nprivate-key Bearer unrelated token=another " + "x" * 400}}
        failure = b': heartbeat\n\n' + reasoning + b'event: error\ndata: ' + json.dumps(error).encode() + b'\n\n'

        def respond(handler, body):
            calls.append(body)
            if len(calls) == 1:
                handler.send_response(200)
                handler.send_header("X-Request-ID", "req-123")
                handler.send_header("Retry-After", "3")
                handler.end_headers()
                handler.wfile.write(failure)
            else:
                reply(handler, 200, b'data: {"choices":[{"index":0,"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n',
                      "text/event-stream")

        with (server_for(handler_for(respond)) as url, patch("llm_coding_bench.api.time.sleep") as sleep,
              contextlib.redirect_stderr(io.StringIO()) as log):
            result = request_chat(url, private, {"stream": True}, 10)
        self.assertEqual(calls, [calls[0]] * 2)
        sleep.assert_called_once_with(3)
        self.assertIn("model_error (upstream_timeout)", log.getvalue())
        self.assertEqual(result["response"]["choices"][0]["message"]["content"], "ok")
        failure, = result["failed_attempts"]
        self.assertEqual(failure["request_id"], "req-123")
        self.assertEqual(failure["stream_events_received"], 2)
        self.assertEqual(failure["last_event_type"], "error")
        self.assertIsNotNone(failure["first_token_seconds"])
        self.assertIsNone(failure["first_content_seconds"])
        self.assertEqual(failure["upstream_error"]["code"], "upstream_timeout")
        message = failure["upstream_error"]["message"]
        self.assertLessEqual(len(message), 320)
        self.assertNotIn("\n", message)
        for value in (private, "unrelated", "another", "private thought", "private debug"):
            self.assertNotIn(value, json.dumps(result) + log.getvalue())

    def test_model_error_never_replays_after_output_or_unterminated_event(self):
        terminal = b'data: {"error":{"type":"server_error"}}\n\n'
        calls = []

        def respond(handler, body):
            calls.append(body)
            reply(handler, 200, stream, "text/event-stream")

        with server_for(handler_for(respond)) as url, patch("llm_coding_bench.api.time.sleep") as sleep:
            for delta in ({"content": "partial"}, {"refusal": "no"}, {"tool_calls": [{"index": 0, "id": "call"}]},
                          {"function_call": {"name": "edit"}}, {}):
                choice = {"index": 0, "delta": delta}
                if not delta:
                    choice["finish_reason"] = "stop"
                stream = b'data: ' + json.dumps({"choices": [choice]}).encode() + b'\n\n' + terminal
                with self.subTest(delta=delta), self.assertRaises(APIError) as caught:
                    request_chat(url, "", {"stream": True}, 10)
                self.assertEqual(caught.exception.attempts, 1)
                self.assertFalse(caught.exception.failed_attempts[0]["pre_answer"])
            stream = terminal.rstrip()
            with self.assertRaises(APIError) as caught:
                request_chat(url, "", {"stream": True}, 10)
            self.assertEqual(caught.exception.attempts, 1)
            self.assertEqual(len(calls), 6)
            sleep.assert_not_called()

    def test_structured_errors_obey_deadline_attempt_limit_and_permanent_codes(self):
        def respond(handler, body):
            reply(handler, 200, response)

        with server_for(handler_for(respond)) as url, patch("llm_coding_bench.api.time.sleep") as sleep:
            response = b'{"error":{"type":"overloaded_error","request_id":"req-789"}}'
            with self.assertRaises(APIError) as exhausted:
                request_chat(url, "", {"stream": True}, 10)
            self.assertEqual(exhausted.exception.attempts, 3)
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2])
            self.assertEqual(exhausted.exception.failed_attempts[-1]["request_id"], "req-789")
            sleep.reset_mock()
            with self.assertRaises(APIError) as limited:
                request_chat(url, "", {}, 0.8)
            self.assertEqual(limited.exception.attempts, 1)
            for detail in ({"type": "server_error", "code": "insufficient_quota"},
                           {"message": "temporarily_unavailable"}, {"code": "unknown"},
                           {"type": "server_error", "param": "model"}, {"type": "authentication_error"}):
                response = json.dumps({"error": detail}).encode()
                with self.subTest(detail=detail), self.assertRaises(APIError) as permanent:
                    request_chat(url, "", {}, 10)
                self.assertEqual(permanent.exception.reason, "model_error")
                self.assertEqual(permanent.exception.attempts, 1)
            sleep.assert_not_called()

    def test_responses_failure_and_incomplete_events_keep_only_error_fields(self):
        def respond(handler, body):
            reply(handler, 200, stream, "text/event-stream")

        with server_for(handler_for(respond)) as url:
            for event, payload, code in (
                ("response.failed", {"error": {"code": "bad_request", "message": "bad secret"}}, "bad_request"),
                ("response.incomplete", {"incomplete_details": {"reason": "max_output_tokens"}}, "max_output_tokens"),
                ("response.failed", {"error": {"code": "server_error"}, "output": ["partial"]}, "server_error"),
            ):
                stream = b'data: ' + json.dumps({"type": event, "response": payload}).encode() + b'\n\n'
                with self.subTest(event=event), self.assertRaises(APIError) as caught:
                    request_chat(url, "secret", {"stream": True}, 10)
                failure, = caught.exception.failed_attempts
                self.assertEqual(failure["last_event_type"], event)
                self.assertEqual(failure["upstream_error"]["code"], code)
                self.assertNotIn("secret", json.dumps(failure))
                self.assertNotIn("partial", json.dumps(failure))

    def test_bare_sse_error_and_http_error_keep_diagnostics_without_credentials(self):
        def respond(handler, body):
            handler.send_response(status)
            handler.send_header("X-Request-Id", "request-private-key")
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)

        with server_for(handler_for(respond)) as url:
            for status, data in ((200, b'event: error\ndata: {"type":"invalid_request_error","code":"blocked"}\n\n'),
                                 (503, b'{"error":{"type":"server_error","code":"blocked"}}')):
                with self.subTest(status=status), self.assertRaises(APIError) as caught:
                    request_chat(url, "private-key", {"stream": True}, 10, retries=0)
                failure, = caught.exception.failed_attempts
                self.assertEqual(failure["upstream_error"]["code"], "blocked")
                self.assertNotIn("private-key", failure["request_id"])
                if status == 200:
                    self.assertEqual(failure["last_event_type"], "error")

    def test_model_error_is_not_retried(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            reply(handler, 200, b'{"error":{"message":"secret"}}')

        with server_for(handler_for(respond)) as url:
            with self.assertRaises(APIError) as caught:
                request_chat(url, "secret", {}, 2, retries=2)
        self.assertNotIn("secret", str(caught.exception))
        self.assertEqual(caught.exception.attempts, 1)
        self.assertEqual(len(calls), 1)

    def test_explicit_stream_options_rejection_is_classified(self):
        examples = [
            ({"code": "unsupported_parameter", "param": "stream_options"}, "unsupported_stream_options"),
            ({"code": "unknown_parameter", "param": "stream_options"}, "unsupported_stream_options"),
            ({"code": "unsupported_feature", "param": "stream_options"}, "unsupported_stream_options"),
            ({"code": "unsupported_feature", "param": "tools"}, "unsupported_tool_calling"),
            ({"message": "stream_options is unsupported"}, "http_error"),
            ({"code": "unsupported_parameter", "param": "model"}, "http_error"),
        ]
        for error, expected in examples:
            with self.subTest(error=error):
                def respond(handler, body):
                    reply(handler, 400, json.dumps({"error": error}).encode())
                with server_for(handler_for(respond)) as url:
                    with self.assertRaises(APIError) as caught:
                        request_chat(url, "", {"stream": True}, 2)
                self.assertEqual(caught.exception.reason, expected)
                self.assertEqual(caught.exception.attempts, 1)

    def test_prefill_can_wait_without_a_fixed_read_timeout(self):
        timeouts = []
        original = socket.socket.settimeout

        def settimeout(sock, value):
            timeouts.append(value)
            return original(sock, value)

        def respond(handler, body):
            time.sleep(0.08)
            reply(handler, 200, b'{"choices": []}')

        with server_for(handler_for(respond)) as url, patch.object(socket.socket, "settimeout", settimeout):
            result = request_chat(url, "", {}, 60)
        self.assertEqual(result["attempts"], 1)
        self.assertTrue(any(value is not None and value > 30 for value in timeouts))

    def test_invalid_parameters_fail_before_network(self):
        for kwargs in ({"timeout": 0}, {"retries": -1}, {"retries": 3}, {"payload": []}, {"base_url": "file:///etc/passwd"}):
            params = {"base_url": "http://127.0.0.1:1/v1", "api_key": "secret", "payload": {}, "timeout": 1}
            params.update(kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaises(APIError) as caught:
                request_chat(**params)
            self.assertEqual(caught.exception.attempts, 0)


if __name__ == "__main__":
    unittest.main()
