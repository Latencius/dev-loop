"""Black-box checks through the platform sandbox, with throwaway files only."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1]
CLI = Path(os.environ.get("DEV_LOOP_CLI", HERE / "skills/dev-loop/scripts/devloop.py"))


class LocalChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="dev-loop-check-")
        self.addCleanup(tmp.cleanup)
        self.scratch = Path(tmp.name).resolve()
        self.root = self.scratch / "café app"
        self.root.mkdir()
        self.store = self.scratch / "records"
        self.spec = {
            "id": "trial",
            "goal": "Recheck the calculation.",
            "nodes": [
                {
                    "id": "calc",
                    "label": "Calculation",
                    "kind": "node",
                    "tests": ["calc.test.js"],
                    "inputs": ["calc.js"],
                    "hint": "Check the value.",
                }
            ],
        }
        self.spec["timeout"] = 15
        self.plan = self.scratch / "input.json"
        self.source("calc.js", "module.exports = 100")
        self.source(
            "calc.test.js",
            'const test = require("node:test");const assert=require("node:assert/strict");'
            + 'test("amount", () => assert.equal(require("./calc"), 200));',
        )

    def source(self, name, body):
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(body, encoding="utf-8")

    def invoke(self, *options, expected=0, action="run", custom=True):
        if custom and action != "list":
            self.plan.write_text(json.dumps(self.spec, ensure_ascii=False), encoding="utf-8")
        command = [
            sys.executable,
            "-B",
            str(CLI),
            action,
            "--root",
            str(self.root),
            "--store",
            str(self.store),
            "--json",
            "--verbose",
        ]
        if action != "list":
            command.extend(["--plan", str(self.plan)] if custom else ["--profile", "trial"])
        res = subprocess.run(
            [*command, *options],
            capture_output=True,
            encoding="utf-8",
            timeout=90,
            env={**os.environ, "DUMMY_PRIVATE_ENV": "never-copy-this"},
        )
        self.assertEqual(res.returncode, expected, (res.stderr, res.stdout))
        return json.loads(res.stdout) if res.stdout.strip() else {}

    def test_full_repair_cycle_and_new_session(self):
        self.assertEqual(self.invoke(expected=1)["status"], "failed")
        self.assertNotIn("trial", self.invoke(action="list"))
        self.source("calc.js", "module.exports = 200")
        v = self.invoke()
        self.assertEqual(v["recoveries"], ["calc"])
        self.assertIn("trial", self.invoke(action="list"))
        self.plan.unlink()
        self.assertEqual(self.invoke(custom=False)["ran"], [])
        self.assertIn("calc", self.invoke(action="lessons", custom=False))
        self.source("calc.js", "module.exports = 300")
        self.assertEqual(self.invoke(custom=False, expected=1)["nodes"][0]["prior_recoveries"], 1)
        self.assertNotIn("never-copy-this", str(list(v.values())))

    def test_actual_failure_numbers_are_actionable_without_raw_logs(self):
        self.source(
            "calc.test.js",
            """
const test=require('node:test'), a=require('node:assert/strict');
test('first',()=>{});
test('second',()=>a.equal(1,8));
test('third',()=>{});
test('fourth',()=>a.equal(0,9));
""",
        )
        view = self.invoke(expected=1)
        self.assertEqual(view["nodes"][0]["failures"], [2, 4])
        self.assertNotIn(
            "AssertionError", (Path(view["directory"]) / "last.json").read_text(encoding="utf-8")
        )

    def test_skip_is_not_pass(self):
        self.source("calc.test.js", 'require("node:test").skip("later",()=>{})')
        self.assertEqual(self.invoke(expected=2)["status"], "blocked")

    def test_no_tests_is_not_pass(self):
        self.source("calc.test.js", "// empty")
        self.assertEqual(self.invoke(expected=2)["status"], "blocked")

    def test_no_implicit_external_mutation_or_inherited_key(self):
        self.source(
            "calc.test.js",
            """const test=require("node:test"), fs=require("node:fs"), a=require("node:assert");
test("isolation",()=>{
  a.equal(process.env.DUMMY_PRIVATE_ENV, undefined);
  a.throws(()=>fs.writeFileSync("must-not-exist.txt","probe"),e=>["EPERM","EACCES","EROFS"].includes(e.code));
  fs.writeFileSync(process.env.TMPDIR+"/temp","ok");
});""",
        )
        self.assertEqual(self.invoke()["status"], "passed")
        self.assertFalse((self.root / "must-not-exist.txt").exists())

    def test_case_has_project_identity(self):
        self.source("calc.js", "module.exports = 200")
        self.invoke()
        self.root = self.scratch / "separate"
        self.root.mkdir()
        self.assertNotIn("trial", self.invoke(action="list"))

    def test_unknown_device_version_holds_gate_and_runs_no_tests(self):
        self.spec["expected"] = "android/2.0.0/42"
        for extra in ([], ["--observed", "android/2.0.0/41"]):
            v = self.invoke(*extra, expected=2)
            self.assertEqual(v["ran"], [])
            self.assertEqual(v["status"], "blocked")
        self.assertEqual(
            self.invoke("--observed", "android/2.0.0/42", expected=1)["status"], "failed"
        )

    def test_no_metadata_for_unreviewed_or_failing_recipes(self):
        self.spec["nodes"][0]["command"] = "echo unsafe"
        self.invoke(expected=2)
        self.assertFalse(self.store.exists())

    def test_state_cannot_be_written_into_the_source_tree(self):
        self.store = self.root / "reports"
        self.invoke(expected=2)
        self.assertFalse(self.store.exists())

    def test_timeout_has_reason_and_stops_child(self):
        self.spec["timeout"] = 1
        self.source(
            "calc.test.js", 'require("node:test")("slow",()=>new Promise(r=>setTimeout(r,20000)))'
        )
        v = self.invoke(expected=2)
        self.assertIn("timed out", v["nodes"][0]["detail"])

    def test_python_project_import_and_no_network(self):
        self.source("money.py", "def price(): return 101")
        self.source(
            "cases/test_price.py",
            """import socket,sys,unittest
from money import price
class Price(unittest.TestCase):
    def test_price(self):
        self.assertEqual(price(), 101)
    def test_network_isolation(self):
        if sys.platform == "win32":
            # Windows permits a local bind. Check the OS token here and an
            # actual connection to a live host listener in the companion test.
            import ctypes as c
            get_info = c.windll.advapi32.GetTokenInformation
            token = c.c_void_p(-4)  # GetCurrentProcessToken pseudo-handle
            count = c.c_ulong()
            value = c.c_ulong()
            self.assertTrue(get_info(token, 29, c.byref(value), 4, c.byref(count)))
            self.assertEqual(value.value, 1)  # TokenIsAppContainer
            get_info(token, 30, None, 0, c.byref(count))
            capabilities = c.create_string_buffer(count.value)
            self.assertTrue(get_info(token, 30, capabilities, len(capabilities), c.byref(count)))
            self.assertEqual(c.c_ulong.from_buffer(capabilities).value, 0)  # TokenCapabilities
        else:
            with socket.socket() as s:
                with self.assertRaises(PermissionError):
                    s.bind(("127.0.0.1",0))
""",
        )
        self.spec["nodes"][0].update(kind="unittest", inputs=["money.py"], tests=["cases"])
        self.assertEqual(self.invoke()["passed"], 2)

    def test_nested_cwd_and_unicode_report(self):
        self.source("日本語 app/src/value.js", "module.exports = 2")
        self.source(
            "日本語 app/tests/価格.test.js",
            'require("node:test")("合計", () => require("node:assert").equal(require("../src/value"), 2));',
        )
        self.spec["goal"] = "価格の合計"
        self.spec["nodes"][0].update(
            cwd="日本語 app", inputs=["日本語 app/src"], tests=["tests/価格.test.js"]
        )
        result = self.invoke()
        self.assertEqual(result["nodes"][0]["tests"], ["日本語 app/tests/価格.test.js"])
        report = Path(result["directory"]) / "report.md"
        self.assertIn(self.spec["goal"], report.read_text(encoding="utf-8"))
        self.assertEqual(self.invoke(custom=False)["reused"], ["calc"])

    def test_cannot_contact_host_or_overwrite_a_file(self):
        import socket

        self.spec["nodes"][0].update(kind="unittest", inputs=["calc.js"], tests=["cases"])
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            self.source(
                "cases/test_sandbox.py",
                f"""import os, pathlib, socket, tempfile, unittest

class Sandbox(unittest.TestCase):
    def test_access(self):
        self.assertNotIn("DUMMY_PRIVATE_ENV", os.environ)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", {listener.getsockname()[1]}), timeout=2).close()
        with self.assertRaises(OSError):
            pathlib.Path("calc.js").write_text("forbidden")
        scratch = pathlib.Path(tempfile.gettempdir())
        self.assertEqual(scratch.resolve(), pathlib.Path(os.environ["HOME"]).resolve())
        (scratch / "probe").write_bytes(b"ok")
""",
            )
            self.assertEqual(self.invoke()["passed"], 1)
        self.assertEqual(
            (self.root / "calc.js").read_text(encoding="utf-8"), "module.exports = 100"
        )

    def test_node_files_have_independent_globals_and_combined_results(self):
        self.source(
            "calc.test.js",
            'const test = require("node:test"), a = require("node:assert/strict");'
            'test("first", () => { a.equal(globalThis.sharedProbe, undefined); '
            "globalThis.sharedProbe = true; });",
        )
        self.source(
            "other.test.mjs",
            'import test from "node:test"; import a from "node:assert/strict"; '
            'import amount from "./calc.js"; '
            'test("second", () => { a.equal(globalThis.sharedProbe, undefined); '
            "globalThis.sharedProbe = true; a.equal(amount, 200); });",
        )
        self.spec["nodes"][0]["tests"].append("other.test.mjs")
        first = self.invoke(expected=1)
        self.assertEqual(first["nodes"][0]["failures"], [2])
        self.source("calc.js", "module.exports = 200")
        self.assertEqual(self.invoke()["passed"], 2)
        self.source("other.test.mjs", "// empty")
        self.assertEqual(self.invoke(expected=2)["status"], "blocked")

    def test_local_workspace_package_is_readable(self):
        self.source("packages/math/package.json", '{"name":"@demo/math","main":"index.js"}')
        self.source("packages/math/index.js", "module.exports = 250")
        self.source(
            "calc.test.js",
            'require("node:test")("workspace", () => '
            'require("node:assert").equal(require("@demo/math"), 250));',
        )
        self.spec["nodes"][0]["inputs"].append("packages/math")
        package = self.root / "packages/math"
        alias = self.root / "node_modules/@demo/math"
        alias.parent.mkdir(parents=True)
        if os.name == "nt":
            subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", alias, package],
                check=True,
                capture_output=True,
            )
        else:
            alias.symlink_to(package, target_is_directory=True)
        self.assertEqual(self.invoke()["passed"], 1)
        self.assertTrue(alias.samefile(package))

    def test_mixed_python_and_node_checks_have_fresh_scratch(self):
        self.source(
            "calc.test.js",
            'require("node:test")("first", () => '
            'require("node:fs").writeFileSync(process.env.TMPDIR+"/private", "one"));',
        )
        self.source(
            "cases/test_scratch.py",
            "import os, pathlib, unittest\n"
            "class Scratch(unittest.TestCase):\n"
            "    def test_fresh(self):\n"
            "        self.assertFalse((pathlib.Path(os.environ['TMPDIR']) / 'private').exists())\n",
        )
        self.spec["nodes"].append(
            dict(
                self.spec["nodes"][0], id="python", kind="unittest", tests=["cases"], needs=["calc"]
            )
        )
        self.assertEqual(self.invoke()["passed"], 2)
        self.assertEqual(self.invoke(custom=False)["reused"], ["calc", "python"])

    def test_jest_local_runner(self):
        import shutil

        modules = os.environ.get("DEV_LOOP_JEST_MODULES")
        if not modules:
            self.skipTest("Set DEV_LOOP_JEST_MODULES to a local node_modules directory with Jest.")
        shutil.copytree(modules, self.root / "node_modules", symlinks=True)
        self.source("package.json", '{"name":"trial","private":true}')
        self.source("app/calc.test.js", 'test("合計", () => expect(require("../calc")).toBe(200));')
        self.spec["nodes"][0].update(kind="jest", cwd="app", required=["合計"])
        first = self.invoke(expected=1)
        self.assertEqual(first["nodes"][0]["failures"], [1])
        self.source("calc.js", "module.exports = 200")
        repaired = self.invoke()
        self.assertEqual((repaired["recoveries"], repaired["passed"]), (["calc"], 1))

    def test_plain_metadata_does_not_trigger_test_rewrite(self):
        self.invoke(expected=1)
        self.source("calc.test.js", 'require("node:test")("different",()=>{})')
        self.assertEqual(self.invoke(expected=2)["ran"], [])
        self.assertEqual(self.invoke("--reviewed", "calc")["recoveries"], [])

    def test_interruption_after_limit_never_turns_into_acceptance(self):
        self.spec["limit"] = 1
        self.assertEqual(self.invoke(expected=3)["status"], "exhausted")
        self.source("calc.js", "module.exports = 200")
        self.assertEqual(self.invoke(expected=3)["ran"], [])
        self.assertEqual(self.invoke("--resume", "calc")["status"], "passed")


if __name__ == "__main__":
    unittest.main()
