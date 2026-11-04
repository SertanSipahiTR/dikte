"""The Agent tab: which agent a command goes to, how it may run, and the
conversation it carries across commands."""

import shutil

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QGroupBox, QLabel,
    QLineEdit, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
    QVBoxLayout, QWidget,
)

import assistant
import config as cfg
import selection
from i18n import t
from settings_widgets import (
    AGY_MODELS, CODEX_MODELS, REASONING_LEVELS, Tab, refill, row, select_data,
)

ASSISTANT_PROVIDERS = [(who.label, name) for name, who in assistant.AGENTS.items()]
# Aliases resolve to the newest model of that name, so they age better than an
# id does; a full id can be typed in when a particular one is wanted.
ASSISTANT_MODELS = ["sonnet", "opus", "haiku", "fable"]
# Starting points only; the box is editable and OpenRouter has hundreds.
ASSISTANT_OR_MODELS = [
    "google/gemini-3.5-flash", "anthropic/claude-sonnet-5", "openai/gpt-5.4",
    "x-ai/grok-4.5", "google/gemini-3.1-pro-preview",
]
# What Claude Code may do without being able to ask. It cannot ask: there is no
# window to answer in, so a mode that would have prompted denies instead.
PERMISSION_MODES = [
    ("Decide on its own, with the safety checks on", "auto"),
    ("Allow everything", "bypassPermissions"),
    ("Only what needs no permission", "manual"),
]
# Codex confines the commands it runs instead of asking about them.
CODEX_SANDBOXES = [
    ("Read anything, write in the working directory", "workspace-write"),
    ("Read only", "read-only"),
    ("No sandbox at all", "danger-full-access"),
]


class AgentTab(Tab):

    def __init__(self, conf, shortcuts):
        """`shortcuts` is the Shortcuts tab, which keeps every global
        shortcut's row wherever it is shown."""
        super().__init__(conf)
        self.shortcuts = shortcuts
        page = QWidget()
        layout = QVBoxLayout(page)
        intro = QLabel(t(
            "This shortcut records the same way dictation does, but the "
            "transcript is not what gets pasted. It goes to an agent as a "
            "command, and what comes back is pasted instead: the answer to a "
            "question, or a sentence saying what was done. Claude Code, Codex "
            "and Antigravity run as the session you would have opened yourself, "
            "with your skills, your connected services and your account."
        ))
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.assistant_found = QLabel("")
        self.assistant_found.setWordWrap(True)
        layout.addWidget(self.assistant_found)

        how = QGroupBox(t("How it runs"))
        how_form = QFormLayout(how)
        self.shortcuts.add(
            how_form, "ask", t("Shortcut"),
            t("No global shortcut installed. The tray menu asks it too."),
        )

        self.assistant_provider = QComboBox()
        for label, value in ASSISTANT_PROVIDERS:
            self.assistant_provider.addItem(t(label), value)
        self.assistant_provider.currentIndexChanged.connect(
            self._assistant_provider_changed
        )
        how_form.addRow(t("Runs on"), self.assistant_provider)

        self.assistant_dir = QLineEdit()
        self.assistant_dir.setPlaceholderText(assistant.default_dir())
        browse = QPushButton(t("Choose…"))
        browse.clicked.connect(self._choose_assistant_dir)
        how_form.addRow(t("Working directory"),
                        row(self.assistant_dir, browse))
        dir_note = QLabel(t(
            "The directory the command runs in, which decides which project's "
            "instructions and files it can see. Your own skills and services "
            "are there whichever one it is."
        ))
        dir_note.setWordWrap(True)
        how_form.addRow(dir_note)

        # One scale for all three: how hard to think is one thing to want, and
        # each provider is handed the nearest rung it actually has.
        self.assistant_reasoning = QComboBox()
        for label, value in REASONING_LEVELS:
            self.assistant_reasoning.addItem(t(label), value)
        self.assistant_reasoning.setToolTip(t(
            "More thinking is slower, and you are standing in front of the "
            "screen while it happens. Worth it for a job that has to be worked "
            "out rather than looked up."
        ))
        how_form.addRow(t("Thinking"), self.assistant_reasoning)

        self.assistant_timeout = QSpinBox()
        self.assistant_timeout.setRange(15, 3600)
        self.assistant_timeout.setSuffix(t(" s"))
        self.assistant_timeout.setToolTip(t(
            "A command still running after this is given up on. The tray menu "
            "can stop one earlier."
        ))
        how_form.addRow(t("Give up after"), self.assistant_timeout)
        layout.addWidget(how)

        # One box per provider, only the chosen one on screen: they have nothing
        # in common past the model, and three sets of half-relevant fields would
        # be worse than none.
        self.claude_box = QGroupBox(t("Claude Code"))
        claude_form = QFormLayout(self.claude_box)
        self.assistant_model = QComboBox()
        self.assistant_model.setEditable(True)
        self.assistant_model.addItems(ASSISTANT_MODELS)
        self.assistant_model.setToolTip(t(
            "A name like “sonnet” always means the newest model of that line. "
            "Opus thinks harder and answers slower, which is felt here more "
            "than anywhere else: you are standing in front of the screen."
        ))
        claude_form.addRow(t("Model"), self.assistant_model)
        self.assistant_permission = QComboBox()
        for label, value in PERMISSION_MODES:
            self.assistant_permission.addItem(t(label), value)
        claude_form.addRow(t("Permissions"), self.assistant_permission)
        self.assistant_disallowed_tools = QLineEdit()
        self.assistant_disallowed_tools.setToolTip(t(
            "Tools Claude Code may not touch, by the names it gives them "
            "and separated by commas — “Bash, WebFetch” for example. Left "
            "empty, the agent keeps its own defaults. Codex is held by its "
            "sandbox instead, and Antigravity by its own allow-rules: this "
            "does nothing there."
        ))
        claude_form.addRow(t("Disallow tools"), self.assistant_disallowed_tools)
        layout.addWidget(self.claude_box)

        self.codex_box = QGroupBox(t("Codex"))
        codex_form = QFormLayout(self.codex_box)
        self.assistant_codex_model = QComboBox()
        self.assistant_codex_model.setEditable(True)
        self.assistant_codex_model.addItem(t("Codex's own default"), "")
        for name in CODEX_MODELS:
            self.assistant_codex_model.addItem(name, name)
        codex_form.addRow(t("Model"), self.assistant_codex_model)
        self.assistant_codex_sandbox = QComboBox()
        for label, value in CODEX_SANDBOXES:
            self.assistant_codex_sandbox.addItem(t(label), value)
        codex_form.addRow(t("Sandbox"), self.assistant_codex_sandbox)
        layout.addWidget(self.codex_box)

        self.agy_box = QGroupBox(t("Antigravity"))
        agy_form = QFormLayout(self.agy_box)
        self.assistant_agy_model = QComboBox()
        self.assistant_agy_model.setEditable(True)
        self.assistant_agy_model.addItem(t("Antigravity's own default"), "")
        for name in AGY_MODELS:
            self.assistant_agy_model.addItem(name, name)
        agy_form.addRow(t("Model"), self.assistant_agy_model)
        agy_note = QLabel(t(
            "Antigravity has neither a permission mode nor a sandbox to hand "
            "it, so what it may do without asking is whatever its own "
            "allow-rules say. The working directory still applies."
        ))
        agy_note.setWordWrap(True)
        agy_form.addRow(agy_note)
        layout.addWidget(self.agy_box)

        self.openrouter_box = QGroupBox("OpenRouter")
        or_form = QFormLayout(self.openrouter_box)
        self.assistant_openrouter_model = QComboBox()
        self.assistant_openrouter_model.setEditable(True)
        self.assistant_openrouter_model.addItems(ASSISTANT_OR_MODELS)
        or_form.addRow(t("Model"), self.assistant_openrouter_model)
        or_note = QLabel(t(
            "A plain question and a plain answer, over the OpenRouter key you "
            "already have. It runs no commands, opens no files and reaches none "
            "of your services, so it can tell you what the capital of Peru is "
            "but not what is in your calendar. Working directory and permissions "
            "above mean nothing here."
        ))
        or_note.setWordWrap(True)
        or_form.addRow(or_note)
        layout.addWidget(self.openrouter_box)

        thread = QGroupBox(t("The conversation"))
        thread_form = QFormLayout(thread)
        self.assistant_session_minutes = QSpinBox()
        self.assistant_session_minutes.setRange(0, 1440)
        self.assistant_session_minutes.setSuffix(t(" min"))
        self.assistant_session_minutes.setSpecialValueText(t("every command on its own"))
        thread_form.addRow(t("Carry on for"), self.assistant_session_minutes)
        thread_note = QLabel(t(
            "Commands within this long of each other are one conversation, so "
            "“and move that to Thursday” knows what “that” is. After it, the "
            "next command starts fresh."
        ))
        thread_note.setWordWrap(True)
        thread_form.addRow(thread_note)
        reset = QPushButton(t("Start a new conversation now"))
        reset.clicked.connect(self._reset_assistant_session)
        self.assistant_session_status = QLabel("")
        self.assistant_session_status.setWordWrap(True)
        thread_form.addRow(row(reset), self.assistant_session_status)
        layout.addWidget(thread)

        answer = QGroupBox(t("The answer"))
        answer_form = QFormLayout(answer)
        self.assistant_paste = QCheckBox(t("Paste it into the focused window"))
        self.assistant_paste.setToolTip(t(
            "It is copied to the clipboard either way."
        ))
        answer_form.addRow("", self.assistant_paste)
        self.assistant_cleanup = QCheckBox(t("Clean the transcript up before sending it"))
        self.assistant_cleanup.setToolTip(t(
            "Off by default: Claude reads through “erm” and “you know” without "
            "help, and cleanup costs an API call and a second or two."
        ))
        answer_form.addRow("", self.assistant_cleanup)
        layout.addWidget(answer)

        # Built everywhere, so that its two settings are read and written the
        # same way on every platform; it can only be switched on where the
        # selection can be read.
        chosen = QGroupBox(t("Selected text"))
        chosen_form = QFormLayout(chosen)
        about = QLabel(t(
            "Select some text, press this shortcut and say what you want done "
            "with it. The answer opens in a window of its own, and nothing is "
            "pasted until you press Apply. Claude Code and OpenRouter read the "
            "selection with no tools; Codex and Antigravity never read it, and "
            "the question goes without it."))
        about.setWordWrap(True)
        chosen_form.addRow(about)
        self.selection_assist = QCheckBox(t("Ask about the selected text with its own shortcut"))
        chosen_form.addRow("", self.selection_assist)
        self.shortcuts.add(
            chosen_form, "assist", t("Shortcut"),
            t("No global shortcut installed."),
        )
        if not selection.supported():
            about.setText(t("Only on Windows for now."))
            chosen.setEnabled(False)
        layout.addWidget(chosen)

        prompt_label = QLabel(t(
            "Told to the agent alongside every command, on top of whatever your "
            "own configuration already says."
        ))
        prompt_label.setWordWrap(True)
        layout.addWidget(prompt_label)
        self.assistant_prompt = QPlainTextEdit()
        self.assistant_prompt.setMinimumHeight(180)
        layout.addWidget(self.assistant_prompt, 1)
        reset_prompt = QPushButton(t("Reset to default"))
        reset_prompt.clicked.connect(
            lambda: self.assistant_prompt.setPlainText(cfg.default_assistant_prompt())
        )
        layout.addWidget(reset_prompt, 0, Qt.AlignmentFlag.AlignRight)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setWidget(page)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(area)

    def load(self):
        conf = self.conf
        select_data(self.assistant_provider, conf["assistant_provider"])
        self.assistant_model.setCurrentText(conf["assistant_model"])
        select_data(self.assistant_permission, conf["assistant_permission_mode"])
        self.assistant_disallowed_tools.setText(conf["assistant_disallowed_tools"])
        self.assistant_codex_model.setCurrentText(conf["assistant_codex_model"])
        select_data(self.assistant_codex_sandbox, conf["assistant_codex_sandbox"])
        self.assistant_agy_model.setCurrentText(
            conf["assistant_agy_model"] or t("Antigravity's own default")
        )
        self.assistant_openrouter_model.setCurrentText(conf["assistant_openrouter_model"])
        self._assistant_provider_changed()  # selecting index 0 fires no signal
        select_data(self.assistant_reasoning, conf["assistant_reasoning"])
        self.assistant_dir.setText(conf["assistant_dir"])
        self.assistant_timeout.setValue(int(conf["assistant_timeout"]))
        self.assistant_session_minutes.setValue(int(conf["assistant_session_minutes"]))
        self.assistant_paste.setChecked(conf["assistant_paste"])
        self.assistant_cleanup.setChecked(conf["assistant_cleanup"])
        self.selection_assist.setChecked(conf["selection_assist"])
        self.assistant_prompt.setPlainText(
            conf["assistant_prompt"] or cfg.default_assistant_prompt()
        )
        self._refresh_assistant_status()

    def entered(self):
        entered = {}
        entered["assistant_provider"] = self.assistant_provider.currentData() or "claude"
        entered["assistant_model"] = (self.assistant_model.currentText().strip()
                                      or cfg.DEFAULTS["assistant_model"])
        entered["assistant_permission_mode"] = (self.assistant_permission.currentData()
                                                or "auto")
        entered["assistant_disallowed_tools"] = (
            self.assistant_disallowed_tools.text().strip())
        # The editable box shows a label for "no choice", which must not be
        # stored as if it were a model id.
        codex_model = self.assistant_codex_model.currentText().strip()
        entered["assistant_codex_model"] = (
            "" if codex_model == t("Codex's own default") else codex_model
        )
        entered["assistant_codex_sandbox"] = (self.assistant_codex_sandbox.currentData()
                                              or "workspace-write")
        agy_model = self.assistant_agy_model.currentText().strip()
        entered["assistant_agy_model"] = (
            "" if agy_model == t("Antigravity's own default") else agy_model
        )
        entered["assistant_openrouter_model"] = (
            self.assistant_openrouter_model.currentText().strip()
            or cfg.DEFAULTS["assistant_openrouter_model"]
        )
        entered["assistant_reasoning"] = self.assistant_reasoning.currentData() or ""
        entered["assistant_dir"] = self.assistant_dir.text().strip()
        entered["assistant_timeout"] = self.assistant_timeout.value()
        entered["assistant_session_minutes"] = self.assistant_session_minutes.value()
        entered["assistant_paste"] = self.assistant_paste.isChecked()
        entered["assistant_cleanup"] = self.assistant_cleanup.isChecked()
        entered["selection_assist"] = self.selection_assist.isChecked()
        assistant_prompt = self.assistant_prompt.toPlainText().strip()
        entered["assistant_prompt"] = ("" if assistant_prompt == cfg.default_assistant_prompt()
                                       else assistant_prompt)
        return entered

    def _assistant_provider_changed(self):
        provider = self.assistant_provider.currentData() or "claude"
        self.claude_box.setVisible(provider == "claude")
        self.codex_box.setVisible(provider == "codex")
        self.agy_box.setVisible(provider == "agy")
        self.openrouter_box.setVisible(provider == "openrouter")
        self._refresh_assistant_status()

    def _refresh_assistant_status(self):
        provider = self.assistant_provider.currentData() or "claude"
        binary = assistant.executable(provider)
        found = shutil.which(binary) if binary else ""
        if not binary:
            self.assistant_found.setText(
                t("Needs no program installed, only the OpenRouter key.")
            )
        elif found:
            self.assistant_found.setText(t("Found: {path}", path=found))
        else:
            self.assistant_found.setText(t(
                "{binary} is not on your PATH, so this cannot run yet. Install "
                "it, or pick another one above.", binary=binary,
            ))
        age = assistant.session_age()
        if age is None:
            self.assistant_session_status.setText(t("No conversation going."))
        else:
            self.assistant_session_status.setText(
                t("Last used {minutes} min ago.", minutes=int(age // 60))
            )

    def offer_agy_models(self, models):
        """The models agy itself offers, asked for at open by the API tab."""
        refill(self.assistant_agy_model, t("Antigravity's own default"), models)

    def _reset_assistant_session(self):
        assistant.clear_session()
        self._refresh_assistant_status()

    def _choose_assistant_dir(self):
        chosen = QFileDialog.getExistingDirectory(
            self, t("Working directory"),
            self.assistant_dir.text().strip() or assistant.default_dir(),
        )
        if chosen:
            self.assistant_dir.setText(chosen)
