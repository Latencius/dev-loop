"""Test adapters. No shell, arbitrary command, deployment or install step."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile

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
MAC = sys.platform == "darwin"


class Invalid(ValueError):
    pass


def relative(value, dot=False):
    if not isinstance(value, str) or not value or value != value.strip():
        raise Invalid("Paths must be nonempty and have no surrounding whitespace.")
    p = Path(value)
    if (
        p.is_absolute()
        or ".." in p.parts
        or (not dot and p == Path("."))
        or value.startswith("-")
        or "\\" in value
        or any(ord(c) < 32 for c in value)
    ):
        raise Invalid("Use a relative path inside the project.")
    if any(x.startswith(".") or x in ("node_modules", "__pycache__") for x in p.parts):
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
        return [sys.executable, "-I", "-B", "-c", script, node["tests"][0]]
    binary = shutil.which("node")
    if not binary:
        raise Invalid("Node.js was not found on PATH.")
    if node["kind"] == "node":
        return [binary, "--test", "--test-reporter=tap", *node["tests"]]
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
    if kind == "node":

        def count(field):
            values = re.findall(r"(?m)^# " + field + r" (\d+)\s*$", output)
            return int(values[-1]) if values else 0

        total, good, bad = count("tests"), count("pass"), count("fail")
        skip = count("skipped") + count("todo") + count("cancelled")
        # Node creates a synthetic file-level pass even if the file declares zero tests.
        names = re.findall(r"(?m)^# Subtest: (.+)$", output)
        bare = {Path(name).as_posix() for name in names}
        if tests and (not names or any(Path(t).as_posix() in bare for t in tests)):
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


def execute(root, node, timeout, verbose=False):
    cmd = runner(root, node)
    wd = local(root, node.get("cwd", "."), dot=True)
    if not MAC or not BOX.is_file():
        return outcome("blocked", "Running tests requires sandbox-exec on macOS.")
    with tempfile.TemporaryDirectory(prefix="dev-loop-") as temp:
        scratch = Path(temp).resolve()
        target = scratch / "result.json"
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
        args += [str(target) if arg == "@result@" else arg for arg in cmd]
        env = dict(
            PATH=os.environ.get("PATH", os.defpath),
            TMPDIR=str(scratch),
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
            proc = subprocess.Popen(
                args,
                cwd=wd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                proc.wait(timeout=timeout)
            except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
                if isinstance(error, KeyboardInterrupt):
                    raise
                return outcome("blocked", "Test timed out.")
            log.seek(0)
            maximum = 4 * 1024 * 1024
            raw = log.read(maximum + 1)
            output = raw.decode("utf-8", "replace")
        if verbose and proc.returncode:
            # Explicit local troubleshooting only. Nothing from stdout is placed in state.
            print(output[:3000], file=sys.stderr)
        if node["kind"] != "jest":
            if len(raw) > maximum:
                return outcome("blocked", "Test output exceeded 4 MiB.")
            return parse_text(node["kind"], output, proc.returncode, node["tests"])
        try:
            if (
                not target.is_file()
                or target.is_symlink()
                or target.stat().st_size > 32 * 1024 * 1024
            ):
                raise ValueError
            return parse_jest(json.loads(target.read_text()), node, proc.returncode)
        except (ValueError, OSError, TypeError, AttributeError, KeyError):
            return outcome("blocked", "No valid Jest report. Check configuration and dependencies.")
