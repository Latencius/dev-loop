#!/usr/bin/env python3
"""Local verification graph. Codex edits the intended source between these checks."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import time

# Keep the installed skill read-only, even when invoked without python -B.
sys.dont_write_bytecode = True
from host import exclusive, linked, utf8_streams  # noqa: E402
from checks import Invalid, execute, outcome, session  # noqa: E402
from graph import ID, build_check, key, load, snapshot, validate  # noqa: E402

EXIT = {"passed": 0, "failed": 1, "blocked": 2, "exhausted": 3, "pending": 1}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write(path, body):
    f = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8")
    try:
        with f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


@contextmanager
def locked(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = directory / ".lock"
    if linked(directory) or linked(lock):
        raise Invalid("The state directory and lock must not be links.")
    try:
        with exclusive(lock):
            yield
    except BlockingIOError as exc:
        raise Invalid("This project and plan already have a run in progress.") from exc


def describe(view):
    headings = {
        "passed": "Local checks passed",
        "failed": "Repair the failing checks",
        "blocked": "Verification needs attention",
        "exhausted": "Attempt limit reached",
        "pending": "Checks pending",
    }
    lines = [
        "# " + view["goal"],
        "",
        "**" + headings[view["status"]] + "**",
        "",
        f"{len(view['ran'])} ran · {len(view['reused'])} reused | "
        f"{view['passed']} passed · {view['failed']} failed · {view['skipped']} skipped",
        "",
    ]
    if view.get("device"):
        lines.extend([view["device"], ""])
    for node in view["nodes"]:
        mark = " (cached)" if node["id"] in view["reused"] else ""
        lines.append(
            f"- **{node['label']}** (`{node['id']}`) — {node['status']}{mark}. "
            f"{node['detail']} ({node['passed']} passed, {node['failed']} failed, {node['skipped']} skipped)"
        )
        if node["status"] in ("failed", "exhausted", "blocked"):
            if node.get("prior_recoveries"):
                lines.append(
                    f"  - See `lessons` for {node['prior_recoveries']} previous recoveries."
                )
            lines.append("  - " + node["next"])
            lines.append("  - Tests in " + ", ".join(node["tests"]))
            if node.get("failures"):
                lines.append("  - Failing test numbers " + ", ".join(map(str, node["failures"])))
    if view["recoveries"]:
        lines.extend(["", "Recovered with the same tests — " + ", ".join(view["recoveries"])])
    if view["outside"]:
        lines.extend(["", "Outside this check — " + ", ".join(view["outside"])])
    lines.extend(["", "Results cover the declared inputs and local checks only.", ""])
    return "\n".join(lines)


def summary(rows):
    states = {r["status"] for r in rows}
    for state in ("exhausted", "blocked", "failed", "pending"):
        if state in states:
            return state
    return "passed" if states == {"passed"} else "blocked"


def evaluate(
    root,
    plan,
    directory,
    *,
    run=True,
    expected=None,
    observed=None,
    retry=(),
    resume=(),
    reviewed=(),
    verbose=False,
    executor=execute,
):
    """One pass per revision. A failed node never authorizes a dependent check."""
    nodes = validate(plan)
    if (set(retry) | set(resume) | set(reviewed)) - nodes.keys():
        raise Invalid("Unknown node ID.")
    if plan.get("expected") and expected and plan["expected"] != expected:
        raise Invalid("The supplied build conflicts with the plan.")
    expected = plan.get("expected", expected)
    block = build_check(expected, observed)
    statefile = directory / "state.json"
    if linked(directory) or linked(statefile):
        raise Invalid("The state directory and lock must not be links.")
    ident = key([str(root), plan["id"]])
    state = (
        load(statefile)
        if statefile.is_file()
        else {"schema": 1, "identity": ident, "cache": {}, "runs": [], "lessons": {}}
    )
    if state.get("identity") != ident or state.get("schema") != 1:
        raise Invalid("State belongs to another project, plan or schema.")

    def save():
        write(statefile, json.dumps(state, ensure_ascii=False, indent=2) + "\n")

    before = {} if block else snapshot(root, plan, nodes)
    cache = state["cache"]
    prior_failures = {i: row for i, row in cache.items() if row.get("failed_tests")}
    limit = plan.get("limit", 3)
    ran, reused, rows, new_lessons = [], [], {}, {}
    start = now()
    for i, node in nodes.items():
        old = cache.get(i, {})
        info = before.get(i, {})
        missing = [p for p in node.get("needs", []) if rows[p]["status"] != "passed"]
        if block:
            row = outcome("waiting", "Check the installed build first.")
        elif missing:
            row = outcome("waiting", "Waiting for " + ", ".join(missing))
        elif not info.get("key"):
            row = outcome("blocked", info["error"])
        elif old.get("key") == info["key"] and i not in retry:
            row = old.copy()
            reused.append(i)
        elif old.get("status") == "exhausted" and not (i in resume and old["key"] != info["key"]):
            row = outcome("exhausted", "Revisit the cause, change inputs, then use --resume " + i)
        elif old.get("failed_tests") and old["failed_tests"] != info["tests"] and i not in reviewed:
            row = outcome(
                "blocked", "Tests changed after failure. Review the diff against the requirement."
            )
        elif i in retry and old.get("status") == "passed" and old.get("key") == info["key"]:
            raise Invalid("These inputs have already passed.")
        elif not run:
            row = outcome("pending", "Needs a run.")
        else:
            tick = time.monotonic()
            try:
                row = executor(root, node, plan.get("timeout", 90), verbose)
            except (OSError, Invalid) as e:
                row = outcome(
                    "blocked",
                    str(e) if isinstance(e, Invalid) else "Could not start the test environment.",
                )
            ran.append(i)
            count = 0 if i in resume and old.get("status") == "exhausted" else old.get("attempt", 0)
            row.update(
                key=info["key"],
                tested=now(),
                attempt=count,
                ms=round(1000 * (time.monotonic() - tick)),
                failed_tests=old.get("failed_tests"),
                files=info["count"],
                failure_count=old.get("failure_count", 0),
            )
            if row["status"] == "failed":
                row["attempt"] = count + 1
                # Resuming resets the retry budget but preserves same-test history.
                row["failure_count"] = (
                    row["failure_count"] + 1 if row["failed_tests"] == info["tests"] else 1
                )
                row["failed_tests"] = info["tests"]
                if row["attempt"] >= limit:
                    row["status"] = "exhausted"
                    row["detail"] = (
                        "Attempt limit reached. Reassess the cause or the test strategy."
                    )
            elif row["status"] == "passed":
                if row["failed_tests"] and row["failed_tests"] == info["tests"]:
                    new_lessons[i] = dict(
                        test_key=info["tests"],
                        resolved=row["tested"],
                        failures_before_pass=row["failure_count"],
                        passing_tests=row["passed"],
                    )
                row["attempt"] = 0
                row["failure_count"] = 0
                row["failed_tests"] = None
            cache[i] = row.copy()
            save()  # A crash before a downstream check must not lose completed work.
        rows[i] = row
    if ran:
        # Reject both direct and transitive stale evidence, including edits during a long test.
        after = snapshot(root, plan, nodes)
        for i, node in nodes.items():
            if before[i] != after[i] or any(
                rows[j]["status"] != "passed" for j in node.get("needs", [])
            ):
                if before[i] != after[i]:
                    rows[i] = outcome(
                        "blocked", "Inputs changed during the run. Check the new revision."
                    )
                elif rows[i]["status"] != "waiting":
                    rows[i] = outcome("waiting", "An upstream result changed.")
                if i in ran or i in reused:
                    # Discard stale results without losing a previous failure's review gate.
                    if i in prior_failures:
                        cache[i] = prior_failures[i]
                    else:
                        cache.pop(i, None)
                new_lessons.pop(i, None)
                if i in reused:
                    reused.remove(i)
    for i, row in rows.items():
        node = nodes[i]
        next_action = node["hint"]
        if row["status"] == "blocked":
            next_action = "Resolve missing inputs or evidence, then retry this node."
        if row["status"] == "exhausted":
            next_action = "Stop retries and reassess the reproduction and cause."
        row.update(
            id=i,
            label=node["label"],
            needs=node.get("needs", []),
            tests=[(Path(node.get("cwd", ".")) / x).as_posix() for x in node["tests"]],
        )
        row["next"] = next_action
        row["prior_recoveries"] = sum(
            1
            for record in state["lessons"].get(i, [])
            if record["test_key"] == before.get(i, {}).get("tests")
        )
        row.pop("failed_tests", None)
    view = dict(
        id=plan["id"],
        goal=plan["goal"],
        outside=plan.get("outside", []),
        start=start,
        end=now(),
        status="blocked" if block else summary(list(rows.values())),
        ran=ran,
        reused=reused,
        nodes=list(rows.values()),
        recoveries=list(new_lessons),
        passed=sum(r["passed"] for r in rows.values()),
        failed=sum(r["failed"] for r in rows.values()),
        skipped=sum(r["skipped"] for r in rows.values()),
        device=block or (("Reported build matches the target " + expected) if expected else ""),
    )
    if run:
        for i, lesson in new_lessons.items():
            records = state["lessons"].setdefault(i, [])
            state["lessons"][i] = (records + [lesson])[-12:]
        activity = dict(
            start=start,
            end=view["end"],
            status=view["status"],
            ran=ran,
            reused=reused,
            recoveries=view["recoveries"],
            results={i: [r["status"], r["passed"], r["failed"]] for i, r in rows.items()},
        )
        if ran or not state["runs"] or state["runs"][-1]["results"] != activity["results"]:
            state["runs"] = (state["runs"] + [activity])[-60:]
        save()
        write(directory / "last.json", json.dumps(view, ensure_ascii=False, indent=2) + "\n")
        write(directory / "report.md", describe(view))
    return view


def profile_path(store, root, name):
    if not ID.fullmatch(name):
        raise Invalid("Invalid profile ID.")
    return store / (name + "-" + key(str(root))[:12]) / "verified.json"


def available(store, root):
    """Remember only plans that really completed, isolated by the resolved project path."""
    result = {}
    if store.is_dir():
        suffix = "-" + key(str(root))[:12]
        for p in sorted(store.glob("*" + suffix + "/verified.json")):
            name = p.parent.name[: -len(suffix)]
            if name in result or not ID.fullmatch(name) or linked(p) or linked(p.parent):
                continue
            spec = load(p)
            validate(spec)
            if name != spec["id"]:
                raise Invalid("Saved plan ID mismatch.")
            result[name] = ("verified for this project", spec["goal"])
    return result


def main():
    utf8_streams()
    p = argparse.ArgumentParser(
        description="Run or resume local tests using their declared dependencies."
    )
    p.add_argument("action", choices=["list", "plan", "run", "lessons"])
    g = p.add_mutually_exclusive_group()
    g.add_argument("--profile", help="ID of a plan that passed in this project")
    g.add_argument("--plan", type=Path, help="path to a JSON plan")
    p.add_argument("--root", type=Path, default=Path.cwd(), help="project directory")
    p.add_argument("--store", type=Path, help="directory for local state, outside the project")
    p.add_argument("--expected", help="target build, e.g. android/2.0.0/42")
    p.add_argument("--observed", help="build observed on the device")
    p.add_argument(
        "--retry",
        action="append",
        default=[],
        help="retry an unsuccessful node after fixing its environment",
    )
    p.add_argument(
        "--resume",
        action="append",
        default=[],
        help="resume an exhausted node after changing inputs and approach",
    )
    p.add_argument(
        "--reviewed",
        action="append",
        default=[],
        help="acknowledge a reviewed test change after failure",
    )
    p.add_argument("--verbose", action="store_true", help="print a short failure log to stderr")
    p.add_argument("--json", action="store_true", help="emit machine-readable results")
    args = p.parse_args()
    root = args.root.resolve(strict=True)
    default = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "dev-loop" / "v1"
    store = (args.store or default).expanduser().resolve()
    if args.action == "list":
        catalog = available(store, root)
        if args.json:
            print(json.dumps(catalog, ensure_ascii=False))
        else:
            for name, (origin, goal) in catalog.items():
                print(name, "|", origin, "|", goal)
        return 0
    if not args.plan and not args.profile:
        p.error("specify --profile or --plan")
    if not root.is_dir() or root == Path.home().resolve() or root.parent == root:
        raise Invalid("Choose a specific project directory.")
    if store == root or root in store.parents:
        raise Invalid("Keep the state directory outside the project.")
    path = args.plan or profile_path(store, root, args.profile)
    if not path.is_file() or linked(path) or (args.profile and linked(path.parent)):
        raise Invalid("Plan not found. Use list to see verified profiles.")
    spec = load(path)
    nodes = validate(spec)
    if args.profile and args.profile != spec["id"]:
        raise Invalid("The profile ID and plan ID differ.")
    directory = store / (spec["id"] + "-" + key(str(root))[:12])
    if args.action == "lessons":
        path = directory / "state.json"
        if linked(directory) or linked(path):
            raise Invalid("The state directory and lock must not be links.")
        learned = load(path)["lessons"] if path.exists() else {}
        current = snapshot(root, spec, nodes)
        same = {
            i: [item for item in items if item["test_key"] == current.get(i, {}).get("tests")]
            for i, items in learned.items()
            if i in nodes
        }
        same = {i: items for i, items in same.items() if items}
        if args.json:
            print(json.dumps(same, ensure_ascii=False))
        elif not same:
            print("No recoveries recorded for the current tests.")
        else:
            for name, cases in same.items():
                print(nodes[name]["label"], cases[-1]["resolved"], "recoveries", len(cases))
                print("  " + nodes[name]["hint"])
        return 0
    kw = dict(
        expected=args.expected,
        observed=args.observed,
        retry=args.retry,
        resume=args.resume,
        reviewed=args.reviewed,
        verbose=args.verbose,
    )
    if args.action == "run":
        with locked(directory), session(root) as executor:
            view = evaluate(root, spec, directory, executor=executor, **kw)
            if view["status"] == "passed" and args.plan:
                write(
                    directory / "verified.json",
                    json.dumps(spec, ensure_ascii=False, indent=2) + "\n",
                )
    else:
        view = evaluate(root, spec, directory, run=False, **kw)
    view["directory"] = str(directory)
    if args.json:
        print(json.dumps(view, ensure_ascii=False))
    else:
        print(describe(view))
        if args.action == "run":
            print("Report", directory / "report.md")
    return (
        EXIT[view["status"]] if args.action == "run" else (2 if view["status"] == "blocked" else 0)
    )


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Invalid, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print("Check stopped. " + str(exc), file=sys.stderr)
        sys.exit(2)
