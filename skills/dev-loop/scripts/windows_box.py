"""Launch native Windows tests in a capability-free AppContainer and a kill-on-close job.

The AppContainer SID is granted access only on disposable copies. Never edit
permissions on the source tree, Python installation, Node installation or home.
"""

from contextlib import contextmanager, ExitStack
import ctypes as C
from ctypes import wintypes as W
import msvcrt
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

from host import SandboxError, copy_tree

# Win32 declarations. Load system DLLs only, including when run from a project.
kernel = C.WinDLL("kernel32", use_last_error=True, winmode=0x800)
user = C.WinDLL("userenv", use_last_error=True, winmode=0x800)
security = C.WinDLL("advapi32", use_last_error=True, winmode=0x800)
ptr = C.c_void_p
size = C.c_size_t


class Capabilities(C.Structure):
    _fields_ = [("sid", ptr), ("entries", ptr), ("count", W.DWORD), ("reserved", W.DWORD)]


class StartupInfoEx(C.Structure):
    _fields_ = [
        ("cb", W.DWORD),
        ("reserved", ptr),
        ("desktop", ptr),
        ("title", ptr),
        ("position_size_and_fill", W.DWORD * 7),
        ("flags", W.DWORD),
        ("show", W.WORD),
        ("reserved_size", W.WORD),
        ("reserved_bytes", ptr),
        ("stdin", W.HANDLE),
        ("stdout", W.HANDLE),
        ("stderr", W.HANDLE),
        ("attributes", ptr),
    ]


class ProcessInfo(C.Structure):
    _fields_ = [("process", W.HANDLE), ("thread", W.HANDLE), ("pid", W.DWORD), ("tid", W.DWORD)]


class JobLimits(C.Structure):
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION with just LimitFlags set.
    _fields_ = [
        ("cpu_times", C.c_int64 * 2),
        ("flags", W.DWORD),
        ("working_set", size * 2),
        ("active_processes", W.DWORD),
        ("affinity", size),
        ("priority_and_class", W.DWORD * 2),
        ("io_counters", C.c_uint64 * 6),
        ("memory_limits", size * 4),
    ]


def signature(function, result, *args):
    function.restype = result
    function.argtypes = args
    return function


create_profile = signature(
    user.CreateAppContainerProfile, W.LONG, W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, ptr, W.DWORD, ptr
)
delete_profile = signature(user.DeleteAppContainerProfile, W.LONG, W.LPCWSTR)
sid_to_string = signature(security.ConvertSidToStringSidW, W.BOOL, ptr, ptr)
free_sid = signature(security.FreeSid, ptr, ptr)
free_local = signature(kernel.LocalFree, ptr, ptr)
close = signature(kernel.CloseHandle, W.BOOL, W.HANDLE)
create_job = signature(kernel.CreateJobObjectW, W.HANDLE, ptr, ptr)
set_limits = signature(kernel.SetInformationJobObject, W.BOOL, W.HANDLE, C.c_int, ptr, W.DWORD)
terminate = signature(kernel.TerminateJobObject, W.BOOL, W.HANDLE, W.UINT)
initialize = signature(kernel.InitializeProcThreadAttributeList, W.BOOL, ptr, W.DWORD, W.DWORD, ptr)
update = signature(
    kernel.UpdateProcThreadAttribute, W.BOOL, ptr, W.DWORD, size, ptr, size, ptr, ptr
)
destroy = signature(kernel.DeleteProcThreadAttributeList, None, ptr)
create_process = signature(
    kernel.CreateProcessW,
    W.BOOL,
    W.LPCWSTR,
    W.LPWSTR,
    ptr,
    ptr,
    W.BOOL,
    W.DWORD,
    ptr,
    W.LPCWSTR,
    ptr,
    ptr,
)
wait = signature(kernel.WaitForSingleObject, W.DWORD, W.HANDLE, W.DWORD)
exit_code = signature(kernel.GetExitCodeProcess, W.BOOL, W.HANDLE, ptr)


def require(result, api):
    if not result:
        raise SandboxError(f"Windows {api} (error {C.get_last_error()})")
    return result


@contextmanager
def profile():
    name = "DevLoop." + uuid.uuid4().hex
    sid = ptr()
    hr = create_profile(name, name, name, None, 0, C.byref(sid))
    if hr:
        raise SandboxError(f"CreateAppContainerProfile (0x{hr & 0xFFFFFFFF:08x})")
    try:
        label = W.LPWSTR()
        require(sid_to_string(sid, C.byref(label)), "ConvertSidToStringSidW")
        try:
            yield sid, "*" + label.value
        finally:
            free_local(label)
    finally:
        free_sid(sid)
        hr = delete_profile(name)
        if hr:
            raise SandboxError(f"DeleteAppContainerProfile (0x{hr & 0xFFFFFFFF:08x})")


def grant(folder, trustee, writable=False):
    tool = Path(os.environ["SystemRoot"]) / "System32/icacls.exe"
    grants = [["/grant", trustee + ":(OI)(CI)" + ("M" if writable else "RX")]]
    if writable:
        grants.append(["/setintegritylevel", "(OI)(CI)L"])
    for rule in grants:
        result = subprocess.run(
            [tool, folder, *rule],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        if result.returncode:
            raise SandboxError("AppContainer temp permissions (icacls " + rule[0] + ")")


def runtime(cmd, folder):
    """User-local runtimes often lack AppContainer read access. Copy the selected runtime."""
    if cmd[0] == sys.executable:
        base = Path(sys.base_prefix)
        python = Path(getattr(sys, "_base_executable", sys.executable))
        binary = folder / python.name
        shutil.copyfile(python, binary)
        for name in ("DLLs", "Lib"):
            if (base / name).is_dir():
                copy_tree(base / name, folder / name, {"site-packages"} if name == "Lib" else ())
        packages = Path(sys.prefix) / "Lib/site-packages"
        if packages.is_dir():
            copy_tree(packages, folder / "Lib/site-packages")
        for archive in base.glob("python*.zip"):
            shutil.copyfile(archive, folder / archive.name)
    else:
        original = Path(cmd[0]).resolve()
        base = original.parent
        binary = folder / "node.exe"
        shutil.copyfile(original, binary)
    for dll in base.glob("*.dll"):
        shutil.copyfile(dll, folder / dll.name)
    return str(binary)


def inherited(stream, stack):
    fd = os.dup(stream.fileno())
    stack.callback(os.close, fd)
    handle = msvcrt.get_osfhandle(fd)
    os.set_handle_inheritable(handle, True)
    return handle


def launch(cmd, wd, env, log, timeout, sid):
    with ExitStack() as stack:
        job = require(create_job(None, None), "CreateJobObjectW")
        stack.callback(close, job)
        limits = JobLimits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        require(set_limits(job, 9, C.byref(limits), C.sizeof(limits)), "SetInformationJobObject")
        stdin = inherited(stack.enter_context(open(os.devnull, "rb")), stack)
        stdout = inherited(log, stack)
        # Assign the job and the AppContainer atomically, before user code can run.
        attributes = (
            (0x20009, Capabilities(sid=sid.value)),  # SECURITY_CAPABILITIES, no network
            (0x2000D, (W.HANDLE * 1)(job)),  # JOB_LIST
            (0x20002, (W.HANDLE * 2)(stdin, stdout)),  # HANDLE_LIST
        )
        length = size()
        initialize(None, len(attributes), 0, C.byref(length))
        buffer = C.create_string_buffer(length.value)
        require(
            initialize(buffer, len(attributes), 0, C.byref(length)),
            "InitializeProcThreadAttributeList",
        )
        stack.callback(destroy, buffer)
        for key, value in attributes:
            require(
                update(buffer, 0, key, C.byref(value), C.sizeof(value), None, None),
                "UpdateProcThreadAttribute",
            )
        si = StartupInfoEx(
            cb=C.sizeof(StartupInfoEx),
            flags=subprocess.STARTF_USESTDHANDLES,
            stdin=stdin,
            stdout=stdout,
            stderr=stdout,
            attributes=C.addressof(buffer),
        )
        pi = ProcessInfo()
        command = C.create_unicode_buffer(subprocess.list2cmdline(cmd))
        environment = C.create_unicode_buffer(
            "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda item: item[0].upper()))
        )
        # CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
        require(
            create_process(
                cmd[0],
                command,
                None,
                None,
                True,
                0x08080400,
                environment,
                str(wd),
                C.byref(si),
                C.byref(pi),
            ),
            "CreateProcessW",
        )
        stack.callback(close, pi.process)
        close(pi.thread)
        try:
            deadline = time.monotonic() + timeout
            while True:
                result = wait(pi.process, 100)
                if result == 0:
                    break
                if result != 258:  # WAIT_TIMEOUT
                    raise SandboxError("WaitForSingleObject")
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(cmd[0], timeout)
            code = W.DWORD()
            require(exit_code(pi.process, C.byref(code)), "GetExitCodeProcess")
            if code.value >= 0x80000000:
                raise SandboxError(f"Windows child process exit 0x{code.value:08x}")
            return code.value
        finally:
            terminate(job, 1)
            wait(pi.process, 5000)


JEST_PATHS = r"""
// Jest reads its paths through graceful-fs. Windows can deny native
// canonicalization if an ancestor lies outside the AppContainer. Only
// existing paths inside the link-free, read-only project have a known
// canonical spelling. Leave Node's built-in fs and all other errors alone.
const path = require('node:path');
const fromJest = require('node:module').createRequire(process.argv[1]);
const fs = fromJest('graceful-fs');
const realpath = fs.realpathSync;
const root = path.join(__dirname, 'project');
const resolve = (...args) => realpath(...args);
resolve.native = (file, options) => {
  try {
    return realpath.native(file, options);
  } catch (error) {
    if (error.code !== 'EPERM' || typeof file !== 'string' || options) throw error;
    const full = path.resolve(file);
    const rel = path.relative(root, full);
    if (rel === '..' || rel.startsWith('..\\') || path.isAbsolute(rel)) throw error;
    fs.statSync(full);
    return full;
  }
};
fs.realpathSync = resolve;
"""


@contextmanager
def snapshot(root):
    with tempfile.TemporaryDirectory(prefix="dl-") as temp, profile() as (sid, trustee):
        stage = Path(temp).resolve()
        if stage == root or root in stage.parents:
            raise SandboxError("Set TEMP outside the project")
        grant(stage, trustee)
        copy_tree(
            root,
            stage / "project",
            {".git", ".hg", ".svn", ".venv", ".pytest_cache"},
            workspaces=True,
        )
        (stage / "jest-paths.cjs").write_text(JEST_PATHS, encoding="utf-8")
        yield stage, sid, trustee


class Workspace:
    """Share only read-only copies within one run. Each child gets a fresh job and scratch."""

    def __init__(self, root, cleanup):
        self.root = root
        self.cleanup = cleanup
        self.staged = None
        self.binaries = {}

    def run(self, cmd, wd, env, log, timeout, scratch):
        # No copy, ACL modification or profile creation for cached or blocked nodes.
        if self.staged is None:
            self.staged = self.cleanup.enter_context(snapshot(self.root))
        stage, sid, trustee = self.staged
        grant(scratch, trustee, writable=True)
        project = stage / "project"
        binary = cmd[0]
        if binary not in self.binaries:
            # mkdtemp uses mode 0700, which can remove the inherited AppContainer
            # permission on Windows. Keep the stage's RX grant for Python DLLs.
            folder = stage / ("bin-" + uuid.uuid4().hex[:8])
            folder.mkdir()
            self.binaries[binary] = runtime(cmd, folder)
        cmd[0] = self.binaries[binary]
        if binary != sys.executable:
            if cmd[1].endswith("jest.js"):
                cmd[1] = str(project / Path(cmd[1]).relative_to(self.root))
                cmd[1:1] = ["--require", str(stage / "jest-paths.cjs")]
            # No links exist in the staged tree. Node's default realpath
            # traversal would require read access all the way up to C:\.
            cmd[1:1] = ["--preserve-symlinks", "--preserve-symlinks-main"]
        system = os.environ["SystemRoot"]
        env.update(
            SystemRoot=system,
            WINDIR=system,
            USERPROFILE=str(scratch),
            APPDATA=str(scratch),
            LOCALAPPDATA=str(scratch),
            PATH=os.pathsep.join(
                [str(Path(cmd[0]).parent), str(Path(system) / "System32"), system]
            ),
        )
        return launch(cmd, project / wd.relative_to(self.root), env, log, timeout, sid)
