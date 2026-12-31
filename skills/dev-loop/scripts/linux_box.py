"""Linux test isolation. Only bubblewrap receives the filter descriptor."""

import ctypes
import errno
import os
from pathlib import Path
import tempfile

from host import SandboxError, run_posix


def network_filter(stream):
    # A new network namespace has its own loopback. Block local listeners and
    # connections as well, including access to pathname-based host sockets.
    try:
        lib = ctypes.CDLL("libseccomp.so.2")
        ctx = ctypes.c_void_p
        lib.seccomp_init.argtypes = [ctypes.c_uint32]
        lib.seccomp_init.restype = ctx
        lib.seccomp_release.argtypes = [ctx]
        lib.seccomp_release.restype = None
        lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
        lib.seccomp_rule_add.argtypes = [ctx, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
        lib.seccomp_export_bpf.argtypes = [ctx, ctypes.c_int]
    except (OSError, AttributeError) as exc:
        raise SandboxError("libseccomp.so.2") from exc
    policy = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not policy:
        raise SandboxError("seccomp_init")
    try:
        deny = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO(EPERM)
        for name in (b"bind", b"connect", b"listen", b"sendto", b"sendmsg", b"sendmmsg"):
            nr = lib.seccomp_syscall_resolve_name(name)
            if nr == -1 or lib.seccomp_rule_add(policy, deny, nr, 0):
                raise SandboxError("seccomp_rule_add")
        if lib.seccomp_export_bpf(policy, stream.fileno()):
            raise SandboxError("seccomp_export_bpf")
        stream.seek(0)
    finally:
        lib.seccomp_release(policy)


def run(cmd, wd, env, log, timeout, scratch):
    binary = next(
        (
            p
            for p in ("/usr/bin/bwrap", "/bin/bwrap", "/usr/local/bin/bwrap")
            if os.path.isfile(p) and os.access(p, os.X_OK)
        ),
        None,
    )
    if not binary:
        raise SandboxError("bubblewrap (bwrap)")
    args = [
        binary,
        "--die-with-parent",
        "--new-session",
        "--unshare-all",
        "--cap-drop",
        "ALL",
        "--ro-bind",
        "/",
        "/",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--bind",
        str(scratch),
        str(scratch),
        "--chdir",
        str(wd),
    ]
    home = Path.home()
    codex = Path(os.environ.get("CODEX_HOME", home / ".codex")).expanduser().resolve()
    private = (home / ".ssh", home / ".aws", home / ".codex/auth.json", codex / "auth.json")
    for path in dict.fromkeys(private):
        if path.is_dir():
            args += ["--tmpfs", str(path), "--remount-ro", str(path)]
        elif path.exists():
            args += ["--ro-bind", "/dev/null", str(path)]
    with tempfile.TemporaryFile() as bpf:
        network_filter(bpf)
        args += ["--seccomp", str(bpf.fileno()), "--", *cmd]
        return run_posix(args, wd, env, log, timeout, (bpf.fileno(),))
