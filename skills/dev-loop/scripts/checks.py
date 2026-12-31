"""Test adapters. No shell, arbitrary command, deployment or install step."""

from contextlib import contextmanager, ExitStack
from functools import partial
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import time

from host import SandboxError, linked, node_binary, run_posix

# Run trusted tests only. The sandbox still permits local file reads.
POLICY = """(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write* (subpath (param "SCRATCH")) (literal "/dev/null"))
(deny file-read* (subpath (param "SSH")) (subpath (param "AWS"))
    (subpath (param "KEYS")) (subpath (param "CREDENTIALS"))
    (subpath (param "CODEX_AUTH")))
"""
BOX = Path("/usr/bin/sandbox-exec")
WINDOWS_DEVICE = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[1-9¹²³])", re.I)


class Invalid(ValueError):
    pass


def relative(value, dot=False):
    if not isinstance(value, str) or not value or value != value.strip():
        raise Invalid("Paths must be nonempty and have no surrounding whitespace.")
    p = Path(value)
    if (
        p.anchor
        or ".." in p.parts
        or (not dot and p == Path("."))
        or (p.parts and p.parts[0].startswith("-"))
        or any(c in '<>:"|?*\\' or ord(c) < 32 for c in value)
        or any(
            x.endswith((" ", ".")) or WINDOWS_DEVICE.fullmatch(x.split(".")[0].rstrip())
            for x in p.parts
        )
    ):
        raise Invalid("Use a relative path inside the project.")
    if any(
        x.startswith(".") or os.path.normcase(x) in ("node_modules", "__pycache__") for x in p.parts
    ):
        raise Invalid("Keep hidden files and installed dependencies out of the inputs.")
    return p


def local(root, name, dot=False):
    p = root / relative(name, dot)
    try:
        p.resolve().relative_to(root)
    except (ValueError, RuntimeError):
        raise Invalid("A path points outside the project.")
    return p


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 256), b""):
            h.update(block)
    return h.hexdigest()


def runner(root, node):
    if node["kind"] == "unittest":
        # Isolate Python from user startup customizations, then add just this project.
        script = (
            "import os,sys,unittest; sys.path.insert(0, os.getcwd()); "
            "unittest.main(module=None, argv=['unittest','discover','-s',sys.argv[1],'-p','test*.py'])"
        )
        return [sys.executable, "-I", "-B", "-X", "utf8", "-c", script, node["tests"][0]]
    binary = node_binary()
    if not binary:
        raise Invalid("Node.js was not found on PATH.")
    # AppContainer runs Node tests without a separate worker process.
    if node["kind"] == "node":
        isolation = ["--experimental-test-isolation=none"] if sys.platform == "win32" else []
        return [binary, "--test", *isolation, "--test-reporter=tap", *node["tests"]]
    wd = local(root, node.get("cwd", "."), dot=True)
    for folder in [wd, root]:
        jest = folder / "node_modules/jest/bin/jest.js"
        if jest.is_file():
            return [
                binary,
                str(jest),
                "--runInBand",
                "--ci",
                "--watchman=false",
                "--json",
                "--outputFile",
                "@result@",
                "--runTestsByPath",
                *node["tests"],
            ]
    raise Invalid("Jest was not found in the project. Check the local dependencies.")


def outcome(status, detail, passed=0, failed=0, skipped=0, failures=None):
    return dict(
        status=status,
        detail=detail,
        passed=passed,
        failed=failed,
        skipped=skipped,
        failures=failures or [],
    )


def parse_jest(data, node, code):
    reports = data.get("testResults", [])
    results = [a for report in reports for a in report.get("assertionResults", [])]
    good = [a for a in results if a["status"] == "passed"]
    bad = [a for a in results if a["status"] == "failed"]
    skip = len(results) - len(good) - len(bad)
    failures = [i + 1 for i, a in enumerate(results) if a["status"] == "failed"]
    counts = (len(good), len(bad), skip, failures)
    if data.get("numRuntimeErrorTestSuites") or len(reports) != len(node["tests"]):
        return outcome("blocked", "Check the test environment and selected files.", *counts)
    if bad:
        return outcome("failed", "One or more assertions failed.", *counts)
    if code or not data.get("success") or not good or skip:
        return outcome("blocked", "Incomplete test run or abnormal exit.", *counts)
    if any(not r.get("assertionResults") for r in reports):
        return outcome("blocked", "A test file contained no assertions.", *counts)
    if any(not any(key in a["fullName"] for a in good) for key in node.get("required", [])):
        return outcome("blocked", "A required regression test was missing.", *counts)
    return outcome("passed", "All tests passed.", *counts)


def parse_text(kind, output, code, tests=()):
    output = output.replace("\r\n", "\n")
    if kind == "node":

        def count(field):
            values = re.findall(r"(?m)^# " + field + r" (\d+)\s*$", output)
            return int(values[-1]) if values else 0

        total, good, bad = count("tests"), count("pass"), count("fail")
        skip = count("skipped") + count("todo") + count("cancelled")
        # Node creates a synthetic file-level pass even if the file declares zero tests.
        names = re.findall(r"(?m)^# Subtest: (.+)$", output)
        bare = {PurePosixPath(name.replace("\\", "/")).as_posix() for name in names}
        selected = [PurePosixPath(t).as_posix() for t in tests]
        if tests and (
            not names
            or any(name == test or name.endswith("/" + test) for name in bare for test in selected)
        ):
            return outcome("blocked", "A test file did not report any test cases.")
        if "ERR_MODULE_NOT_FOUND" in output or "MODULE_NOT_FOUND" in output:
            return outcome("blocked", "Check the test dependencies.")
    else:
        summaries = re.findall(
            r"(?m)^Ran (\d+) tests? in [^\n]*\n\s*(OK|FAILED)(?: \(([^\n]*)\))?\s*$",
            output,
        )
        if len(summaries) != 1:
            return outcome("blocked", "Missing or ambiguous unittest summary.")
        ran, verdict, details = summaries[0]
        total = int(ran)

        def count(name):
            match = re.search(r"(?:^|,\s*)" + name + r"=(\d+)", details)
            return int(match[1]) if match else 0

        if count("errors") or "Failed to import test module" in output:
            return outcome("blocked", "Test execution error. Check imports and dependencies.")
        bad = count("failures") + count("unexpected successes")
        skip = count("skipped") + count("expected failures")
        good = max(0, total - bad - skip)
        if verdict != "OK" and not bad:
            return outcome("blocked", "Unrecognized unittest failure.")
    if bad:
        if kind == "node":
            failures = [int(i) for i in re.findall(r"(?m)^not ok (\d+)\b", output)]
        else:
            markers = [x for x in re.findall(r"(?m)^[.FsxEu]+$", output) if len(x) == total]
            failures = [idx for idx, c in enumerate(markers[-1], 1) if c in "Fu"] if markers else []
        return outcome("failed", "Tests failed.", good, bad, skip, failures)
    if code or not total or good != total or skip:
        return outcome(
            "blocked",
            "Empty or incomplete test run, inconsistent counts, or abnormal exit.",
            good,
            bad,
            skip,
        )
    return outcome("passed", "All tests passed.", good)


@contextmanager
def session(root):
    """Scope disposable Windows copies to one CLI run, including on interruption."""
    if sys.platform != "win32":
        yield execute
        return
    from windows_box import Workspace

    try:
        with ExitStack() as cleanup:
            yield partial(execute, windows=Workspace(root, cleanup))
    except SandboxError as exc:
        raise Invalid(str(exc)) from exc


def launch(root, wd, cmd, env, scratch, log, timeout, windows):
    if sys.platform == "darwin":
        if not BOX.is_file():
            raise SandboxError("macOS sandbox-exec")
        home = Path.home()
        codex_home = Path(os.environ.get("CODEX_HOME", home / ".codex")).expanduser().resolve()
        args = [
            str(BOX),
            "-D",
            "SCRATCH=" + str(scratch),
            "-D",
            "SSH=" + str(home / ".ssh"),
            "-D",
            "AWS=" + str(home / ".aws"),
            "-D",
            "KEYS=" + str(home / "Library/Keychains"),
            "-D",
            "CREDENTIALS=" + str(home / ".codex/auth.json"),
            "-D",
            "CODEX_AUTH=" + str(codex_home / "auth.json"),
            "-p",
            POLICY,
        ]
        return run_posix(args + cmd, wd, env, log, timeout)
    if sys.platform == "linux":
        from linux_box import run

        return run(cmd, wd, env, log, timeout, scratch, root)
    if sys.platform == "win32":
        return windows.run(cmd, wd, env, log, timeout, scratch)
    raise SandboxError("macOS / Linux / Windows")


def separate_files(root, node, timeout, verbose, windows):
    # Node's own per-file workers need pipes unavailable in an AppContainer.
    # Launch one job per file and retain the overall time and test counts.
    end = time.monotonic() + timeout
    rows, failures = [], []
    offset = 0
    for name in sorted(node["tests"]):
        remaining = end - time.monotonic()
        if remaining <= 0:
            return outcome("blocked", "Test timed out.")
        one = dict(node, tests=[name])
        row = execute(root, one, remaining, verbose, windows=windows)
        if row["status"] == "blocked":
            return row
        failures.extend(offset + n for n in row["failures"])
        offset += row["passed"] + row["failed"] + row["skipped"]
        rows.append(row)
    verdict = next((r for r in rows if r["status"] == "failed"), rows[0])
    counts = [sum(r[field] for r in rows) for field in ("passed", "failed", "skipped")]
    return outcome(verdict["status"], verdict["detail"], *counts, failures)


def execute(root, node, timeout, verbose=False, *, windows=None):
    if sys.platform == "win32" and windows is None:
        with session(root) as scoped:
            return scoped(root, node, timeout, verbose)
    if windows and node["kind"] == "node" and len(node["tests"]) > 1:
        return separate_files(root, node, timeout, verbose, windows)
    cmd = runner(root, node)
    wd = local(root, node.get("cwd", "."), dot=True)
    with tempfile.TemporaryDirectory(prefix="dev-loop-") as temp:
        scratch = Path(temp).resolve()
        if root == scratch or root in scratch.parents:
            return outcome("blocked", "Use a system temporary directory outside the project.")
        target = scratch / "result.json"
        cmd = [str(target) if arg == "@result@" else arg for arg in cmd]
        env = dict(
            PATH=os.environ.get("PATH", os.defpath),
            TMPDIR=str(scratch),
            TMP=str(scratch),
            TEMP=str(scratch),
            HOME=str(scratch),
            CI="true",
            NO_COLOR="1",
            NODE_ENV="test",
            TZ="UTC",
            LANG="en_US.UTF-8",
            EXPO_OFFLINE="1",
            EXPO_NO_TELEMETRY="1",
            BROWSERSLIST_IGNORE_OLD_DATA="true",
        )
        with tempfile.TemporaryFile() as log:
            try:
                code = launch(root, wd, cmd, env, scratch, log, timeout, windows)
            except subprocess.TimeoutExpired:
                if verbose:
                    log.seek(0)
                    print(log.read(3000).decode("utf-8", "replace"), file=sys.stderr)
                return outcome("blocked", "Test timed out.")
            except SandboxError as exc:
                return outcome("blocked", "Check the sandbox requirements: " + str(exc))
            log.seek(0)
            maximum = 4 * 1024 * 1024
            raw = log.read(maximum + 1)
            output = raw.decode("utf-8", "replace")
        if verbose and code:
            # Explicit local troubleshooting only. Nothing from stdout is placed in state.
            print(output[:3000], file=sys.stderr)
        if code and output.startswith("bwrap:"):
            return outcome("blocked", "Check bubblewrap, user namespaces and mount permissions.")
        if node["kind"] != "jest":
            if len(raw) > maximum:
                return outcome("blocked", "Test output exceeded 4 MiB.")
            return parse_text(node["kind"], output, code, node["tests"])
        try:
            if not target.is_file() or linked(target) or target.stat().st_size > 32 * 1024 * 1024:
                raise ValueError
            return parse_jest(json.loads(target.read_text(encoding="utf-8-sig")), node, code)
        except (ValueError, OSError, TypeError, AttributeError, KeyError):
            return outcome("blocked", "No valid Jest report. Check configuration and dependencies.")
