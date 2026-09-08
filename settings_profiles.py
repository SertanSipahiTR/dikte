"""The Profiles tab: what changes when the dictation is for one application
rather than another."""

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

import focus
import paste
from i18n import t
from settings_widgets import Tab

# One column per field of a profile, in the order they are shown.
COLUMNS = ("match", "language", "paste_shortcut", "rules")
HEADERS = ("Application", "Language", "Paste key", "Extra cleanup rules")


class ProfilesTab(Tab):

    def __init__(self, conf):
        super().__init__(conf)
        layout = QVBoxLayout(self)
        intro = QLabel(t(
            "A dictation is for one application, and some want it another "
            "way: the chat informal and in Turkish, the editor with its "
            "English terms left alone, the terminal pasting with another key. "
            "The first row whose pattern fits the focused application when "
            "the recording starts is the profile; a field left empty keeps "
            "the general setting. The pattern is the program's file name, "
            "with or without .exe, and * stands for anything: “code”, "
            "“*teams*”."
        ))
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels([t(header) for header in HEADERS])
        self.table.horizontalHeader().setSectionResizeMode(
            len(COLUMNS) - 1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        layout.addWidget(self.table, 1)

        add = QPushButton(t("Add"))
        add.clicked.connect(self.add_row)
        remove = QPushButton(t("Remove selected"))
        remove.clicked.connect(self._remove)
        buttons = QHBoxLayout()
        buttons.addWidget(add)
        buttons.addWidget(remove)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        # Nobody knows their programs' file names by heart: switch to the
        # one you mean and back, and this says what it was. Dikte's own
        # window, which has focus while this is read, is left out.
        self.focused = QLabel(t(
            "Switch to the application you mean and back: its name appears here."))
        self.focused.setWordWrap(True)
        layout.addWidget(self.focused)
        self.watch = QTimer(self)
        self.watch.setInterval(1000)
        self.watch.timeout.connect(self._tick)
        self.watch.start()

    def load(self):
        self.table.setRowCount(0)
        for row in self.conf["profiles"] or ():
            if isinstance(row, dict):
                self.set_row(self.add_row(), row)

    def entered(self):
        rows = [self.row(index) for index in range(self.table.rowCount())]
        return {"profiles": [row for row in rows if row["match"]]}

    def stop(self):
        self.watch.stop()

    def add_row(self):
        index = self.table.rowCount()
        self.table.insertRow(index)
        for column in range(len(COLUMNS)):
            self.table.setItem(index, column, QTableWidgetItem(""))
        return index

    def set_row(self, index, values):
        for column, key in enumerate(COLUMNS):
            self.table.item(index, column).setText(str(values.get(key) or ""))

    def row(self, index):
        """One row as the profile it stores: the pattern as typed, the
        language and the key in the lower case the rest of the program
        reads them in."""
        def cell(column):
            item = self.table.item(index, column)
            return (item.text() if item else "").strip()

        key = cell(2).lower()
        return {"match": cell(0), "language": cell(1).lower(),
                # Held to the same keys the general setting offers: a key
                # that would press nothing is no key.
                "paste_shortcut": key if paste.valid_shortcut(key) else "",
                "rules": cell(3)}

    def _remove(self):
        rows = sorted({index.row() for index in self.table.selectedIndexes()},
                      reverse=True)
        for index in rows:
            self.table.removeRow(index)

    def _tick(self):
        name = focus.application()
        if name and name not in focus.OURS:
            self.focused.setText(t("Focused a moment ago: {name}", name=name))
