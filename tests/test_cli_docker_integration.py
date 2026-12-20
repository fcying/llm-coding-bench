"""Real Docker and loopback-API integration; no model service required."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get("LCB_DOCKER_INTEGRATION") == "1", "Docker integration is opt-in")
class DockerCliIntegrationTests(unittest.TestCase):
    def test_reference_answer_through_api_cli_docker_and_result(self):
        source = (ROOT / "benchmarks/python/log-level/reference.py").read_text(encoding="utf-8")
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((payload, self.headers.get("Authorization")))
                chunks = [
                    {"choices": [{"index": 0, "delta": {"content": source}, "finish_reason": None}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                    {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}},
                ]
                data = (''.join('data: ' + json.dumps(chunk) + '\n\n' for chunk in chunks) + 'data: [DONE]\n\n').encode()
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
                env.update({"BENCH_MODEL": "fixture-not-a-model", "BENCH_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                            "BENCH_API_KEY": ""})
                command = [sys.executable, str(ROOT / "run.py"), "--task", "python-log-level"]
                completed = subprocess.run(command, cwd=temp, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
                self.assertEqual(completed.returncode, 0, (completed.stdout, completed.stderr))
                files = list((Path(temp) / "results").glob("*.json"))
                self.assertEqual(len(files), 1)
                result = json.loads(files[0].read_text())
                self.assertEqual(result["mode"], "python-log-level")
                self.assertEqual(result["status"], "Complete")
                self.assertEqual(result["filters"], {"language": None, "task": "python-log-level"})
                self.assertEqual(len(result["tasks"]), 1)
                task = result["tasks"][0]
                self.assertEqual(task["status"], "Passed")
                self.assertEqual(task["execution"]["passed"], task["execution"]["total"])
                self.assertTrue(result["environment"]["docker"]["image_id"].startswith("sha256:"))
                self.assertTrue(files[0].with_suffix(".md").exists())
                self.assertEqual(len(requests), 1)
                self.assertIsNone(requests[0][1])
                self.assertEqual(set(requests[0][0]), {"model", "messages", "stream", "stream_options"})
                self.assertTrue(requests[0][0]["stream"])
                self.assertEqual(requests[0][0]["stream_options"], {"include_usage": True})
                self.assertEqual(result["performance"]["prompt_tokens"], 20)
                self.assertEqual(result["performance"]["completion_tokens"], 10)
                self.assertEqual(result["performance"]["total_tokens"], 30)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
