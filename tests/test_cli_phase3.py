"""CLI configuration, result safety, and incomplete-run behavior."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llm_coding_bench.api import APIError
from llm_coding_bench.cli import _configuration, _redact, load_dataset, main
from llm_coding_bench.results import dataset_hash
from llm_coding_bench.sandbox import SandboxError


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


class ReportTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(working_directory(directory))
        self.enterContext(patch("llm_coding_bench.workspace._ROOT", Path.cwd() / "tmp"))
        Path("config.toml").write_text("invalid TOML")
        Path("tmp").mkdir()
        Path("tmp/keep").write_text("keep")
        self.errors = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def test_preview_is_marked_and_does_not_create_results_or_clear_scratch(self):
        self.assertEqual(main(["--report"]), 0)
        preview = Path("results/preview.md")
        text = preview.read_text(encoding="utf-8")
        self.assertIn("PREVIEW ONLY", text)
        self.assertIn("## Failed Tasks", text)
        self.assertIn("## Code Review", text)
        self.assertIn("## Tool Calling", text)
        self.assertIn("## Performance", text)
        self.assertEqual(list(preview.parent.iterdir()), [preview])
        self.assertTrue(Path("tmp/keep").exists())
        self.assertEqual(main(["--report"]), 0)
        preview.write_text("real report")
        self.assertEqual(main(["--report"]), 2)
        self.assertEqual(preview.read_text(), "real report")

    def test_glob_and_explicit_paths_render_saved_scores_only_once(self):
        result = {"model": {"id": "saved"}, "dataset": {"sha256": "old-hash"}, "tasks": [],
                  "scores": {"overall": {"total": 4, "passed": 3, "percent": 75}}, "status": "Complete"}
        raw = json.dumps(result).encode()
        Path("some run.json").write_bytes(raw)
        Path("some run.md").write_text("old")
        Path("agent").mkdir()
        Path("agent/report.json").write_bytes(json.dumps(dict(result, agent="local")).encode())
        self.assertEqual(main(["--report", "*.json", "some run.json", "agent/report.json"]), 0)
        self.assertEqual(self.output.getvalue().count("some run.md"), 1)
        self.assertEqual(Path("some run.json").read_bytes(), raw)
        self.assertIn("75.00% (3/4)", Path("some run.md").read_text(encoding="utf-8"))
        self.assertIn("Agent: `local`", Path("agent/report.md").read_text(encoding="utf-8"))
        self.assertTrue(Path("tmp/keep").exists())

    def test_report_migrates_legacy_pair_once_using_saved_version(self):
        result = {"model": {"id": "org/demo"}, "mode": "full", "label": "Q4", "request_policy": {"reasoning_effort": "high"},
                  "started_at": "2026-01-02T03:04:05+08:00", "dataset": {"version": "6.0.0", "sha256": "old-hash"},
                  "tasks": [], "scores": {"overall": {"total": 0}}}
        legacy = Path("org-demo_full_high_Q4_20260102_030405_2.json")
        versioned = Path("org-demo_full_high_Q4_v6.0.0_20260102_030405.json")
        raw = json.dumps(result).encode()
        legacy.write_bytes(raw)
        legacy.with_suffix(".md").write_text("keep")
        versioned.write_bytes(raw)
        self.assertEqual(main(["--report", "*.json", legacy.name]), 0)
        self.assertFalse(legacy.exists())
        self.assertFalse(legacy.with_suffix(".md").exists())
        rebuilt = Path("org-demo_full_high_Q4_v6.0.0_20260102_030405_2.md")
        self.assertEqual(rebuilt.with_suffix(".json").read_bytes(), raw)
        self.assertEqual(rebuilt.read_bytes(), versioned.with_suffix(".md").read_bytes())
        self.assertIn("Dataset version: `6.0.0`", rebuilt.read_text(encoding="utf-8"))
        self.assertEqual(main(["--report", "*.json"]), 0)
        self.assertEqual(self.output.getvalue().count("Renamed:"), 1)

    def test_migration_preserves_original_pair_on_collision_or_write_failure(self):
        source = Path("model_full_20260102_030405.json")
        raw = json.dumps({"model": {"id": "model"}, "dataset": {"version": "7.0.0", "sha256": "hash"},
                          "tasks": [], "scores": {"overall": {"total": 0}}}).encode()
        source.write_bytes(raw)
        source.with_suffix(".md").write_text("old report")
        target = Path("model_full_v7.0.0_20260102_030405.json")
        for existing in (target, target.with_suffix(".md")):
            with self.subTest(existing=existing):
                existing.write_text("other run")
                self.assertEqual(main(["--report", source.name]), 2)
                self.assertEqual(existing.read_text(), "other run")
                existing.unlink()
        with patch("llm_coding_bench.reporting.write_text", side_effect=OSError("disk full")):
            self.assertEqual(main(["--report", source.name]), 2)
        self.assertEqual(source.read_bytes(), raw)
        self.assertEqual(source.with_suffix(".md").read_text(), "old report")
        self.assertFalse(target.exists())
        self.assertFalse(target.with_suffix(".md").exists())

    def test_bad_files_preserve_old_markdown_and_do_not_block_others(self):
        Path("a.json").write_text("broken")
        Path("a.md").write_text("keep")
        Path("b.json").write_text("{}")
        Path("c.json").write_text(json.dumps({"model": {"id": "valid"}, "dataset": {"sha256": "hash"},
                                               "tasks": [], "scores": {"overall": {"total": 0}}}))
        self.assertEqual(main(["--report", "missing*.json", ".", "*.json"]), 2)
        self.assertIn("missing*.json", self.errors.getvalue())
        self.assertIn("a.json", self.errors.getvalue())
        self.assertIn("b.json", self.errors.getvalue())
        self.assertEqual(Path("a.md").read_text(), "keep")
        self.assertFalse(Path("b.md").exists())
        self.assertIn("Model: `valid`", Path("c.md").read_text(encoding="utf-8"))

    def test_report_conflicts_with_run_options(self):
        for flag in ("--native", "--rebuild", "--smoke", "--list-models"):
            with self.subTest(flag=flag), self.assertRaises(SystemExit) as error:
                main(["--report", flag])
            self.assertEqual(error.exception.code, 2)
        self.assertFalse(Path("results").exists())


class RebuildTests(unittest.TestCase):
    def test_standalone_rebuild_skips_benchmark_setup(self):
        image = {"image_name": "llm-coding-bench:latest", "toolchains": {"python": "Python 3.13"}}
        with (
            tempfile.TemporaryDirectory() as temp, working_directory(temp),
            patch("llm_coding_bench.cli.check_docker"),
            patch("llm_coding_bench.cli.ensure_image", return_value=image) as build,
            patch("llm_coding_bench.workspace._ROOT", Path(temp).resolve() / "tmp"),
            contextlib.redirect_stdout(io.StringIO()) as log,
        ):
            Path("config.toml").write_text("invalid TOML")
            marker = Path("tmp/keep")
            marker.parent.mkdir()
            marker.write_text("keep")
            self.assertEqual(main(["--rebuild"]), 0)
            build.assert_called_once_with(rebuild=True)
            self.assertIn(image["image_name"], log.getvalue())
            self.assertIn("Python 3.13", log.getvalue())
            self.assertTrue(marker.exists())
            self.assertFalse(Path("results").exists())

    def test_standalone_rebuild_reports_failure(self):
        with (
            patch("llm_coding_bench.cli.check_docker"),
            patch("llm_coding_bench.cli.ensure_image", side_effect=SandboxError("build failed")),
            contextlib.redirect_stderr(io.StringIO()) as errors,
        ):
            self.assertEqual(main(["--rebuild"]), 2)
            self.assertIn("build failed", errors.getvalue())


class DiscoveryTests(unittest.TestCase):
    def test_listing_timeout_and_redaction(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "alias", "BENCH_API_KEY": "private-key"}, clear=True), patch(
                "llm_coding_bench.cli.list_models") as discover, patch(
                "llm_coding_bench.cli.execute_task", side_effect=fake_task) as execute, contextlib.redirect_stderr(io.StringIO()) as errors:
            discover.side_effect = APIError("Timed out", 1, "total_timeout")
            self.assertEqual(main(["--list-models"]), 2)
            self.assertFalse(Path("results").exists())
            self.assertEqual(main(["--task", "python-review-overlay"]), 0)
            self.assertEqual(execute.call_args.args[1]["model"], "alias")
            self.assertIn("Warning: /models failed (total_timeout)", errors.getvalue())
            discover.side_effect = None
            discover.return_value = ["org/private-key"]
            self.assertEqual(main(["--task", "python-review-overlay", "--label", "mapped"]), 0)
            self.assertEqual(execute.call_args.args[1]["model"], "org/private-key")
            path = next(Path("results").glob("*_mapped_*.json"))
            model = json.loads(path.read_text())["model"]
            self.assertEqual(model["id"], "org/*")
            self.assertEqual(model["configured_id"], "alias")
            self.assertNotIn("private-key", path.name)
            self.assertNotIn("private-key", path.with_suffix(".md").read_text())
            self.assertNotIn("private-key", errors.getvalue())


class CliTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("llm_coding_bench.cli.list_models", return_value=[]))
        self.enterContext(patch("llm_coding_bench.cli.check_docker"))

    def test_redaction_marker_cannot_reveal_or_repeat_key(self):
        once = _redact("beforeREDACTEDafter", "REDACTED", True)
        self.assertEqual(once, "before*after")
        self.assertEqual(_redact(once, "REDACTED", True), once)
        self.assertEqual(_redact("REREDD", "RED", True), "RE*D")

    def test_config_defaults_exact_placeholders_and_literal_values(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "env-model", "BENCH_BASE_URL": "http://env/v1",
                             "BENCH_API_KEY": "env-secret", "BENCH_TIMEOUT": "9", "OPENAI_API_KEY": "wrong"}, clear=True):
            expected = {"BENCH_MODEL": "env-model", "BENCH_BASE_URL": "http://env/v1",
                        "BENCH_API_KEY": "env-secret", "BENCH_TIMEOUT": 600, "BENCH_REASONING": "", "BENCH_LABEL": ""}
            self.assertEqual(_configuration(), expected)
            Path("config.toml").write_text('BENCH_MODEL = "$BENCH_MODEL"\nBENCH_BASE_URL = ""\nBENCH_API_KEY = ""\n')
            self.assertEqual(_configuration(), {**expected, "BENCH_BASE_URL": "", "BENCH_API_KEY": ""})
            Path("config.toml").write_text('BENCH_MODEL = "$BENCH_BASE_URL"\n')
            self.assertEqual(_configuration(), {**expected, "BENCH_MODEL": "$BENCH_BASE_URL"})
            Path("config.toml").write_text('temperature = 1\n')
            with self.assertRaises(ValueError):
                _configuration()

    def test_label_precedence_and_omission(self):
        for setting, flags, expected in (("$BENCH_LABEL", [], "env"), ("Q4", [], "Q4"),
                                         ("Q4", ["--label", "Q8"], "Q8"), ("Q4", ["--label", ""], None),
                                         ("", [], None)):
            with self.subTest(setting=setting, flags=flags), tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                    os.environ, {"BENCH_MODEL": "fixture", "BENCH_LABEL": "env"}, clear=True):
                Path("config.toml").write_text(f'BENCH_LABEL = "{setting}"\n')
                with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task):
                    self.assertEqual(main(["--task", "python-review-overlay", *flags]), 0)
                path = next(Path("results").glob("*.json"))
                self.assertEqual(json.loads(path.read_text())["label"], expected)
                report = path.with_suffix(".md").read_text(encoding="utf-8")
                prefix = "fixture_python-review-overlay_"
                if expected:
                    prefix += expected + "_"
                    self.assertIn(f"Label: `{expected}`", report)
                else:
                    self.assertNotIn("Label:", report)
                self.assertRegex(path.name, rf"^{prefix}v\d+\.\d+\.\d+_\d{{8}}_\d{{6}}\.json$")

    def test_smoke_defaults_to_none_unless_explicitly_overridden(self):
        for flags, expected in (([], "none"), (["-n"], "none"), (["--reasoning", "high"], "high"),
                                (["-n", "--reasoning", "low"], "low")):
            with (
                self.subTest(flags=flags), tempfile.TemporaryDirectory() as temp, working_directory(temp),
                patch.dict(os.environ, {"BENCH_MODEL": "fixture", "BENCH_REASONING": "max"}, clear=True),
                patch("llm_coding_bench.workspace._ROOT", Path.cwd() / "tmp"),
                patch("llm_coding_bench.cli.check_native", return_value={"platform": "test"}),
                patch("llm_coding_bench.cli.execute_task", side_effect=fake_task) as execute,
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                self.assertEqual(main(["--smoke", *flags]), 0)
                for call in execute.call_args_list:
                    self.assertEqual(call.args[1]["reasoning_effort"], expected)
                self.assertIn(f"Reasoning: {expected} |", output.getvalue())
                path = next(Path("results").glob(f"fixture_smoke_{expected}_*.json"))
                self.assertEqual(json.loads(path.read_text())["request_policy"]["reasoning_effort"], expected)
                self.assertIn(f"Reasoning: `{expected}`", path.with_suffix(".md").read_text(encoding="utf-8"))

    def test_reasoning_precedence_and_omission(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture", "BENCH_REASONING": "low"}, clear=True):
            for setting, flags, effort in (("$BENCH_REASONING", [], "low"), ("high", [], "high"),
                                            ("max", [], "max"), ("xhigh", ["--reasoning", "max"], "max"),
                                            ("medium", ["--reasoning", "none"], "none"), ("", [], "")):
                with self.subTest(setting=setting, flags=flags):
                    Path("config.toml").write_text(f'BENCH_REASONING = "{setting}"\n')
                    with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task) as execute, \
                            contextlib.redirect_stdout(io.StringIO()) as output:
                        self.assertEqual(main(["--task", "python-review-overlay", *flags]), 0)
                    self.assertIn(f"Reasoning: {effort or 'server default'} | Label: N/A", output.getvalue())
                    connection = execute.call_args.args[1]
                    prefix = "fixture_python-review-overlay_"
                    if effort:
                        prefix += effort + "_"
                    path = next(Path("results").glob(prefix + "v*_[0-9]*.json"))
                    policy = json.loads(path.read_text())["request_policy"]
                    report = path.with_suffix(".md").read_text(encoding="utf-8")
                    if effort:
                        self.assertEqual(connection["reasoning_effort"], effort)
                        self.assertEqual(policy["reasoning_effort"], effort)
                        self.assertIn(f"Reasoning: `{effort}`", report)
                    else:
                        self.assertNotIn("reasoning_effort", connection)
                        self.assertNotIn("reasoning_effort", policy)
                        self.assertIn("Reasoning: `server default`", report)

    def test_invalid_reasoning_fails_before_discovery(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture"}, clear=True), patch("llm_coding_bench.cli._check_model") as check:
            for value in ('"maximum"', 'true'):
                Path("config.toml").write_text(f"BENCH_REASONING = {value}\n")
                self.assertEqual(main([]), 2)
            check.assert_not_called()
            self.assertFalse(Path("results").exists())

    def test_timeout_requires_positive_integer_and_reaches_request_policy(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture"}, clear=True):
            for value in ('0', '-1', 'true', '1.5', '"600"', '"$BENCH_TIMEOUT"'):
                with self.subTest(value=value):
                    Path("config.toml").write_text(f"BENCH_TIMEOUT = {value}\n")
                    with self.assertRaises(ValueError):
                        _configuration()
                    with patch("llm_coding_bench.cli.execute_task") as execute:
                        self.assertEqual(main(["--task", "python-review-overlay"]), 2)
                        execute.assert_not_called()
                    self.assertFalse(Path("results").exists())
            Path("config.toml").write_text("BENCH_TIMEOUT = 42\n")
            seen = []
            def evaluate(task, connection, sandbox_runner):
                seen.append(dict(connection))
                return fake_task(task, connection, sandbox_runner)
            with patch("llm_coding_bench.cli.execute_task", side_effect=evaluate):
                self.assertEqual(main(["--task", "python-review-overlay"]), 0)
            result = json.loads(next(Path("results").glob("*.json")).read_text())
            self.assertEqual(seen[0]["timeout"], 42)
            self.assertEqual(result["request_policy"]["timeout"], 42)

    def test_literal_config_overrides_environment_when_discovery_is_empty(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "env-model", "BENCH_BASE_URL": "http://env/v1",
                             "BENCH_API_KEY": "env-secret"}, clear=True):
            Path("config.toml").write_text('BENCH_MODEL = "literal-model"\nBENCH_BASE_URL = "http://literal/v1"\nBENCH_API_KEY = "literal-secret"\n')
            seen = []
            def evaluate(task, connection, sandbox_runner):
                seen.append(dict(connection))
                return fake_task(task, connection, sandbox_runner)
            args = ["--task", "python-review-overlay"]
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
                self.assertEqual(main([]), 0)
            path = next(Path("results").glob("*.json"))
            text = path.read_text()
            result = json.loads(text)
            self.assertEqual(len(result["tasks"]), 40)
            self.assertEqual(result["scores"]["coding"]["total"], 30)
            self.assertEqual(result["scores"]["tool_calling"]["total"], 10)
            self.assertEqual(result["mode"], "full")
            self.assertEqual(output.getvalue().count("Model: 'fixture'"), 1)
            self.assertIn("Mode: full | Tasks: 40 | Backend: Docker | Timeout: 600s", output.getvalue())
            dataset = Path(__file__).resolve().parents[1] / "benchmarks"
            manifest, tasks = load_dataset(dataset)
            experts = sum(task["difficulty"] == "expert" for task in tasks)
            self.assertEqual(result["dataset"]["version"], manifest["version"])
            self.assertEqual(result["dataset"]["sha256"], dataset_hash(dataset))
            self.assertEqual(result["details"]["breakdowns"]["difficulty"]["expert"]["total"], experts)
            report = path.with_suffix(".md").read_text(encoding="utf-8")
            self.assertIn(f"Dataset version: `{manifest['version']}`", report)
            self.assertIn(result["dataset"]["sha256"], report)
            self.assertIn(f"| expert | 100.00% ({experts}/{experts})", report)
            self.assertIn("| problem diagnosis | 100.00% (6/6)", report)
            self.assertIn("| context understanding | 100.00% (3/3)", report)
            self.assertNotIn("## Failed Tasks", report)
            self.assertNotIn("## Unresolved Tasks", report)
            self.assertEqual(result["status"], "Complete")
            self.assertNotIn(secret, text)
            self.assertNotIn(secret, path.with_suffix(".md").read_text())
            self.assertNotIn(secret, output.getvalue())

    def test_key_matching_status_does_not_corrupt_checkpoint(self):
        for secret in ("Skipped", "Passed"):
            with self.subTest(secret=secret), tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                    os.environ, {"BENCH_MODEL": "fixture", "BENCH_API_KEY": secret}, clear=True):
                def evaluate(task, connection, sandbox_runner):
                    checkpoint = json.loads(next(Path("results").glob("*.json")).read_text())
                    self.assertEqual(checkpoint["tasks"][0]["status"], "Skipped")
                    return fake_task(task, connection, sandbox_runner)
                with patch("llm_coding_bench.cli.execute_task", side_effect=evaluate):
                    self.assertEqual(main(["--task", "python-review-overlay"]), 0)
                self.assertEqual(json.loads(next(Path("results").glob("*.json")).read_text())["tasks"][0]["status"], "Passed")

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
            with patch("llm_coding_bench.cli.execute_task", side_effect=evaluate):
                self.assertEqual(main(["--task", "python-review-overlay"]), 0)
            path = next(Path("results").glob("*.json"))
            self.assertNotIn(secret, path.read_text())
            self.assertNotIn(secret, path.with_suffix(".md").read_text())

    def test_short_key_does_not_change_result_schema(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture", "BENCH_API_KEY": "a"}, clear=True):
            with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task):
                self.assertEqual(main(["--task", "python-review-overlay"]), 0)
            result = json.loads(next(Path("results").glob("*.json")).read_text())
            self.assertEqual(result["tasks"][0]["status"], "Passed")
            self.assertEqual(result["model"]["id"], "fixture")

    def test_invalid_model_identity_does_not_leave_empty_result_files(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(os.environ, {}, clear=True):
            config = {"BENCH_MODEL": "invalid\ud800model", "BENCH_BASE_URL": "http://127.0.0.1/v1", "BENCH_API_KEY": "", "BENCH_TIMEOUT": 600}
            with patch("llm_coding_bench.cli._configuration", return_value=config):
                self.assertEqual(main(["--task", "python-review-overlay"]), 2)
            self.assertFalse(list(Path("results").glob("*.json")))
            self.assertFalse(list(Path("results").glob("*.md")))

    def test_short_key_is_redacted_from_model_url_and_filenames(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "my-xyz-model", "BENCH_BASE_URL": "http://xyz.example/v1",
                             "BENCH_API_KEY": "xyz"}, clear=True):
            with patch("llm_coding_bench.cli.execute_task", side_effect=fake_task):
                self.assertEqual(main(["--task", "python-review-overlay"]), 0)
            path = next(Path("results").glob("*.json"))
            self.assertNotIn("xyz", path.name)
            self.assertNotIn("xyz", path.read_text())
            self.assertNotIn("xyz", path.with_suffix(".md").read_text())

    def test_missing_model_never_uses_openai_environment(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"OPENAI_MODEL": "wrong", "OPENAI_API_KEY": "wrong", "OPENAI_BASE_URL": "http://wrong"}, clear=True):
            error = io.StringIO()
            with contextlib.redirect_stderr(error):
                self.assertEqual(main([]), 2)
            self.assertIn("BENCH_MODEL", error.getvalue())
            self.assertFalse(Path("results").exists())

    def test_defaults_and_unique_results_for_models_urls_and_labels(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "org/model:one", "OPENAI_API_KEY": "wrong"}, clear=True):
            captured = []
            def evaluate(task, connection, sandbox_runner):
                captured.append(dict(connection))
                return fake_task(task, connection, sandbox_runner)
            args = ["--task", "python-review-overlay"]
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
            self.assertTrue(all(result["mode"] == "python-review-overlay" for result in results))

    def test_selection_conflicts_and_unknown_values_fail_before_api(self):
        invalid = (["--smoke", "--language", "go"], ["--smoke", "--task", "go-health-gate"],
                   ["--language", "go", "--task", "go-health-gate"],
                   ["--language", "not-a-language"], ["--task", "not-a-task"],
                   ["--language", "bash"], ["--language", "typescript"],
                   ["--language", "smoke"], ["--task", "smoke"], ["--model", "  "],
                   ["--list-models", "--model", "fixture"], ["--list-models", "--smoke"])
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture"}, clear=True):
            for args in invalid:
                with self.subTest(args=args), patch("llm_coding_bench.cli.execute_task") as execute, contextlib.redirect_stderr(io.StringIO()):
                    try:
                        code = main(args)
                    except SystemExit as exc:
                        code = exc.code
                    self.assertEqual(code, 2)
                    execute.assert_not_called()
                    self.assertFalse(Path("results").exists())

    def test_first_api_error_stops_before_next_task(self):
        def unavailable(task, connection, sandbox_runner):
            record = fake_task(task, connection, sandbox_runner)
            record.update(status="API Error", reason="connect_timeout", api_attempts=3, responses=[])
            return record

        error = io.StringIO()
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture"}, clear=True), patch(
                "llm_coding_bench.cli.execute_task", side_effect=unavailable) as execute, contextlib.redirect_stderr(error):
            self.assertEqual(main(["--language", "go"]), 2)
            self.assertEqual(execute.call_count, 1)
            path = next(Path("results").glob("*.json"))
            result = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "Incomplete")
            self.assertEqual([t["status"] for t in result["tasks"]], ["API Error"] + ["Skipped"] * 9)
            self.assertIsNone(result["scores"]["overall"]["percent"])
            self.assertIn(result["tasks"][0]["id"], result["stop_reason"])
            self.assertIn("connect_timeout", result["stop_reason"])
            self.assertIn(result["stop_reason"], error.getvalue())
            self.assertIn(result["stop_reason"], path.with_suffix(".md").read_text(encoding="utf-8"))

    def test_transport_error_after_tool_reply_stops_and_preserves_previous_results(self):
        def evaluate(task, connection, sandbox_runner):
            record = fake_task(task, connection, sandbox_runner)
            if execute.call_count == 2:
                record.update(status="Failed", reason="incorrect_tool_result")
            elif execute.call_count == 3:
                record.update(status="API Error", reason="transport_error",
                              responses=[{"attempts": 1, "duration_seconds": 0.1}])
            return record

        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture"}, clear=True), patch(
                "llm_coding_bench.cli.execute_task", side_effect=evaluate) as execute:
            self.assertEqual(main(["--language", "json"]), 2)
            self.assertEqual(execute.call_count, 3)
            result = json.loads(next(Path("results").glob("*.json")).read_text(encoding="utf-8"))
            self.assertEqual([t["status"] for t in result["tasks"]],
                             ["Passed", "Failed", "API Error"] + ["Skipped"] * 7)
            self.assertIn("transport_error", result["stop_reason"])

    def test_interrupt_saves_completed_tasks_and_incomplete_report(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture"}, clear=True):
            calls = []
            def evaluate(task, connection, sandbox_runner):
                calls.append(task["id"])
                if len(calls) == 2:
                    raise KeyboardInterrupt
                return fake_task(task, connection, sandbox_runner)
            with patch("llm_coding_bench.cli.execute_task", side_effect=evaluate):
                self.assertEqual(main(["--smoke"]), 130)
            path = next(Path("results").glob("*.json"))
            result = json.loads(path.read_text())
            self.assertEqual(result["status"], "Incomplete")
            self.assertEqual(result["mode"], "smoke")
            self.assertEqual(result["tasks"][0]["status"], "Passed")
            self.assertEqual([task["status"] for task in result["tasks"][1:]], ["Skipped"] * 3)
            self.assertIn("Incomplete", path.with_suffix(".md").read_text())
            self.assertIsNone(result["scores"]["overall"]["percent"])

    def test_image_build_failure_is_cached_but_tools_continue(self):
        with tempfile.TemporaryDirectory() as temp, working_directory(temp), patch.dict(
                os.environ, {"BENCH_MODEL": "fixture"}, clear=True):
            def evaluate(task, connection, sandbox_runner):
                record = fake_task(task, connection, sandbox_runner)
                if task["kind"] == "coding":
                    record.update(sandbox_runner(task, "candidate"))
                return record
            with patch("llm_coding_bench.cli.execute_task", side_effect=evaluate), patch(
                    "llm_coding_bench.cli.ensure_image", side_effect=SandboxError("build failed")) as ensure:
                self.assertEqual(main(["--smoke", "--rebuild"]), 2)
            ensure.assert_called_once_with(rebuild=True)
            result = json.loads(next(Path("results").glob("*.json")).read_text())
            self.assertEqual(result["status"], "Incomplete")
            self.assertEqual([task["status"] for task in result["tasks"]],
                             ["Infrastructure Error"] * 3 + ["Passed"])
            self.assertIsNone(result["environment"]["docker"])
            self.assertIsNone(result["scores"]["overall"]["percent"])
