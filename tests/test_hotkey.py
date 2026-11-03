"""Parsing a shortcut, and the entry the desktop is asked to register it as."""

import contextlib
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

import config as cfg
import hotkey
from tests.support import DikteTest, FakeCompleted, linux_only, windows_only

SHORTCUTS_RC = f"""[services][{hotkey.DESKTOP_ID}]
_launch=Ctrl+Space

[services][org.kde.spectacle.desktop]
RectangularRegionScreenShot=Meta+Shift+Print\tMeta+Shift+Print\t

[kwin]
Overview=Meta+W,Meta+W,Toggle Overview
Switch Window Down=Meta+Alt+Down,Meta+Alt+Down,Switch to Window Below
"""


class ParseShortcut(unittest.TestCase):
    def test_the_default(self):
        self.assertEqual(hotkey.parse_shortcut("Ctrl+Space"), ({"ctrl"}, 57))

    def test_case_and_spacing_do_not_matter(self):
        self.assertEqual(hotkey.parse_shortcut(" ctrl + SPACE "), ({"ctrl"}, 57))

    def test_several_modifiers(self):
        mods, key = hotkey.parse_shortcut("Ctrl+Alt+Shift+D")
        self.assertEqual(mods, {"ctrl", "alt", "shift"})
        self.assertEqual(key, 32)

    def test_the_synonyms_land_on_one_name(self):
        self.assertEqual(hotkey.parse_shortcut("Control+Space"),
                         hotkey.parse_shortcut("Ctrl+Space"))
        self.assertEqual(hotkey.parse_shortcut("Meta+Space"),
                         hotkey.parse_shortcut("Super+Space"))

    def test_a_key_on_its_own(self):
        self.assertEqual(hotkey.parse_shortcut("F9"), (set(), 67))

    def test_modifiers_with_no_key(self):
        self.assertEqual(hotkey.parse_shortcut("Ctrl+Alt"), (None, None))

    def test_a_key_nobody_mapped(self):
        self.assertEqual(hotkey.parse_shortcut("Ctrl+F13"), (None, None))

    def test_nothing(self):
        self.assertEqual(hotkey.parse_shortcut(""), (None, None))
        self.assertEqual(hotkey.parse_shortcut("+++"), (None, None))

    def test_something_that_is_not_even_a_string(self):
        self.assertEqual(hotkey.parse_shortcut(None), (None, None))


class Table(unittest.TestCase):
    """The one list of global shortcuts. The command line, the settings window
    and install.sh read it instead of keeping a copy each, so what it has to
    hold together is checked here rather than in three places."""

    def test_every_shortcut_remembers_itself_in_a_real_setting(self):
        for name, spec in hotkey.SHORTCUTS.items():
            with self.subTest(name=name):
                self.assertIn(spec.setting, cfg.DEFAULTS)

    def test_the_selection_key_is_off_until_one_is_picked(self):
        self.assertEqual(hotkey.SHORTCUTS["assist"].setting, "selection_assist_shortcut")
        self.assertEqual(hotkey.SHORTCUTS["assist"].fallback, "")
        self.assertEqual(hotkey.SHORTCUTS["assist"].verb, "assist")

    def test_a_hold_has_a_key_of_its_own_in_the_table(self):
        """Off until you pick one, like cancel: the tray menu holds it too."""
        self.assertEqual(hotkey.SHORTCUTS["pause"].setting, "pause_shortcut")
        self.assertEqual(hotkey.SHORTCUTS["pause"].fallback, "")

    def test_no_two_share_a_desktop_entry(self):
        ids = [spec.desktop_id for spec in hotkey.SHORTCUTS.values()]
        self.assertEqual(len(ids), len(set(ids)))

    def test_only_the_toggle_falls_back_to_a_key_of_its_own(self):
        """The rest are off until you pick one, and emptying the box is how you
        turn them off again."""
        self.assertTrue(hotkey.SHORTCUTS["toggle"].fallback)
        self.assertEqual([name for name, spec in hotkey.SHORTCUTS.items()
                          if spec.fallback], ["toggle"])

    @linux_only
    def test_the_default_is_the_one_that_is_shared_rather_than_taken(self):
        """The evdev listener does not swallow the combination, so a shortcut
        that an application also uses costs that application nothing."""
        self.assertEqual(hotkey.SHORTCUTS["toggle"].fallback, "Ctrl+Space")

    @windows_only
    def test_the_default_does_not_take_a_key_applications_want(self):
        """RegisterHotKey swallows it, so whatever is bound here the focused
        window never sees. Ctrl+Space selects a column in Excel and completes
        a word in most editors, all of it reached while typing and all of it
        gone for as long as Dikte is running.
        """
        self.assertNotEqual(hotkey.SHORTCUTS["toggle"].fallback, "Ctrl+Space")
        mods, key = hotkey.parse_shortcut_windows(
            hotkey.SHORTCUTS["toggle"].fallback)
        self.assertIsNotNone(key)


class ModsMatch(unittest.TestCase):
    """The combination has to be exact, or Ctrl+Space fires on Ctrl+Shift+Space."""

    def match(self, held, wanted):
        return hotkey.EvdevHotkey._mods_match(set(held), set(wanted))

    def test_the_wanted_modifier_is_down(self):
        self.assertTrue(self.match({29}, {"ctrl"}))

    def test_either_side_of_the_keyboard_counts(self):
        self.assertTrue(self.match({97}, {"ctrl"}))

    def test_nothing_held_and_nothing_wanted(self):
        self.assertTrue(self.match(set(), set()))

    def test_a_modifier_too_many(self):
        self.assertFalse(self.match({29, 42}, {"ctrl"}))

    def test_a_modifier_missing(self):
        self.assertFalse(self.match(set(), {"ctrl"}))

    def test_the_wrong_modifier(self):
        self.assertFalse(self.match({56}, {"ctrl"}))

    def test_the_super_key_counts_when_it_is_wanted(self):
        """parse_shortcut says "super" for Meta and Super alike, and the
        match skipped that very name to test "meta" instead: Super+Space
        never fired, and a bare Space did."""
        self.assertTrue(self.match({125}, {"super"}))

    def test_a_bare_key_does_not_fire_a_super_shortcut(self):
        self.assertFalse(self.match(set(), {"super"}))

    def test_what_parse_shortcut_says_is_what_the_match_reads(self):
        for spelling in ("Meta+Space", "Super+Space", "Ctrl+Space",
                         "Control+Space"):
            with self.subTest(spelling=spelling):
                mods, _ = hotkey.parse_shortcut(spelling)
                code = 125 if "super" in mods else 29
                self.assertTrue(self.match({code}, mods))
                self.assertFalse(self.match(set(), mods))


@linux_only
class Bindings(DikteTest):
    """start() before it reaches /dev/input, which a test may not read."""

    def test_a_binding_with_no_shortcut_is_skipped(self):
        listener = hotkey.EvdevHotkey()
        with mock.patch.object(listener, "_open_devices", return_value=[]):
            self.assertFalse(listener.start({"toggle": "", "ask": ""}))

    def test_an_unparsable_shortcut_is_reported_and_the_rest_go_on(self):
        listener = hotkey.EvdevHotkey()
        self.addCleanup(listener.stop)
        failures = []
        listener.failed.connect(failures.append)
        with mock.patch.object(listener, "_open_devices", return_value=[99]), \
                mock.patch.object(hotkey.threading, "Thread"):
            self.assertTrue(listener.start({"toggle": "Ctrl+F13",
                                            "ask": "Ctrl+Space"}))
        self.assertEqual(len(failures), 1)
        self.assertIn("Ctrl+F13", failures[0])
        self.assertEqual(list(listener._bindings), [57])

    def test_no_readable_devices_says_what_to_do_about_it(self):
        listener = hotkey.EvdevHotkey()
        failures = []
        listener.failed.connect(failures.append)
        with mock.patch.object(listener, "_open_devices", return_value=[]):
            self.assertFalse(listener.start({"toggle": "Ctrl+Space"}))
        self.assertIn("input", failures[0])

    def test_two_shortcuts_on_one_key_are_both_kept(self):
        listener = hotkey.EvdevHotkey()
        self.addCleanup(listener.stop)
        with mock.patch.object(listener, "_open_devices", return_value=[]), \
                mock.patch.object(hotkey.threading, "Thread") as thread:
            listener._open_devices.return_value = [99]
            self.assertTrue(listener.start({"toggle": "Ctrl+Space",
                                            "ask": "Ctrl+Alt+Space"}))
            thread.assert_called_once()
        self.assertEqual(len(listener._bindings[57]), 2)

    def test_starting_and_discarding_do_not_fire_on_each_other(self):
        """The two defaults are one modifier apart on the same key code, so the
        modifier set is the only thing keeping them apart."""
        listener = hotkey.EvdevHotkey()
        self.addCleanup(listener.stop)
        with mock.patch.object(listener, "_open_devices", return_value=[99]), \
                mock.patch.object(hotkey.threading, "Thread"):
            listener.start({"toggle": "Ctrl+Space", "cancel": "Ctrl+Alt+Space"})

        def fired(held):
            return [name for mods, name in listener._bindings[57]
                    if hotkey.EvdevHotkey._mods_match(held, mods)]

        self.assertEqual(fired({29}), ["toggle"])          # ctrl
        self.assertEqual(fired({29, 56}), ["cancel"])      # ctrl + alt
        self.assertEqual(fired({29, 42}), [])              # ctrl + shift


@linux_only
class Chooser(DikteTest):
    """Which desktop is asked to register the shortcut."""

    @contextlib.contextmanager
    def under(self, desktop, has_gsettings=True):
        """A session that says it is this desktop, with or without gsettings."""
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": desktop}), \
                mock.patch.object(hotkey.shutil, "which",
                                  return_value="/usr/bin/gsettings"
                                  if has_gsettings else None):
            yield

    def test_gnome_when_the_session_says_so_and_gsettings_is_there(self):
        with self.under("GNOME"):
            self.assertEqual(hotkey.desktop_name(), "GNOME")

    def test_kde_otherwise(self):
        with self.under("KDE"):
            self.assertEqual(hotkey.desktop_name(), "KDE")

    def test_a_gnome_session_with_no_gsettings_falls_back(self):
        """Nothing to write the binding with, so KDE's file is the only try."""
        with self.under("GNOME", has_gsettings=False):
            self.assertEqual(hotkey.desktop_name(), "KDE")

    def test_the_desktop_is_matched_loosely(self):
        for desktop in ("GNOME", "ubuntu:GNOME", "gnome"):
            with self.subTest(desktop=desktop), self.under(desktop):
                self.assertEqual(hotkey.desktop_name(), "GNOME")

    def test_installing_goes_to_whichever_it_is(self):
        with self.under("GNOME"), \
                mock.patch.object(hotkey, "install_gnome_shortcut",
                                  return_value=(True, "ok")) as gnome:
            hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        gnome.assert_called_once()

        with self.under("KDE"), \
                mock.patch.object(hotkey, "install_kde_shortcut",
                                  return_value=(True, "ok")) as kde:
            hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        kde.assert_called_once()

    def test_removing_and_reading_back_go_to_the_same_one(self):
        with self.under("GNOME"), \
                mock.patch.object(hotkey, "remove_gnome_shortcut") as remove, \
                mock.patch.object(hotkey, "gnome_shortcut_status",
                                  return_value="Ctrl+Space") as status:
            hotkey.remove_shortcut()
            self.assertEqual(hotkey.shortcut_status(), "Ctrl+Space")
        remove.assert_called_once()
        status.assert_called_once()


@linux_only
class GnomeAccelerator(DikteTest):
    """Qt spells a combination one way, GNOME another."""

    def test_the_default_shortcut(self):
        self.assertEqual(hotkey.gnome_accelerator("Ctrl+Space"), "<Primary>Space")

    def test_several_modifiers_keep_their_order(self):
        self.assertEqual(hotkey.gnome_accelerator("Ctrl+Alt+A"), "<Primary><Alt>a")

    def test_the_synonyms(self):
        self.assertEqual(hotkey.gnome_accelerator("Meta+A"),
                         hotkey.gnome_accelerator("Super+A"))
        self.assertEqual(hotkey.gnome_accelerator("Control+A"),
                         hotkey.gnome_accelerator("Ctrl+A"))

    def test_a_modifier_repeated_is_written_once(self):
        self.assertEqual(hotkey.gnome_accelerator("Ctrl+Control+A"), "<Primary>a")

    def test_modifiers_with_no_key_are_not_a_shortcut(self):
        self.assertEqual(hotkey.gnome_accelerator("Ctrl+Alt"), "")
        self.assertEqual(hotkey.gnome_accelerator(""), "")

    def test_what_goes_out_comes_back_the_way_dikte_writes_it(self):
        for shortcut in ("Ctrl+Space", "Ctrl+Alt+A", "Shift+F9", "Super+M"):
            with self.subTest(shortcut=shortcut):
                accelerator = hotkey.gnome_accelerator(shortcut)
                self.assertEqual(hotkey.display_accelerator(accelerator), shortcut)

    def test_the_control_spelling_gnome_also_uses(self):
        self.assertEqual(hotkey.display_accelerator("<Control>a"), "Ctrl+A")

    def test_an_empty_binding(self):
        self.assertEqual(hotkey.display_accelerator(""), "")


@linux_only
class GsettingsArray(DikteTest):
    def test_a_list_of_paths(self):
        self.assertEqual(
            hotkey._gsettings_array("['/org/gnome/one/', '/org/gnome/two/']"),
            ["/org/gnome/one/", "/org/gnome/two/"])

    def test_the_empty_form_gsettings_prints(self):
        self.assertEqual(hotkey._gsettings_array("@as []"), [])

    def test_nothing_at_all(self):
        self.assertEqual(hotkey._gsettings_array(""), [])

    def test_something_that_is_not_an_array(self):
        with self.assertRaises(ValueError):
            hotkey._gsettings_array("'just a string'")


@linux_only
class GnomeShortcut(DikteTest):
    """The gsettings calls, without a session bus to make them against."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ,
                                          {"XDG_CURRENT_DESKTOP": "GNOME"}))
        self.enterContext(mock.patch.object(hotkey.shutil, "which",
                                            return_value="/usr/bin/gsettings"))
        self.enterContext(mock.patch.object(hotkey, "_expected_command",
                                            return_value="dikte toggle"))

    def gsettings(self, listed="@as []", binding="'<Primary>Space'",
                  name="'Dikte (sertansipahitr): start/stop recording'",
                  command="'dikte toggle'"):
        def run(cmd, **kwargs):
            if cmd[1] == "get" and cmd[3] == "custom-keybindings":
                return FakeCompleted(stdout=listed)
            if cmd[1] == "get" and cmd[-1] == "name":
                return FakeCompleted(stdout=name)
            if cmd[1] == "get" and cmd[-1] == "command":
                return FakeCompleted(stdout=command)
            return FakeCompleted(stdout=binding)
        return mock.patch.object(subprocess, "run", side_effect=run)

    def written(self, run, key):
        """The value the last `gsettings set ... <key>` was given."""
        for call in reversed(run.mock_calls):
            cmd = call.args[0] if call.args else []
            if len(cmd) > 4 and cmd[1] == "set" and cmd[3] == key:
                return cmd[4]
        return None

    def test_installing_registers_the_path_the_name_and_the_binding(self):
        with self.gsettings() as run:
            ok, message = hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        self.assertTrue(ok)
        self.assertIn("Ctrl+Space", message)
        self.assertIn(hotkey._gnome_path(hotkey.DESKTOP_ID),
                      self.written(run, "custom-keybindings"))
        self.assertEqual(self.written(run, "command"), repr("dikte toggle"))
        self.assertEqual(self.written(run, "binding"), repr("<Primary>Space"))

    def test_installing_twice_does_not_list_the_path_twice(self):
        path = hotkey._gnome_path(hotkey.DESKTOP_ID)
        with self.gsettings(listed=repr([path])) as run:
            hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        self.assertIsNone(self.written(run, "custom-keybindings"))

    def test_each_verb_gets_its_own_path(self):
        self.assertNotEqual(hotkey._gnome_path(hotkey.DESKTOP_ID),
                            hotkey._gnome_path(hotkey.ASK_DESKTOP_ID))

    def test_a_shortcut_gnome_cannot_express(self):
        with self.gsettings():
            ok, message = hotkey.install_shortcut("Ctrl+Alt", "dikte toggle")
        self.assertFalse(ok)
        self.assertIn("Ctrl+Alt", message)

    def test_no_session_bus_to_talk_to(self):
        with mock.patch.object(subprocess, "run", side_effect=OSError("no bus")):
            ok, _ = hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        self.assertFalse(ok)

    def test_reading_back_a_shortcut_that_is_registered(self):
        path = hotkey._gnome_path(hotkey.DESKTOP_ID)
        with self.gsettings(listed=repr([path])):
            self.assertEqual(hotkey.shortcut_status(), "Ctrl+Space")

    def test_reading_back_one_that_is_not(self):
        with self.gsettings(listed="@as []"):
            self.assertIsNone(hotkey.shortcut_status())

    def test_removing_takes_the_path_off_the_list(self):
        path = hotkey._gnome_path(hotkey.DESKTOP_ID)
        with self.gsettings(listed=repr([path, "/org/gnome/other/"])) as run:
            hotkey.remove_shortcut()
        self.assertEqual(self.written(run, "custom-keybindings"),
                         repr(["/org/gnome/other/"]))

    def test_removing_one_that_was_never_installed(self):
        with self.gsettings(listed="@as []"):
            hotkey.remove_shortcut()   # must not raise

    def test_foreign_path_is_not_updated_or_removed(self):
        path = hotkey._gnome_path(hotkey.DESKTOP_ID)
        with self.gsettings(listed=repr([path]), name="'Other app'") as run:
            ok, _ = hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
            hotkey.remove_shortcut()
        self.assertFalse(ok)
        self.assertFalse(any(call.args and call.args[0][1] == "set"
                             for call in run.mock_calls))
        with self.gsettings(listed=repr([path]),
                            command="'/other/dikte toggle'") as run:
            ok, _ = hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
            hotkey.remove_shortcut()
        self.assertFalse(ok)
        self.assertFalse(any(call.args and call.args[0][1] == "set"
                             for call in run.mock_calls))

    def test_owned_legacy_path_is_retired_but_foreign_legacy_is_preserved(self):
        old = hotkey._gnome_path("dikte-toggle.desktop")
        new = hotkey._gnome_path(hotkey.DESKTOP_ID)
        with self.gsettings(listed=repr([old]), command="'dikte toggle'") as run:
            ok, _ = hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        self.assertTrue(ok)
        self.assertEqual(self.written(run, "custom-keybindings"), repr([new]))
        with self.gsettings(listed=repr([old]), command="'/other/dikte toggle'") as run:
            ok, _ = hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        self.assertTrue(ok)
        self.assertEqual(self.written(run, "custom-keybindings"),
                         repr([old, new]))

    def test_remove_cleans_only_owned_legacy_path(self):
        old = hotkey._gnome_path("dikte-toggle.desktop")
        with self.gsettings(listed=repr([old]), command="'dikte toggle'") as run:
            hotkey.remove_shortcut()
        self.assertEqual(self.written(run, "custom-keybindings"), repr([]))
        with self.gsettings(listed=repr([old]),
                            command="'/other/dikte toggle'") as run:
            hotkey.remove_shortcut()
        self.assertIsNone(self.written(run, "custom-keybindings"))


@linux_only
class KdeShortcut(DikteTest):
    def setUp(self):
        super().setUp()
        self.apps = self.path("applications")
        self.apps.mkdir(parents=True)
        self.rc = self.path("kglobalshortcutsrc")
        self.patch_attr(hotkey, "APPLICATIONS_DIR", self.apps)
        self.patch_attr(hotkey, "SHORTCUTS_FILE", self.rc)

    def test_installing_writes_a_desktop_file_kwin_will_launch(self):
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
            ok, message = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assertTrue(ok)
        text = (self.apps / hotkey.DESKTOP_ID).read_text(encoding="utf-8")
        self.assertIn("Exec=dikte toggle", text)
        self.assertIn("X-KDE-GlobalAccel-CommandShortcut=true", text)
        self.assertIn("log out", message)

    def test_the_shortcut_is_registered_under_the_desktop_id(self):
        with mock.patch.object(subprocess, "run",
                               return_value=FakeCompleted()) as run:
            hotkey.install_kde_shortcut("Meta+D", "dikte ask",
                                        desktop_id=hotkey.ASK_DESKTOP_ID)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[0], "kwriteconfig6")
        self.assertIn(hotkey.ASK_DESKTOP_ID, cmd)
        self.assertEqual(cmd[-1], "Meta+D")

    def test_each_verb_gets_its_own_entry(self):
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
            hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
            hotkey.install_kde_shortcut("Meta+M", "dikte meeting",
                                        desktop_id=hotkey.MEETING_DESKTOP_ID)
        self.assertTrue((self.apps / hotkey.DESKTOP_ID).exists())
        self.assertTrue((self.apps / hotkey.MEETING_DESKTOP_ID).exists())

    def test_no_kwriteconfig_installed(self):
        with mock.patch.object(subprocess, "run", side_effect=OSError("nope")):
            ok, message = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assertFalse(ok)
        self.assertIn("kglobalshortcutsrc", message)

    def test_removing_takes_the_desktop_file_with_it(self):
        (self.apps / hotkey.DESKTOP_ID).write_text(
            f"[Desktop Entry]\nX-Dikte-Owner={hotkey.OWNER}\n"
            f"X-Dikte-Source={hotkey.SOURCE_ROOT}\n", encoding="utf-8")
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()) as run:
            hotkey.remove_kde_shortcut()
        self.assertFalse((self.apps / hotkey.DESKTOP_ID).exists())
        self.assertIn("--delete", run.call_args.args[0])

    def test_removing_one_that_was_never_installed(self):
        with mock.patch.object(subprocess, "run", side_effect=OSError("nope")):
            hotkey.remove_kde_shortcut()   # must not raise

    def test_the_registered_shortcut_is_read_back(self):
        (self.apps / hotkey.DESKTOP_ID).write_text(
            f"[Desktop Entry]\nX-Dikte-Owner={hotkey.OWNER}\n"
            f"X-Dikte-Source={hotkey.SOURCE_ROOT}\n", encoding="utf-8")
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        self.assertEqual(hotkey.kde_shortcut_status(), "Ctrl+Space")

    def test_foreign_file_is_not_overwritten_or_removed(self):
        foreign = self.apps / hotkey.DESKTOP_ID
        foreign.write_text("[Desktop Entry]\nExec=/other/program\n", encoding="utf-8")
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()) as run:
            ok, _ = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
            hotkey.remove_kde_shortcut()
        self.assertFalse(ok)
        self.assertEqual(foreign.read_text(encoding="utf-8"),
                         "[Desktop Entry]\nExec=/other/program\n")
        run.assert_not_called()
        foreign.write_text(
            f"[Desktop Entry]\nX-Dikte-Owner={hotkey.OWNER}\n"
            "X-Dikte-Source=/other/checkout\nExec=/other/program\n",
            encoding="utf-8")
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()) as run:
            ok, _ = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
            hotkey.remove_kde_shortcut()
        self.assertFalse(ok)
        self.assertTrue(foreign.exists())
        run.assert_not_called()

    def test_owned_legacy_file_is_retired_but_foreign_legacy_is_preserved(self):
        old = self.apps / "dikte-toggle.desktop"
        old.write_text("[Desktop Entry]\nExec=dikte toggle\n", encoding="utf-8")
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()) as run:
            ok, _ = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assertTrue(ok)
        self.assertFalse(old.exists())
        self.assertTrue(any("dikte-toggle.desktop" in call.args[0] and
                            "--delete" in call.args[0] for call in run.mock_calls))
        old.write_text("[Desktop Entry]\nExec=/other/dikte toggle\n",
                       encoding="utf-8")
        with mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
            ok, _ = hotkey.install_kde_shortcut("Ctrl+Space", "dikte toggle")
        self.assertTrue(ok)
        self.assertTrue(old.exists())

    def test_remove_cleans_only_owned_legacy_file(self):
        old = self.apps / "dikte-toggle.desktop"
        old.write_text("[Desktop Entry]\nExec=dikte toggle\n", encoding="utf-8")
        with mock.patch.object(hotkey, "_expected_command", return_value="dikte toggle"), \
                mock.patch.object(subprocess, "run", return_value=FakeCompleted()):
            hotkey.remove_shortcut()
        self.assertFalse(old.exists())
        old.write_text("[Desktop Entry]\nExec=/other/dikte toggle\n",
                       encoding="utf-8")
        with mock.patch.object(hotkey, "_expected_command", return_value="dikte toggle"), \
                mock.patch.object(subprocess, "run", return_value=FakeCompleted()) as run:
            hotkey.remove_shortcut()
        self.assertTrue(old.exists())
        run.assert_not_called()

    def test_no_desktop_file_means_nothing_is_installed(self):
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        self.assertIsNone(hotkey.kde_shortcut_status())

    def test_a_desktop_file_with_no_entry_beside_it(self):
        (self.apps / hotkey.DESKTOP_ID).write_text("[Desktop Entry]", encoding="utf-8")
        self.rc.write_text("[kwin]\nOverview=Meta+W\n", encoding="utf-8")
        self.assertIsNone(hotkey.kde_shortcut_status())

    def test_no_shortcuts_file_at_all(self):
        (self.apps / hotkey.DESKTOP_ID).write_text("[Desktop Entry]", encoding="utf-8")
        self.assertIsNone(hotkey.kde_shortcut_status())

    def test_a_combination_somebody_else_already_took(self):
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        hits = hotkey.conflicting_shortcuts("Meta+W")
        self.assertEqual(len(hits), 1)
        self.assertIn("kwin", hits[0])
        self.assertIn("Overview", hits[0])

    def test_our_own_entry_is_not_a_conflict(self):
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        self.assertEqual(hotkey.conflicting_shortcuts("Ctrl+Space"), [])

    def test_owned_legacy_entry_does_not_block_migration(self):
        old = self.apps / "dikte-toggle.desktop"
        old.write_text("[Desktop Entry]\nExec=dikte toggle\n", encoding="utf-8")
        self.rc.write_text("[services][dikte-toggle.desktop]\n_launch=Ctrl+Space\n",
                           encoding="utf-8")
        with mock.patch("ipc.command_for", return_value="dikte toggle"):
            self.assertEqual(hotkey.conflicting_shortcuts("Ctrl+Space"), [])
        old.write_text("[Desktop Entry]\nExec=/other/dikte toggle\n",
                       encoding="utf-8")
        with mock.patch("ipc.command_for", return_value="dikte toggle"):
            self.assertTrue(hotkey.conflicting_shortcuts("Ctrl+Space"))

    def test_a_free_combination(self):
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        self.assertEqual(hotkey.conflicting_shortcuts("Ctrl+Alt+J"), [])

    def test_a_tab_separated_entry_is_read_too(self):
        self.rc.write_text(SHORTCUTS_RC, encoding="utf-8")
        hits = hotkey.conflicting_shortcuts("Meta+Shift+Print")
        self.assertEqual(len(hits), 1)
        self.assertIn("spectacle", hits[0])

    def test_no_shortcuts_file_means_no_conflicts(self):
        self.assertEqual(hotkey.conflicting_shortcuts("Ctrl+Space"), [])




class WindowsShortcut(unittest.TestCase):
    """Parsing a combination into what RegisterHotKey takes.

    Pure, so it runs anywhere. The table is the part a port gets wrong
    quietly: a key the settings window offers and this cannot register is a
    shortcut somebody sets and then finds does nothing.
    """

    def test_a_modifier_and_a_key(self):
        mods, key = hotkey.parse_shortcut_windows("Ctrl+Space")
        self.assertEqual(mods & hotkey.MOD_CONTROL, hotkey.MOD_CONTROL)
        self.assertEqual(key, hotkey.WINDOWS_KEYS["space"])

    def test_several_modifiers(self):
        mods, _ = hotkey.parse_shortcut_windows("Ctrl+Alt+Shift+Meta+Space")
        for flag in (hotkey.MOD_CONTROL, hotkey.MOD_ALT,
                     hotkey.MOD_SHIFT, hotkey.MOD_WIN):
            self.assertEqual(mods & flag, flag)

    def test_the_key_does_not_repeat_while_it_is_held(self):
        """Held down, a shortcut without this starts and stops a recording as
        fast as the key repeats."""
        mods, _ = hotkey.parse_shortcut_windows("Ctrl+Space")
        self.assertEqual(mods & hotkey.MOD_NOREPEAT, hotkey.MOD_NOREPEAT)

    def test_case_and_spacing_do_not_matter(self):
        self.assertEqual(hotkey.parse_shortcut_windows(" ctrl + SPACE "),
                         hotkey.parse_shortcut_windows("Ctrl+Space"))

    def test_a_combination_nobody_can_spell(self):
        self.assertEqual(hotkey.parse_shortcut_windows("Ctrl+F13"), (None, None))
        self.assertEqual(hotkey.parse_shortcut_windows(""), (None, None))

    def test_a_modifier_on_its_own_is_not_a_shortcut(self):
        self.assertEqual(hotkey.parse_shortcut_windows("Ctrl"), (None, None))

    def test_every_key_the_other_table_allows_has_one_here(self):
        """parse_shortcut is what the settings window validates against, and
        both platforms are offered the same list."""
        for key in hotkey.KEYS:
            with self.subTest(key=key):
                self.assertIn(key, hotkey.WINDOWS_KEYS)


class WindowsListener(DikteTest):
    """The listener, with the three calls into user32 faked and its loop run
    where the test can see it.

    Registering for real would take Ctrl+Space away from the machine running
    the tests, and the loop has a thread in it whose signals would need an
    event loop to arrive. Driving the loop directly is what the evdev tests do
    with their own, and it keeps both deterministic.
    """

    def setUp(self):
        super().setUp()
        self.registered = {}
        self.unregistered = []
        self.pressed = []
        self.refuse = set()

        def register(ident, mods, key):
            if key in self.refuse:
                return False
            self.registered[ident] = (mods, key)
            return True

        def pump(timeout):
            # One turn of the loop per queued press, and then it is over.
            if self.pressed:
                return self.pressed.pop(0)
            self.listener._stop.set()
            return None

        self.patch_attr(hotkey, "_register_hotkey_windows", register)
        self.patch_attr(hotkey, "_unregister_hotkey_windows",
                        self.unregistered.append)
        self.patch_attr(hotkey, "_next_hotkey_windows", pump)
        self.listener = hotkey.WindowsHotkey()
        self.addCleanup(self.listener.stop)

    def bind(self, **bindings):
        """start() without the thread, then its loop here."""
        with mock.patch.object(hotkey.threading, "Thread"):
            started = self.listener.start(bindings)
        return started

    def run_loop(self):
        self.listener._stop.clear()
        self.listener._loop(self.listener._bindings)

    def test_a_binding_is_registered_and_fires_by_name(self):
        fired = []
        self.listener.triggered.connect(fired.append)
        self.assertTrue(self.bind(toggle="Ctrl+Space"))
        self.assertEqual(len(self.listener._bindings), 1)
        self.pressed.append(self.listener._bindings[0][0])
        self.run_loop()
        self.assertEqual(fired, ["toggle"])
        self.assertEqual(list(self.registered.values()),
                         [hotkey.parse_shortcut_windows("Ctrl+Space")])

    def test_an_empty_combination_is_skipped_rather_than_registered(self):
        self.assertTrue(self.bind(toggle="Ctrl+Space", ask=""))
        self.assertEqual(len(self.listener._bindings), 1)

    def test_an_unparsable_shortcut_is_reported_and_the_rest_go_on(self):
        failures = []
        self.listener.failed.connect(failures.append)
        self.assertTrue(self.bind(toggle="Ctrl+F13", ask="Ctrl+Space"))
        self.assertEqual(len(failures), 1)
        self.assertIn("Ctrl+F13", failures[0])
        self.assertEqual([name for _, name, *_ in self.listener._bindings], ["ask"])

    def test_nothing_to_bind_at_all(self):
        self.assertFalse(self.bind(toggle="", ask=""))

    def test_a_combination_already_held_elsewhere_is_reported(self):
        """RegisterHotKey refusing is the only notice another program's claim
        on a combination ever gives: there is nothing to enumerate first."""
        complaints = []
        self.listener.failed.connect(complaints.append)
        self.refuse.add(hotkey.WINDOWS_KEYS["space"])
        self.bind(toggle="Ctrl+Space")
        self.run_loop()
        self.assertEqual(len(complaints), 1)
        self.assertIn("Ctrl+Space", complaints[0])
        self.assertEqual(self.registered, {})

    def test_the_loop_gives_every_combination_back_when_it_ends(self):
        """They are the machine's, not this process's, and one left behind is
        a combination nothing can use until a reboot."""
        self.bind(toggle="Ctrl+Space", cancel="Ctrl+Alt+Space")
        self.run_loop()
        self.assertEqual(sorted(self.unregistered), sorted(self.registered))
        self.assertEqual(len(self.unregistered), 2)

    def test_two_shortcuts_one_modifier_apart_are_kept_apart(self):
        self.bind(toggle="Ctrl+Space", cancel="Ctrl+Alt+Space")
        self.run_loop()
        self.assertEqual(len({mods for mods, _ in self.registered.values()}), 2)


@windows_only
class WindowsDesktopEntry(DikteTest):
    """There is no desktop to register a shortcut with here."""

    def test_the_application_is_what_holds_the_combination(self):
        ok, _ = hotkey.install_shortcut("Ctrl+Space", "dikte toggle")
        self.assertTrue(ok)
        self.assertIsNone(hotkey.shortcut_status())

    def test_it_says_which_desktop_it_is(self):
        self.assertEqual(hotkey.desktop_name(), "Windows")

    def test_nothing_else_can_be_asked_what_it_has_claimed(self):
        self.assertEqual(hotkey.conflicting_shortcuts("Ctrl+Space"), [])


class WhichListener(unittest.TestCase):
    """Which mechanism catches a shortcut, and whether there is a choice."""

    def test_the_listener_is_the_one_this_platform_has(self):
        made = hotkey.listener()
        self.addCleanup(made.stop)
        self.assertIsInstance(made, hotkey.WindowsHotkey if sys.platform == "win32"
                              else hotkey.EvdevHotkey)

    @windows_only
    def test_windows_has_nothing_else_to_fall_back_on(self):
        """The KDE and GNOME registers are what make the built-in listener
        optional on Linux. There is no counterpart here, so a setting that
        turns it off is a setting that turns the shortcuts off."""
        self.assertTrue(hotkey.listener_required())

    @linux_only
    def test_a_desktop_register_makes_the_listener_optional(self):
        self.assertFalse(hotkey.listener_required())


@windows_only
class TheLibraryIsLoadedOnce(DikteTest):
    """user32 is asked for on every peek, and the peeks never stop.

    Measured: the listener burns no measurable processor time while nothing is
    pressed, so the loop itself is not the problem and was left alone. What it
    did do was build a fresh WinDLL about seven times a second for the life of
    the application, each one another LoadLibrary and another object, for a
    handle that is the same every time.
    """

    def test_the_same_handle_comes_back_each_time(self):
        self.assertIs(hotkey._user32(), hotkey._user32())

    def test_it_still_answers_the_calls_the_listener_makes(self):
        user32 = hotkey._user32()
        for name in ("RegisterHotKey", "UnregisterHotKey", "PeekMessageW"):
            with self.subTest(call=name):
                self.assertTrue(callable(getattr(user32, name)))


class DefaultsInStep(DikteTest):
    """The stored setting and the fallback are two different things and they
    are both the default shortcut, so they have to agree.

    A settings window reads the setting, not the fallback: a default changed
    in one place and not the other changes nothing anybody can see.
    """

    def test_the_toggle_setting_starts_on_the_fallback(self):
        self.assertEqual(cfg.DEFAULTS["shortcut"],
                         hotkey.SHORTCUTS["toggle"].fallback)

    @windows_only
    def test_no_default_asks_for_a_combination_this_platform_refuses(self):
        """A default that RegisterHotKey turns down is an error message on
        every start, about a shortcut nobody chose.

        All of them at once, under their own ids, because that is how the
        listener holds them: taking one at a time and handing it back says
        nothing about two defaults that are the same combination.
        """
        # Not while one is running: it is holding these itself, and asking
        # Windows then answers "spoken for" about the very application asking.
        # Which is true, and says nothing about whether the default is a good
        # one - the question here.
        import ipc

        if ipc.send("status") is not None:
            self.skipTest("a Dikte is running and holding its own shortcuts")

        user32 = hotkey._user32()
        held, taken = [], []
        try:
            for ident, spec in enumerate(hotkey.SHORTCUTS.values(), start=4242):
                combination = cfg.DEFAULTS[spec.setting]
                if not combination:
                    continue
                mods, key = hotkey.parse_shortcut_windows(combination)
                self.assertIsNotNone(key, f"{combination} does not parse")
                if user32.RegisterHotKey(None, ident, mods, key):
                    held.append(ident)
                else:
                    taken.append(combination)
        finally:
            for ident in held:
                user32.UnregisterHotKey(None, ident)
        self.assertEqual(taken, [], "already spoken for")


if __name__ == "__main__":
    unittest.main()
