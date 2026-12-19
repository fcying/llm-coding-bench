import hashlib
import os
import shutil
import subprocess
import unittest
import warnings
from unittest.mock import patch

from llm_coding_bench import sandbox


@unittest.skipUnless(os.environ.get("LCB_DOCKER_INTEGRATION") == "1", "Docker integration is opt-in")
class DockerIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        docker = shutil.which("docker")
        available = False
        if docker:
            try:
                probe = subprocess.run([docker, "info", "--format", "{{.OSType}}"],
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       timeout=15, check=False)
                available = probe.returncode == 0 and probe.stdout.strip() == b"linux"
            except (OSError, subprocess.SubprocessError):
                pass
        if not available:
            warnings.warn("Docker integration skipped: Linux Docker daemon unavailable", RuntimeWarning)
            raise unittest.SkipTest("Linux Docker daemon unavailable")
        cls.metadata = sandbox.ensure_image()

    def run_code(self, source, language, cases=("",), **kwargs):
        return sandbox.run_candidate(source, language, cases, image_id=self.metadata["image_id"], **kwargs)

    def test_five_toolchains(self):
        programs = {
            "python": 'print("ok")\n',
            "bash": 'printf "ok\\n"\n',
            "c": '#include <stdio.h>\nint main(void) { puts("ok"); return 0; }\n',
            "go": 'package main\nimport "fmt"\nfunc main(){fmt.Println("ok")}\n',
            "typescript": 'console.log("ok");\n',
        }
        for language, source in programs.items():
            with self.subTest(language=language):
                result = self.run_code(source, language, memory_mib=1024)
                self.assertEqual(result.status, "ok", result.error + result.compile_stderr)
                self.assertEqual(result.cases[0].stdout, "ok\n")
                self.assertEqual(result.cases[0].exit_code, 0)

    def test_python_cases_are_isolated(self):
        source = '''import os
p = "/tmp/marker"
if os.path.exists(p):
    print("dirty")
else:
    print(input())
open(p, "w").close()
'''
        result = self.run_code(source, "python", ["one", "two"])
        self.assertEqual(result.status, "ok", result.error)
        self.assertEqual([case.stdout for case in result.cases], ["one\n", "two\n"])

    def test_compiled_languages_multiple_cases(self):
        programs = {
            "c": '#include <stdio.h>\nint main(void) { int n; scanf("%d", &n); printf("%d\\n", n); }\n',
            "go": 'package main\nimport "fmt"\nfunc main(){var n int; fmt.Scan(&n); fmt.Println(n)}\n',
            "typescript": 'declare function require(name: string): any;\nconsole.log(require("fs").readFileSync(0, "utf8").trim());\n',
        }
        for language, source in programs.items():
            with self.subTest(language=language):
                result = self.run_code(source, language, ["1\n", "2\n"], memory_mib=1024)
                self.assertEqual(result.status, "ok", result.error + result.compile_stderr)
                self.assertEqual([case.stdout for case in result.cases], ["1\n", "2\n"])

    def test_compiled_cases_are_isolated_and_compiled_once(self):
        source = '''#include <stdio.h>
int main(void) {
    FILE *f = fopen("/tmp/marker", "r");
    if (f) { puts("dirty"); fclose(f); }
    else { char s[16]; fgets(s, sizeof s, stdin); fputs(s, stdout); }
    f = fopen("/tmp/marker", "w"); if (f) fclose(f);
    return 0;
}
'''
        execute = sandbox._exec
        compiles = []
        def record(container, command, data, timeout, **kwargs):
            if command[0] == "gcc":
                compiles.append(command)
            return execute(container, command, data, timeout, **kwargs)
        with patch.object(sandbox, "_exec", side_effect=record):
            result = self.run_code(source, "c", ["one\n", "two\n"])
        self.assertEqual(result.status, "ok", result.error + result.compile_stderr)
        self.assertEqual([case.stdout for case in result.cases], ["one\n", "two\n"])
        self.assertEqual(len(compiles), 1)

    def test_network_nonroot_and_readonly_root(self):
        source = '''import os
import socket
print(os.geteuid() != 0)
print(bool(os.statvfs('/').f_flag & os.ST_RDONLY))
print([name for _, name in socket.if_nameindex()] == ['lo'])
'''
        result = self.run_code(source, "python")
        self.assertEqual(result.status, "ok", result.error)
        self.assertEqual(result.cases[0].stdout, "True\nTrue\nTrue\n")

    def test_process_and_file_limits(self):
        source = '''import threading
gate = threading.Event()
threads = []
try:
    for _ in range(200):
        thread = threading.Thread(target=gate.wait)
        thread.start()
        threads.append(thread)
except RuntimeError:
    print('process-limited')
finally:
    gate.set()
    for thread in threads:
        thread.join()
try:
    with open('/tmp/large', 'wb') as file:
        for _ in range(20):
            file.write(b'x' * 1048576)
except OSError:
    print('file-limited')
'''
        result = self.run_code(source, "python", memory_mib=1024, case_timeout_seconds=30)
        self.assertEqual(result.status, "ok", result.error)
        self.assertEqual(result.cases[0].stdout, "process-limited\nfile-limited\n")

    def test_compile_and_runtime_errors_are_distinct(self):
        compiled = self.run_code("this is not c", "c")
        self.assertEqual(compiled.status, "compile_error", compiled.error)
        runtime = self.run_code("raise ValueError('failure')", "python")
        self.assertEqual(runtime.status, "runtime_error", runtime.error)
        self.assertIsNone(runtime.cases[0].exit_code)

    def test_nonzero_exit_extremes_are_runtime_errors(self):
        exits = (1, 64, 125, 126, 127, 137, 252, 253, 254, 255)
        result = self.run_code("import sys; sys.exit(int(input()))", "python", [str(code) for code in exits])
        self.assertEqual(result.status, "runtime_error", result.error)
        self.assertEqual(len(result.cases), len(exits))
        for case in result.cases:
            self.assertEqual(case.status, "runtime_error")
            self.assertIsNone(case.exit_code)

    def test_large_input_and_stderr_survive_startup_handshake(self):
        data = "abc123\\n" * 100000
        source = "import hashlib,sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest()); sys.stderr.write('candidate stderr')"
        result = self.run_code(source, "python", [data])
        self.assertEqual(result.status, "ok", result.error)
        self.assertEqual(result.cases[0].stdout.strip(), hashlib.sha256(data.encode()).hexdigest())
        self.assertEqual(result.cases[0].stderr, "candidate stderr")

    def test_candidate_killing_wrapper_is_runtime_error(self):
        source = "import os, signal; os.kill(os.getppid(), signal.SIGKILL)"
        result = self.run_code(source, "python")
        self.assertEqual(result.status, "runtime_error", result.error)
        self.assertIsNone(result.cases[0].exit_code)

    def test_timeout_and_output_limit(self):
        timeout = self.run_code("while True: pass", "python", case_timeout_seconds=1)
        self.assertEqual(timeout.status, "runtime_timeout", timeout.error)
        self.assertIsNone(timeout.cases[0].exit_code)
        output = self.run_code("while True: print('x' * 1000)", "python")
        self.assertEqual(output.status, "output_limit", output.error)
        self.assertIsNone(output.cases[0].exit_code)

    def test_interruption_removes_actual_container(self):
        control = sandbox._control
        containers = []

        def record(args, **kwargs):
            result = control(args, **kwargs)
            if args[0] == "create" and result.returncode == 0:
                containers.append(result.stdout.decode().strip())
            return result

        with patch.object(sandbox, "_control", side_effect=record):
            with patch.object(sandbox, "_exec", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    self.run_code("print('not run')", "python")
        self.assertEqual(len(containers), 1)
        inspected = control(["inspect", containers[0]])
        self.assertNotEqual(inspected.returncode, 0)
