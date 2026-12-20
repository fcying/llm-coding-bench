import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch

from llm_coding_bench import sandbox
from llm_coding_bench.workspace import workspace


IMAGE = "sha256:" + "a" * 64
CONTAINER = "b" * 64


def completed(code=0, output=b""):
    return subprocess.CompletedProcess([], code, output)


class ImageTests(unittest.TestCase):
    def setUp(self):
        sandbox._metadata.clear()
        self.digest = hashlib.sha256(sandbox._DOCKERFILE.read_bytes()).hexdigest()
        self.versions = b"Python 3\ngcc 14\ngo version go1\n"

    def inspected(self, image=IMAGE, label=None):
        return completed(output=(json.dumps(image) + " " + json.dumps(label) + "\n").encode())

    @patch("llm_coding_bench.sandbox.subprocess.run")
    def test_existing_image_is_not_built_and_metadata_is_cached(self, run):
        run.side_effect = [self.inspected(label=self.digest), completed(output=self.versions),
                           self.inspected(label=self.digest)]
        first = sandbox.ensure_image()
        second = sandbox.ensure_image()
        self.assertEqual(first, second)
        self.assertEqual(first["image_id"], IMAGE)
        self.assertEqual(first["image_name"], "llm-coding-bench:latest")
        self.assertEqual(first["build_hash"], self.digest)
        self.assertEqual(first["toolchains"]["go"], "go version go1")
        self.assertEqual(len(run.call_args_list), 3)
        self.assertFalse(any("build" in call.args[0] for call in run.call_args_list))

    @patch("llm_coding_bench.sandbox.subprocess.run")
    def test_missing_image_builds_exact_dockerfile_and_failure_is_infrastructure(self, run):
        run.side_effect = [completed(1), completed(1)]
        with self.assertRaises(sandbox.SandboxError):
            sandbox.ensure_image()
        args = run.call_args_list[1]
        self.assertEqual(args.kwargs["input"], sandbox._DOCKERFILE.read_bytes())
        buildx = Path(args.kwargs["env"]["BUILDX_CONFIG"])
        self.assertEqual(buildx.parent.parent, sandbox._ROOT / "tmp")
        self.assertFalse(buildx.exists())
        self.assertIn("--pull=false", args.args[0])
        self.assertIn(f"llm-coding-bench.build-hash={self.digest}", args.args[0])
        self.assertEqual(args.args[0][-1], "-")
        self.assertEqual(len(run.call_args_list), 2)

    def test_missing_or_changed_label_builds_and_inspects_the_iid_not_latest(self):
        for initial in (completed(1), self.inspected(), self.inspected(label="old")):
            with self.subTest(initial=initial):
                commands = []
                def run(args, **kwargs):
                    commands.append(args)
                    if args[1] == "build":
                        Path(args[args.index("--iidfile") + 1]).write_text(IMAGE + "\n")
                        return completed()
                    if args[1] == "run":
                        return completed(output=self.versions)
                    if args[-1] == IMAGE:
                        return self.inspected(label=self.digest)
                    return initial
                with patch("llm_coding_bench.sandbox.subprocess.run", side_effect=run):
                    result = sandbox.ensure_image()
                self.assertEqual(result["image_id"], IMAGE)
                self.assertEqual(commands[2][-1], IMAGE)
                self.assertIn("llm-coding-bench:latest", commands[1])
                self.assertNotIn("--no-cache", commands[1])

    def test_forced_build_rejects_wrong_iid_label_without_fallback(self):
        commands = []
        def run(args, **kwargs):
            commands.append(args)
            if args[1] == "build":
                Path(args[args.index("--iidfile") + 1]).write_text(IMAGE)
                return completed()
            return self.inspected(label="wrong")
        with patch("llm_coding_bench.sandbox.subprocess.run", side_effect=run):
            with self.assertRaises(sandbox.SandboxError):
                sandbox.ensure_image(rebuild=True)
        self.assertEqual(commands[0][1], "build")
        self.assertIn("--no-cache", commands[0])
        self.assertIn("--pull=false", commands[0])
        self.assertEqual(commands[1][-1], IMAGE)
        self.assertEqual(len(commands), 2)

    def test_forced_build_uses_validated_image_id(self):
        def run(args, **kwargs):
            if args[1] == "build":
                self.assertIsNone(kwargs.get("stdout"))
                self.assertIsNone(kwargs.get("stderr"))
                env = kwargs["env"]
                self.assertEqual(env["DOCKER_CONFIG"], "user-config")
                buildx = Path(env["BUILDX_CONFIG"])
                self.assertEqual(buildx.parent.parent, sandbox._ROOT / "tmp")
                (buildx / "state").write_text("build state")
                Path(args[args.index("--iidfile") + 1]).write_text(IMAGE)
                return completed()
            if args[1] == "run":
                self.assertIn(IMAGE, args)
                return completed(output=self.versions)
            self.assertEqual(args[-1], IMAGE)
            return self.inspected(label=self.digest)
        with (patch.dict("os.environ", DOCKER_CONFIG="user-config", BUILDX_CONFIG="user-buildx") as env,
              patch("llm_coding_bench.sandbox.subprocess.run", side_effect=run) as docker):
            self.assertEqual(sandbox.ensure_image(rebuild=True)["image_id"], IMAGE)
            self.assertEqual(env["BUILDX_CONFIG"], "user-buildx")
            self.assertFalse(Path(docker.call_args_list[0].kwargs["env"]["BUILDX_CONFIG"]).exists())


class StreamTests(unittest.TestCase):
    def run_helper(self, script, data=b"", timeout=3, **kwargs):
        popen = subprocess.Popen

        def start(_command, **kwargs):
            return popen([sys.executable, "-c", script], **kwargs)

        with patch("llm_coding_bench.sandbox.subprocess.Popen", side_effect=start):
            return sandbox._stream(["exec"], data, timeout, **kwargs)

    def test_concurrent_input_and_output(self):
        script = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()); sys.stderr.write('err')"
        result = self.run_helper(script, b"hello")
        self.assertEqual(result, ("ok", 0, "hello", "err"))

    def test_output_is_bounded(self):
        script = "import sys; sys.stdout.write('x' * 100000); sys.stdout.flush()"
        status, _, stdout, _ = self.run_helper(script)
        self.assertEqual(status, "output_limit")
        self.assertEqual(len(stdout), sandbox._MAX_OUTPUT)

    def test_timeout_interrupts_blocked_input_and_reaps_child(self):
        script = "import time; time.sleep(30)"
        status, code, _, _ = self.run_helper(script, b"x" * 1048576, timeout=0.5)
        self.assertEqual(status, "timeout")
        self.assertIsNotNone(code)

    def test_unacknowledged_startup_timeout_is_infrastructure(self):
        with self.assertRaises(sandbox.SandboxError):
            self.run_helper("import time; time.sleep(30)", timeout=1,
                            nonce=b"private", total_timeout=0.3)

    def test_acknowledged_timeout_is_candidate_timeout(self):
        script = ("import sys,time; n=sys.stdin.buffer.readline(); "
                  "sys.stderr.buffer.write(b'LCB_START_'+n); sys.stderr.flush(); time.sleep(30)")
        status, _, _, stderr = self.run_helper(script, timeout=0.3, nonce=b"private", total_timeout=3)
        self.assertEqual(status, "timeout")
        self.assertEqual(stderr, "")

    def test_total_deadline_before_execution_budget_is_infrastructure(self):
        script = ("import sys,time; n=sys.stdin.buffer.readline(); "
                  "sys.stderr.buffer.write(b'LCB_START_'+n); sys.stderr.flush(); time.sleep(30)")
        with self.assertRaises(sandbox.SandboxError):
            self.run_helper(script, timeout=2, nonce=b"private", total_timeout=0.3)

    def test_split_ack_and_large_input_preserve_streams(self):
        data = b"abc123\\n" * 30000
        script = ("import hashlib,sys,time; n=sys.stdin.buffer.readline(); "
                  "sys.stderr.buffer.write(b'LCB_'); sys.stderr.flush(); time.sleep(0.05); "
                  "sys.stderr.buffer.write(b'START_'+n+b'candidate stderr'); sys.stderr.flush(); "
                  "sys.stdout.write(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())")
        status, code, stdout, stderr = self.run_helper(script, data, nonce=b"private", total_timeout=3)
        self.assertEqual((status, code), ("ok", 0))
        self.assertEqual(stdout, hashlib.sha256(data).hexdigest())
        self.assertEqual(stderr, "candidate stderr")

    def test_native_parent_exit_reaps_child_holding_stdout(self):
        # A separate connection proves the child exited, not just that the
        # benchmark stopped reading its inherited stdout. No PID polling.
        child = """
import socket, sys
with socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=20) as conn:
    conn.recv(1)
    sys.stdout.buffer.write(b'child output')
    sys.stdout.buffer.flush()
    print('ready', file=sys.stderr, flush=True)
    conn.recv(1)
"""
        parent = """
import subprocess, sys
child = subprocess.Popen([sys.executable, '-I', '-c', sys.argv[1], sys.argv[2]],
                         stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=subprocess.PIPE)
ready = child.stderr.readline().strip()
assert ready == b'ready'
sys.stderr.buffer.write(b'parent exit')
"""
        with (workspace() as folder, socket.create_server(("127.0.0.1", 0)) as listener,
              ThreadPoolExecutor(max_workers=1) as pool):
            listener.settimeout(5)
            command = [sys.executable, "-I", "-c", parent, child, str(listener.getsockname()[1])]
            run = pool.submit(sandbox._stream, command, b"", 5, cwd=folder)
            conn, _ = listener.accept()
            with conn:
                # Only let the parent exit once we have accepted the connection.
                conn.sendall(b"1")
                result = run.result(timeout=8)
                conn.settimeout(2)
                try:
                    remaining = conn.recv(1)
                except ConnectionResetError:
                    remaining = b""
                self.assertEqual(remaining, b"")
            self.assertEqual(result, ("ok", 0, "child output", "parent exit"))

    def test_execution_budget_starts_after_ack(self):
        script = ("import sys,time; n=sys.stdin.buffer.readline(); time.sleep(0.3); "
                  "sys.stderr.buffer.write(b'LCB_START_'+n); sys.stderr.flush(); "
                  "time.sleep(0.05); sys.stdout.buffer.write(b'ok\\n')")
        result = self.run_helper(script, timeout=0.2, nonce=b"private", total_timeout=3)
        self.assertEqual(result[0], "ok")
        self.assertEqual(result[2], "ok\n")


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.commands = []

    def control(self, args, **kwargs):
        self.commands.append(args)
        if args[0] == "create":
            return completed(output=(CONTAINER + "\n").encode())
        return completed()

    @patch("llm_coding_bench.sandbox.ensure_image", return_value={"image_id": IMAGE})
    @patch("llm_coding_bench.sandbox._exec")
    def test_per_case_isolation_and_security(self, execute, image):
        execute.side_effect = [("ok", 0, "", ""), ("ok", 0, "first", ""),
                               ("ok", 0, "", ""), ("ok", 0, "second", "")]
        with patch.object(sandbox, "_control", side_effect=self.control):
            result = sandbox.run_candidate("print(input())", "python", ["one", "two"])
        self.assertEqual([c.stdout for c in result.cases], ["first", "second"])
        creates = [c for c in self.commands if c[0] == "create"]
        self.assertEqual(len(creates), 2)
        self.assertNotEqual(creates[0][2], creates[1][2])
        for command in creates:
            for flag in ("--network", "none", "--user", "65533:65533", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "--cpus", "--pids-limit", "--ulimit", "--log-driver"):
                self.assertIn(flag, command)
            self.assertIn("/work:rw,exec,nosuid,nodev,size=256m,mode=1777", command)
            self.assertNotIn("--privileged", command)
            self.assertNotIn("--mount", command)
            self.assertNotIn("-v", command)
        self.assertEqual([c for c in self.commands if c[0] == "rm"], [["rm", "-f", CONTAINER]] * 2)
        self.assertEqual(execute.call_args_list[1].args[2], b"one")
        self.assertEqual(execute.call_args_list[3].args[2], b"two")

    @patch("llm_coding_bench.sandbox._exec")
    def test_compiled_artifact_is_copied_to_isolated_cases(self, execute):
        encoded = base64.b64encode(b"compiled program")
        execute.side_effect = [("ok", 0, "", ""), ("ok", 0, "", ""),
                               ("ok", 0, encoded.decode(), ""), ("ok", 0, "first", ""),
                               ("ok", 0, "", ""), ("ok", 0, "second", "")]
        with patch.object(sandbox, "_control", side_effect=self.control):
            result = sandbox.run_candidate("int main(){}", "c", ["one", "two"], image_id=IMAGE)
        self.assertEqual(result.status, "ok")
        self.assertEqual([case.stdout for case in result.cases], ["first", "second"])
        self.assertEqual(sum(call.args[1][0] == "gcc" for call in execute.call_args_list), 1)
        self.assertEqual(execute.call_args_list[4].args[2], encoded)
        self.assertIn("base64 -d", execute.call_args_list[4].args[1][2])
        self.assertEqual(len([c for c in self.commands if c[0] == "create"]), 2)
        self.assertEqual(len([c for c in self.commands if c[0] == "rm"]), 2)

    @patch("llm_coding_bench.sandbox.ensure_image")
    def test_removed_languages_are_rejected_before_docker(self, image):
        for language in ("bash", "typescript"):
            result = sandbox.run_candidate("", language, [""])
            self.assertEqual(result.status, "sandbox_error")
        image.assert_not_called()

    @patch("llm_coding_bench.sandbox._exec")
    def test_bad_or_oversized_artifact_fails_closed_and_cleans_up(self, execute):
        for status, encoded in (("ok", "not base64!"), ("output_limit", ""), ("ok", "YWFhYQ==")):
            execute.side_effect = [("ok", 0, "", ""), ("ok", 0, "", ""), (status, 0, encoded, "")]
            with patch.object(sandbox, "_control", side_effect=self.control), patch.object(sandbox, "_MAX_ARTIFACT", 3):
                result = sandbox.run_candidate("x", "c", ["one", "two"], image_id=IMAGE)
            self.assertEqual(result.status, "sandbox_error")
            self.assertEqual(self.commands[-1], ["rm", "-f", CONTAINER])

    @patch("llm_coding_bench.sandbox._exec")
    def test_artifact_import_failure_stops_and_cleans_each_container(self, execute):
        execute.side_effect = [("ok", 0, "", ""), ("ok", 0, "", ""),
                               ("ok", 0, "YQ==", ""), ("ok", 0, "first", ""),
                               ("ok", 1, "", "")]
        with patch.object(sandbox, "_control", side_effect=self.control):
            result = sandbox.run_candidate("x", "c", ["one", "two"], image_id=IMAGE)
        self.assertEqual(result.status, "sandbox_error")
        self.assertEqual(len(result.cases), 1)
        self.assertEqual(len([c for c in self.commands if c[0] == "rm"]), 2)

    @patch("llm_coding_bench.sandbox.ensure_image", return_value={"image_id": IMAGE})
    @patch("llm_coding_bench.sandbox._exec")
    def test_compile_timeout_cleans_container_and_never_runs(self, execute, image):
        execute.side_effect = [("ok", 0, "", ""), ("timeout", -9, "", "")]
        with patch.object(sandbox, "_control", side_effect=self.control):
            result = sandbox.run_candidate("int main(){}", "c", [""])
        self.assertEqual(result.status, "compile_timeout")
        self.assertEqual(execute.call_count, 2)
        self.assertEqual(self.commands[-1], ["rm", "-f", CONTAINER])

    @patch("llm_coding_bench.sandbox.ensure_image", return_value={"image_id": IMAGE})
    @patch("llm_coding_bench.sandbox._exec", side_effect=[("ok", 0, "", ""), ("ok", 1, "", "compile failed")])
    def test_compile_failure_duration_includes_cleanup(self, execute, image):
        clock = [10.0]

        def control(args, **kwargs):
            if args[0] == "rm":
                clock[0] += 2.0
            return self.control(args, **kwargs)

        with patch.object(sandbox.time, "monotonic", side_effect=lambda: clock[0]):
            with patch.object(sandbox, "_control", side_effect=control):
                result = sandbox.run_candidate("invalid", "c", [""])
        self.assertEqual(result.status, "compile_error")
        self.assertEqual(result.duration_seconds, 2.0)

    @patch("llm_coding_bench.sandbox.ensure_image", return_value={"image_id": IMAGE})
    @patch("llm_coding_bench.sandbox._exec")
    def test_runtime_timeout_and_output_limit(self, execute, image):
        for status, expected in [("timeout", "runtime_timeout"), ("output_limit", "output_limit")]:
            execute.side_effect = [("ok", 0, "", ""), (status, -9, "partial", "")]
            with patch.object(sandbox, "_control", side_effect=self.control):
                result = sandbox.run_candidate("x", "python", [""])
            self.assertEqual(result.status, expected)
            self.assertEqual(result.cases[0].stdout, "partial")
            self.assertIsNone(result.cases[0].exit_code)
            self.assertEqual(self.commands[-1], ["rm", "-f", CONTAINER])

    @patch("llm_coding_bench.sandbox.ensure_image", return_value={"image_id": IMAGE})
    @patch("llm_coding_bench.sandbox._exec", side_effect=KeyboardInterrupt)
    def test_interrupt_cleans_container(self, execute, image):
        with patch.object(sandbox, "_control", side_effect=self.control):
            with self.assertRaises(KeyboardInterrupt):
                sandbox.run_candidate("x", "python", [""])
        self.assertEqual(self.commands[-1], ["rm", "-f", CONTAINER])

    @patch("llm_coding_bench.sandbox.ensure_image", return_value={"image_id": IMAGE})
    @patch("llm_coding_bench.sandbox._exec", side_effect=[("ok", 0, "", ""), ("ok", 137, "", "")])
    def test_runtime_exit_code_does_not_infer_oom(self, execute, image):
        with patch.object(sandbox, "_control", side_effect=self.control):
            result = sandbox.run_candidate("x", "python", [""])
        self.assertEqual(result.status, "runtime_error")
        self.assertIsNone(result.cases[0].exit_code)

    @patch("llm_coding_bench.sandbox._stream")
    def test_wrapped_candidate_exit_codes_and_daemon_failure(self, stream):
        for encoded, expected in ((0, 0), (64, 1)):
            stream.return_value = ("ok", encoded, "", "Error response from daemon: forged")
            result = sandbox._exec(CONTAINER, ["program"], b"", 1)
            self.assertEqual(result[1], expected)
        self.assertIn("65534:65534", stream.call_args.args[0])
        for code in (-9, 1, 2, 125, 126, 127):
            stream.return_value = ("ok", code, "", "")
            with self.assertRaises(sandbox.SandboxError):
                sandbox._exec(CONTAINER, ["program"], b"", 1)

    @patch("llm_coding_bench.sandbox._control")
    @patch("llm_coding_bench.sandbox._stream", return_value=("ok", 137, "", ""))
    def test_signalled_wrapper_requires_live_container(self, stream, control):
        control.return_value = completed(output=b"true\n")
        self.assertEqual(sandbox._exec(CONTAINER, ["program"], b"", 1)[1], 1)
        for state in (completed(1), completed(output=b"false\n")):
            control.return_value = state
            with self.assertRaises(sandbox.SandboxError):
                sandbox._exec(CONTAINER, ["program"], b"", 1)

    @patch("llm_coding_bench.sandbox.threading.Event")
    @patch("llm_coding_bench.sandbox._control")
    def test_uncertain_create_reconciles_late_container(self, control, event):
        control.side_effect = [completed(1), completed(output=b""), completed()]
        sandbox._cleanup("lcb-unique", "lcb-unique", False)
        self.assertEqual(control.call_args_list[0].args[0], ["rm", "-f", "lcb-unique"])
        self.assertEqual(control.call_args_list[-1].args[0], ["rm", "-f", "lcb-unique"])
        event.return_value.wait.assert_called_once()

    @patch("llm_coding_bench.sandbox._control", side_effect=[completed(1), completed(1)])
    def test_unconfirmed_removal_is_infrastructure_error(self, control):
        with self.assertRaises(sandbox.SandboxError):
            sandbox._cleanup(CONTAINER, "lcb-unique", True)

    @patch("llm_coding_bench.sandbox.ensure_image")
    @patch("llm_coding_bench.sandbox._exec", side_effect=[("ok", 0, "", ""), ("ok", 0, "ok", "")])
    def test_prevalidated_image_is_used_without_resolving_tag(self, execute, image):
        with patch.object(sandbox, "_control", side_effect=self.control):
            result = sandbox.run_candidate("x", "python", [""], image_id=IMAGE)
        self.assertEqual(result.status, "ok")
        self.assertIn(IMAGE, self.commands[0])
        image.assert_not_called()

    @patch("llm_coding_bench.sandbox.ensure_image")
    def test_invalid_image_id_is_rejected_without_docker(self, image):
        self.assertEqual(sandbox.run_candidate("x", "python", [""], image_id="tag:latest").status, "sandbox_error")
        image.assert_not_called()

    @patch("llm_coding_bench.sandbox.ensure_image", side_effect=sandbox.SandboxError("unavailable"))
    def test_image_failure_is_infrastructure(self, image):
        self.assertEqual(sandbox.run_candidate("x", "python", [""]).status, "sandbox_error")

    def test_invalid_limits_fail_closed(self):
        self.assertEqual(sandbox.run_candidate("x", "python", [""], memory_mib=0).status, "sandbox_error")
        self.assertEqual(sandbox.run_candidate("x", "python", [""], case_timeout_seconds=0).status, "sandbox_error")
        self.assertEqual(sandbox.run_candidate("x", "cpp", [""]).status, "sandbox_error")
