"""Which screen the indicator appears on.

Where the mouse is, unless the settings name a screen and it is plugged in;
and one stacking on another goes where that one went, or the pair would end
up a monitor apart with this one raised over nothing.
"""

import unittest
from unittest import mock

from PyQt6.QtWidgets import QApplication

import overlay as overlay_module
from overlay import Overlay

_app = QApplication.instance() or QApplication([])


class TheScreen(unittest.TestCase):
    def setUp(self):
        QApplication.instance() or QApplication([])

    def test_nothing_named_is_where_the_mouse_is(self):
        pointer = mock.Mock(name="under the pointer")
        with mock.patch.object(QApplication, "screenAt", return_value=pointer):
            self.assertIs(Overlay()._screen(), pointer)

    def test_a_named_screen_that_is_plugged_in_wins(self):
        """The offscreen platform's one screen has no name to ask for, so
        the plugged-in screens are stood in for."""
        named = mock.Mock()
        named.name.return_value = "DP-1"
        elsewhere = mock.Mock(name="under the pointer")
        with mock.patch.object(QApplication, "screens", return_value=[named]), \
                mock.patch.object(QApplication, "screenAt", return_value=elsewhere):
            self.assertIs(Overlay(screen_name="DP-1")._screen(), named)

    def test_a_named_screen_that_is_not_plugged_in_falls_back_to_the_mouse(self):
        pointer = mock.Mock(name="under the pointer")
        with mock.patch.object(QApplication, "screenAt", return_value=pointer):
            self.assertIs(Overlay(screen_name="DP-9 nobody has")._screen(), pointer)

    def test_one_stacking_on_another_stays_on_that_one_s_screen(self):
        under = Overlay()
        under.show_recording()
        upper = Overlay(below=under)
        elsewhere = mock.Mock(name="under the pointer")
        with mock.patch.object(QApplication, "screenAt", return_value=elsewhere):
            self.assertIs(upper._screen(), under.screen())
        under.dismiss()


class TheWordsSoFar(unittest.TestCase):
    """What the live transcriber has heard, under the waveform."""

    def setUp(self):
        QApplication.instance() or QApplication([])

    def test_a_line_of_text_makes_the_ribbon_taller(self):
        ribbon = Overlay()
        ribbon.show_recording()
        self.assertEqual(ribbon.height(), overlay_module.HEIGHT)
        ribbon.set_partial("book it for Thursday")
        self.assertEqual(ribbon.partial, "book it for Thursday")
        self.assertGreater(ribbon.height(), overlay_module.HEIGHT)
        self.assertEqual(ribbon.width(), overlay_module.MAX_WIDTH)
        ribbon.dismiss()

    def test_a_note_shows_under_the_waveform(self):
        ribbon = Overlay()
        ribbon.show_recording(asking=True)
        ribbon.set_note("Selected (7 characters): merhaba")
        self.assertEqual(ribbon.note, "Selected (7 characters): merhaba")
        self.assertGreater(ribbon.height(), overlay_module.HEIGHT)
        ribbon.grab()   # paints it, note and all
        ribbon.show_recording(asking=True)
        self.assertEqual(ribbon.note, "")
        self.assertEqual(ribbon.height(), overlay_module.HEIGHT)
        ribbon.dismiss()

    def test_a_new_recording_starts_with_nothing_heard(self):
        ribbon = Overlay()
        ribbon.show_recording()
        ribbon.set_partial("book it")
        ribbon.show_recording()
        self.assertEqual(ribbon.partial, "")
        self.assertEqual(ribbon.height(), overlay_module.HEIGHT)
        ribbon.dismiss()

    def test_a_meeting_starts_with_nothing_held_and_nothing_heard(self):
        """The pause bars and the line of words belong to the dictation
        before it, and the meeting ribbon is in the same LIVE family."""
        ribbon = Overlay()
        ribbon.show_recording()
        ribbon.set_paused(True)
        ribbon.set_partial("book it")
        ribbon.show_meeting()
        self.assertFalse(ribbon.paused)
        self.assertEqual(ribbon.partial, "")
        self.assertEqual(ribbon.height(), overlay_module.HEIGHT)
        ribbon.dismiss()

    def test_the_one_stacking_on_top_follows_the_ribbon_growing(self):
        under = Overlay()
        under.show_recording()
        upper = Overlay(below=under)
        upper.show_recording(asking=True)
        under.set_partial("book it for Thursday")
        upper._tick()
        self.assertEqual(under.y() - (upper.y() + upper.height()), overlay_module.GAP)
        under.dismiss()
        upper.dismiss()

    def test_the_waveform_keeps_its_place_when_the_line_appears(self):
        ribbon = Overlay()
        ribbon.show_recording()
        middle = ribbon.middle()
        ribbon.set_partial("book it")
        self.assertEqual(ribbon.middle(), middle)
        self.assertEqual(middle, overlay_module.HEIGHT / 2)
        ribbon.dismiss()

    def test_nothing_heard_yet_leaves_the_ribbon_as_it_was(self):
        ribbon = Overlay()
        ribbon.show_recording()
        ribbon.set_partial("   ")
        self.assertEqual(ribbon.height(), overlay_module.HEIGHT)
        ribbon.dismiss()



class TheTheme(unittest.TestCase):
    """The ported palettes paint the ribbon too (PORTS.md): the box in the
    palette's base, the verdict colours as upstream spells them, and the
    system look exactly as this module always painted it."""

    def test_the_system_look_is_the_module_s_own_colours(self):
        ribbon = Overlay()
        self.assertIsNone(ribbon.colors)
        self.assertIs(ribbon._paint_colors(), overlay_module.OWN_COLORS)

    def test_a_named_palette_paints_the_ribbon(self):
        ribbon = Overlay(theme_name="nord")
        base = overlay_module.QColor("#172434")
        base.setAlpha(238)
        self.assertEqual(ribbon.colors["base"].rgba(), base.rgba())
        self.assertEqual(ribbon._paint_colors()["text"].name(), "#f1f5fa")
        # The verdict colours are the dark spellings on a dark palette.
        self.assertEqual(ribbon._paint_colors()["rec"].name(), "#f04e52")

    def test_the_light_palette_takes_the_lighter_verdicts(self):
        ribbon = Overlay(theme_name="light")
        self.assertEqual(ribbon._paint_colors()["ok"].name(), "#187b4b")

    def test_the_accent_of_a_state_follows_the_theme(self):
        ribbon = Overlay(theme_name="dracula")
        ribbon.show_busy("Cleaning up…")
        self.assertEqual(ribbon._accent().name(), "#bd93f9")   # dracula accent
        ribbon.set_theme("system")
        ribbon.show_busy("Cleaning up…")
        self.assertEqual(ribbon._accent().rgba(),
                         overlay_module.BUSY.rgba())
        self.assertIsNone(ribbon.colors)


if __name__ == "__main__":
    unittest.main()
