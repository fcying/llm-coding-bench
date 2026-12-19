#!/usr/bin/python3
"""Trusted root-side guest agent. One request per boot; never accepts commands."""
import ctypes
import json
import os
import pwd
import resource
import selectors
import signal
import subprocess
import tempfile
import time
import tty

MAX_OUTPUT = 16384
MAX_REQUEST = 1048576
USER = "benchcandidate"


def run(argv, stdin, directory, timeout, *, go=False):
    account = pwd.getpwnam(USER)

    def restrict():
        os.setgroups([])
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)
        if ctypes.CDLL(None, use_errno=True).prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
            raise OSError(ctypes.get_errno(), "cannot set no_new_privs")
        os.umask(0o077)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (16 * 1024 * 1024,) * 2)
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
        resource.setrlimit(resource.RLIMIT_NPROC, (32, 32))
        # Go reserves a very large sparse virtual address range. The VM's
        # physical memory is bounded by QEMU; RLIMIT_AS is unsuitable for Go.
        if not go:
            resource.setrlimit(resource.RLIMIT_AS, (2 * 1024 * 1024 * 1024,) * 2)
        resource.setrlimit(resource.RLIMIT_CPU, (timeout + 1, timeout + 2))

    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, cwd=directory, env={"PATH": "/usr/bin:/bin", "HOME": directory, "LANG": "C.UTF-8", "GOPROXY": "off", "GOTOOLCHAIN": "local", "GO111MODULE": "off", "GOMAXPROCS": "2"},
                               start_new_session=True, preexec_fn=restrict, close_fds=True)
    selector = selectors.DefaultSelector()
    streams = {process.stdout: bytearray(), process.stderr: bytearray()}
    for stream in streams:
        os.set_blocking(stream.fileno(), False)
        selector.register(stream, selectors.EVENT_READ)
    os.set_blocking(process.stdin.fileno(), False)
    data = memoryview(stdin.encode())
    if data:
        selector.register(process.stdin, selectors.EVENT_WRITE)
    else:
        process.stdin.close()
    deadline = time.monotonic() + timeout
    status = "ok"
    try:
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                status = "timeout"
                break
            for key, _ in selector.select(remaining):
                stream = key.fileobj
                if stream is process.stdin:
                    try:
                        count = os.write(stream.fileno(), data)
                        data = data[count:]
                    except BrokenPipeError:
                        data = data[len(data):]
                    if not data:
                        selector.unregister(stream)
                        stream.close()
                else:
                    chunk = os.read(stream.fileno(), 8192)
                    if not chunk:
                        selector.unregister(stream)
                        stream.close()
                    else:
                        streams[stream].extend(chunk)
                        if len(streams[stream]) > MAX_OUTPUT:
                            del streams[stream][MAX_OUTPUT:]
                            status = "output_limit"
                            break
            if status != "ok":
                break
        if status == "ok":
            remaining = max(0, deadline - time.monotonic())
            try:
                if process.wait(timeout=remaining) != 0:
                    status = "runtime_error"
            except subprocess.TimeoutExpired:
                status = "timeout"
    finally:
        # The service cgroup is also destroyed at shutdown, including setsid children.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        selector.close()
        for stream in (process.stdin, process.stdout, process.stderr):
            if not stream.closed:
                stream.close()
    return status, *(value.decode("utf-8", errors="replace") for value in streams.values())


def main():
    # Exclusive root-owned serial device; candidate stdio is connected only to pipes.
    with open("/dev/ttyS0", "r+b", buffering=0) as console:
        tty.setraw(console.fileno())
        console.write(b"LCB_READY_1\n")
        line = console.readline(MAX_REQUEST + 1)
        if len(line) > MAX_REQUEST or not line.endswith(b"\n"):
            return
        try:
            request = json.loads(line)
            if request.get("version") != 1 or request.get("language") not in ("python", "c", "cpp", "go", "bash", "typescript"):
                return
            source, case, timeout = request["source"], request["input"], request["timeout"]
            compile_timeout = request["compile_timeout"]
            if not isinstance(source, str) or not isinstance(case, str) or type(timeout) is not int or not 1 <= timeout <= 60 or type(compile_timeout) is not int or not 1 <= compile_timeout <= 120:
                return
            account = pwd.getpwnam(USER)
            with tempfile.TemporaryDirectory(prefix="case-", dir="/tmp") as directory:
                os.chown(directory, account.pw_uid, account.pw_gid)
                language = request["language"]
                filename = {"python": "main.py", "c": "main.c", "cpp": "main.cpp", "go": "main.go", "bash": "main.sh", "typescript": "main.ts"}[language]
                path = os.path.join(directory, filename)
                with open(path, "w", encoding="utf-8") as file:
                    file.write(source)
                os.chown(path, account.pw_uid, account.pw_gid)
                compile_stdout = compile_stderr = ""
                if language in ("c", "cpp", "go", "typescript"):
                    if language == "go":
                        compile_command = ["go", "build", "-o", "program", filename]
                    elif language == "typescript":
                        compile_command = ["tsc", "--strict", "--target", "ES2020", "--module", "commonjs", "--outDir", ".", filename]
                    else:
                        compiler = "gcc" if language == "c" else "g++"
                        standard = "-std=c11" if language == "c" else "-std=c++17"
                        compile_command = [compiler, standard, "-O2", filename, "-o", "program"]
                    preflight_status = "ok"
                    if language == "c":
                        probe = '#include <stdio.h>\nint main(void) { return puts("ok") < 0; }\n'
                        preflight_status, compile_stdout, compile_stderr = run(
                            ["gcc", "-std=c11", "-x", "c", "-", "-o", "probe"],
                            probe, directory, compile_timeout)
                    if language == "typescript":
                        probe_path = os.path.join(directory, "probe.ts")
                        with open(probe_path, "w", encoding="utf-8") as file:
                            file.write('console.log("lcb-preflight");\n')
                        os.chown(probe_path, account.pw_uid, account.pw_gid)
                        try:
                            preflight_status, compile_stdout, compile_stderr = run(
                                [*compile_command[:-1], "probe.ts"], "", directory, compile_timeout)
                            if preflight_status == "ok":
                                preflight_status, compile_stdout, compile_stderr = run(
                                    ["node", "probe.js"], "", directory, compile_timeout)
                                if preflight_status == "ok" and compile_stdout != "lcb-preflight\n":
                                    preflight_status = "runtime_error"
                                    compile_stderr = "unexpected TypeScript preflight output"
                        except OSError as exc:
                            preflight_status = "runtime_error"
                            compile_stderr = str(exc)
                    if preflight_status != "ok":
                        result = dict(version=1, status="sandbox_error", stdout="", stderr="",
                                      compile_stdout=compile_stdout, compile_stderr=compile_stderr)
                    else:
                        status, compile_stdout, compile_stderr = run(compile_command, "", directory, compile_timeout, go=language == "go")
                        if status != "ok":
                            result = {"version": 1, "status": "compile_error" if status == "runtime_error" else status,
                                      "stdout": "", "stderr": "", "compile_stdout": compile_stdout, "compile_stderr": compile_stderr}
                        else:
                            command = ["node", "main.js"] if language == "typescript" else ["./program"]
                            status, stdout, stderr = run(command, case, directory, timeout, go=language == "go")
                            result = dict(version=1, status=status, stdout=stdout, stderr=stderr, compile_stdout=compile_stdout, compile_stderr=compile_stderr)
                else:
                    command = ["/usr/bin/python3", "-I", filename] if language == "python" else ["/bin/bash", "--noprofile", "--norc", filename]
                    status, stdout, stderr = run(command, case, directory, timeout)
                    result = dict(version=1, status=status, stdout=stdout, stderr=stderr, compile_stdout="", compile_stderr="")
                payload = json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode()
                console.write(b"LCB_RESULT_1 " + payload + b"\n")
        except (KeyError, ValueError, TypeError, OSError):
            return


if __name__ == "__main__":
    main()
