"""The API and models tab: the keys, who turns speech into text, and who
cleans the transcript up - hosted, or on a model downloaded here."""

import shutil
import threading

from PyQt6.QtCore import QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QGroupBox, QLabel, QLineEdit,
    QMessageBox,
    QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

import access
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
    # What a faster-whisper server (Speaches) is asked for by name; another
    # server's own list replaces these the moment it is fetched.
    "custom": ["deepdml/faster-whisper-large-v3-turbo-ct2",
               "Systran/faster-whisper-large-v3"],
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
    _models_loaded = pyqtSignal(list, str, int)
    _google_models_loaded = pyqtSignal(list, str, int)
    _zai_models_loaded = pyqtSignal(list, str, int)
    _transcribe_models_loaded = pyqtSignal(list, str, str, int)
    # Which key was tested, whether it worked, and what to write under it.
    _test_done = pyqtSignal(str, bool, str, int)
    # Who is chosen to clean up - the provider, what the box calls it, and
    # the model on screen for it - for the Meeting tab, whose minutes follow
    # the same choice.
    cleaner_changed = pyqtSignal(str, str, str)
    # The OpenRouter list, which the Meeting tab offers for the minutes too.
    openrouter_models = pyqtSignal(list)
    # The models agy offers, asked of it at open: the Agent tab's box is
    # filled from the same answer as the cleanup box here.
    agy_models = pyqtSignal(list)
    _agy_models_failed = pyqtSignal(str)

    def __init__(self, conf):
        super().__init__(conf)
        # Each provider keeps its own transcription model, so switching the
        # provider back and forth never overwrites the other one's.
        self._models = dict.fromkeys(cfg.TRANSCRIBERS, "")
        self._key_fields = {}
        self._key_rows = {}
        self._testers = {}
        self._shown_provider = ""
        self._request_number = 0
        self._operations = {}
        self._transcribe_context = None
        outer = QVBoxLayout(self)

        # Keys first, then the two jobs, because OpenRouter can now do both of
        # them and a key no longer belongs to a single job.
        keys = QGroupBox(t("Provider keys"))
        keys_form = self.keys_form = QFormLayout(keys)
        self.show_all_keys = QCheckBox(t("Show all provider keys"))
        self.show_all_keys.setToolTip(t(
            "Assistant and Meeting can use a different provider. Show all keys to manage theirs."
        ))
        keys_form.addRow("", self.show_all_keys)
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
        # A phrase rather than a brand, so the row is named in the
        # language shown; a server of one's own may take no key at all.
        self.custom_key = self._key_row(
            keys_form, "custom", t("Optional (falls back to CUSTOM_API_KEY)"),
            self._test_custom, label=t("Custom server"))
        self.custom_key_test = self._testers["custom"][0]
        # Not one of the transcribers above, so the row says its own name:
        # this key only ever cleans a transcript up.
        self.zai_key = self._key_row(
            keys_form, "zai", t("… (falls back to ZAI_API_KEY)"),
            self._test_zai, label="Z.ai")
        self.show_all_keys.toggled.connect(self._update_key_visibility)
        outer.addWidget(keys)

        stt = QGroupBox(t("Speech to text"))
        stt_form = QFormLayout(stt)
        self.transcribe_provider = QComboBox()
        for label, value in TRANSCRIBE_PROVIDERS:
            self.transcribe_provider.addItem(t(label), value)
        stt_form.addRow(t("Provider"), self.transcribe_provider)
        # Where the custom server is; on screen only while it is the one chosen.
        self.custom_base_url = QLineEdit()
        self.custom_base_url.setPlaceholderText("https://…/v1")
        self.custom_base_url.setToolTip(t(
            "The address of a server that answers OpenAI's "
            "/audio/transcriptions, up to and including /v1. It has to be "
            "https unless the server is on this machine."))
        self.custom_base_url.textChanged.connect(self._address_changed)
        stt_form.addRow(t("Server address"), self.custom_base_url)
        # Cloudflare Access in front of that server: its service token, kept
        # in the machine's credential store rather than with these settings.
        self.custom_access_id = QLineEdit()
        self.custom_access_id.setPlaceholderText(t("Optional: ….access"))
        self.custom_access_id.setToolTip(t(
            "A Cloudflare Access service token, for a server behind Cloudflare "
            "Access. It goes with every request to the server, beside its key, "
            "and is kept in Windows' Credential Manager, not in the settings file."))
        stt_form.addRow(t("Access client ID"), self.custom_access_id)
        self.custom_access_secret = QLineEdit()
        self.custom_access_secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.custom_access_secret.setToolTip(self.custom_access_id.toolTip())
        stt_form.addRow(t("Access client secret"), self.custom_access_secret)
        self._access_loaded = ("", "")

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

        # Meetings and audio files may be heard elsewhere: dictation on a
        # quick server, an hour of meeting on a more accurate service. Each
        # provider keeps one model, so the box below edits that one.
        self.meeting_provider = QComboBox()
        self.meeting_provider.addItem(t("Same as dictation"), "")
        for label, value in TRANSCRIBE_PROVIDERS:
            self.meeting_provider.addItem(t(label), value)
        self.meeting_provider.setToolTip(t(
            "Where meetings and audio files are transcribed. A long meeting "
            "can go to a more accurate service while dictation stays on a "
            "quick one."))
        stt_form.addRow(t("Meetings and files"), self.meeting_provider)
        self.meeting_transcribe_model = QComboBox()
        self.meeting_transcribe_model.setEditable(True)
        self.meeting_transcribe_model.setToolTip(t(
            "The model meetings and files are heard by on that provider."))
        stt_form.addRow(t("Meeting model"), self.meeting_transcribe_model)

        self.openrouter_file_model = QLineEdit()
        self.openrouter_file_model.setPlaceholderText(t("Default audio file model"))
        self.openrouter_file_model.setToolTip(t(
            "The OpenRouter model for audio files and meeting transcripts. "
            "Leave empty to use the default. Short dictations keep the model above."))
        stt_form.addRow(t("Audio file model"), self.openrouter_file_model)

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

        # On screen wherever Scribe hears anything, dictation or meetings.
        self.scribe_keyterms = QCheckBox(t(
            "Send your names and terms as key terms (20% more on those requests)"))
        self.scribe_keyterms.setToolTip(t(
            "The names and terms under Cleanup rules, and a meeting's invitees, go "
            "to ElevenLabs as words to listen for, so they come out spelled "
            "right. ElevenLabs charges 20% more for a request that carries "
            "them. Off, they still reach the cleanup model as a glossary."))
        stt_form.addRow("", self.scribe_keyterms)

        # Beside the meetings on ElevenLabs, the only work it ever moves.
        self.elevenlabs_cap = QSpinBox()
        self.elevenlabs_cap.setRange(0, cfg.MAX_CAP_MINUTES)
        self.elevenlabs_cap.setSingleStep(60)
        self.elevenlabs_cap.setSuffix(t(" min a month"))
        self.elevenlabs_cap.setSpecialValueText(t("No cap"))
        self.elevenlabs_cap.setToolTip(t(
            "Past this many minutes of ElevenLabs audio in a calendar month, as "
            "counted on this machine, meetings and audio files go to the custom "
            "server, when one is set up. Dictation is never held to it. The "
            "count starts again on the first of the month."))
        stt_form.addRow(t("ElevenLabs cap"), self.elevenlabs_cap)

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
        options_form = self.local_options_form = QFormLayout(self.local_options)
        options_form.setContentsMargins(0, 0, 0, 0)
        options_form.addRow("", self.local_gpu)
        options_form.addRow("", self.local_preload)
        options_form.addRow(t("Threads"), self.local_threads)
        stt_form.addRow(self.local_options)

        self.transcribe_provider.currentIndexChanged.connect(self._provider_changed)
        self.meeting_provider.currentIndexChanged.connect(self._meeting_provider_changed)
        self.elevenlabs_cap.valueChanged.connect(lambda _value: self._meeting_provider_changed())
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

        self.show_local_options = QCheckBox(t("Show advanced local options"))
        self.show_local_options.toggled.connect(self._update_local_options)
        outer.addWidget(self.show_local_options)

        local_box = QGroupBox(t("Models on this machine"))
        local_form = QFormLayout(local_box)
        self.local_models_dir = QLineEdit()
        self.local_models_dir.setReadOnly(True)
        self.local_models_dir.setPlaceholderText(str(ggml.models_dir()))
        self.local_models_dir.setToolTip(t(
            "The shared folder for whisper and llama models. On Windows, choose "
            "an ASCII-only path if your user folder contains characters the local "
            "backend cannot open. Empty uses the default."))
        self.choose_models_dir = QPushButton(t("Choose…"))
        self.choose_models_dir.clicked.connect(self._choose_models_dir)
        self.reset_models_dir = QPushButton(t("Use default"))
        self.reset_models_dir.clicked.connect(lambda: self._set_models_dir(""))
        local_form.addRow(t("Model folder"), row(
            self.local_models_dir, self.choose_models_dir, self.reset_models_dir))
        folder_note = QLabel(t(
            "Downloads use the folder shown here. Save applies it to new runs. "
            "Existing models are not moved; the folder contains whisper and llm subfolders."))
        folder_note.setWordWrap(True)
        local_form.addRow(folder_note)
        for box in (self.local_whisper, self.local_llm):
            box.changed.connect(self._models_dir_buttons)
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
        self.local_idle_box = local_box
        outer.addStretch(1)

        self._models_loaded.connect(self._on_models_loaded)
        self._google_models_loaded.connect(self._on_google_models_loaded)
        self._zai_models_loaded.connect(self._on_zai_models_loaded)
        self.agy_models.connect(self._offer_agy_models)
        self._agy_models_failed.connect(self._on_agy_models_failed)
        # Set once the window is closed: a list arriving after that would
        # report into a tab that is gone, and take the process with it.
        self._gone = threading.Event()
        # The fetches at open that nobody asked for: their boxes are filled,
        # but the one line under the cleanup box belongs to whoever is chosen.
        self._quiet = set()
        self._transcribe_models_loaded.connect(self._on_transcribe_models_loaded)
        self._test_done.connect(self._on_test_done)
        for provider, field in self._key_fields.items():
            field.textChanged.connect(
                lambda _text, provider=provider: self._key_changed(provider))
        self._update_key_visibility()
        self._update_local_options()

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
        holder = row(field, button)
        form.addRow(label or cfg.TRANSCRIBERS[provider].service, holder)
        form.addRow("", answer)
        self._key_fields[provider] = field
        self._key_rows[provider] = holder
        self._testers[provider] = (button, answer)
        return field

    def load(self):
        for kind in tuple(self._operations):
            self._cancel_operation(kind)
        self._transcribe_context = None
        self._quiet.clear()
        for _, answer in self._testers.values():
            answer.setText("")
        conf = self.conf
        self._set_models_dir(conf["models_dir"])
        self._models_dir_buttons()
        for name, who in cfg.TRANSCRIBERS.items():
            self._key_fields[name].setText(conf[who.key])
            self._models[name] = conf[who.model]
        self._key_fields["zai"].setText(conf["zai_api_key"])
        self.custom_base_url.setText(conf["custom_base_url"])
        self._access_loaded = access.load()
        self.custom_access_id.setText(self._access_loaded[0])
        self.custom_access_secret.setText(self._access_loaded[1])
        self.openrouter_file_model.setText(conf["openrouter_file_model"])
        self._shown_provider = ""
        self._shown_meeting = ""
        self.elevenlabs_live.setChecked(bool(conf["elevenlabs_live"]))
        self.scribe_keyterms.setChecked(bool(conf["scribe_keyterms"]))
        self.elevenlabs_cap.setValue(int(conf["elevenlabs_monthly_cap_minutes"] or 0))
        select_data(self.meeting_provider, conf["meeting_transcribe_provider"])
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

    def save_access(self):
        """The Cloudflare Access token into the credential store, if it was
        changed here; not a setting, so it is not in entered(). Raises
        OSError."""
        typed = (self.custom_access_id.text().strip(),
                 self.custom_access_secret.text().strip())
        if typed != self._access_loaded:
            access.save(*typed)
            self._access_loaded = typed

    def entered(self):
        entered = {}
        provider = self.transcribe_provider.currentData() or "local"
        self._keep_models()
        entered["transcribe_provider"] = provider
        entered["meeting_transcribe_provider"] = self.meeting_provider.currentData() or ""
        entered["openrouter_file_model"] = self.openrouter_file_model.text().strip()
        entered["elevenlabs_live"] = self.elevenlabs_live.isChecked()
        entered["scribe_keyterms"] = self.scribe_keyterms.isChecked()
        entered["elevenlabs_monthly_cap_minutes"] = self.elevenlabs_cap.value()
        for name, who in cfg.TRANSCRIBERS.items():
            entered[who.key] = self._key_fields[name].text().strip()
            entered[who.model] = self._models[name].strip() or cfg.DEFAULTS[who.model]
        entered["zai_api_key"] = self._key_fields["zai"].text().strip()
        entered["custom_base_url"] = self.custom_base_url.text().strip()
        entered["local_model"] = self.local_whisper.selected()
        entered["models_dir"] = self.local_models_dir.text()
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

    def _models_dir_buttons(self):
        busy = self.local_whisper.downloading or self.local_llm.downloading
        self.choose_models_dir.setEnabled(not busy)
        self.reset_models_dir.setEnabled(not busy and bool(self.local_models_dir.text()))

    def _set_models_dir(self, directory):
        if self.local_whisper.downloading or self.local_llm.downloading:
            return False
        try:
            chosen = str(ggml.models_dir(directory)) if directory else ""
        except ValueError as exc:
            QMessageBox.warning(self, t("Model folder"), str(exc))
            return False
        self.local_models_dir.setText(chosen)
        self.local_whisper.set_models_dir(chosen)
        self.local_llm.set_models_dir(chosen)
        self._models_dir_buttons()
        return True

    def _choose_models_dir(self):
        chosen = QFileDialog.getExistingDirectory(
            self, t("Model folder"),
            self.local_models_dir.text() or str(ggml.models_dir()))
        if chosen:
            self._set_models_dir(chosen)

    def stop(self):
        """A download running on a thread of its own, told to stop, so the
        part file it was filling is thrown away rather than left there; and
        the model lists still out, told that nobody is listening."""
        self._gone.set()
        for kind in tuple(self._operations):
            self._cancel_operation(kind)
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

    def _begin_operation(self, kind, button, timed_out, timeout_ms=30_000):
        """Give one worker a token and a deadline for restoring its control."""
        self._request_number += 1
        number = self._request_number
        self._operations[kind] = (number, button)
        button.setEnabled(False)
        QTimer.singleShot(timeout_ms,
                          lambda: self._expire_operation(kind, number, timed_out))
        return number

    def _expire_operation(self, kind, number, timed_out):
        if self._finish_operation(kind, number):
            timed_out()
            self._update_key_visibility()

    def _finish_operation(self, kind, number):
        """Ignore workers superseded by a later request or a changed key."""
        if number is None:  # Direct handler calls used by older UI clients.
            return True
        current = self._operations.get(kind)
        if current is None or current[0] != number:
            return False
        self._operations.pop(kind)
        current[1].setEnabled(True)
        return True

    def _cancel_operation(self, kind):
        current = self._operations.pop(kind, None)
        if current is not None:
            current[1].setEnabled(True)

    def _key_changed(self, provider):
        """A response to the old credential must not update a new selection."""
        if f"test:{provider}" in self._operations:
            self._cancel_operation(f"test:{provider}")
            self._testers[provider][1].setText(t("Key changed. Try again."))
            self._update_key_visibility()
        if provider == self.transcribe_provider.currentData():
            if "transcribe" in self._operations:
                self._cancel_operation("transcribe")
                self.transcribe_status.setText(t("Key changed. Fetch again."))
        if provider in ("openrouter", "google", "zai"):
            if provider in self._operations:
                self._cancel_operation(provider)
                if provider == self.cleanup_provider.currentData():
                    self.models_label.setText(t("Key changed. Fetch again."))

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

    def _update_key_visibility(self):
        selected = {self.transcribe_provider.currentData(),
                    self.meeting_provider.currentData(),
                    self.cleanup_provider.currentData()}
        for provider, holder in self._key_rows.items():
            visible = self.show_all_keys.isChecked() or provider in selected
            self.keys_form.setRowVisible(holder, visible)
            answer = self._testers[provider][1]
            self.keys_form.setRowVisible(answer, visible and bool(answer.text()))

    def _update_local_options(self):
        advanced = self.show_local_options.isChecked()
        self.stt_form.setRowVisible(
            self.local_options, advanced and "local" in self._heard_by())
        # Only dictation waits on a model at the press of a key; a meeting
        # is heard at its end, and nothing loads one for it at start.
        self.local_options_form.setRowVisible(
            self.local_preload, self.transcribe_provider.currentData() == "local")
        self.cleanup_form.setRowVisible(
            self.local_llm_options,
            advanced and self.cleanup_provider.currentData() == "local")
        self.local_idle_box.setVisible(advanced)

    def _keep_models(self):
        """What each model box holds, back into its provider's model, before
        either box is filled with another one's."""
        if self._shown_provider in TRANSCRIBE_MODELS:
            self._models[self._shown_provider] = self.transcribe_model.currentText().strip()
        if self._shown_meeting in TRANSCRIBE_MODELS:
            self._models[self._shown_meeting] = self.meeting_transcribe_model.currentText().strip()

    def _heard_by(self):
        """Every provider speech is sent to: dictation's, and the meetings'."""
        return {self.transcribe_provider.currentData() or "local",
                self.meeting_provider.currentData() or ""} - {""}

    def _provider_changed(self):
        """Swap the model box over to the newly chosen provider's own model."""
        self._cancel_operation("transcribe")
        self._keep_models()
        provider = self.transcribe_provider.currentData() or "local"
        self._shown_provider = provider
        local = provider == "local"
        self.stt_form.setRowVisible(self.transcribe_model_row, not local)
        self.stt_form.setRowVisible(self.transcribe_status, not local)
        self.stt_form.setRowVisible(self.elevenlabs_live, provider == "elevenlabs")
        self._show_shared_rows()
        if local:
            return
        self.transcribe_model.clear()
        self.transcribe_model.addItems(TRANSCRIBE_MODELS[provider])
        self.transcribe_model.setCurrentText(self._models[provider])
        self.transcribe_status.setText("")

    def _meeting_provider_changed(self):
        self._keep_models()
        self._show_shared_rows()

    def _show_shared_rows(self):
        """The rows either provider may need, and the meeting model box."""
        heard_by = self._heard_by()
        dictation = self.transcribe_provider.currentData() or "local"
        meetings = self.meeting_provider.currentData() or dictation
        self.stt_form.setRowVisible(self.openrouter_file_model, meetings == "openrouter")
        # A cap sends meetings to the custom server, so its address is
        # wanted beside it though neither side uses that server yet.
        capped = meetings == "elevenlabs" and self.elevenlabs_cap.value() > 0
        self.stt_form.setRowVisible(self.custom_base_url, "custom" in heard_by or capped)
        for field in (self.custom_access_id, self.custom_access_secret):
            self.stt_form.setRowVisible(
                field, ("custom" in heard_by or capped) and access.supported())
        self.stt_form.setRowVisible(self.local_whisper, "local" in heard_by)
        self.stt_form.setRowVisible(self.scribe_keyterms, any(
            api.SPEECH[name].keyterms for name in heard_by if name in api.SPEECH))
        self.stt_form.setRowVisible(self.elevenlabs_cap, meetings == "elevenlabs")
        meeting = self.meeting_provider.currentData() or ""
        own = meeting in TRANSCRIBE_MODELS and meeting != dictation
        self.stt_form.setRowVisible(self.meeting_transcribe_model, own)
        self._shown_meeting = meeting if own else ""
        if own:
            self.meeting_transcribe_model.clear()
            self.meeting_transcribe_model.addItems(TRANSCRIBE_MODELS[meeting])
            self.meeting_transcribe_model.setCurrentText(self._models[meeting])
        self._update_key_visibility()
        self._update_local_options()

    def _fetch_lists(self):
        """Every model list whose key is here, fetched without being asked.

        The buttons stay, for a list gone stale, but a window that opened
        with empty boxes and a Fetch button each was a window asking the
        person to do the fetching. A provider without a key is left alone:
        its list would only come back as the missing key.
        """
        provider = self.transcribe_provider.currentData() or "openai"
        if provider != "local":
            key, base = self._typed_key(provider)
            # A server of one's own may take no key; its address is what
            # says there is somewhere to ask.
            somewhere = base if provider == "custom" else key
            if somewhere:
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
        fail = self._thread_gate(self._agy_models_failed)

        def work():
            try:
                found = assistant.agy_models()
            except TimeoutError:
                fail(t("Request timed out."))
                return
            except Exception:
                fail(t("Unexpected error. Please try again."))
                return
            if found:
                deliver(found)

        threading.Thread(target=work, daemon=True).start()

    def _offer_agy_models(self, models):
        refill(self.cleanup_agy_model, t("Antigravity's own default"), models)

    def _on_agy_models_failed(self, error):
        if self.cleanup_provider.currentData() == "agy":
            self.models_label.setText(t("Could not fetch the list: {error}",
                                        error=error))

    def _load_transcribe_models(self):
        """The model list of whichever provider is selected."""
        provider = self.transcribe_provider.currentData() or "openai"
        key, base = self._typed_key(provider)
        service = t(cfg.TRANSCRIBERS[provider].service)
        number = self._begin_operation(
            "transcribe", self.refresh_transcribe_models,
            lambda: self.transcribe_status.setText(t("Could not fetch the list: {error}",
                                                    error=t("Request timed out."))))
        self._transcribe_context = (provider, key, base, number)
        self.transcribe_status.setText(t("Fetching model list…"))

        deliver = self._thread_gate(self._transcribe_models_loaded)

        def work():
            try:
                models = api.models_for(provider, key, base, service,
                                        transcription=True)
                deliver(models, "", provider, number)
            except api.ApiError as exc:
                deliver([], str(exc), provider, number)
            except TimeoutError:
                deliver([], t("Request timed out."), provider, number)
            except Exception:
                deliver([], t("Unexpected error. Please try again."), provider, number)

        threading.Thread(target=work, daemon=True).start()

    def _on_transcribe_models_loaded(self, models, error, provider=None, number=None):
        if provider is not None:
            if not self._finish_operation("transcribe", number):
                return
            if provider != self.transcribe_provider.currentData():
                return
            key, base = self._typed_key(provider)
            if self._transcribe_context != (provider, key, base, number):
                self.transcribe_status.setText(t("Key changed. Fetch again."))
                return
        else:
            self.refresh_transcribe_models.setEnabled(True)
        if error:
            self.transcribe_status.setText(t("Could not fetch the list: {error}", error=error))
            return
        if not models:
            # A server with no list - whisper.cpp's - takes the model typed
            # in, and that, with the list it had, stays as it was.
            self.transcribe_status.setText(
                t("The server lists no models. Type the model's name."))
            return
        current = self.transcribe_model.currentText()
        self.transcribe_model.clear()
        self.transcribe_model.addItems(models)
        self.transcribe_model.setCurrentText(current)
        self.transcribe_status.setText(t("{count} models loaded.", count=len(models)))

    def _load_models(self):
        number = self._begin_operation(
            "openrouter", self.refresh_models,
            lambda: self._say("openrouter", t("Could not fetch the list: {error}",
                                              error=t("Request timed out."))))
        if "openrouter" not in self._quiet:
            self.models_label.setText(t("Fetching model list…"))
        key = self.openrouter_key.text().strip() or self.conf.openrouter_key()
        base_url = self.conf["openrouter_base_url"]

        deliver = self._thread_gate(self._models_loaded)

        def work():
            try:
                deliver(api.openrouter_models(key, base_url=base_url), "", number)
            except api.ApiError as exc:
                deliver([], str(exc), number)
            except TimeoutError:
                deliver([], t("Request timed out."), number)
            except Exception:
                deliver([], t("Unexpected error. Please try again."), number)

        threading.Thread(target=work, daemon=True).start()

    def _on_models_loaded(self, models, error, number=None):
        if not self._finish_operation("openrouter", number):
            return
        if number is None:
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
        number = self._begin_operation(
            "google", self.refresh_google_models,
            lambda: self._say("google", t("Could not fetch the list: {error}",
                                          error=t("Request timed out."))))
        if "google" not in self._quiet:
            self.models_label.setText(t("Fetching the model list…"))
        key = self.google_key.text().strip() or self.conf.google_key()
        base_url = self.conf["google_base_url"]

        deliver = self._thread_gate(self._google_models_loaded)

        def work():
            try:
                deliver(api.google_models(key, base_url), "", number)
            except api.ApiError as exc:
                deliver([], str(exc), number)
            except TimeoutError:
                deliver([], t("Request timed out."), number)
            except Exception:
                deliver([], t("Unexpected error. Please try again."), number)

        threading.Thread(target=work, daemon=True).start()

    def _on_google_models_loaded(self, models, error, number=None):
        if not self._finish_operation("google", number):
            return
        if number is None:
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
        number = self._begin_operation(
            "zai", self.refresh_zai_models,
            lambda: self._say("zai", t("Could not fetch the list: {error}",
                                       error=t("Request timed out."))))
        if "zai" not in self._quiet:
            self.models_label.setText(t("Fetching the model list…"))
        key = self._key_fields["zai"].text().strip() or self.conf.zai_key()
        base_url = self.conf["zai_base_url"]

        deliver = self._thread_gate(self._zai_models_loaded)

        def work():
            try:
                deliver(api.zai_models(key, base_url), "", number)
            except api.ApiError as exc:
                deliver([], str(exc), number)
            except TimeoutError:
                deliver([], t("Request timed out."), number)
            except Exception:
                deliver([], t("Unexpected error. Please try again."), number)

        threading.Thread(target=work, daemon=True).start()

    def _on_zai_models_loaded(self, models, error, number=None):
        if not self._finish_operation("zai", number):
            return
        if number is None:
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
        base_url = self.conf["openrouter_base_url"]
        self._test_key("openrouter", lambda: api.openrouter_key_status(
            key, base_url=base_url))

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

    def _test_custom(self):
        key, base = self._typed_key("custom")
        self._test_key("custom", lambda: api.key_status(
            "custom", key, base, t("Custom server")))

    def _address_changed(self):
        """A list or a check on its way from the old address must not land
        as the new one's, as with a changed key."""
        if (self.transcribe_provider.currentData() == "custom"
                and "transcribe" in self._operations):
            self._cancel_operation("transcribe")
            self.transcribe_status.setText(t("Address changed. Fetch again."))
        if "test:custom" in self._operations:
            self._cancel_operation("test:custom")
            self._testers["custom"][1].setText(t("Address changed. Try again."))
            self._update_key_visibility()

    def _typed_key(self, provider):
        """(key, base URL) for a provider, preferring what is in the field now
        - the custom server's address too, which has a field of its own."""
        who = cfg.TRANSCRIBERS[provider]
        typed = self._key_fields[provider].text().strip()
        base = (self.custom_base_url.text().strip() if provider == "custom"
                else self.conf[who.url])
        return typed or self.conf.api_key(who.key), base

    def _test_key(self, provider, ask):
        """Run `ask` off the interface thread and write its answer under the key.

        `ask` returns the line to show, or raises ApiError with the line to show
        instead; either way it is read from a field before the thread starts.
        """
        button, answer = self._testers[provider]
        number = self._begin_operation(
            f"test:{provider}", button,
            lambda: answer.setText("✗ " + t("Request timed out.")),
            timeout_ms=70_000 if provider == "elevenlabs" else 30_000)
        answer.setText(t("Trying…"))
        self._update_key_visibility()

        deliver = self._thread_gate(self._test_done)

        def work():
            try:
                deliver(provider, True, ask(), number)
            except api.ApiError as exc:
                deliver(provider, False, str(exc), number)
            except TimeoutError:
                deliver(provider, False, t("Request timed out."), number)
            except Exception:
                deliver(provider, False, t("Unexpected error. Please try again."),
                        number)

        threading.Thread(target=work, daemon=True).start()

    def _on_test_done(self, provider, ok, message, number=None):
        if not self._finish_operation(f"test:{provider}", number):
            return
        button, answer = self._testers[provider]
        button.setEnabled(True)
        answer.setText(("✓ " if ok else "✗ ") + message)
        self._update_key_visibility()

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
        self._update_key_visibility()
        self._update_local_options()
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
