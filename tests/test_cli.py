"""Real loopback API and concurrent result-file creation."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from llm_coding_bench.cli import _new_result_paths

ROOT = Path(__file__).resolve().parents[1]


class SmokeTests(unittest.TestCase):
    def test_model_listing_and_mismatched_model_ids(self):
        requests = []
        models = ["org/only", "org/other"]

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                requests.append((self.path, self.headers.get("Authorization")))
                data = json.dumps({"data": [{"id": name} for name in models]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, body["model"]))
                data = b'data: {"choices":[{"index":0,"delta":{"content":"{}"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, tempfile.TemporaryDirectory() as temp:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env = dict(os.environ, BENCH_MODEL="", BENCH_API_KEY="test-secret", BENCH_REASONING="",
                           BENCH_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1/chat/completions/")
                cmd = [sys.executable, str(ROOT / "run.py")]
                listed = subprocess.run([*cmd, "--list-models"], env=env, cwd=temp, capture_output=True, timeout=10)
                self.assertEqual(listed.returncode, 0, listed.stderr)
                self.assertEqual(listed.stdout.splitlines(), [b"org/only", b"org/other"])
                run = [*cmd, "--task", "python-review-overlay"]
                directory = Path(temp) / "results"
                for configured in ("", "custom-name"):
                    env["BENCH_MODEL"] = configured
                    mismatch = subprocess.run(run, env=env, cwd=temp, capture_output=True, timeout=10)
                    self.assertEqual(mismatch.returncode, 2)
                    self.assertIn(b"org/only", mismatch.stderr)
                    self.assertIn(b"org/other", mismatch.stderr)
                    self.assertNotIn(b"test-secret", mismatch.stderr)
                    self.assertFalse(directory.exists())
                self.assertEqual(requests, [("/v1/models", "Bearer test-secret")] * 3)

                models.pop()
                single = subprocess.run(run, env=env, cwd=temp, capture_output=True, timeout=10)
                self.assertEqual(single.returncode, 0, single.stderr)
                self.assertIn(b"org/only", single.stderr)
                self.assertIn(b"custom-name", single.stderr)
                self.assertNotIn(b"test-secret", single.stderr)
                header, progress, _ = single.stdout.partition(b"[1/1] python-review-overlay running")
                self.assertTrue(progress)
                self.assertIn(b"Model: 'org/only' (configured: 'custom-name')", header)
                self.assertIn(b"Reasoning: server default", header)
                self.assertNotIn(b"test-secret", single.stdout)
                self.assertEqual(requests[-1], ("/v1/chat/completions", "org/only"))
                path = next(directory.glob("org-only_python-review-overlay_*.json"))
                result = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(result["model"]["id"], "org/only")
                self.assertNotIn("request_id", result["model"])
                self.assertEqual(result["model"]["configured_id"], "custom-name")
                report = path.with_suffix(".md").read_text(encoding="utf-8")
                self.assertIn("Model: `org/only`", report)
                self.assertIn("Configured model ID: `custom-name`", report)

                del env["BENCH_MODEL"]
                auto = subprocess.run([*run, "--label", "Q4_K_M"], env=env, cwd=temp, capture_output=True, timeout=10)
                self.assertEqual(auto.returncode, 0, auto.stderr)
                self.assertIn(b"Label: 'Q4_K_M'", auto.stdout)
                self.assertNotIn(b"configured:", auto.stdout)
                self.assertEqual(requests[-1], ("/v1/chat/completions", "org/only"))
                path = next(directory.glob("org-only_python-review-overlay_Q4_K_M_*.json"))
                result = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(result["model"]["id"], "org/only")
                self.assertIsNone(result["model"]["configured_id"])
                self.assertNotIn("Configured model ID:", path.with_suffix(".md").read_text(encoding="utf-8"))
            finally:
                server.shutdown()
                thread.join()

    def test_unavailable_listing_does_not_block_completions_but_listing_is_strict(self):
        completions = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                status, body = self.server.discovery
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                completions.append(payload["model"])
                body = b'data: {"choices":[{"index":0,"delta":{"content":"{}"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, tempfile.TemporaryDirectory() as temp:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                env = dict(os.environ, BENCH_MODEL="configured", BENCH_API_KEY="", BENCH_REASONING="",
                           BENCH_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1")
                cmd = [sys.executable, str(ROOT / "run.py")]
                for response in ((403, b'denied'), (503, b'offline'), (200, b'{"models":[]}'),
                                 (200, b'{"data":[]}'), (200, b'{"data":[{"id":""}]}')):
                    with self.subTest(response=response):
                        server.discovery = response
                        completions.clear()
                        listed = subprocess.run([*cmd, "--list-models"], cwd=temp, env=env, capture_output=True, timeout=10)
                        self.assertEqual(listed.returncode, 2)
                        missing = subprocess.run([*cmd, "--language", "json"], cwd=temp, env=dict(env, BENCH_MODEL=""),
                                                 capture_output=True, timeout=10)
                        self.assertEqual(missing.returncode, 2)
                        self.assertIn(b"BENCH_MODEL", missing.stderr)
                        self.assertFalse(completions)
                        run = subprocess.run([*cmd, "--task", "python-review-overlay"], cwd=temp, env=env,
                                             capture_output=True, timeout=10)
                        self.assertEqual(run.returncode, 0, run.stderr)
                        self.assertIn(b"Warning: /models", run.stderr)
                        self.assertEqual(completions, ["configured"])
                        path = next(Path(temp, "results").glob("configured_python-review-overlay_*.json"))
                        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["model"]["id"], "configured")
                        path.unlink()
            finally:
                server.shutdown()
                thread.join()

    def test_same_second_reports_preserve_both_original_files(self):
        with tempfile.TemporaryDirectory() as temp:
            args = (Path(temp), "model", "full", "Q4", datetime(2026, 1, 1), "high", "8.2.0")
            original, report = _new_result_paths(*args)
            self.assertEqual(original.name, "model_full_high_Q4_v8.2.0_20260101_000000.json")
            self.assertEqual(report, original.with_suffix(".md"))
            original.write_text("{}", encoding="utf-8")
            report.write_text("first", encoding="utf-8")
            second, second_report = _new_result_paths(*args)
            self.assertNotEqual(original.stem, second.stem)
            self.assertEqual(second.stem, second_report.stem)
            self.assertEqual(original.read_text(encoding="utf-8"), "{}")
            self.assertEqual(report.read_text(encoding="utf-8"), "first")

    def test_concurrent_runs_produce_distinct_files_without_auth_or_inference_parameters(self):
        received = []
        tasks = json.loads((ROOT / "benchmarks/python/tasks.json").read_text(encoding="utf-8"))
        task = next(t for t in tasks if t["id"] == "python-review-overlay")
        answer = json.dumps({"selected_ids": task["review"]["answer_ids"]})

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                data = b'{"data":[{"id":"default"},{"id":"org/model:Q4"}]}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((body, self.headers.get("Authorization")))
                if "reasoning_effort" in body:
                    data = b'{"error":{"param":"reasoning_effort","code":"unsupported_value"}}'
                    self.send_response(400)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                chunks = [
                    {"choices": [{"index": 0, "delta": {"role": "assistant", "content": answer}, "finish_reason": None}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                    {"choices": [], "usage": {"prompt_tokens": 4, "completion_tokens": 3, "total_tokens": 7}},
                ]
                content = ''.join('data: ' + json.dumps(chunk) + '\n\n' for chunk in chunks) + 'data: [DONE]\n\n'
                data = content.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp:
                env = os.environ.copy()
                if os.name == "posix":
                    env["TZ"] = "CST-8"
                env.pop("BENCH_REASONING", None)
                env.update({"BENCH_MODEL": "default", "BENCH_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                            "BENCH_API_KEY": "", "OPENAI_API_KEY": "wrong-secret", "OPENAI_BASE_URL": "http://wrong"})
                command = [sys.executable, str(ROOT / "run.py"), "--task", "python-review-overlay",
                           "--model", "org/model:Q4", "--label", "Q4/test", "--rebuild"]
                processes = [subprocess.Popen(command, cwd=temp, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                             for _ in range(2)]
                # Reap both workers before asserting so a failure cannot leave the
                # other worker holding the temporary working directory on Windows.
                outputs = [process.communicate(timeout=30) for process in processes]
                for process, output in zip(processes, outputs):
                    self.assertEqual(process.returncode, 0, output)
                paths = sorted((Path(temp) / "results").glob("*.json"))
                reports = sorted((Path(temp) / "results").glob("*.md"))
                self.assertEqual(len(paths), 2)
                self.assertEqual(len(reports), 2)
                self.assertEqual(len({path.stem for path in paths}), 2)
                self.assertEqual({path.stem for path in paths}, {path.stem for path in reports})
                for path in paths:
                    self.assertTrue(path.name.startswith("org-model-Q4_python-review-overlay_Q4-test_"))
                    text = path.read_text()
                    result = json.loads(text)
                    started = datetime.fromisoformat(result["started_at"])
                    if os.name == "posix":
                        self.assertEqual(started.strftime("%z"), "+0800")
                    self.assertIn(f"_v{result['dataset']['version']}_{started:%Y%m%d_%H%M%S}", path.stem)
                    report = path.with_suffix(".md").read_text(encoding="utf-8")
                    self.assertIn(f"Started at: `{result['started_at']}`", report)
                    self.assertEqual(result["mode"], "python-review-overlay")
                    self.assertEqual(result["model"]["id"], "org/model:Q4")
                    self.assertEqual(result["model"]["configured_id"], "org/model:Q4")
                    self.assertNotIn("Configured model ID:", report)
                    self.assertEqual(result["status"], "Complete")
                    self.assertEqual(result["filters"], {"language": None, "task": "python-review-overlay"})
                    self.assertEqual(len(result["tasks"]), 1)
                    self.assertEqual(result["tasks"][0]["status"], "Passed")
                    self.assertIsNone(result["environment"]["docker"])
                    self.assertEqual(result["performance"]["prompt_tokens"], 4)
                    self.assertEqual(result["performance"]["completion_tokens"], 3)
                    self.assertEqual(result["performance"]["total_tokens"], 7)
                    self.assertEqual(result["label"], "Q4/test")
                    self.assertNotIn("wrong-secret", text)
                self.assertEqual(len(received), 2)
                for payload, authorization in received:
                    self.assertEqual(payload["model"], "org/model:Q4")
                    self.assertIsNone(authorization)
                    self.assertEqual(set(payload), {"model", "messages", "stream", "stream_options"})
                    self.assertTrue(payload["stream"])
                    self.assertEqual(payload["stream_options"], {"include_usage": True})

                for args in (["run"], ["--dataset", str(ROOT / "benchmarks")],
                             ["--task", "missing-task"],
                             ["--smoke", "--task", "python-review-overlay"]):
                    with self.subTest(args=args):
                        completed = subprocess.run([sys.executable, str(ROOT / "run.py"), *args],
                                                   cwd=temp, env=env, stdout=subprocess.PIPE,
                                                   stderr=subprocess.PIPE, timeout=30)
                        self.assertNotEqual(completed.returncode, 0, (completed.stdout, completed.stderr))
                self.assertEqual(len(received), 2)
                self.assertEqual(len(list((Path(temp) / "results").glob("*.json"))), 2)

                Path(temp, "config.toml").write_text('BENCH_REASONING = "xhigh"\n')
                rejected = subprocess.run([sys.executable, str(ROOT / "run.py"), "--language", "json"],
                                          cwd=temp, env=env, capture_output=True, timeout=10)
                self.assertEqual(rejected.returncode, 2)
                self.assertIn(b"API rejected reasoning_effort=xhigh", rejected.stderr)
                self.assertEqual(len(received), 3)
                self.assertEqual(received[-1][0]["reasoning_effort"], "xhigh")
                path = next(Path(temp, "results").glob("default_json_xhigh_*.json"))
                records = json.loads(path.read_text())["tasks"]
                self.assertEqual(records[0]["requests"][0]["reasoning_effort"], "xhigh")
                self.assertEqual([t["status"] for t in records], ["API Error"] + ["Skipped"] * 9)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
