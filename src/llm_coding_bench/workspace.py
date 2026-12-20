"""Project-local scratch space for host-side benchmark operations."""

import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


_ROOT = Path(__file__).resolve().parents[2] / "tmp"


def project_tmp():
    _ROOT.mkdir(mode=0o700, exist_ok=True)
    # Windows may expand an 8.3 parent name (e.g. RUNNER~1) during resolution.
    # Keep the final component unresolved so a junction at tmp is still rejected.
    expected = _ROOT.parent.resolve() / _ROOT.name
    if _ROOT.is_symlink() or _ROOT.resolve() != expected or os.path.ismount(_ROOT):
        raise ValueError(f"Expected a local directory, not a link or mount: {_ROOT}")
    return _ROOT


@contextmanager
def _locked_root(*, cleaning):
    # Hold the lock only while using scratch files, never while waiting for a model.
    root = project_tmp()
    if os.name == "nt":
        guard = root / ".lock"
        if guard.is_symlink():
            raise ValueError(f"Invalid workspace lock: {guard}")
        # Keep one lock file. Delete-on-close can deny another opener access
        # before it can even acquire the byte-range lock.
        fd = os.open(guard, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            yield root
        finally:
            os.close(fd)
    else:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            mode = fcntl.LOCK_SH
            if cleaning:
                mode = fcntl.LOCK_EX
            fcntl.flock(fd, mode)
            yield root
        finally:
            os.close(fd)


def reset_workspace():
    """Clear leftovers at the start of a run, not on individual agent turns."""
    with _locked_root(cleaning=True) as root:
        for path in root.iterdir():
            if os.name == "nt" and path.name == ".lock":
                continue
            if path.is_symlink() or not path.is_dir():
                path.unlink()
            elif os.path.ismount(path):
                raise ValueError(f"Refusing to clear a mounted directory: {path}")
            else:
                shutil.rmtree(path)


@contextmanager
def workspace():
    with _locked_root(cleaning=False) as root, tempfile.TemporaryDirectory(dir=root) as directory:
        yield Path(directory)
