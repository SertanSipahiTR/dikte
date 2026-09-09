"""The API and models tab: the keys, who turns speech into text, and who
cleans the transcript up - hosted, or on a model downloaded here."""

import shutil
import threading

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QLabel, QLineEdit,
    QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

import api
import assistant
import cleanup
import config as cfg
import ggml
from i18n import t
from modelbox import LocalModelBox
from settings_widgets import (
    AGY_MODELS, CODEX_MODELS, REASONING_LEVELS, Tab, refill, row, select_data,
)

# The provider box offers what config knows how to reach, this machine first.
TRANSCRIBE_PROVIDERS = ([("This machine (whisper.cpp)", "local")]
                        + [(who.service, name)
                           for name, who in cfg.TRANSCRIBERS.items()])
# Starting points for the model box; "Fetch model list" replaces them with
# whatever the provider offers today.
TRANSCRIBE_MODELS = {
    "openai": ["gpt-4o-transcribe", "gpt-4o-mini-transcribe", "whisper-1"],
    "groq": ["whisper-large-v3-turbo", "whisper-large-v3"],
    "openrouter": [
        "openai/gpt-4o-transcribe", "openai/gpt-4o-mini-transcribe",
        "openai/whisper-1", "openai/whisper-large-v3",
        "openai/whisper-large-v3-turbo", "mistralai/voxtral-mini-transcribe",
        "deepgram/nova-3", "google/chirp-3",
    ],
    # Google publishes no model that only transcribes, so these are the chat
    # models that take audio, asked to write down what they hear.
    "google": [
        "gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.6-flash",
        "gemini-2.5-flash", "gemini-2.5-flash-lite",
    ],
    # The whole list: everything else ElevenLabs publishes makes speech
    # rather than reading it.
    "elevenlabs": list(api.ELEVENLABS_MODELS),
}
CLEANUP_MODELS = [
    "google/gemini-3.5-flash-lite", "google/gemini-3.1-flash-lite",
    "google/gemini-2.5-flash-lite", "anthropic/claude-haiku-4.5",
    "openai/gpt-5-mini", "meta-llama/llama-3.3-70b-instruct",
]
# Google's own names, without the namespace OpenRouter puts in front of them.
CLEANUP_GOOGLE_MODELS = [
    "gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.6-flash",
    "gemini-2.5-flash-lite", "gemini-2.5-flash",
]
# The GLM names Z.ai's coding plan endpoint answers to, which is the same
# list the box falls back to when the fetch fails.
CLEANUP_ZAI_MODELS = list(api.ZAI_MODELS)
# The cleanup box offers the rows cleanup.py dispatches to, in their order.
CLEANUP_PROVIDERS = [(who.label, name) for name, who in cleanup.CLEANERS.items()]
# Cleaning up a sentence is the lightest thing either of them will ever be
# asked, so the small model comes first.
CLEANUP_CLAUDE_MODELS = ["haiku", "sonnet", "opus", "fable"]


class ApiTab(Tab):
    _models_loaded = pyqtSignal(list, str)
    _google_models_loaded = pyqtSignal(list, str)
    _zai_models_loaded = pyqtSignal(list, str)
    _transcribe_models_loaded = pyqtSignal(list, str)
    # Which key was tested, whether it worked, and what to write under it.
    _test_done = pyqtSignal(str, bool, str)
    # Who is chosen to clean up - the provider, what the box calls it, and
    # the model on screen for it - for the Meeting tab, whose minutes follow
    # the same choice.
    cleaner_changed = pyqtSignal(str, str, str)
    # The OpenRouter list, which the Meeting tab offers for the minutes too.
    openrouter_models = pyqtSignal(list)
    # The models agy offers, asked of it at open: the Agent tab's box is
    # filled from the same answer as the cleanup box here.
    agy_models = pyqtSignal(list)

    def __init__(self, conf):
        super().__init__(conf)
        # Each provider keeps its own transcription model, so switching the
        # provider back and forth never overwrites the other one's.
        self._models = dict.fromkeys(cfg.TRANSCRIBERS, "")
        self._key_fields = {}
        self._testers = {}
        self._shown_provider = ""
        outer = QVBoxLayout(self)

        # Keys first, then the two jobs, because OpenRouter can now do both of
        # them and a key no longer belongs to a single job.
        keys = QGroupBox(t("Keys"))
        keys_form = QFormLayout(keys)
        self.openai_key = self._key_row(
            keys_form, "openai", t("sk-… (falls back to OPENAI_API_KEY)"),
            self._test_openai)
        self.groq_key = self._key_row(
            keys_form, "groq", t("gsk_… (falls back to GROQ_API_KEY)"),
            self._test_groq)
        self.openrouter_key = self._key_row(
            keys_form, "openrouter", t("sk-or-… (falls back to OPENROUTER_API_KEY)"),
            self._test_openrouter)
        self.google_key = self._key_row(
            keys_form, "google", t("AIza… (falls back to GOOGLE_API_KEY)"),
            self._test_google)
        self.elevenlabs_key = self._key_row(
            keys_form, "elevenlabs",
            t("sk_… (falls back to ELEVENLABS_API_KEY)"),
            self._test_elevenlabs)
        # Not one of the transcribers above, so the row says its own name:
        # this key only ever cleans a transcript up.
        self.zai_key = self._key_row(
            keys_form, "zai", t("… (falls back to ZAI_API_KEY)"),
            self._test_zai, label="Z.ai")
        outer.addWidget(keys)

        stt = QGroupBox(t("Speech to text"))
        stt_form = QFormLayout(stt)
        self.transcribe_provider = QComboBox()
        for label, value in TRANSCRIBE_PROVIDERS:
            self.transcribe_provider.addItem(t(label), value)
        stt_form.addRow(t("Provider"), self.transcribe_provider)

        # A hosted provider takes any model id that is typed at it; the local
        # one offers what has been published. One row each, and only the rows of
        # whoever is chosen are on screen.
        self.stt_form = stt_form
        self.transcribe_model = QComboBox()
        self.transcribe_model.setEditable(True)
        self.refresh_transcribe_models = QPushButton(t("Fetch model list"))
        self.refresh_transcribe_models.clicked.connect(self._load_transcribe_models)
        self.transcribe_model_row = row(self.transcribe_model,
                                        self.refresh_transcribe_models)
        stt_form.addRow(t("Model"), self.transcribe_model_row)
        # A spanning row: in the narrow field column a wrapped label gets a
        # height that fits one line, and the rest of the text is cut off.
        self.transcribe_status = QLabel("")
        self.transcribe_status.setWordWrap(True)
        stt_form.addRow(self.transcribe_status)

        self.elevenlabs_live = QCheckBox(t("Transcribe while you speak"))
        self.elevenlabs_live.setToolTip(t(
            "The words go to ElevenLabs as they are said, over its realtime "
            "socket, and the corner shows them as they come: when you stop, "
            "the transcript is already there and only the cleanup is left. "
            "The recording is still kept, and transcribed the usual way "
            "whenever the socket fails. Billed by the audio hour like the "
            "rest; check your plan."
        ))
        stt_form.addRow("", self.elevenlabs_live)

        self.local_whisper = LocalModelBox(
            ggml.WHISPER, t("On this machine"),
            ggml.whisper_models, ggml.whisper_model_path)
        stt_form.addRow(self.local_whisper)

        self.local_gpu = QCheckBox(t("Use the graphics card"))
        self.local_gpu.setToolTip(
            t("whisper.cpp reaches the card through CUDA, ROCm or Vulkan when the "
              "build it is running was made with one. A build without any of them "
              "runs on the processor whatever this says."))
        self.local_preload = QCheckBox(t("Load the model when Dikte starts"))
        self.local_preload.setToolTip(
            t("A large model takes a second or two to load. Loading it up front "
              "spends that once instead of on the first dictation, at the cost of "
              "the memory it sits in."))
        self.local_threads = QSpinBox()
        self.local_threads.setRange(0, 64)
        self.local_threads.setSpecialValueText(t("Automatic"))
        self.local_options = QWidget()
        options_form = QFormLayout(self.local_options)
        options_form.setContentsMargins(0, 0, 0, 0)
        options_form.addRow("", self.local_gpu)
        options_form.addRow("", self.local_preload)
        options_form.addRow(t("Threads"), self.local_threads)
        stt_form.addRow(self.local_options)

        self.transcribe_provider.currentIndexChanged.connect(self._provider_changed)
        outer.addWidget(stt)

        orr = QGroupBox(t("Transcript cleanup"))
        orr_form = self.cleanup_form = QFormLayout(orr)
        self.cleanup_enabled = QCheckBox(t("Clean the transcript with a model"))
        orr_form.addRow("", self.cleanup_enabled)

        self.cleanup_provider = QComboBox()
        for label, value in CLEANUP_PROVIDERS:
            self.cleanup_provider.addItem(t(label), value)
        self.cleanup_provider.setToolTip(t(
            "OpenRouter is the quickest and the only one that needs nothing "
            "installed. Google AI Studio cleans up on the key speech to text "
            "already uses, and Z.ai on the key a GLM coding plan opens. "
            "llama.cpp runs here, on a model downloaded below. Claude Code, "
            "Codex and Antigravity clean up on the subscription you already "
            "have, without a second key, and take a few seconds longer because "
            "each one opens a session to do it."
        ))
        self.cleanup_provider.currentIndexChanged.connect(self.show_cleaner)
        orr_form.addRow(t("Runs on"), self.cleanup_provider)

        self.cleanup_model = QComboBox()
        self.cleanup_model.setEditable(True)
        self.cleanup_model.addItems(CLEANUP_MODELS)
        self.refresh_models = QPushButton(t("Fetch model list"))
        self.refresh_models.clicked.connect(self._load_models)
        self.cleanup_model_row = row(self.cleanup_model, self.refresh_models)
        orr_form.addRow(t("Model"), self.cleanup_model_row)

        self.cleanup_google_model = QComboBox()
        self.cleanup_google_model.setEditable(True)
        self.cleanup_google_model.addItems(CLEANUP_GOOGLE_MODELS)
        self.refresh_google_models = QPushButton(t("Fetch model list"))
        self.refresh_google_models.clicked.connect(self._load_google_models)
        self.cleanup_google_model_row = row(self.cleanup_google_model,
                                            self.refresh_google_models)
        orr_form.addRow(t("Model"), self.cleanup_google_model_row)

        self.cleanup_zai_model = QComboBox()
        self.cleanup_zai_model.setEditable(True)
        self.cleanup_zai_model.addItems(CLEANUP_ZAI_MODELS)
        self.refresh_zai_models = QPushButton(t("Fetch model list"))
        self.refresh_zai_models.clicked.connect(self._load_zai_models)
        self.cleanup_zai_model_row = row(self.cleanup_zai_model,
                                         self.refresh_zai_models)
        orr_form.addRow(t("Model"), self.cleanup_zai_model_row)

        # One row per provider rather than one box that means a different thing
        # in each: an OpenRouter id and a Claude alias do not belong in the same
        # field, and only the row of whoever is chosen is on screen.
        self.cleanup_claude_model = QComboBox()
        self.cleanup_claude_model.setEditable(True)
        self.cleanup_claude_model.addItems(CLEANUP_CLAUDE_MODELS)
        orr_form.addRow(t("Model"), self.cleanup_claude_model)

        self.cleanup_codex_model = QComboBox()
        self.cleanup_codex_model.setEditable(True)
        self.cleanup_codex_model.addItems([t("Codex's own default")] + CODEX_MODELS)
        orr_form.addRow(t("Model"), self.cleanup_codex_model)

        self.cleanup_agy_model = QComboBox()
        self.cleanup_agy_model.setEditable(True)
        self.cleanup_agy_model.addItems([t("Antigravity's own default")] + AGY_MODELS)
        orr_form.addRow(t("Model"), self.cleanup_agy_model)

        self.cleanup_reasoning = QComboBox()
        for label, value in REASONING_LEVELS:
            self.cleanup_reasoning.addItem(t(label), value)
        self.cleanup_reasoning.setToolTip(
            t("How long a thinking model may reason before it answers. Cleanup is "
              "a light job, so more thinking mostly costs time and tokens. Models "
              "that cannot think ignore this.")
        )
        orr_form.addRow(t("Thinking"), self.cleanup_reasoning)

        self.models_label = QLabel(t("Runs on OpenRouter."))
        self.models_label.setWordWrap(True)
        orr_form.addRow(self.models_label)

        self.local_llm = LocalModelBox(
            ggml.LLAMA, t("On this machine"),
            ggml.llm_quants, ggml.llm_model_path, repos=ggml.llm_repos)
        orr_form.addRow(self.local_llm)

        self.local_llm_gpu = QCheckBox(t("Use the graphics card"))
        self.local_llm_preload = QCheckBox(t("Load the model when Dikte starts"))
        self.local_llm_preload.setToolTip(
            t("An LLM is slower to load than a whisper model and sits in more "
              "memory. Off means it is loaded on the first cleanup instead."))
        self.local_llm_reasoning = QComboBox()
        for label, value in REASONING_LEVELS:
            self.local_llm_reasoning.addItem(t(label), value)
        self.local_llm_reasoning.setToolTip(
            t("A model trained to think will think unless it is told not to, and "
              "spending 300 tokens of reasoning on a comma is 300 tokens of "
              "waiting. Off is what cleanup wants."))
        self.local_llm_options = QWidget()
        llm_form = QFormLayout(self.local_llm_options)

        llm_form.setContentsMargins(0, 0, 0, 0)
        llm_form.addRow("", self.local_llm_gpu)
        llm_form.addRow("", self.local_llm_preload)
        llm_form.addRow(t("Thinking"), self.local_llm_reasoning)
        orr_form.addRow(self.local_llm_options)

        outer.addWidget(orr)

        local_box = QGroupBox(t("Models on this machine"))
        local_form = QFormLayout(local_box)
        self.local_idle_unload = QCheckBox(t("Unload a model that is sitting unused"))
        self.local_idle_unload.setToolTip(
            t("A loaded model holds its memory whether anything is using it or "
              "not: over a gigabyte for whisper, several for an LLM. Unloading "
              "gives that back to the rest of the desktop, and the next "
              "dictation loads it again at the cost of the seconds that takes."))
        self.local_idle_minutes = QSpinBox()
        self.local_idle_minutes.setRange(1, 720)
        self.local_idle_minutes.valueChanged.connect(self._idle_suffix)
        self._idle_suffix(self.local_idle_minutes.value())
        self.local_idle_unload.toggled.connect(self.local_idle_minutes.setEnabled)
        local_form.addRow("", self.local_idle_unload)
        local_form.addRow(t("After"), self.local_idle_minutes)
        outer.addWidget(local_box)
        outer.addStretch(1)

        self._models_loaded.connect(self._on_models_loaded)
        self._google_models_loaded.connect(self._on_google_models_loaded)
        self._zai_models_loaded.connect(self._on_zai_models_loaded)
        self.agy_models.connect(self._offer_agy_models)
        # Set once the window is closed: a list arriving after that would
        # report into a tab that is gone, and take the process with it.
        self._gone = threading.Event()
        # The fetches at open that nobody asked for: their boxes are filled,
        # but the one line under the cleanup box belongs to whoever is chosen.
        self._quiet = set()
        self._transcribe_models_loaded.connect(self._on_transcribe_models_loaded)
        self._test_done.connect(self._on_test_done)

    def _key_row(self, form, provider, placeholder, tester, label=None):
        """A key field, its Test button and the line the answer lands on.

        The field and the pair the answer needs are filed under the provider's
        name, so saving, loading and the test handler find them by name rather
        than through three attributes each. `label` names the row for a
        provider that is not in TRANSCRIBERS and so has no service name there.
        """
        field = QLineEdit()
        field.setEchoMode(QLineEdit.EchoMode.Password)
        field.setPlaceholderText(placeholder)
        button = QPushButton(t("Test"))
        button.clicked.connect(tester)
        answer = QLabel("")
        answer.setWordWrap(True)
        form.addRow(label or cfg.TRANSCRIBERS[provider].service,
                    row(field, button))
        form.addRow("", answer)
        self._key_fields[provider] = field
        self._testers[provider] = (button, answer)
        return field

    def load(self):
        conf = self.conf
        for name, who in cfg.TRANSCRIBERS.items():
            self._key_fields[name].setText(conf[who.key])
            self._models[name] = conf[who.model]
        self._key_fields["zai"].setText(conf["zai_api_key"])
        self._shown_provider = ""
        self.elevenlabs_live.setChecked(bool(conf["elevenlabs_live"]))
        select_data(self.transcribe_provider, conf["transcribe_provider"])
        self._provider_changed()  # selecting index 0 fires no signal
        self._fetch_lists()
        self._load_agy_models()
        self.local_gpu.setChecked(conf["local_gpu"])
        self.local_preload.setChecked(conf["local_preload"])
        self.local_threads.setValue(int(conf["local_threads"]))
        self.local_idle_unload.setChecked(conf["local_idle_unload"])
        self.local_idle_minutes.setValue(int(conf["local_idle_minutes"]))
        self.local_idle_minutes.setEnabled(conf["local_idle_unload"])
        self.local_whisper.load(conf["local_model"])

        self.cleanup_enabled.setChecked(conf["cleanup_enabled"])
        self.cleanup_model.setCurrentText(conf["cleanup_model"])
        self.cleanup_google_model.setCurrentText(conf["cleanup_google_model"])
        self.cleanup_zai_model.setCurrentText(conf["cleanup_zai_model"])
        self.cleanup_claude_model.setCurrentText(conf["cleanup_claude_model"])
        self.cleanup_codex_model.setCurrentText(
            conf["cleanup_codex_model"] or t("Codex's own default")
        )
        self.cleanup_agy_model.setCurrentText(
            conf["cleanup_agy_model"] or t("Antigravity's own default")
        )
        select_data(self.cleanup_provider, conf["cleanup_provider"])
        self.show_cleaner()  # selecting index 0 fires no signal
        select_data(self.cleanup_reasoning, conf["cleanup_reasoning"])
        self.local_llm_gpu.setChecked(conf["local_llm_gpu"])
        self.local_llm_preload.setChecked(conf["local_llm_preload"])
        select_data(self.local_llm_reasoning, conf["local_llm_reasoning"])
        self.local_llm.load(conf["local_llm_model"], conf["local_llm_repo"])

    def entered(self):
        entered = {}
        provider = self.transcribe_provider.currentData() or "local"
        if provider in self._models:
            self._models[provider] = self.transcribe_model.currentText().strip()
        entered["transcribe_provider"] = provider
        entered["elevenlabs_live"] = self.elevenlabs_live.isChecked()
        for name, who in cfg.TRANSCRIBERS.items():
            entered[who.key] = self._key_fields[name].text().strip()
            entered[who.model] = self._models[name].strip() or cfg.DEFAULTS[who.model]
        entered["zai_api_key"] = self._key_fields["zai"].text().strip()
        entered["local_model"] = self.local_whisper.selected()
        entered["local_gpu"] = self.local_gpu.isChecked()
        entered["local_preload"] = self.local_preload.isChecked()
        entered["local_threads"] = self.local_threads.value()
        entered["local_idle_unload"] = self.local_idle_unload.isChecked()
        entered["local_idle_minutes"] = self.local_idle_minutes.value()

        entered["cleanup_enabled"] = self.cleanup_enabled.isChecked()
        entered["cleanup_provider"] = self.cleanup_provider.currentData() or "openrouter"
        entered["cleanup_model"] = self.cleanup_model.currentText().strip()
        entered["cleanup_google_model"] = (
            self.cleanup_google_model.currentText().strip()
            or cfg.DEFAULTS["cleanup_google_model"])
        entered["cleanup_zai_model"] = (
            self.cleanup_zai_model.currentText().strip()
            or cfg.DEFAULTS["cleanup_zai_model"])
        entered["cleanup_claude_model"] = (self.cleanup_claude_model.currentText().strip()
                                           or cfg.DEFAULTS["cleanup_claude_model"])
        codex_cleanup_model = self.cleanup_codex_model.currentText().strip()
        entered["cleanup_codex_model"] = (
            "" if codex_cleanup_model == t("Codex's own default") else codex_cleanup_model
        )
        agy_cleanup_model = self.cleanup_agy_model.currentText().strip()
        entered["cleanup_agy_model"] = (
            "" if agy_cleanup_model == t("Antigravity's own default")
            else agy_cleanup_model
        )
        entered["cleanup_reasoning"] = self.cleanup_reasoning.currentData() or ""
        entered["local_llm_model"] = self.local_llm.selected()
        entered["local_llm_repo"] = self.local_llm.repository()
        entered["local_llm_gpu"] = self.local_llm_gpu.isChecked()
        entered["local_llm_preload"] = self.local_llm_preload.isChecked()
        entered["local_llm_reasoning"] = self.local_llm_reasoning.currentData() or ""
        return entered

    def stop(self):
        """A download running on a thread of its own, told to stop, so the
        part file it was filling is thrown away rather than left there; and
        the model lists still out, told that nobody is listening."""
        self._gone.set()
        for box in (self.local_whisper, self.local_llm):
            box.cancel_download()

    def _deliver(self, signal, *args):
        """What a fetch thread found, to the tab, unless the tab is gone."""
        if not self._gone.is_set():
            signal.emit(*args)

    def _thread_gate(self, signal):
        """A deliverer for a thread that may outlive the tab.

        Everything of the tab it needs is held from before the thread
        started: reading a signal off a wrapper whose Qt side has since
        gone raises before any gate of ours is asked, so nothing of the
        tab is read after the thread begins.
        """
        gone = self._gone

        def deliver(*args):
            if gone.is_set():
                return
            try:
                signal.emit(*args)
            except RuntimeError:
                pass   # the tab went between the gate and the emit

        return deliver

    def _say(self, name, text):
        """The line under the cleanup box, for the fetch of whoever is
        chosen; a fetch at open for somebody else fills its box and says
        nothing."""
        if name in self._quiet:
            self._quiet.discard(name)
            return
        self.models_label.setText(text)

    # ---- the providers -----------------------------------------------------

    def _idle_suffix(self, minutes):
        """The spin box's own noun, since its lowest value is one of them.
        Turkish is handed both and translates them the same: a number there
        is followed by the singular however many it counts."""
        self.local_idle_minutes.setSuffix(
            t(" minute") if minutes == 1 else t(" minutes"))

    def _provider_changed(self):
        """Swap the model box over to the newly chosen provider's own model."""
        if self._shown_provider in TRANSCRIBE_MODELS:
            self._models[self._shown_provider] = self.transcribe_model.currentText().strip()
        provider = self.transcribe_provider.currentData() or "local"
        self._shown_provider = provider
        local = provider == "local"
        self.stt_form.setRowVisible(self.transcribe_model_row, not local)
        self.stt_form.setRowVisible(self.transcribe_status, not local)
        self.stt_form.setRowVisible(self.elevenlabs_live, provider == "elevenlabs")
        self.stt_form.setRowVisible(self.local_whisper, local)
        self.stt_form.setRowVisible(self.local_options, local)
        if local:
            return
        self.transcribe_model.clear()
        self.transcribe_model.addItems(TRANSCRIBE_MODELS[provider])
        self.transcribe_model.setCurrentText(self._models[provider])
        self.transcribe_status.setText("")

    def _fetch_lists(self):
        """Every model list whose key is here, fetched without being asked.

        The buttons stay, for a list gone stale, but a window that opened
        with empty boxes and a Fetch button each was a window asking the
        person to do the fetching. A provider without a key is left alone:
        its list would only come back as the missing key.
        """
        provider = self.transcribe_provider.currentData() or "openai"
        if provider != "local" and self._typed_key(provider)[0]:
            self._load_transcribe_models()
        chosen = self.cleanup_provider.currentData() or "openrouter"
        for name, key, load in (("openrouter", self.conf.openrouter_key(), self._load_models),
                                ("google", self.conf.google_key(), self._load_google_models),
                                ("zai", self.conf.zai_key(), self._load_zai_models)):
            if not key:
                continue
            if name != chosen:
                self._quiet.add(name)
            load()

    def _load_agy_models(self):
        """Ask Antigravity which models it offers, off the interface thread.

        agy answers over the network rather than from a cache, so the couple
        of seconds it takes are spent where nobody is waiting. Skipped when
        agy is not installed, which is also when the built-in list stays on
        screen and nobody is running Antigravity anyway.
        """
        if not shutil.which("agy"):
            return

        deliver = self._thread_gate(self.agy_models)

        def work():
            found = assistant.agy_models()
            if found:
                deliver(found)

        threading.Thread(target=work, daemon=True).start()

    def _offer_agy_models(self, models):
        refill(self.cleanup_agy_model, t("Antigravity's own default"), models)

    def _load_transcribe_models(self):
        """The model list of whichever provider is selected."""
        provider = self.transcribe_provider.currentData() or "openai"
        self.refresh_transcribe_models.setEnabled(False)
        self.transcribe_status.setText(t("Fetching model list…"))
        key, base = self._typed_key(provider)
        service = cfg.TRANSCRIBERS[provider].service

        deliver = self._thread_gate(self._transcribe_models_loaded)

        def work():
            try:
                models = api.models_for(provider, key, base, service,
                                        transcription=True)
                deliver(models, "")
            except api.ApiError as exc:
                deliver([], str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _on_transcribe_models_loaded(self, models, error):
        self.refresh_transcribe_models.setEnabled(True)
        if error:
            self.transcribe_status.setText(t("Could not fetch the list: {error}", error=error))
            return
        current = self.transcribe_model.currentText()
        self.transcribe_model.clear()
        self.transcribe_model.addItems(models)
        self.transcribe_model.setCurrentText(current)
        self.transcribe_status.setText(t("{count} models loaded.", count=len(models)))

    def _load_models(self):
        self.refresh_models.setEnabled(False)
        if "openrouter" not in self._quiet:
            self.models_label.setText(t("Fetching model list…"))
        key = self.openrouter_key.text().strip() or self.conf.openrouter_key()

        deliver = self._thread_gate(self._models_loaded)

        def work():
            try:
                deliver(api.openrouter_models(key), "")
            except api.ApiError as exc:
                deliver([], str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _on_models_loaded(self, models, error):
        self.refresh_models.setEnabled(True)
        if error:
            self._say("openrouter", t("Could not fetch the list: {error}", error=error))
            return
        current = self.cleanup_model.currentText()
        self.cleanup_model.clear()
        self.cleanup_model.addItems(models)
        self.cleanup_model.setCurrentText(current)
        # The Meeting tab offers the same list for the minutes model.
        self.openrouter_models.emit(models)
        self._say("openrouter", t("{count} models loaded.", count=len(models)))

    def _load_google_models(self):
        """The gemini list, off the key speech to text already uses."""
        self.refresh_google_models.setEnabled(False)
        if "google" not in self._quiet:
            self.models_label.setText(t("Fetching the model list…"))
        key = self.google_key.text().strip() or self.conf.google_key()

        deliver = self._thread_gate(self._google_models_loaded)

        def work():
            try:
                deliver(api.google_models(key), "")
            except api.ApiError as exc:
                deliver([], str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _on_google_models_loaded(self, models, error):
        self.refresh_google_models.setEnabled(True)
        if error:
            self._say("google", t("Could not fetch the list: {error}", error=error))
            return
        current = self.cleanup_google_model.currentText()
        self.cleanup_google_model.clear()
        self.cleanup_google_model.addItems(models)
        self.cleanup_google_model.setCurrentText(current)
        self._say("google", t("{count} models loaded.", count=len(models)))

    def _load_zai_models(self):
        """The GLM list, off the key a coding plan opens."""
        self.refresh_zai_models.setEnabled(False)
        if "zai" not in self._quiet:
            self.models_label.setText(t("Fetching the model list…"))
        key = self._key_fields["zai"].text().strip() or self.conf.zai_key()

        deliver = self._thread_gate(self._zai_models_loaded)

        def work():
            try:
                deliver(api.zai_models(key, self.conf["zai_base_url"]), "")
            except api.ApiError as exc:
                deliver([], str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _on_zai_models_loaded(self, models, error):
        self.refresh_zai_models.setEnabled(True)
        if error:
            self._say("zai", t("Could not fetch the list: {error}", error=error))
            return
        current = self.cleanup_zai_model.currentText()
        self.cleanup_zai_model.clear()
        self.cleanup_zai_model.addItems(models)
        self.cleanup_zai_model.setCurrentText(current)
        self._say("zai", t("{count} models loaded.", count=len(models)))

    def _test_openai(self):
        key, base = self._typed_key("openai")
        self._test_key("openai", lambda: t(
            "Connection works. {count} audio models visible.",
            count=len(api.openai_models(key, base)),
        ))

    def _test_groq(self):
        key, base = self._typed_key("groq")
        self._test_key("groq", lambda: t(
            "Connection works. {count} audio models visible.",
            count=len(api.openai_models(key, base, cfg.TRANSCRIBERS["groq"].service)),
        ))

    def _test_openrouter(self):
        key, _ = self._typed_key("openrouter")
        self._test_key("openrouter", lambda: api.openrouter_key_status(key))

    def _test_google(self):
        key, base = self._typed_key("google")
        self._test_key("google", lambda: api.google_key_status(key, base))

    def _test_zai(self):
        # Not a transcriber, so there is no row in TRANSCRIBERS to read the
        # typed key and the base URL out of.
        key = self._key_fields["zai"].text().strip() or self.conf.zai_key()
        self._test_key("zai", lambda: api.zai_key_status(
            key, self.conf["zai_base_url"]))

    def _test_elevenlabs(self):
        key, base = self._typed_key("elevenlabs")
        self._test_key("elevenlabs",
                       lambda: api.elevenlabs_key_status(key, base))

    def _typed_key(self, provider):
        """(key, base URL) for a provider, preferring what is in the field now."""
        who = cfg.TRANSCRIBERS[provider]
        typed = self._key_fields[provider].text().strip()
        return typed or self.conf.api_key(who.key), self.conf[who.url]

    def _test_key(self, provider, ask):
        """Run `ask` off the interface thread and write its answer under the key.

        `ask` returns the line to show, or raises ApiError with the line to show
        instead; either way it is read from a field before the thread starts.
        """
        button, answer = self._testers[provider]
        button.setEnabled(False)
        answer.setText(t("Trying…"))

        deliver = self._thread_gate(self._test_done)

        def work():
            try:
                deliver(provider, True, ask())
            except api.ApiError as exc:
                deliver(provider, False, str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _on_test_done(self, provider, ok, message):
        button, answer = self._testers[provider]
        button.setEnabled(True)
        answer.setText(("✓ " if ok else "✗ ") + message)

    def show_cleaner(self):
        """Only the rows of whoever is chosen to clean up, and a word on
        where the transcript goes; the Meeting tab is told who that is,
        since the minutes follow the same choice."""
        provider = self.cleanup_provider.currentData() or "openrouter"
        # Chosen now, so its own fetch answers aloud: the quiet marker was
        # for the fetch at open, made while another provider was chosen.
        self._quiet.discard(provider)
        self.cleanup_form.setRowVisible(self.cleanup_model_row,
                                        provider == "openrouter")
        self.cleanup_form.setRowVisible(self.cleanup_google_model_row,
                                        provider == "google")
        self.cleanup_form.setRowVisible(self.cleanup_zai_model_row,
                                        provider == "zai")
        self.cleanup_form.setRowVisible(self.cleanup_claude_model,
                                        provider == "claude")
        self.cleanup_form.setRowVisible(self.cleanup_codex_model,
                                        provider == "codex")
        self.cleanup_form.setRowVisible(self.cleanup_agy_model,
                                        provider == "agy")
        self.cleanup_form.setRowVisible(self.cleanup_reasoning,
                                        provider != "local")
        self.cleanup_form.setRowVisible(self.local_llm, provider == "local")
        self.cleanup_form.setRowVisible(self.local_llm_options, provider == "local")
        # The Meeting tab follows the same choice: on OpenRouter the minutes
        # run on the meeting model, and anywhere else on the cleanup's own
        # model. It is told who has the job and on what. The model has to
        # belong to the provider the combo is naming: while the two disagree
        # - a choice made and Save not pressed - the saved setting still
        # holds the last provider's model, and crediting Z.ai with
        # google/gemini-… is misinformation.
        label = {value: name for name, value in
                 CLEANUP_PROVIDERS}.get(provider, provider)
        model = (cleanup.model(self.conf)
                 if provider == cleanup.provider(self.conf)
                 else self._chosen_cleanup_model(provider))
        self.cleaner_changed.emit(provider, label, model)
        binary = cleanup.executable(provider)
        found = shutil.which(binary) if binary else ""
        # Where the words go rather than where the program runs. Transcribing
        # on this machine and cleaning up elsewhere is what ships, so somebody
        # who chose local for privacy still sends the full text of everything
        # they dictate away - and the two settings sit apart with nothing
        # between them saying so.
        if provider == "local":
            self.models_label.setText(t(
                "Runs on this machine, on llama.cpp. Nothing is sent anywhere."))
        elif provider == "google":
            self.models_label.setText(t(
                "The transcript is sent to Google AI Studio, on the key speech "
                "to text already uses."))
        elif provider == "zai":
            self.models_label.setText(t(
                "The transcript is sent to Z.ai, on the key a GLM coding "
                "plan opens."))
        elif not binary:
            self.models_label.setText(t(
                "The transcript is sent to OpenRouter, whatever transcribed it."))
        elif found:
            self.models_label.setText(t(
                "Found: {path}. The transcript is sent to whichever service "
                "it answers to.", path=found))
        else:
            self.models_label.setText(t(
                "{binary} is not on your PATH, so cleanup would fail and the raw "
                "transcript would be pasted. Install it, or pick another one "
                "above.", binary=binary,
            ))

    def _chosen_cleanup_model(self, provider):
        """The model on screen for a provider Save has not heard about yet.

        The same reading of the widgets _save does, blanks filled the same
        way, so the minutes line names the model the choice on screen would
        run on rather than whatever the last saved provider left behind.
        """
        if provider == "google":
            return (self.cleanup_google_model.currentText().strip()
                    or cfg.DEFAULTS["cleanup_google_model"])
        if provider == "zai":
            return (self.cleanup_zai_model.currentText().strip()
                    or cfg.DEFAULTS["cleanup_zai_model"])
        if provider == "claude":
            return self.cleanup_claude_model.currentText().strip() or "haiku"
        if provider == "codex":
            text = self.cleanup_codex_model.currentText().strip()
            return "codex" if not text or text == t("Codex's own default") else text
        if provider == "agy":
            text = self.cleanup_agy_model.currentText().strip()
            return ("agy" if not text or text == t("Antigravity's own default")
                    else text)
        if provider == "local":
            return self.local_llm.selected()
        return self.cleanup_model.currentText().strip()
