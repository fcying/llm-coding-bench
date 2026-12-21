"""Host execution, dependency checks and explicit opt-in."""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_api import handler_for, reply, server_for

from llm_coding_bench.cli import main, prepare_environment
from llm_coding_bench.native import run_native
from llm_coding_bench.sandbox import SandboxError

ROOT = Path(__file__).resolve().parents[1]


class EnvironmentTests(unittest.TestCase):
    def test_missing_tools_stop_before_model_discovery_or_report(self):
        with (tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory),
              patch.dict(os.environ, {"BENCH_MODEL": "sample"}, clear=True),
              patch("llm_coding_bench.native.shutil.which", return_value=None),
              patch("llm_coding_bench.sandbox.subprocess.run", side_effect=FileNotFoundError),
              patch("llm_coding_bench.workspace._ROOT", Path.cwd() / "tmp"),
              patch("llm_coding_bench.cli.list_models") as discover):
            for args, missing in (([], ["Docker CLI not found"]), (["-n"], ["gcc", "go"]),
                                  (["--native", "--language", "go"], ["go"])):
                with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()) as error:
                    self.assertEqual(main(args), 2)
                    for name in missing:
                        self.assertIn(name, error.getvalue())
                    if "--language" in args:
                        self.assertNotIn("gcc", error.getvalue())
                    discover.assert_not_called()
                    self.assertFalse(Path("results").exists())

    def test_disconnected_and_non_linux_engines(self):
        for status, output, expected in ((1, b"", "daemon"), (0, b"windows\n", "Linux containers")):
            response = subprocess.CompletedProcess([], status, output)
            with patch("llm_coding_bench.sandbox._control", return_value=response), self.assertRaisesRegex(
                    SandboxError, expected):
                prepare_environment([{"kind": "coding", "language": "Go"}], False)

    def test_new_run_clears_only_project_tmp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "tmp"
            stale = root / "nested" / "old"
            stale.parent.mkdir(parents=True)
            outside = root.parent / "other"
            outside.write_text("keep")
            with patch("llm_coding_bench.workspace._ROOT", root):
                for _ in range(2):
                    stale.parent.mkdir(exist_ok=True)
                    stale.write_text("old")
                    prepare_environment([], False)
                    self.assertFalse(stale.exists())
                    self.assertEqual(outside.read_text(), "keep")

    def test_cleanup_rejects_linked_root_and_unlinks_nested_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "tmp"
            outside = root.parent / "other"
            outside.mkdir()
            marker = outside / "data"
            marker.write_text("keep")
            try:
                root.symlink_to(outside, target_is_directory=True)
            except OSError:
                self.skipTest("Directory symlinks unavailable")
            with patch("llm_coding_bench.workspace._ROOT", root):
                with self.assertRaises(ValueError):
                    prepare_environment([], False)
                root.unlink()
                root.mkdir()
                (root / "link").symlink_to(outside, target_is_directory=True)
                prepare_environment([], False)
                self.assertEqual(marker.read_text(), "keep")
                self.assertFalse((root / "link").exists())

    def test_workspace_accepts_an_alias_in_the_parent_path(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            (parent / "nested").mkdir()
            root = parent / "nested" / ".." / "tmp"
            with patch("llm_coding_bench.workspace._ROOT", root):
                prepare_environment([], False)
                self.assertTrue((parent / "tmp").is_dir())
                self.assertFalse((parent / "nested" / "tmp").exists())

    def test_native_conflicts(self):
        for flag in ("--rebuild", "--list-models"):
            with self.assertRaises(SystemExit) as error, contextlib.redirect_stderr(io.StringIO()):
                main([flag, "-n"])
            self.assertEqual(error.exception.code, 2)

    def test_native_api_without_compilers_or_docker(self):
        source = (ROOT / "benchmarks/python/log-level/reference.py").read_text(encoding="utf-8")

        def respond(handler, _body):
            event = {"choices": [{"index": 0, "delta": {"content": source}, "finish_reason": "stop"}]}
            reply(handler, 200, f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n".encode(), "text/event-stream")

        with tempfile.TemporaryDirectory() as directory, server_for(handler_for(respond)) as url:
            env = dict(os.environ, BENCH_MODEL="sample", BENCH_API_KEY="", BENCH_LABEL="", BENCH_REASONING="",
                       BENCH_BASE_URL=url, PATH="")
            command = [sys.executable, str(ROOT / "run.py"), "--native", "--task", "python-log-level"]
            run = subprocess.run(command, check=False, cwd=directory, env=env, capture_output=True, timeout=15)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn(b"Backend: Native", run.stdout)
            path = next(Path(directory, "results").glob("*.json"))
            self.assertRegex(path.name, r"_python-log-level_v\d+\.\d+\.\d+_\d{8}_\d{6}\.json$")
            result = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(result["scores"]["overall"]["percent"], 100)
            self.assertIsNone(result["environment"]["docker"])
            runtime = result["environment"]["native"]
            self.assertEqual(set(runtime["toolchains"]), {"python"})
            markdown = path.with_suffix(".md").read_text(encoding="utf-8")
            self.assertIn("| Execution | Native (no isolation) |", markdown)
            self.assertIn(f"| Platform | {runtime['platform']} |", markdown)
            self.assertIn(f"| python | {runtime['toolchains']['python']} |", markdown)


class NativeTests(unittest.TestCase):
    def test_cases_do_not_share_files_or_inherit_api_keys(self):
        source = ('import os, pathlib\nassert "BENCH_API_KEY" not in os.environ\n'
                  'pathlib.Path("marker").touch(exist_ok=False)\nprint(input())')
        with patch.dict(os.environ, BENCH_API_KEY="placeholder"):
            result = run_native(source, "python", ["first", "second"])
        self.assertEqual(result.status, "ok", result)
        self.assertEqual([c.stdout for c in result.cases], ["first\n", "second\n"])

    def test_candidate_uses_repository_scratch_regardless_of_cwd_or_tmpdir(self):
        source = ('from pathlib import Path\nimport tempfile\n'
                  'assert Path(tempfile.gettempdir()) == Path.cwd()\nprint(Path.cwd())')
        with tempfile.TemporaryDirectory() as other, contextlib.chdir(other), patch.dict(os.environ, TMPDIR=other):
            result = run_native(source, "python", [""])
            self.assertEqual(result.status, "ok", result)
            work = Path(result.cases[0].stdout.strip())
            self.assertEqual(work.parent, ROOT / "tmp")
            self.assertFalse(work.exists())

    def test_timeout_output_and_error(self):
        for code, expected in (("import time; time.sleep(10)", "runtime_timeout"),
                               ("print('x' * 100000)", "output_limit"), ("raise ValueError", "runtime_error")):
            with self.subTest(expected=expected):
                result = run_native(code, "python", [""], case_timeout_seconds=1)
                self.assertEqual(result.status, expected, result)

    @unittest.skipUnless(shutil.which("gcc"), "Requires local GCC")
    def test_bad_c_is_a_compile_error(self):
        outcome = run_native("int main( {", "c", [""])
        self.assertEqual(outcome.status, "compile_error", outcome)
        self.assertTrue(outcome.compile_stderr)


if __name__ == "__main__":
    unittest.main()
