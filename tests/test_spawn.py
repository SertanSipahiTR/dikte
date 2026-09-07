"""Every child process this application starts, and how it is started.

A console-subsystem program launched from a windowed parent gets a console of
its own, and Windows puts that console in the foreground. Dictation ends by
sending Ctrl+V to whatever is focused, so a console appearing and closing
around a recording is enough to paste into the wrong window.

Nothing about this is visible while developing: run from a terminal, children
inherit the console that is already there. It appears the first time the
application is frozen and run windowed, which is why it is worth a test that
covers the rule rather than the call sites known today.
"""

import ast
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.support import DikteTest

import dikte
import spawn

SOURCE_DIR = pathlib.Path(__file__).resolve().parent.parent
LAUNCHERS = {"Popen", "run", "call", "check_call", "check_output"}


def _launches_a_process(node):
    """Whether an ast.Call is subprocess.<something that starts a program>."""
    func = node.func
    return (isinstance(func, ast.Attribute)
            and func.attr in LAUNCHERS
            and isinstance(func.value, ast.Name)
            and func.value.id == "subprocess")


def _launch_sites():
    for path in sorted(SOURCE_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _launches_a_process(node):
                yield path.name, node


class NoConsoleWindows(DikteTest):

    def test_there_is_something_to_pass(self):
        self.assertEqual(spawn.NO_WINDOW,
                         getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def test_the_flag_is_nothing_where_there_are_no_consoles(self):
        """Passing it on Linux has to be free, or every call site would need
        to know which platform it is on."""
        if not hasattr(subprocess, "CREATE_NO_WINDOW"):
            self.assertEqual(spawn.NO_WINDOW, 0)

    def test_the_scan_finds_the_calls_it_is_meant_to_police(self):
        """A test that silently matched nothing would pass forever."""
        found = list(_launch_sites())
        self.assertGreater(len(found), 10)
        self.assertIn("audio.py", {name for name, _ in found})

    def test_every_launch_asks_for_no_console(self):
        for module, node in _launch_sites():
            with self.subTest(module=module, line=node.lineno):
                passed = {keyword.arg for keyword in node.keywords}
                self.assertIn("creationflags", passed)


class BundledTools(DikteTest):
    """A build carries an ffmpeg in bin\ beside its executables, since
    Windows ships nothing like it. Everything that reaches for one goes
    through shutil.which, so putting that directory in front of PATH is
    the whole of the arrangement; a checkout has no such directory and
    uses whatever the PATH already has."""

    def setUp(self):
        super().setUp()
        self.build = pathlib.Path(tempfile.mkdtemp(prefix="dikte-build-"))
        self.addCleanup(shutil.rmtree, self.build, True)
        self.enterContext(mock.patch.dict(os.environ, {"PATH": "elsewhere"}))
        self.enterContext(mock.patch.object(
            sys, "executable", str(self.build / "Dikte.exe")))

    def frozen(self):
        return mock.patch.object(sys, "frozen", True, create=True)

    def test_a_build_with_a_bin_puts_it_in_front_of_the_path(self):
        (self.build / "bin").mkdir()
        with self.frozen():
            self.assertTrue(spawn.add_bundled_tools())
        self.assertEqual(os.environ["PATH"].split(os.pathsep),
                         [str(self.build / "bin"), "elsewhere"])

    def test_a_build_without_one_leaves_the_path_alone(self):
        with self.frozen():
            self.assertFalse(spawn.add_bundled_tools())
        self.assertEqual(os.environ["PATH"], "elsewhere")

    def test_a_checkout_leaves_the_path_alone(self):
        (self.build / "bin").mkdir()
        self.assertFalse(spawn.add_bundled_tools())
        self.assertEqual(os.environ["PATH"], "elsewhere")

    def test_the_application_adds_them_before_anything_looks_for_ffmpeg(self):
        with mock.patch.object(spawn, "add_bundled_tools") as add,                 mock.patch.object(dikte.cli, "run", return_value=0),                 mock.patch.object(dikte.paths, "migrate", return_value=[]),                 mock.patch.object(sys, "argv", ["dikte", "status"]):
            dikte.main()
        add.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
