"""The main window: the face the application wears, ported from upstream's
v2 home (PORTS.md) onto this line's own contracts.

Upstream's home reaches into its settings window for the file, minutes and
history pages; this line's settings tabs are separate widgets, so the home
builds its own instances of them. It drives the application through the
controller it is passed - start and stop, the agent, the meeting, pause and
cancel, the runs' states and the config; PORTS.md lists every member it
uses - and reads the provider tables and the history for itself.
"""

import os
import shutil
import time

from PyQt6.QtCore import Qt, QSize, QTimer
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QButtonGroup, QDialog, QFrame, QHBoxLayout, QLabel,
    QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
    QVBoxLayout, QWidget,
)

import assistant
import cleanup
import config as cfg
import meeting
import theme
from i18n import t
from runstate import (ASK, BUSY, DICTATION, IDLE, M_RECORDING, M_WORKING,
                      RECORDING)
from settings_file import FileTab
from settings_history import HistoryTab
from settings_minutes import MinutesTab

MODES = (("dictation", "Dictation"), ("file", "File"),
         ("meeting", "Meeting"), ("ask", "Assistant"))

# The system look keeps the platform's own window, but the two pieces this
# window is about - the circular microphone and the result card - are drawn
# here in this module's own colours, or they stop being what they are: a
# square grey button and a card nobody can see.
_SYSTEM_SHEET = """
QPushButton#capture {
    background: #A5C7FA; color: #172434; border: 6px solid #EFEFEF;
    border-radius: 56px; padding: 0;
    min-width: 100px; max-width: 100px; min-height: 100px; max-height: 100px;
}
QPushButton#capture:focus { border-color: #172434; }
QFrame#result { background: #FFFFFF; border: 1px solid #B6BEC9; border-radius: 12px; }
"""


def _label(text="", name="", centered=False):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setObjectName(name)
    if centered:
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return label


def _button(text, callback, name=""):
    button = QPushButton(text)
    button.setObjectName(name)
    button.setAutoDefault(False)
    button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    button.clicked.connect(callback)
    return button


def microphone_icon(recording=False, color="#172434"):
    """A scalable microphone outline, independent of the desktop icon theme."""
    pixmap = QPixmap(80, 80)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(color), 4, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap))
    if recording:
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(26, 26, 28, 28, 3, 3)
    else:
        painter.drawRoundedRect(32, 12, 16, 36, 8, 8)
        painter.drawArc(22, 28, 36, 30, 180 * 16, 180 * 16)
        painter.drawLine(40, 58, 40, 68)
    painter.end()
    return QIcon(pixmap)


def settings_icon(color="#B2C1D1"):
    pixmap = QPixmap(48, 48)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(color), 3, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap))
    painter.translate(24, 24)
    painter.drawEllipse(-12, -12, 24, 24)
    painter.drawEllipse(-4, -4, 8, 8)
    for _ in range(8):
        painter.drawLine(0, -12, 0, -17)
        painter.rotate(45)
    painter.end()
    return QIcon(pixmap)


def _location(model, provider, kind):
    """What a row says about where its work runs: the model, and Local, API
    or the CLI's own name behind it - the name the cleaner table gives it,
    so every CLI cleaner reads the same way, the next one added included."""
    if kind == "local":
        return t("{model} (Local)", model=model)
    row = cleanup.CLEANERS.get(provider)
    if row is not None and row.executable:
        if not model:
            return t("{name} default model", name=row.label)
        return t("{model} ({name})", model=model, name=row.label)
    return t("{model} (API)", model=model)


def processing_locations(conf):
    """The line under the microphone: what hears the dictation and what
    cleans it up, and where each runs. Never a key."""
    target = conf.transcribe_target()
    if target.provider == "local":
        sound = t("{model} (Local)", model=conf["local_model"])
    else:
        sound = t("{model} (API)", model=target.model)
    if not conf["cleanup_enabled"]:
        text = t("Editing off")
    else:
        provider = cleanup.provider(conf)
        text = _location(cleanup.model(conf), provider,
                         "local" if provider == "local" else provider)
    return t("Dictation: {sound} / Cleanup: {text}", sound=sound, text=text)


def credit_line(conf):
    """This month's ElevenLabs audio as counted here, with the cap beside
    it when there is one; "" while ElevenLabs hears nothing and has heard
    nothing this month."""
    seconds = cfg.usage_seconds()
    heard_by = {conf.transcribe_target().provider, conf.meeting_provider()}
    if "elevenlabs" not in heard_by and not seconds:
        return ""
    cap = conf["elevenlabs_monthly_cap_minutes"]
    if isinstance(cap, (int, float)) and cap > 0:
        line = t("ElevenLabs this month: {used} of {cap}",
                 used=meeting.length_label(seconds), cap=meeting.length_label(cap * 60))
        if (seconds >= cap * 60 and conf.meeting_provider() == "elevenlabs"
                and not conf.meeting_capped()):
            # Past the cap, and still on ElevenLabs: not the cap failing.
            line += t(" (no custom server set up, so meetings stay on ElevenLabs)")
        return line
    return t("ElevenLabs this month: {used}", used=meeting.length_label(seconds))


class HomeWindow(QWidget):
    """Owns navigation and presentation; recording and processing stay in
    the application (the controller passed in)."""

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.conf = controller.conf
        self.mode = "dictation"
        self._last_result = None
        self._last_answer = None
        # What the history file was when the card last read it, so the tick
        # reads it again only when it has changed; and the CLIs looked for
        # on PATH, with when.
        self._history_seen = None
        self._found = {}
        self._theme_name = None
        # The platform's own palette, kept so a return to the system look
        # can put it back: theme.apply overwrites this window's palette, and
        # a stylesheet removed is not a palette restored.
        self._native_palette = self.palette()
        font = self.font()
        font.setPointSizeF(max(10.5, font.pointSizeF()))
        self.setFont(font)
        self.setObjectName("home")
        self.setWindowTitle("Dikte")
        self._apply_theme()
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 12)
        root.setSpacing(12)

        navigation = QHBoxLayout()
        navigation.setSpacing(6)
        self.mode_group = QButtonGroup(self)
        self.mode_buttons = {}
        for name, title in MODES:
            button = _button(t(title),
                             lambda checked=False, name=name: self.show_mode(name),
                             "mode")
            button.setCheckable(True)
            button.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Fixed)
            self.mode_group.addButton(button)
            navigation.addWidget(button, 1)
            self.mode_buttons[name] = button
        self.settings_button = _button("", controller.open_settings, "settings")
        self.settings_button.setIcon(settings_icon())
        self.settings_button.setIconSize(QSize(20, 20))
        self.settings_button.setFixedSize(34, 34)
        self.settings_button.setToolTip(t("Settings"))
        navigation.addWidget(self.settings_button)
        root.addLayout(navigation)

        self.pages = QStackedWidget()
        root.addWidget(self.pages, 1)
        self.mode_pages = {
            "dictation": self._scrolled(self._capture_page()),
            "file": self._scrolled(self._file_page()),
            "meeting": self._scrolled(self._meeting_page()),
            "ask": self._scrolled(self._assistant_page()),
            "history": self._scrolled(self._history_page()),
        }
        for page in self.mode_pages.values():
            self.pages.addWidget(page)
        self.footer = _label("", "footer", True)
        root.addWidget(self.footer)

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.resize(620, 560)
        screen = self.screen()
        if screen:
            room = screen.availableGeometry()
            self.resize(min(620, room.width() - 40), min(560, room.height() - 80))
        self.setMinimumSize(420, 360)
        self.show_mode("dictation")
        self.refresh_results()

    # ---- the pages -------------------------------------------------------

    @staticmethod
    def _scrolled(page):
        page.setMaximumWidth(680)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(page)
        return area

    def _capture_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 10, 0, 0)
        layout.setSpacing(8)
        self.capture_status = _label("", "heading", True)
        layout.addWidget(self.capture_status)
        self.capture_button = _button("", self._capture, "capture")
        self._retune_icons()
        self.capture_button.setIcon(self._mic_icon)
        self.capture_button.setIconSize(QSize(44, 44))
        self.capture_button.setFixedSize(112, 112)
        layout.addWidget(self.capture_button, 0, Qt.AlignmentFlag.AlignHCenter)
        self.capture_shortcut = _label("", "muted", True)
        layout.addWidget(self.capture_shortcut)
        self.capture_models = _label("", "models", True)
        layout.addWidget(self.capture_models)
        controls = QHBoxLayout()
        controls.addStretch()
        self.pause_button = _button(t("Pause the recording"), self._pause)
        self.cancel_button = _button(t("Discard the recording"), self._cancel_capture)
        controls.addWidget(self.pause_button)
        controls.addWidget(self.cancel_button)
        controls.addStretch()
        layout.addLayout(controls)
        self.capture_error = _label()
        layout.addWidget(self.capture_error)
        card = QFrame()
        card.setObjectName("result")
        content = QVBoxLayout(card)
        content.setContentsMargins(18, 12, 18, 12)
        top = QHBoxLayout()
        top.addWidget(_label(t("Latest text")))
        top.addStretch(1)
        top.addWidget(_button(t("History"), lambda: self.show_mode("history")))
        content.addLayout(top)
        self.latest_text = QPlainTextEdit()
        self.latest_text.setReadOnly(True)
        self.latest_text.setAccessibleName(t("Latest text"))
        self.latest_text.setPlaceholderText(
            t("Your first transcript will appear here."))
        self.latest_text.setMinimumHeight(84)
        self.latest_text.setMaximumHeight(100)
        content.addWidget(self.latest_text)
        self.latest_warning = _label()
        content.addWidget(self.latest_warning)
        actions = QHBoxLayout()
        self.latest_time = _label("", "muted")
        actions.addWidget(self.latest_time, 1)
        self.copy_button = _button(
            t("Copy"),
            lambda: QApplication.clipboard().setText(self.latest_text.toPlainText()))
        self.open_button = _button(
            t("Open text"),
            lambda: self._open_text(self.latest_text.toPlainText()))
        actions.addWidget(self.copy_button)
        actions.addWidget(self.open_button)
        content.addLayout(actions)
        layout.addWidget(card)
        layout.addStretch(1)
        return page

    def _file_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        # The settings window's own file tab, carried whole: pick a file,
        # the same models, the same subtitles (PORTS.md - the tab is a
        # widget of its own here, not a page reached into through another
        # window).
        self.file_tab = FileTab(self.conf)
        self.file_tab.load()
        layout.addWidget(self.file_tab, 1)
        return page

    def _meeting_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.meeting_status = _label("", "heading")
        layout.addWidget(self.meeting_status)
        self.meeting_hint = _label("", "muted")
        layout.addWidget(self.meeting_hint)
        self.meeting_warning = _label("", "warning")
        warning_font = self.meeting_warning.font()
        warning_font.setBold(True)
        self.meeting_warning.setFont(warning_font)
        layout.addWidget(self.meeting_warning)
        self.meeting_acknowledge = _button(
            t("Acknowledge"), self._acknowledge_meeting_warning)
        layout.addWidget(self.meeting_acknowledge)
        actions = QVBoxLayout()
        self.meeting_button = _button(t("Record a meeting"), self._meeting, "primary")
        self.meeting_cancel = _button(t("Discard the meeting"), self._cancel_meeting)
        actions.addWidget(self.meeting_button)
        actions.addWidget(self.meeting_cancel)
        layout.addLayout(actions)
        layout.addWidget(_label(t("Minutes")))
        # The settings window's own minutes tab, carried whole.
        self.minutes_tab = MinutesTab(self.conf, self.controller.meeting.meetings)
        self.minutes_tab.load()
        self.minutes_tab.setMinimumHeight(245)
        layout.addWidget(self.minutes_tab, 1)
        return page

    def _assistant_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.ask_status = _label("", "heading")
        layout.addWidget(self.ask_status)
        self.ask_scope = _label("", "muted")
        layout.addWidget(self.ask_scope)
        actions = QHBoxLayout()
        self.ask_button = _button("", self._ask, "primary")
        actions.addWidget(self.ask_button)
        actions.addWidget(_button(t("Start a new conversation"),
                                  self._new_conversation))
        actions.addStretch()
        layout.addLayout(actions)
        self.ask_pause = _button(t("Pause the recording"), self._pause)
        layout.addWidget(self.ask_pause)
        self.ask_cancel = _button(t("Stop"), self._cancel_ask)
        layout.addWidget(self.ask_cancel)
        self.ask_error = _label()
        layout.addWidget(self.ask_error)
        self.ask_output = QPlainTextEdit()
        self.ask_output.setReadOnly(True)
        self.ask_output.setAccessibleName(t("Assistant reply"))
        self.ask_output.setPlaceholderText(
            t("The assistant's reply will appear here."))
        self.ask_output.setMinimumHeight(160)
        layout.addWidget(self.ask_output, 1)
        layout.addWidget(_button(
            t("Copy"),
            lambda: QApplication.clipboard().setText(self.ask_output.toPlainText())))
        return page

    def _history_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(_button(t("Back to dictation"),
                                 lambda: self.show_mode("dictation")))
        # The settings window's own history tab, carried whole.
        self.history_tab = HistoryTab(self.conf)
        self.history_tab.load()
        # The limit is a setting, and this window has no Save: a box here
        # took an edit and dropped it. The settings window keeps it.
        self.history_tab.limit_box.hide()
        layout.addWidget(self.history_tab, 1)
        self.history_tab.history.itemDoubleClicked.connect(self._open_selected)
        return page

    def _open_selected(self, *_):
        rows = self.history_tab._selected_rows()
        if rows:
            self._open_text("\n\n".join(row.get("text", "") for row in rows))

    def _open_text(self, text):
        if not text:
            return
        document = QDialog(self)
        document.setWindowTitle(t("Transcript"))
        document.resize(600, 500)
        layout = QVBoxLayout(document)
        editor = QPlainTextEdit()
        editor.setReadOnly(True)
        editor.setPlainText(text)
        layout.addWidget(editor)
        layout.addWidget(_button(
            t("Copy"), lambda: QApplication.clipboard().setText(text)))
        document.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        document.show()

    # ---- navigation and refresh ------------------------------------------

    def show_mode(self, mode):
        if mode not in self.mode_pages:
            return
        self.mode = mode
        self.pages.setCurrentWidget(self.mode_pages[mode])
        self.mode_buttons["dictation" if mode == "history" else mode].setChecked(True)
        if mode == "history":
            self.history_tab.reload()
        elif mode == "meeting":
            # The minutes tab has no reload of its own; load() is its refresh.
            self.minutes_tab.load()
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self._timer.start()
        self.refresh_results()
        self.refresh()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event):
        # The application lives in the tray; closing the window puts it away
        # rather than ending anything.
        event.ignore()
        self.hide()

    def on_settings_applied(self):
        """The settings were saved: the palette may have changed, the model
        line reads the new providers, and the tabs this window carries
        learn what the Save chose - a checkbox here showing what was on
        screen instead of what is on disk decides a run against the user."""
        self._apply_theme()
        # The file tab's switches are read by the run itself, so they are
        # synced from the saved config, and the speaker switch shown or not
        # for the provider files now go to. The tab's chosen file is
        # deliberately left alone: a load() would clear it under its own
        # label.
        self.file_tab.sync()
        self.history_tab.load()
        self.refresh_results()
        self.refresh()

    def stop_work(self):
        """The job the embedded file tab started, stopped the way the
        settings window stops its own on closing: its recording kept where
        the File tab can reach it again. A write-up started from the
        minutes page runs on the application's own meeting worker, which
        the quit stops with the rest."""
        self.file_tab.stop()

    def _apply_theme(self):
        if self._theme_name != self.conf["ui_theme"]:
            self._theme_name = self.conf["ui_theme"]
            if self._theme_name == theme.SYSTEM:
                # The system look: the platform paints the window. The
                # stylesheet goes back first - a setPalette answered by a
                # stylesheet re-polish would be clobbered by it, and the
                # window would keep the theme the user just left - and then
                # the platform's own palette is put back over it.
                self.setStyleSheet(_SYSTEM_SHEET)
                self.setPalette(self._native_palette)
            else:
                theme.apply(self, self._theme_name)
            self._retune_icons()

    def _mic_glyph_color(self):
        """The colour the microphone reads in: the palette's own against
        the capture button it paints, or the dark one against the light
        blue the system look paints the button in."""
        if self._theme_name == theme.SYSTEM:
            return "#172434"
        return theme.palette(self._theme_name)["accent_text"]

    def _retune_icons(self):
        """Redraw the icons in the palette now in force. Safe before the
        pages exist: they take their icons from here when built."""
        colors = theme.palette("nord" if self._theme_name == theme.SYSTEM
                               else self._theme_name)
        glyph = self._mic_glyph_color()
        self._mic_icon = microphone_icon(color=glyph)
        self._stop_icon = microphone_icon(recording=True, color=glyph)
        if getattr(self, "settings_button", None) is not None:
            self.settings_button.setIcon(settings_icon(colors["muted"]))

    def _history_signature(self):
        try:
            found = os.stat(cfg.HISTORY_FILE)
        except OSError:
            return None
        return (found.st_mtime_ns, found.st_size)

    def _follow_history(self):
        """The card kept to the history without reading it on every tick:
        twice a second, on the thread the window is drawn on, a history of
        thousands of rows read and parsed froze the window. The file is
        read again when it has changed."""
        if self._history_signature() != self._history_seen:
            self.refresh_results()

    def refresh_results(self, *_):
        # Taken before the read: a row landing in between changes the file
        # again, and the next tick reads it.
        seen = self._history_signature()
        rows = cfg.read_history(self.conf["history_limit"])
        if not rows and seen is not None and seen[1] > 0:
            # A history that is not empty read as empty: held by another
            # program for a moment. The card keeps what it shows, and the
            # next tick reads again.
            self._history_seen = None
            return
        self._history_seen = seen
        result = next((row for row in reversed(rows)
                       if row.get("mode") != "ask" and not row.get("failed")), {})
        answer = next((row for row in reversed(rows) if row.get("mode") == "ask"), {})
        self._set_result(result, answer)

    def _set_result(self, result, answer):
        if result != self._last_result:
            self._last_result = dict(result)
            self.latest_text.setPlainText(result.get("text", ""))
            self.latest_time.setText(result.get("ts", ""))
            self.latest_warning.setText(result.get("cleanup_error", ""))
            self.latest_warning.setVisible(bool(self.latest_warning.text()))
            self.copy_button.setEnabled(bool(result.get("text")))
            self.open_button.setEnabled(bool(result.get("text")))
        if answer != self._last_answer:
            self._last_answer = dict(answer)
            self.ask_output.setPlainText(answer.get("text", ""))

    def refresh(self, *_):
        app, conf = self.controller, self.conf
        self._apply_theme()
        # The card is the window's promise - the words are here when the
        # run lands - and runs end out of band: from a shortcut, a tray
        # click, the hands-free stop. The tick follows the history, read
        # again only when the file has changed.
        self._follow_history()
        ready = conf.transcribe_ready()
        recording = app.runs.state == RECORDING
        busy = app.runs.state == BUSY
        title = t("Ready to speak") if ready else t("Set up transcription")
        if recording:
            seconds = int(app.recorded_seconds())
            title = (t("Paused") if app.runs.paused else t("Recording"))
            title += f"  {seconds // 60:02d}:{seconds % 60:02d}"
        elif busy:
            title = t("Transcribing…")
        self.capture_status.setText(title)
        action = (t("Stop and transcribe") if recording
                  else t("Start recording") if ready
                  else t("Set up transcription"))
        self.capture_button.setAccessibleName(action)
        self.capture_button.setIcon(self._stop_icon if recording else self._mic_icon)
        self.capture_button.setToolTip(action)
        recording_owner = app.runs.recorder_owner
        self.capture_button.setEnabled(recording or recording_owner is None)
        self.capture_shortcut.setText(
            " + ".join(part.strip() for part in conf["shortcut"].split("+")))
        self.pause_button.setVisible(recording)
        self.cancel_button.setVisible(recording)
        self.pause_button.setText(t("Resume the recording") if app.runs.paused
                                  else t("Pause the recording"))
        warning = ""
        if conf["cleanup_enabled"] and conf["cleanup_provider"] == "local" \
                and not conf.local_llm_ready():
            warning = t("The local editing model is missing. Set it up in "
                        "Settings; the original transcript is kept if editing "
                        "fails.")
        self.capture_error.setText(warning)
        self.capture_error.setVisible(bool(self.capture_error.text()))
        details = processing_locations(conf)
        credit = credit_line(conf)
        if credit:
            details += "\n" + credit
        self.capture_models.setText(details if self.mode == "dictation" else "")
        self.footer.setText(details)
        self.footer.setVisible(self.mode != "dictation")
        # Meetings may go to a provider of their own, which is the one that
        # has to be ready for them.
        self._refresh_meeting(conf.meeting_ready())
        self._refresh_ask(ready)

    def _refresh_meeting(self, ready):
        app = self.controller
        state = app.runs.meeting_state
        hint = t("Record your microphone and the other participants. "
                 "Use headphones.")
        title = t("Meeting")
        if state == M_RECORDING:
            seconds = int(app.meeting.meeting_elapsed.elapsed() / 1000)
            title = t("Recording") + f"  {seconds // 60:02d}:{seconds % 60:02d}"
            if app.runs.meeting_capture_state == "recovering":
                title = t("Reconnecting audio") + f"  {seconds // 60:02d}:{seconds % 60:02d}"
        elif state == M_WORKING:
            title = t("Writing the meeting up…")
        if app.runs.meeting_recording_error:
            title = t("Recording interrupted")
            if state == M_WORKING:
                hint = t("Writing up the saved part of the meeting…")
        warning = app.runs.meeting_warning
        self.meeting_warning.setMaximumWidth(max(
            1, self.mode_pages["meeting"].viewport().width()))
        show_warning = bool(warning) and (
            not app.runs.meeting_warning_acknowledged
            or app.runs.meeting_capture_state == "recovering")
        self.meeting_warning.setText(t(warning))
        self.meeting_warning.setVisible(show_warning)
        self.meeting_acknowledge.setVisible(
            show_warning and app.runs.meeting_capture_state != "recovering")
        self.meeting_status.setText(title)
        self.meeting_hint.setText(hint)
        # As in the tray: a meeting being written up does not hold the room,
        # so only a recording turns the button into "end it".
        self.meeting_button.setText(
            t("End the meeting and write it up") if state == M_RECORDING
            else t("Record a meeting") if ready
            else t("Set up transcription"))
        self.meeting_cancel.setVisible(state == M_RECORDING)

    def _acknowledge_meeting_warning(self):
        self.controller.acknowledge_meeting_warning()
        self.refresh()

    def _refresh_ask(self, ready):
        app, conf = self.controller, self.conf
        name = assistant.display_name(conf)
        provider = conf["assistant_provider"]
        directory = assistant.working_dir(conf)
        self.ask_scope.setText(
            t("{name}\nWorking directory: {directory}\nShortcut: {shortcut}",
              name=name,
              directory=(directory if assistant.executable(provider)
                         else t("Not used")),
              shortcut=(conf["assistant_shortcut"] or t("Not assigned"))))
        state = app.runs.ask_state
        self.ask_status.setText(
            t("Recording") if state == RECORDING
            else t("Working…") if state == BUSY else t("Assistant"))
        available = self._assistant_available()
        self.ask_button.setText(
            t("Stop and send command") if state == RECORDING
            else t("Set up transcription") if not ready
            else t("Record a command") if available
            else t("Set up assistant"))
        self.ask_button.setEnabled(
            state == RECORDING or (state == IDLE and not app.runs.recording))
        self.ask_pause.setVisible(state == RECORDING)
        self.ask_pause.setText(t("Resume the recording") if app.runs.paused
                               else t("Pause the recording"))
        self.ask_cancel.setVisible(state != IDLE)
        self.ask_error.setText(
            "" if available
            else t("Install the selected assistant CLI or configure its "
                   "connection in Settings."))
        self.ask_error.setVisible(bool(self.ask_error.text()))

    # How long a CLI found, or not found, on PATH is believed: the tick runs
    # twice a second, and an install noticed half a minute late is no loss.
    WHICH_FOR = 30.0

    def _on_path(self, binary):
        now = time.monotonic()
        found, when = self._found.get(binary, (False, None))
        if when is None or now - when > self.WHICH_FOR:
            found = bool(shutil.which(binary))
            self._found[binary] = (found, now)
        return found

    def _assistant_available(self):
        provider = self.conf["assistant_provider"]
        binary = assistant.executable(provider)
        if binary:
            return self._on_path(binary)
        return bool(self.conf.openrouter_key())

    # ---- the actions -------------------------------------------------

    def _capture(self):
        app = self.controller
        if app.runs.state == RECORDING:
            # Clicking Stop puts this window in front of the original
            # target, so the text lands here rather than being pasted into
            # whatever the click left under it.
            app.runs.paste_override[DICTATION] = False
            app.stop()
        elif app.runs.state != RECORDING and app.runs.recorder_owner is None:
            if not self.conf.transcribe_ready():
                app.open_settings(tab="api")
                return
            app.runs.paste_override[DICTATION] = False
            app.start()
        self.refresh()

    def _ask(self):
        app = self.controller
        if app.runs.ask_state == RECORDING:
            app.runs.paste_override[ASK] = False
            app.stop_ask()
        elif app.runs.ask_state == IDLE and not app.runs.recording:
            if not self.conf.transcribe_ready():
                app.open_settings(tab="api")
                return
            if not self._assistant_available():
                app.open_settings(tab="agent")
                return
            app.runs.paste_override[ASK] = False
            app.start_ask()
        self.refresh()

    def _pause(self):
        self.controller.toggle_pause()
        self.refresh()

    def _cancel_capture(self):
        if self.controller.runs.state == RECORDING:
            self.controller.cancel()
        self.refresh()

    def _cancel_ask(self):
        self.controller.cancel_ask()
        self.refresh()

    def _meeting(self):
        if not self.conf.meeting_ready() \
                and not self.controller.runs.meeting_recording:
            self.controller.open_settings(tab="api")
        else:
            self.controller.toggle_meeting()
        self.refresh()

    def _cancel_meeting(self):
        self.controller.cancel_meeting()
        self.refresh()

    def _new_conversation(self):
        assistant.clear_session()
