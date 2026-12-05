"""Tests for the real machine tools. These touch the filesystem and run
subprocesses in a temp directory - no mocks."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_bot.errors import ToolError
from local_bot.registry import registry
from local_bot.tools.system import (find_files, list_dir, move_file, python_exec,
                                    read_file, shell, write_file)


class TestSystemTools(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    # --- registration ---
    def test_tools_are_registered_with_schemas(self):
        for name in ("shell", "read_file", "write_file", "list_dir", "find_files",
                     "move_file", "python_exec"):
            tool = registry.get(name)
            self.assertEqual(tool.parameters["type"], "object")
            self.assertTrue(tool.description, "%s has no description" % name)

    # --- write / read ---
    def test_write_then_read_roundtrip(self):
        target = self.tmp / "sub" / "note.txt"
        out = write_file(str(target), "hello world")
        self.assertEqual(out["action"], "created")
        self.assertEqual(read_file(str(target))["content"], "hello world")

    def test_write_append_mode(self):
        target = self.tmp / "log.txt"
        write_file(str(target), "a\n")
        out = write_file(str(target), "b\n", mode="append")
        self.assertEqual(out["action"], "appended")
        self.assertEqual(read_file(str(target))["content"], "a\nb\n")

    def test_read_missing_file_raises(self):
        with self.assertRaises(ToolError):
            read_file(str(self.tmp / "nope.txt"))

    def test_read_directory_is_redirected(self):
        with self.assertRaises(ToolError) as ctx:
            read_file(str(self.tmp))
        self.assertIn("list_dir", str(ctx.exception))

    def test_binary_file_is_flagged_not_decoded(self):
        target = self.tmp / "blob.bin"
        target.write_bytes(b"\x00\x01\x02binary")
        self.assertTrue(read_file(str(target))["binary"])

    def test_protected_path_is_refused_by_the_tool_itself(self):
        with self.assertRaises(ToolError):
            read_file("~/.ssh/id_rsa")

    def test_empty_path_raises(self):
        with self.assertRaises(ToolError):
            read_file("   ")

    # --- listing / finding ---
    def test_list_dir_reports_types_and_sizes(self):
        (self.tmp / "a.txt").write_text("xx")
        (self.tmp / "folder").mkdir()
        out = list_dir(str(self.tmp))
        by_name = {e["name"]: e for e in out["entries"]}
        self.assertEqual(by_name["a.txt"]["type"], "file")
        self.assertEqual(by_name["a.txt"]["size"], 2)
        self.assertEqual(by_name["folder"]["type"], "dir")
        self.assertEqual(out["count"], 2)

    def test_list_dir_glob_filter(self):
        (self.tmp / "a.pdf").write_text("x")
        (self.tmp / "b.txt").write_text("x")
        out = list_dir(str(self.tmp), pattern="*.pdf")
        self.assertEqual([e["name"] for e in out["entries"]], ["a.pdf"])

    def test_find_files_by_pattern(self):
        (self.tmp / "deep").mkdir()
        (self.tmp / "deep" / "data.csv").write_text("a,b")
        (self.tmp / "other.txt").write_text("x")
        out = find_files(str(self.tmp), "*.csv")
        self.assertEqual(len(out["matches"]), 1)
        self.assertTrue(out["matches"][0].endswith("data.csv"))

    def test_find_files_by_content(self):
        (self.tmp / "one.txt").write_text("needle here")
        (self.tmp / "two.txt").write_text("nothing")
        out = find_files(str(self.tmp), "*.txt", contains="NEEDLE")
        self.assertEqual(len(out["matches"]), 1)

    def test_find_files_respects_limit(self):
        for i in range(10):
            (self.tmp / ("f%d.txt" % i)).write_text("x")
        out = find_files(str(self.tmp), "*.txt", limit=3)
        self.assertEqual(len(out["matches"]), 3)
        self.assertTrue(out["truncated"])

    def test_find_files_skips_noise_dirs(self):
        noise = self.tmp / "node_modules"
        noise.mkdir()
        (noise / "junk.txt").write_text("x")
        (self.tmp / "real.txt").write_text("x")
        out = find_files(str(self.tmp), "*.txt")
        self.assertEqual(len(out["matches"]), 1)

    # --- move ---
    def test_move_file_renames(self):
        src = self.tmp / "a.txt"
        src.write_text("x")
        move_file(str(src), str(self.tmp / "b.txt"))
        self.assertFalse(src.exists())
        self.assertTrue((self.tmp / "b.txt").exists())

    def test_move_into_directory(self):
        src = self.tmp / "a.txt"
        src.write_text("x")
        dest = self.tmp / "box"
        dest.mkdir()
        out = move_file(str(src), str(dest))
        self.assertTrue((dest / "a.txt").exists())
        self.assertTrue(out["to"].endswith("box/a.txt"))

    def test_move_never_overwrites(self):
        (self.tmp / "a.txt").write_text("x")
        (self.tmp / "b.txt").write_text("y")
        with self.assertRaises(ToolError) as ctx:
            move_file(str(self.tmp / "a.txt"), str(self.tmp / "b.txt"))
        self.assertIn("already exists", str(ctx.exception))
        self.assertEqual((self.tmp / "b.txt").read_text(), "y")

    # --- shell ---
    def test_shell_captures_stdout(self):
        out = shell("echo hello", cwd=str(self.tmp))
        self.assertEqual(out["exit_code"], 0)
        self.assertEqual(out["stdout"].strip(), "hello")

    def test_shell_returns_nonzero_instead_of_raising(self):
        out = shell("exit 3", cwd=str(self.tmp))
        self.assertEqual(out["exit_code"], 3)

    def test_shell_captures_stderr(self):
        out = shell("echo oops >&2", cwd=str(self.tmp))
        self.assertIn("oops", out["stderr"])

    def test_shell_timeout_raises(self):
        with self.assertRaises(ToolError) as ctx:
            shell("sleep 5", cwd=str(self.tmp), timeout=1)
        self.assertIn("exceeded", str(ctx.exception))

    def test_shell_bad_cwd_raises(self):
        with self.assertRaises(ToolError):
            shell("ls", cwd=str(self.tmp / "missing"))

    def test_shell_runs_in_requested_cwd(self):
        (self.tmp / "marker.txt").write_text("x")
        out = shell("ls", cwd=str(self.tmp))
        self.assertIn("marker.txt", out["stdout"])

    # --- python ---
    def test_python_exec_runs_code(self):
        out = python_exec("print(6*7)")
        self.assertEqual(out["exit_code"], 0)
        self.assertEqual(out["stdout"].strip(), "42")

    def test_python_exec_reports_traceback(self):
        out = python_exec("raise ValueError('nope')")
        self.assertNotEqual(out["exit_code"], 0)
        self.assertIn("ValueError", out["stderr"])

    def test_python_exec_timeout(self):
        with self.assertRaises(ToolError):
            python_exec("import time; time.sleep(5)", timeout=1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
