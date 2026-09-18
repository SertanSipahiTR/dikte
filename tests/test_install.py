"""The Linux installer promises a working recording and safe launchers."""

import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parent.parent


class LinuxInstaller(unittest.TestCase):
    def setUp(self):
        self.script = (ROOT / "install.sh").read_text(encoding="utf-8")

    def test_meeting_monitor_dependency_is_checked(self):
        self.assertIn("pactl", self.script)
        self.assertRegex(self.script, r"audio_cmds=\([^\n]*pactl")

    def test_desktop_exec_arguments_are_quoted_for_paths_with_spaces(self):
        self.assertEqual(self.script.count('Exec="$PY" "$DIR/dikte.py"'), 2)


class LinuxUpdater(unittest.TestCase):
    def setUp(self):
        self.script = (ROOT / "update.sh").read_text(encoding="utf-8")

    def test_a_fork_can_choose_its_release_remote_and_branch(self):
        self.assertIn("DIKTE_UPDATE_REMOTE", self.script)
        self.assertIn("DIKTE_UPDATE_BRANCH", self.script)
        self.assertIn("FETCH_HEAD", self.script)


if __name__ == "__main__":
    unittest.main()
