"""The two windows, on Qt's offscreen platform.

Not a look at the pixels: what these hold onto is the round trip through the
settings window. Every tab loads a setting into a widget and writes it back on
save, so a setting added to one half and not the other is silently reset the
next time anybody presses Save. That is the failure this catches.
"""

import os
from pathlib import Path
import threading
import time
import types
import unittest
from unittest import mock

from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont, QFontDatabase, QPalette
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QApplication, QDialogButtonBox, QLineEdit, QMessageBox, QScrollArea, QTabWidget,
)

import assistant
import audio
import cleanup
import config as cfg
import theme
import ggml
import hotkey
import i18n
import meeting
import overlay as overlay_module
import settings_api
import settings_meeting
import settings_minutes
import settings_profiles
import settings_shortcuts
import settings_ui
import settings_widgets
from i18n import t
from settings_widgets import select_data
from tests.support import (
    DikteTest,
    linux_only,
    only_these_tools,
    windows_only,
)

# One application for the whole run; Qt allows no second one.
_app = QApplication.instance() or QApplication([])


# A valid non-default value for every setting the window shows. Anything the
# window does not touch is left out: the round trip cannot lose what it never
# reads.
CHANGED = {
    "ui_language": "tr",
    "ui_theme": "dracula",
    "language": "tr",
    "auto_paste": False,
    "paste_shortcut": "ctrl+shift+v",
    "restore_clipboard": True,
    "overlay_corner": "top-right",
    "overlay_screen": "DP-9",
    "max_seconds": 120,
    "vad_stop_seconds": 2.5,
    "skip_silent": False,
    "silence_db": -42.0,
    "filter_hallucinations": False,
    "keep_audio": True,
    "openai_api_key": "sk-test-key",
    "groq_api_key": "gsk-test-key",
    "openrouter_api_key": "sk-or-test-key",
    "google_api_key": "AIza-test-key",
    "transcribe_provider": "openrouter",
    "transcribe_model": "whisper-1",
    "groq_transcribe_model": "whisper-large-v3",
    "openrouter_transcribe_model": "openai/whisper-1",
    "google_transcribe_model": "gemini-3.5-flash-lite",
    "elevenlabs_api_key": "sk_eleven-test-key",
    "elevenlabs_transcribe_model": "scribe_v1",
    "elevenlabs_live": True,
    "scribe_keyterms": False,
    "custom_base_url": "https://stt.example/v1",
    "custom_api_key": "custom-test-key",
    "custom_transcribe_model": "Systran/faster-whisper-large-v3",
    "cleanup_enabled": False,
    "spoken_punctuation": False,
    "cleanup_provider": "local",
    "cleanup_model": "some/other-model",
    "cleanup_google_model": "gemini-2.5-flash",
    "cleanup_zai_model": "glm-4.5-flash",
    "zai_api_key": "zk-test-key",
    "cleanup_claude_model": "opus",
    "cleanup_codex_model": "gpt-5",
    "cleanup_agy_model": "gemini-3.7-flash-low",
    "cleanup_reasoning": "high",
    "local_model": "ggml-small.bin",
    "local_gpu": False,
    "local_preload": False,
    "local_threads": 6,
    "local_idle_unload": False,
    "local_idle_minutes": 25,
    "local_llm_model": "gemma-3-4b-it-Q4_K_M.gguf",
    "local_llm_repo": "ggml-org/gemma-4-E2B-it-GGUF",
    "local_llm_gpu": False,
    "local_llm_preload": True,
    "local_llm_reasoning": "low",
    "cleanup_prompt": "Only fix the punctuation.",
    "file_cleanup_prompt": "Keep the stamps where they are.",
    "transcribe_prompt": "Paraşüt, OpenFrame",
    "assistant_provider": "codex",
    "assistant_model": "opus",
    "assistant_permission_mode": "manual",
    "assistant_disallowed_tools": "Bash, WebFetch",
    "assistant_codex_model": "gpt-5",
    "assistant_codex_sandbox": "read-only",
    "assistant_agy_model": "gemini-3.1-pro-low",
    "assistant_openrouter_model": "some/agent-model",
    "assistant_reasoning": "high",
    "assistant_dir": "/tmp",
    "assistant_timeout": 600,
    "assistant_session_minutes": 90,
    "assistant_paste": False,
    "assistant_cleanup": True,
    "assistant_prompt": "Answer in one sentence.",
    "assistant_shortcut": "Meta+A",
    "selection_assist": True,
    "selection_assist_shortcut": "Ctrl+Shift+J",
    "meeting_self_name": "Yusuf",
    "meeting_other_name": "Ayşe",
    "meeting_participants": "Mehmet",
    "meeting_model": "some/meeting-model",
    "meeting_reasoning": "medium",
    "meeting_language": "tr",
    "meeting_cleanup": False,
    "meeting_max_seconds": 7200,
    "meeting_keep_audio": True,
    "meeting_shortcut": "Meta+M",
    "meeting_prompt": "Write it as bullet points.",
    "file_timestamps": True,
    "file_cleanup": False,
    "shortcut": "Ctrl+Alt+Space",
    "cancel_shortcut": "Meta+Shift+Space",
    "evdev_hotkey": True,
    "history_limit": 50,
    "profiles": [{"match": "*teams*", "language": "tr",
                  "paste_shortcut": "ctrl+shift+v", "rules": "Keep it informal."}],
}


class MinutesRecordingWarnings(DikteTest):
    def setUp(self):
        super().setUp()
        self.conf = self.config()
        self.base = "20260930-120000"
        self.worker = meeting.MeetingPipeline(self.conf)
        settings_minutes.DRAFTS.pending = False   # one test's draft is not the next's
        self.tab = settings_minutes.MinutesTab(self.conf, self.worker)
        self.addCleanup(self.tab.deleteLater)
        self.addCleanup(self.tab.close)

    def test_completed_minutes_still_show_partial_recording_after_reload(self):
        row = dict(meeting.new_entry(self.base, 120), status="done",
                   title="Kickoff", recording_issues=[{
                       "channel": "system", "start": 30, "end": 35,
                       "reason": "device changed",
                   }])
        cfg.save_meeting(row)
        self.tab.load()
        self.assertIn("Recording gaps", self.tab.minutes_list.item(0).text())
        self.assertFalse(self.tab.minutes_warning.isHidden())
        self.assertIn("System audio: 00:30 - 00:35", self.tab.minutes_warning.text())
        self.assertFalse(self.tab.minutes_retry.isEnabled())
        self.tab._on_minutes_progress(self.base, "Writing the minutes")
        self.tab._on_minutes_finished(self.base, "Kickoff")
        self.assertEqual(self.tab.minutes_status.text(), "Done: Kickoff")
        self.assertIn("Some audio is missing.", self.tab.minutes_warning.text())
        self.assertFalse(self.tab.minutes_warning.isHidden())

    def written_up(self, status="done"):
        cfg.save_meeting(dict(meeting.new_entry(self.base, 120), status=status,
                              title="Kickoff", participants="Ali\nAyşe"))
        doc_path, _ = cfg.meeting_paths(self.base)
        doc_path.parent.mkdir(parents=True, exist_ok=True)
        doc_path.write_text(meeting.build_document(
            "Kickoff", "2026-09-30 12:00", 120, "## Summary\nGood.", "[00:00] Me: hi"),
            encoding="utf-8")
        self.tab.load()

    def mail(self, **draft):
        class Inline:
            def __init__(self, target, args=(), daemon=None):
                self.run = lambda: target(*args)

            def start(self):
                self.run()

        with mock.patch.object(settings_minutes.outlook, "draft_mail", **draft) as call, \
                mock.patch.object(settings_minutes.threading, "Thread", Inline):
            self.tab.minutes_mail.click()
        return call

    def test_written_up_minutes_open_as_a_mail_draft(self):
        self.written_up()
        self.assertTrue(self.tab.minutes_mail.isEnabled())
        call = self.mail()
        to, subject, html = call.call_args.args
        self.assertEqual((to, subject), (["Ali", "Ayşe"], "Kickoff"))
        self.assertIn("Good.", html)
        self.assertEqual(self.tab.minutes_status.text(), "A draft is open in Outlook.")

    def test_an_outlook_it_cannot_reach_is_said_on_the_tab(self):
        self.written_up()
        import outlook
        self.mail(side_effect=outlook.Unavailable("Outlook is not running."))
        self.assertEqual(self.tab.minutes_status.text(), "Outlook is not running.")

    def test_a_failure_draft_mail_did_not_word_still_frees_the_button(self):
        self.written_up()
        self.mail(side_effect=RuntimeError("boom"))
        self.assertEqual(self.tab.minutes_status.text(), "Outlook did not make the draft: boom")
        self.assertTrue(self.tab.minutes_mail.isEnabled())

    def test_one_draft_at_a_time(self):
        """Outlook can take seconds to answer, and a second click meanwhile
        opened a second draft (found in review). The button comes back with
        the answer, a draft or a failure alike."""
        import outlook
        self.written_up()
        pending = []

        class Later:
            def __init__(self, target, args=(), daemon=None):
                pending.append(target)

            def start(self):
                pass

        for answer in ({}, {"side_effect": outlook.Unavailable("Outlook is not running.")}):
            with mock.patch.object(settings_minutes.outlook, "draft_mail", **answer) as call, \
                    mock.patch.object(settings_minutes.threading, "Thread", Later):
                self.tab.minutes_mail.click()
                self.assertFalse(self.tab.minutes_mail.isEnabled())
                self.tab.load()     # a reload meanwhile does not bring it back
                self.tab.minutes_mail.click()
                self.assertFalse(self.tab.minutes_mail.isEnabled())
                pending.pop()()
                self.assertEqual(pending, [])
                self.assertEqual(call.call_count, 1)
            self.assertTrue(self.tab.minutes_mail.isEnabled())

    def test_one_draft_at_a_time_across_a_reopened_window(self):
        """The settings window is made anew each time it opens: a draft still
        on its way keeps the new tab's button off, and its answer reaches
        that tab, though the one it was asked from is gone (found in review)."""
        from PyQt6 import sip
        self.written_up()
        pending = []

        class Later:
            def __init__(self, target, args=(), daemon=None):
                pending.append(target)

            def start(self):
                pass

        first = settings_minutes.MinutesTab(self.conf, self.worker)
        first.load()
        with mock.patch.object(settings_minutes.outlook, "draft_mail") as call, \
                mock.patch.object(settings_minutes.threading, "Thread", Later):
            first.minutes_mail.click()
            again = settings_minutes.MinutesTab(self.conf, self.worker)
            self.addCleanup(again.deleteLater)
            again.load()
            self.assertFalse(again.minutes_mail.isEnabled())
            again.minutes_mail.click()
            sip.delete(first)    # the window it was asked from, closed
            pending.pop()()
        self.assertEqual(call.call_count, 1)
        self.assertTrue(again.minutes_mail.isEnabled())
        self.assertEqual(again.minutes_status.text(), "A draft is open in Outlook.")

    def test_written_minutes_whose_file_is_gone_are_said_to_be_missing(self):
        self.written_up()
        cfg.meeting_paths(self.base)[0].unlink()
        call = self.mail()
        call.assert_not_called()
        self.assertIn("The minutes file is missing", self.tab.minutes_status.text())

    def test_minutes_not_written_yet_cannot_be_mailed(self):
        self.written_up(status="transcribed")
        self.assertFalse(self.tab.minutes_mail.isEnabled())

    def test_warning_remains_with_no_document_and_pipeline_failure(self):
        row = dict(meeting.new_entry(self.base, 120), recording_error="capture failed")
        cfg.save_meeting(row)
        self.tab.load()
        self.assertTrue(self.tab.minutes_retry.isEnabled())
        self.tab._on_minutes_failed(self.base, "service unavailable")
        self.assertEqual(self.tab.minutes_status.text(), "Failed: service unavailable")
        self.assertIn("Recording interrupted", self.tab.minutes_list.item(0).text())
        self.assertIn("capture failed", self.tab.minutes_warning.text())
        self.assertFalse(self.tab.minutes_warning.isHidden())

    def test_selecting_a_complete_recording_clears_the_previous_warning(self):
        cfg.save_meeting(dict(meeting.new_entry(self.base, 120),
                              recording_error="capture failed"))
        self.tab.load()
        self.assertFalse(self.tab.minutes_warning.isHidden())
        cfg.save_meeting(dict(meeting.new_entry("20260930-130000", 60), status="done"))
        self.tab.load()
        self.tab.minutes_list.setCurrentRow(0)
        self.assertTrue(self.tab.minutes_warning.isHidden())
        self.assertEqual(self.tab.minutes_warning.text(), "")
        cfg.delete_meetings([self.base, "20260930-130000"])
        self.tab.load()
        self.assertTrue(self.tab.minutes_warning.isHidden())


class Settings(DikteTest):
    def setUp(self):
        super().setUp()
        # No pactl, no model lists over the network, and no modal dialogue
        # waiting for somebody to press OK.
        self.enterContext(only_these_tools())
        self.enterContext(mock.patch.object(QMessageBox, "information"))
        self.enterContext(mock.patch.object(settings_api.ApiTab, "_load_models"))
        self.enterContext(mock.patch.object(settings_api.ApiTab, "_load_transcribe_models"))
        self.enterContext(mock.patch.object(settings_api.ApiTab, "_load_google_models"))
        self.enterContext(mock.patch.object(settings_api.ApiTab, "_load_zai_models"))
        # The local model boxes list what is on offer when they are shown, on
        # threads of their own; the catalogue is faked so those threads answer
        # at once and never reach for the network, whose test-side refusal
        # printed as an exception nobody counted.
        self.enterContext(mock.patch.object(ggml, "whisper_models", return_value=[]))
        self.enterContext(mock.patch.object(ggml, "llm_repos", return_value=[]))
        self.enterContext(mock.patch.object(ggml, "llm_quants", return_value=[]))
        # The lists are fetched at open for every key that is here, and a
        # key in this shell's environment would be one.
        self.enterContext(mock.patch.dict(os.environ, {
            name: "" for name in os.environ if name.endswith("_API_KEY")}))
        self.enterContext(mock.patch.object(hotkey, "APPLICATIONS_DIR",
                                            self.path("applications")))
        self.enterContext(mock.patch.object(hotkey, "SHORTCUTS_FILE",
                                            self.path("kglobalshortcutsrc")))

    def window(self, conf):
        window = settings_ui.SettingsWindow(conf)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        return window

    def test_the_access_token_is_kept_apart_from_the_settings(self):
        """Cloudflare Access' service token goes beside the custom server's
        address, and into the machine's credential store, never config.json."""
        import access
        access.save("abc.access", "s3cret")
        self.addCleanup(access.save, "", "")
        window = self.window(self.config(transcribe_provider="custom",
                                         custom_base_url="https://stt.example/v1"))
        api_tab = window.api
        self.assertTrue(api_tab.stt_form.isRowVisible(api_tab.custom_access_id))
        self.assertEqual(api_tab.custom_access_id.text(), "abc.access")
        self.assertEqual(api_tab.custom_access_secret.text(), "s3cret")
        self.assertEqual(api_tab.custom_access_secret.echoMode(), QLineEdit.EchoMode.Password)
        api_tab.custom_access_id.setText("new.access")
        window._save()
        self.assertEqual(access.load(), ("new.access", "s3cret"))
        stored = cfg.CONFIG_FILE.read_text(encoding="utf-8")
        self.assertNotIn("new.access", stored)
        self.assertNotIn("s3cret", stored)
        api_tab.custom_access_id.setText("")
        api_tab.custom_access_secret.setText("")
        window._save()
        self.assertEqual(access.load(), ("", ""))

    def test_the_access_token_is_on_screen_only_beside_the_custom_server(self):
        window = self.window(self.config(transcribe_provider="openai"))
        api_tab = window.api
        self.assertFalse(api_tab.stt_form.isRowVisible(api_tab.custom_access_id))
        self.assertFalse(api_tab.stt_form.isRowVisible(api_tab.custom_access_secret))
        select_data(api_tab.meeting_provider, "custom")
        self.assertTrue(api_tab.stt_form.isRowVisible(api_tab.custom_access_id))
        self.assertTrue(api_tab.stt_form.isRowVisible(api_tab.custom_access_secret))

    def test_every_provider_can_be_picked_without_taking_the_window_with_it(self):
        """The provider box is built from cfg.TRANSCRIBERS and what picking one
        reaches for afterwards is not, so a provider added to the first and not
        to the second closes the window the moment somebody chooses it."""
        window = self.window(cfg.Config())
        box = window.api.transcribe_provider
        self.assertEqual(box.count(), len(cfg.TRANSCRIBERS) + 1)   # and local
        for index in range(box.count()):
            with self.subTest(provider=box.itemData(index)):
                box.setCurrentIndex(index)

    def test_every_provider_starts_the_model_box_off_with_something(self):
        """An empty editable box on a provider that takes any id is a box
        nobody can guess what to type into."""
        for name in cfg.TRANSCRIBERS:
            with self.subTest(provider=name):
                self.assertTrue(settings_api.TRANSCRIBE_MODELS.get(name))

    def test_the_window_carries_the_application_icon(self):
        """The one in the corner of the title bar and on the taskbar button.
        Nothing set it, so both showed the stock one Windows gives a program
        that never said - and the icon on the executable is a different thing
        that does not reach a running window."""
        window = self.window(self.config())
        self.assertFalse(window.windowIcon().isNull())

    def test_the_window_opens_with_every_tab_on_it(self):
        window = self.window(cfg.Config())
        tabs = window.findChildren(QTabWidget)[0]
        self.assertEqual(tabs.count(), 10)
        self.assertEqual(window.windowTitle(), "Dikte Settings")

    def test_categories_and_save_fit_a_small_desktop_window(self):
        font_path = Path("C:/Windows/Fonts/segoeui.ttf")
        if font_path.exists():
            self.addCleanup(_app.setFont, QFont(_app.font()))
            font_id = QFontDatabase.addApplicationFont(str(font_path))
            self.assertGreaterEqual(font_id, 0)
            _app.setFont(QFont("Segoe UI", 9))
        conf = self.config(ui_theme="nord", transcribe_provider="openai",
                           openai_api_key="sk-test")
        window = self.window(conf)
        window.resize(800, 600)
        window.show()
        _app.processEvents()
        self.assertLessEqual(window.height(), 600)
        self.assertEqual(window.category_list.count(), 10)
        self.assertEqual(window.category_list.currentRow(), window.tabs.currentIndex())
        window.category_list.setFocus()
        QTest.keyClick(window.category_list, Qt.Key.Key_Down)
        self.assertEqual(window.tabs.currentIndex(), 1)
        for index in range(10):
            window.category_list.setCurrentRow(index)
            _app.processEvents()
            self.assertEqual(window.tabs.currentIndex(), index)
        self.assertTrue(all(isinstance(window.tabs.widget(i), QScrollArea)
                            for i in range(10)))
        save = window.findChildren(QDialogButtonBox)[0]
        self.assertLess(save.mapTo(window, save.rect().bottomRight()).y(),
                        window.height())

    def test_every_tab_answers_for_settings_of_its_own(self):
        """Save reads one dictionary off the tabs together, so two tabs
        claiming the same key would have one silently overrule the other,
        and a key no tab claims would never be written."""
        window = self.window(cfg.Config())
        claimed = {}
        for tab in window.pages:
            for key in tab.entered():
                self.assertNotIn(key, claimed,
                                 f"{key} is read by two tabs: {claimed.get(key)}"
                                 f" and {type(tab).__name__}")
                claimed[key] = type(tab).__name__
        self.assertEqual(set(claimed), set(window._snapshot))

    def on(self, platform):
        """The Meeting tab built as it is on `platform`, and nothing else."""
        return mock.patch.object(settings_meeting, "sys",
                                 types.SimpleNamespace(platform=platform))

    def test_the_meeting_tab_keeps_the_teams_choice(self):
        self.write_config({"teams_meetings": "auto", "teams_outlook": False})
        with self.on("win32"):
            window = self.window(cfg.Config())
        tab = window.meeting
        self.assertEqual(
            [tab.teams_meetings.itemText(i) for i in range(tab.teams_meetings.count())],
            [t("Off"), t("Ask"), t("Start automatically")])
        self.assertEqual(tab.teams_meetings.currentData(), "auto")
        self.assertFalse(tab.teams_outlook.isChecked())
        window._save()
        self.assertEqual(self.read_config_file()["teams_meetings"], "auto")
        select_data(tab.teams_meetings, "off")
        tab.teams_outlook.setChecked(True)
        window._save()
        stored = self.read_config_file()
        self.assertEqual(stored["teams_meetings"], "off")
        self.assertTrue(stored["teams_outlook"])

    def test_teams_is_offered_on_windows_alone(self):
        """Only Windows has Teams' desktop app to watch; elsewhere a Save
        passes the two settings through untouched."""
        self.write_config({"teams_meetings": "auto"})
        with self.on("linux"):
            window = self.window(cfg.Config())
        self.assertIsNone(window.meeting.teams_meetings)
        self.assertNotIn("teams_meetings", window.meeting.entered())
        self.assertNotIn("teams_outlook", window.meeting.entered())
        window._save()
        self.assertEqual(self.read_config_file()["teams_meetings"], "auto")

    def test_an_openrouter_model_list_reaches_the_meeting_tab_too(self):
        """One fetch serves both boxes that offer OpenRouter models."""
        window = self.window(cfg.Config())
        window.api._on_models_loaded(["a/model", "b/model"], "")
        for box in (window.api.cleanup_model, window.meeting.meeting_model):
            with self.subTest(box=box):
                self.assertEqual([box.itemText(i) for i in range(box.count())],
                                 ["a/model", "b/model"])

    def test_closing_the_window_reaches_every_tab(self):
        window = self.window(self.config())
        stopped = []
        for tab in window.pages:
            self.patch_attr(tab, "stop", lambda tab=tab: stopped.append(tab))
        window.show()
        window.close()
        self.assertEqual(stopped, list(window.pages))

    def test_saving_without_touching_anything_changes_nothing(self):
        """Every widget has to load what is stored, or Save writes its default
        over it. This says so for the whole table at once."""
        conf = cfg.Config()
        before = dict(conf.data)
        self.window(conf)._save()
        self.assertEqual(conf.data, before)

    def test_a_save_that_could_not_write_says_so_instead_of_crashing(self):
        """An icacls refusal or a full disk came out of conf.save() as an
        OSError nobody caught: the hook printed it, no box appeared, and the
        merged values sat in memory until a restart lost them."""
        conf = cfg.Config()
        window = self.window(conf)
        original = dict(conf.data)
        window.general.max_seconds.setValue(120)
        with mock.patch.object(cfg.Config, "save", side_effect=OSError("disk full")), \
                mock.patch.object(QMessageBox, "warning") as warned, \
                mock.patch.object(QMessageBox, "information") as saved:
            window._save()
        warned.assert_called_once()
        self.assertIn("disk full", warned.call_args.args[2])
        saved.assert_not_called()
        self.assertEqual(conf.data, original)
        self.assertEqual(window.general.max_seconds.value(), 120)
        window._save()
        self.assertEqual(conf["max_seconds"], 120)

    def test_the_theme_a_save_chooses_paints_the_open_window(self):
        """A palette that only landed after a close and a reopen read as a
        setting that did nothing - which is exactly how it was first
        reported, from this window."""
        conf = cfg.Config()
        window = self.window(conf)
        self.assertEqual(window.styleSheet(), "")
        window.general.ui_theme.setCurrentIndex(
            window.general.ui_theme.findData("nord"))
        window._save()
        self.assertIn(theme.palette("nord")["base"], window.styleSheet())
        window.general.ui_theme.setCurrentIndex(
            window.general.ui_theme.findData("system"))
        window._save()
        self.assertEqual(window.styleSheet(), "")

    def test_going_back_to_the_system_look_puts_the_platform_palette_back(self):
        """Stylesheet and palette are put back in that order, or the
        stylesheet's re-polish clobbers the palette just restored: the
        window kept the navy of the theme the user had just left, its
        labels black on it. The home was mended for this; this window was
        not."""
        conf = cfg.Config()
        window = self.window(conf)
        before = window.palette().color(QPalette.ColorRole.Window).name()
        window.general.ui_theme.setCurrentIndex(
            window.general.ui_theme.findData("nord"))
        window._save()
        self.assertNotEqual(
            window.palette().color(QPalette.ColorRole.Window).name(), before)
        window.general.ui_theme.setCurrentIndex(
            window.general.ui_theme.findData("system"))
        window._save()
        self.assertEqual(
            window.palette().color(QPalette.ColorRole.Window).name(), before)

    def test_remembering_the_file_choices_keeps_a_change_made_outside(self):
        """The Audio file tab saves its two switches without the Save button,
        and did so by writing the whole table back the way Save did before
        the merge: a setting changed on the command line while the window
        stood open was reverted by ticking a box."""
        window = self.window(cfg.Config())
        self.write_config({"cleanup_model": "changed/outside"})
        window.file.file_timestamps.setChecked(True)
        window.file.remember()
        stored = self.read_config_file()
        self.assertEqual(stored["cleanup_model"], "changed/outside")
        self.assertTrue(stored["file_timestamps"])

    def test_installing_a_shortcut_keeps_a_change_made_outside(self):
        window = self.window(cfg.Config())
        self.write_config({"cleanup_model": "changed/outside"})
        with mock.patch.object(hotkey, "conflicting_shortcuts",
                               return_value=[]), \
                mock.patch.object(hotkey, "install_shortcut",
                                  return_value=(True, "installed")):
            window.shortcuts.install("toggle")
        stored = self.read_config_file()
        self.assertEqual(stored["cleanup_model"], "changed/outside")
        self.assertEqual(stored["shortcut"], hotkey.DEFAULT_TOGGLE)

    def test_a_setting_of_your_own_survives_the_round_trip(self):
        self.write_config(CHANGED)
        conf = cfg.Config()
        self.window(conf)._save()
        stored = self.read_config_file()
        for key, value in CHANGED.items():
            with self.subTest(key=key):
                self.assertEqual(stored[key], value)

    def test_the_window_reads_back_every_value_it_was_filled_with(self):
        """Save writes only what moved since the window was filled in, so a
        widget the extraction forgot to read would never move: edited all
        day, landed never. The snapshot has to hold every setting the window
        shows, at the value it was given."""
        self.write_config(CHANGED)
        window = self.window(cfg.Config())
        self.assertEqual({key: window._snapshot[key] for key in CHANGED},
                         CHANGED)

    def test_the_model_box_on_screen_belongs_to_whoever_cleans_up(self):
        """An OpenRouter id and a Claude alias are not the same field."""
        window = self.window(cfg.Config())
        boxes = {"openrouter": window.api.cleanup_model_row,
                 "google": window.api.cleanup_google_model_row,
                 "zai": window.api.cleanup_zai_model_row,
                 "claude": window.api.cleanup_claude_model,
                 "codex": window.api.cleanup_codex_model,
                 "agy": window.api.cleanup_agy_model}
        for provider, box in boxes.items():
            with self.subTest(provider=provider):
                select_data(window.api.cleanup_provider, provider)
                shown = [name for name, other in boxes.items()
                         if not other.isHidden()]
                self.assertEqual(shown, [provider])
                self.assertFalse(box.isHidden())

    def test_the_settings_the_window_does_not_show_are_left_alone(self):
        """A tab nobody wrote must not reset what the command line set."""
        self.write_config({"silence_db": -42.0, "speech_margin_db": 15.0,
                           "openrouter_base_url": "http://localhost:1234/v1"})
        conf = cfg.Config()
        self.window(conf)._save()
        stored = self.read_config_file()
        self.assertEqual(stored["speech_margin_db"], 15.0)
        self.assertEqual(stored["openrouter_base_url"], "http://localhost:1234/v1")

    def test_a_save_writes_only_what_was_changed_in_the_window(self):
        """A window left open holds the values it was filled with, and Save
        wrote every one of them back: a setting the command line changed
        while the window sat there was silently reverted by a Save that
        touched nothing. Only the keys whose widgets moved are written now;
        the rest pass through from the file as it stands."""
        conf = cfg.Config()
        window = self.window(conf)
        outside = cfg.Config()
        outside["silence_db"] = -42.0
        outside.save()                      # what `dikte config set` leaves
        window.general.max_seconds.setValue(120)    # the window's own edit
        window._save()
        stored = self.read_config_file()
        self.assertEqual(stored["silence_db"], -42.0)
        self.assertEqual(stored["max_seconds"], 120)
        self.assertEqual(conf["silence_db"], -42.0)   # the live conf as well

    def test_a_key_changed_on_both_sides_is_the_window_s(self):
        """An edit somebody can see beats one they cannot."""
        conf = cfg.Config()
        window = self.window(conf)
        window.general.silence_db.setValue(-70)
        outside = cfg.Config()
        outside["silence_db"] = -42.0
        outside.save()
        window._save()
        self.assertEqual(self.read_config_file()["silence_db"], -70.0)

    def test_a_second_save_with_no_further_edits_keeps_the_later_change(self):
        """The snapshot was never refreshed, so the edit the first Save wrote
        counted as new again on the second: a change made outside the window
        in between - the command line, say - was reverted by a Save that
        touched nothing. Every Save that lands refreshes the snapshot, so an
        edit only counts once."""
        conf = cfg.Config()
        window = self.window(conf)
        window.general.max_seconds.setValue(120)    # the window's own edit
        window._save()
        outside = cfg.Config()
        outside["max_seconds"] = 600        # what `dikte config set` leaves
        outside.save()
        window._save()                      # nothing further edited
        self.assertEqual(self.read_config_file()["max_seconds"], 600)

    def test_the_spoken_words_tooltip_names_the_trade_and_the_reach(self):
        """The words swapped depend on the speech language, the price of the
        swap is said out loud, and so is the fact that nothing but dictation
        is touched."""
        window = self.window(cfg.Config())
        tip = window.rules.spoken_punctuation.toolTip()
        self.assertIn("Speech language", tip)
        self.assertIn("ordinary words", tip)
        self.assertIn("dictation tool", tip)
        self.assertIn("Dictations only", tip)

    def test_the_silence_stop_tooltip_names_what_it_reaches(self):
        window = self.window(cfg.Config())
        self.assertIn("agent prompts", window.general.vad_stop_seconds.toolTip())

    def test_a_setting_without_a_widget_survives_a_save(self):
        """Base URLs and the finer recording thresholds have no boxes, and
        were reverted wholesale by any Save: the CLI-set, stale-window
        scenario, end to end."""
        conf = cfg.Config()
        window = self.window(conf)
        outside = cfg.Config()
        outside["openrouter_base_url"] = "http://localhost:1234/v1"
        outside["speech_margin_db"] = 15.0
        outside.save()
        window._save()
        stored = self.read_config_file()
        self.assertEqual(stored["openrouter_base_url"],
                         "http://localhost:1234/v1")
        self.assertEqual(stored["speech_margin_db"], 15.0)

    def test_a_file_that_broke_while_the_window_was_open_is_not_reset(self):
        """The Save reads the disk again. A file that cannot be read then -
        half a write from somewhere else, an editor that lost its way -
        must not turn the Save into defaults: it starts from what the app
        already holds, plus the window's edits."""
        conf = self.config(openai_api_key="sk-mine", cleanup_model="some/model")
        conf.save()
        window = self.window(conf)
        window.general.max_seconds.setValue(120)
        cfg.CONFIG_FILE.write_text("{not json any more", encoding="utf-8")
        window._save()
        stored = self.read_config_file()
        self.assertEqual(stored["max_seconds"], 120)
        self.assertEqual(stored["openai_api_key"], "sk-mine")
        self.assertEqual(stored["cleanup_model"], "some/model")

    def test_a_device_that_is_not_there_now_is_not_taken_as_one_nobody_wants(self):
        """These boxes are filled from the machine, and what is on the machine
        at the moment Settings opens is not the same question as what somebody
        chose. A headset that is unplugged, a Bluetooth device that has not
        come up yet, or an ffmpeg that has fallen off the PATH - which empties
        the list outright - all read the same way here.

        Save reads the box, so falling back to the first row wrote "the
        default one" over the choice, silently, for opening Settings at the
        wrong moment. The box that offers local models has guarded against
        exactly this since it was written; these three never did.
        """
        self.patch_attr(audio, "list_sources", lambda: [])
        self.patch_attr(audio, "list_monitors", lambda: [])
        chosen = {
            "mic_target": "OpenAL Soft on Kulaklık (AirPods Pro)",
            "meeting_mic_target": "OpenAL Soft on Mikrofon Dizisi",
            "meeting_system_target": "Speakers (Realtek)",
        }
        conf = self.config(**chosen)
        self.window(conf)._save()
        for setting, value in chosen.items():
            with self.subTest(setting=setting):
                self.assertEqual(conf[setting], value)

    def test_a_device_that_is_there_is_still_chosen_from_the_list(self):
        self.patch_attr(audio, "list_sources",
                        lambda: [("a-mic", "A Microphone")])
        conf = self.config(mic_target="a-mic")
        window = self.window(conf)
        self.assertEqual(window.general.mic.currentText(), "A Microphone")
        window._save()
        self.assertEqual(conf["mic_target"], "a-mic")

    def test_choosing_the_default_still_empties_the_setting(self):
        """Keeping a missing device must not make "no choice" unreachable."""
        self.patch_attr(audio, "list_sources", lambda: [])
        conf = self.config(mic_target="OpenAL Soft on gone")
        window = self.window(conf)
        window.general.mic.setCurrentIndex(0)
        window._save()
        self.assertEqual(conf["mic_target"], "")

    def test_closing_the_window_calls_off_what_it_started(self):
        """The download boxes and the file transcriber both run on threads of
        their own, holding a signal that belongs to this window. Dikte drops
        its reference when the window closes, which deletes the object those
        threads are still reporting to. Nothing was ever told to stop, so a
        download went on filling a part file for a window nobody could see.
        Shown first, as every window a user closes was: a dialog closed
        while hidden never reaches done(), where the stopping is."""
        window = self.window(self.config())
        window.api.local_whisper._downloading = True
        window.api.local_llm._downloading = True
        stopped = []
        self.patch_attr(window.file.transcriber, "stop",
                        lambda: stopped.append(True))
        window.show()
        window.close()
        self.assertTrue(window.api.local_whisper._stop, "whisper kept downloading")
        self.assertTrue(window.api.local_llm._stop, "the model kept downloading")
        self.assertEqual(stopped, [True])

    def test_the_model_lists_are_fetched_at_open_for_every_key_that_is_here(self):
        """Without being asked. The buttons stay, for a list gone stale, but
        a window that opened with empty boxes and a Fetch button each was a
        window asking the person to do the fetching."""
        self.window(self.config(transcribe_provider="groq", groq_api_key="gsk",
                                openrouter_api_key="sk-or", google_api_key="g"))
        settings_api.ApiTab._load_transcribe_models.assert_called_once()
        settings_api.ApiTab._load_models.assert_called_once()
        settings_api.ApiTab._load_google_models.assert_called_once()
        settings_api.ApiTab._load_zai_models.assert_not_called()

    def test_the_custom_server_is_fetched_at_open_without_a_key(self):
        """A server of one's own may take no key; its address is what says
        there is somewhere to ask."""
        self.window(self.config(transcribe_provider="custom",
                                custom_base_url="https://stt.example/v1"))
        settings_api.ApiTab._load_transcribe_models.assert_called_once()

    def test_the_custom_server_without_an_address_is_not_asked(self):
        self.window(self.config(transcribe_provider="custom", custom_api_key="k"))
        settings_api.ApiTab._load_transcribe_models.assert_not_called()

    def test_the_custom_address_shows_only_for_the_custom_server(self):
        window = self.window(self.config(transcribe_provider="custom"))
        self.assertFalse(window.api.custom_base_url.isHidden())
        select_data(window.api.transcribe_provider, "openai")
        self.assertTrue(window.api.custom_base_url.isHidden())

    def test_the_custom_key_row_is_named_in_the_language_shown(self):
        self.addCleanup(i18n.set_language, i18n.language())
        conf = self.config(transcribe_provider="custom")
        i18n.set_language("tr")
        window = self.window(conf)
        label = window.api.keys_form.labelForField(window.api._key_rows["custom"])
        self.assertEqual(label.text(), "Özel sunucu")

    def test_no_key_means_no_list_asked_for(self):
        self.window(self.config(transcribe_provider="local"))
        settings_api.ApiTab._load_transcribe_models.assert_not_called()
        settings_api.ApiTab._load_models.assert_not_called()
        settings_api.ApiTab._load_google_models.assert_not_called()

    def test_the_indicator_can_be_pinned_to_a_screen(self):
        """Where the mouse is by default, as it always was; or one screen by
        name, plugged in or not, since a monitor taken to a meeting comes
        back."""
        window = self.window(self.config())
        box = window.general.indicator_screen
        self.assertEqual(box.itemData(0), "")
        self.assertIn(QApplication.primaryScreen().name(),
                      [box.itemData(i) for i in range(box.count())])
        self.assertEqual(window.general.entered()["overlay_screen"], "")

    def test_closing_it_while_nothing_runs_is_harmless(self):
        window = self.window(self.config())
        window.close()
        self.assertFalse(window.api.local_whisper._stop)

    def test_escape_calls_off_what_the_window_started_too(self):
        """Escape closes a dialog through reject(), not through closeEvent,
        and only the latter told the threads to stop: a download left
        running behind a window closed that way went on reporting to
        widgets the application had let go of."""
        window = self.window(self.config())
        window.show()
        window.api.local_whisper._downloading = True
        stopped = []
        self.patch_attr(window.file.transcriber, "stop",
                        lambda: stopped.append(True))
        window.reject()
        self.assertFalse(window.isVisible())
        self.assertTrue(window.api.local_whisper._stop, "whisper kept downloading")
        self.assertEqual(stopped, [True])

    def test_every_offered_combination_works_on_this_platform(self):
        """The box is editable and this is only a shortlist, but a suggestion
        the listener here cannot register is a suggestion that does nothing."""
        for combination in settings_shortcuts.SHORTCUTS:
            with self.subTest(combination=combination):
                self.assertTrue(hotkey.parses(combination))

    def test_a_combination_this_platform_cannot_hold_is_refused(self):
        """Nothing checked what was typed. "Ctrl+;" saved, reported success,
        and never fired: the setting looked right and the key did nothing."""
        conf = self.config()
        window = self.window(conf)
        box, _status, _missing = window.shortcuts.rows["toggle"]
        box.setCurrentText("Ctrl+;")
        with mock.patch.object(QMessageBox, "warning") as warned, \
                mock.patch.object(QMessageBox, "information"):
            window._save()
        warned.assert_called_once()
        self.assertIn("Ctrl+;", warned.call_args.args[2])
        self.assertNotEqual(conf["shortcut"], "Ctrl+;")

    @windows_only
    def test_nothing_offers_to_install_where_there_is_no_register(self):
        """A shortcut here is held by the running application and goes away
        with it, so there is nothing to install into, nothing to remove, and
        nothing that could be reported as registered. The buttons said "Install
        as a KDE shortcut", the one that worked showed an empty message box,
        and every row read "No global shortcut installed" while the shortcut
        was working."""
        window = self.window(self.config())
        self.assertEqual(window.shortcuts.buttons, {})
        for which in hotkey.SHORTCUTS:
            with self.subTest(shortcut=which):
                _box, status, _missing = window.shortcuts.rows[which]
                self.assertNotIn("installed", status.text().lower())

    @linux_only
    def test_a_desktop_register_still_gets_its_buttons(self):
        window = self.window(self.config())
        self.assertEqual(set(window.shortcuts.buttons), set(hotkey.SHORTCUTS))

    def test_the_buttons_are_named_after_the_desktop_they_install_into(self):
        window = self.window(self.config())
        for which, (install, _remove) in window.shortcuts.buttons.items():
            with self.subTest(shortcut=which):
                self.assertIn(hotkey.desktop_name(), install.text())

    def test_every_global_shortcut_has_a_row_of_its_own(self):
        window = self.window(cfg.Config())
        self.assertEqual(set(window.shortcuts.rows), set(hotkey.SHORTCUTS))

    def test_the_box_offers_the_combination_it_defaults_to(self):
        """A shortlist that leaves out the default is a settings window
        showing one combination and an application listening for another."""
        for spec in hotkey.SHORTCUTS.values():
            default = cfg.DEFAULTS[spec.setting]
            if not default:
                continue
            with self.subTest(shortcut=spec.verb, combination=default):
                self.assertIn(default, settings_shortcuts.SHORTCUTS)

    def test_emptying_a_shortcut_turns_it_off_but_not_the_toggle(self):
        """The application is unusable without the toggle, so that one box
        falls back. The rest stay empty, which is how they are switched off."""
        conf = cfg.Config()
        window = self.window(conf)
        for box, _status, _missing in window.shortcuts.rows.values():
            box.setCurrentText("")
        window._save()
        self.assertEqual(conf["shortcut"], hotkey.SHORTCUTS["toggle"].fallback)
        self.assertEqual(conf["cancel_shortcut"], "")
        self.assertEqual(conf["assistant_shortcut"], "")
        self.assertEqual(conf["meeting_shortcut"], "")

    def test_installing_the_discard_key_writes_its_own_entry(self):
        conf = cfg.Config()
        window = self.window(conf)
        window.shortcuts.rows["cancel"][0].setCurrentText("Meta+Shift+Space")
        with mock.patch.object(hotkey, "install_shortcut",
                               return_value=(True, "saved")) as install:
            window.shortcuts.install("cancel")
        combo, command = install.call_args.args
        self.assertEqual(combo, "Meta+Shift+Space")
        self.assertTrue(command.endswith(" cancel"))
        self.assertEqual(install.call_args.kwargs["desktop_id"],
                         hotkey.CANCEL_DESKTOP_ID)
        self.assertEqual(conf["cancel_shortcut"], "Meta+Shift+Space")

    def test_a_prompt_left_at_its_default_is_stored_as_empty(self):
        """So that switching the interface language switches the prompt too."""
        conf = cfg.Config()
        self.window(conf)._save()
        self.assertEqual(conf["cleanup_prompt"], "")
        self.assertEqual(conf["meeting_prompt"], "")
        self.assertEqual(conf["assistant_prompt"], "")

    def test_each_provider_keeps_its_own_transcription_model(self):
        self.write_config({"transcribe_provider": "openai",
                           "transcribe_model": "gpt-4o-transcribe",
                           "groq_transcribe_model": "whisper-large-v3",
                           "openrouter_transcribe_model": "openai/whisper-1"})
        conf = cfg.Config()
        window = self.window(conf)
        for provider in ("groq", "openrouter"):
            window.api.transcribe_provider.setCurrentIndex(
                window.api.transcribe_provider.findData(provider))
        window._save()
        self.assertEqual(conf["transcribe_provider"], "openrouter")
        self.assertEqual(conf["transcribe_model"], "gpt-4o-transcribe")
        self.assertEqual(conf["groq_transcribe_model"], "whisper-large-v3")

    def test_the_provider_box_offers_every_provider_config_knows(self):
        window = self.window(cfg.Config())
        offered = [window.api.transcribe_provider.itemData(i)
                   for i in range(window.api.transcribe_provider.count())]
        self.assertEqual(offered, ["local"] + list(cfg.TRANSCRIBERS))

    def test_the_cleanup_box_offers_everyone_cleanup_py_dispatches_to(self):
        window = self.window(cfg.Config())
        offered = [window.api.cleanup_provider.itemData(i)
                   for i in range(window.api.cleanup_provider.count())]
        self.assertEqual(sorted(offered), sorted(cleanup.PROVIDERS))

    def test_the_agent_box_offers_everyone_assistant_py_dispatches_to(self):
        """The other two boxes have had this check since they were written.
        This one did not, and a list typed out beside a list it has to agree
        with is how this project has gone wrong five times now."""
        window = self.window(cfg.Config())
        offered = [window.agent.assistant_provider.itemData(i)
                   for i in range(window.agent.assistant_provider.count())]
        self.assertEqual(sorted(offered), sorted(assistant.PROVIDERS))

    def test_the_agent_box_on_screen_belongs_to_whoever_answers(self):
        """One box per provider, only the chosen one on screen: they have
        nothing in common past the model."""
        window = self.window(cfg.Config())
        boxes = {"claude": window.agent.claude_box,
                 "codex": window.agent.codex_box,
                 "agy": window.agent.agy_box,
                 "openrouter": window.agent.openrouter_box}
        for provider, box in boxes.items():
            with self.subTest(provider=provider):
                select_data(window.agent.assistant_provider, provider)
                shown = [name for name, other in boxes.items()
                         if not other.isHidden()]
                self.assertEqual(shown, [provider])

    def test_the_models_agy_offers_fill_both_of_its_boxes(self):
        """Asked of agy itself at open, off the interface thread, and the
        cleaner's box and the agent's box are filled from the one answer;
        what was typed in either stays."""
        window = self.window(self.config(assistant_agy_model="mine"))
        window.api.agy_models.emit(["gemini-9-flash", "gemini-9-pro"])
        for combo in (window.api.cleanup_agy_model,
                      window.agent.assistant_agy_model):
            with self.subTest(box=combo.objectName() or "a box"):
                offered = [combo.itemText(i) for i in range(combo.count())]
                self.assertEqual(offered[1:], ["gemini-9-flash", "gemini-9-pro"])
        self.assertEqual(window.agent.assistant_agy_model.currentText(), "mine")

    def test_a_profile_row_with_no_application_named_is_dropped(self):
        window = self.window(cfg.Config())
        window.profiles.add_row()
        window.profiles.add_row()
        self.assertEqual(window.profiles.table.rowCount(), 2)
        self.assertEqual(window.profiles.entered(), {"profiles": []})

    def test_what_is_typed_into_a_profile_row_is_what_is_stored(self):
        window = self.window(cfg.Config())
        window.profiles.add_row()
        window.profiles.set_row(0, {"match": " Code ", "language": "EN",
                                    "paste_shortcut": "ctrl+shift+v",
                                    "rules": " Terms stay English. "})
        self.assertEqual(window.profiles.entered(), {"profiles": [
            {"match": "Code", "language": "en", "paste_shortcut": "ctrl+shift+v",
             "rules": "Terms stay English."}]})

    def test_the_application_focused_a_moment_ago_is_named_so_it_can_be_copied(self):
        """Nobody knows their programs' file names by heart. Alt-tab to the
        one you mean and back, and the tab says what it was; Dikte's own
        window, which has focus while you read this, is left out."""
        window = self.window(cfg.Config())
        with mock.patch.object(settings_profiles.focus, "application",
                               return_value="code.exe"):
            window.profiles._tick()
        self.assertIn("code.exe", window.profiles.focused.text())
        for ours in ("python.exe", "dikte.exe", ""):
            with mock.patch.object(settings_profiles.focus, "application",
                                   return_value=ours):
                window.profiles._tick()
            self.assertIn("code.exe", window.profiles.focused.text())

    def test_every_thinking_level_offered_is_one_a_cli_understands(self):
        """Each maps the words to what its own flag accepts, and a level with
        no row in those tables falls to "" - which is the same answer as "the
        model's own default", so choosing High would quietly mean nothing."""
        for label, value in settings_widgets.REASONING_LEVELS:
            if not value:
                continue
            with self.subTest(level=label):
                self.assertIn(value, assistant.CLAUDE_EFFORT)
                self.assertIn(value, assistant.CODEX_EFFORT)
                self.assertIn(value, assistant.AGY_EFFORT)

    def test_every_provider_can_have_a_model_offered_for_it(self):
        """The model box is filled by looking the provider up in a table of
        its own. A provider added to the settings and not to that table took
        the window down with a KeyError the moment it was chosen."""
        for provider in cfg.TRANSCRIBERS:
            with self.subTest(provider=provider):
                self.assertIn(provider, settings_api.TRANSCRIBE_MODELS)

    def test_the_round_trip_covers_every_provider_key_and_model(self):
        """CHANGED is what proves a setting survives being saved and read
        back, and the newest provider had no row in it - so the one most
        likely to be wired up wrongly was the one nothing checked."""
        for who in cfg.TRANSCRIBERS.values():
            with self.subTest(service=who.service):
                self.assertIn(who.key, CHANGED)
                self.assertIn(who.model, CHANGED)

    def test_where_the_transcript_goes_is_said_where_it_is_chosen(self):
        """Transcribing on this machine and cleaning up on OpenRouter is what
        ships, so somebody who picked local for privacy still sends the full
        text of everything they dictate to a third party - and the two
        settings sit on different rows with nothing linking them. The line
        under the provider said where cleanup runs, not where the words go."""
        window = self.window(self.config(cleanup_provider="openrouter"))
        said = window.api.models_label.text().lower()
        self.assertIn("sent", said)
        self.assertIn("openrouter", said)

    def test_cleaning_up_on_google_names_the_key_it_rides_on(self):
        """The Google key is the one speech to text already uses; the line
        under the provider is where that is said."""
        window = self.window(self.config(cleanup_provider="google"))
        said = window.api.models_label.text().lower()
        self.assertIn("google", said)
        self.assertIn("key", said)

    def test_cleaning_up_on_zai_names_the_key_it_rides_on(self):
        """The Z.ai key is the one a coding plan opens; the line under the
        provider is where that is said."""
        window = self.window(self.config(cleanup_provider="zai"))
        said = window.api.models_label.text().lower()
        self.assertIn("z.ai", said)
        self.assertIn("key", said)

    def test_the_zai_key_row_is_round_tripped_like_the_others(self):
        self.write_config({"zai_api_key": "zk-mine"})
        window = self.window(cfg.Config())
        self.assertEqual(window.api.zai_key.text(), "zk-mine")
        window.api.zai_key.setText("zk-typed")
        window._save()
        self.assertEqual(self.read_config_file()["zai_api_key"], "zk-typed")

    def test_the_disallowed_tools_row_is_round_tripped_like_the_others(self):
        self.write_config({"assistant_disallowed_tools": "Bash"})
        window = self.window(cfg.Config())
        self.assertEqual(window.agent.assistant_disallowed_tools.text(), "Bash")
        window.agent.assistant_disallowed_tools.setText("Bash, WebFetch")
        window._save()
        self.assertEqual(self.read_config_file()["assistant_disallowed_tools"],
                         "Bash, WebFetch")

    def test_cleaning_up_here_says_that_nothing_leaves(self):
        window = self.window(self.config(cleanup_provider="local"))
        said = window.api.models_label.text().lower()
        self.assertIn("nothing", said)

    def test_the_answer_to_a_test_lands_under_the_key_it_was_asked_about(self):
        """One signal serves all three buttons, so it carries which one asked."""
        window = self.window(cfg.Config())
        window.api._on_test_done("groq", True, "it works")
        button, answer = window.api._testers["groq"]
        self.assertEqual(answer.text(), "✓ it works")
        self.assertTrue(button.isEnabled())
        self.assertEqual(window.api._testers["openai"][1].text(), "")

    def test_a_key_lands_in_the_field_of_its_own_provider(self):
        self.write_config({"groq_api_key": "gsk-mine"})
        window = self.window(cfg.Config())
        self.assertEqual(window.api.groq_key.text(), "gsk-mine")
        self.assertEqual(window.api.openai_key.text(), "")

    def test_saving_applies_the_lowered_history_limit_at_once(self):
        for index in range(10):
            cfg.append_history({"ts": "now", "text": str(index)})
        self.write_config({"history_limit": 3})
        self.window(cfg.Config())._save()
        self.assertEqual(len(cfg.read_history()), 3)

    def test_saving_tells_whoever_is_listening(self):
        conf = cfg.Config()
        window = self.window(conf)
        applied = []
        window.applied.connect(lambda: applied.append(True))
        window._save()
        self.assertEqual(applied, [True])

    def test_the_window_is_readable_in_turkish_too(self):
        self.write_config({"ui_language": "tr"})
        window = self.window(cfg.Config())
        self.assertEqual(window.windowTitle(), "Dikte Ayarları")

    def test_the_audio_file_switches_are_kept_without_the_save_button(self):
        """They are ticked to transcribe one file, not to fill in a form."""
        self.write_config({"file_timestamps": False, "file_cleanup": True})
        window = self.window(cfg.Config())
        window.file.file_timestamps.setChecked(True)
        window.file.file_cleanup.setChecked(False)
        stored = self.read_config_file()
        self.assertTrue(stored["file_timestamps"])
        self.assertFalse(stored["file_cleanup"])

    def test_loading_the_audio_file_tab_is_not_taken_for_a_change(self):
        self.write_config({"file_timestamps": True, "file_cleanup": False})
        conf = cfg.Config()
        with mock.patch.object(conf, "save") as save:
            window = self.window(conf)
        save.assert_not_called()
        self.assertTrue(window.file.file_timestamps.isChecked())
        self.assertFalse(window.file.file_cleanup.isChecked())

    def test_the_run_button_comes_back_when_the_stop_lands(self):
        """In whichever language, since the worker says so through t() too."""
        for language in ("auto", "tr"):
            with self.subTest(language=language):
                self.write_config({"ui_language": language})
                window = self.window(cfg.Config())
                window.file.file_run.setEnabled(False)
                window.file._on_progress(t("Stopped."))
                self.assertTrue(window.file.file_run.isEnabled())

    def test_stop_leaves_nothing_to_press_twice(self):
        window = self.window(cfg.Config())
        with mock.patch.object(window.file.transcriber, "stop") as stop:
            window.file.file_stop.setEnabled(True)
            window.file._halt()
        stop.assert_called_once_with()
        self.assertFalse(window.file.file_stop.isEnabled())


class Overlay(DikteTest):
    def overlay(self, **kwargs):
        widget = overlay_module.Overlay(**kwargs)
        self.addCleanup(widget.deleteLater)
        self.addCleanup(widget.close)
        return widget

    def test_it_never_takes_focus(self):
        """It appears while you are typing; stealing the keyboard would be rude."""
        from PyQt6.QtCore import Qt
        flags = self.overlay().windowFlags()
        self.assertTrue(flags & Qt.WindowType.WindowDoesNotAcceptFocus)
        self.assertTrue(flags & Qt.WindowType.WindowStaysOnTopHint)

    def test_recording_then_working_then_done(self):
        widget = self.overlay()
        widget.show_recording()
        self.assertTrue(widget.showing)
        widget.push_level(0.5)
        widget.set_seconds(3)
        widget.show_busy("Transcribing…")
        widget.show_done("Pasted")
        widget._conceal()
        self.assertFalse(widget.showing)

    def test_a_meeting_shows_both_sides(self):
        widget = self.overlay()
        widget.show_meeting()
        widget.push_levels(0.4, 0.7)
        self.assertTrue(widget.showing)

    def test_every_corner_is_understood(self):
        for corner in ("top-left", "top-right", "bottom-left", "bottom-right"):
            with self.subTest(corner=corner):
                widget = self.overlay(corner=corner)
                widget.show_recording()
                widget._reposition()

    def test_a_warning_and_an_error_both_show(self):
        widget = self.overlay()
        widget.show_warning("cleanup failed")
        widget.show_error("no microphone")

    def test_one_indicator_can_stack_above_another(self):
        first = self.overlay()
        first.show_recording()
        second = self.overlay(below=first)
        second.show_busy("Asking Claude…")
        self.assertTrue(second.showing)

    def test_a_job_in_progress_can_be_waved_away(self):
        """Ten minutes of work should not have to be watched for ten minutes."""
        widget = self.overlay(dismissable=True)
        widget.show_busy("Asking Claude…")
        widget.dismiss()
        self.assertFalse(widget.showing)

    def test_progress_stays_away_once_it_was_waved_off(self):
        widget = self.overlay(dismissable=True)
        widget.show_busy("Asking Claude…")
        widget.muted = True
        widget.dismiss()
        widget.show_busy("Reading a web page…")
        self.assertFalse(widget.showing)

    def test_the_outcome_shows_even_so(self):
        """Waving it away asks not to be watched, not to be kept in the dark."""
        widget = self.overlay(dismissable=True)
        widget.show_busy("Asking Claude…")
        widget.muted = True
        widget.dismiss()
        widget.show_done("Pasted")
        self.assertTrue(widget.showing)

    def test_a_new_run_starts_visible_whatever_the_last_one_did(self):
        widget = self.overlay(dismissable=True)
        widget.muted = True
        widget.show_recording()
        self.assertTrue(widget.showing)
        self.assertFalse(widget.muted)




class TeamsCardTest(DikteTest):
    """The card that asks to record a Teams meeting; it must never take the focus."""

    def card(self):
        import teamscard
        widget = teamscard.TeamsCard("bottom-right")
        self.addCleanup(widget.deleteLater)
        self.addCleanup(widget.close)
        return widget

    def texts(self, widget):
        from PyQt6.QtWidgets import QLabel, QPushButton
        return ([label.text() for label in widget.findChildren(QLabel)],
                [button.text() for button in widget.findChildren(QPushButton)
                 if button.isVisibleTo(widget)])

    def test_the_card_never_takes_the_focus(self):
        widget = self.card()
        self.assertTrue(widget.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        self.assertTrue(widget.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        self.assertFalse(widget.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        from PyQt6.QtWidgets import QPushButton
        for button in widget.findChildren(QPushButton):
            self.assertEqual(button.focusPolicy(), Qt.FocusPolicy.NoFocus)

    def test_asking_shows_the_meetings_name_and_two_buttons(self):
        widget = self.card()
        widget.ask("meeting", "Weekly sync")
        labels, buttons = self.texts(widget)
        self.assertTrue(widget.isVisible())
        self.assertIn("Teams meeting", labels)
        self.assertTrue(any("Weekly sync" in text for text in labels))
        self.assertEqual(buttons, ["Record", "Not this time"])

    def test_a_meeting_without_a_name_asks_only_the_question(self):
        widget = self.card()
        widget.ask("meeting", "")
        body = next(text for text in self.texts(widget)[0] if "Record it" in text)
        self.assertEqual(body, t("Record it for the minutes? Let the "
                                 "participants know you are recording."))
        widget.recording("")
        self.assertFalse(widget._body.isVisibleTo(widget))

    def test_a_call_is_headed_as_a_call(self):
        widget = self.card()
        widget.ask("call", "Ayse")
        self.assertIn("Teams call", self.texts(widget)[0])
        widget.ask("unknown", "")
        labels = self.texts(widget)[0]
        self.assertIn("Teams", labels)
        self.assertTrue(any("could not be recognised" in text for text in labels))

    def test_record_and_skip_say_which_was_pressed(self):
        from PyQt6.QtWidgets import QPushButton
        widget = self.card()
        seen = []
        widget.record_clicked.connect(lambda: seen.append("record"))
        widget.skip_clicked.connect(lambda: seen.append("skip"))
        for label, expected in (("Record", "record"), ("Not this time", "skip")):
            seen.clear()
            widget.ask("meeting", "Sync")
            button = next(b for b in widget.findChildren(QPushButton) if b.text() == label)
            button.click()
            self.assertEqual(seen, [expected])
            self.assertFalse(widget.isVisible())
            button.click()   # a late second click lands on nothing
            self.assertEqual(seen, [expected])

    def test_the_recording_card_hides_itself(self):
        from PyQt6.QtCore import QTimer
        import teams
        widget = self.card()
        widget.recording("Sync")
        self.assertTrue(widget.isVisible())
        self.assertIn("Cancel the recording", self.texts(widget)[1])
        timers = [timer for timer in widget.findChildren(QTimer)
                  if timer.isActive() and timer.isSingleShot()]
        self.assertEqual([timer.interval() for timer in timers],
                         [teams.AUTO_CARD_SECONDS * 1000])
        timers[0].timeout.emit()
        self.assertFalse(widget.isVisible())

    def test_put_away_hides_any_card_and_silences_its_buttons(self):
        from PyQt6.QtCore import QTimer
        widget = self.card()
        seen = []
        widget.record_clicked.connect(lambda: seen.append("record"))
        widget.cancel_clicked.connect(lambda: seen.append("cancel"))
        widget.recording("Sync")
        widget.put_away()
        self.assertFalse(widget.isVisible())
        self.assertFalse(any(timer.isActive() for timer in widget.findChildren(QTimer)))
        widget._cancel.click()
        widget.ask("meeting", "Sync")
        widget.put_away()
        self.assertFalse(widget.isVisible())
        widget._record.click()
        self.assertEqual(seen, [])

    def test_withdraw_hides_a_question(self):
        widget = self.card()
        seen = []
        widget.record_clicked.connect(lambda: seen.append("record"))
        widget.ask("meeting", "Sync")
        widget.withdraw()
        self.assertFalse(widget.isVisible())
        widget._record.click()
        self.assertEqual(seen, [])


class LocalModels(DikteTest):
    """The download boxes, without a network and without either program."""

    def window(self, conf):
        window = settings_ui.SettingsWindow(conf)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        return window

    def test_it_opens_where_the_missing_model_is_fixed(self):
        # Nothing can transcribe on a fresh install, which is why this window
        # was opened at all.
        window = self.window(cfg.Config())
        self.assertEqual(window.tabs.currentIndex(), window.api_tab_index)

    def test_it_opens_where_it_was_left_when_everything_works(self):
        conf = self.config(transcribe_provider="openai", openai_api_key="sk-test")
        self.assertEqual(self.window(conf).tabs.currentIndex(), 0)

    def test_a_model_that_is_not_here_yet_survives_a_save(self):
        # The box is filled from what is on this disk, so a model that was
        # deleted from underneath is not in the list. Dropping it on save would
        # quietly empty the setting instead of asking for the download again.
        conf = self.config(local_model="ggml-large-v3-turbo-q5_0.bin")
        with mock.patch.object(QMessageBox, "information"):
            self.window(conf)._save()
        self.assertEqual(conf["local_model"], "ggml-large-v3-turbo-q5_0.bin")

    def test_nothing_is_fetched_for_a_window_nobody_opened(self):
        # DikteTest closes the network, so a request would fail the test. The
        # lists are asked for when the box is shown, not when it is built.
        window = self.window(cfg.Config())
        self.assertTrue(window.api.local_whisper._pending)

    def test_a_model_bigger_than_two_gigabytes_counts_up_rather_than_down(self):
        # Qt's int is C++'s 32-bit one, and a 2.3 GB model is more than fits in
        # it: the count came out the far side negative, at "-1%".
        box = self.window(cfg.Config()).api.local_llm
        box._downloading = True
        box._report(1_048_576, 2_489_757_856)
        _app.processEvents()
        self.assertIn("2.3 GB", box.status.text())
        self.assertNotIn("-", box.status.text())

    def test_a_long_model_name_is_not_cut_in_half(self):
        # The list under a combo box takes the box's width and elides what does
        # not fit, in the middle: "ggml-org/Qwen....7B-Base-GGUF".
        box = self.window(cfg.Config()).api.local_llm
        box.repo.addItem("ggml-org/a-model-with-a-name-that-runs-on-and-on-GGUF")
        box._fit_popup(box.repo)
        view = box.repo.view()
        self.assertEqual(view.textElideMode(), Qt.TextElideMode.ElideNone)
        widest = max(box.repo.fontMetrics().horizontalAdvance(box.repo.itemText(row))
                     for row in range(box.repo.count()))
        self.assertGreaterEqual(view.minimumWidth(), widest)

    def test_only_the_chosen_transcriber_is_on_screen(self):
        window = self.window(self.config(transcribe_provider="openai"))
        self.assertTrue(window.api.stt_form.isRowVisible(window.api.transcribe_model_row))
        self.assertFalse(window.api.stt_form.isRowVisible(window.api.local_whisper))
        select_data(window.api.transcribe_provider, "local")
        self.assertFalse(window.api.stt_form.isRowVisible(window.api.transcribe_model_row))
        self.assertTrue(window.api.stt_form.isRowVisible(window.api.local_whisper))

    def test_a_key_test_failing_after_its_tab_was_deleted_raises_nothing(self):
        """The answer crossed a gate, but reading the signal off a tab whose
        Qt side was already gone raised before the gate was ever asked. The
        thread holds what it needs from before it started, and the gate
        closes without a word."""
        import api
        window = settings_ui.SettingsWindow(cfg.Config())
        entered, release, done = threading.Event(), threading.Event(), \
            threading.Event()
        errors = []

        def ask():
            entered.set()
            release.wait(3)
            raise api.ApiError("synthetic network refusal")

        def capture(note):
            errors.append(f"{type(note.exc_value).__name__}: {note.exc_value}")
            done.set()

        old_hook = threading.excepthook
        threading.excepthook = capture
        try:
            window.api._test_key("openai", ask)
            self.assertTrue(entered.wait(3))
            window.reject()
            sip.delete(window)
            release.set()
            done.wait(1)
        finally:
            threading.excepthook = old_hook
        self.assertEqual(errors, [])

    def test_the_key_test_answer_goes_through_the_same_gate_as_the_lists(self):
        """A key test in flight when the window closes reported into a dead
        tab like the lists did; it crosses the same gate, held from before
        its thread started."""
        window = self.window(cfg.Config())
        with mock.patch.object(window.api, "_thread_gate") as gate:
            gate.return_value = deliver = mock.Mock()
            window.api._test_key("openai", lambda: "Connection works.")
            deadline = time.monotonic() + 3
            while deliver.call_count < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
        gate.assert_called_once_with(window.api._test_done)
        deliver.assert_called_once()
        self.assertEqual(deliver.call_args.args[:3],
                         ("openai", True, "Connection works."))
        self.assertIsInstance(deliver.call_args.args[3], int)

    def test_switching_to_a_provider_lets_its_own_fetch_speak(self):
        """A provider fetched quietly at open, while another was chosen, had
        its one marker eat the first Fetch pressed after switching to it:
        neither the word that it was fetching nor its own answer."""
        window = self.window(self.config(cleanup_provider="openrouter",
                                         openrouter_api_key="sk-or",
                                         zai_api_key="zk"))
        select_data(window.api.cleanup_provider, "zai")
        window.api._load_zai_models()          # the Fetch button
        window.api._on_zai_models_loaded(["glm-5"], "")
        self.assertIn("1", window.api.models_label.text())

    def test_a_list_arriving_after_the_window_closed_is_dropped(self):
        """The lists are fetched at open on threads of their own; one that
        answered after the window was gone reported into a dead tab and
        took the process down with it."""
        window = self.window(cfg.Config())
        before = window.api.cleanup_model.count()
        window.api.stop()
        window.api._deliver(window.api._models_loaded, ["a/model"], "")
        self.assertEqual(window.api.cleanup_model.count(), before)

    def test_a_list_arriving_while_the_window_is_open_lands(self):
        window = self.window(cfg.Config())
        number = window.api._begin_operation(
            "openrouter", window.api.refresh_models, lambda: None)
        window.api._deliver(window.api._models_loaded,
                            ["a/model", "b/model"], "", number)
        self.assertEqual(window.api.cleanup_model.count(), 2)

    def test_only_the_chosen_cleaner_s_fetch_writes_the_line_under_it(self):
        """Three fetches at open shared one line and the last one to finish
        had it: a stale Z.ai key's failure under a working OpenRouter box."""
        window = self.window(self.config(cleanup_provider="openrouter",
                                         openrouter_api_key="sk-or-k",
                                         zai_api_key="zk"))
        said = window.api.models_label.text()
        window.api._on_zai_models_loaded([], "boom")
        self.assertEqual(window.api.models_label.text(), said)
        window.api._on_models_loaded(["a/model"], "")
        self.assertIn("1", window.api.models_label.text())

    def test_the_keep_audio_switch_names_where_they_are_kept(self):
        window = self.window(cfg.Config())
        self.assertIn(str(cfg.RECORDINGS_DIR),
                      window.general.keep_audio.toolTip())

    def test_a_paste_key_that_would_press_nothing_is_not_kept_in_a_profile(self):
        """"ctrl+" presses Ctrl and calls it a paste; the general setting
        offers three keys from a list, and a profile is held to the same."""
        window = self.window(cfg.Config())
        window.profiles.add_row()
        window.profiles.set_row(0, {"match": "wt", "paste_shortcut": "ctrl+"})
        self.assertEqual(window.profiles.entered()["profiles"][0]["paste_shortcut"], "")
        window.profiles.set_row(0, {"match": "wt", "paste_shortcut": "Ctrl+Shift+V"})
        self.assertEqual(window.profiles.entered()["profiles"][0]["paste_shortcut"],
                         "ctrl+shift+v")

    def test_the_live_switch_belongs_to_elevenlabs(self):
        window = self.window(self.config(transcribe_provider="openai"))
        self.assertFalse(window.api.stt_form.isRowVisible(window.api.elevenlabs_live))
        select_data(window.api.transcribe_provider, "elevenlabs")
        self.assertTrue(window.api.stt_form.isRowVisible(window.api.elevenlabs_live))

    def test_the_keyterms_switch_is_there_wherever_scribe_hears_and_says_its_price(self):
        window = self.window(self.config(transcribe_provider="openai"))
        row = window.api.scribe_keyterms
        self.assertFalse(window.api.stt_form.isRowVisible(row))
        select_data(window.api.meeting_provider, "elevenlabs")
        self.assertTrue(window.api.stt_form.isRowVisible(row))
        select_data(window.api.meeting_provider, "")
        select_data(window.api.transcribe_provider, "elevenlabs")
        self.assertTrue(window.api.stt_form.isRowVisible(row))
        self.assertIn("20%", row.text())
        self.assertTrue(row.isChecked())

    def test_the_monthly_cap_is_beside_the_meetings_on_elevenlabs(self):
        window = self.window(self.config(transcribe_provider="openai"))
        row = window.api.elevenlabs_cap
        self.assertFalse(window.api.stt_form.isRowVisible(row))
        select_data(window.api.meeting_provider, "elevenlabs")
        self.assertTrue(window.api.stt_form.isRowVisible(row))
        self.assertEqual(row.value(), 0)
        row.setValue(600)
        self.assertEqual(window.api.entered()["elevenlabs_monthly_cap_minutes"], 600)

    def test_a_cap_shows_the_custom_server_it_sends_meetings_to(self):
        """A cap acts only with a custom server set up, so its address is on
        screen beside it, though neither side uses that server yet."""
        window = self.window(self.config(transcribe_provider="openai"))
        select_data(window.api.meeting_provider, "elevenlabs")
        address = window.api.custom_base_url
        self.assertFalse(window.api.stt_form.isRowVisible(address))
        window.api.elevenlabs_cap.setValue(600)
        self.assertTrue(window.api.stt_form.isRowVisible(address))
        window.api.elevenlabs_cap.setValue(0)
        self.assertFalse(window.api.stt_form.isRowVisible(address))

    def test_a_cap_set_keeps_the_meeting_model_typed_before_it(self):
        window = self.window(self.config(transcribe_provider="openai"))
        select_data(window.api.meeting_provider, "elevenlabs")
        window.api.meeting_transcribe_model.setCurrentText("scribe_v2_typed")
        window.api.elevenlabs_cap.setValue(600)
        self.assertEqual(window.api.meeting_transcribe_model.currentText(), "scribe_v2_typed")
        self.assertEqual(window.api.entered()["elevenlabs_transcribe_model"], "scribe_v2_typed")

    def test_only_the_chosen_cleaner_is_on_screen(self):
        window = self.window(cfg.Config())
        self.assertTrue(window.api.cleanup_form.isRowVisible(window.api.cleanup_model_row))
        self.assertFalse(window.api.cleanup_form.isRowVisible(window.api.local_llm))
        select_data(window.api.cleanup_provider, "local")
        self.assertTrue(window.api.cleanup_form.isRowVisible(window.api.local_llm))
        self.assertFalse(window.api.cleanup_form.isRowVisible(window.api.cleanup_model_row))
        # Its own thinking box, because the two default to opposite things.
        self.assertFalse(window.api.cleanup_form.isRowVisible(window.api.cleanup_reasoning))

    def test_the_meeting_model_rows_belong_to_openrouter_alone(self):
        """The minutes follow the cleanup provider, so the Model and
        Thinking rows were offering OpenRouter models to somebody whose
        minutes run on Z.ai or Claude Code - a list with nothing to do
        with their meeting."""
        window = self.window(cfg.Config())
        self.assertTrue(window.meeting.meeting_form.isRowVisible(window.meeting.meeting_model))
        self.assertTrue(
            window.meeting.meeting_form.isRowVisible(window.meeting.meeting_reasoning))
        self.assertFalse(
            window.meeting.meeting_form.isRowVisible(window.meeting.meeting_writer))

    def test_whoever_else_cleans_up_says_who_writes_the_minutes(self):
        """In place of the two rows, one line naming the writer and its
        model, so the tab does not look like it is ignoring a choice it
        never offered."""
        window = self.window(
            self.config(cleanup_provider="zai", cleanup_zai_model="glm-4.6"))
        self.assertFalse(
            window.meeting.meeting_form.isRowVisible(window.meeting.meeting_model))
        self.assertFalse(
            window.meeting.meeting_form.isRowVisible(window.meeting.meeting_reasoning))
        self.assertTrue(
            window.meeting.meeting_form.isRowVisible(window.meeting.meeting_writer))
        said = window.meeting.meeting_writer.text()
        self.assertIn("Z.ai", said)
        self.assertIn("glm-4.6", said)
        self.assertIn("API and models", said)

    def test_flipping_the_cleanup_provider_flips_the_meeting_rows(self):
        window = self.window(cfg.Config())
        select_data(window.api.cleanup_provider, "zai")
        self.assertFalse(
            window.meeting.meeting_form.isRowVisible(window.meeting.meeting_model))
        self.assertTrue(
            window.meeting.meeting_form.isRowVisible(window.meeting.meeting_writer))
        select_data(window.api.cleanup_provider, "openrouter")
        self.assertTrue(
            window.meeting.meeting_form.isRowVisible(window.meeting.meeting_model))
        self.assertFalse(
            window.meeting.meeting_form.isRowVisible(window.meeting.meeting_writer))

    def test_the_writer_line_names_the_model_of_the_choice_on_screen(self):
        """The line took the provider from the combo and the model from the
        saved setting, so picking Z.ai before Save read "currently Z.ai on
        google/gemini-…" - the last saved provider's model credited to a
        provider nobody has picked. The model has to come from the choice
        on screen whenever the two can disagree."""
        window = self.window(self.config(cleanup_provider="openrouter"))
        select_data(window.api.cleanup_provider, "zai")
        said = window.meeting.meeting_writer.text()
        self.assertIn("Z.ai", said)
        self.assertIn(window.api.cleanup_zai_model.currentText(), said)
        self.assertNotIn("google/", said)

    def test_the_writer_line_keeps_the_saved_model_while_the_combo_agrees(self):
        """With the combo still on the saved provider nothing is on screen
        that Save has not heard, and the saved model remains the truth."""
        window = self.window(
            self.config(cleanup_provider="zai", cleanup_zai_model="glm-4.5-flash"))
        self.assertIn("glm-4.5-flash", window.meeting.meeting_writer.text())

    def test_the_writer_line_falls_back_where_cleanup_would_on_a_blank_box(self):
        """Claude Code with nothing typed in names haiku - the model
        cleanup itself falls back to - rather than an empty name."""
        window = self.window(self.config(cleanup_provider="openrouter"))
        window.api.cleanup_claude_model.setCurrentText("")
        select_data(window.api.cleanup_provider, "claude")
        self.assertIn("haiku", window.meeting.meeting_writer.text())


if __name__ == "__main__":
    unittest.main()
