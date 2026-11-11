"""Provider settings regressions for late and failed background responses."""

import threading
import time
import unittest
from unittest import mock

from PyQt6.QtWidgets import QApplication

import api
import settings_api
from settings_widgets import select_data
from tests.support import DikteTest


_app = QApplication.instance() or QApplication([])
_fetch_transcribe = settings_api.ApiTab._load_transcribe_models
_fetch_google = settings_api.ApiTab._load_google_models
_fetch_openrouter = settings_api.ApiTab._load_models
_fetch_zai = settings_api.ApiTab._load_zai_models


def pump_until(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        _app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False



class MeetingProvider(DikteTest):
    """Meetings and files on a provider of their own, picked under the
    dictation one: a server at home for dictation, ElevenLabs for an hour."""

    def tab(self, **values):
        tab = settings_api.ApiTab(self.config(**values))
        self.addCleanup(tab.deleteLater)
        self.addCleanup(tab.stop)
        tab.load()
        return tab

    def test_they_go_where_dictation_goes_until_told_otherwise(self):
        tab = self.tab(transcribe_provider="custom")
        self.assertEqual(tab.meeting_provider.currentData(), "")
        self.assertTrue(tab.meeting_transcribe_model.isHidden())
        self.assertEqual(tab.entered()["meeting_transcribe_provider"], "")

    def test_a_provider_of_their_own_shows_its_own_model(self):
        tab = self.tab(transcribe_provider="custom", custom_transcribe_model="turbo",
                       meeting_transcribe_provider="elevenlabs")
        self.assertEqual(tab.meeting_provider.currentData(), "elevenlabs")
        self.assertFalse(tab.meeting_transcribe_model.isHidden())
        self.assertEqual(tab.meeting_transcribe_model.currentText(), "scribe_v3")
        self.assertEqual(tab.transcribe_model.currentText(), "turbo")

    def test_the_meeting_model_is_saved_as_that_provider_s_model(self):
        tab = self.tab(transcribe_provider="custom", custom_transcribe_model="turbo")
        select_data(tab.meeting_provider, "elevenlabs")
        tab.meeting_transcribe_model.setCurrentText("scribe_v1")
        entered = tab.entered()
        self.assertEqual(entered["meeting_transcribe_provider"], "elevenlabs")
        self.assertEqual(entered["elevenlabs_transcribe_model"], "scribe_v1")
        self.assertEqual(entered["custom_transcribe_model"], "turbo")

    def test_the_same_provider_as_dictation_has_one_model_box(self):
        tab = self.tab(transcribe_provider="custom",
                       meeting_transcribe_provider="custom")
        self.assertTrue(tab.meeting_transcribe_model.isHidden())

    def test_dictation_moved_onto_the_meeting_provider_keeps_the_model_typed(self):
        tab = self.tab(transcribe_provider="custom",
                       meeting_transcribe_provider="elevenlabs")
        tab.meeting_transcribe_model.setCurrentText("scribe_v1")
        select_data(tab.transcribe_provider, "elevenlabs")
        self.assertEqual(tab.transcribe_model.currentText(), "scribe_v1")
        self.assertTrue(tab.meeting_transcribe_model.isHidden())
        self.assertEqual(tab.entered()["elevenlabs_transcribe_model"], "scribe_v1")

    def test_dictation_moved_off_it_hands_the_model_box_back(self):
        tab = self.tab(transcribe_provider="elevenlabs",
                       meeting_transcribe_provider="elevenlabs")
        tab.transcribe_model.setCurrentText("scribe_v1")
        select_data(tab.transcribe_provider, "custom")
        self.assertFalse(tab.meeting_transcribe_model.isHidden())
        self.assertEqual(tab.meeting_transcribe_model.currentText(), "scribe_v1")

    def test_the_key_row_of_the_meeting_provider_is_shown(self):
        tab = self.tab(transcribe_provider="custom", cleanup_provider="openrouter",
                       meeting_transcribe_provider="elevenlabs")
        self.assertFalse(tab._key_rows["elevenlabs"].isHidden())
        select_data(tab.meeting_provider, "")
        self.assertTrue(tab._key_rows["elevenlabs"].isHidden())

    def test_the_server_address_shows_when_meetings_use_the_server(self):
        tab = self.tab(transcribe_provider="openai",
                       meeting_transcribe_provider="custom")
        self.assertFalse(tab.custom_base_url.isHidden())

    def test_meetings_on_this_machine_show_the_local_model(self):
        tab = self.tab(transcribe_provider="openai",
                       meeting_transcribe_provider="local")
        self.assertFalse(tab.local_whisper.isHidden())
        self.assertTrue(tab.meeting_transcribe_model.isHidden())

    def test_openrouter_meetings_show_its_audio_file_model(self):
        tab = self.tab(transcribe_provider="groq",
                       meeting_transcribe_provider="openrouter")
        self.assertFalse(tab.openrouter_file_model.isHidden())

    def test_the_audio_file_model_shows_only_where_meetings_use_openrouter(self):
        """It is the model meetings and files are heard by there; dictation
        on OpenRouter with meetings elsewhere never reads it."""
        tab = self.tab(transcribe_provider="openrouter",
                       meeting_transcribe_provider="groq")
        self.assertTrue(tab.openrouter_file_model.isHidden())
        select_data(tab.meeting_provider, "")
        self.assertFalse(tab.openrouter_file_model.isHidden())

    def test_preloading_is_offered_only_to_dictation_on_this_machine(self):
        """Nothing loads the model at start for meetings: they wait for it
        anyway, at the end of the meeting."""
        tab = self.tab(transcribe_provider="groq", meeting_transcribe_provider="local")
        tab.show_local_options.setChecked(True)
        self.assertFalse(tab.local_gpu.isHidden())
        self.assertTrue(tab.local_preload.isHidden())
        select_data(tab.transcribe_provider, "local")
        self.assertFalse(tab.local_preload.isHidden())

    def test_every_provider_can_be_picked(self):
        tab = self.tab(transcribe_provider="custom")
        for index in range(tab.meeting_provider.count()):
            tab.meeting_provider.setCurrentIndex(index)
            with self.subTest(provider=tab.meeting_provider.currentData()):
                self.assertEqual(tab.entered()["meeting_transcribe_provider"],
                                 tab.meeting_provider.currentData())

class ProviderSettings(DikteTest):
    def tab(self, **values):
        tab = settings_api.ApiTab(self.config(**values))
        self.addCleanup(tab.deleteLater)
        self.addCleanup(tab.stop)
        tab.load()
        return tab

    def test_late_openai_models_do_not_fill_groq(self):
        tab = self.tab(transcribe_provider="openai")
        release = threading.Event()
        started = threading.Event()

        def models(provider, *_args, **_kwargs):
            started.set()
            release.wait(2)
            return ["openai-only"]

        with mock.patch.object(api, "models_for", side_effect=models):
            _fetch_transcribe(tab)
            self.assertTrue(started.wait(1))
            select_data(tab.transcribe_provider, "groq")
            tab.transcribe_model.setCurrentText("whisper-large-v3")
            release.set()
            pump_until(lambda: not tab._operations.get("transcribe"))
            _app.processEvents()
        self.assertEqual(tab.transcribe_provider.currentData(), "groq")
        self.assertEqual(tab.transcribe_model.currentText(), "whisper-large-v3")
        self.assertEqual(tab.transcribe_model.findText("openai-only"), -1)
        self.assertTrue(tab.refresh_transcribe_models.isEnabled())

    def test_newer_request_wins_even_for_the_same_provider(self):
        tab = self.tab(transcribe_provider="openai")
        first_started = threading.Event()
        release_first = threading.Event()
        calls = 0

        def models(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                first_started.set()
                release_first.wait(2)
                return ["old-model"]
            return ["new-model"]

        with mock.patch.object(api, "models_for", side_effect=models):
            _fetch_transcribe(tab)
            self.assertTrue(first_started.wait(1))
            _fetch_transcribe(tab)
            self.assertTrue(pump_until(
                lambda: tab.transcribe_model.findText("new-model") >= 0))
            release_first.set()
            pump_until(lambda: calls == 2)
            _app.processEvents()
        self.assertEqual(tab.transcribe_model.findText("old-model"), -1)

    def test_edited_key_invalidates_its_pending_fetch(self):
        tab = self.tab(transcribe_provider="openai")
        release = threading.Event()
        started = threading.Event()

        def models(*_args, **_kwargs):
            started.set()
            release.wait(2)
            return ["from-old-key"]

        with mock.patch.object(api, "models_for", side_effect=models):
            _fetch_transcribe(tab)
            self.assertTrue(started.wait(1))
            tab.openai_key.setText("replacement-key")
            self.assertTrue(tab.refresh_transcribe_models.isEnabled())
            release.set()
            _app.processEvents()
        self.assertEqual(tab.transcribe_model.findText("from-old-key"), -1)
        self.assertIn("Key changed", tab.transcribe_status.text())

    def test_the_typed_address_is_what_the_list_is_fetched_from(self):
        """Typed and not saved yet is what Fetch has to ask, as with a key."""
        tab = self.tab(transcribe_provider="custom")
        tab.custom_base_url.setText(" https://typed.example/v1 ")
        asked = []

        def models(provider, key, base, service, transcription=False):
            asked.append((provider, base))
            return ["a-whisper"]

        with mock.patch.object(api, "models_for", side_effect=models):
            _fetch_transcribe(tab)
            self.assertTrue(pump_until(
                lambda: tab.transcribe_model.findText("a-whisper") >= 0))
        self.assertEqual(asked, [("custom", "https://typed.example/v1")])

    def test_a_list_from_the_old_address_is_not_shown(self):
        tab = self.tab(transcribe_provider="custom",
                       custom_base_url="https://old.example/v1")
        release = threading.Event()
        started = threading.Event()

        def models(*_args, **_kwargs):
            started.set()
            release.wait(2)
            return ["from-old-address"]

        with mock.patch.object(api, "models_for", side_effect=models):
            _fetch_transcribe(tab)
            self.assertTrue(started.wait(1))
            tab.custom_base_url.setText("https://new.example/v1")
            self.assertTrue(tab.refresh_transcribe_models.isEnabled())
            release.set()
            _app.processEvents()
        self.assertEqual(tab.transcribe_model.findText("from-old-address"), -1)
        self.assertEqual(tab.transcribe_status.text(), "Address changed. Fetch again.")

    def test_a_key_check_at_the_old_address_is_not_shown(self):
        tab = self.tab(transcribe_provider="custom",
                       custom_base_url="https://old.example/v1")
        release = threading.Event()
        started = threading.Event()

        def status(*_args):
            started.set()
            release.wait(2)
            return "connection works, 3 models visible"

        answer = tab._testers["custom"][1]
        with mock.patch.object(api, "key_status", side_effect=status):
            tab.custom_key_test.click()
            self.assertTrue(started.wait(1))
            tab.custom_base_url.setText("https://new.example/v1")
            release.set()
            pump_until(lambda: "3 models" in answer.text(), timeout=0.5)
        self.assertEqual(answer.text(), "Address changed. Try again.")
        self.assertTrue(tab.custom_key_test.isEnabled())

    def test_a_server_that_lists_no_models_keeps_the_model_typed(self):
        """whisper.cpp's server lists nothing: the model typed in stays, and
        the line says to type it rather than that none were found."""
        tab = self.tab(transcribe_provider="custom",
                       custom_base_url="http://127.0.0.1:8080/v1")
        tab.transcribe_model.setCurrentText("ggml-large-v3")
        with mock.patch.object(api, "models_for", return_value=[]):
            _fetch_transcribe(tab)
            self.assertTrue(pump_until(
                lambda: "Fetching" not in tab.transcribe_status.text()))
        self.assertEqual(tab.transcribe_model.currentText(), "ggml-large-v3")
        self.assertIn("lists no models", tab.transcribe_status.text())

    def test_the_custom_key_is_tested_at_the_typed_address(self):
        tab = self.tab(transcribe_provider="custom")
        tab.custom_base_url.setText("https://typed.example/v1")
        tab.custom_key.setText("typed-key")
        asked = []

        def status(provider, key, base, service):
            asked.append((provider, key, base))
            return "connection works, 3 models visible"

        with mock.patch.object(api, "key_status", side_effect=status):
            tab.custom_key_test.click()
            answer = tab._testers["custom"][1]
            self.assertTrue(pump_until(lambda: "3 models" in answer.text()))
        self.assertEqual(asked, [("custom", "typed-key", "https://typed.example/v1")])

    def test_unexpected_failure_and_timeout_restore_fetch_button(self):
        tab = self.tab(transcribe_provider="openai")
        with mock.patch.object(api, "models_for", side_effect=RuntimeError("bad worker")):
            _fetch_transcribe(tab)
            self.assertTrue(pump_until(tab.refresh_transcribe_models.isEnabled))
        self.assertIn("Unexpected error", tab.transcribe_status.text())

        with mock.patch.object(api, "models_for", side_effect=TimeoutError()):
            _fetch_transcribe(tab)
            self.assertTrue(pump_until(tab.refresh_transcribe_models.isEnabled))
        self.assertIn("timed out", tab.transcribe_status.text())

        with mock.patch.object(api, "models_for", side_effect=lambda *_a, **_k: []):
            _fetch_transcribe(tab)
            number = tab._operations["transcribe"][0]
            tab._expire_operation(
                "transcribe", number,
                lambda: tab.transcribe_status.setText("Timed out"))
            self.assertTrue(tab.refresh_transcribe_models.isEnabled())
            self.assertEqual(tab.transcribe_status.text(), "Timed out")
            self.assertTrue(pump_until(lambda: not tab._operations))
        self.assertEqual(tab.transcribe_status.text(), "Timed out")

    def test_failed_key_test_recovers_and_all_keys_are_discoverable(self):
        tab = self.tab(transcribe_provider="groq", cleanup_provider="zai")
        self.assertTrue(tab.keys_form.isRowVisible(tab._key_rows["groq"]))
        self.assertTrue(tab.keys_form.isRowVisible(tab._key_rows["zai"]))
        self.assertFalse(tab.keys_form.isRowVisible(tab._key_rows["openai"]))
        tab.show_all_keys.setChecked(True)
        self.assertTrue(tab.keys_form.isRowVisible(tab._key_rows["openai"]))
        tab.show_all_keys.setChecked(False)
        self.assertFalse(tab.keys_form.isRowVisible(tab._key_rows["openai"]))
        tab._test_key("groq", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        button, answer = tab._testers["groq"]
        self.assertTrue(pump_until(button.isEnabled))
        self.assertIn("Unexpected error", answer.text())
        tab._test_key("groq", lambda: (_ for _ in ()).throw(TimeoutError()))
        self.assertTrue(pump_until(button.isEnabled))
        self.assertIn("timed out", answer.text())

    def test_hidden_advanced_values_still_round_trip(self):
        tab = self.tab(local_threads=7, local_idle_minutes=29,
                       local_llm_preload=True)
        self.assertFalse(tab.show_local_options.isChecked())
        self.assertTrue(tab.local_idle_box.isHidden())
        values = tab.entered()
        self.assertEqual(values["local_threads"], 7)
        self.assertEqual(values["local_idle_minutes"], 29)
        self.assertTrue(values["local_llm_preload"])
        tab.show_local_options.setChecked(True)
        self.assertFalse(tab.local_idle_box.isHidden())

    def test_google_model_list_uses_the_configured_endpoint(self):
        tab = self.tab(google_api_key="typed-key",
                       google_base_url="http://127.0.0.1:8765/v1")
        with mock.patch.object(api, "google_models", return_value=["gemini-test"]) as fetch:
            _fetch_google(tab)
            self.assertTrue(pump_until(tab.refresh_google_models.isEnabled))
        fetch.assert_called_once_with("typed-key", "http://127.0.0.1:8765/v1")

    def test_openrouter_list_and_key_test_use_the_configured_endpoint(self):
        tab = self.tab(openrouter_api_key="sk-custom",
                       openrouter_base_url="http://127.0.0.1:8766/v1")
        with mock.patch.object(api, "openrouter_models", return_value=["test/model"]) as fetch:
            _fetch_openrouter(tab)
            self.assertTrue(pump_until(tab.refresh_models.isEnabled))
        fetch.assert_called_once_with(
            "sk-custom", base_url="http://127.0.0.1:8766/v1")

        with mock.patch.object(api, "openrouter_key_status", return_value="works") as test:
            tab._test_openrouter()
            self.assertTrue(pump_until(tab._testers["openrouter"][0].isEnabled))
        test.assert_called_once_with(
            "sk-custom", base_url="http://127.0.0.1:8766/v1")

    def test_zai_model_list_uses_the_configured_endpoint(self):
        tab = self.tab(zai_api_key="zk-custom",
                       zai_base_url="http://127.0.0.1:8767/v1",
                       cleanup_provider="zai")
        with mock.patch.object(api, "zai_models", return_value=["glm-test"]) as fetch:
            _fetch_zai(tab)
            self.assertTrue(pump_until(tab.refresh_zai_models.isEnabled))
        fetch.assert_called_once_with("zk-custom", "http://127.0.0.1:8767/v1")
        self.assertGreaterEqual(tab.cleanup_zai_model.findText("glm-test"), 0)


if __name__ == "__main__":
    unittest.main()
