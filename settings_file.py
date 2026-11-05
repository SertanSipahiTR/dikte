"""The Audio file tab: a recording that already exists, transcribed with
the same models, and its transcript or subtitles saved."""

import os

from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (
    QCheckBox, QFileDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
    QVBoxLayout,
)

import api
import filetranscribe
from filetranscribe import FileTranscriber
from i18n import t
from settings_widgets import Tab

AUDIO_FILTER = ("*.mp3 *.wav *.m4a *.ogg *.opus *.flac *.aac *.wma "
                "*.mp4 *.mkv *.webm *.mov *.avi")


class FileTab(Tab):

    def __init__(self, conf):
        super().__init__(conf)
        self.transcriber = FileTranscriber(conf, self)
        self.file_path = ""
        self.file_segments = []
        layout = QVBoxLayout(self)
        intro = QLabel(t("Transcribe an existing audio or video file with the same models."))
        intro.setWordWrap(True)
        layout.addWidget(intro)

        pick = QPushButton(t("Choose file…"))
        pick.clicked.connect(self._choose)
        self.file_label = QLabel(t("No file selected"))
        self.file_label.setWordWrap(True)
        row = QHBoxLayout()
        row.addWidget(pick)
        row.addWidget(self.file_label, 1)
        layout.addLayout(row)

        self.file_timestamps = QCheckBox(t("Add timestamps"))
        self.file_timestamps.setToolTip(
            t("Prefixes every segment with [mm:ss]. Uses the selected file model "
              "when the provider supports timestamps.")
        )
        layout.addWidget(self.file_timestamps)

        self.file_speakers = QCheckBox(t("Tell the speakers apart"))
        self.file_speakers.setToolTip(t(
            "Labels voices as Speaker 1, Speaker 2… Available only for models "
            "known to label speakers. Labels may change in long recordings."))
        layout.addWidget(self.file_speakers)

        self.file_cleanup = QCheckBox(t("Run the cleanup model afterwards"))
        self.file_cleanup.setToolTip(
            t("With its own rules, under Cleanup rules: written for subtitles, so "
              "the lines keep their place and nothing is shortened.")
        )
        layout.addWidget(self.file_cleanup)

        self.file_run = QPushButton(t("Transcribe"))
        self.file_run.clicked.connect(self._run)
        self.file_stop = QPushButton(t("Stop"))
        self.file_stop.clicked.connect(self._halt)
        self.file_stop.setEnabled(False)
        run_row = QHBoxLayout()
        run_row.addWidget(self.file_run)
        run_row.addWidget(self.file_stop)
        run_row.addStretch(1)
        layout.addLayout(run_row)

        self.file_status = QLabel("")
        self.file_status.setWordWrap(True)
        layout.addWidget(self.file_status)

        self.file_output = QPlainTextEdit()
        self.file_output.setPlaceholderText("…")
        layout.addWidget(self.file_output, 1)

        copy = QPushButton(t("Copy"))
        copy.clicked.connect(
            lambda: QGuiApplication.clipboard().setText(self.file_output.toPlainText())
        )
        save = QPushButton(t("Save as .txt"))
        save.clicked.connect(self._save_text)
        self.file_save_srt = QPushButton(t("Save as .srt"))
        self.file_save_srt.setToolTip(
            t("Subtitles, timed from the segments. Needs the timestamps option.")
        )
        self.file_save_srt.setEnabled(False)
        self.file_save_srt.clicked.connect(self._save_subtitles)
        out_row = QHBoxLayout()
        out_row.addWidget(copy)
        out_row.addWidget(save)
        out_row.addWidget(self.file_save_srt)
        out_row.addStretch(1)
        layout.addLayout(out_row)

        self.transcriber.progress.connect(self._on_progress)
        self.transcriber.finished.connect(self._on_finished)
        self.transcriber.failed.connect(self._on_failed)
        # The two switches are kept without the Save button, so ticking one
        # is a save; load() fills them in with the signal held, so that
        # filling the boxes in is not taken for the user ticking them.
        self.file_timestamps.toggled.connect(self.remember)
        self.file_cleanup.toggled.connect(self.remember)
        self.file_speakers.toggled.connect(self.remember)

    def load(self):
        self.sync()
        self.file_path = ""

    def sync(self):
        """The switches as the saved settings have them, the chosen file left
        alone: a Save elsewhere may have moved files to a provider that tells
        the speakers apart, or away from one."""
        conf = self.conf
        with QSignalBlocker(self.file_timestamps), QSignalBlocker(self.file_cleanup), \
                QSignalBlocker(self.file_speakers):
            self.file_timestamps.setChecked(conf["file_timestamps"])
            self.file_cleanup.setChecked(conf["file_cleanup"])
            self.file_speakers.setChecked(conf["file_speakers"])
        self.file_speakers.setVisible(bool(api.diarize_model(conf.meeting_target())))

    def entered(self):
        return {
            "file_timestamps": self.file_timestamps.isChecked(),
            "file_cleanup": self.file_cleanup.isChecked(),
            "file_speakers": self.file_speakers.isChecked(),
        }

    def stop(self):
        """A transcription running on its thread, told to stop."""
        self.transcriber.stop()

    def _choose(self):
        start = self.conf["file_last_dir"] or os.path.expanduser("~")
        path, _ = QFileDialog.getOpenFileName(
            self, t("Select an audio file"), start,
            f"{t('Audio and video files')} ({AUDIO_FILTER});;{t('All files')} (*)",
        )
        if not path:
            return
        self.file_path = path
        self.file_label.setText(os.path.basename(path))
        self.conf["file_last_dir"] = os.path.dirname(path)
        self.remember()

    def remember(self):
        """Keep this tab's choices without waiting for the Save button.

        The two switches and the folder belong to the run rather than to the
        form: what was ticked before Transcribe is what the next file wants
        too, and Save is at the far end of a window opened to transcribe one
        file. Everything else on the tab is a button, so there is nothing here
        an unsaved form could be caught by.
        """
        # Merged the way Save merges: only these keys over the file as it
        # stands, so a setting changed outside the window survives them.
        self.conf.merge({"file_timestamps": self.file_timestamps.isChecked(),
                         "file_cleanup": self.file_cleanup.isChecked(),
                         "file_speakers": self.file_speakers.isChecked(),
                         "file_last_dir": self.conf["file_last_dir"]}, {})
        self.conf.save()

    def _run(self):
        if not getattr(self, "file_path", "") or self.transcriber.busy:
            return
        self.file_output.clear()
        self.file_segments = []
        self.file_save_srt.setEnabled(False)
        self.file_run.setEnabled(False)
        self.file_stop.setEnabled(True)
        self.transcriber.start(
            self.file_path,
            self.file_timestamps.isChecked(),
            self.file_cleanup.isChecked(),
            self.file_speakers.isChecked(),
        )

    def _halt(self):
        # The button goes dead here rather than when the run comes back, so a
        # second press cannot land while the first one is still travelling.
        self.file_stop.setEnabled(False)
        self.file_status.setText(t("Stopping…"))
        self.transcriber.stop()

    def _on_progress(self, message):
        self.file_status.setText(message)
        if message == t("Stopped."):
            self._idle()

    def _on_finished(self, text, segments):
        self.file_output.setPlainText(text)
        self.file_segments = segments
        self.file_save_srt.setEnabled(bool(segments))
        self.file_status.setText(t("Done: {chars} characters.", chars=len(text)))
        self._idle()

    def _on_failed(self, error):
        self.file_status.setText(t("Failed: {error}", error=error))
        self._idle()

    def _idle(self):
        self.file_run.setEnabled(True)
        self.file_stop.setEnabled(False)

    def _save_text(self):
        self._write(self.file_output.toPlainText(), ".txt",
                    f"{t('Text files')} (*.txt)")

    def _save_subtitles(self):
        srt = filetranscribe.to_srt(self.file_output.toPlainText(),
                                    getattr(self, "file_segments", []))
        if not srt:
            self.file_status.setText(t("No timestamped lines to turn into subtitles."))
            return
        self._write(srt, ".srt", f"{t('Subtitle files')} (*.srt)")

    def _write(self, text, suffix, file_filter):
        if not text:
            return
        base = os.path.splitext(os.path.basename(getattr(self, "file_path", "")))[0]
        start = os.path.join(self.conf["file_last_dir"] or os.path.expanduser("~"),
                             f"{base or 'transcript'}{suffix}")
        path, _ = QFileDialog.getSaveFileName(
            self, t("Save transcript"), start, file_filter
        )
        if not path:
            return
        if not path.lower().endswith(suffix):
            path += suffix
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            self.file_status.setText(t("Saved: {path}", path=path))
        except OSError as exc:
            self.file_status.setText(t("Failed: {error}", error=exc))
