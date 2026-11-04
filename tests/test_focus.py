"""Which application a dictation is for, and which profile fits it.

The profile is chosen when the recording starts, by the program behind the
focused window: that is the window the words are for, whatever has focus
by the time they are pasted.
"""

import unittest
from unittest import mock

import focus
from tests.support import linux_only, windows_only


class Matching(unittest.TestCase):
    def profiles(self):
        return [{"match": "*teams*", "language": "tr"},
                {"match": "code", "language": "en"},
                {"match": "", "language": "de"}]

    def test_the_first_profile_whose_pattern_fits_wins(self):
        self.assertEqual(focus.matching(self.profiles(), "ms-teams.exe")["language"],
                         "tr")
        self.assertEqual(focus.matching(self.profiles(), "code.exe")["language"],
                         "en")

    def test_the_pattern_fits_the_name_with_or_without_its_extension(self):
        """"code" is what somebody types for Code.exe; the .exe is Windows'
        business, and on Linux there is none."""
        self.assertEqual(focus.matching(self.profiles(), "code")["language"], "en")
        self.assertEqual(focus.matching([{"match": "code.exe"}], "code.exe"),
                         {"match": "code.exe"})

    def test_case_does_not_matter(self):
        self.assertEqual(focus.matching([{"match": "TEAMS*"}], "Teams.exe"),
                         {"match": "TEAMS*"})

    def test_an_empty_pattern_fits_nothing(self):
        self.assertIsNone(focus.matching(self.profiles(), "outlook.exe"))

    def test_nothing_focused_fits_nothing(self):
        self.assertIsNone(focus.matching(self.profiles(), ""))
        self.assertIsNone(focus.matching([], "code.exe"))

    def test_a_row_that_is_not_a_profile_is_stepped_over(self):
        """The list is edited by hand in the config file as well."""
        rows = ["code", None, 7, {"match": "code"}]
        self.assertEqual(focus.matching(rows, "code.exe"), {"match": "code"})


class TheFocusedProcess(unittest.TestCase):
    @windows_only
    def test_a_store_app_s_frame_is_not_taken_for_the_app(self):
        """The frame belongs to ApplicationFrameHost.exe; what the app writes
        to the clipboard comes from a process of its own, so the frame's
        process says nothing about who wrote it."""
        with mock.patch.object(focus, "_foreground_window", return_value=5), \
                mock.patch.object(focus, "_window_pid", return_value=77), \
                mock.patch.object(focus, "_window_class",
                                  return_value="ApplicationFrameWindow"):
            self.assertEqual(focus.foreground_pid(), 0)
        with mock.patch.object(focus, "_foreground_window", return_value=5), \
                mock.patch.object(focus, "_window_pid", return_value=77), \
                mock.patch.object(focus, "_window_class",
                                  return_value="Chrome_WidgetWin_1"):
            self.assertEqual(focus.foreground_pid(), 77)

    @windows_only
    def test_the_real_foreground_process_is_a_number(self):
        self.assertIsInstance(focus.foreground_pid(), int)


class TheFocusedApplication(unittest.TestCase):
    @windows_only
    def test_the_program_behind_the_focused_window_by_its_file_name(self):
        name = focus.application()
        self.assertTrue(name == "" or name.endswith(".exe"), name)
        self.assertEqual(name, name.lower())

    @windows_only
    def test_a_window_nobody_owns_is_nobody(self):
        """The desktop between two windows, or a locked screen."""
        with mock.patch.object(focus, "_foreground_window", return_value=0):
            self.assertEqual(focus.application(), "")

    @linux_only
    def test_nothing_is_known_on_linux_yet(self):
        self.assertEqual(focus.application(), "")


class BringingAWindowBack(unittest.TestCase):
    @linux_only
    def test_off_windows_there_is_no_foreground_window_to_bring_back(self):
        self.assertEqual(focus.foreground_window(), 0)
        self.assertFalse(focus.bring_forward(5))

    @windows_only
    def test_no_window_at_all_cannot_be_brought_back(self):
        self.assertFalse(focus.bring_forward(0))

    @windows_only
    def test_a_window_that_is_gone_cannot_be_brought_back(self):
        with mock.patch.object(focus, "_is_window", return_value=False), \
                mock.patch.object(focus, "_set_foreground") as raise_it:
            self.assertFalse(focus.bring_forward(1234))
        raise_it.assert_not_called()

    @windows_only
    def test_the_window_is_back_once_it_is_the_foreground_one(self):
        with mock.patch.object(focus, "_is_window", return_value=True), \
                mock.patch.object(focus, "_restore_if_minimised"), \
                mock.patch.object(focus, "_set_foreground"), \
                mock.patch.object(focus, "_foreground_window", side_effect=[7, 7, 1234]), \
                mock.patch.object(focus, "_sleep"):
            self.assertTrue(focus.bring_forward(1234))

    @windows_only
    def test_a_window_windows_will_not_raise_is_not_back(self):
        with mock.patch.object(focus, "_is_window", return_value=True), \
                mock.patch.object(focus, "_restore_if_minimised"), \
                mock.patch.object(focus, "_set_foreground"), \
                mock.patch.object(focus, "_foreground_window", return_value=7), \
                mock.patch.object(focus, "_sleep"):
            self.assertFalse(focus.bring_forward(1234))


if __name__ == "__main__":
    unittest.main()
