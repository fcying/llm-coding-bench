"""Run candidates in disposable QEMU guests, never on the controller host.

A pinned, trusted guest image implementing environments/guest_runner.py is required.
This mechanism has not been independently audited as an adversarial security boundary.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
try:
    import resource
except ImportError:  # Non-POSIX platforms cannot provide the required controls.
    resource = None
import selectors
import shutil
import signal
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class CaseResult:
    status: str
    stdout: str = ""
    stderr: str = ""


@dataclass(frozen=True)
class SandboxResult:
    status: str
    cases: tuple[CaseResult, ...] = ()
    compile_stdout: str = ""
    compile_stderr: str = ""
    error: str = ""


_MAX_IMAGE = 4 * 1024**3
_MAX_OUTPUT = 1024 * 1024
_MAX_REQUEST = 1024 * 1024
_READY = b"LCB_READY_1\n"
_RESULT = b"LCB_RESULT_1 "


def _limits() -> None:
    # Bound each host-side output file, including the disposable disk overlay.
    resource.setrlimit(resource.RLIMIT_FSIZE, (_MAX_IMAGE + 128 * 1024**2,) * 2)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _exchange(command: list[str], request: bytes, timeout: float) -> dict:
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, start_new_session=True,
                               preexec_fn=_limits, bufsize=0)
    assert process.stdin is not None and process.stdout is not None
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    deadline = time.monotonic() + timeout
    output = bytearray()
    sent = False
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("guest deadline exceeded")
            events = selector.select(remaining)
            if not events:
                raise TimeoutError("guest deadline exceeded")
            for key, mask in events:
                if key.fileobj is process.stdout and mask & selectors.EVENT_READ:
                    chunk = os.read(process.stdout.fileno(), 65536)
                    if not chunk:
                        raise RuntimeError("guest exited before returning a result")
                    output.extend(chunk)
            if len(output) > _MAX_OUTPUT:
                raise RuntimeError("guest console output limit exceeded")
            if not sent and _READY in output:
                # Writes are nonblocking and included in the same deadline as startup.
                os.set_blocking(process.stdin.fileno(), False)
                selector.register(process.stdin, selectors.EVENT_WRITE)
                sent = True
                pending = memoryview(request)
            if sent and pending:
                for key, mask in events:
                    if key.fileobj is process.stdin and mask & selectors.EVENT_WRITE:
                        try:
                            n = os.write(process.stdin.fileno(), pending)
                            pending = pending[n:]
                        except BlockingIOError:
                            pass
                if not pending:
                    selector.unregister(process.stdin)
                    process.stdin.close()
            if sent and not pending:
                pos = output.find(_RESULT)
                if pos >= 0:
                    end = output.find(b"\n", pos)
                    if end >= 0:
                        return json.loads(output[pos + len(_RESULT):end])
    finally:
        selector.close()
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        if not process.stdin.closed:
            process.stdin.close()
        process.stdout.close()


def run_candidate(source: str, language: str, cases: Sequence[str], *,
                  image_path: Path | str, image_sha256: str,
                  timeout_seconds: float = 120, memory_mib: int = 512,
                  cpus: int = 1, case_timeout_seconds: int = 10,
                  compile_timeout_seconds: int = 60) -> SandboxResult:
    """Compile and execute each case in a fresh guest; expected answers stay on host.

    Status is ok, compile_error, runtime_error, timeout, or sandbox_error. Cases
    are in input order. Each VM gets only its own input and recompiles the source.
    Image SHA-256 must identify an independently trusted raw image, not merely an
    arbitrary image supplied by the candidate. Total timeout applies per case.
    """
    if (not isinstance(source, str) or not isinstance(language, str) or language not in {"python", "c", "cpp", "go", "bash", "typescript"}
            or not isinstance(image_sha256, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", image_sha256)
            or not isinstance(timeout_seconds, (int, float)) or isinstance(timeout_seconds, bool)
            or not 1 <= timeout_seconds <= 300
            or not isinstance(memory_mib, int) or isinstance(memory_mib, bool) or not 128 <= memory_mib <= 4096
            or not isinstance(cpus, int) or isinstance(cpus, bool) or not 1 <= cpus <= 4
            or type(case_timeout_seconds) is not int or not 1 <= case_timeout_seconds <= 60
            or type(compile_timeout_seconds) is not int or not 1 <= compile_timeout_seconds <= 120
            or isinstance(cases, (str, bytes)) or not isinstance(cases, Sequence)
            or not cases or any(not isinstance(case, str) for case in cases)):
        return SandboxResult("sandbox_error", error="invalid sandbox arguments")
    if resource is None or os.name != "posix":
        return SandboxResult("sandbox_error", error="POSIX resource controls are required")
    qemu = shutil.which("qemu-system-x86_64")
    qemu_img = shutil.which("qemu-img")
    if not qemu or not qemu_img:
        return SandboxResult("sandbox_error", error="QEMU and qemu-img are required")
    try:
        with tempfile.TemporaryDirectory(prefix="llm-bench-") as temp:
            base = Path(temp) / "base.raw"
            digest = hashlib.sha256()
            size = 0
            fd = os.open(image_path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as src, base.open("wb") as dst:
                info = os.fstat(src.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_IMAGE:
                    raise ValueError("image must be a regular raw file within the size limit")
                while chunk := src.read(1024 * 1024):
                    size += len(chunk)
                    if size > _MAX_IMAGE:
                        raise ValueError("image exceeds size limit")
                    digest.update(chunk)
                    dst.write(chunk)
            if not size or digest.hexdigest() != image_sha256.lower():
                raise ValueError("image SHA-256 mismatch or empty image")
            os.chmod(base, 0o400)
            results = []
            compile_stdout = compile_stderr = ""
            for index, case in enumerate(cases):
                request = json.dumps({"version": 1, "source": source, "language": language,
                                      "input": case, "timeout": case_timeout_seconds,
                                      "compile_timeout": compile_timeout_seconds},
                                     ensure_ascii=True, separators=(",", ":")).encode() + b"\n"
                if len(request) > _MAX_REQUEST:
                    raise ValueError("guest request exceeds size limit")
                overlay = Path(temp) / f"case-{index}.qcow2"
                subprocess.run([qemu_img, "create", "-q", "-f", "qcow2", "-F", "raw", "-b", str(base), str(overlay)],
                               check=True, timeout=10, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, preexec_fn=_limits)
                command = [qemu, "-machine", "pc,accel=tcg", "-m", str(memory_mib), "-smp", str(cpus),
                           "-nodefaults", "-no-reboot", "-display", "none", "-monitor", "none",
                           "-nic", "none", "-chardev", "stdio,id=serial0,signal=off",
                           "-device", "isa-serial,chardev=serial0", "-drive",
                           f"file={overlay},if=none,id=disk0,format=qcow2,cache=writeback",
                           "-device", "virtio-blk-pci,drive=disk0"]
                response = _exchange(command, request, timeout_seconds)
                overlay.unlink()
                if not isinstance(response, dict) or response.get("version") != 1:
                    raise ValueError("invalid guest response")
                status = response.get("status")
                if not isinstance(status, str) or status not in {"ok", "compile_error", "runtime_error", "timeout", "output_limit", "sandbox_error"}:
                    raise ValueError("invalid guest status")
                fields = [response.get(k, "") for k in ("stdout", "stderr", "compile_stdout", "compile_stderr")]
                if any(not isinstance(v, str) or len(v.encode("utf-8")) > 131072 for v in fields):
                    raise ValueError("invalid guest output")
                stdout, stderr, compile_stdout, compile_stderr = fields
                if status == "sandbox_error":
                    return SandboxResult(status, tuple(results), compile_stdout, compile_stderr,
                                         "guest toolchain preflight failed")
                results.append(CaseResult(status, stdout, stderr))
                if status == "compile_error":
                    return SandboxResult(status, tuple(results), compile_stdout, compile_stderr)
            overall = next((item.status for item in results if item.status != "ok"), "ok")
            return SandboxResult(overall, tuple(results), compile_stdout, compile_stderr)
    except TimeoutError as exc:
        return SandboxResult("timeout", error=str(exc))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        return SandboxResult("sandbox_error", error=str(exc))
