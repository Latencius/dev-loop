"""Behavioral oracles for scheduling, verification and state recovery."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills/dev-loop/scripts"))
import devloop
from graph import validate, load, Invalid, build_check
from checks import execute, outcome, parse_jest, parse_text


def step(name, deps=()):
    return dict(
        id=name,
        label=name,
        kind="node",
        tests=[name + ".test.js"],
        inputs=[name + ".js"],
        needs=list(deps),
        hint="Inspect the affected implementation.",
    )


class Graph(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.root, self.store = self.folder / "source", self.folder / "state"
        self.root.mkdir()
        self.store.mkdir()
        self.spec = dict(
            id="sample",
            goal="Check the sample project.",
            nodes=[step("join", ["a", "b"]), step("a"), step("b")],
        )
        for name in ["a", "b", "join"]:
            for suffix in [".js", ".test.js"]:
                (self.root / (name + suffix)).write_text("original")
        self.failed = set()
        self.calls = []

    def fake(self, root, n, timeout, verbose):
        self.calls.append(n["id"])
        if n["id"] in self.failed:
            return outcome("failed", "Tests failed.", 2, 1)
        return outcome("passed", "Passed.", 3)

    def check(self, **kw):
        return devloop.evaluate(
            self.root, self.spec, self.store, executor=kw.pop("executor", self.fake), **kw
        )

    def edit(self, f, new="revision"):
        (self.root / f).write_text(new)

    def test_plan_never_executes_or_writes(self):
        self.assertEqual(self.check(run=False)["status"], "pending")
        self.assertEqual(list(self.store.iterdir()), [])
        self.assertFalse(self.calls)

    def test_topological_order_and_selective_recovery(self):
        self.failed.add("a")
        first = self.check()
        self.assertEqual(first["ran"], ["a", "b"])
        self.assertEqual(first["nodes"][-1]["status"], "waiting")
        self.assertEqual(first["status"], "failed")
        self.assertEqual(self.check()["ran"], [])
        self.edit("a.js")
        self.failed.clear()
        after = self.check()
        self.assertEqual(after["ran"], ["a", "join"])
        self.assertEqual(after["reused"], ["b"])
        self.assertEqual(after["recoveries"], ["a"])
        self.assertEqual(self.check()["status"], "passed")
        self.assertEqual(len(self.calls), 4)

    def test_report_counts_successes_inside_a_failing_suite(self):
        self.failed.add("a")
        v = self.check()
        self.assertEqual(v["passed"], 5)
        self.assertEqual(v["failed"], 1)

    def test_passed_branch_is_invalidated_transitively(self):
        self.check()
        self.edit("b.js")
        out = self.check()
        self.assertEqual(out["ran"], ["b", "join"])
        self.assertEqual(out["reused"], ["a"])
        self.edit("join.js")
        self.assertEqual(self.check()["ran"], ["join"])

    def test_waiting_cannot_reuse_prior_green(self):
        self.check()
        self.edit("a.js")
        self.failed.add("a")
        self.assertEqual(self.check()["nodes"][-1]["status"], "waiting")

    def test_no_stale_result_when_source_is_edited_during_a_check(self):
        def edit_during(*args):
            if args[1]["id"] == "join":
                self.edit("a.js")
            return self.fake(*args)

        view = self.check(executor=edit_during)
        self.assertEqual(view["status"], "blocked")
        self.assertNotEqual(view["nodes"][-1]["status"], "passed")
        self.assertEqual(self.check()["ran"], ["a", "join"])

    def test_edit_during_a_repair_cannot_erase_the_test_review_requirement(self):
        self.failed.add("a")
        self.check()
        self.failed.clear()
        self.edit("a.js")

        def change_test(*args):
            self.edit("a.test.js", "a weaker test")
            return self.fake(*args)

        self.assertEqual(self.check(executor=change_test)["status"], "blocked")
        self.assertEqual(self.check(run=False)["status"], "blocked")
        self.assertEqual(self.check()["status"], "blocked")
        self.assertEqual(self.check(reviewed=["a"])["recoveries"], [])

    def test_no_execution_without_sandbox(self):
        with patch("checks.sys.platform", "unsupported"), patch("checks.subprocess.Popen") as launch:
            result = execute(self.root, step("a"), 1)
            self.assertEqual(result["status"], "blocked")
            launch.assert_not_called()

    def test_missing_inputs_and_unknown_build_are_never_accepted(self):
        (self.root / "a.js").unlink()
        view = self.check()
        self.assertEqual(view["status"], "blocked")
        self.assertEqual(view["ran"], ["b"])
        self.assertEqual(self.check(expected="android/2.0.0/42")["ran"], [])
        self.assertEqual(
            self.check(expected="android/2.0.0/42", observed="android/2.0.0/41")["status"],
            "blocked",
        )
        self.assertEqual(build_check("ios/1.2.0/7", "ios/1.2.0/7"), "")
        with self.assertRaises(Invalid):
            build_check("1.0", None)

    def test_different_source_tree_cannot_claim_same_result(self):
        self.check()
        root = self.folder / "other"
        root.mkdir()
        with self.assertRaises(Invalid):
            devloop.evaluate(root, self.spec, self.store, executor=self.fake)

    def test_retry_limit_survives_restart_and_requires_change(self):
        self.failed.add("a")
        for x in range(3):
            self.edit("a.js", str(x))
            view = self.check()
        self.assertEqual(view["status"], "exhausted")
        self.assertEqual(self.check(resume=["a"])["ran"], [])
        self.edit("a.js", "new approach")
        self.assertEqual(self.check()["status"], "exhausted")
        self.failed.clear()
        ok = self.check(resume=["a"])
        self.assertEqual(ok["status"], "passed")
        self.assertEqual(ok["recoveries"], ["a"])
        records = load(self.store / "state.json")["lessons"]["a"]
        self.assertEqual(records[-1]["failures_before_pass"], 3)

    def test_changing_failed_test_does_not_earn_a_recovery(self):
        self.failed.add("a")
        self.check()
        self.failed.clear()
        self.edit("a.test.js")
        self.assertEqual(self.check(run=False)["status"], "blocked")
        self.assertEqual(self.check()["status"], "blocked")
        reviewed = self.check(reviewed=["a"])
        self.assertEqual(reviewed["recoveries"], [])
        self.assertEqual(reviewed["status"], "passed")

    def test_unchanged_failure_stops_and_does_not_append_history(self):
        self.failed.add("a")
        self.check()
        self.check()
        state = load(self.store / "state.json")
        self.assertEqual(len(state["runs"]), 1)
        self.assertEqual(state["cache"]["a"]["attempt"], 1)

    def test_shared_input_changes_both_branches(self):
        self.edit("shared.js")
        self.spec["shared"] = ["shared.js"]
        self.check()
        self.edit("shared.js", "changed")
        self.assertEqual(self.check()["ran"], ["a", "b", "join"])

    def test_definition_change_invalidates_only_that_node_and_consumers(self):
        self.check()
        self.spec["nodes"][1]["hint"] = "Check a different cause."
        self.assertEqual(self.check()["ran"], ["a", "join"])

    def test_interruption_can_resume(self):
        def crash(*args):
            if args[1]["id"] == "b":
                raise KeyboardInterrupt
            return self.fake(*args)

        with self.assertRaises(KeyboardInterrupt):
            self.check(executor=crash)
        self.assertEqual(self.check()["ran"], ["b", "join"])

    def test_exclusive_lock(self):
        with devloop.locked(self.store):
            with self.assertRaises(Invalid):
                with devloop.locked(self.store):
                    self.fail()

    def test_cycle_duplicate_and_missing_dependency(self):
        for nodes in (
            [step("a", ["b"]), step("b", ["a"])],
            [step("a"), step("a")],
            [step("x", ["lost"])],
            [],
        ):
            with self.subTest(nodes=nodes), self.assertRaises(Invalid):
                validate(dict(self.spec, nodes=nodes))

    def test_reject_unscoped_paths_untrusted_commands_and_wrong_schema(self):
        for value in ("../elsewhere", "/tmp/source", ".env", "node_modules/x", "-e", ""):
            with self.subTest(value=value), self.assertRaises(Invalid):
                validate(dict(self.spec, shared=[value]))
        for data in (
            dict(command="echo no"),
            dict(kind="shell"),
            dict(tests=["ship.js"]),
            dict(required=["unproven"]),
        ):
            with self.assertRaises(Invalid):
                validate(dict(self.spec, nodes=[dict(step("a"), **data)]))
        with self.assertRaises(Invalid):
            validate(dict(self.spec, id=True))

    def test_unreadable_symlink_cannot_escape(self):
        external = self.folder / "outside"
        external.mkdir()
        (external / "private.js").write_text("not for this project")
        if sys.platform == "win32":
            # NTFS junctions exercise an escaping path without Developer Mode
            # or the privilege needed to create arbitrary file symlinks.
            import subprocess

            subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", "alias", external],
                cwd=self.root,
                check=True,
                capture_output=True,
            )
            self.assertTrue((self.root / "alias/private.js").samefile(external / "private.js"))
            self.spec["nodes"][1]["inputs"] = ["alias/private.js"]
        else:
            (self.root / "a.js").unlink()
            (self.root / "a.js").symlink_to(external / "private.js")
        v = self.check()
        self.assertEqual(v["status"], "blocked")
        self.assertNotIn("not for this project", json.dumps(v))

    def test_example_plan_is_valid(self):
        cart = Path(__file__).resolve().parents[2] / "examples/cart/plan.json"
        self.assertEqual(list(validate(load(cart))), ["price", "shipping", "checkout"])

    def test_test_and_implementation_are_not_interchangeable(self):
        bad = step("a")
        bad["inputs"] = ["a.test.js"]
        with self.assertRaises(Invalid):
            validate(dict(self.spec, nodes=[bad]))

    def test_test_environment_failure_is_not_a_fixed_regression(self):
        def missing(*args):
            return outcome("blocked", "missing")

        self.assertEqual(self.check(executor=missing)["status"], "blocked")
        self.assertEqual(self.check(retry=["a", "b"])["recoveries"], [])

    def test_edited_node_cannot_reset_failed_test_by_changing_the_plan(self):
        self.failed.add("a")
        self.check()
        self.failed.clear()
        self.edit("extra.test.js")
        self.spec["nodes"][1]["tests"] = ["extra.test.js"]
        self.assertEqual(self.check()["status"], "blocked")

    def test_no_secret_or_raw_output_in_evidence(self):
        self.edit("a.js", "sample_unique_secret")
        self.check()
        for f in self.store.iterdir():
            self.assertNotIn("sample_unique_secret", f.read_text(encoding="utf-8"))


class Results(unittest.TestCase):
    def test_expected_failure_is_counted_once_and_cannot_certify_a_fix(self):
        text = "Ran 2 tests in 0.01s\n\nOK (expected failures=1)\n"
        result = parse_text("unittest", text, 0)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual((result["passed"], result["failed"], result["skipped"]), (1, 0, 1))

    def test_unittest_requires_a_complete_summary(self):
        partial = "Ran 1 test in 0.01s\n"
        self.assertEqual(parse_text("unittest", partial, 0)["status"], "blocked")

    def test_jest_empty_or_skipped_and_missing_case(self):
        n = {"tests": ["trial.test.js"], "required": ["specific"]}
        data = {"success": True, "testResults": [{"assertionResults": []}]}
        self.assertEqual(parse_jest(data, n, 0)["status"], "blocked")
        cases = data["testResults"][0]["assertionResults"]
        cases.append(dict(status="passed", fullName="something else"))
        self.assertEqual(parse_jest(data, n, 0)["status"], "blocked")
        cases[0]["fullName"] = "specific success"
        self.assertEqual(parse_jest(data, n, 0)["status"], "passed")
        cases.append(dict(status="pending", fullName="missing"))
        self.assertEqual(parse_jest(data, n, 0)["status"], "blocked")

    def test_python_and_node_total_count_evidence(self):
        for name, output in [
            ("unittest", "Ran 2 tests in 1s\nOK"),
            ("node", "# tests 2\n# pass 2\n# fail 0\n"),
        ]:
            self.assertEqual(parse_text(name, output, 0)["passed"], 2)
            self.assertEqual(parse_text(name, "", 0)["status"], "blocked")
            self.assertEqual(parse_text(name, output, 2)["status"], "blocked")
        self.assertEqual(parse_text("node", "# tests 1\n# skipped 1\n", 0)["status"], "blocked")
        self.assertEqual(
            parse_text("unittest", "Ran 3 tests in 1s\nOK (skipped=2)", 0)["status"], "blocked"
        )
        self.assertEqual(
            parse_text("unittest", "Ran 1 test in 1s\nFAILED (failures=1)", 1)["status"], "failed"
        )
