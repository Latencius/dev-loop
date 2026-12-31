"""Validate plans and fingerprint their declared input closures. No project code runs here."""

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import sys

from checks import Invalid, digest, local, relative, runner
from host import linked

HERE = Path(__file__).resolve().parent
ID = re.compile(r"[a-z][a-z0-9-]{0,47}")
VERSION = re.compile(r"(android|ios)/[0-9]+(?:\.[0-9]+){1,3}/[0-9]+(?:\.[0-9]+)*")
SKIP = {".git", "node_modules", "__pycache__", ".venv", ".pytest_cache"}
ENGINE = {p.name: digest(p) for p in HERE.glob("*.py")}


def key(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def clean_text(s):
    return isinstance(s, str) and s.strip() and len(s) <= 512 and all(ord(c) >= 32 for c in s)


def strings(value):
    return (
        isinstance(value, list)
        and all(clean_text(i) for i in value)
        and len(set(value)) == len(value)
    )


def no_duplicates(items):
    result = {}
    for name, val in items:
        if name in result:
            raise Invalid("Duplicate JSON key.")
        result[name] = val
    return result


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=no_duplicates)


def validate(plan):
    if not isinstance(plan, dict) or set(plan) - {
        "id",
        "goal",
        "shared",
        "nodes",
        "outside",
        "limit",
        "timeout",
        "expected",
    }:
        raise Invalid("Expected a plan object with known fields.")
    if (
        not isinstance(plan.get("id"), str)
        or not ID.fullmatch(plan["id"])
        or not clean_text(plan.get("goal"))
    ):
        raise Invalid("Check the plan id and goal.")
    if not isinstance(plan.get("nodes"), list) or not 1 <= len(plan["nodes"]) <= 60:
        raise Invalid("A plan must have 1 to 60 nodes.")
    if "expected" in plan and not VERSION.fullmatch(str(plan["expected"])):
        raise Invalid("Use a build identifier such as android/2.0.0/42 for expected.")
    for name, default, high in (("limit", 3, 10), ("timeout", 90, 900)):
        if type(plan.get(name, default)) is not int or not 1 <= plan.get(name, default) <= high:
            raise Invalid("Check the attempt limit and timeout.")
    if not strings(plan.get("shared", [])) or not strings(plan.get("outside", [])):
        raise Invalid("shared and outside must be arrays of unique strings.")
    for item in plan.get("shared", []):
        relative(item)
    nodes = {}
    for n in plan["nodes"]:
        if not isinstance(n, dict) or set(n) - {
            "id",
            "label",
            "kind",
            "needs",
            "cwd",
            "tests",
            "inputs",
            "exclude",
            "hint",
            "required",
        }:
            raise Invalid("Expected a node object with known fields.")
        i = n.get("id")
        if not isinstance(i, str) or not ID.fullmatch(i) or i in nodes:
            raise Invalid("Duplicate or invalid node ID.")
        if not clean_text(n.get("label")) or not clean_text(n.get("hint")):
            raise Invalid(i + " needs a label and a repair hint.")
        if n.get("kind") not in ("jest", "node", "unittest"):
            raise Invalid(i + " has an unsupported test runner.")
        for name in ("needs", "tests", "inputs", "exclude", "required"):
            if not strings(n.get(name, [])):
                raise Invalid(i + " field " + name + " must be an array of unique strings.")
        if not n.get("tests") or not n.get("inputs"):
            raise Invalid(i + " requires tests and inputs.")
        if n.get("required") and n["kind"] != "jest":
            raise Invalid("Only Jest supports required test names.")
        if n["kind"] == "unittest" and len(n["tests"]) != 1:
            raise Invalid("Specify exactly one test directory for unittest.")
        relative(n.get("cwd", "."), True)
        for item in n["tests"] + n["inputs"] + n.get("exclude", []):
            relative(item)
        testing = {Path(n.get("cwd", ".")) / t for t in n["tests"]}
        if not {Path(x) for x in n["inputs"]} - testing:
            raise Invalid(i + " needs implementation inputs in addition to tests.")
        if n["kind"] != "unittest":
            for t in n["tests"]:
                if not re.search(r"(?:^|[./_-])(?:test|spec)(?:[./_-]|$)", t) or Path(
                    t
                ).suffix not in (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".mts", ".cts"):
                    raise Invalid("Select only test or spec files.")
        nodes[i] = n
    ordered = {}
    while len(ordered) < len(nodes):
        ready = [
            i
            for i, n in nodes.items()
            if i not in ordered and set(n.get("needs", [])) <= ordered.keys()
        ]
        if not ready:
            raise Invalid(
                "Cycle or undefined dependency affecting "
                + ", ".join(i for i in nodes if i not in ordered)
            )
        for i in ready:
            ordered[i] = nodes[i]
    return ordered


def paths(root, names, omitted=()):
    found = {}
    for name in names:
        p = local(root, name)
        if not p.exists():
            raise Invalid("Missing input " + name)
        if p.is_file():
            found[name] = p
            continue
        if not p.is_dir() or linked(p):
            raise Invalid("Invalid input type for " + name)
        count = 0

        def walk_error(exc):
            raise Invalid("Cannot read input " + name) from exc

        for folder, dirs, files in os.walk(p, onerror=walk_error):
            dirs[:] = [d for d in dirs if os.path.normcase(d) not in SKIP and not d.startswith(".")]
            if any(linked(Path(folder) / d) for d in dirs):
                raise Invalid("Linked directory inside " + name)
            for leaf in files:
                if leaf.startswith(".") or leaf.endswith((".pyc", ".pyo")):
                    continue
                pp = Path(folder) / leaf
                rel = pp.relative_to(root).as_posix()
                if rel in omitted:
                    continue
                if linked(pp) or not pp.is_file():
                    raise Invalid("Check for symlinks or special files in the input directory.")
                found[rel] = pp
                count += 1
        if not count:
            raise Invalid("Empty input directory " + name)
    return found


def snapshot(root, plan, nodes):
    memo, infos = {}, {}

    def hashed(p):
        if p not in memo:
            memo[p] = digest(p)
        return memo[p]

    def signature(files):
        return {name: hashed(p) for name, p in files.items()}

    for i, node in nodes.items():
        try:
            wd = local(root, node.get("cwd", "."), dot=True)
            if not wd.is_dir():
                raise Invalid("Missing test working directory.")
            test_names = [(wd / name).relative_to(root).as_posix() for name in node["tests"]]
            for t in test_names:
                path = local(root, t)
                if node["kind"] == "unittest":
                    if not path.is_dir():
                        raise Invalid("Missing test directory " + t)
                elif not path.is_file():
                    raise Invalid("Missing test file " + t)
            results = signature(paths(root, test_names))
            if node["kind"] == "unittest":
                results = {f: h for f, h in results.items() if f.endswith(".py")}
                if not any(Path(f).name.startswith("test") for f in results):
                    raise Invalid("No test*.py files found.")
            ins = signature(paths(root, node["inputs"], node.get("exclude", [])))
            ins.update(signature(paths(root, plan.get("shared", []))))
            cmd = runner(root, node)
            files = [Path(cmd[0])] + ([Path(cmd[1])] if node["kind"] == "jest" else [])
            tools = [(str(p.resolve()), p.stat().st_size, p.stat().st_mtime_ns) for p in files]
            deps = {j: infos[j]["key"] for j in node.get("needs", [])}
            parts = [
                ENGINE,
                node,
                plan["goal"],
                tools,
                platform.platform(),
                sys.version,
                ins,
                results,
                deps,
                plan.get("timeout", 90),
            ]
            infos[i] = dict(key=key(parts), tests=key(results), count=len(set(ins) | set(results)))
        except (Invalid, OSError) as e:
            infos[i] = dict(
                key=None, error=str(e) if isinstance(e, Invalid) else "Cannot read input."
            )
    return infos


def build_check(expected, observed):
    if expected is None and observed is None:
        return ""
    if not expected or not VERSION.fullmatch(expected):
        raise Invalid("Specify an expected build such as android/2.0.0/42.")
    if not observed:
        return "Confirm the installed platform, version and build before testing."
    if not VERSION.fullmatch(observed):
        raise Invalid("Specify an observed build such as android/2.0.0/42.")
    if observed != expected:
        return "The installed build differs from the target. Check the rollout before reproducing the issue."
    return ""
