"""Where the settings, the data and the cache live, on each system, and how
what an earlier Dikte left in the old places on Windows gets to the new ones.
"""

import contextlib
import io
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import config as cfg
import dikte
import ggml
import hub
import paths


class Directories(unittest.TestCase):
    """Settings and data apart on Windows, on purpose: settings roam with the
    account, and the models are exactly what a roaming profile must not carry.
    Everywhere else the XDG variables decide, as they always did."""

    def test_windows_keeps_settings_roaming_and_data_local(self):
        with mock.patch.dict(os.environ, {"APPDATA": r"C:\Roaming",
                                          "LOCALAPPDATA": r"C:\Local"}):
            settings, data = paths.directories("win32")
        self.assertEqual(settings, pathlib.Path(r"C:\Roaming") / "Dikte")
        self.assertEqual(data, pathlib.Path(r"C:\Local") / "Dikte")

    def test_windows_keeps_the_cache_beside_the_data(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Local"}):
            self.assertEqual(paths.cache_dir("win32"),
                             pathlib.Path(r"C:\Local") / "Dikte" / "cache")

    def test_elsewhere_the_xdg_variables_decide(self):
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/x/config",
                                          "XDG_DATA_HOME": "/x/data",
                                          "XDG_CACHE_HOME": "/x/cache"}):
            settings, data = paths.directories("linux")
            cache = paths.cache_dir("linux")
        self.assertEqual(settings, pathlib.Path("/x/config") / "dikte")
        self.assertEqual(data, pathlib.Path("/x/data") / "dikte")
        self.assertEqual(cache, pathlib.Path("/x/cache") / "dikte")

    def test_elsewhere_without_the_variables_the_dot_directories_are_the_defaults(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        with mock.patch.dict(os.environ, env, clear=True):
            settings, data = paths.directories("linux")
        self.assertEqual(settings, pathlib.Path("~/.config").expanduser() / "dikte")
        self.assertEqual(data, pathlib.Path("~/.local/share").expanduser() / "dikte")

    def test_the_three_modules_read_the_one_answer(self):
        """config.py, ggml.py and hub.py each worked the directories out for
        themselves, from the XDG variables, on every system: on Windows that
        put the settings in ~\\.config and the models in ~\\.local\\share,
        two dot-directories at the top of the profile that nothing on
        Windows looks in."""
        self.assertEqual(cfg.CONFIG_DIR, paths.CONFIG_DIR)
        self.assertEqual(cfg.DATA_DIR, paths.DATA_DIR)
        self.assertEqual(ggml.DATA_DIR, paths.DATA_DIR)
        self.assertEqual(hub.CACHE_DIR, paths.CACHE_DIR)
        self.assertEqual((paths.CONFIG_DIR, paths.DATA_DIR), paths.directories())
        self.assertEqual(paths.CACHE_DIR, paths.cache_dir())


class Migrating(unittest.TestCase):
    """The first start of this version on a Windows machine that ran an
    earlier one moves the three directories to where they are read now."""

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="dikte-paths-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = self.root / "home"
        self.env = mock.patch.dict(os.environ, {
            "APPDATA": str(self.root / "roaming"),
            "LOCALAPPDATA": str(self.root / "local"),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        # The test package points the XDG variables at a sandbox; an earlier
        # Dikte on this pretend machine kept its files under the home.
        for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
            os.environ.pop(var, None)

    def old(self, *parts):
        path = self.home.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
        return path

    def test_what_an_earlier_dikte_left_is_moved_once(self):
        self.old(".config", "dikte", "config.json")
        self.old(".local", "share", "dikte", "models", "ggml-base.bin")
        self.old(".cache", "dikte", "releases.json")
        moved = paths.migrate("win32", home=self.home)
        self.assertEqual(len(moved), 3)
        self.assertTrue((self.root / "roaming" / "Dikte" / "config.json").exists())
        self.assertTrue((self.root / "local" / "Dikte" / "models" / "ggml-base.bin").exists())
        self.assertTrue((self.root / "local" / "Dikte" / "cache" / "releases.json").exists())
        self.assertFalse((self.home / ".config" / "dikte").exists())
        self.assertFalse((self.home / ".local" / "share" / "dikte").exists())
        self.assertEqual(paths.migrate("win32", home=self.home), [])

    def test_nothing_left_to_move_is_whole(self):
        """The second start after a move that finished, and a machine that
        never had the old places: one answer, and not an error."""
        gone = self.home / ".config" / "dikte"
        self.assertTrue(paths._move_into(gone, self.root / "roaming" / "Dikte"))

    def test_a_copy_cut_short_is_not_adopted_by_the_next_start(self):
        """A cross-volume copy that fills the disk leaves half a file under
        the name this program reads; the next start found it there and kept
        the good original instead of moving it. The copy lands beside its
        place and is handed over with one rename, or not at all."""
        old = self.home / ".config" / "dikte"
        new = self.root / "roaming" / "Dikte"
        old.mkdir(parents=True)
        new.mkdir(parents=True)
        source = old / "config.json"
        source.write_text("complete", encoding="utf-8")

        def cut_short(src, dst):
            pathlib.Path(dst).write_text("half", encoding="utf-8")
            raise OSError(28, "synthetic disk full")

        with mock.patch.object(paths.shutil, "copy2", side_effect=cut_short):
            whole = paths._move_into(old, new)
        self.assertFalse(whole)
        self.assertFalse((new / "config.json").exists())
        self.assertEqual(source.read_text(encoding="utf-8"), "complete")
        # And the next start, with the disk back, moves the whole thing.
        self.assertTrue(paths._move_into(old, new))
        self.assertEqual((new / "config.json").read_text(encoding="utf-8"),
                         "complete")
        self.assertFalse(source.exists())

    def test_a_partial_copy_left_behind_is_swept_before_anything_moves(self):
        old = self.home / ".config" / "dikte"
        new = self.root / "roaming" / "Dikte"
        old.mkdir(parents=True)
        new.mkdir(parents=True)
        (old / "config.json").write_text("complete", encoding="utf-8")
        (new / "config.json.moving").write_text("half", encoding="utf-8")
        self.assertTrue(paths._move_into(old, new))
        self.assertFalse((new / "config.json.moving").exists())
        self.assertEqual((new / "config.json").read_text(encoding="utf-8"),
                         "complete")

    def test_a_file_already_there_is_left_alone_and_said_and_the_rest_moves(self):
        """Whichever Dikte wrote the new one is the one whose file is read
        now; the old one stays where it can be looked at."""
        self.old(".config", "dikte", "config.json")
        self.old(".config", "dikte", "config.json.bak")
        taken = self.root / "roaming" / "Dikte" / "config.json"
        taken.parent.mkdir(parents=True)
        taken.write_text("newer", encoding="utf-8")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            moved = paths.migrate("win32", home=self.home)
        self.assertEqual(moved, [])
        self.assertEqual(taken.read_text(encoding="utf-8"), "newer")
        self.assertTrue((self.home / ".config" / "dikte" / "config.json").exists())
        self.assertTrue((self.root / "roaming" / "Dikte" / "config.json.bak").exists())
        self.assertIn("config.json", stderr.getvalue())

    def test_a_new_directory_holding_only_the_cache_takes_the_rest(self):
        """The cache sits inside the data directory, and one written before
        the move was asked for kept the models from ever moving: the data
        directory was there, so it was taken for the new Dikte's own."""
        self.old(".local", "share", "dikte", "models", "ggml-base.bin")
        self.old(".local", "share", "dikte", "history.jsonl")
        early = self.root / "local" / "Dikte" / "cache" / "releases.json"
        early.parent.mkdir(parents=True)
        early.write_text("x", encoding="utf-8")
        moved = paths.migrate("win32", home=self.home)
        self.assertIn((self.home / ".local" / "share" / "dikte",
                       self.root / "local" / "Dikte"), moved)
        self.assertTrue((self.root / "local" / "Dikte" / "models" / "ggml-base.bin").exists())
        self.assertTrue((self.root / "local" / "Dikte" / "history.jsonl").exists())
        self.assertFalse((self.home / ".local" / "share" / "dikte").exists())

    def test_nothing_to_move_is_nothing_moved(self):
        self.assertEqual(paths.migrate("win32", home=self.home), [])

    def test_elsewhere_nothing_moved_since_nothing_changed(self):
        self.old(".config", "dikte", "config.json")
        self.assertEqual(paths.migrate("linux", home=self.home), [])
        self.assertTrue((self.home / ".config" / "dikte" / "config.json").exists())

    def test_the_application_moves_them_before_anything_is_read(self):
        with mock.patch.object(paths, "migrate", return_value=[]) as migrate, \
                mock.patch.object(dikte.cli, "run", return_value=0) as run, \
                mock.patch.object(sys, "argv", ["dikte", "status"]):
            self.assertEqual(dikte.main(), 0)
        migrate.assert_called_once_with()
        run.assert_called_once_with(["status"])


class TheOldPlaces(unittest.TestCase):
    def test_they_follow_xdg_when_it_was_set(self):
        """The code being replaced read XDG_CONFIG_HOME and the other two;
        a user who had them set kept their files there, and a move that
        looked only under the home directory found nothing to move."""
        home = pathlib.Path("C:/Users/somebody")
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "D:/conf",
                                          "XDG_DATA_HOME": "D:/data",
                                          "XDG_CACHE_HOME": "D:/cache"}):
            old = paths.former("win32", home)
        self.assertEqual([str(p) for p in old],
                         [str(pathlib.Path("D:/conf") / "dikte"),
                          str(pathlib.Path("D:/data") / "dikte"),
                          str(pathlib.Path("D:/cache") / "dikte")])

    def test_the_home_directory_stands_in_when_nothing_is_set(self):
        home = pathlib.Path("C:/Users/somebody")
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "", "XDG_DATA_HOME": "",
                                          "XDG_CACHE_HOME": ""}):
            old = paths.former("win32", home)
        self.assertEqual(old[0], home / ".config" / "dikte")


if __name__ == "__main__":
    unittest.main()
