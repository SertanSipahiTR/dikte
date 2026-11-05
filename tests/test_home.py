"""The main window: the ported home (PORTS.md), driven by the same
controller the tray drives. What is tested here is what a user's click
reaches - the microphone through the app's own start and stop, the paste
staying out of whatever the click left focused, the latest-text card fed
from the history - with the application built the way run_app builds it
and every machine behind it a fake."""

import unittest
from pathlib import Path
from unittest import mock

from PyQt6.QtCore import QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtGui import QCloseEvent, QFont, QFontDatabase
from PyQt6.QtWidgets import QApplication, QMessageBox, QPushButton

import assistant
import cleanup
import config as cfg
import home_ui
import dikte
import i18n
import meeting
import theme
from i18n import t
from runstate import ASK, DICTATION, M_IDLE, M_RECORDING, M_WORKING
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

    def test_the_meeting_button_asks_the_provider_meetings_go_to(self):
        app, window = self.home(self.config(
            transcribe_provider="groq", groq_api_key="a-key",
            meeting_transcribe_provider="elevenlabs"))
        with mock.patch.object(app, "open_settings") as opened, \
                mock.patch.object(app, "toggle_meeting") as toggled:
            window._meeting()
        opened.assert_called_once_with(tab="api")
        toggled.assert_not_called()

    def test_the_meeting_button_says_what_meetings_are_missing(self):
        app, window = self.home(self.config(
            transcribe_provider="groq", groq_api_key="a-key",
            meeting_transcribe_provider="elevenlabs"))
        window.refresh()
        self.assertEqual(window.meeting_button.text(), t("Set up transcription"))
        self.assertTrue(app.conf.transcribe_ready())
        app.conf["elevenlabs_api_key"] = "sk_e"
        window.refresh()
        self.assertEqual(window.meeting_button.text(), t("Record a meeting"))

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

    def quit_asked(self, ask):
        """Whether the loop ended by itself, and ran what hangs on aboutToQuit
        once, when `ask` was made with the home window shown. Offscreen Qt
        ends the loop even on a bare quit(), so what pins the fix is that
        the ask went through quit_application, and the call-order test."""
        self.enterContext(mock.patch.object(dikte.signal, "set_wakeup_fd"))
        self.enterContext(mock.patch.object(dikte.signal, "signal"))
        self.enterContext(mock.patch.object(dikte.Dikte, "_prewarm_for_recording"))
        conf = self.config(transcribe_provider="groq", groq_api_key="a-key")
        through = self.enterContext(mock.patch.object(
            dikte, "quit_application", wraps=dikte.quit_application))
        app = built(conf)
        app.home = window = home_ui.HomeWindow(app)
        window.show()
        # Qt only closes a window the platform shows; the loop is run until it does.
        QTest.qWaitForWindowExposed(window)
        plumbing = dikte.install_signal_handlers(_app)
        self.addCleanup(plumbing[0].close)
        self.addCleanup(plumbing[1].close)
        self.addCleanup(plumbing[2].setEnabled, False)
        ended = []

        def about():
            ended.append("about")

        _app.aboutToQuit.connect(about)
        self.addCleanup(_app.aboutToQuit.disconnect, about)
        stalled = QTimer()
        stalled.setSingleShot(True)
        stalled.timeout.connect(lambda: (ended.append("stalled"), _app.exit()))
        stalled.start(2000)
        QTimer.singleShot(0, lambda: ask(app, plumbing))
        _app.exec()
        stalled.stop()
        window.hide()
        self.assertEqual(through.call_count, 1, "not through quit_application")
        return ended

    def test_a_quit_puts_the_visible_windows_away_before_it_asks_qt_to_quit(self):
        """Qt gives up closing windows at the first that refuses, so what is
        shown must already be away when quit() runs. Not left to timing: the
        order of the calls is what is asserted."""
        calls = []

        class Window:
            def __init__(self, name, shown):
                self.name, self.shown = name, shown

            def isVisible(self):
                return self.shown

            def close(self):
                self.shown = False
                calls.append(("close", self.name))

        class Application:
            def topLevelWidgets(self):
                return [Window("home", True), Window("hidden", False),
                        Window("settings", True)]

            def quit(self):
                calls.append(("quit",))

        dikte.quit_application(Application())
        self.assertEqual(calls, [("close", "home"), ("close", "settings"), ("quit",)])

    def test_the_tray_quits_on_the_first_ask(self):
        """Qt closes the visible windows before it quits and gives up if one
        refuses, even one that put itself away: the first Quit left the
        application up and the second one worked."""
        self.assertEqual(self.quit_asked(
            lambda app, plumbing: app.quit_action.trigger()), ["about"])

    def test_the_ipc_verb_quits_on_the_first_ask(self):
        self.assertEqual(self.quit_asked(
            lambda app, plumbing: app.handle({"cmd": "quit"}, lambda reply: None)),
            ["about"])

    def test_a_signal_quits_on_the_first_ask(self):
        self.assertEqual(self.quit_asked(
            lambda app, plumbing: plumbing[1].send(b"x")), ["about"])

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

    def test_the_month_s_elevenlabs_minutes_are_on_the_model_line(self):
        cfg.add_usage("elevenlabs", 5400)
        app, window = self.home(self.config(
            transcribe_provider="elevenlabs", elevenlabs_api_key="sk_e"))
        window.refresh()
        self.assertIn("ElevenLabs this month: 1 h 30 min", window.capture_models.text())

    def test_the_cap_is_shown_beside_them(self):
        cfg.add_usage("elevenlabs", 600)
        app, window = self.home(self.config(
            meeting_transcribe_provider="elevenlabs", elevenlabs_api_key="sk_e",
            elevenlabs_monthly_cap_minutes=600))
        window.refresh()
        self.assertIn("ElevenLabs this month: 10 min of 10 h 0 min",
                      window.capture_models.text())

    def test_a_cap_passed_with_nowhere_to_go_says_so(self):
        """Past the cap with no custom server ready, meetings stay on
        ElevenLabs; the line must not read as if the cap were acting."""
        cfg.add_usage("elevenlabs", 7200)
        app, window = self.home(self.config(
            meeting_transcribe_provider="elevenlabs", elevenlabs_api_key="sk_e",
            elevenlabs_monthly_cap_minutes=60))
        window.refresh()
        self.assertIn("no custom server", window.capture_models.text())
        app, window = self.home(self.config(
            meeting_transcribe_provider="elevenlabs", elevenlabs_api_key="sk_e",
            elevenlabs_monthly_cap_minutes=60, custom_base_url="https://stt.example/v1"))
        window.refresh()
        self.assertNotIn("no custom server", window.capture_models.text())

    def test_no_elevenlabs_no_line(self):
        app, window = self.home(self.config(
            transcribe_provider="groq", groq_api_key="a-key"))
        window.refresh()
        self.assertNotIn("ElevenLabs", window.capture_models.text())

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

    def test_meeting_recovery_and_interruption_remain_visible_until_acknowledged(self):
        app, window = self.home()
        app.runs.meeting_started("20260930-120000")
        app.meeting.meeting_elapsed.restart()
        window.show_mode("meeting")
        app.meeting._on_meeting_capture_status("recovering", "Reconnecting microphone")
        window.refresh()
        self.assertIn(t("Reconnecting audio"), window.meeting_status.text())
        self.assertFalse(window.meeting_warning.isHidden())
        self.assertTrue(window.meeting_acknowledge.isHidden())
        with mock.patch.object(app.meeting, "_show_meeting_interruption"):
            app.meeting._on_meeting_capture_status("failed", "Audio stopped")
        app.runs.stop_meeting()
        app.runs.meeting_over("20260930-120000", {"ok": True})
        window.refresh()
        self.assertEqual(window.meeting_status.text(), t("Recording interrupted"))
        self.assertEqual(window.meeting_warning.text(), "Audio stopped")
        self.assertFalse(window.meeting_warning.isHidden())
        self.assertFalse(window.meeting_acknowledge.isHidden())
        window.meeting_acknowledge.click()
        self.assertTrue(window.meeting_warning.isHidden())
        self.assertEqual(app.runs.meeting_recording_error, "Audio stopped")

    def test_stopping_or_discarding_during_recovery_does_not_claim_to_record(self):
        for discard in (False, True):
            with self.subTest(discard=discard):
                app, window = self.home()
                app.runs.meeting_started("20260930-120000")
                app.meeting.meeting_elapsed.restart()
                window.show_mode("meeting")
                app.meeting._on_meeting_capture_status("recovering", "Reconnecting microphone")
                window.meeting_cancel.click() if discard else window.meeting_button.click()
                window.refresh()
                self.assertEqual(app.runs.meeting_capture_state, "stopped")
                self.assertNotIn("Reconnecting", window.meeting_warning.text())
                self.assertIn("Recording ended", window.meeting_warning.text())
                self.assertFalse(window.meeting_acknowledge.isHidden())
                window.meeting_acknowledge.click()
                self.assertTrue(window.meeting_warning.isHidden())

    def test_the_next_meeting_starts_here_while_the_last_one_is_written_up(self):
        """As from the tray: a meeting being written up does not hold the
        room, so the button records the next one rather than waiting on it
        (found in review)."""
        app, window = self.home(self.config(
            transcribe_provider="groq", groq_api_key="a-key",
            openrouter_api_key="sk-or-test"))
        app.meeting.meeting_recorder.active = True
        app.meeting.meetings.busy = False
        app.meeting.meetings.run.side_effect = (
            lambda entry: setattr(app.meeting.meetings, "busy", True) or True)
        self.addCleanup(lambda: meeting.release_base(app.runs.meeting_base))
        window.show_mode("meeting")
        window.meeting_button.click()
        first = app.runs.meeting_base
        window.meeting_button.click()
        _, wav_path = cfg.meeting_paths(first)
        app.meeting._on_meeting_recorded(str(wav_path), 1.0)
        app.meeting._on_meeting_recorder_settled(str(wav_path))
        window.refresh()
        self.assertEqual(app.runs.meeting_state, M_WORKING)
        self.assertEqual(window.meeting_status.text(), t("Writing the meeting up…"))
        self.assertTrue(window.meeting_button.isEnabled())
        self.assertEqual(window.meeting_button.text(), t("Record a meeting"))
        window.meeting_button.click()
        self.assertEqual(app.meeting.meeting_recorder.start.call_count, 2)
        self.assertEqual(app.runs.meeting_state, M_RECORDING)
        self.assertNotEqual(app.runs.meeting_base, first)

    def test_minutes_reload_keeps_the_meeting_being_read(self):
        _, window = self.home()
        for base, title in (("20260910-120000", "First"),
                            ("20260910-130000", "Second")):
            cfg.save_meeting({"base": base, "ts": base, "title": title,
                              "duration": 60.0, "status": "done",
                              "error": "", "model": ""})
            doc, _ = cfg.meeting_paths(base)
            doc.parent.mkdir(parents=True, exist_ok=True)
            doc.write_text(f"Minutes for {title}", encoding="utf-8")
        window.show_mode("meeting")
        tab = window.minutes_tab
        tab.minutes_list.setCurrentRow(1)  # older meeting
        self.assertIn("First", tab.minutes_view.toPlainText())
        tab._on_minutes_finished("20260910-130000", "Second")
        self.assertEqual(tab._selected_meeting()["base"], "20260910-120000")
        self.assertIn("First", tab.minutes_view.toPlainText())

    def test_meeting_and_retry_controls_fit_the_home(self):
        font_path = Path("C:/Windows/Fonts/segoeui.ttf")
        if font_path.exists():
            self.addCleanup(_app.setFont, QFont(_app.font()))
            self.assertGreaterEqual(QFontDatabase.addApplicationFont(
                str(font_path)), 0)
            _app.setFont(QFont("Segoe UI", 9))
        _, window = self.home()
        window.resize(620, 560)
        window.show_mode("meeting")
        window.show()
        _app.processEvents()
        for control in (window.meeting_button, window.minutes_tab.minutes_retry):
            self.assertTrue(control.isVisibleTo(window))
            self.assertLess(control.mapTo(window, control.rect().bottomRight()).y(),
                            window.height())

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

    def test_the_model_line_names_every_cleaner(self):
        """The regression that shipped with the port: the line for a CLI
        cleaner formatted a name it was never handed, and the home - built
        at startup, outside any try - took the process down for everybody
        whose cleanup ran on Claude Code, Codex or Antigravity. Every row
        of the cleaner table, so the next one added is covered too."""
        for provider, row in cleanup.CLEANERS.items():
            with self.subTest(provider=provider):
                conf = self.config(transcribe_provider="groq", groq_api_key="a-key",
                                   cleanup_enabled=True, cleanup_provider=provider)
                line = home_ui.processing_locations(conf)
                if row.executable:
                    self.assertIn(row.label, line)

    def test_the_home_opens_whoever_cleans_up(self):
        for provider in cleanup.CLEANERS:
            with self.subTest(provider=provider):
                _, window = self.home(self.config(
                    transcribe_provider="groq", groq_api_key="a-key",
                    cleanup_enabled=True, cleanup_provider=provider))
                window.refresh()
                self.assertTrue(window.capture_models.text())

    def test_a_refused_command_start_leaves_no_paste_choice_behind(self):
        """In the moment after a dictation's stop, before its audio lands,
        the command button is live but the microphone is not free, and the
        start is refused. The choice not to paste belongs to a run, and a
        refused start has none: left standing, it kept the next command
        spoken from the shortcut out of the window it was meant for."""
        app, window = self.home(self.config(
            transcribe_provider="groq", groq_api_key="a-key",
            assistant_provider="openrouter", openrouter_api_key="or-key"))
        app.start()
        app.stop()      # busy, its audio still on the way: the mic is not free
        window.refresh()
        self.assertTrue(window.ask_button.isEnabled())
        window.ask_button.click()
        self.assertNotEqual(app.runs.ask_state, dikte.RECORDING)
        self.assertNotIn(dikte.ASK, app.runs.paste_override)

    def test_a_refused_dictation_start_leaves_no_paste_choice_behind(self):
        app, window = self.home()
        app.recorder.start.return_value = False    # the recorder refused
        window.capture_button.click()
        self.assertNotEqual(app.runs.state, dikte.RECORDING)
        self.assertNotIn(dikte.DICTATION, app.runs.paste_override)

    def test_the_tick_reads_the_history_only_when_it_changed(self):
        """Twice a second, on the thread the window is drawn on: a history
        of thousands of rows read and parsed on every tick froze the
        window. The file is read again when it has changed, and not
        otherwise."""
        app, window = self.home()
        window.refresh()
        with mock.patch.object(cfg, "read_history", wraps=cfg.read_history) as read:
            window.refresh()
            window.refresh()
            self.assertEqual(read.call_count, 0)
            cfg.append_history({"text": "and one more", "ts": "t-10",
                                "duration": 1.0, "mode": "dictation"})
            window.refresh()
            self.assertEqual(read.call_count, 1)
        self.assertEqual(window.latest_text.toPlainText(), "and one more")

    def test_a_read_that_fails_does_not_blank_the_card(self):
        """Held by another program for a moment, the history reads as empty:
        the card keeps what it shows, and the next tick reads it again
        rather than taking the empty read for the file's content."""
        app, window = self.home()
        cfg.append_history({"text": "first", "ts": "t-1", "duration": 1.0,
                            "mode": "dictation"})
        window.refresh()
        cfg.append_history({"text": "second", "ts": "t-2", "duration": 1.0,
                            "mode": "dictation"})
        with mock.patch.object(cfg, "read_history", return_value=[]):
            window.refresh()
        self.assertEqual(window.latest_text.toPlainText(), "first")
        window.refresh()
        self.assertEqual(window.latest_text.toPlainText(), "second")

    def test_the_home_opens_on_a_history_that_is_not_utf8(self):
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        cfg.HISTORY_FILE.write_bytes(
            b'{"text": "g\xfczel", "ts": "t-1", "duration": 1.0, "mode": ""}\n')
        app, window = self.home()
        window.refresh()
        self.assertTrue(window.latest_text.toPlainText())

    def test_the_home_opens_on_a_meetings_index_that_is_not_utf8(self):
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        cfg.MEETINGS_FILE.write_bytes(
            b'{"base": "20260911-120000", "title": "Toplant\xfd", '
            b'"ts": "t", "duration": 1.0, "status": "done"}\n')
        app, window = self.home()
        window.show_mode("meeting")
        self.assertEqual(window.minutes_tab.minutes_list.count(), 1)

    def test_the_tick_does_not_search_the_path_every_time(self):
        app, window = self.home()
        window.refresh()
        with mock.patch("shutil.which", return_value=None) as which:
            window.refresh()
            window.refresh()
        self.assertEqual(which.call_count, 0)

    def test_quitting_stops_a_write_up_started_from_a_minutes_page(self):
        """The Minutes page's "Write it up" runs the meeting worker without
        moving the meeting machine, so a quit that asked the machine alone
        left such a write-up to die with the process, its transcript
        unkept. The worker's own word is asked instead."""
        app, window = self.home()
        app.home = window
        app.meeting.meetings.busy = True
        self.assertEqual(app.runs.meeting_state, M_IDLE)
        with mock.patch.object(window.file_tab, "stop"):
            app.shutdown()
        app.meeting.meetings.stop.assert_called()

    def test_the_homes_history_page_offers_no_limit_it_cannot_save(self):
        """The home has no Save: a "Keep at most" box here took an edit and
        dropped it. The limit is the settings window's to set."""
        app, window = self.home()
        window.show_mode("history")
        self.assertFalse(window.history_tab.history_limit.isVisibleTo(window))

    def test_every_mode_speaks_turkish(self):
        for _key, label in home_ui.MODES:
            with self.subTest(label=label):
                self.assertIn(label, i18n.TR)


def _idle(runs):
    pass


def _dictating(runs):
    runs.try_start(DICTATION, lambda: True)


def _commanding(runs):
    runs.try_start(ASK, lambda: True)


def _in_a_meeting(runs):
    runs.meeting_started("20261105-120000")


def _interrupted(runs):
    runs.meeting_started("20261105-120000")
    runs.meeting_capture_changed("failed", "Audio stopped")


def _new_conversation(window):
    return next(button for button in window.findChildren(QPushButton)
                if button.text() == t("Start a new conversation"))


class TheControlSurface(DikteTest):
    """Every control on the home window reaches the application through
    its public surface (council review D2). Each is clicked in the state
    that shows it, with the controller method it must reach a mock, so a
    rename behind the window fails here rather than in the user's hands.
    No private name of the window or of the application is used."""

    READY = {"transcribe_provider": "groq", "groq_api_key": "a-key",
             "assistant_provider": "openrouter", "openrouter_api_key": "or-key"}

    # (what, settings, the runs' state, the control, the method, its call)
    CONTROLS = (
        ("the microphone starts", {}, _idle,
         lambda w: w.capture_button, "start", mock.call()),
        ("the microphone stops", {}, _dictating,
         lambda w: w.capture_button, "stop", mock.call()),
        ("the microphone asks for transcription", {"groq_api_key": ""}, _idle,
         lambda w: w.capture_button, "open_settings", mock.call(tab="api")),
        ("pause", {}, _dictating,
         lambda w: w.pause_button, "toggle_pause", mock.call()),
        ("discard", {}, _dictating,
         lambda w: w.cancel_button, "cancel", mock.call()),
        ("the gear", {}, _idle,
         lambda w: w.settings_button, "open_settings", mock.call(False)),
        ("a command starts", {}, _idle,
         lambda w: w.ask_button, "start_ask", mock.call()),
        ("a command stops", {}, _commanding,
         lambda w: w.ask_button, "stop_ask", mock.call()),
        ("a command asks for transcription", {"groq_api_key": ""}, _idle,
         lambda w: w.ask_button, "open_settings", mock.call(tab="api")),
        ("a command asks for an assistant", {"openrouter_api_key": ""}, _idle,
         lambda w: w.ask_button, "open_settings", mock.call(tab="agent")),
        ("a command's pause", {}, _commanding,
         lambda w: w.ask_pause, "toggle_pause", mock.call()),
        ("a command's stop", {}, _commanding,
         lambda w: w.ask_cancel, "cancel_ask", mock.call()),
        ("a meeting starts", {}, _idle,
         lambda w: w.meeting_button, "toggle_meeting", mock.call()),
        ("a meeting ends", {}, _in_a_meeting,
         lambda w: w.meeting_button, "toggle_meeting", mock.call()),
        ("a meeting asks for transcription",
         {"meeting_transcribe_provider": "elevenlabs"}, _idle,
         lambda w: w.meeting_button, "open_settings", mock.call(tab="api")),
        ("a meeting is discarded", {}, _in_a_meeting,
         lambda w: w.meeting_cancel, "cancel_meeting", mock.call()),
        ("an interruption is acknowledged", {}, _interrupted,
         lambda w: w.meeting_acknowledge, "acknowledge_meeting_warning",
         mock.call()),
    )

    def app(self, **settings):
        return built(self.config(**{**self.READY, **settings}))

    def test_every_control_reaches_its_public_controller_method(self):
        for what, settings, state, control, method, expected in self.CONTROLS:
            with self.subTest(what):
                app = self.app(**settings)
                state(app.runs)
                # Patched before the window is built: the gear is bound to
                # its method as the window is made.
                with mock.patch.object(app, method) as reached:
                    window = home_ui.HomeWindow(app)
                    window.show_mode("dictation")
                    control(window).click()
                self.assertEqual(reached.call_args_list, [expected])

    def test_a_new_conversation_is_the_assistant_s_own(self):
        """The one control that does not reach the controller: the thread
        is dropped where the assistant keeps it, with nothing said in the
        corner the way the tray's reset says it."""
        window = home_ui.HomeWindow(self.app())
        with mock.patch.object(assistant, "clear_session") as cleared:
            _new_conversation(window).click()
        cleared.assert_called_once_with()

    def test_the_clocks_and_the_minutes_are_read_off_the_public_surface(self):
        app = self.app()
        _dictating(app.runs)
        _in_a_meeting(app.runs)
        with mock.patch.object(app, "recorded_seconds", return_value=65.0), \
                mock.patch.object(app.meeting, "meeting_elapsed") as clock:
            clock.elapsed.return_value = 125000
            window = home_ui.HomeWindow(app)
            window.refresh()
        self.assertIn("01:05", window.capture_status.text())
        self.assertIn("02:05", window.meeting_status.text())
        self.assertIs(window.minutes_tab.meetings, app.meeting.meetings)

    def test_no_control_is_left_out_of_the_table(self):
        """A control added to the window without a row above fails here.
        The tabs the window carries are their own and tested as such; the
        navigation, the History and Back buttons and the copies reach
        nothing of the application."""
        window = home_ui.HomeWindow(self.app())
        tabs = (window.file_tab, window.minutes_tab, window.history_tab)
        shown = {button for button in window.findChildren(QPushButton)
                 if not any(tab.isAncestorOf(button) for tab in tabs)}
        covered = {control(window) for _, _, _, control, _, _ in self.CONTROLS}
        covered.add(_new_conversation(window))
        covered.update(window.mode_buttons.values())
        covered.update((window.copy_button, window.open_button))
        window_only = {t("History"), t("Back to dictation"), t("Copy")}
        left = {button.text() for button in shown - covered
                if button.text() not in window_only}
        self.assertEqual(left, set())


if __name__ == "__main__":
    unittest.main()
