"""The Minutes tab: every meeting recorded, and what became of it."""

import threading

from PyQt6.QtCore import QObject, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QGuiApplication
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox,
    QPlainTextEdit, QPushButton, QVBoxLayout,
)

import config as cfg
import meeting
import outlook
from i18n import t
from settings_widgets import Tab

MEETING_STATUS = {
    "recorded": "waiting to be written up",
    "transcribed": "transcript ready, minutes missing",
    "failed": "failed",
}


class _Drafts(QObject):
    """The mail draft on its way, if one is: one at a time, or a second click
    while Outlook is slow to answer opens a second draft. Kept here, not on
    a tab: the settings window is made anew each time it opens, and the
    answer goes to whichever tab is open by then."""

    # What became of it, said from the thread Outlook was asked on.
    mailed = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.pending = False


DRAFTS = _Drafts()


class MinutesTab(Tab):
    def __init__(self, conf, meetings=None):
        """`meetings` is the pipeline that writes them up, whose progress
        lands here; None where the window is opened without one."""
        super().__init__(conf)
        self.meetings = meetings
        layout = QVBoxLayout(self)

        self.minutes_list = QListWidget()
        self.minutes_list.setWordWrap(True)
        self.minutes_list.setMaximumHeight(118)
        self.minutes_list.currentItemChanged.connect(self._show_minutes)
        layout.addWidget(self.minutes_list)

        self.minutes_empty = QLabel(t("No meetings yet. Record one to see its minutes here."))
        self.minutes_empty.setWordWrap(True)
        layout.addWidget(self.minutes_empty)

        self.minutes_status = QLabel("")
        self.minutes_status.setWordWrap(True)
        layout.addWidget(self.minutes_status)

        self.minutes_warning = QLabel("")
        self.minutes_warning.setTextFormat(Qt.TextFormat.PlainText)
        self.minutes_warning.setWordWrap(True)
        warning_font = self.minutes_warning.font()
        warning_font.setBold(True)
        self.minutes_warning.setFont(warning_font)
        self.minutes_warning.hide()
        layout.addWidget(self.minutes_warning)

        copy = QPushButton(t("Copy"))
        copy.clicked.connect(
            lambda: QGuiApplication.clipboard().setText(self.minutes_view.toPlainText())
        )
        self.minutes_retry = QPushButton(t("Write it up"))
        self.minutes_retry.clicked.connect(self._retry_minutes)
        self.minutes_retry.setEnabled(False)
        self.minutes_mail = QPushButton(t("Draft a mail"))
        self.minutes_mail.setToolTip(t(
            "The summary, the decisions and the actions as a new mail in "
            "Outlook, to the people invited. It is only opened, never sent."))
        self.minutes_mail.clicked.connect(self._mail_minutes)
        self.minutes_mail.setEnabled(False)
        DRAFTS.mailed.connect(self._mailed)
        folder = QPushButton(t("Open the folder"))
        folder.clicked.connect(
            lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(cfg.MEETINGS_DIR))
            )
        )
        delete = QPushButton(t("Delete selected"))
        delete.clicked.connect(self._delete_minutes)
        reload_ = QPushButton(t("Reload"))
        reload_.clicked.connect(self._load_minutes)
        row = QHBoxLayout()
        row.addWidget(copy)
        row.addWidget(self.minutes_retry)
        row.addWidget(self.minutes_mail)
        row.addStretch(1)
        row.addWidget(folder)
        row.addWidget(delete)
        row.addWidget(reload_)
        layout.addLayout(row)

        self.minutes_view = QPlainTextEdit()
        self.minutes_view.setReadOnly(True)
        self.minutes_view.setPlaceholderText(t("Pick a meeting to read it."))
        layout.addWidget(self.minutes_view, 1)

        if self.meetings is not None:
            self.meetings.progress.connect(self._on_minutes_progress)
            self.meetings.finished.connect(self._on_minutes_finished)
            self.meetings.failed.connect(self._on_minutes_failed)

    def load(self):
        self._load_minutes()

    def entered(self):
        """Nothing here is a setting: the tab reads the index and acts on it."""
        return {}

    def _load_minutes(self, preferred_base=None):
        selected = self._selected_meeting()
        selected_base = selected.get("base") if selected else None
        self.minutes_list.blockSignals(True)
        self.minutes_list.clear()
        for row in reversed(cfg.read_meetings()):
            title = row.get("title") or t("Meeting")
            head = f"{row.get('ts', '')}  ·  {meeting.length_label(row.get('duration', 0))}"
            state = MEETING_STATUS.get(row.get("status", ""), "")
            if state:
                head += "  ·  " + t(state)
            recording_state = meeting.recording_label(row)
            if recording_state:
                head += "  ·  " + recording_state
            item = QListWidgetItem(f"{head}\n{title}")
            item.setToolTip(meeting.recording_notice(row))
            item.setData(Qt.ItemDataRole.UserRole, row)
            self.minutes_list.addItem(item)
        count = self.minutes_list.count()
        self.minutes_list.setVisible(bool(count))
        self.minutes_list.setMaximumHeight(min(118, max(46, 48 * count)))
        self.minutes_empty.setVisible(not count)
        target = selected_base or preferred_base
        chosen = 0 if count else -1
        if target:
            for index in range(self.minutes_list.count()):
                if self.minutes_list.item(index).data(
                        Qt.ItemDataRole.UserRole).get("base") == target:
                    chosen = index
                    break
        self.minutes_list.setCurrentRow(chosen)
        self.minutes_list.blockSignals(False)
        self._show_minutes()

    def _selected_meeting(self):
        item = self.minutes_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _show_minutes(self, *_):
        row = self._selected_meeting()
        notice = meeting.recording_notice(row or {})
        self.minutes_warning.setText(notice)
        self.minutes_warning.setVisible(bool(notice))
        self._enable_mail()
        if not row:
            self.minutes_view.clear()
            self.minutes_retry.setEnabled(False)
            return
        doc_path, _wav = cfg.meeting_paths(row["base"])
        try:
            self.minutes_view.setPlainText(doc_path.read_text(encoding="utf-8"))
        except OSError:
            self.minutes_view.setPlainText(
                row.get("error") or t("Nothing has been written yet.")
            )
        busy = self.meetings is not None and self.meetings.busy
        self.minutes_retry.setEnabled(
            self.meetings is not None and not busy and row.get("status") != "done"
        )

    def _retry_minutes(self):
        row = self._selected_meeting()
        if not row or self.meetings is None or self.meetings.busy:
            return
        # A row that already has its transcript resumes from there; only a run
        # that never got that far goes back to the audio.
        self.meetings.run(row)
        self.minutes_retry.setEnabled(False)
        self.minutes_status.setText(t("Working…"))

    def _mail_minutes(self):
        row = self._selected_meeting()
        if not row:
            return
        doc_path, _wav = cfg.meeting_paths(row["base"])
        try:
            parts = meeting.mail_draft(row, doc_path.read_text(encoding="utf-8"))
        except OSError:
            if row.get("status") == "done":
                self.minutes_status.setText(
                    t("The minutes file is missing: {path}", path=doc_path))
                return
            parts = None
        if parts is None:
            self.minutes_status.setText(t("No minutes have been written for it yet."))
            return
        DRAFTS.pending = True
        self.minutes_mail.setEnabled(False)
        self.minutes_status.setText(t("Opening a draft in Outlook…"))

        def draft():
            # Off the window's thread: Outlook can take seconds to answer,
            # and COM is joined for this thread alone.
            try:
                outlook.draft_mail(*parts)
                said = t("A draft is open in Outlook.")
            except outlook.Unavailable as exc:
                said = str(exc)
            except Exception as exc:
                # draft_mail says every failure as Unavailable; one that got
                # past it is said all the same, or the button stays off.
                said = t("Outlook did not make the draft: {error}", error=exc)
            DRAFTS.mailed.emit(said)

        threading.Thread(target=draft, daemon=True).start()

    def _mailed(self, said):
        """Outlook answered, with a draft or without one: the next may go."""
        DRAFTS.pending = False
        self.minutes_status.setText(said)
        self._enable_mail()

    def _enable_mail(self):
        # Only minutes that are written can go, and only one draft at a time.
        row = self._selected_meeting()
        self.minutes_mail.setEnabled(bool(row) and row.get("status") == "done"
                                     and not DRAFTS.pending)

    def _delete_minutes(self):
        row = self._selected_meeting()
        if not row:
            return
        if self.meetings is not None and self.meetings.running_base == row["base"]:
            QMessageBox.information(self, t("Minutes"),
                                    t("This one is being written up right now."))
            return
        if not self._confirm(
            t("Delete this meeting, its minutes and its recording?"), t("Minutes")
        ):
            return
        try:
            cfg.delete_meetings([row["base"]])
        except OSError as exc:
            QMessageBox.warning(self, t("Minutes"), t("Failed: {error}", error=exc))
        self._load_minutes()

    def _on_minutes_progress(self, _base, message):
        self.minutes_status.setText(message)

    def _on_minutes_finished(self, _base, title):
        self.minutes_status.setText(t("Done: {title}", title=title))
        self._load_minutes(preferred_base=_base)

    def _on_minutes_failed(self, _base, error):
        self.minutes_status.setText(t("Failed: {error}", error=error))
        self._load_minutes(preferred_base=_base)

    def _confirm(self, question, title):
        answer = QMessageBox.question(
            self, title, question,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes
