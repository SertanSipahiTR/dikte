"""Optional notification sounds must not overlap or survive being disabled."""

import unittest
from unittest import mock

from PyQt6.QtWidgets import QApplication

import cues


_app = QApplication.instance() or QApplication([])


class AudioCues(unittest.TestCase):
    def setUp(self):
        self.beep = self.enterContext(mock.patch.object(QApplication, "beep"))
        self.later = self.enterContext(mock.patch.object(cues.QTimer, "singleShot"))

    def test_cues_are_silent_until_enabled(self):
        player = cues.AudioCues()
        for name in cues.PATTERNS:
            player.play(name)
        self.beep.assert_not_called()
        self.later.assert_not_called()
        player.set_enabled(True)
        player.play("start")
        self.beep.assert_called_once_with()

    def test_completion_plays_three_beeps_without_waiting_for_the_later_ones(self):
        player = cues.AudioCues(True)
        player.play("done")
        self.beep.assert_called_once_with()
        self.assertEqual(self.later.call_args.args[0], 120)
        self.later.call_args.args[1]()
        self.assertEqual(self.beep.call_count, 2)
        self.assertEqual(self.later.call_args.args[0], 120)
        self.later.call_args.args[1]()
        self.assertEqual(self.beep.call_count, 3)
        self.assertEqual(self.later.call_count, 2)

    def test_new_state_cancels_the_pending_previous_pattern(self):
        player = cues.AudioCues(True)
        player.play("done")
        previous = self.later.call_args.args[1]
        player.play("start")
        previous()
        self.assertEqual(self.beep.call_count, 2)
        self.later.assert_called_once()

    def test_disabling_and_reenabling_does_not_revive_old_beeps(self):
        player = cues.AudioCues(True)
        player.play("stop")
        pending = self.later.call_args.args[1]
        player.set_enabled(False)
        player.set_enabled(True)
        pending()
        self.beep.assert_called_once_with()

    def test_cancelling_keeps_the_preference_but_stops_pending_beeps(self):
        player = cues.AudioCues(True)
        player.play("failed")
        pending = self.later.call_args.args[1]
        player.cancel()
        pending()
        self.beep.assert_called_once_with()
        self.assertTrue(player.enabled)
        player.play("start")
        self.assertEqual(self.beep.call_count, 2)

    def test_missing_application_and_unknown_state_are_silent(self):
        player = cues.AudioCues(True)
        player.play("unknown")
        with mock.patch.object(QApplication, "instance", return_value=None):
            player.play("start")
        self.beep.assert_not_called()
        self.later.assert_not_called()


if __name__ == "__main__":
    unittest.main()
