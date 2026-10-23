"""Installed and unpacked releases share one EXE-only Start Menu entry."""

import pathlib
import tempfile
import unittest
from unittest import mock

import build_windows


class PackagedShortcuts(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = pathlib.Path(self.directory.name)
        self.local = self.root / "Local"
        self.installed = self.local / "Programs" / "Dikte-sertansipahitr" / "Dikte.exe"
        self.built = self.root / "dist" / "Dikte" / "Dikte.exe"
        self.enterContext(mock.patch.dict(build_windows.os.environ,
                                          {"LOCALAPPDATA": str(self.local)}))
        self.enterContext(mock.patch.object(build_windows, "EXE", self.built))

    def create_file(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def test_installed_release_keeps_the_shortcut_after_a_new_build(self):
        self.create_file(self.installed)
        self.create_file(self.built)
        self.assertEqual(build_windows.shortcut_executable(), self.installed)

    def test_unpacked_executable_can_be_used_before_installation(self):
        self.create_file(self.built)
        self.assertEqual(build_windows.shortcut_executable(), self.built)

    def test_missing_packages_do_not_fall_back_to_python(self):
        with self.assertRaisesRegex(SystemExit, "Build or install Dikte first"):
            build_windows.shortcut_executable()

    def test_broken_package_cannot_replace_a_working_shortcut(self):
        self.create_file(self.installed)
        with mock.patch.object(build_windows, "check_executables"), \
                mock.patch.object(build_windows, "check_runtime",
                                  side_effect=SystemExit("missing Qt runtime")), \
                mock.patch.object(build_windows, "make_shortcut") as write:
            with self.assertRaisesRegex(SystemExit, "missing Qt runtime"):
                build_windows.make_executable_shortcut()
        write.assert_not_called()

    def test_verified_shortcut_has_no_source_or_autostart_arguments(self):
        self.create_file(self.installed)
        with mock.patch.object(build_windows, "check_executables") as headers, \
                mock.patch.object(build_windows, "check_runtime") as runtime, \
                mock.patch.object(build_windows, "make_shortcut") as write:
            build_windows.make_executable_shortcut()
        headers.assert_called_once_with(self.installed.parent)
        runtime.assert_called_once_with(self.installed.parent)
        write.assert_called_once_with(self.installed)


if __name__ == "__main__":
    unittest.main()
