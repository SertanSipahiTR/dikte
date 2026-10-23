"""Retry a failed dictation without losing its audio or answering another run.

All recordings, history and settings live under DikteTest's throwaway home.
The provider and clipboard are fakes; no key, device or desktop is touched.
"""

import contextlib
import io
import os
from pathlib import Path
import threading
import time
from unittest import mock

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

import api
import config as cfg
import paste
import settings_history
import worker
from tests.support import DikteTest, make_wav, speech


_app = QApplication.instance() or QApplication([])


class HistoryRetry(DikteTest):
    def setUp(self):
        super().setUp()
        self.conf = self.config(
            openai_api_key="sk-test", cleanup_enabled=False,
            spoken_punctuation=False, filter_hallucinations=False,
            auto_paste=True, keep_audio=False,
        )
        self.rms = [0.0005] * 40 + [0.2] * 20
        self.wav = make_wav(self.path("clip.wav"), speech(2.0))

    def signals(self, pipeline):
        events = {}
        for name in ("finished", "failed", "cancelled", "stage",
                     "retry_finished", "retry_failed", "retry_cancelled",
                     "retry_stage"):
            events[name] = []
            getattr(pipeline, name).connect(
                lambda *args, name=name: events[name].append(args),
                Qt.ConnectionType.DirectConnection,
            )
        return events

    def run_work(self, retry=None, error=None, pipeline=None, ask=False,
                 copy_error=None):
        pipeline = pipeline or worker.Pipeline(self.conf)
        events = self.signals(pipeline)
        path = retry["audio"] if retry is not None else self.wav
        # Empty levels are what History has: retry must not classify the
        # recording as silence merely because the original meter is gone.
        levels = [] if retry is not None else self.rms
        with contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(api, "transcribe", side_effect=error,
                                  return_value="Book a table for Friday.") as transcribe, \
                mock.patch.object(paste, "copy", side_effect=copy_error) as copy, \
                mock.patch.object(paste, "press") as press, \
                mock.patch.object(paste, "restore") as restore, \
                mock.patch.object(paste, "read_clipboard", return_value=None):
            pipeline._work(path, 2.0, levels, ask, retry=retry)
        return events, transcribe, copy, press, restore

    def failed_row(self):
        events, transcribe, _, press, _ = self.run_work(
            error=api.ApiError("rejected key", 401))
        self.assertEqual(transcribe.call_count, 1)
        self.assertEqual(len(events["failed"]), 1)
        self.assertEqual(events["retry_failed"], [])
        press.assert_not_called()
        row, = cfg.read_history()
        return row

    def kept_row(self, name="kept.wav"):
        path = make_wav(cfg.RECORDINGS_DIR / name, speech(2.0))
        row = {"ts": "2026-10-21 12:34:56", "duration": 2.0,
               "failed": True, "error": "rejected key", "audio": path,
               "raw": "", "text": "", "mode": ""}
        cfg.append_history(row)
        return row

    def assert_no_ordinary_signals(self, events):
        for name in ("finished", "failed", "cancelled", "stage"):
            self.assertEqual(events[name], [], name)

    def test_failed_dictation_records_the_only_copy_for_retry(self):
        row = self.failed_row()
        self.assertTrue(row["failed"])
        self.assertEqual(row["error"], "rejected key")
        self.assertEqual(row["duration"], 2.0)
        self.assertEqual(row["text"], "")
        self.assertTrue(worker.is_kept_recording(row["audio"]))
        self.assertFalse(Path(self.wav).exists())
        self.assertEqual(list(cfg.RECORDINGS_DIR.glob("*.wav")),
                         [Path(row["audio"])])

    def test_success_replaces_failure_and_copies_without_pasting(self):
        failed = self.failed_row()
        unrelated = {"ts": "later", "text": "Another dictation."}
        cfg.append_history(unrelated)
        events, transcribe, copy, press, restore = self.run_work(retry=failed)
        row, other = cfg.read_history()
        self.assertEqual(row["ts"], failed["ts"])
        self.assertEqual(row["text"], "Book a table for Friday.")
        self.assertFalse(row.get("failed"))
        self.assertEqual(other, unrelated)
        transcribe.assert_called_once()
        copy.assert_called_once_with("Book a table for Friday.")
        press.assert_not_called()
        restore.assert_not_called()
        self.assert_no_ordinary_signals(events)
        self.assertEqual(events["retry_finished"], [(
            "Book a table for Friday.", "Book a table for Friday.", "")])
        self.assertEqual(events["retry_failed"], [])
        self.assertTrue(events["retry_stage"])
        self.assertFalse(Path(failed["audio"]).exists())

    def test_repeat_failure_updates_the_same_row_and_preserves_audio(self):
        failed = self.failed_row()
        original_audio = Path(failed["audio"]).read_bytes()
        events, _, copy, press, _ = self.run_work(
            retry=failed, error=api.ApiError("still rejected", 401))
        row, = cfg.read_history()
        self.assertTrue(row["failed"])
        self.assertEqual(row["ts"], failed["ts"])
        self.assertEqual(row["error"], "still rejected")
        self.assertEqual(Path(row["audio"]).read_bytes(), original_audio)
        self.assertEqual(len(list(cfg.RECORDINGS_DIR.glob("*.wav"))), 1)
        copy.assert_not_called()
        press.assert_not_called()
        self.assert_no_ordinary_signals(events)
        self.assertEqual(len(events["retry_failed"]), 1)
        self.assertIn("still rejected", events["retry_failed"][0][0])

    def test_retry_with_keep_audio_keeps_its_original_name(self):
        failed = self.failed_row()
        self.conf["keep_audio"] = True
        self.run_work(retry=failed)
        self.assertEqual(list(cfg.RECORDINGS_DIR.glob("*.wav")),
                         [Path(failed["audio"])])

    def test_deleted_failure_is_not_restored_when_retry_finishes(self):
        for error in (None, api.ApiError("still rejected", 401)):
            with self.subTest(error=error):
                row = self.kept_row("deleted.wav")
                pipeline = worker.Pipeline(self.conf)

                def transcribe(*args, **kwargs):
                    cfg.delete_history([row])
                    if error is not None:
                        raise error
                    return "Book a table for Friday."

                with contextlib.redirect_stderr(io.StringIO()), \
                        mock.patch.object(api, "transcribe", side_effect=transcribe), \
                        mock.patch.object(paste, "copy"), \
                        mock.patch.object(paste, "press") as press, \
                        mock.patch.object(paste, "read_clipboard", return_value=None):
                    pipeline._work(row["audio"], 2.0, [], False, retry=row)
                self.assertEqual(cfg.read_history(), [])
                press.assert_not_called()
                if error is not None:
                    self.assertTrue(Path(row["audio"]).is_file())

    def test_deleted_row_and_stop_after_replacement_keep_the_only_audio(self):
        row = self.kept_row()
        original_audio = Path(row["audio"]).read_bytes()
        pipeline = worker.Pipeline(self.conf)
        replace = cfg.replace_history

        def delete_and_stop(old, new):
            cfg.delete_history([old])
            result = replace(old, new)
            self.assertIsNone(result)
            pipeline.cancel()
            return result

        with mock.patch.object(cfg, "replace_history", side_effect=delete_and_stop):
            events, _, copy, press, _ = self.run_work(retry=row, pipeline=pipeline)
        self.assertEqual(cfg.read_history(), [])
        self.assertEqual(Path(row["audio"]).read_bytes(), original_audio)
        copy.assert_not_called()
        press.assert_not_called()
        self.assert_no_ordinary_signals(events)
        self.assertEqual(events["retry_cancelled"], [()])
        self.assertEqual(events["retry_failed"], [])
        self.assertEqual(events["retry_finished"], [])

    def test_deleted_row_and_clipboard_failure_keep_the_only_audio(self):
        row = self.kept_row()
        original_audio = Path(row["audio"]).read_bytes()
        replace = cfg.replace_history

        def delete_before_replace(old, new):
            cfg.delete_history([old])
            return replace(old, new)

        with mock.patch.object(cfg, "replace_history", side_effect=delete_before_replace):
            events, _, copy, press, _ = self.run_work(
                retry=row, copy_error=paste.PasteError("clipboard unavailable"))
        self.assertEqual(cfg.read_history(), [])
        self.assertEqual(Path(row["audio"]).read_bytes(), original_audio)
        copy.assert_called_once()
        press.assert_not_called()
        self.assert_no_ordinary_signals(events)
        self.assertEqual(len(events["retry_failed"]), 1)
        self.assertIn("clipboard unavailable", events["retry_failed"][0][0])
        self.assertEqual(events["retry_finished"], [])

    def test_cancelled_retry_keeps_failure_and_its_recording(self):
        failed = self.failed_row()
        pipeline = worker.Pipeline(self.conf)
        pipeline._stop.set()
        events, transcribe, copy, press, _ = self.run_work(
            retry=failed, pipeline=pipeline)
        self.assertEqual(cfg.read_history(), [failed])
        self.assertTrue(Path(failed["audio"]).is_file())
        transcribe.assert_not_called()
        copy.assert_not_called()
        press.assert_not_called()
        self.assert_no_ordinary_signals(events)
        self.assertEqual(events["retry_cancelled"], [()])

    def test_cancel_during_transient_retry_wait_preserves_the_saved_failure(self):
        failed = self.kept_row()
        original_audio = Path(failed["audio"]).read_bytes()
        pipeline = worker.Pipeline(self.conf)
        with mock.patch.object(
                pipeline._stop, "wait",
                side_effect=lambda seconds: pipeline._stop.set() or True) as wait:
            events, transcribe, copy, press, _ = self.run_work(
                retry=failed, pipeline=pipeline,
                error=api.ApiError("rate limited", 429))
        wait.assert_called_once()
        transcribe.assert_called_once()
        self.assertEqual(cfg.read_history(), [failed])
        self.assertEqual(Path(failed["audio"]).read_bytes(), original_audio)
        copy.assert_not_called()
        press.assert_not_called()
        self.assert_no_ordinary_signals(events)
        self.assertEqual(events["retry_cancelled"], [()])
        self.assertEqual(events["retry_failed"], [])
        self.assertEqual(events["retry_finished"], [])

    def test_cancel_while_waiting_for_other_pipeline_clipboard_prevents_copy(self):
        row = self.kept_row()
        pipeline = worker.Pipeline(self.conf)
        events = self.signals(pipeline)
        with mock.patch.object(api, "transcribe",
                               return_value="Book a table for Friday."), \
                mock.patch.object(paste, "copy") as copy, \
                mock.patch.object(paste, "press") as press, \
                mock.patch.object(paste, "read_clipboard", return_value=None):
            # Another pipeline owns the clipboard. This retry passes its first
            # stop gate, then waits until that pipeline has finished pasting.
            worker._paste_lock.acquire()
            try:
                self.assertTrue(pipeline.run(row["audio"], 2.0, retry=row))
                deadline = time.monotonic() + 5
                while not pipeline._effects_lock.locked() \
                        and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(pipeline._effects_lock.locked())
                pipeline.cancel()
            finally:
                worker._paste_lock.release()
                if pipeline._thread is not None:
                    pipeline._thread.join(5)
        self.assertFalse(pipeline.busy)
        copy.assert_not_called()
        press.assert_not_called()
        self.assert_no_ordinary_signals(events)
        self.assertEqual(events["retry_cancelled"], [()])
        self.assertEqual(events["retry_failed"], [])
        self.assertEqual(events["retry_finished"], [])

    def test_failed_assistant_command_does_not_offer_history_retry(self):
        events, _, _, _, _ = self.run_work(
            error=api.ApiError("rejected key", 401), ask=True)
        self.assertEqual(cfg.read_history(), [])
        self.assertEqual(len(events["failed"]), 1)
        self.assertEqual(len(list(cfg.RECORDINGS_DIR.glob("*.wav"))), 1)

    def test_clipboard_failure_does_not_add_a_failed_row_after_success(self):
        self.run_work(copy_error=paste.PasteError("clipboard unavailable"))
        row, = cfg.read_history()
        self.assertEqual(row["text"], "Book a table for Friday.")
        self.assertFalse(row.get("failed"))

    def test_only_existing_wavs_directly_inside_recordings_are_accepted(self):
        row = self.kept_row()
        self.assertTrue(worker.is_kept_recording(row["audio"]))
        invalid = [
            str(cfg.RECORDINGS_DIR / "missing.wav"),
            self.wav,
            make_wav(cfg.RECORDINGS_DIR / "nested" / "clip.wav", speech(0.1)),
            make_wav(cfg.RECORDINGS_DIR / "clip.txt", speech(0.1)),
            str(cfg.RECORDINGS_DIR),
            "",
        ]
        pipeline = worker.Pipeline(self.conf)
        with mock.patch.object(api, "transcribe") as transcribe:
            for path in invalid:
                with self.subTest(path=path):
                    self.assertFalse(worker.is_kept_recording(path))
                    refused = dict(row, audio=path)
                    self.assertFalse(pipeline.run(path, 2.0, retry=refused))
            transcribe.assert_not_called()
        self.assertEqual(cfg.read_history(), [row])
        self.assertTrue(Path(self.wav).exists())

    def test_duplicate_paths_are_refused_while_queued_and_running(self):
        row = self.kept_row()
        alias = os.path.join(str(cfg.RECORDINGS_DIR), ".", "kept.wav")
        pipeline = worker.Pipeline(self.conf)
        first_entered, first_release = threading.Event(), threading.Event()
        retry_entered, retry_release = threading.Event(), threading.Event()

        def transcribe(target, path, **kwargs):
            if path == self.wav:
                first_entered.set()
                first_release.wait(5)
            else:
                retry_entered.set()
                retry_release.wait(5)
            return "Book a table for Friday."

        with mock.patch.object(api, "transcribe", side_effect=transcribe), \
                mock.patch.object(paste, "copy"), \
                mock.patch.object(paste, "press"), \
                mock.patch.object(paste, "restore"), \
                mock.patch.object(paste, "read_clipboard", return_value=None):
            try:
                pipeline.run(self.wav, 2.0, self.rms)
                self.assertTrue(first_entered.wait(5))
                self.assertTrue(pipeline.run(row["audio"], 2.0, retry=row))
                self.assertFalse(pipeline.run(alias, 2.0,
                                              retry=dict(row, audio=alias)))
                first_release.set()
                self.assertTrue(retry_entered.wait(5))
                self.assertFalse(pipeline.run(alias, 2.0,
                                              retry=dict(row, audio=alias)))
            finally:
                first_release.set()
                retry_release.set()
                if pipeline._thread is not None:
                    pipeline._thread.join(5)
        self.assertFalse(pipeline.busy)
        self.assertEqual(len(cfg.read_history()), 2)

    def test_queued_retry_uses_the_settings_and_row_snapshot_at_submission(self):
        row = self.kept_row()
        pipeline = worker.Pipeline(self.conf)
        # Hold the queue before its drain starts, so the edit deterministically
        # lands between submission and the provider call.
        pipeline._draining = True
        self.conf["language"] = "tr"
        self.assertTrue(pipeline.run(row["audio"], 2.0, retry=row))
        self.conf["language"] = "de"
        row["ts"] = "edited after submission"
        with mock.patch.object(api, "transcribe",
                               return_value="Book a table for Friday.") as transcribe, \
                mock.patch.object(paste, "copy"), \
                mock.patch.object(paste, "press") as press, \
                mock.patch.object(paste, "restore"), \
                mock.patch.object(paste, "read_clipboard", return_value=None):
            pipeline._drain()
        self.assertEqual(transcribe.call_args.kwargs["language"], "tr")
        saved, = cfg.read_history()
        self.assertEqual(saved["ts"], "2026-10-21 12:34:56")
        press.assert_not_called()


class HistoryRetryUi(DikteTest):
    def setUp(self):
        super().setUp()
        self.conf = self.config()
        self.kept = make_wav(cfg.RECORDINGS_DIR / "kept.wav", speech(0.1))

    def tab(self, rows):
        for row in rows:
            cfg.append_history(row)
        tab = settings_history.HistoryTab(self.conf)
        self.addCleanup(tab.close)
        tab.load()
        return tab

    def test_retry_is_available_only_for_selected_failed_kept_recordings(self):
        valid = {"ts": "valid", "failed": True, "audio": self.kept,
                 "error": "server unavailable", "text": ""}
        missing = dict(valid, ts="missing", audio=str(cfg.RECORDINGS_DIR / "gone.wav"))
        outside = dict(valid, ts="outside", audio=make_wav(
            self.path("outside.wav"), speech(0.1)))
        success = {"ts": "success", "text": "Already transcribed.",
                   "audio": self.kept}
        tab = self.tab([valid, missing, outside, success])
        self.assertFalse(tab.retry_history.isEnabled())
        emitted = []
        tab.retry_requested.connect(emitted.append)
        for index in (0, 1, 2):
            tab.history.setCurrentRow(index)
            self.assertFalse(tab.retry_history.isEnabled())
        tab.history.setCurrentRow(3)
        self.assertTrue(tab.retry_history.isEnabled())
        tab.retry_history.click()
        self.assertEqual(emitted, [valid])

    def test_mixed_selection_emits_only_retryable_rows_in_display_order(self):
        first = {"ts": "first", "failed": True, "audio": self.kept,
                 "error": "failed", "text": ""}
        second = dict(first, ts="second", audio=make_wav(
            cfg.RECORDINGS_DIR / "second.wav", speech(0.1)))
        success = {"ts": "success", "text": "Already transcribed."}
        tab = self.tab([first, success, second])
        for index in range(tab.history.count()):
            tab.history.item(index).setSelected(True)
        emitted = []
        tab.retry_requested.connect(emitted.append)
        self.assertTrue(tab.retry_history.isEnabled())
        tab.retry_history.click()
        self.assertEqual(emitted, [second, first])

    def test_recording_removed_after_selection_is_not_emitted(self):
        row = {"ts": "valid", "failed": True, "audio": self.kept,
               "error": "failed", "text": ""}
        tab = self.tab([row])
        tab.history.setCurrentRow(0)
        self.assertTrue(tab.retry_history.isEnabled())
        Path(self.kept).unlink()
        emitted = []
        tab.retry_requested.connect(emitted.append)
        tab.retry_history.click()
        self.assertEqual(emitted, [])
