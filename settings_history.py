"""The History tab: what was dictated, and how much of it is kept."""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMenu, QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

import config as cfg
import worker
from i18n import t
from settings_widgets import Tab


class HistoryTab(Tab):
    retry_requested = pyqtSignal(dict)

    def __init__(self, conf):
        super().__init__(conf)
        layout = QVBoxLayout(self)
        self.history = QListWidget()
        self.history.setWordWrap(True)
        self.history.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.history.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.history.customContextMenuRequested.connect(self._history_menu)
        self.history.itemSelectionChanged.connect(self._update_retry)
        delete_key = QShortcut(QKeySequence.StandardKey.Delete, self.history)
        delete_key.setContext(Qt.ShortcutContext.WidgetShortcut)
        delete_key.activated.connect(self._delete_history)
        layout.addWidget(self.history, 1)
        self.history_empty = QLabel(t("Your dictations and assistant replies will appear here."))
        self.history_empty.setWordWrap(True)
        layout.addWidget(self.history_empty)

        self.history_limit = QSpinBox()
        self.history_limit.setRange(0, 10000)
        self.history_limit.setSpecialValueText(t("no limit"))
        self.history_limit.setSuffix(t(" entries"))
        self.history_limit.setToolTip(t(
            "Once the history passes this many entries, the oldest one is dropped "
            "every time a new one arrives. Set it to 0 to keep everything."
        ))
        # In a box of its own, so a copy of this tab in a window with no
        # Save can leave the setting out.
        self.limit_box = QWidget()
        limit_row = QHBoxLayout(self.limit_box)
        limit_row.setContentsMargins(0, 0, 0, 0)
        limit_row.addWidget(QLabel(t("Keep at most")))
        limit_row.addWidget(self.history_limit)
        limit_row.addStretch(1)
        layout.addWidget(self.limit_box)

        copy = QPushButton(t("Copy selected to clipboard"))
        copy.clicked.connect(self._copy_history)
        self.retry_history = QPushButton(t("Retry"))
        self.retry_history.setToolTip(t("Retry the saved recording and copy the text to the clipboard."))
        self.retry_history.setEnabled(False)
        self.retry_history.clicked.connect(self._retry_history)
        delete = QPushButton(t("Delete selected"))
        delete.clicked.connect(self._delete_history)
        clear = QPushButton(t("Clear history"))
        clear.clicked.connect(self._clear_history)
        reload_ = QPushButton(t("Reload"))
        reload_.clicked.connect(self.reload)
        row = QHBoxLayout()
        row.addWidget(copy)
        row.addWidget(self.retry_history)
        row.addWidget(delete)
        row.addStretch(1)
        row.addWidget(clear)
        row.addWidget(reload_)
        layout.addLayout(row)

    def load(self):
        self.history_limit.setValue(max(0, int(self.conf["history_limit"])))
        self.reload()

    def entered(self):
        return {"history_limit": self.history_limit.value()}

    def reload(self):
        self.history.clear()
        for row in reversed(cfg.read_history(self.conf["history_limit"])):
            text = ((row.get("error") if row.get("failed") else row.get("text")) or "").replace("\n", " ")
            preview = text[:110] + ("…" if len(text) > 110 else "")
            header = t("{ts}  ({duration} s)",
                       ts=row.get("ts", ""), duration=row.get("duration", 0))
            if row.get("mode") == "ask":
                # The text of an answer says nothing about what was asked, and
                # out of that context half of them read like non sequiturs.
                asked = (row.get("question") or row.get("raw") or "").replace("\n", " ")
                header += t("  ·  asked assistant: {question}",
                            question=asked[:60] + ("…" if len(asked) > 60 else ""))
            elif row.get("failed"):
                header += t("  ·  transcription failed")
            item = QListWidgetItem(f"{header}\n{preview}")
            item.setData(Qt.ItemDataRole.UserRole, row)
            if row.get("failed"):
                item.setToolTip(row.get("audio") or "")
            self.history.addItem(item)
        self.history_empty.setVisible(not self.history.count())
        self._update_retry()

    def _retryable_rows(self):
        return [row for row in self._selected_rows()
                if row.get("failed") and worker.is_kept_recording(row.get("audio"))]

    def _update_retry(self):
        self.retry_history.setEnabled(bool(self._retryable_rows()))

    def _retry_history(self):
        for row in self._retryable_rows():
            self.retry_requested.emit(row)

    def _selected_rows(self):
        """Selected entries, newest first, the order they are listed in."""
        items = sorted(self.history.selectedItems(), key=self.history.row)
        return [item.data(Qt.ItemDataRole.UserRole) for item in items]

    def _copy_history(self):
        rows = self._selected_rows()
        if rows:
            QGuiApplication.clipboard().setText(
                "\n\n".join(row.get("text", "") for row in rows)
            )

    def _delete_history(self):
        rows = self._selected_rows()
        if not rows:
            return
        # One entry goes without asking; a multi-selection is easy to make by
        # accident, and there is no undo.
        if len(rows) > 1 and not self._confirm(
            t("Delete the {count} selected entries?", count=len(rows))
        ):
            return
        self._rewrite_history(lambda: cfg.delete_history(rows))

    def _clear_history(self):
        if not self.history.count():
            return
        if not self._confirm(t("Delete the whole history? This cannot be undone.")):
            return
        self._rewrite_history(cfg.clear_history)

    def _confirm(self, question, title=None):
        answer = QMessageBox.question(
            self, title or t("History"), question,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _rewrite_history(self, action):
        try:
            action()
        except OSError as exc:
            QMessageBox.warning(self, t("History"), t("Failed: {error}", error=exc))
        self.reload()

    def _history_menu(self, pos):
        item = self.history.itemAt(pos)
        if item is not None and not item.isSelected():
            self.history.setCurrentItem(item)
        menu = QMenu(self)
        copy = menu.addAction(t("Copy selected to clipboard"))
        retry = menu.addAction(t("Retry"))
        retry.setEnabled(bool(self._retryable_rows()))
        delete = menu.addAction(t("Delete selected"))
        menu.addSeparator()
        clear = menu.addAction(t("Clear history"))
        has_selection = bool(self.history.selectedItems())
        copy.setEnabled(has_selection)
        delete.setEnabled(has_selection)
        clear.setEnabled(self.history.count() > 0)
        chosen = menu.exec(self.history.viewport().mapToGlobal(pos))
        if chosen is copy:
            self._copy_history()
        elif chosen is retry:
            self._retry_history()
        elif chosen is delete:
            self._delete_history()
        elif chosen is clear:
            self._clear_history()
