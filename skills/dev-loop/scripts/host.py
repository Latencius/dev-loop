"""Filesystem and process operations shared by the test adapters."""

from contextlib import contextmanager
import errno
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys

if os.name == "nt":
    import msvcrt
else:
    import fcntl


def linked(path):
    """Include Windows junctions, even on Python versions before Path.is_junction."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


@contextmanager
def exclusive(path):
    if linked(path):
        raise OSError("Unexpected link at the lock file.")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, path.lstat()):
            raise OSError("Unsafe lock file.")
        if os.name == "nt":
            # A region can extend beyond EOF. Never truncate another writer's lock.
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as error:
                if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise BlockingIOError from error
                raise
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)  # Releases either lock, including on exceptions.


def node_binary():
    if os.name == "nt":
        # Older shutil.which() prepends the current directory on Windows and
        # may select a .cmd shim. Only use a native executable on an absolute PATH.
        for folder in os.get_exec_path():
            path = Path(folder.strip('"')) / "node.exe"
            if path.is_absolute() and path.is_file():
                return str(path)
        return None
    import shutil

    return shutil.which("node")


def utf8_streams():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


def run_posix(args, cwd, env, log, timeout, pass_fds=(), confine=None):
    proc = subprocess.Popen(
        args,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        pass_fds=pass_fds,
        preexec_fn=confine,
        start_new_session=True,
    )
    try:
        return proc.wait(timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        raise


class SandboxError(RuntimeError):
    """A required OS isolation primitive is unavailable."""
