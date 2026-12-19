import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from llm_coding_bench.cli import main


class SmokeTests(unittest.TestCase):
    def test_mock_api_and_missing_sandbox(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if "tools" in payload:
                    tool_messages = [m for m in payload["messages"] if m["role"] == "tool"]
                    if not tool_messages:
                        msg = {"role": "assistant", "tool_calls": [{"id": "1", "type": "function", "function": {"name": "get_inventory", "arguments": '{"sku":"MUG-7"}'}}]}
                    elif len(tool_messages) == 1:
                        msg = {"role": "assistant", "tool_calls": [{"id": "2", "type": "function", "function": {"name": "quote_shipping", "arguments": '{"weight_grams":350,"country":"US"}'}}]}
                    else:
                        msg = {"role": "assistant", "content": '{"sku":"MUG-7","in_stock":true,"shipping_cents":475}'}
                elif "Candidates:" in payload["messages"][1]["content"]:
                    msg = {"role": "assistant", "content": '{"selected_ids":["A"]}'}
                else:
                    msg = {"role": "assistant", "content": "example source"}
                data = json.dumps({"choices": [{"message": msg}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temp, patch.dict("os.environ", {"BENCH_TEST_KEY": "super-secret-value", "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                config = Path(temp) / "models.toml"
                config.write_text(f'[models.test]\nid="mock"\nbase_url="http://127.0.0.1:{server.server_port}/v1"\napi_key_env="BENCH_TEST_KEY"\n')
                output = Path(temp) / "result.json"
                self.assertEqual(main(["run", "--config", str(config), "--model", "test", "--output", str(output)]), 2)
                text = output.read_text()
                result = json.loads(text)
                self.assertNotIn("super-secret-value", text)
                self.assertEqual(len(result["tasks"]), 6)
                self.assertIsNone(result["scores"]["overall"]["percent"])
                self.assertEqual(result["scores"]["overall"]["unresolved"], 4)
                self.assertEqual(result["scores"]["tool_calling"]["percent"], 100)
                self.assertTrue(output.with_suffix(".md").exists())
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
