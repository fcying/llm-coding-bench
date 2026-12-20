"""Run untrusted candidates in disposable, resource-limited Docker containers.

Docker is a weaker isolation boundary than a virtual machine and requires a trusted
host and daemon. Candidate source and inputs are never executed on the host.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Sequence

from .workspace import workspace

if os.name == "nt":
    from . import _winjob


@dataclass(frozen=True)
class CaseResult:
    status: str
    stdout: str = ""
    stderr: str = ""
    duration_seconds: float = 0.0
    exit_code: int | None = None


@dataclass(frozen=True)
class SandboxResult:
    status: str
    cases: tuple[CaseResult, ...] = ()
    compile_stdout: str = ""
    compile_stderr: str = ""
    error: str = ""
    duration_seconds: float = 0.0
    compile_duration_seconds: float = 0.0


class SandboxError(RuntimeError):
    """The execution environment is unavailable or failed."""


class _CompileFailure(Exception):
    pass


_ROOT = Path(__file__).resolve().parents[2]
_DOCKERFILE = _ROOT / "environments" / "Dockerfile"
_BASE_PATTERN = re.compile(rb"^FROM\s+\S+@(sha256:[0-9a-f]{64})\s*$", re.MULTILINE)
_MAX_OUTPUT = 16384
_MAX_REQUEST = 1048576
_MAX_ARTIFACT = 16777216
_MAX_ENCODED_ARTIFACT = ((_MAX_ARTIFACT + 2) // 3) * 4
_IMAGE_NAME = "llm-coding-bench:latest"
_BUILD_LABEL = "llm-coding-bench.build-hash"
_metadata: dict[str, dict] = {}
_LANGUAGES = {
    "python": ("main.py", None, ["python3", "-I", "main.py"]),
    "c": ("main.c", ["gcc", "-std=c11", "-O2", "main.c", "-o", "program"], ["./program"]),
    "go": ("main.go", ["go", "build", "-o", "program", "main.go"], ["./program"]),
}


def _control(args: list[str], *, timeout: float = 30, stdin: bytes | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["docker", *args], input=stdin, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise SandboxError("Docker CLI not found. Install Docker or add it to PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise SandboxError("Docker command timed out; check the Docker daemon") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise SandboxError("Docker command failed; check the Docker daemon") from exc


def _inspect_image(reference: str) -> tuple[str, str | None] | None:
    inspected = _control(["image", "inspect", "--format",
                          '{{json .Id}} {{json (index .Config.Labels "llm-coding-bench.build-hash")}}',
                          reference])
    if inspected.returncode:
        return None
    try:
        image, label = inspected.stdout.decode("utf-8").strip().split(" ", 1)
        image_id, build_hash = json.loads(image), json.loads(label)
    except (UnicodeError, ValueError):
        return None
    if (not isinstance(image_id, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id)
            or (build_hash is not None and not isinstance(build_hash, str))):
        return None
    return image_id, build_hash


def ensure_image(rebuild: bool = False) -> dict:
    """Prepare the fixed tag and return the verified image identity and toolchains."""
    try:
        dockerfile = _DOCKERFILE.read_bytes()
    except OSError as exc:
        raise SandboxError("Dockerfile unavailable") from exc
    match = _BASE_PATTERN.search(dockerfile)
    if match is None:
        raise SandboxError("Dockerfile base image is not pinned")
    base_digest = match.group(1).decode("ascii")
    digest = hashlib.sha256(dockerfile).hexdigest()
    inspected = None if rebuild else _inspect_image(_IMAGE_NAME)
    if inspected is None or inspected[1] != digest:
        # stdin supplies the complete Dockerfile; no host build context is sent.
        print("Building Docker sandbox image...", file=sys.stderr, flush=True)
        try:
            with workspace() as directory:
                iidfile = directory / "image-id"
                # Keep Buildx state local without moving Docker credentials or contexts.
                buildx = directory / "buildx"
                buildx.mkdir(mode=0o700)
                env = os.environ.copy()
                env["BUILDX_CONFIG"] = str(buildx)
                command = ["docker", "build", "--pull=false"]
                output = subprocess.DEVNULL
                if rebuild:
                    command.append("--no-cache")
                    output = None  # Inherit both streams for live Docker build logs.
                command += ["--label", f"{_BUILD_LABEL}={digest}", "--iidfile", str(iidfile),
                            "-t", _IMAGE_NAME, "-"]
                build = subprocess.run(command, input=dockerfile, stdout=output, stderr=output,
                                       env=env, timeout=900, check=False)
                if build.returncode:
                    raise SandboxError("Docker image build failed; check Docker permissions, daemon and registry network")
                image_id = iidfile.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
            raise SandboxError("Docker image build failed; check Docker permissions, daemon and registry network") from exc
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise SandboxError("Docker image build did not return a valid image ID")
        inspected = _inspect_image(image_id)
        if inspected != (image_id, digest):
            raise SandboxError("Built Docker image identity or build hash verification failed")
    image_id = inspected[0]
    if image_id not in _metadata:
        versions = _control(["run", "--rm", "--network", "none", "--entrypoint", "/bin/sh", image_id,
                             "-c", "python3 --version; gcc --version | head -n 1; go version"], timeout=60)
        lines = versions.stdout.decode("utf-8", "replace").strip().splitlines()
        if versions.returncode or len(lines) != 3:
            raise SandboxError("Docker toolchain inspection failed")
        _metadata[image_id] = dict(zip(("python", "c", "go"), lines))
    return {"build_hash": digest, "image_id": image_id, "base_digest": base_digest,
            "image_name": _IMAGE_NAME, "toolchains": dict(_metadata[image_id])}


def check_docker():
    info = _control(["info", "--format", "{{.OSType}}"], timeout=10)
    if info.returncode:
        raise SandboxError("Docker unavailable. Start the Docker daemon and check access permissions.")
    if info.stdout.strip() != b"linux":
        raise SandboxError("Docker must be running Linux containers.")


def _stream(args: list[str], data: bytes, timeout: float, *, nonce: bytes | None = None,
            total_timeout: float | None = None, output_limit: int = _MAX_OUTPUT,
            cwd: Path | None = None, env: dict | None = None) -> tuple[str, int, str, str]:
    """Bound process pipes. Docker starts its execution budget at the wrapper acknowledgement."""
    started_at = time.monotonic()
    total_deadline = float("inf")
    if total_timeout is not None:
        total_deadline = started_at + total_timeout
    native_group = cwd is not None and os.name == "posix"
    job = None
    options = dict(cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                   stderr=subprocess.PIPE, bufsize=0)
    try:
        if cwd is not None and os.name == "nt":
            process, job = _winjob.start_in_job(args, **options)
        else:
            process = subprocess.Popen(args, start_new_session=native_group, **options)
    except OSError as exc:
        raise SandboxError(f"Could not start {args[0]}: {exc}") from exc
    stdout = bytearray()
    stderr = bytearray()
    events = queue.Queue()
    acknowledgement = None
    if nonce is not None:
        acknowledgement = b"LCB_START_" + nonce + b"\n"
    ready_at = [None]
    if acknowledgement is None:
        ready_at[0] = started_at
    status = "ok"

    def read_output(stream, target, check_ack=False):
        prefix = bytearray()
        pending_ack = check_ack and acknowledgement is not None
        try:
            while True:
                chunk = stream.read(8192)
                if not chunk:
                    if pending_ack:
                        events.put("startup_error")
                    break
                if pending_ack:
                    take = min(len(chunk), len(acknowledgement) - len(prefix))
                    prefix.extend(chunk[:take])
                    chunk = chunk[take:]
                    if not acknowledgement.startswith(prefix):
                        events.put("startup_error")
                        break
                    if len(prefix) == len(acknowledgement):
                        pending_ack = False
                        ready_at[0] = time.monotonic()
                        events.put("started")
                available = (output_limit if not check_ack else _MAX_OUTPUT) - len(target)
                target.extend(chunk[:available])
                if len(chunk) > available:
                    events.put("output_limit")
                    break
        except OSError:
            events.put("error")
        finally:
            events.put("done")

    def write_input():
        try:
            parts = []
            if nonce is not None:
                parts.append(nonce + b"\n")
            parts.append(data)
            for part in parts:
                pending = memoryview(part)
                while pending:
                    count = process.stdin.write(pending[:65536])
                    pending = pending[count:]
        except (BrokenPipeError, OSError):
            pass
        finally:
            process.stdin.close()
            events.put("done")

    def wait_native():
        process.wait()
        events.put("exited")

    def stop_tree():
        nonlocal native_group, job
        if native_group:
            native_group = False
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        elif job is not None:
            handle = job
            job = None
            _winjob.end_job(handle)

    threads = [threading.Thread(target=write_input, daemon=True),
               threading.Thread(target=read_output, args=(process.stdout, stdout), daemon=True),
               threading.Thread(target=read_output, args=(process.stderr, stderr, True), daemon=True)]
    if cwd is not None:
        threads.append(threading.Thread(target=wait_native, daemon=True))
    try:
        for thread in threads:
            thread.start()
        completed = 0
        output_limited = False
        while completed < len(threads):
            deadline = min(total_deadline, started_at + 10)
            if ready_at[0] is not None:
                deadline = min(total_deadline, ready_at[0] + timeout)
                if output_limited:
                    status = "output_limit"
                    break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if ready_at[0] is None:
                    raise SandboxError("Docker exec startup timed out")
                if time.monotonic() < ready_at[0] + timeout:
                    raise SandboxError("Docker total deadline expired before execution budget")
                status = "timeout"
                break
            try:
                event = events.get(timeout=remaining)
            except queue.Empty:
                if ready_at[0] is None:
                    raise SandboxError("Docker exec startup timed out")
                if time.monotonic() < min(total_deadline, ready_at[0] + timeout):
                    continue
                if time.monotonic() < ready_at[0] + timeout:
                    raise SandboxError("Docker total deadline expired before execution budget")
                status = "timeout"
                break
            if event == "done":
                completed += 1
            elif event == "exited":
                # Descendants can keep pipes open past the command's exit. Stop them
                # immediately, then drain buffered data and preserve the parent's status.
                stop_tree()
                completed += 1
            elif event == "output_limit":
                output_limited = True
            elif event == "startup_error":
                raise SandboxError("Docker exec startup acknowledgement failed")
            elif event != "started":
                raise SandboxError("Process output pipe failed")
        if status == "ok":
            if ready_at[0] is None:
                raise SandboxError("Docker exec startup acknowledgement failed")
            if output_limited:
                status = "output_limit"
            else:
                deadline = min(total_deadline, ready_at[0] + timeout)
                try:
                    process.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    if time.monotonic() < ready_at[0] + timeout:
                        raise SandboxError("Docker total deadline expired before execution budget")
                    status = "timeout"
    finally:
        try:
            stop_tree()
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            for thread in threads:
                thread.join(timeout=1)
            for stream in (process.stdin, process.stdout, process.stderr):
                if not stream.closed:
                    stream.close()
    return status, process.returncode, stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace")


def _exec(container: str, command: list[str], data: bytes, timeout: float, *,
          total_timeout: float | None = None, output_limit: int = _MAX_OUTPUT) -> tuple[str, int, str, str]:
    # Only the wrapper's success and generic child-failure codes are trusted.
    # Exact nonzero child exit codes cannot safely be recovered from Docker CLI.
    wrapper = ('IFS= read -r token || exit 1; printf "LCB_START_%s\\n" "$token" >&2; '
               'unset token; "$@"; code=$?; if [ "$code" -eq 0 ]; then exit 0; else exit 64; fi')
    nonce = uuid.uuid4().hex.encode("ascii")
    status, code, stdout, stderr = _stream(
        ["docker", "exec", "-i", "--user", "65534:65534", container, "sh", "-c", wrapper, "sh", *command],
        data, timeout, nonce=nonce, total_timeout=total_timeout, output_limit=output_limit)
    if status == "ok":
        if code == 64:
            code = 1
        elif 128 <= code <= 255:
            state = _control(["inspect", "--format", "{{.State.Running}}", container])
            if state.returncode or state.stdout.strip() != b"true":
                raise SandboxError("Docker container is not running")
            code = 1
        elif code != 0:
            raise SandboxError("Docker exec failed or wrapper exited unexpectedly")
    return status, code, stdout, stderr


def _cleanup(container: str, name: str, known: bool) -> None:
    """Remove the container and reconcile uncertain creates for a bounded period.

    A daemon request may outlive a disconnected Docker CLI. No bounded local
    reconciliation can rule out creation after a prolonged daemon outage.
    """
    deadline = time.monotonic() + 3
    pause = threading.Event()
    while True:
        removed = _control(["rm", "-f", container], timeout=5)
        if removed.returncode == 0:
            return
        listing = _control(["ps", "-a", "--filter", "name=^/" + name + "$", "--format", "{{.ID}}"], timeout=5)
        if listing.returncode:
            raise SandboxError("Docker container cleanup could not be confirmed")
        if listing.stdout.strip():
            if known:
                raise SandboxError("Docker container cleanup failed")
        elif known or time.monotonic() >= deadline:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SandboxError("Docker container cleanup could not be confirmed")
        pause.wait(min(0.2, remaining))


def run_candidate(source: str, language: str, cases: Sequence[str], *,
                  timeout_seconds: float = 120, memory_mib: int = 512, cpus: int = 1,
                  case_timeout_seconds: int = 10, compile_timeout_seconds: int = 60,
                  image_id: str | None = None) -> SandboxResult:
    """Compile once and run each input in its own isolated container."""
    start = time.monotonic()
    if (not isinstance(source, str) or not isinstance(language, str) or language not in _LANGUAGES
            or isinstance(cases, (str, bytes)) or not isinstance(cases, Sequence)
            or not cases or any(not isinstance(case, str) for case in cases)
            or len(source.encode()) > _MAX_REQUEST or any(len(case.encode()) > _MAX_REQUEST for case in cases)
            or isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or not 1 <= timeout_seconds <= 300
            or type(memory_mib) is not int or not 128 <= memory_mib <= 4096
            or type(cpus) is not int or not 1 <= cpus <= 4
            or type(case_timeout_seconds) is not int or not 1 <= case_timeout_seconds <= 60
            or type(compile_timeout_seconds) is not int or not 1 <= compile_timeout_seconds <= 120
            or (image_id is not None and (not isinstance(image_id, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id)))):
        return SandboxResult("sandbox_error", error="invalid sandbox arguments")
    results = []
    compile_stdout = compile_stderr = ""
    compile_duration = 0.0
    try:
        image = image_id
        if image is None:
            image = ensure_image()["image_id"]
        filename, compile_command, run_command = _LANGUAGES[language]
        artifact = None
        for case in cases:
            name = "lcb-" + uuid.uuid4().hex
            container = name
            known = False
            deadline = time.monotonic() + timeout_seconds
            try:
                created = _control(["create", "--name", name, "--network", "none", "--user", "65533:65533",
                                    "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "--read-only",
                                    "--tmpfs", "/work:rw,exec,nosuid,nodev,size=256m,mode=1777",
                                    "--tmpfs", "/tmp:rw,nosuid,nodev,size=128m,mode=1777",
                                    "--workdir", "/work", "--memory", f"{memory_mib}m", "--memory-swap", f"{memory_mib}m",
                                    "--cpus", str(cpus), "--pids-limit", "128", "--ulimit", "fsize=16777216:16777216",
                                    "--ulimit", "nofile=128:128", "--log-driver", "none",
                                    "--env", "HOME=/tmp", "--env", "GOCACHE=/tmp/go-cache", "--env", "GOPATH=/tmp/go",
                                    "--env", "GOPROXY=off", "--env", "GOTOOLCHAIN=local", "--env", "GO111MODULE=off",
                                    "--env", "GOMAXPROCS=2", image, "sleep", "infinity"], timeout=min(30, timeout_seconds))
                identifier = created.stdout.decode("ascii", "replace").strip()
                if created.returncode or not re.fullmatch(r"[0-9a-f]{64}", identifier):
                    raise SandboxError("Docker container creation failed")
                container = identifier
                known = True
                started = _control(["start", container], timeout=max(0.01, min(30, deadline - time.monotonic())))
                if started.returncode:
                    raise SandboxError("Docker container start failed")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SandboxError("Docker setup timed out")
                if not compile_command or artifact is None:
                    status, code, _, _ = _exec(container, ["sh", "-c", 'cat > "$1"', "sh", filename], source.encode(), remaining, total_timeout=remaining)
                    if status != "ok" or code:
                        raise SandboxError("Docker source transfer failed")
                if compile_command and artifact is None:
                    remaining = deadline - time.monotonic()
                    compile_start = time.monotonic()
                    if remaining <= 0:
                        raise SandboxError("Docker setup timed out")
                    status, code, compile_stdout, compile_stderr = _exec(container, compile_command, b"", compile_timeout_seconds, total_timeout=remaining)
                    compile_duration += time.monotonic() - compile_start
                    if status != "ok" or code:
                        outcome = "compile_error"
                        if status == "timeout":
                            outcome = "compile_timeout"
                        elif status == "output_limit":
                            outcome = "output_limit"
                        raise _CompileFailure(outcome)
                    if len(cases) > 1:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise SandboxError("Docker setup timed out")
                        status, code, encoded, _ = _exec(
                            container, ["sh", "-c", "test -f program && test ! -L program && base64 -w 0 program"],
                            b"", remaining, total_timeout=remaining,
                            output_limit=_MAX_ENCODED_ARTIFACT)
                        if status != "ok" or code:
                            raise SandboxError("Docker compiled artifact transfer failed or exceeded size limit")
                        try:
                            artifact = encoded.encode("ascii")
                            decoded = base64.b64decode(artifact, validate=True)
                        except (UnicodeError, binascii.Error, ValueError) as exc:
                            raise SandboxError("Docker compiled artifact transfer failed") from exc
                        if len(decoded) > _MAX_ARTIFACT:
                            raise SandboxError("Docker compiled artifact exceeds size limit")
                        del decoded
                elif compile_command:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise SandboxError("Docker setup timed out")
                    status, code, _, _ = _exec(
                        container, ["sh", "-c", "base64 -d > program && chmod 755 program"],
                        artifact, remaining, total_timeout=remaining)
                    if status != "ok" or code:
                        raise SandboxError("Docker compiled artifact transfer failed")
                remaining = deadline - time.monotonic()
                case_start = time.monotonic()
                if remaining <= 0:
                    raise SandboxError("Docker setup timed out")
                status, code, stdout, stderr = _exec(container, run_command, case.encode(), case_timeout_seconds, total_timeout=remaining)
                exit_code = None
                if status == "ok":
                    if code:
                        status = "runtime_error"
                    else:
                        exit_code = 0
                elif status == "timeout":
                    status = "runtime_timeout"
                results.append(CaseResult(status, stdout, stderr, time.monotonic() - case_start, exit_code))
            finally:
                _cleanup(container, name, known)
        overall = next((result.status for result in results if result.status != "ok"), "ok")
        return SandboxResult(overall, tuple(results), compile_stdout, compile_stderr, duration_seconds=time.monotonic() - start, compile_duration_seconds=compile_duration)
    except _CompileFailure as exc:
        return SandboxResult(str(exc), tuple(results), compile_stdout, compile_stderr, duration_seconds=time.monotonic() - start, compile_duration_seconds=compile_duration)
    except (SandboxError, OSError, ValueError) as exc:
        return SandboxResult("sandbox_error", tuple(results), compile_stdout, compile_stderr, str(exc), time.monotonic() - start, compile_duration)
