"""Environment-only CLI, unique results, and safe continuation."""

import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from llm_coding_bench.cli import _configuration, _redact, main
from llm_coding_bench.results import score_details

ROOT = Path(__file__).resolve().parents[1]
DATASET = str(ROOT / "benchmarks")


def fake_task(task, connection, sandbox_runner):
    return {"id": task["id"], "version": task["version"], "kind": task["kind"],
            "language": task["language"], "category": task["category"],
            "difficulty": task["difficulty"], "status": "Passed",
            "metrics": {"task_completion_seconds": 0.1, "client_tokens_per_second": None}}


@contextlib.contextmanager
def working_directory(path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


class CliTests(unittest.TestCase):
    def test_redaction_marker_cannot_reveal_or_repeat_key(self):
        once = _redact("beforeREDACTEDafter", "REDACTED", True)
        self.assertEqual(once, "before*after")
        self.assertEqual(_redact(once, "REDACTED", True), once)
        self.assertEqual(_redact("REREDD", "RED", True), "RE*D")

    def test_config_defaults_exact_placeholders_and_literal_values(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "env-model", "BENCH_BASE_URL": "http://env/v1",
                             "BENCH_API_KEY": "env-secret", "OPENAI_API_KEY": "wrong"}, clear=True):
            self.assertEqual(_configuration(), {"BENCH_MODEL": "env-model", "BENCH_BASE_URL": "http://env/v1", "BENCH_API_KEY": "env-secret"})
            Path("config.toml").write_text('BENCH_MODEL = "$BENCH_MODEL"\nBENCH_BASE_URL = ""\nBENCH_API_KEY = ""\n')
            self.assertEqual(_configuration(), {"BENCH_MODEL": "env-model", "BENCH_BASE_URL": "", "BENCH_API_KEY": ""})
            Path("config.toml").write_text('BENCH_MODEL = "$BENCH_BASE_URL"\n')
            self.assertEqual(_configuration(), {"BENCH_MODEL": "$BENCH_BASE_URL", "BENCH_BASE_URL": "http://env/v1", "BENCH_API_KEY": "env-secret"})
            Path("config.toml").write_text('temperature = 1\n')
            with self.assertRaises(ValueError):
                _configuration()

    def test_literal_config_overrides_environment_and_empty_model_fails(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "env-model", "BENCH_BASE_URL": "http://env/v1",
                             "BENCH_API_KEY": "env-secret"}, clear=True):
            Path("config.toml").write_text('BENCH_MODEL = "literal-model"\nBENCH_BASE_URL = "http://literal/v1"\nBENCH_API_KEY = "literal-secret"\n')
            seen = []
            def evaluate(task, connection, sandbox_runner):
                seen.append(dict(connection))
                return fake_task(task, connection, sandbox_runner)
            args = ["run", "--dataset", DATASET, "--task", "typescript-review-discount"]
            with patch("llm_coding_bench.cli.execute_task", side_effect=evaluate):
                self.assertEqual(main(args), 0)
            self.assertEqual(seen[0]["model"], "literal-model")
            self.assertEqual(seen[0]["base_url"], "http://literal/v1")
            self.assertEqual(seen[0]["api_key"], "literal-secret")
            self.assertNotIn("literal-secret", next(Path("results").glob("*.json")).read_text())
            Path("config.toml").write_text('BENCH_MODEL = ""\n')
            self.assertEqual(main(args), 2)
            self.assertEqual(len(list(Path("results").glob("*.json"))), 1)

    def test_default_suite_is_full_and_key_is_redacted(self):
        secret = "private-api-key-123"
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture", "BENCH_API_KEY": secret}, clear=True):
            def evaluate(task, connection, sandbox_runner):
                value = fake_task(task, connection, sandbox_runner)
                value["raw_answer"] = "echo " + secret
                value["responses"] = [{"raw": '{"' + secret + '": "value"}'}]
                return value
            output = io.StringIO()
            with patch("llm_coding_bench.cli.execute_task", side_effect=evaluate), contextlib.redirect_stdout(output):
                self.assertEqual(main(["run", "--dataset", DATASET]), 0)
            path = next(Path("results").glob("*.json"))
            text = path.read_text()
            result = json.loads(text)
            self.assertEqual(len(result["tasks"]), 60)
            self.assertEqual(result["dataset"]["suite"], "full")
            self.assertNotIn(secret, text)
            self.assertNotIn(secret, path.with_suffix(".md").read_text())
            self.assertNotIn(secret, output.getvalue())

    def test_key_matching_status_does_not_corrupt_checkpoint(self):
        for secret in ("Skipped", "Passed"):
            with self.subTest(secret=secret), tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                    os.environ, {"BENCH_MODEL": "fixture", "BENCH_API_KEY": secret}, clear=True):
                args = ["run", "--dataset", DATASET, "--task", "typescript-review-discount", "--repeat", "2"]
                def evaluate(task, connection, sandbox_runner):
                    checkpoint = json.loads(next(Path("results").glob("*.json")).read_text())
                    self.assertIn("Skipped", [item["status"] for item in checkpoint["tasks"]])
                    return fake_task(task, connection, sandbox_runner)
                with patch("llm_coding_bench.cli.execute_task", side_effect=evaluate):
                    self.assertEqual(main(args), 0)
                path = next(Path("results").glob("*.json"))
                self.assertEqual([item["status"] for item in json.loads(path.read_text())["tasks"]], ["Passed", "Passed"])
                with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task) as run:
                    self.assertEqual(main(args + ["--resume", str(path)]), 0)
                    self.assertEqual(run.call_count, 0)

    def test_short_secret_is_removed_from_model_tool_metadata(self):
        secret = "xyZ"
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture", "BENCH_API_KEY": secret}, clear=True):
            def evaluate(task, connection, sandbox_runner):
                result = fake_task(task, connection, sandbox_runner)
                result["conversation"] = [{"role": "assistant", "tool_calls": [{"id": "prefixxyZ",
                    "type": "function", "function": {"name": "toolxyZ", "arguments": '{"xyZ":"xyZ"}'}}]}]
                result["tool_calls"] = [{"name": "toolxyZ", "arguments": {"keyxyZ": "valuexyZ"}}]
                return result
            args = ["run", "--dataset", DATASET, "--task", "typescript-review-discount"]
            with patch("llm_coding_bench.cli.execute_task", side_effect=evaluate):
                self.assertEqual(main(args), 0)
            path = next(Path("results").glob("*.json"))
            self.assertNotIn(secret, path.read_text())
            self.assertNotIn(secret, path.with_suffix(".md").read_text())

    def test_short_key_does_not_change_result_schema(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture", "BENCH_API_KEY": "a"}, clear=True):
            args = ["run", "--dataset", DATASET, "--task", "typescript-review-discount"]
            with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task):
                self.assertEqual(main(args), 0)
            result = json.loads(next(Path("results").glob("*.json")).read_text())
            self.assertEqual(result["tasks"][0]["status"], "Passed")
            self.assertEqual(result["model"]["id"], "fixture")

    def test_invalid_model_identity_does_not_leave_empty_result_files(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(os.environ, {}, clear=True):
            config = {"BENCH_MODEL": "invalid\ud800model", "BENCH_BASE_URL": "http://127.0.0.1/v1", "BENCH_API_KEY": ""}
            args = ["run", "--dataset", DATASET, "--task", "typescript-review-discount"]
            with patch("llm_coding_bench.cli._configuration", return_value=config):
                self.assertEqual(main(args), 2)
            self.assertFalse(list(Path("results").glob("*.json")))
            self.assertFalse(list(Path("results").glob("*.md")))

    def test_short_key_is_redacted_from_model_url_and_filenames(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "my-xyz-model", "BENCH_BASE_URL": "http://xyz.example/v1",
                             "BENCH_API_KEY": "xyz"}, clear=True):
            args = ["run", "--dataset", DATASET, "--task", "typescript-review-discount"]
            with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task):
                self.assertEqual(main(args), 0)
            path = next(Path("results").glob("*.json"))
            self.assertNotIn("xyz", path.name)
            self.assertNotIn("xyz", path.read_text())
            self.assertNotIn("xyz", path.with_suffix(".md").read_text())

    def test_resume_rejects_redacted_identity_collision(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "model-secret111", "BENCH_API_KEY": "secret111"}, clear=True):
            args = ["run", "--dataset", DATASET, "--task", "typescript-review-discount"]
            with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task):
                self.assertEqual(main(args), 0)
                path = next(Path("results").glob("*.json"))
                before = path.read_text()
                os.environ["BENCH_MODEL"] = "model-secret222"
                os.environ["BENCH_API_KEY"] = "secret222"
                self.assertEqual(main(args + ["--resume", str(path)]), 2)
                self.assertEqual(path.read_text(), before)

    def test_running_result_cannot_be_resumed_concurrently(self):
        entered = threading.Event()
        release = threading.Event()
        codes = []
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture"}, clear=True):
            args = ["run", "--dataset", DATASET, "--task", "typescript-review-discount"]
            def evaluate(task, connection, sandbox_runner):
                entered.set()
                if not release.wait(10):
                    raise RuntimeError("test did not release task")
                return fake_task(task, connection, sandbox_runner)
            with patch("llm_coding_bench.cli.execute_task", side_effect=evaluate):
                thread = threading.Thread(target=lambda: codes.append(main(args)))
                thread.start()
                try:
                    self.assertTrue(entered.wait(5))
                    path = next(Path("results").glob("*.json"))
                    self.assertEqual(main(args + ["--resume", str(path)]), 2)
                finally:
                    release.set()
                    thread.join(timeout=10)
                self.assertEqual(codes, [0])
                self.assertEqual(json.loads(path.read_text())["tasks"][0]["status"], "Passed")

    def test_missing_model_never_uses_openai_environment(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"OPENAI_MODEL": "wrong", "OPENAI_API_KEY": "wrong", "OPENAI_BASE_URL": "http://wrong"}, clear=True):
            error = io.StringIO()
            with contextlib.redirect_stderr(error):
                self.assertEqual(main(["run", "--dataset", DATASET]), 2)
            self.assertIn("BENCH_MODEL", error.getvalue())
            self.assertFalse(Path("results").exists())

    def test_defaults_and_unique_results_for_models_urls_and_labels(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "org/model:one", "OPENAI_API_KEY": "wrong"}, clear=True):
            captured = []
            def evaluate(task, connection, sandbox_runner):
                captured.append(dict(connection))
                return fake_task(task, connection, sandbox_runner)
            args = ["run", "--dataset", DATASET, "--task", "typescript-review-discount"]
            text = io.StringIO()
            with patch("llm_coding_bench.cli.execute_task", side_effect=evaluate), contextlib.redirect_stdout(text):
                self.assertEqual(main(args), 0)
                self.assertEqual(main(args), 0)
                os.environ["BENCH_MODEL"] = "other/model"
                os.environ["BENCH_BASE_URL"] = "https://other.example/v1"
                self.assertEqual(main(args + ["--label", "Q4/Heretic"]), 0)
            self.assertEqual(captured[0]["base_url"], "http://127.0.0.1:8000/v1")
            self.assertEqual(captured[0]["api_key"], "")
            self.assertNotIn("parameters", captured[0])
            paths = sorted(Path("results").glob("*.json"))
            self.assertEqual(len(paths), 3)
            self.assertEqual(len(list(Path("results").glob("*.md"))), 3)
            self.assertEqual(len({path.name for path in paths}), 3)
            results = [json.loads(path.read_text()) for path in paths]
            self.assertEqual({item["model"]["id"] for item in results}, {"org/model:one", "other/model"})
            self.assertIn("Q4/Heretic", [item["label"] for item in results])
            self.assertNotIn("Results:", text.getvalue())
            self.assertNotIn("Report:", text.getvalue())
            self.assertTrue(all(result["dataset"]["suite"] == "full" for result in results))

    def test_repeat_and_resume_validate_model_api_and_image(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture", "BENCH_BASE_URL": "http://localhost:8000/v1"}, clear=True):
            args = ["run", "--dataset", DATASET, "--task", "go-reverse-words", "--repeat", "2"]
            with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task) as run:
                self.assertEqual(main(args), 0)
                self.assertEqual(run.call_count, 2)
            result_path = next(Path("results").glob("*.json"))
            result = json.loads(result_path.read_text())
            self.assertEqual(result["details"]["repeats"]["statistics"]["overall"]["mean"], 100)
            result["tasks"][1]["status"] = "Skipped"
            result["tasks"][1]["reason"] = "not_started"
            result_path.write_text(json.dumps(result))
            with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task) as run:
                self.assertEqual(main(args + ["--resume", str(result_path)]), 0)
                self.assertEqual(run.call_count, 1)
            original = result_path.read_text()
            os.environ["BENCH_MODEL"] = "other"
            with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task) as run:
                self.assertEqual(main(args + ["--resume", str(result_path)]), 2)
                self.assertEqual(run.call_count, 0)
            self.assertEqual(result_path.read_text(), original)
            os.environ["BENCH_MODEL"] = "fixture"
            os.environ["BENCH_BASE_URL"] = "http://localhost:9999/v1"
            self.assertEqual(main(args + ["--resume", str(result_path)]), 2)
            self.assertEqual(result_path.read_text(), original)
            os.environ["BENCH_BASE_URL"] = "http://localhost:8000/v1"
            stored = json.loads(original)
            stored["environment"]["docker"] = {"image_id": "old"}
            result_path.write_text(json.dumps(stored))
            with patch("llm_coding_bench.cli.ensure_image", return_value={"image_id": "different"}):
                self.assertEqual(main(args + ["--resume", str(result_path)]), 2)

    def test_repeat_statistics_and_incomplete_are_separate(self):
        tasks = [{"id": "a", "kind": "coding", "status": "Passed", "repeat_index": 0},
                 {"id": "a", "kind": "coding", "status": "Compile Error", "repeat_index": 1}]
        stats = score_details(tasks, 2)["repeats"]
        self.assertEqual(stats["statistics"]["overall"], {"mean": 50, "stddev": 50, "min": 0, "max": 100})
        tasks[1]["status"] = "API Error"
        stats = score_details(tasks, 2)["repeats"]
        self.assertIsNone(stats["statistics"]["overall"])
        self.assertIsNone(stats["per_task"]["a"]["all_passed"])
