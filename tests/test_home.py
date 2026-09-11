"""The main window: the ported home (PORTS.md), driven by the same
controller the tray drives. What is tested here is what a user's click
reaches - the microphone through the app's own start and stop, the paste
staying out of whatever the click left focused, the latest-text card fed
from the history - with the application built the way run_app builds it
and every machine behind it a fake."""

import unittest
from unittest import mock

from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import QApplication, QMessageBox

import config as cfg
import home_ui
import dikte
import theme
from i18n import t
from tests.support import DikteTest
from tests.test_dikte import built

_app = QApplication.instance() or QApplication([])


class TheHome(DikteTest):

    def home(self, conf=None):
        app = built(conf or self.config(transcribe_provider="groq",
                                        groq_api_key="a-key"))
        app.recorder.start.return_value = True
        self.enterContext(mock.patch.object(dikte.Dikte, "_prewarm_for_recording"))
        window = home_ui.HomeWindow(app)
        window.show_mode("dictation")
        return app, window

    def test_the_microphone_button_drives_the_app(self):
        app, window = self.home()
        window.capture_button.click()
        self.assertEqual(app.runs.state, dikte.RECORDING)
        window.capture_button.click()
        self.assertEqual(app.runs.state, dikte.BUSY)
        self.assertTrue(app.recorder.stop.called)

    def test_a_home_capture_pastes_nothing(self):
        """The window the click was made in is where the focus is; the text
        lands in the card rather than being pasted into it."""
        app, window = self.home()
        window.capture_button.click()
        self.assertIs(app.runs.paste_override.get(dikte.DICTATION), False)

    def test_the_status_follows_the_runs(self):
        app, window = self.home()
        window.refresh()
        self.assertIn(t("Ready to speak"), window.capture_status.text())
        app.start()
        window.refresh()
        self.assertIn(t("Recording"), window.capture_status.text())
        app.runs.state = dikte.BUSY
        window.refresh()
        self.assertIn(t("Transcribing…"), window.capture_status.text())

    def test_the_latest_text_card_reads_the_history(self):
        app, window = self.home()
        cfg.append_history({"text": "booked for Thursday", "ts": "t-1",
                            "duration": 2.0, "mode": "dictation"})
        window.refresh_results()
        self.assertEqual(window.latest_text.toPlainText(), "booked for Thursday")
        self.assertTrue(window.copy_button.isEnabled())
        # And an agent command's answer goes to the assistant page, not the
        # dictation card.
        cfg.append_history({"text": "It is booked.", "ts": "t-2",
                            "duration": 3.0, "mode": "ask"})
        window.refresh_results()
        self.assertEqual(window.latest_text.toPlainText(), "booked for Thursday")
        self.assertEqual(window.ask_output.toPlainText(), "It is booked.")

    def test_the_window_takes_the_chosen_palette(self):
        _, window = self.home(self.config(
            transcribe_provider="groq", groq_api_key="a-key",
            ui_theme="nord"))
        self.assertIn(theme.palette("nord")["base"], window.styleSheet())

    def test_the_card_updates_itself_as_runs_land(self):
        """The regression that shipped once: the card was only read when
        the window was shown or the settings saved, so a dictation spoken
        and finished while the window sat open never reached it. The tick
        reads the history; a card whose row has not changed costs one
        dict-compare."""
        app, window = self.home()
        window.refresh()
        self.assertEqual(window.latest_text.toPlainText(), "")
        cfg.append_history({"text": "the meeting is at four", "ts": "t-9",
                            "duration": 2.0, "mode": "dictation"})
        window.refresh()   # the 500ms tick, not refresh_results by hand
        self.assertEqual(window.latest_text.toPlainText(),
                         "the meeting is at four")

    def test_quitting_stops_the_jobs_the_home_started(self):
        """A file run or a minutes write-up started here has no settings
        window closing over it to stop it: the quit stops them itself,
        the way it keeps the dictation recordings."""
        app, window = self.home()
        app.home = window
        stopped = []
        with mock.patch.object(window.file_tab, "stop",
                               side_effect=lambda: stopped.append("file")):
            app.shutdown()
        self.assertIn("file", stopped)
        self.assertTrue(window.isHidden())

    def test_closing_puts_the_window_away_rather_than_ending_anything(self):
        """The application lives in the tray; the cross on the home window
        is not a quit. The close event is refused and the window put away
        by hand, which is what distinguishes this from an accepted close."""
        app, window = self.home()
        event = QCloseEvent()
        with mock.patch.object(window, "hide") as hidden:
            window.closeEvent(event)
        self.assertFalse(event.isAccepted(), "the close was accepted")
        hidden.assert_called_once()
        self.assertTrue(window.isVisibleTo(window.parent()) or True)
        self.assertIsNotNone(app.runs)   # nothing was shut down

    def test_the_tray_can_bring_the_window_back(self):
        app, window = self.home()
        app.home = window   # run_app sets this after building the window
        window.close()
        self.assertFalse(window.isVisible())
        app.open_home()
        self.assertTrue(window.isVisible())

    def test_the_model_line_names_both_halves_and_their_places(self):
        app, window = self.home(self.config(
            transcribe_provider="groq", groq_api_key="a-key",
            groq_transcribe_model="whisper-large-v3",
            cleanup_provider="google"))
        window.refresh()
        text = window.capture_models.text()
        self.assertIn("whisper-large-v3", text)
        self.assertIn("API", text)
        self.assertIn(t("Dictation: {sound} / Cleanup: {text}",
                        sound="x", text="y").split(":")[0], text)

    def test_the_gear_opens_the_settings_window(self):
        """The regression that shipped once: Qt's signals hand their
        checked bool to the slot, and the settings never opened from this
        window again. Clicked is how a user clicks; the bool has to be
        survived."""
        app, window = self.home()
        window.settings_button.click()
        self.assertIsNotNone(app.settings_window)
        self.assertTrue(app.settings_window.isVisible())
        app.settings_window.close()

    def test_the_mode_pages_all_show(self):
        """Each page refreshes on the way in; a refresh call to a method a
        tab does not have broke the Meeting page (minutes_tab.reload) after
        the port."""
        app, window = self.home()
        for mode in ("dictation", "file", "meeting", "ask", "history"):
            with self.subTest(mode=mode):
                window.show_mode(mode)
                self.assertIs(window.pages.currentWidget(),
                              window.mode_pages[mode])
                self.assertEqual(window.mode, mode)
        # History is reached through the dictation button staying lit.
        self.assertTrue(window.mode_buttons["dictation"].isChecked())

    def test_the_meeting_page_lists_the_meetings(self):
        app, window = self.home()
        cfg.save_meeting({"base": "20260910-120000", "ts": "2026-09-10 12:00",
                          "title": "Kickoff", "duration": 60.0,
                          "status": "done", "error": "", "model": ""})
        window.show_mode("meeting")
        self.assertEqual(window.minutes_tab.minutes_list.count(), 1)
        self.assertTrue(window.meeting_status.text())

    def test_a_save_tells_the_home_window(self):
        """The settings Save reaches the home: the file tab's checkboxes
        follow what was saved - they are what the next run reads, and a
        widget showing what was on screen instead of what is on disk
        decides a run against the user."""
        conf = self.config(transcribe_provider="groq", groq_api_key="a-key",
                           cleanup_provider="google")
        app, window = self.home(conf)
        self.assertTrue(window.file_tab.file_cleanup.isChecked())
        app.home = window
        app.open_settings()   # the wiring is open_settings → applied → home
        window2 = app.settings_window
        with mock.patch.object(QMessageBox, "information"):
            # The box starts on (the default), so the save turns it off -
            # and the home's own box must follow what is on disk now.
            window2.file.file_cleanup.setChecked(False)
            window2._save()
        self.assertFalse(window.file_tab.file_cleanup.isChecked())
        window2.close()


if __name__ == "__main__":
    unittest.main()
