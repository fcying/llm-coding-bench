"""Opt-in host execution. Temporary workspaces are not a security boundary."""

import os
import shutil
import sys
import time

from .sandbox import (
    _LANGUAGES,
    _MAX_ARTIFACT,
    _MAX_REQUEST,
    CaseResult,
    SandboxError,
    SandboxResult,
    _stream,
)
from .workspace import workspace

# Exercise the compiler, standard library and linker, not just a version string.
_PROBES = {
    "c": '#include <stdio.h>\nint main(void) { puts("ok"); return 0; }\n',
    "go": 'package main\nimport "fmt"\nfunc main() { fmt.Println("ok") }\n',
    "python": 'print("ok")\n',
}


def _environment(work):
    # Never pass the parent environment (in particular BENCH_API_KEY) to a child.
    env = {key: os.environ[key] for key in ("PATH", "SystemRoot", "WINDIR", "PATHEXT") if key in os.environ}
    env.update(HOME=str(work), USERPROFILE=str(work), TMPDIR=str(work), TEMP=str(work), TMP=str(work),
               LC_ALL="C", GOMAXPROCS="2")
    return env


def _compiler_environment(work, language):
    env = _environment(work)
    if language == "go":
        # No user config directory: Go's background telemetry writer can outlive the compiler.
        del env["HOME"], env["USERPROFILE"]
        env.update(GOCACHE=str(work / "go-cache"), GOPATH=str(work / "go"), GOENV="off",
                   GOPROXY="off", GOTOOLCHAIN="local", GO111MODULE="off")
    return env


def check_native(languages):
    versions = {}
    missing = []
    for language in sorted(languages):
        if language not in _PROBES:
            raise SandboxError(f"Unsupported native language: {language}")
        if language == "python":
            versions[language] = "Python " + sys.version.split()[0]
            continue
        compiler = _LANGUAGES[language][1][0]
        path = shutil.which(compiler)
        if not path:
            missing.append(compiler)
            continue
        flag = "--version"
        if language == "go":
            flag = "version"
        with workspace() as work:
            status, code, out, _ = _stream([path, flag], b"", 10, cwd=work, env=_compiler_environment(work, language))
        if status != "ok" or code or not out.strip():
            missing.append(compiler)
        else:
            versions[language] = out.splitlines()[0]
    if missing:
        raise SandboxError("Missing or unusable native tools: " + ", ".join(missing) + ". Check PATH.")
    for language in sorted(languages):
        result = run_native(_PROBES[language], language, [""])
        if result.status != "ok" or result.cases[0].stdout.strip() != "ok":
            detail = result.error or result.compile_stderr or result.status
            raise SandboxError(f"Native {language} toolchain check failed: {detail.strip()}")
    return {"platform": sys.platform, "toolchains": versions}


def run_native(source, language, cases, *, case_timeout_seconds=10, compile_timeout_seconds=60):
    """Compile once, then run each input in a fresh directory with bounded pipes."""
    start = time.monotonic()
    results = []
    compile_out = compile_err = ""
    compile_time = 0.0
    try:
        filename, compile_command, _ = _LANGUAGES[language]
        artifact = source.encode()
        if len(artifact) > _MAX_REQUEST:
            raise SandboxError("Native source exceeds size limit")
        if compile_command:
            executable = "program"
            if os.name == "nt":
                executable += ".exe"
            command = compile_command.copy()
            command[command.index("-o") + 1] = executable
            with workspace() as work:
                (work / filename).write_bytes(artifact)
                before = time.monotonic()
                status, code, compile_out, compile_err = _stream(
                    command, b"", compile_timeout_seconds, cwd=work, env=_compiler_environment(work, language))
                compile_time = time.monotonic() - before
                if status != "ok" or code:
                    if status == "ok":
                        status = "compile_error"
                    elif status == "timeout":
                        status = "compile_timeout"
                    return SandboxResult(status, compile_stdout=compile_out, compile_stderr=compile_err,
                                         duration_seconds=time.monotonic() - start, compile_duration_seconds=compile_time)
                binary = work / executable
                if binary.stat().st_size > _MAX_ARTIFACT:
                    raise SandboxError("Native compiled artifact exceeds size limit")
                artifact = binary.read_bytes()
                filename = executable
        for case in cases:
            with workspace() as work:
                path = work / filename
                path.write_bytes(artifact)
                if compile_command:
                    path.chmod(0o700)
                    command = [str(path)]
                else:
                    command = [sys.executable, "-I", filename]
                before = time.monotonic()
                status, code, stdout, stderr = _stream(
                    command, case.encode(), case_timeout_seconds, cwd=work, env=_environment(work))
                if status == "timeout":
                    status = "runtime_timeout"
                elif status == "ok" and code:
                    status = "runtime_error"
                if os.name == "nt":
                    stdout = stdout.replace("\r\n", "\n")
                results.append(CaseResult(status, stdout, stderr, time.monotonic() - before, code))
        overall = next((case.status for case in results if case.status != "ok"), "ok")
        return SandboxResult(overall, tuple(results), compile_out, compile_err,
                             duration_seconds=time.monotonic() - start, compile_duration_seconds=compile_time)
    except (SandboxError, OSError, ValueError) as exc:
        return SandboxResult("sandbox_error", tuple(results), compile_out, compile_err, str(exc),
                             time.monotonic() - start, compile_time)
