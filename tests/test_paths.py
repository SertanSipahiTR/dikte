"""Where the settings, the data and the cache live, on each system, and how
what an earlier Dikte left in the old places on Windows gets to the new ones.
"""

import contextlib
import io
import threading
import os
import pathlib
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

import config as cfg
import dikte
import ggml
import hub
import paths
from tests.support import DikteTest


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


class TheTestSandbox(unittest.TestCase):
    """Every directory the application resolves at import is the test
    package's throwaway one. On Windows those come from APPDATA and
    LOCALAPPDATA rather than the XDG variables, and a test that skipped
    its own sandbox wrote the recovery ledger of the machine it ran on."""

    def test_the_directories_read_at_import_are_the_sandboxes(self):
        import tests
        for path in (paths.CONFIG_DIR, paths.DATA_DIR, paths.CACHE_DIR,
                     cfg.RECOVERIES_FILE, cfg.HISTORY_FILE):
            with self.subTest(path=str(path)):
                self.assertTrue(str(path).startswith(tests._SANDBOX), path)

    def test_the_old_places_a_migration_reads_are_the_sandboxes(self):
        """A migration run by a test without a pretend home reads the old
        places from the XDG variables: the cache one unset, it would have
        moved the machine's own ~/.cache/dikte into the sandbox."""
        import tests
        for path in paths.former("win32"):
            with self.subTest(path=str(path)):
                self.assertTrue(str(path).startswith(tests._SANDBOX), path)

    def test_the_temp_directory_is_the_sandboxes(self):
        """The startup sweep runs over the temp directory, and two tests run
        the application's start: over the machine's own temp directory,
        with the sandbox's empty ledger, it deleted recordings a user had
        been told about."""
        import tests
        self.assertTrue(tempfile.gettempdir().startswith(tests._SANDBOX))


class SweepingTemp(DikteTest):
    """What a crash left in the temp directory: a recording that never
    reached its cleaning up, a meeting's working directory. Every temp file
    this program makes carries the one prefix, and only what has sat for a
    day goes, so a running hand's own files are never taken."""

    def setUp(self):
        # The sandbox first: the sweep reads the recovery ledger, and these
        # tests write it.
        super().setUp()
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="dikte-paths-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.day = 24 * 3600

    def stale(self, name, directory=False):
        path = self.root / name
        if directory:
            path.mkdir()
            (path / "part.wav").write_bytes(b"RIFF")
        else:
            path.write_bytes(b"RIFF")
        old = time.time() - 2 * self.day
        os.utime(path, (old, old))
        return path

    def test_dikte_s_own_stale_leftovers_go(self):
        wav = self.stale("dikte-abcd.wav")
        working = self.stale("dikte-meeting-abcd", directory=True)
        paths.sweep_temp(older_than=self.day, root=self.root)
        self.assertFalse(wav.exists())
        self.assertFalse(working.exists())

    def test_a_recording_kept_as_the_last_copy_is_never_taken(self):
        """A run that could move its recording nowhere renames it under the
        kept- name and tells the user where it lies: it is the only copy of
        what was said, and no age makes it the sweep's to take."""
        kept = self.stale("dikte-kept-abcd.wav")
        paths.sweep_temp(older_than=self.day, root=self.root)
        self.assertTrue(kept.exists())

    def test_a_path_the_user_was_told_about_is_spared(self):
        """The ledger, not the name, is what protects an advertised
        recording whose rename could not happen: the scratch name stands,
        and the sweep lets it stand."""
        spared = self.stale("dikte-advertised.wav")
        cfg.add_recovery(str(spared))
        paths.sweep_temp(older_than=self.day, root=self.root)
        self.assertTrue(spared.exists())

    def test_what_is_still_fresh_stays(self):
        """The sweep runs at startup; the youngest thing it can rightly meet
        is one boot old. A file from this boot is somebody's, not its own."""
        fresh = self.root / "dikte-new.wav"
        fresh.write_bytes(b"RIFF")
        paths.sweep_temp(older_than=self.day, root=self.root)
        self.assertTrue(fresh.exists())

    def test_a_ledger_that_cannot_be_read_spares_the_recordings(self):
        """Held by a scanner, or not a file at all: a ledger that cannot be
        read says nothing about which recordings a user was told about, and
        taking that for "none" deleted them. The recordings stay; the rest
        of the leftovers still go."""
        wav = self.stale("dikte-advertised.wav")
        working = self.stale("dikte-meeting-abcd", directory=True)
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        cfg.RECOVERIES_FILE.mkdir()
        paths.sweep_temp(older_than=self.day, root=self.root)
        self.assertTrue(wav.exists())
        self.assertFalse(working.exists())

    def test_a_ledger_that_could_not_be_parsed_spares_the_recordings(self):
        """Unparseable is not empty: the broken ledger is set aside, and
        while it is, the recordings it may have named are not guessed at -
        on this start or the next."""
        wav = self.stale("dikte-advertised.wav")
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        cfg.RECOVERIES_FILE.write_bytes(bytes(64))
        with contextlib.redirect_stderr(io.StringIO()):
            paths.sweep_temp(older_than=self.day, root=self.root)
            self.assertTrue(wav.exists())
            paths.sweep_temp(older_than=self.day, root=self.root)
        self.assertTrue(wav.exists())

    def test_another_program_s_files_are_not_touched(self):
        """The prefix is what makes a file Dikte's to take: without it, the
        temp directory is not Dikte's to clean."""
        other = self.stale("someone-elses.txt")
        paths.sweep_temp(older_than=self.day, root=self.root)
        self.assertTrue(other.exists())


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

    def test_a_second_mover_leaves_the_first_ones_copy_alone(self):
        """Two launches of the first start after an upgrade - a second click
        while the first is still copying gigabytes with no window to show
        for it: the second swept the first one's half-made copy as a
        leftover, and the first then adopted what was left of it and
        deleted the originals. One mover at a time; the other waits, and
        gives up rather than touching anything."""
        old, new = self.root / "old", self.root / "new"
        (old / "meetings").mkdir(parents=True)
        for number in (1, 2, 3):
            (old / "meetings" / f"0{number}.wav").write_bytes(b"x" * 64)
        inside, go_on, first, results = (threading.Event(), threading.Event(),
                                         {}, {})
        real = paths._copy_into

        def copy_then_hold(source, staged):
            real(source, staged)
            if threading.current_thread() is first.get("thread"):
                inside.set()
                go_on.wait(10)

        def launch_a():
            first["thread"] = threading.current_thread()
            results["a"] = paths._move_into(old, new)

        staged = new / "meetings.moving"
        with mock.patch.object(paths, "_copy_into", copy_then_hold), \
                mock.patch.object(paths, "MOVE_WAIT", 0.3, create=True), \
                contextlib.redirect_stderr(io.StringIO()):
            launch = threading.Thread(target=launch_a)
            launch.start()
            self.assertTrue(inside.wait(10))
            self.assertTrue(staged.is_dir())
            results["b"] = paths._move_into(old, new)
            still_there = staged.is_dir()
            go_on.set()
            launch.join(10)
        self.assertTrue(still_there, "the second launch swept the first one's copy")
        self.assertFalse(results["b"])
        self.assertTrue(results["a"])
        self.assertEqual(sorted(p.name for p in (new / "meetings").iterdir()),
                         ["01.wav", "02.wav", "03.wav"])

    def test_a_start_that_waits_for_another_mover_says_so(self):
        """A terminal command during the first start's migration waits for
        it; a wait with no word looked like a hang."""
        old, new = self.root / "old", self.root / "new"
        old.mkdir(parents=True)
        (old / "config.json").write_text("{}", encoding="utf-8")
        new.mkdir(parents=True)
        holder = open(new / ".moving.lock", "a+b")
        self.addCleanup(holder.close)
        self.assertTrue(paths._lock(holder))
        heard = io.StringIO()
        with mock.patch.object(paths, "MOVE_WAIT", 0.3), \
                contextlib.redirect_stderr(heard):
            self.assertFalse(paths._move_into(old, new))
        self.assertIn("waiting", heard.getvalue())
        paths._unlock(holder)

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
