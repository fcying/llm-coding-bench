"""Windows process lifetime management for native commands, not a security boundary."""

import ctypes
import subprocess
from ctypes import wintypes

_CREATE_SUSPENDED = 0x00000004
_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
_kernel.CreateJobObjectW.restype = wintypes.HANDLE
_kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
_kernel.AssignProcessToJobObject.restype = wintypes.BOOL
_kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
_kernel.TerminateJobObject.restype = wintypes.BOOL
_kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel.CloseHandle.restype = wintypes.BOOL

# Popen closes the primary thread handle. Resume the suspended process by handle
# instead of trying to rediscover the thread or assigning a running process.
_resume = ctypes.WinDLL("ntdll").NtResumeProcess
_resume.argtypes = (wintypes.HANDLE,)
_resume.restype = wintypes.LONG


def start_in_job(args, **options):
    """Never run the command if its job could not be established."""
    process = subprocess.Popen(args, creationflags=_CREATE_SUSPENDED, **options)
    job = None
    try:
        job = _kernel.CreateJobObjectW(None, None)
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        assigned = _kernel.AssignProcessToJobObject(job, process._handle)
        if not assigned:
            raise ctypes.WinError(ctypes.get_last_error())
        status = _resume(process._handle)
        if status < 0:
            raise OSError(f"Could not resume native process (NTSTATUS {status & 0xffffffff:#x})")
    except BaseException:
        if job:
            _kernel.CloseHandle(job)
        with process:
            process.kill()
        raise
    return process, job


def end_job(job):
    """The job handle remains valid even after the original process has exited."""
    try:
        terminated = _kernel.TerminateJobObject(job, 1)
        if not terminated:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _kernel.CloseHandle(job)
