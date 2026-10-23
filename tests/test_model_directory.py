"""A model folder belongs to a saved job or a settings window, never a global."""

import threading
import time
from unittest import mock

from PyQt6.QtWidgets import QApplication

import ggml
import hub
import settings_api
from settings_widgets import select_data
from tests.support import DikteTest


_app = QApplication.instance() or QApplication([])


class ModelDirectories(DikteTest):
    def model(self, directory, kind="whisper", name="ggml-base.bin"):
        path = directory / kind / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"model")
        return path

    def test_new_absolute_folder_is_valid_without_creating_it(self):
        chosen = self.path("new-models")
        self.assertEqual(ggml.models_dir(chosen), chosen)
        self.assertFalse(chosen.exists())
        self.assertEqual(ggml.models_dir(""), ggml.MODELS_DIR)

    def test_relative_path_file_and_nul_are_rejected(self):
        file = self.path("a-file")
        file.write_text("not a directory")
        for value in ("relative/models", str(file), "bad\x00path", []):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ggml.models_dir(value)

    def test_both_catalogues_and_download_names_stay_in_the_chosen_folder(self):
        chosen = self.path("other-models")
        whisper = self.model(chosen)
        llama = self.model(chosen, "llm", "model.gguf")
        self.model(ggml.MODELS_DIR, name="only-in-default.bin")
        self.assertEqual(ggml.installed_whisper_models(chosen), [whisper.name])
        self.assertEqual(ggml.installed_llm_models(chosen), [llama.name])
        self.assertEqual(ggml.whisper_model_path("../ggml-base.bin", chosen), whisper)
        self.assertEqual(ggml.llm_model_path("C:\\outside\\model.gguf", chosen), llama)
        self.assertTrue((ggml.MODELS_DIR / "whisper" / "only-in-default.bin").is_file())

    def test_absolute_custom_model_paths_do_not_follow_the_folder(self):
        own = self.path("shared", "custom.bin")
        self.assertEqual(ggml.configured_whisper_model(str(own), self.path("other")), own)
        self.assertEqual(ggml.configured_llm_model(str(own), self.path("other")), own)

    def test_job_snapshot_keeps_its_folder_after_settings_change(self):
        old, new = self.path("old-models"), self.path("new-models")
        old_whisper = self.model(old)
        old_llama = self.model(old, "llm", "model.gguf")
        self.model(new)
        self.model(new, "llm", "model.gguf")
        conf = self.config(models_dir=str(old), local_model=old_whisper.name,
                           local_llm_model=old_llama.name)
        snapshot = conf.snapshot()
        whisper_settings = snapshot.local_whisper_settings()
        llm_settings = snapshot.local_llm_settings()
        conf["models_dir"] = str(new)
        self.patch_attr(ggml, "program_path", lambda *_args: "local-server")
        for args, expected in ((ggml._whisper_args(whisper_settings), old_whisper),
                               (ggml._llm_args(llm_settings), old_llama)):
            self.assertEqual(args[args.index("-m") + 1], str(expected))
        current = ggml._whisper_args(conf.local_whisper_settings())
        self.assertEqual(current[current.index("-m") + 1], str(new / "whisper" / old_whisper.name))
        self.assertNotEqual(ggml.whisper._settings_key(whisper_settings),
                            ggml.whisper._settings_key(conf.local_whisper_settings()))

    def test_changing_only_folder_invalidates_a_loaded_server(self):
        server = ggml.Server(ggml.WHISPER, lambda _settings: [],
                             {"model": "same.bin", "models_dir": str(self.path("old"))})
        server._proc = object()
        server._key = server._settings_key()
        with mock.patch.object(server, "stop") as stop:
            server.configure(models_dir=str(self.path("new")))
        stop.assert_called_once_with(wait=False)

    def test_configured_readiness_uses_selected_folder_and_reset_uses_default(self):
        chosen = self.path("selected")
        name = self.model(chosen).name
        conf = self.config(models_dir=str(chosen), local_model=name)
        self.patch_attr(ggml, "program_path", lambda *_args: "local-server")
        self.assertTrue(conf.local_whisper_ready())
        conf["models_dir"] = ""
        self.assertFalse(conf.local_whisper_ready())
        self.model(ggml.MODELS_DIR)
        self.assertTrue(conf.local_whisper_ready())


class ModelFolderWindow(DikteTest):
    def tab(self, **values):
        tab = settings_api.ApiTab(self.config(**values))
        self.addCleanup(tab.deleteLater)
        self.addCleanup(tab.stop)
        tab.load()
        return tab

    def test_browse_preview_and_default_do_not_change_live_configuration(self):
        default = ggml.MODELS_DIR
        chosen = self.path("selected")
        chosen.mkdir()
        tab = self.tab(local_model="ggml-base.bin")
        with mock.patch.object(settings_api.QFileDialog, "getExistingDirectory",
                               return_value=str(chosen)):
            tab._choose_models_dir()
        self.assertEqual(tab.entered()["models_dir"], str(chosen))
        self.assertEqual(tab.conf["models_dir"], "")
        self.assertEqual(ggml.MODELS_DIR, default)
        self.assertEqual(tab.local_whisper._model_path("ggml-base.bin"),
                         chosen / "whisper" / "ggml-base.bin")
        self.assertEqual(tab.local_llm._model_path("m.gguf"), chosen / "llm" / "m.gguf")
        tab.reset_models_dir.click()
        self.assertEqual(tab.entered()["models_dir"], "")
        self.assertEqual(tab.local_whisper._model_path("ggml-base.bin"),
                         default / "whisper" / "ggml-base.bin")

    def test_cancelled_browse_keeps_the_previous_folder(self):
        chosen = self.path("selected")
        tab = self.tab(models_dir=str(chosen))
        with mock.patch.object(settings_api.QFileDialog, "getExistingDirectory", return_value=""):
            tab._choose_models_dir()
        self.assertEqual(tab.entered()["models_dir"], str(chosen))

    def test_folder_cannot_change_while_either_model_is_downloading(self):
        tab = self.tab()
        for box in (tab.local_whisper, tab.local_llm):
            with self.subTest(program=box.program.name):
                box._downloading = True
                tab._models_dir_buttons()
                self.assertFalse(tab.choose_models_dir.isEnabled())
                self.assertFalse(tab.reset_models_dir.isEnabled())
                self.assertFalse(tab._set_models_dir(str(self.path("other"))))
                self.assertEqual(tab.entered()["models_dir"], "")
                box._downloading = False

    def test_a_download_uses_the_preview_folder_and_keeps_existing_files(self):
        default_model = ggml.whisper_model_path("ggml-base.bin")
        default_model.parent.mkdir(parents=True)
        default_model.write_bytes(b"keep this")
        chosen = self.path("chosen")
        tab = self.tab(local_model="ggml-base.bin")
        tab._set_models_dir(str(chosen))
        item = hub.Item("ggml-base.bin", "https://example.invalid/model", 5, "unused")
        tab.local_whisper._fill_models([item])
        destinations = []
        done = threading.Event()

        def download(_item, target, **_kwargs):
            destinations.append(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"model")
            done.set()
            return target

        with mock.patch.object(ggml, "download", side_effect=download):
            tab.local_whisper._download()
            self.assertTrue(done.wait(1))
            deadline = time.monotonic() + 2
            while tab.local_whisper.downloading and time.monotonic() < deadline:
                _app.processEvents()
                time.sleep(0.01)
        self.assertEqual(destinations, [chosen / "whisper" / item.name])
        self.assertEqual(default_model.read_bytes(), b"keep this")
        self.assertFalse(tab.local_whisper.downloading)
        self.assertTrue(tab.choose_models_dir.isEnabled())

    def test_custom_model_remains_selected_and_cannot_be_deleted(self):
        own = self.path("custom.bin")
        own.write_bytes(b"model")
        tab = self.tab(local_model=str(own))
        tab._set_models_dir(str(self.path("chosen")))
        self.assertEqual(tab.local_whisper.selected(), str(own))
        self.assertFalse(tab.local_whisper.delete_button.isEnabled())

    def test_openrouter_file_model_is_independent_and_survives_provider_switch(self):
        tab = self.tab(transcribe_provider="openrouter", openrouter_transcribe_model="dictation",
                       openrouter_file_model="file-model")
        self.assertFalse(tab.openrouter_file_model.isHidden())
        tab.openrouter_file_model.setText(" new-file-model ")
        select_data(tab.transcribe_provider, "groq")
        self.assertTrue(tab.openrouter_file_model.isHidden())
        select_data(tab.transcribe_provider, "openrouter")
        entered = tab.entered()
        self.assertEqual(entered["openrouter_transcribe_model"], "dictation")
        self.assertEqual(entered["openrouter_file_model"], "new-file-model")
        tab.openrouter_file_model.clear()
        self.assertEqual(tab.entered()["openrouter_file_model"], "")
