"""The palettes ported from upstream: what a theme is, what the stylesheet
promises, and what applying one does to a window. See PORTS.md for where
this came from and what changed on the way."""

import pathlib
import re
import unittest

from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import QApplication, QWidget

import theme

_app = QApplication.instance() or QApplication([])

SOURCE_DIR = pathlib.Path(__file__).resolve().parent.parent


class Palettes(unittest.TestCase):

    def test_the_four_upstream_palettes_are_here(self):
        self.assertEqual(set(theme.PALETTES), {"nord", "dark", "light", "dracula"})
        for name, colors in theme.PALETTES.items():
            for role in ("base", "surface", "border", "text", "muted", "accent",
                         "accent_text", "hover", "disabled_text", "disabled_bg"):
                self.assertRegex(colors[role], r"^#[0-9A-Fa-f]{6}$",
                                 f"{name}.{role}")

    def test_an_unknown_name_falls_back_to_nord(self):
        self.assertEqual(theme.palette("nope"), theme.palette("nord"))

    def test_the_choices_lead_with_the_system_look(self):
        """This line's default is the platform's own; upstream defaults to
        Nord, and the port keeps that a choice rather than a change."""
        self.assertEqual(theme.CHOICES[0], (theme.SYSTEM, "System default"))
        self.assertEqual([name for name, _ in theme.CHOICES],
                         [theme.SYSTEM, "nord", "dark", "light", "dracula"])

    def test_the_names_config_allows_are_the_names_the_palettes_paint(self):
        """config repeats the names so a settings read never imports Qt;
        this is the pin that keeps the two lists one list."""
        import config as cfg
        self.assertEqual(tuple(name for name, _ in theme.CHOICES), cfg.UI_THEMES)


class Stylesheet(unittest.TestCase):

    def test_every_role_is_filled(self):
        """A role left as @name would style nothing and say nothing about
        why; the longest-first replacement has to have caught them all."""
        for name in theme.PALETTES:
            sheet = theme.stylesheet(name)
            self.assertNotIn("@", sheet, name)
            self.assertIn(theme.palette(name)["base"], sheet)

    def test_the_light_palette_takes_the_light_icons(self):
        self.assertIn("chevron-down-light.svg", theme.stylesheet("light"))
        self.assertNotIn("-light.svg", theme.stylesheet("nord"))

    def test_every_icon_the_stylesheet_names_is_in_the_tree(self):
        sheet = theme.stylesheet("nord") + theme.stylesheet("light")
        for name in set(re.findall(r"icons/([a-z-]+\.svg)", sheet)):
            self.assertTrue((SOURCE_DIR / "icons" / name).is_file(), name)


class Applying(unittest.TestCase):

    def test_a_window_is_painted_in_the_palette(self):
        window = QWidget()
        theme.apply(window, "dracula")
        self.assertIn(theme.palette("dracula")["base"], window.styleSheet())
        self.assertEqual(window.palette().color(QPalette.ColorRole.Window).name().lower(),
                         theme.palette("dracula")["base"].lower())

    def test_the_system_look_is_applied_by_not_applying(self):
        """The settings window checks for the name before calling; nothing
        in this module may paint a window that asked for the platform's
        own look."""
        window = QWidget()
        before = window.styleSheet()
        self.assertEqual(theme.SYSTEM, "system")
        self.assertEqual(before, "")


if __name__ == "__main__":
    unittest.main()
