"""The adopted features keep this fork's startup, history and CLI contracts."""

import contextlib
import io
import json
from unittest import mock

from PyQt6.QtWidgets import QApplication

import cli
import config as cfg
import dikte
import home_ui
from tests.support import DikteTest
from tests.test_dikte import built


class HistoryReplacement(DikteTest):
    def test_replacing_a_failed_row_preserves_other_rows_as_bytes(self):
        failed = {"failed": True, "audio": "kept.wav", "error": "offline"}
        cfg.append_history(failed)
        raw = b'{"text":"a torn \xff letter"}\n'
        with open(cfg.HISTORY_FILE, "ab") as stream:
            stream.write(raw)
        result = {"text": "Recovered words", "failed": False}
        self.assertEqual(cfg.replace_history(failed, result), result)
        self.assertTrue(cfg.HISTORY_FILE.read_bytes().endswith(raw))
        self.assertEqual(cfg.read_history()[0], result)

    def test_a_deleted_row_is_not_recreated_by_a_late_retry(self):
        row = {"failed": True, "audio": "kept.wav"}
        cfg.append_history(row)
        cfg.delete_history([row])
        self.assertIsNone(cfg.replace_history(row, {"text": "late"}))
        self.assertEqual(cfg.read_history(), [])

    def test_file_speakers_do_not_add_unrelated_meeting_names(self):
        conf = self.config(meeting_self_name="Unrelated Person",
                           meeting_other_name="Somebody Else")
        prompt = conf.cleanup_prompt(with_speakers=True, subtitles=True,
                                     participants=False)
        self.assertNotIn("Unrelated Person", prompt)
        self.assertIn("Unrelated Person", conf.cleanup_prompt(with_speakers=True))


class StartupChoices(DikteTest):
    def startup(self, autostart, enabled, tray=True, held=True):
        conf = self.config(start_in_tray=enabled, transcribe_provider="groq",
                           groq_api_key="synthetic")
        with mock.patch.object(dikte.ipc, "claim_single_instance",
                               return_value=mock.Mock(held=held)), \
                mock.patch.object(dikte.ipc, "send") as send, \
                mock.patch.object(dikte, "install_excepthook"), \
                mock.patch.object(dikte, "install_signal_handlers"), \
                mock.patch.object(dikte, "QApplication"), \
                mock.patch.object(dikte, "QLocalServer"), \
                mock.patch.object(dikte, "build_parts"), \
                mock.patch.object(dikte, "Dikte") as controller, \
                mock.patch.object(dikte.ggml, "sweep"), \
                mock.patch.object(dikte.cfg, "Config", return_value=conf), \
                mock.patch.object(dikte.QSystemTrayIcon, "isSystemTrayAvailable",
                                  return_value=tray), \
                mock.patch.object(home_ui, "HomeWindow") as home:
            controller.return_value.conf = conf
            dikte.run_app(["--autostart"] if autostart else [])
        return home.return_value, send

    def test_login_opens_the_window_by_default(self):
        self.assertFalse(cfg.DEFAULTS["start_in_tray"])
        home, _ = self.startup(True, False)
        home.show.assert_called_once()

    def test_only_login_can_honour_the_opt_in_tray_setting(self):
        home, _ = self.startup(True, True)
        home.show.assert_not_called()
        home, _ = self.startup(False, True)
        home.show.assert_called_once()

    def test_without_a_tray_the_window_remains_reachable(self):
        home, _ = self.startup(True, True, tray=False)
        home.show.assert_called_once()

    def test_second_autostart_does_not_raise_an_existing_window(self):
        _, send = self.startup(True, True, held=False)
        send.assert_not_called()
        _, send = self.startup(False, True, held=False)
        send.assert_called_once_with("home")


class ControllerIntegration(DikteTest):
    def test_retry_result_does_not_finish_an_ordinary_dictation(self):
        controller = built(self.config(transcribe_provider="groq"))
        controller.start()
        controller.stop()
        controller._on_recorded("ordinary.wav", 2, [0.1])
        pending = list(controller.runs.queued)
        controller._on_retry_finished("retry raw", "retry text", "")
        self.assertEqual(controller.runs.queued, pending)
        self.assertEqual(controller.runs.transcripts_pending, 1)
        controller._on_finished("ordinary raw", "ordinary text", "")
        self.assertEqual(controller.runs.transcripts_pending, 0)

    def test_failure_rows_do_not_blank_the_latest_successful_text(self):
        controller = built(self.config(transcribe_provider="groq"))
        window = home_ui.HomeWindow(controller)
        self.addCleanup(window.close)
        cfg.append_history({"text": "keep this", "ts": "first"})
        cfg.append_history({"failed": True, "text": "", "error": "offline"})
        window.refresh_results()
        self.assertEqual(window.latest_text.toPlainText(), "keep this")

    def test_completed_jobs_do_not_beep_into_a_new_recording(self):
        controller = built(self.config(transcribe_provider="groq", audio_cues=True))
        controller.meeting.meeting_recorder.active = False
        with mock.patch.object(controller.cues, "play") as play:
            controller.start()
            play.assert_called_once_with("start")
            controller._cue("done")
            play.assert_called_once_with("start")
            controller.runs.meeting_started("20260801-100000")
            controller._cue("start")
            play.assert_called_once_with("start")

    def test_pending_cues_are_cancelled_before_meeting_capture(self):
        controller = built(self.config(transcribe_provider="groq",
                                       groq_api_key="synthetic",
                                       cleanup_provider="openrouter",
                                       openrouter_api_key="synthetic"))
        order = []
        with mock.patch.object(controller.cues, "cancel",
                               side_effect=lambda: order.append("cancel")), \
                mock.patch.object(controller.meeting.meeting_recorder, "start",
                                  side_effect=lambda *_: order.append("capture") or True):
            controller.start_meeting()
        self.assertEqual(order[:2], ["cancel", "capture"])

    def test_finishing_capture_suppresses_cues(self):
        controller = built(self.config(audio_cues=True))
        controller.meeting._meeting_finishing = True
        with mock.patch.object(controller.cues, "play") as play:
            controller._cue("done")
        play.assert_not_called()

    def test_reopening_home_preserves_a_maximized_window(self):
        controller = built(self.config())
        window = home_ui.HomeWindow(controller)
        self.addCleanup(window.close)
        controller.home = window
        window.showMaximized()
        controller.open_home()
        self.assertTrue(window.isMaximized())


class FileCommandCleanup(DikteTest):
    def run_file(self, error="", output=False):
        source = self.path("source.wav")
        source.write_bytes(b"synthetic")
        args = ["transcribe", str(source), "--json", "--speakers"]
        destination = self.path("partial.txt")
        if output:
            args += ["--out", str(destination)]
        worker = mock.Mock(error=error)
        with mock.patch.object(cli.filetranscribe, "FileTranscriber", return_value=worker), \
                mock.patch.object(cli, "_headless", return_value={
                    "text": "first completed chunk", "segments": []}), \
                contextlib.redirect_stdout(io.StringIO()) as stream:
            code = cli.cmd_transcribe(cli.build_parser().parse_args(args))
        worker.wait.assert_called_once_with(10)
        return code, json.loads(stream.getvalue()), destination

    def test_late_error_keeps_partial_output_and_a_failure_exit_code(self):
        code, reply, destination = self.run_file("temporary failure", output=True)
        self.assertEqual(code, 1)
        self.assertFalse(reply["ok"])
        self.assertTrue(reply["partial"])
        self.assertEqual(reply["text"], "first completed chunk")
        self.assertEqual(destination.read_text().strip(), reply["text"])

    def test_success_waits_for_scratch_cleanup(self):
        code, reply, _ = self.run_file()
        self.assertEqual(code, 0)
        self.assertTrue(reply["ok"])
