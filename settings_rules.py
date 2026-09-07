"""The Cleanup rules tab: what the cleanup model is told, and the words
that become marks."""

from PyQt6.QtWidgets import QCheckBox, QLabel, QPlainTextEdit, QTabWidget, QVBoxLayout

import config as cfg
from i18n import t
from settings_widgets import Tab, prompt_page


class RulesTab(Tab):

    def __init__(self, conf):
        super().__init__(conf)
        layout = QVBoxLayout(self)

        self.spoken_punctuation = QCheckBox(
            t("Turn spoken words into punctuation"))
        self.spoken_punctuation.setToolTip(t(
            "Saying the word for a mark leaves the mark. A Turkish dictation "
            "hears nokta, virgül, soru işareti, ünlem, iki nokta, noktalı "
            "virgül, açık parantez, kapat parantezi, yeni satır, yeni "
            "paragraf; an English one period, comma, question mark, "
            "exclamation mark, semicolon, open and close parenthesis, new "
            "line, new paragraph. Which of the two is heard follows the "
            "Speech language setting; a language not listed hears both. The "
            "words for a dash and the English word for a colon are ordinary "
            "words in a sentence as well, so they are never swapped; nokta, "
            "period and comma are swapped anyway, which is the trade every "
            "dictation tool makes. Dictations only — meetings, files and the "
            "agent are untouched. The swap happens on this machine, before "
            "the cleanup model runs, and costs nothing. Off means the words "
            "stay words. Words of your own can be added in the config file, "
            "as spoken_punctuation_extra lines."))
        layout.addWidget(self.spoken_punctuation)

        # Two jobs, two sets of rules: dictation is rewritten for reading, an
        # audio file becomes subtitles that have to stay in sync with the voice.
        inner = QTabWidget()
        self.cleanup_prompt = prompt_page(
            inner, t("Dictation"),
            t("System instruction given to the cleanup model. This is where you "
              "decide how much it may touch your words."),
            cfg.default_cleanup_prompt,
        )
        self.file_cleanup_prompt = prompt_page(
            inner, t("Audio file"),
            t("Used instead when an audio or video file is cleaned up. It is "
              "written for subtitles: lines stay where they are, nothing is "
              "shortened, and misheard words are repaired from the context."),
            cfg.default_file_cleanup_prompt,
        )
        layout.addWidget(inner, 1)

        hint = QLabel(t("Names and terms you say often (optional). They go to the "
                        "transcription model as a hint, and to the cleanup model as a "
                        "glossary, so it can repair the ones that still come out wrong."))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.transcribe_prompt = QPlainTextEdit()
        self.transcribe_prompt.setMaximumHeight(90)
        layout.addWidget(self.transcribe_prompt)

    def load(self):
        conf = self.conf
        self.spoken_punctuation.setChecked(conf["spoken_punctuation"])
        self.cleanup_prompt.setPlainText(conf["cleanup_prompt"] or cfg.default_cleanup_prompt())
        self.file_cleanup_prompt.setPlainText(
            conf["file_cleanup_prompt"] or cfg.default_file_cleanup_prompt()
        )
        self.transcribe_prompt.setPlainText(conf["transcribe_prompt"])

    def entered(self):
        # Store an empty prompt when it matches the default, so switching the
        # interface language also switches the prompt language.
        prompt = self.cleanup_prompt.toPlainText().strip()
        file_prompt = self.file_cleanup_prompt.toPlainText().strip()
        return {
            "cleanup_prompt": "" if prompt == cfg.default_cleanup_prompt() else prompt,
            "file_cleanup_prompt": ("" if file_prompt == cfg.default_file_cleanup_prompt()
                                    else file_prompt),
            "transcribe_prompt": self.transcribe_prompt.toPlainText().strip(),
            "spoken_punctuation": self.spoken_punctuation.isChecked(),
        }
