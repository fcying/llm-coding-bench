import contextlib
import json
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from llm_coding_bench.api import APIError, request_chat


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
        self.assertIsNotNone(result["first_content_seconds"])

    def test_http_parameter_rejection_is_not_retried_or_echoed(self):
        requests = []

        def respond(handler, body):
            requests.append(body)
            reply(handler, 400, b'{"error":{"message":"invalid parameter secret"}}')

        with server_for(handler_for(respond)) as url:
            with self.assertRaises(APIError) as caught:
                request_chat(url, "secret", {"unsupported": True}, 2, retries=3)
        self.assertEqual(len(requests), 1)
        self.assertEqual(caught.exception.attempts, 1)
        self.assertIn("400", str(caught.exception))
        self.assertNotIn("secret", str(caught.exception))

    def test_transport_retry_only_before_response(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            if len(calls) == 1:
                handler.connection.shutdown(socket.SHUT_RDWR)
                handler.connection.close()
            else:
                reply(handler, 200, b'{"choices": []}')

        with server_for(handler_for(respond)) as url:
            result = request_chat(url, "", {}, 2, retries=1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["attempts"], 2)
        self.assertIsNone(result["first_content_seconds"])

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
                request_chat(url, "", {}, 2, retries=3)
        self.assertEqual(len(calls), 1)
        self.assertEqual(caught.exception.attempts, 1)

    def test_invalid_response_is_not_retried(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            reply(handler, 200, b'not json')

        with server_for(handler_for(respond)) as url:
            with self.assertRaises(APIError) as caught:
                request_chat(url, "", {}, 2, retries=3)
        self.assertEqual(caught.exception.attempts, 1)
        self.assertEqual(len(calls), 1)

    def test_incomplete_stream_is_not_retried(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            reply(handler, 200, b'data: {"choices":[{"index":0,"delta":{"content":"partial"}}]}\n\n', "text/event-stream")

        with server_for(handler_for(respond)) as url:
            with self.assertRaises(APIError) as caught:
                request_chat(url, "", {"stream": True}, 2, retries=3)
        self.assertIn("[DONE]", str(caught.exception))
        self.assertEqual(caught.exception.attempts, 1)
        self.assertEqual(len(calls), 1)

    def test_model_error_is_not_retried(self):
        calls = []

        def respond(handler, body):
            calls.append(body)
            reply(handler, 200, b'{"error":{"message":"secret"}}')

        with server_for(handler_for(respond)) as url:
            with self.assertRaises(APIError) as caught:
                request_chat(url, "secret", {}, 2, retries=3)
        self.assertNotIn("secret", str(caught.exception))
        self.assertEqual(caught.exception.attempts, 1)
        self.assertEqual(len(calls), 1)

    def test_invalid_parameters_fail_before_network(self):
        for kwargs in ({"timeout": 0}, {"retries": -1}, {"payload": []}, {"base_url": "file:///etc/passwd"}):
            params = {"base_url": "http://127.0.0.1:1/v1", "api_key": "secret", "payload": {}, "timeout": 1}
            params.update(kwargs)
            with self.subTest(kwargs=kwargs), self.assertRaises(APIError) as caught:
                request_chat(**params)
            self.assertEqual(caught.exception.attempts, 0)


if __name__ == "__main__":
    unittest.main()
