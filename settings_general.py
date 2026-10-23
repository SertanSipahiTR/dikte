"""The General tab: the microphone, the language, pasting, the indicator
and the thresholds a recording ends on."""

from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QSpinBox,
)

import audio
import config as cfg
import theme
from i18n import t
from settings_widgets import LANGUAGES, Tab, select_data, select_device

UI_LANGUAGES = [("Automatic (system)", "auto"), ("Turkish", "tr"), ("English", "en")]
CORNERS = ["bottom-left", "bottom-right", "top-left", "top-right"]
PASTE_SHORTCUTS = ["ctrl+v", "ctrl+shift+v", "shift+insert"]


class GeneralTab(Tab):

    def __init__(self, conf):
        super().__init__(conf)
        form = QFormLayout(self)

        self.ui_language = QComboBox()
        for label, code in UI_LANGUAGES:
            self.ui_language.addItem(t(label), code)
        self.ui_language.setToolTip(
            t("Restart Dikte for the language change to reach every window.")
        )
        form.addRow(t("Interface language"), self.ui_language)

        # The palettes ported from upstream (PORTS.md); "system" is this
        # line's own default, the platform look nothing paints over.
        self.ui_theme = QComboBox()
        for name, label in theme.CHOICES:
            self.ui_theme.addItem(t(label), name)
        self.ui_theme.setToolTip(t(
            "The settings window, the main window and the recording "
            "indicator are painted in it; the system look is the "
            "platform's own."
        ))
        form.addRow(t("Theme"), self.ui_theme)

        self.start_in_tray = QCheckBox(t("Start in the tray when I log in"))
        self.start_in_tray.setToolTip(t(
            "Only affects starting at sign-in; opening Dikte normally still "
            "shows the window."
        ))
        form.addRow("", self.start_in_tray)

        self.mic = QComboBox()
        self.mic.addItem(t("Default microphone"), "")
        for name, desc in audio.list_sources():
            self.mic.addItem(desc, name)
        form.addRow(t("Microphone"), self.mic)

        self.language = QComboBox()
        for label, code in LANGUAGES:
            self.language.addItem(t(label), code)
        form.addRow(t("Speech language"), self.language)

        self.auto_paste = QCheckBox(t("Paste the text into the focused window"))
        form.addRow("", self.auto_paste)

        self.paste_shortcut = QComboBox()
        self.paste_shortcut.addItems(PASTE_SHORTCUTS)
        self.paste_shortcut.setToolTip(
            t("Terminals usually want ctrl+shift+v. Change this if pasting does nothing.")
        )
        form.addRow(t("Paste key"), self.paste_shortcut)

        self.restore_clipboard = QCheckBox(t("Restore the previous clipboard after pasting"))
        form.addRow("", self.restore_clipboard)

        self.corner = QComboBox()
        for value in CORNERS:
            self.corner.addItem(t(value), value)
        form.addRow(t("Indicator corner"), self.corner)

        # Where the mouse is, as it always was, or one screen by name: on a
        # two-monitor desk the corner of the screen being worked on is not
        # always the corner wanted.
        self.indicator_screen = QComboBox()
        self.indicator_screen.addItem(t("Where the mouse is"), "")
        for screen in QApplication.screens():
            self.indicator_screen.addItem(screen.name(), screen.name())
        form.addRow(t("Indicator screen"), self.indicator_screen)

        self.audio_cues = QCheckBox(t("Play audio cues when recording changes"))
        self.audio_cues.setToolTip(t(
            "A short pattern marks recording start, stop, completion and failure."
        ))
        form.addRow("", self.audio_cues)

        self.max_seconds = QSpinBox()
        self.max_seconds.setRange(10, 3600)
        self.max_seconds.setSuffix(t(" s"))
        form.addRow(t("Longest recording"), self.max_seconds)

        self.vad_stop_seconds = QDoubleSpinBox()
        self.vad_stop_seconds.setRange(0.0, 10.0)
        self.vad_stop_seconds.setDecimals(1)
        self.vad_stop_seconds.setSingleStep(0.1)
        self.vad_stop_seconds.setSuffix(t(" s"))
        self.vad_stop_seconds.setSpecialValueText(t("Off"))
        self.vad_stop_seconds.setToolTip(t(
            "Counting starts only after you have spoken, so a recording that "
            "never had a word in it does not stop itself. It applies to "
            "dictation and agent prompts alike. 0 keeps the keypress in "
            "charge."
        ))
        form.addRow(t("Stop after silence"), self.vad_stop_seconds)

        self.skip_silent = QCheckBox(t("Skip silent recordings (don't call the API)"))
        form.addRow("", self.skip_silent)

        self.silence_db = QSpinBox()
        self.silence_db.setRange(-80, -20)
        self.silence_db.setSuffix(" dB")
        self.silence_db.setToolTip(t(
            "Speech also has to rise {margin} dB above the recording's own noise "
            "floor, so this absolute floor rarely needs touching. Lower it if quiet "
            "speech gets dropped; raise it if noise still gets through.",
            margin=10,
        ))
        form.addRow(t("Silence threshold"), self.silence_db)

        self.filter_hallucinations = QCheckBox(
            t("Discard stock phrases models invent for near-silent audio")
        )
        self.filter_hallucinations.setToolTip(
            t("Whisper answers silence with things like “Thanks for watching”.")
        )
        form.addRow("", self.filter_hallucinations)

        self.keep_audio = QCheckBox(t("Keep audio files"))
        self.keep_audio.setToolTip(t("Keep audio files ({path})",
                                     path=str(cfg.RECORDINGS_DIR)))
        form.addRow("", self.keep_audio)

    def load(self):
        conf = self.conf
        select_data(self.ui_language, conf["ui_language"])
        select_data(self.ui_theme, conf["ui_theme"])
        self.start_in_tray.setChecked(conf["start_in_tray"])
        select_device(self.mic, conf["mic_target"])
        select_data(self.language, conf["language"])
        self.auto_paste.setChecked(conf["auto_paste"])
        self.paste_shortcut.setCurrentText(conf["paste_shortcut"])
        self.restore_clipboard.setChecked(conf["restore_clipboard"])
        select_data(self.corner, conf["overlay_corner"])
        # A screen named in the settings and not plugged in right now stays
        # chosen: a monitor taken to a meeting comes back, and a Save that
        # emptied the setting would not.
        chosen = conf["overlay_screen"]
        if chosen and self.indicator_screen.findData(chosen) < 0:
            self.indicator_screen.addItem(
                t("{name} (not connected)", name=chosen), chosen)
        select_data(self.indicator_screen, chosen)
        self.audio_cues.setChecked(conf["audio_cues"])
        self.max_seconds.setValue(conf["max_seconds"])
        self.vad_stop_seconds.setValue(float(conf["vad_stop_seconds"]))
        self.skip_silent.setChecked(conf["skip_silent"])
        self.silence_db.setValue(int(conf["silence_db"]))
        self.filter_hallucinations.setChecked(conf["filter_hallucinations"])
        self.keep_audio.setChecked(conf["keep_audio"])

    def entered(self):
        return {
            "ui_language": self.ui_language.currentData() or "auto",
            "ui_theme": self.ui_theme.currentData() or "system",
            "start_in_tray": self.start_in_tray.isChecked(),
            "mic_target": self.mic.currentData() or "",
            "language": self.language.currentData() or "auto",
            "auto_paste": self.auto_paste.isChecked(),
            "paste_shortcut": self.paste_shortcut.currentText().strip(),
            "restore_clipboard": self.restore_clipboard.isChecked(),
            "overlay_corner": self.corner.currentData() or "bottom-left",
            "overlay_screen": self.indicator_screen.currentData() or "",
            "audio_cues": self.audio_cues.isChecked(),
            "max_seconds": self.max_seconds.value(),
            "vad_stop_seconds": float(self.vad_stop_seconds.value()),
            "skip_silent": self.skip_silent.isChecked(),
            "silence_db": float(self.silence_db.value()),
            "filter_hallucinations": self.filter_hallucinations.isChecked(),
            "keep_audio": self.keep_audio.isChecked(),
        }
