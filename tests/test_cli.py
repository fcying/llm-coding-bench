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

ROOT = Path(__file__).resolve().parents[1]


class SmokeTests(unittest.TestCase):
    def test_concurrent_runs_produce_distinct_files_without_auth_or_inference_parameters(self):
        received = []
        tasks = json.loads((ROOT / "benchmarks/python/tasks.json").read_text(encoding="utf-8"))
        task = next(t for t in tasks if t["id"] == "python-review-overlay")
        answer = json.dumps({"selected_ids": task["review"]["answer_ids"]})

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((body, self.headers.get("Authorization")))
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
                env.update({"BENCH_MODEL": "org/model:Q4", "BENCH_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                            "BENCH_API_KEY": "", "OPENAI_API_KEY": "wrong-secret", "OPENAI_BASE_URL": "http://wrong"})
                command = [sys.executable, str(ROOT / "run.py"), "--task", "python-review-overlay",
                           "--label", "Q4/test", "--rebuild"]
                processes = [subprocess.Popen(command, cwd=temp, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                             for _ in range(2)]
                for process in processes:
                    stdout, stderr = process.communicate(timeout=30)
                    self.assertEqual(process.returncode, 0, (stdout, stderr))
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
                    self.assertIn(started.strftime("%Y%m%d_%H%M%S"), path.stem)
                    report = path.with_suffix(".md").read_text(encoding="utf-8")
                    self.assertIn(f"Started at: `{result['started_at']}`", report)
                    self.assertEqual(result["mode"], "python-review-overlay")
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
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
