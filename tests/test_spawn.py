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
import pathlib
import subprocess
import unittest

from tests.support import DikteTest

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


if __name__ == "__main__":
    unittest.main()
