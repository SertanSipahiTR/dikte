"""The main window: the ported home (PORTS.md), driven by the same
controller the tray drives. What is tested here is what a user's click
reaches - the microphone through the app's own start and stop, the paste
staying out of whatever the click left focused, the latest-text card fed
from the history - with the application built the way run_app builds it
and every machine behind it a fake."""

import unittest
from unittest import mock

from PyQt6.QtWidgets import QApplication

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

    def test_closing_puts_the_window_away_rather_than_ending_anything(self):
        """The application lives in the tray; the cross on the home window
        is not a quit."""
        app, window = self.home()
        window.close()
        self.assertFalse(window.isVisible())
        self.assertIsNotNone(app.runs)   # nothing was shut down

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


if __name__ == "__main__":
    unittest.main()
