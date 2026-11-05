"""The Meeting tab: the two devices, who is talking, how the minutes are
written, and - on Windows - how Teams' meetings are recorded."""

import sys

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QLabel, QLineEdit,
    QPlainTextEdit, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

import audio
import config as cfg
from i18n import t
from settings_widgets import LANGUAGES, REASONING_LEVELS, Tab, select_data, select_device

# Minutes are a harder job than cleanup: an hour of talk has to be read whole
# and turned into decisions, so the starting points are the larger models.
MEETING_MODELS = [
    "google/gemini-3.5-flash", "google/gemini-3.1-pro-preview",
    "anthropic/claude-sonnet-5", "openai/gpt-5.4", "x-ai/grok-4.5",
]


class MeetingTab(Tab):

    def __init__(self, conf, shortcuts):
        """`shortcuts` is the Shortcuts tab, which keeps every global
        shortcut's row wherever it is shown."""
        super().__init__(conf)
        self.shortcuts = shortcuts
        page = QWidget()
        layout = QVBoxLayout(page)
        intro = QLabel(t(
            "A meeting is recorded from two devices at once: your microphone and "
            "whatever comes out of your speakers. Nothing has to guess who was "
            "speaking, because the two never share a channel."
        ))
        intro.setWordWrap(True)
        layout.addWidget(intro)

        sources = QGroupBox(t("Sound"))
        sources_form = QFormLayout(sources)
        self.meeting_mic = QComboBox()
        self.meeting_mic.addItem(t("Same as dictation"), "")
        for name, desc in audio.list_sources():
            self.meeting_mic.addItem(desc, name)
        sources_form.addRow(t("Microphone"), self.meeting_mic)

        self.meeting_system = QComboBox()
        self.meeting_system.addItem(t("Current output"), "")
        for name, desc in audio.list_monitors():
            self.meeting_system.addItem(desc, name)
        sources_form.addRow(t("The other participants"), self.meeting_system)

        note = QLabel(t(
            "Wear headphones if you can. Through speakers your microphone hears "
            "the other side as well, and although a line that lands on both "
            "channels at once is dropped again, the repair is never as clean as "
            "not needing it."
        ))
        note.setWordWrap(True)
        sources_form.addRow(note)
        layout.addWidget(sources)

        people = QGroupBox(t("Who is talking"))
        people_form = QFormLayout(people)
        self.meeting_self_name = QLineEdit()
        self.meeting_self_name.setPlaceholderText(t("Me"))
        people_form.addRow(t("You"), self.meeting_self_name)
        self.meeting_other_name = QLineEdit()
        self.meeting_other_name.setPlaceholderText(t("Other side"))
        people_form.addRow(t("The other end"), self.meeting_other_name)
        self.meeting_participants = QPlainTextEdit()
        self.meeting_participants.setMaximumHeight(70)
        self.meeting_participants.setPlaceholderText(t("One name per line"))
        people_form.addRow(t("Expected"), self.meeting_participants)
        people_note = QLabel(t(
            "The far end reaches you as a single mixed signal: on ElevenLabs its "
            "voices are told apart and numbered, elsewhere they share one label. "
            "The names go to the transcription model so they come "
            "out spelled right, and to the minutes, which may use one for a line "
            "only when the conversation itself makes clear who was speaking."
        ))
        people_note.setWordWrap(True)
        people_form.addRow(people_note)
        layout.addWidget(people)

        models = QGroupBox(t("Minutes"))
        models_form = self.meeting_form = QFormLayout(models)
        self.meeting_model = QComboBox()
        self.meeting_model.setEditable(True)
        self.meeting_model.addItems(MEETING_MODELS)
        self.meeting_model.setToolTip(t(
            "The model the minutes run on when the cleanup runs on "
            "OpenRouter, with its key. Summarising an hour of talk is not "
            "a job for the small model that may be doing the cleaning. "
            "Anywhere else the write-up follows the cleanup's own model, "
            "under Settings → API and models."
        ))
        models_form.addRow(t("Model"), self.meeting_model)
        self.meeting_reasoning = QComboBox()
        for label, value in REASONING_LEVELS:
            self.meeting_reasoning.addItem(t(label), value)
        self.meeting_reasoning.setToolTip(t(
            "Unlike cleanup, this one is worth some thinking: it has to hold a "
            "whole meeting in its head and work out what was actually decided."
        ))
        models_form.addRow(t("Thinking"), self.meeting_reasoning)
        # The minutes follow the cleanup provider: OpenRouter keeps a meeting
        # model of its own, and anywhere else whoever cleans the transcript up
        # writes them. The two rows above are OpenRouter's alone, so on every
        # other provider this line stands in for them and says who has the job.
        self.meeting_writer = QLabel()
        self.meeting_writer.setWordWrap(True)
        models_form.addRow(self.meeting_writer)
        self.meeting_language = QComboBox()
        self.meeting_language.addItem(t("Same as dictation"), "")
        for label, code in LANGUAGES:
            self.meeting_language.addItem(t(label), code)
        models_form.addRow(t("Speech language"), self.meeting_language)
        self.meeting_cleanup = QCheckBox(t("Clean the transcript up first"))
        self.meeting_cleanup.setToolTip(t(
            "Runs the cleanup model over the transcript before the minutes are "
            "written, keeping the timestamps and the speaker labels."
        ))
        models_form.addRow("", self.meeting_cleanup)
        layout.addWidget(models)

        recording = QGroupBox(t("Recording"))
        recording_form = QFormLayout(recording)
        self.meeting_max_minutes = QSpinBox()
        self.meeting_max_minutes.setRange(5, 600)
        self.meeting_max_minutes.setSuffix(t(" min"))
        recording_form.addRow(t("Longest meeting"), self.meeting_max_minutes)
        self.meeting_keep_audio = QCheckBox(
            t("Keep the recording after the minutes are written")
        )
        self.meeting_keep_audio.setToolTip(t(
            "A run that fails keeps its recording either way, so it can be tried "
            "again from the Minutes tab. This is about the ones that worked."
        ))
        recording_form.addRow("", self.meeting_keep_audio)

        self.shortcuts.add(
            recording_form, "meeting", t("Shortcut"),
            t("No global shortcut installed. The tray menu starts a meeting too."),
        )
        layout.addWidget(recording)

        # Only Windows has Teams' desktop app to watch (teams.py); elsewhere
        # the two settings are passed through a Save untouched.
        self.teams_meetings = self.teams_outlook = None
        if sys.platform == "win32":
            teams_box = QGroupBox(t("Teams"))
            teams_form = QFormLayout(teams_box)
            self.teams_meetings = QComboBox()
            self.teams_meetings.addItem(t("Off"), "off")
            self.teams_meetings.addItem(t("Ask"), "ask")
            self.teams_meetings.addItem(t("Start automatically"), "auto")
            teams_form.addRow(self.teams_meetings)
            self.teams_outlook = QCheckBox(
                t("Take the title and participants from the Outlook calendar"))
            teams_form.addRow(self.teams_outlook)
            layout.addWidget(teams_box)

        prompt_label = QLabel(t("System instruction given to the minutes model."))
        prompt_label.setWordWrap(True)
        layout.addWidget(prompt_label)
        self.meeting_prompt = QPlainTextEdit()
        self.meeting_prompt.setMinimumHeight(200)
        layout.addWidget(self.meeting_prompt, 1)
        reset = QPushButton(t("Reset to default"))
        reset.clicked.connect(
            lambda: self.meeting_prompt.setPlainText(cfg.default_meeting_prompt())
        )
        layout.addWidget(reset, 0, Qt.AlignmentFlag.AlignRight)

        # Everything above is more than one screenful; let it scroll rather than
        # squeezing the prompt box down to nothing.
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setWidget(page)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(area)

    def load(self):
        conf = self.conf
        select_device(self.meeting_mic, conf["meeting_mic_target"])
        select_device(self.meeting_system, conf["meeting_system_target"])
        self.meeting_self_name.setText(conf["meeting_self_name"])
        self.meeting_other_name.setText(conf["meeting_other_name"])
        self.meeting_participants.setPlainText(conf["meeting_participants"])
        self.meeting_model.setCurrentText(conf["meeting_model"])
        select_data(self.meeting_reasoning, conf["meeting_reasoning"])
        select_data(self.meeting_language, conf["meeting_language"])
        self.meeting_cleanup.setChecked(conf["meeting_cleanup"])
        self.meeting_max_minutes.setValue(max(5, int(conf["meeting_max_seconds"]) // 60))
        self.meeting_keep_audio.setChecked(conf["meeting_keep_audio"])
        self.meeting_prompt.setPlainText(
            conf["meeting_prompt"] or cfg.default_meeting_prompt()
        )
        if self.teams_meetings is not None:
            select_data(self.teams_meetings, conf["teams_meetings"])
            self.teams_outlook.setChecked(conf["teams_outlook"])

    def entered(self):
        meeting_prompt = self.meeting_prompt.toPlainText().strip()
        entered = {
            "meeting_mic_target": self.meeting_mic.currentData() or "",
            "meeting_system_target": self.meeting_system.currentData() or "",
            "meeting_self_name": self.meeting_self_name.text().strip(),
            "meeting_other_name": self.meeting_other_name.text().strip(),
            "meeting_participants": self.meeting_participants.toPlainText().strip(),
            "meeting_model": (self.meeting_model.currentText().strip()
                              or cfg.DEFAULTS["meeting_model"]),
            "meeting_reasoning": self.meeting_reasoning.currentData() or "",
            "meeting_language": self.meeting_language.currentData() or "",
            "meeting_cleanup": self.meeting_cleanup.isChecked(),
            "meeting_max_seconds": self.meeting_max_minutes.value() * 60,
            "meeting_keep_audio": self.meeting_keep_audio.isChecked(),
            "meeting_prompt": ("" if meeting_prompt == cfg.default_meeting_prompt()
                               else meeting_prompt),
        }
        if self.teams_meetings is not None:
            entered["teams_meetings"] = self.teams_meetings.currentData()
            entered["teams_outlook"] = self.teams_outlook.isChecked()
        return entered

    def follow_cleaner(self, provider, label, model):
        """The minutes follow the cleanup provider: on OpenRouter they run
        on the meeting model, and anywhere else whoever cleans the
        transcript up writes them, on the model that choice already made.
        The Model and Thinking rows are OpenRouter's alone, so on every
        other provider a line naming the writer stands in for them, rather
        than a list the meeting never reads."""
        on_openrouter = provider == "openrouter"
        self.meeting_form.setRowVisible(self.meeting_model, on_openrouter)
        self.meeting_form.setRowVisible(self.meeting_reasoning, on_openrouter)
        self.meeting_form.setRowVisible(self.meeting_writer, not on_openrouter)
        if not on_openrouter:
            self.meeting_writer.setText(t(
                "The minutes are written by whoever cleans the transcript up, "
                "currently {provider} on {model}. The choice lives under "
                "Settings → API and models.",
                provider=t(label), model=model))

    def offer_models(self, models):
        """The OpenRouter list the API tab fetched, for the minutes model."""
        current = self.meeting_model.currentText()
        self.meeting_model.clear()
        self.meeting_model.addItems(models)
        self.meeting_model.setCurrentText(current)
