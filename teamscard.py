"""A small card in a screen corner that asks whether to record a Teams meeting.

Like the recording indicator it never takes the keyboard focus (the user is in
Teams, possibly typing), but unlike it the card has buttons, so it does accept
mouse clicks.
"""

from PyQt6.QtCore import QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

import overlay
import theme
from i18n import t
from teams import AUTO_CARD_SECONDS

WIDTH = 330
# The dictation indicator sits in the same corner; the card goes above it.
_INDICATOR = overlay.HEIGHT + overlay.GAP


class TeamsCard(QWidget):
    """Asks "record this Teams meeting?" (two buttons), or says that a
    recording started by itself (one button to cancel it, gone after
    AUTO_CARD_SECONDS).

    A click hides the card at once and emits its signal once; a click that
    arrives after the card was put away does nothing, so it can never answer
    a newer question. withdraw() puts away a question only: a recording card
    that is counting down ends on its own timer, on its cancel button, or
    with put_away() once the recording it announced is over.
    """

    record_clicked = pyqtSignal()
    skip_clicked = pyqtSignal()
    cancel_clicked = pyqtSignal()

    def __init__(self, corner, screen_name="", theme_name=theme.SYSTEM):
        super().__init__(None)
        self.corner = corner
        self.screen_name = screen_name
        self.colors = None
        self._mode = None   # None while hidden, else "ask" or "recording"

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.X11BypassWindowManagerHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedWidth(WIDTH)

        self._heading = QLabel()
        self._body = QLabel()
        self._body.setWordWrap(True)
        self._record = self._button(self._on_record)
        self._skip = self._button(self._on_skip)
        self._cancel = self._button(self._on_cancel)
        buttons = QHBoxLayout()
        for button in (self._record, self._skip, self._cancel):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)
        layout.addWidget(self._heading)
        layout.addWidget(self._body)
        layout.addLayout(buttons)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(AUTO_CARD_SECONDS * 1000)
        self._hide_timer.timeout.connect(self.put_away)

        self.set_theme(theme_name)

    def _button(self, slot):
        button = QPushButton()
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(slot)
        return button

    # ---- public API --------------------------------------------------

    def set_theme(self, name):
        """Paint in one of the ported palettes, or in the indicator's own
        colours when the name is the system look."""
        self.colors = overlay._themed_colors(name) if name != theme.SYSTEM else None
        colors = self.colors or overlay.OWN_COLORS
        self._heading.setStyleSheet(
            f"color: {colors['text'].name()}; font-weight: bold;")
        self._body.setStyleSheet(f"color: {colors['muted'].name()};")
        self.setStyleSheet(
            f"QPushButton {{ color: {colors['text'].name()};"
            f" border: 1px solid {colors['muted'].name()};"
            f" border-radius: 6px; padding: 4px 12px; background: transparent; }}"
            f"QPushButton:hover {{ border-color: {colors['accent'].name()}; }}")
        self.update()

    def ask(self, kind, title):
        """Ask whether to record. `kind` is "meeting", "call" or "unknown"
        (Teams could not be read, so there is no name to show); `title` is
        the meeting's name, empty when Teams has not named it. Replaces a
        question that is already up."""
        self._hide_timer.stop()
        if kind == "unknown":
            self._heading.setText(t("Teams"))
            self._body.setText(t("Teams is using the microphone, but the "
                                 "meeting could not be recognised. Record it?"))
        else:
            self._heading.setText(
                t("Teams call") if kind == "call" else t("Teams meeting"))
            self._body.setText((f"{title}\n" if title else "") + t(
                "Record it for the minutes? Let the participants know you "
                "are recording."))
        self._record.setText(t("Record"))
        self._skip.setText(t("Not this time"))
        self._show("ask")

    def recording(self, title):
        """Say that a recording started by itself; gone after
        AUTO_CARD_SECONDS unless it is cancelled."""
        self._heading.setText(t("Recording the Teams meeting."))
        self._body.setText(title)
        self._cancel.setText(t("Cancel the recording"))
        self._show("recording")
        self._hide_timer.start()

    def withdraw(self):
        """Put a question away (the meeting ended or the answer came from
        elsewhere). A counting-down recording card is left to its own timer."""
        if self._mode == "ask":
            self.put_away()

    def put_away(self):
        """Put the card away whatever it shows (the recording it announced
        has ended); a click that comes after it does nothing."""
        self._hide_timer.stop()
        self._mode = None
        self.hide()

    # ---- internals ---------------------------------------------------

    def _show(self, mode):
        self._mode = mode
        asking = mode == "ask"
        self._record.setVisible(asking)
        self._skip.setVisible(asking)
        self._cancel.setVisible(not asking)
        self._body.setVisible(bool(self._body.text()))
        self.adjustSize()
        self._reposition()
        self.show()

    def _answer(self, mode, signal):
        if self._mode != mode:
            return
        self.put_away()
        signal.emit()

    def _on_record(self):
        self._answer("ask", self.record_clicked)

    def _on_skip(self):
        self._answer("ask", self.skip_clicked)

    def _on_cancel(self):
        self._answer("recording", self.cancel_clicked)

    def _screen(self):
        named = next((item for item in QApplication.screens()
                      if self.screen_name and item.name() == self.screen_name),
                     None)
        return (named or QApplication.screenAt(QCursor.pos())
                or QApplication.primaryScreen())

    def _reposition(self):
        area = self._screen().availableGeometry()
        margin = overlay.MARGIN
        x = (area.left() + margin if "left" in self.corner
             else area.right() - self.width() - margin)
        y = (area.top() + margin + _INDICATOR if "top" in self.corner
             else area.bottom() - self.height() - margin - _INDICATOR)
        self.move(int(x), int(y))

    def paintEvent(self, _event):
        colors = self.colors or overlay.OWN_COLORS
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(
            QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 15, 15)
        painter.fillPath(path, colors["base"])
        painter.setPen(QPen(colors["border"], 1))
        painter.drawPath(path)
