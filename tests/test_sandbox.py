import builtins
import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from llm_coding_bench.sandbox import run_candidate


@unittest.skipUnless(os.name == "posix", "sandbox requires POSIX resource controls")
class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.image = Path(self.temp.name) / "trusted.raw"
        self.image.write_bytes(b"trusted image")
        self.digest = hashlib.sha256(b"trusted image").hexdigest()

    def run_case(self, **kwargs):
        options = dict(image_path=self.image, image_sha256=self.digest)
        options.update(kwargs)
        return run_candidate("print(input())", "python", ["secret"], **options)

    @patch("llm_coding_bench.sandbox.shutil.which", return_value=None)
    def test_missing_qemu_fails_closed(self, which):
        self.assertEqual(self.run_case().status, "sandbox_error")

    @patch("llm_coding_bench.sandbox.subprocess.run")
    @patch("llm_coding_bench.sandbox.shutil.which", side_effect=lambda name: "/usr/bin/" + name)
    def test_unpinned_image_never_starts_qemu(self, which, run):
        result = self.run_case(image_sha256="0" * 64)
        self.assertEqual(result.status, "sandbox_error")
        run.assert_not_called()

    @patch("llm_coding_bench.sandbox.subprocess.run")
    @patch("llm_coding_bench.sandbox.shutil.which", side_effect=lambda name: "/usr/bin/" + name)
    def test_symlink_image_fails_closed(self, which, run):
        link = Path(self.temp.name) / "image-link"
        link.symlink_to(self.image)
        self.assertEqual(self.run_case(image_path=link).status, "sandbox_error")
        run.assert_not_called()

    @patch("llm_coding_bench.sandbox.subprocess.run")
    @patch("llm_coding_bench.sandbox.shutil.which", side_effect=lambda name: "/usr/bin/" + name)
    def test_one_vm_per_case_with_restricted_devices(self, which, run):
        requests = []
        commands = []

        def exchange(command, request, timeout):
            commands.append(command)
            requests.append(json.loads(request))
            # qemu-img is mocked, but sandbox removes each completed overlay.
            drive = command[command.index("-drive") + 1]
            Path(drive.split(",")[0][5:]).touch()
            return dict(version=1, status="ok", stdout="answer", stderr="",
                        compile_stdout="", compile_stderr="")

        with patch("llm_coding_bench.sandbox._exchange", side_effect=exchange):
            result = run_candidate("source", "c", ["first", "second"], image_path=self.image,
                                   image_sha256=self.digest, memory_mib=256, cpus=2)
        self.assertEqual(result.status, "ok")
        self.assertEqual([item.stdout for item in result.cases], ["answer", "answer"])
        self.assertEqual([item["input"] for item in requests], ["first", "second"])
        self.assertEqual(len(commands), 2)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            args = call.args[0]
            self.assertEqual(args[args.index("-f") + 1], "qcow2")
            self.assertEqual(args[args.index("-F") + 1], "raw")
            self.assertIsNotNone(call.kwargs["preexec_fn"])
            self.assertEqual(call.kwargs["timeout"], 10)
        for command in commands:
            self.assertIn("-nodefaults", command)
            self.assertEqual(command[command.index("-nic") + 1], "none")
            self.assertEqual(command[command.index("-machine") + 1], "pc,accel=tcg")
            self.assertEqual(command[command.index("-m") + 1], "256")
            self.assertEqual(command[command.index("-smp") + 1], "2")
            self.assertNotIn("-virtfs", command)
            self.assertNotIn("-netdev", command)

    @patch("llm_coding_bench.sandbox.subprocess.run")
    @patch("llm_coding_bench.sandbox.shutil.which", side_effect=lambda name: "/usr/bin/" + name)
    @patch("llm_coding_bench.sandbox._exchange", side_effect=TimeoutError("deadline"))
    def test_deadline_returns_timeout(self, exchange, which, run):
        self.assertEqual(self.run_case().status, "timeout")

    @patch("llm_coding_bench.sandbox.subprocess.run")
    @patch("llm_coding_bench.sandbox.shutil.which", side_effect=lambda name: "/usr/bin/" + name)
    def test_invalid_guest_response_fails_closed(self, which, run):
        def exchange(command, request, timeout):
            Path(command[command.index("-drive") + 1].split(",")[0][5:]).touch()
            return {"version": 1, "status": "ok", "stdout": "x" * 131073}
        with patch("llm_coding_bench.sandbox._exchange", side_effect=exchange):
            self.assertEqual(self.run_case().status, "sandbox_error")

    @patch("llm_coding_bench.sandbox.subprocess.run")
    @patch("llm_coding_bench.sandbox.shutil.which", side_effect=lambda name: "/usr/bin/" + name)
    def test_guest_preflight_failure_is_infrastructure_error(self, which, run):
        def exchange(command, request, timeout):
            Path(command[command.index("-drive") + 1].split(",")[0][5:]).touch()
            return {"version": 1, "status": "sandbox_error", "compile_stderr": "missing headers"}
        with patch("llm_coding_bench.sandbox._exchange", side_effect=exchange):
            result = self.run_case()
        self.assertEqual(result.status, "sandbox_error")
        self.assertEqual(result.compile_stderr, "missing headers")

    @patch("llm_coding_bench.sandbox.subprocess.run")
    @patch("llm_coding_bench.sandbox.shutil.which", side_effect=lambda name: "/usr/bin/" + name)
    def test_typescript_is_forwarded_to_guest(self, which, run):
        def exchange(command, request, timeout):
            self.assertEqual(json.loads(request)["language"], "typescript")
            Path(command[command.index("-drive") + 1].split(",")[0][5:]).touch()
            return {"version": 1, "status": "ok", "stdout": "ok"}
        with patch("llm_coding_bench.sandbox._exchange", side_effect=exchange):
            result = run_candidate("console.log('ok')", "typescript", [""],
                                   image_path=self.image, image_sha256=self.digest)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.cases[0].stdout, "ok")

    def test_invalid_limits_fail_closed(self):
        self.assertEqual(self.run_case(memory_mib=0).status, "sandbox_error")
        self.assertEqual(self.run_case(cpus=99).status, "sandbox_error")
        self.assertEqual(self.run_case(case_timeout_seconds=0).status, "sandbox_error")
        self.assertEqual(self.run_case(compile_timeout_seconds=121).status, "sandbox_error")
        self.assertEqual(self.run_case(image_sha256="").status, "sandbox_error")


class TypeScriptGuestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "environments" / "guest_runner.py"
        spec = importlib.util.spec_from_file_location("bench_guest_runner", path)
        cls.guest = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.guest)

    def run_guest(self, outcomes):
        request = {"version": 1, "language": "typescript", "source": "const x = 1;",
                   "input": "input", "timeout": 10, "compile_timeout": 60}

        class Console:
            def __init__(self):
                self.writes = []
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def fileno(self):
                return 0
            def readline(self, size):
                return json.dumps(request).encode() + b"\n"
            def write(self, data):
                self.writes.append(data)

        console = Console()
        def open_file(path, *args, **kwargs):
            return console if path == "/dev/ttyS0" else builtins.open(path, *args, **kwargs)
        with patch.object(self.guest, "open", side_effect=open_file, create=True), \
             patch.object(self.guest.tty, "setraw"), \
             patch.object(self.guest.os, "chown"), \
             patch.object(self.guest.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=1, pw_gid=1)), \
             patch.object(self.guest, "run", side_effect=outcomes) as run:
            self.guest.main()
        return json.loads(console.writes[-1].removeprefix(b"LCB_RESULT_1 ")), run.call_args_list

    def test_fixed_compile_and_run(self):
        result, calls = self.run_guest([("ok", "", ""), ("ok", "lcb-preflight\n", ""),
                                        ("ok", "", ""), ("ok", "result", "")])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["stdout"], "result")
        compiler = ["tsc", "--strict", "--target", "ES2020", "--module", "commonjs", "--outDir", "."]
        self.assertEqual(calls[0].args[0], compiler + ["probe.ts"])
        self.assertEqual(calls[1].args[0], ["node", "probe.js"])
        self.assertEqual(calls[2].args[0], compiler + ["main.ts"])
        self.assertEqual(calls[3].args[:2], (["node", "main.js"], "input"))

    def test_preflight_failures_are_infrastructure_errors(self):
        for outcomes in ([FileNotFoundError("missing tsc")],
                         [("runtime_error", "", "bad compiler")],
                         [("ok", "", ""), FileNotFoundError("missing node")],
                         [("ok", "", ""), ("ok", "wrong\n", "")]):
            with self.subTest(outcomes=outcomes):
                result, calls = self.run_guest(outcomes)
                self.assertEqual(result["status"], "sandbox_error")
                self.assertLessEqual(len(calls), 2)

    def test_candidate_compile_failure_is_not_infrastructure_error(self):
        result, calls = self.run_guest([("ok", "", ""), ("ok", "lcb-preflight\n", ""),
                                        ("runtime_error", "", "type error")])
        self.assertEqual(result["status"], "compile_error")
        self.assertEqual(result["compile_stderr"], "type error")
        self.assertEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main()
