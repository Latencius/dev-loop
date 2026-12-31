"""Linux file and network isolation for the single-threaded CLI."""

from contextlib import contextmanager
import ctypes as C
import errno
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from host import SandboxError, run_posix

# Deny network and local socket operations. Keep socketpair for test workers.
NETWORK = "bind connect listen sendto sendmsg sendmmsg"
# Landlock protects file contents. Also block metadata edits and alternate I/O.
METADATA = (
    "chmod fchmod fchmodat fchmodat2 chown lchown fchown fchownat "
    "setxattr lsetxattr fsetxattr removexattr lremovexattr fremovexattr "
    "utime utimes futimesat utimensat io_uring_setup"
)


def load_seccomp():
    try:
        lib = C.CDLL("libseccomp.so.2")
        ptr = C.c_void_p
        lib.seccomp_init.argtypes = [C.c_uint32]
        lib.seccomp_init.restype = ptr
        lib.seccomp_release.argtypes = [ptr]
        lib.seccomp_release.restype = None
        lib.seccomp_syscall_resolve_name.argtypes = [C.c_char_p]
        lib.seccomp_rule_add.argtypes = [ptr, C.c_uint32, C.c_int, C.c_uint]
        lib.seccomp_export_bpf.argtypes = [ptr, C.c_int]
        lib.seccomp_load.argtypes = [ptr]
        return lib
    except (OSError, AttributeError) as exc:
        raise SandboxError("libseccomp.so.2") from exc


@contextmanager
def filter_rules(lib, calls):
    policy = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW
    if not policy:
        raise SandboxError("seccomp_init")
    try:
        deny = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO(EPERM)
        for name in calls.split():
            nr = lib.seccomp_syscall_resolve_name(name.encode())
            # Some legacy syscalls don't exist on this architecture.
            if nr < -1 and name in METADATA.split():
                continue
            if nr == -1 or lib.seccomp_rule_add(policy, deny, nr, 0):
                raise SandboxError("libseccomp: " + name)
        yield policy
    finally:
        lib.seccomp_release(policy)


class PathRule(C.Structure):
    _pack_ = 1
    _fields_ = [("access", C.c_uint64), ("directory", C.c_int)]


# Landlock ABI 3 includes TRUNCATE. All 15 filesystem rights through ABI 3
# are handled, with only read/execute allowed for code and runtime files.
ALL = (1 << 15) - 1
READ = (1 << 0) | (1 << 2) | (1 << 3)
WRITE_FILE = 1 << 1
TRUNCATE = 1 << 14


def run_landlock(lib, syscall, numbers, cmd, root, wd, env, log, timeout, scratch):
    create, add, restrict = numbers
    mask = C.c_uint64(ALL)
    fd = syscall(create, C.byref(mask), C.sizeof(mask), 0)
    if fd < 0:
        raise SandboxError("landlock_create_ruleset")

    def allow(path, rights):
        handle = os.open(path, os.O_PATH)
        try:
            if not path.is_dir():
                rights &= ~(1 << 3)  # READ_DIR is invalid on regular files.
            rule = PathRule(rights, handle)
            if syscall(add, fd, 1, C.byref(rule), 0):
                raise SandboxError("landlock_add_rule")
        finally:
            os.close(handle)

    try:
        system = [
            "/bin",
            "/sbin",
            "/lib",
            "/lib64",
            "/usr",
            "/etc",
            "/proc",
            "/sys",
            "/dev/urandom",
            "/dev/random",
            sys.base_prefix,
            sys.prefix,
            cmd[0],
        ]
        paths = [Path(p) for p in system] + [root, wd / "node_modules", root / "node_modules"]
        for path in dict.fromkeys(paths):
            if path.exists():
                allow(path, READ)
        allow(Path("/dev/null"), READ | WRITE_FILE | TRUNCATE)
        allow(scratch, ALL)
        prctl = C.CDLL(None).prctl
        with filter_rules(lib, NETWORK + " " + METADATA) as policy:
            # Prepare everything in the parent. Only the forked child gets
            # no_new_privs, the filesystem rules and seccomp, before exec.
            def confine():
                if prctl(38, 1, 0, 0, 0) or syscall(restrict, fd, 0) or lib.seccomp_load(policy):
                    raise OSError("Linux sandbox setup failed")

            try:
                return run_posix(cmd, wd, env, log, timeout, confine=confine)
            except subprocess.SubprocessError as exc:
                if isinstance(exc, subprocess.TimeoutExpired):
                    raise
                raise SandboxError("Landlock / seccomp") from exc
    finally:
        os.close(fd)


def run_bwrap(lib, cmd, wd, env, log, timeout, scratch):
    binary = next(
        (
            p
            for p in ("/usr/bin/bwrap", "/bin/bwrap", "/usr/local/bin/bwrap")
            if os.path.isfile(p) and os.access(p, os.X_OK)
        ),
        None,
    )
    if not binary:
        raise SandboxError("Landlock ABI 3+ or bubblewrap (bwrap)")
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
    with tempfile.TemporaryFile() as bpf, filter_rules(lib, NETWORK) as policy:
        if lib.seccomp_export_bpf(policy, bpf.fileno()):
            raise SandboxError("seccomp_export_bpf")
        bpf.seek(0)
        args += ["--seccomp", str(bpf.fileno()), "--", *cmd]
        return run_posix(args, wd, env, log, timeout, (bpf.fileno(),))


def run(cmd, wd, env, log, timeout, scratch, root):
    lib = load_seccomp()
    syscall = C.CDLL(None).syscall
    syscall.restype = C.c_long
    numbers = [
        lib.seccomp_syscall_resolve_name(b"landlock_" + name)
        for name in (b"create_ruleset", b"add_rule", b"restrict_self")
    ]
    # Older libseccomp builds may know Landlock but lack fchmodat2.
    # Prefer a read-only mount namespace to an incomplete metadata filter.
    metadata_known = all(
        lib.seccomp_syscall_resolve_name(name.encode()) != -1 for name in METADATA.split()
    )
    if metadata_known and min(numbers) >= 0 and syscall(numbers[0], None, 0, 1) >= 3:
        return run_landlock(lib, syscall, numbers, cmd, root, wd, env, log, timeout, scratch)
    return run_bwrap(lib, cmd, wd, env, log, timeout, scratch)
