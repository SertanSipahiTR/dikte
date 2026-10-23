"""The Linux installer promises a working recording and safe launchers."""

import pathlib
import os
import shutil
import subprocess
import tempfile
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

    def test_display_without_wayland_uses_x11_like_paste_runtime(self):
        self.assertIn('-n "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}"', self.script)
        self.assertIn('if (( ! USE_X11 ))', self.script)

    @unittest.skipIf(os.name == "nt" or not shutil.which("bash"),
                     "requires a POSIX shell")
    def test_foreign_launchers_survive_install_and_uninstall(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            checkout = root / "checkout"
            checkout.mkdir()
            for name in ("install.sh", "uninstall.sh"):
                shutil.copy2(ROOT / name, checkout / name)
            (checkout / "dikte.py").write_text("#!/usr/bin/env python3\n")
            home = root / "home"
            bin_dir = home / ".local/bin"
            app_dir = home / ".local/share/applications"
            bin_dir.mkdir(parents=True)
            app_dir.mkdir(parents=True)
            foreign = root / "other.py"
            foreign.write_text("foreign")
            (bin_dir / "dikte").symlink_to(foreign)
            foreign_menu = app_dir / "dikte.desktop"
            foreign_menu.write_text("[Desktop Entry]\nExec=/other/dikte\n")
            tools = root / "tools"
            tools.mkdir()
            for name in ("python3", "pgrep"):
                command = tools / name
                command.write_text("#!/bin/sh\nexit 1\n")
                command.chmod(0o755)
            env = dict(os.environ, HOME=str(home),
                       PATH=f"{tools}{os.pathsep}{os.environ['PATH']}",
                       XDG_SESSION_TYPE="x11")
            first = subprocess.run(["bash", str(checkout / "install.sh")], env=env,
                                   check=True, capture_output=True, text=True)
            self.assertEqual((bin_dir / "dikte").resolve(), foreign)
            self.assertEqual((bin_dir / "dikte-sertansipahitr").resolve(),
                             checkout / "dikte.py")
            self.assertIn("Start it with:  dikte-sertansipahitr", first.stdout)
            self.assertEqual(foreign_menu.read_text(),
                             "[Desktop Entry]\nExec=/other/dikte\n")
            (bin_dir / "dikte").unlink()
            foreign_menu.unlink()
            subprocess.run(["bash", str(checkout / "install.sh")], env=env,
                           check=True, capture_output=True, text=True)
            self.assertEqual((bin_dir / "dikte").resolve(), checkout / "dikte.py")
            fork_menu = app_dir / "io.github.sertansipahitr.dikte.desktop"
            self.assertIn("X-Dikte-Source=", fork_menu.read_text())
            (bin_dir / "dikte").unlink()
            (bin_dir / "dikte").symlink_to(foreign)
            subprocess.run(["bash", str(checkout / "uninstall.sh")], env=env,
                           check=True, capture_output=True, text=True)
            self.assertEqual((bin_dir / "dikte").resolve(), foreign)
            self.assertFalse((bin_dir / "dikte-sertansipahitr").exists())
            self.assertFalse(fork_menu.exists())
            self.assertFalse(foreign_menu.exists())

    def test_uninstall_does_not_quit_an_unidentified_instance(self):
        uninstall = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
        self.assertNotIn("pgrep -u", uninstall)
        self.assertNotIn('"$DIR/dikte.py" quit', uninstall)
        self.assertIn("toggle cancel ask meeting pause", uninstall)


class LinuxUpdater(unittest.TestCase):
    def setUp(self):
        self.script = (ROOT / "update.sh").read_text(encoding="utf-8")

    def test_a_fork_can_choose_its_release_remote_and_branch(self):
        self.assertIn("DIKTE_UPDATE_REMOTE", self.script)
        self.assertIn("DIKTE_UPDATE_BRANCH", self.script)
        self.assertIn("FETCH_HEAD", self.script)

    def test_update_does_not_restart_an_unidentified_instance(self):
        self.assertNotIn("pgrep -u", self.script)
        self.assertNotIn('"$DIR/dikte.py" restart', self.script)


if __name__ == "__main__":
    unittest.main()
