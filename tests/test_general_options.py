"""The login and notification choices survive the General tab round trip."""

from unittest import mock

from PyQt6.QtWidgets import QApplication

import audio
import settings_general
from tests.support import DikteTest


_app = QApplication.instance() or QApplication([])


class GeneralOptions(DikteTest):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(audio, "list_sources", return_value=[]))

    def tab(self, **values):
        tab = settings_general.GeneralTab(self.config(**values))
        self.addCleanup(tab.deleteLater)
        self.addCleanup(tab.close)
        tab.load()
        return tab

    def test_new_install_keeps_startup_visible_and_audio_cues_off(self):
        tab = self.tab()
        self.assertFalse(tab.start_in_tray.isChecked())
        self.assertFalse(tab.audio_cues.isChecked())
        self.assertIs(tab.entered()["start_in_tray"], False)
        self.assertIs(tab.entered()["audio_cues"], False)

    def test_saved_opt_ins_are_loaded_and_returned(self):
        tab = self.tab(start_in_tray=True, audio_cues=True)
        self.assertTrue(tab.start_in_tray.isChecked())
        self.assertTrue(tab.audio_cues.isChecked())
        self.assertIs(tab.entered()["start_in_tray"], True)
        self.assertIs(tab.entered()["audio_cues"], True)

    def test_each_choice_can_be_changed_without_changing_the_other(self):
        tab = self.tab()
        tab.start_in_tray.setChecked(True)
        entered = tab.entered()
        self.assertIs(entered["start_in_tray"], True)
        self.assertIs(entered["audio_cues"], False)
        tab.start_in_tray.setChecked(False)
        tab.audio_cues.setChecked(True)
        entered = tab.entered()
        self.assertIs(entered["start_in_tray"], False)
        self.assertIs(entered["audio_cues"], True)

    def test_unsaved_changes_do_not_mutate_configuration(self):
        tab = self.tab()
        tab.start_in_tray.setChecked(True)
        tab.audio_cues.setChecked(True)
        self.assertIs(tab.conf["start_in_tray"], False)
        self.assertIs(tab.conf["audio_cues"], False)
        tab.load()
        self.assertFalse(tab.start_in_tray.isChecked())
        self.assertFalse(tab.audio_cues.isChecked())
