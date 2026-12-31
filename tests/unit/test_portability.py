"""Host-independent checks for Windows paths, lock and stream behavior."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

BASE = Path(__file__).resolve().parents[2]
SCRIPTS = (BASE / "skills" if (BASE / "skills/dev-loop").is_dir() else BASE) / "dev-loop/scripts"
sys.path.insert(0, str(SCRIPTS))

import devloop
from checks import Invalid, parse_text, relative
from graph import load


class Portability(unittest.TestCase):
    def test_drive_relative_unc_stream_and_device_paths_are_not_plan_inputs(self):
        for path in (
            "C:other",
            "D:/project",
            r"\\server\share",
            r"\root",
            "//host/share",
            "tests/file.py:extra",
            "folder/con.txt",
            "aux",
            "dir/Lpt2",
            "test/file.",
            "dir/.. /x",
            "tests/COM1.js",
            "./--inspect.test.js",
        ):
            with self.subTest(path=path), self.assertRaises(Invalid):
                relative(path)
        self.assertEqual(relative("日本語 folder/ok.py").as_posix(), "日本語 folder/ok.py")

    def test_windows_utf8_bom_and_crlf_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp) / "測定.json"
            plan.write_bytes('{"goal":"合計の計算"}\r\n'.encode("utf-8-sig"))
            self.assertEqual(load(plan), {"goal": "合計の計算"})

    def test_windows_tap_file_placeholder_is_not_a_test(self):
        for name in [r"sub\calc.test.js", r"C:\a project\sub\calc.test.js", "sub/calc.test.js"]:
            output = f"# Subtest: {name}\r\nok 1 - {name}\r\n# tests 1\r\n# pass 1\r\n# fail 0\r\n"
            with self.subTest(name=name):
                self.assertEqual(
                    parse_text("node", output, 0, ["sub/calc.test.js"])["status"], "blocked"
                )

    def test_windows_unittest_failures_retain_the_position(self):
        output = ".F.\r\nRan 3 tests in 0.1s\r\n\r\nFAILED (failures=1)\r\n"
        row = parse_text("unittest", output, 1)
        self.assertEqual((row["status"], row["failures"]), ("failed", [2]))

    def test_released_lock_can_be_reacquired_by_another_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = (
                "from pathlib import Path\n"
                "import sys\n"
                "sys.path.insert(0,sys.argv[1])\n"
                "import devloop\n"
                "try:\n"
                "    with devloop.locked(Path(sys.argv[2])): pass\n"
                "except devloop.Invalid: sys.exit(2)\n"
            )
            cmd = [sys.executable, "-I", "-B", "-c", script, str(SCRIPTS), tmp]
            with devloop.locked(Path(tmp)):
                self.assertEqual(subprocess.run(cmd, timeout=10).returncode, 2)
            self.assertEqual(subprocess.run(cmd, timeout=10).returncode, 0)

    def test_missing_linux_filter_blocks_before_any_child_launch(self):
        from unittest.mock import patch

        from checks import execute

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve() / "src"
            root.mkdir()
            with (
                patch("checks.sys.platform", "linux"),
                patch("linux_box.C.CDLL", side_effect=OSError("libseccomp missing")),
                patch("host.subprocess.Popen") as launch,
            ):
                result = execute(root, {"kind": "unittest", "tests": ["tests"]}, 1)
            self.assertEqual(result["status"], "blocked")
            self.assertIn("libseccomp", result["detail"])
            launch.assert_not_called()

    def test_reparse_points_are_treated_as_links_on_older_python_versions(self):
        import stat
        from types import SimpleNamespace
        from unittest.mock import Mock

        from host import linked

        path = Mock()
        path.lstat.return_value = SimpleNamespace(
            st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
        )
        self.assertTrue(linked(path))

    def test_lock_cannot_point_to_an_unrelated_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "state"
            store.mkdir()
            if sys.platform == "win32":
                # A junction can redirect the lock even for a standard Windows user.
                alias = Path(tmp) / "alias"
                subprocess.run(
                    ["cmd.exe", "/d", "/c", "mklink", "/J", alias, store],
                    check=True,
                    capture_output=True,
                )
                with self.assertRaises(Invalid), devloop.locked(alias):
                    self.fail("Acquired a lock through a junction.")
                self.assertFalse((store / ".lock").exists())
            other = Path(tmp) / "other"
            other.write_text("unchanged", encoding="utf-8")
            try:
                (store / ".lock").symlink_to(other)
            except OSError as exc:
                if sys.platform == "win32" and getattr(exc, "winerror", None) == 1314:
                    # The real junction check above already exercised redirection.
                    return
                raise
            with self.assertRaises(Invalid), devloop.locked(store):
                self.fail("Acquired a lock through a link.")
            self.assertEqual(other.read_text(encoding="utf-8"), "unchanged")

    def test_windows_staging_rejects_external_workspaces(self):
        from host import SandboxError, copy_tree

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            external = base / "external"
            external.mkdir()
            (external / "package.json").write_text("{}", encoding="utf-8")
            alias = base / "src/node_modules/other"
            alias.parent.mkdir(parents=True)
            if sys.platform == "win32":
                subprocess.run(
                    ["cmd.exe", "/d", "/c", "mklink", "/J", alias, external],
                    check=True,
                    capture_output=True,
                )
            else:
                alias.symlink_to(external, target_is_directory=True)
            with self.assertRaises(SandboxError):
                copy_tree(base / "src", base / "copy", workspaces=True)
            self.assertFalse((base / "copy/node_modules/other/package.json").exists())
            self.assertTrue(alias.samefile(external))

    def test_non_ascii_output_with_legacy_parent_encoding(self):
        import os

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "開発 café"
            root.mkdir()
            plan = Path(tmp) / "plan.json"
            (root / "calc.py").write_text("value=12", encoding="utf-8")
            (root / "tests").mkdir()
            (root / "tests/test_calc.py").write_text("import calc", encoding="utf-8")
            plan.write_text(
                json.dumps(
                    {
                        "id": "sample",
                        "goal": "売上😄",
                        "nodes": [
                            dict(
                                id="total",
                                label="集計",
                                kind="unittest",
                                inputs=["calc.py"],
                                tests=["tests"],
                                hint="数量を確認",
                            )
                        ],
                    }
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(SCRIPTS / "devloop.py"),
                    "plan",
                    "--root",
                    str(root),
                    "--plan",
                    str(plan),
                    "--store",
                    str(Path(tmp) / "store"),
                    "--json",
                ],
                capture_output=True,
                timeout=10,
                env={**os.environ, "PYTHONIOENCODING": "cp1252"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout.decode("utf-8"))["goal"], "売上😄")
            self.assertFalse((Path(tmp) / "store").exists())


if __name__ == "__main__":
    unittest.main()
