"""The icon in the tray, on a platform with no icon theme to ask.

Icon themes are a freedesktop arrangement. Windows has none, so every one of
the three names the tray uses comes back null there and the tray shows a blank
square - measured, not guessed: QIcon.themeName() is "" and every lookup
isNull. Nothing tested this, because on the machine it was written on the
theme answered.
"""

import unittest
import unittest.mock

from PyQt6.QtCore import QSize
from PyQt6.QtWidgets import QApplication

import trayicon

# One application for the whole run; Qt allows no second one.
_app = QApplication.instance() or QApplication([])

# What dikte.py asks for, in the three states the tray shows.
WANTED = ("audio-input-microphone", "media-record", "view-refresh")


class Icons(unittest.TestCase):

    def test_every_name_the_tray_uses_comes_back_with_something(self):
        for name in WANTED:
            with self.subTest(name=name):
                self.assertFalse(trayicon.icon(name).isNull())

    def test_a_name_nobody_drew_still_comes_back_with_something(self):
        """A blank tray is worse than the wrong picture in it."""
        self.assertFalse(trayicon.icon("no-such-icon").isNull())

    def test_it_has_pixels_at_the_size_a_tray_asks_for(self):
        """Windows asks for 16 and asks again at 32 on a scaled display; an
        icon with one size in it is resampled into mush."""
        for size in (16, 32):
            with self.subTest(size=size):
                pixmap = trayicon.icon(WANTED[0]).pixmap(QSize(size, size))
                self.assertFalse(pixmap.isNull())
                self.assertEqual(pixmap.width(), size)

    def test_the_ink_suits_the_taskbar_it_will_sit_on(self):
        """Windows tints nothing it is handed, so one shade cannot serve both.
        Rendered at tray sizes, the dark grey microphone was invisible against
        a dark taskbar - which is what Windows 11 ships with."""
        from PyQt6.QtCore import Qt

        light = trayicon._ink(Qt.ColorScheme.Light)
        dark = trayicon._ink(Qt.ColorScheme.Dark)
        self.assertNotEqual(light, dark)
        # Dark ink on a light bar, light ink on a dark one.
        self.assertLess(light.lightness(), 128)
        self.assertGreater(dark.lightness(), 128)

    def test_the_drawing_changes_with_it(self):
        """A colour nothing reads is a colour that changes nothing."""
        from PyQt6.QtCore import Qt

        def pixels(scheme):
            self.patch_scheme(scheme)
            return (trayicon.drawn("audio-input-microphone")
                    .pixmap(QSize(32, 32)).toImage()
                    .constBits().asstring(32 * 32 * 4))

        self.assertNotEqual(pixels(Qt.ColorScheme.Light),
                            pixels(Qt.ColorScheme.Dark))

    def patch_scheme(self, scheme):
        patcher = unittest.mock.patch.object(trayicon, "_scheme",
                                             return_value=scheme)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_application_icon_is_not_the_tray_glyph(self):
        """Two jobs. The tray wants a monochrome symbol that reads at 16
        pixels against a taskbar; the Start Menu and the taskbar want
        something recognisable at 48 and up, and a thin outline on nothing
        is not that."""
        glyph = trayicon.drawn("audio-input-microphone").pixmap(QSize(64, 64))
        application = trayicon.application().pixmap(QSize(64, 64))
        self.assertNotEqual(glyph.toImage().constBits().asstring(64 * 64 * 4),
                            application.toImage().constBits().asstring(64 * 64 * 4))

    def test_the_application_icon_fills_its_square(self):
        """A tile rather than a shape floating on transparency: that is what
        every other icon beside it in the Start Menu looks like."""
        image = trayicon.application().pixmap(QSize(64, 64)).toImage()
        middle = image.pixelColor(32, 32)
        corner_inset = image.pixelColor(32, 6)
        self.assertEqual(middle.alpha(), 255)
        self.assertEqual(corner_inset.alpha(), 255, "the tile has a hole in it")

    def test_the_application_icon_does_not_follow_the_taskbar(self):
        """It sits on its own background, so the desktop's light or dark has
        nothing to say about it - unlike the glyph, which sits on theirs."""
        from PyQt6.QtCore import Qt

        def pixels(scheme):
            self.patch_scheme(scheme)
            return (trayicon.application().pixmap(QSize(48, 48)).toImage()
                    .constBits().asstring(48 * 48 * 4))

        self.assertEqual(pixels(Qt.ColorScheme.Light),
                         pixels(Qt.ColorScheme.Dark))

    def test_it_is_drawn_at_every_size_windows_asks_for(self):
        for size in (16, 32, 48, 256):
            with self.subTest(size=size):
                pixmap = trayicon.application().pixmap(QSize(size, size))
                self.assertEqual(pixmap.width(), size)

    def test_the_three_states_do_not_look_alike(self):
        """They are how somebody tells at a glance whether it is listening."""
        drawn = {name: trayicon.icon(name).pixmap(QSize(32, 32))
                 .toImage().constBits().asstring(32 * 32 * 4)
                 for name in WANTED}
        self.assertEqual(len(set(drawn.values())), len(WANTED))


if __name__ == "__main__":
    unittest.main()
