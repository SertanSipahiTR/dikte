"""Settings, the history file and the meeting index.

Every one of these lives on disk and outlives an update, so the tests care most
about what happens to a file written by an older version: an unknown key, a
setting stored under its Turkish name, a prompt that used to be copied into the
config and now shadows the default.
"""

import contextlib
import getpass
import io
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
import unittest
import wave
from unittest import mock

import api
import cleanup
import cli
import config as cfg
import ggml
import i18n
from tests.support import DikteTest, linux_only, restricting_for_real, windows_only


def acl_entries(path):
    """The access control entries icacls prints for a file, one per line.

    Every one of them carries its rights in brackets, which is what separates
    them from the path and the count icacls prints around them.
    """
    printed = subprocess.run(["icacls", str(path)],
                             capture_output=True, text=True).stdout
    return [line.strip() for line in printed.splitlines() if ":(" in line]


class Loading(DikteTest):
    def test_snapshot_is_deeply_detached_without_loading_or_writing(self):
        conf = cfg.Config()
        conf.data["temporary_nested_setting"] = {"rows": ["old"]}
        with mock.patch.object(cfg.Config, "load", side_effect=AssertionError), \
                mock.patch.object(cfg.Config, "save", side_effect=AssertionError):
            frozen = conf.snapshot()
        conf.data["temporary_nested_setting"]["rows"].append("new")
        self.assertEqual(frozen.data["temporary_nested_setting"],
                         {"rows": ["old"]})
        self.assertIsNot(frozen, conf)

    def test_nothing_stored_yet(self):
        conf = cfg.Config()
        self.assertEqual(conf["cleanup_model"], cfg.DEFAULTS["cleanup_model"])

    def test_a_stored_value_wins(self):
        self.write_config({"cleanup_model": "some/other-model"})
        self.assertEqual(cfg.Config()["cleanup_model"], "some/other-model")

    def test_a_key_this_version_does_not_have_is_dropped(self):
        """A setting from a fork, or from a version that removed it."""
        self.write_config({"cleanup_model": "kept", "invented_by_a_fork": True})
        conf = cfg.Config()
        self.assertEqual(conf["cleanup_model"], "kept")
        self.assertNotIn("invented_by_a_fork", conf.data)

    def test_a_config_that_is_not_json_falls_back_to_the_defaults(self):
        cfg.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        cfg.CONFIG_FILE.write_text("{not json", encoding="utf-8")
        with mock.patch("builtins.print"):
            conf = cfg.Config()
        self.assertEqual(conf["cleanup_model"], cfg.DEFAULTS["cleanup_model"])

    def test_a_cap_typed_into_the_file_by_hand_is_a_number(self):
        cfg.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        for stored, read in (("abc", 0), ("5", 5), (-3, 0), (True, 0), (None, 0), (90, 90),
                             ("60.5", 60), (60.5, 60), (3e9, cfg.MAX_CAP_MINUTES),
                             ("1e400", 0), (float("nan"), 0)):
            with self.subTest(stored=stored):
                cfg.CONFIG_FILE.write_text(
                    json.dumps({"elevenlabs_monthly_cap_minutes": stored}), encoding="utf-8")
                self.assertEqual(cfg.Config()["elevenlabs_monthly_cap_minutes"], read)

    def test_a_count_reaches_the_disk_before_it_replaces_the_last(self):
        """A power cut after the replace must not leave a file of zeros."""
        with mock.patch.object(cfg.os, "fsync", wraps=cfg.os.fsync) as synced:
            cfg.add_usage("elevenlabs", 60)
        self.assertTrue(synced.called)

    def test_a_config_that_is_json_but_not_an_object(self):
        cfg.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        cfg.CONFIG_FILE.write_text("[1, 2]", encoding="utf-8")
        self.assertEqual(cfg.Config()["cleanup_model"], cfg.DEFAULTS["cleanup_model"])

    def test_a_broken_config_is_moved_aside_rather_than_lost(self):
        """Falling back to the defaults was only half of it: the save that
        followed wrote those defaults over the file, and every setting and
        both API keys went with it. The unreadable file is moved aside for
        the user to fish the keys back out of, and stays put through that
        save. Bytes that are not even UTF-8 land here too, not in a crash."""
        for garbage in (b"{not json", b"\x00\xffnot json either"):
            with self.subTest(garbage=garbage):
                cfg.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
                cfg.CONFIG_FILE.write_bytes(garbage)
                with mock.patch("builtins.print"):
                    conf = cfg.Config()
                self.assertEqual(conf["cleanup_model"],
                                 cfg.DEFAULTS["cleanup_model"])
                self.assertFalse(cfg.CONFIG_FILE.exists())
                aside = cfg.CONFIG_DIR / "config.json.corrupt"
                self.assertEqual(aside.read_bytes(), garbage)
                conf.save()
                self.assertEqual(self.read_config_file(), conf.data)
                self.assertEqual(aside.read_bytes(), garbage)

    def test_a_corner_stored_under_its_old_turkish_name(self):
        self.write_config({"overlay_corner": "sağ-üst"})
        self.assertEqual(cfg.Config()["overlay_corner"], "top-right")

    def test_a_corner_that_needs_no_migrating(self):
        self.write_config({"overlay_corner": "bottom-right"})
        self.assertEqual(cfg.Config()["overlay_corner"], "bottom-right")

    def test_a_default_prompt_an_old_version_copied_in_is_dropped(self):
        """Otherwise it shadows every later improvement to that default."""
        old = "the 1.2 default prompt, whatever it said"
        with mock.patch.object(cfg, "LEGACY_PROMPTS", {cfg._fingerprint(old)}):
            self.write_config({"cleanup_prompt": old})
            self.assertEqual(cfg.Config()["cleanup_prompt"], "")

    def test_a_prompt_the_user_wrote_is_left_alone(self):
        self.write_config({"cleanup_prompt": "Only fix the punctuation."})
        self.assertEqual(cfg.Config()["cleanup_prompt"], "Only fix the punctuation.")

    def test_loading_sets_the_interface_language(self):
        self.write_config({"ui_language": "tr"})
        cfg.Config()
        self.assertEqual(i18n.language(), "tr")

    def test_an_unknown_key_reads_as_its_default(self):
        self.assertIsNone(cfg.Config()["no_such_setting"])
        self.assertEqual(cfg.Config().get("no_such_setting", "fallback"), "fallback")


class Saving(DikteTest):
    def test_a_saved_setting_comes_back(self):
        conf = cfg.Config()
        conf["cleanup_model"] = "some/model"
        conf.save()
        self.assertEqual(cfg.Config()["cleanup_model"], "some/model")

    def test_the_directory_is_created(self):
        self.assertFalse(cfg.CONFIG_DIR.exists())
        cfg.Config().save()
        self.assertTrue(cfg.CONFIG_FILE.exists())

    @linux_only
    def test_the_file_is_readable_by_nobody_else(self):
        """It holds two API keys."""
        cfg.Config().save()
        self.assertEqual(cfg.CONFIG_FILE.stat().st_mode & 0o777, 0o600)

    @windows_only
    def test_the_file_is_readable_by_nobody_else_on_windows(self):
        """The same two API keys, guarded the only way Windows guards a file.

        Mode bits carry no rights here. A new file takes the access control
        list its parent hands down, and on a machine joined to a domain that
        reaches well past the one account, so the inheritance is dropped and
        the account granted back.
        """
        self.enterContext(restricting_for_real())
        cfg.Config().save()
        entries = acl_entries(cfg.CONFIG_FILE)
        self.assertTrue(entries)
        self.assertEqual([e for e in entries if "(I)" in e], [],
                         "an inherited entry can reach past this account")
        self.assertTrue([e for e in entries
                         if getpass.getuser().lower() in e.lower()],
                        "the account that owns the keys cannot read them")

    @linux_only
    def test_the_backup_is_readable_by_nobody_else(self):
        """It holds the same two API keys, one save back."""
        conf = cfg.Config()
        conf.save()
        conf.save()
        self.assertEqual(
            (cfg.CONFIG_DIR / "config.json.bak").stat().st_mode & 0o777, 0o600)

    @windows_only
    def test_the_backup_is_readable_by_nobody_else_on_windows(self):
        """The backup is written the same restricted way as the file it
        stands in for, or it would be the one copy of the keys sitting under
        whatever list its parent handed down."""
        self.enterContext(restricting_for_real())
        conf = cfg.Config()
        conf.save()
        conf.save()
        entries = acl_entries(cfg.CONFIG_DIR / "config.json.bak")
        self.assertTrue(entries)
        self.assertEqual([e for e in entries if "(I)" in e], [],
                         "an inherited entry can reach past this account")
        self.assertTrue([e for e in entries
                         if getpass.getuser().lower() in e.lower()],
                        "the account that owns the keys cannot read them")

    @windows_only
    def test_a_restriction_that_did_not_work_is_not_reported_as_working(self):
        """os.chmod raises when it cannot do it. This ran icacls with its
        output thrown away and never looked at what came back, so a key could
        be left holding whatever list its parent handed down - on the exact
        kind of machine the function exists for - and nothing would say so."""
        self.enterContext(restricting_for_real())
        refused = subprocess.CompletedProcess([], 5, "", "Access is denied.")
        with mock.patch.object(cfg.subprocess, "run", return_value=refused):
            with self.assertRaises(OSError):
                cfg.restrict_to_owner(cfg.CONFIG_FILE)

    @windows_only
    def test_a_restriction_that_hung_is_an_error_of_the_usual_kind(self):
        """TimeoutExpired is not an OSError, so it went straight past every
        caller that already handles a file it could not write."""
        def hang(*args, **kwargs):
            raise subprocess.TimeoutExpired(["icacls"], 10)

        self.enterContext(restricting_for_real())
        with mock.patch.object(cfg.subprocess, "run", side_effect=hang):
            with self.assertRaises(OSError):
                cfg.restrict_to_owner(cfg.CONFIG_FILE)

    def test_the_key_goes_into_a_file_that_is_already_restricted(self):
        """The file was created with the list it inherited, the key written
        into it, and only then was the list dropped. Small, but it is a
        window in which the key is on disk under the wrong permissions."""
        sizes = []
        restrict = cfg.restrict_to_owner

        def watch(path):
            sizes.append(os.path.getsize(path))
            return restrict(path)

        self.patch_attr(cfg, "restrict_to_owner", watch)
        conf = cfg.Config()
        conf["openai_api_key"] = "sk-secret"
        conf.save()
        self.assertTrue(sizes, "the file was never restricted at all")
        self.assertEqual(sizes[0], 0,
                         "it already had the key in it when it was restricted")

    def test_the_history_is_kept_to_the_account_as_well(self):
        """It holds every sentence that was ever dictated and was relying on
        whatever list its directory handed down. That list happens to be a
        safe one on the machine this was written on; the config file exists
        as proof that it is not always."""
        restricted = []
        self.patch_attr(cfg, "restrict_to_owner", restricted.append)
        cfg.append_history({"ts": "now", "text": "something said out loud"})
        self.assertIn(cfg.HISTORY_FILE, restricted)

    def test_the_history_is_restricted_once_rather_than_per_sentence(self):
        """Restricting costs a process on Windows, measured at a third of a
        second. Paying it on every dictation would be paying it forever."""
        restricted = []
        self.patch_attr(cfg, "restrict_to_owner", restricted.append)
        for _ in range(3):
            cfg.append_history({"ts": "now", "text": "again"})
        self.assertEqual(len(restricted), 1)

    def test_a_history_left_empty_by_a_restriction_that_failed_is_restricted_again(self):
        """touch() had made the file before icacls refused it, so every
        later dictation found it there and skipped the restriction for
        good - on the exact kind of machine the restriction exists for."""
        cfg.make_private_dir(cfg.DATA_DIR)
        cfg.HISTORY_FILE.touch()
        restricted = []
        self.patch_attr(cfg, "restrict_to_owner", restricted.append)
        cfg.append_history({"ts": "now", "text": "again"})
        self.assertEqual(restricted, [cfg.HISTORY_FILE])

    def test_a_save_keeps_the_previous_settings_as_a_backup(self):
        """The file holds the only copy of the keys; a save that goes wrong
        over the top of it would take them. One generation back is kept
        beside it."""
        conf = self.config(cleanup_model="some/model")
        conf.save()
        conf["cleanup_model"] = "other/model"
        conf.save()
        self.assertEqual(self.read_config_file()["cleanup_model"], "other/model")
        backup = json.loads((cfg.CONFIG_DIR / "config.json.bak")
                            .read_text(encoding="utf-8"))
        self.assertEqual(backup["cleanup_model"], "some/model")

    def test_the_backup_drops_a_key_the_save_took_out(self):
        """One generation back, but a key you removed is not a setting to
        recover: it is the one thing worth forgetting, and the backup sat
        on disk holding it indefinitely otherwise."""
        conf = self.config(openai_api_key="sk-retired")
        conf.save()
        conf["openai_api_key"] = ""
        conf.save()
        backup = json.loads((cfg.CONFIG_DIR / "config.json.bak")
                            .read_text(encoding="utf-8"))
        self.assertEqual(backup["openai_api_key"], "")
        self.assertNotIn("sk-retired", backup.values())

    def test_the_backup_drops_the_old_half_of_a_rotated_key(self):
        conf = self.config(openrouter_api_key="sk-first")
        conf.save()
        conf["openrouter_api_key"] = "sk-second"
        conf.save()
        self.assertEqual(self.read_config_file()["openrouter_api_key"],
                         "sk-second")
        backup = json.loads((cfg.CONFIG_DIR / "config.json.bak")
                            .read_text(encoding="utf-8"))
        self.assertEqual(backup["openrouter_api_key"], "")
        self.assertNotIn("sk-first", backup.values())

    def test_a_key_the_save_keeps_stays_in_the_backup(self):
        """The blanking is for keys that changed; one that did not is still
        the recovery value the backup exists for, and it is in the live
        file anyway."""
        conf = self.config(groq_api_key="gsk-still-mine")
        conf.save()
        conf["cleanup_model"] = "other/model"
        conf.save()
        backup = json.loads((cfg.CONFIG_DIR / "config.json.bak")
                            .read_text(encoding="utf-8"))
        self.assertEqual(backup["groq_api_key"], "gsk-still-mine")

    def test_the_key_fields_come_from_the_defaults_table(self):
        """The blanking walks DEFAULTS for names ending in _api_key rather
        than a list of providers, so one added tomorrow is covered without
        this file hearing of it."""
        with mock.patch.object(cfg, "DEFAULTS",
                               {**cfg.DEFAULTS, "madeup_api_key": ""}):
            conf = self.config(madeup_api_key="mk-old")
            conf.save()
            conf["madeup_api_key"] = ""
            conf.save()
        backup = json.loads((cfg.CONFIG_DIR / "config.json.bak")
                            .read_text(encoding="utf-8"))
        self.assertEqual(backup["madeup_api_key"], "")

    def test_a_previous_file_that_is_not_json_gets_no_backup(self):
        """The quarantine owns settings that cannot be read; a byte copy of
        garbage is worthless as a backup, and whatever sat in it would sit
        in the copy forever."""
        conf = self.config(openai_api_key="sk-kept")
        conf.save()
        cfg.CONFIG_FILE.write_text("{not json any more", encoding="utf-8")
        conf.save()
        self.assertEqual(self.read_config_file()["openai_api_key"], "sk-kept")
        self.assertFalse((cfg.CONFIG_DIR / "config.json.bak").exists())

    def test_nothing_is_left_behind_half_written(self):
        cfg.Config().save()
        self.assertEqual([p.name for p in cfg.CONFIG_DIR.iterdir()], ["config.json"])

    def test_turkish_is_stored_as_turkish(self):
        conf = cfg.Config()
        conf["transcribe_prompt"] = "Paraşüt, öğle"
        conf.save()
        self.assertIn("Paraşüt", cfg.CONFIG_FILE.read_text(encoding="utf-8"))

    def test_saving_applies_the_interface_language(self):
        conf = cfg.Config()
        conf["ui_language"] = "tr"
        conf.save()
        self.assertEqual(i18n.language(), "tr")


class Merging(DikteTest):
    """What a settings window's Save hands to Config.merge: the settings as
    the widgets hold them, beside the same reading taken when the window was
    filled in. The keys that moved between the two are the user's edits; the
    rest belong to whoever wrote them last, which is usually not the window.
    """

    def test_what_is_stored_reads_what_a_save_wrote(self):
        self.write_config({"cleanup_model": "some/model"})
        self.assertEqual(cfg.read_stored_settings()["cleanup_model"],
                         "some/model")

    def test_what_is_stored_is_nothing_when_the_file_is_not_json(self):
        cfg.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        cfg.CONFIG_FILE.write_text("{not json", encoding="utf-8")
        self.assertIsNone(cfg.read_stored_settings())

    def test_what_is_stored_is_nothing_when_it_is_not_an_object(self):
        self.write_config([1, 2])
        self.assertIsNone(cfg.read_stored_settings())

    def test_what_is_stored_is_nothing_when_there_is_no_file(self):
        self.assertIsNone(cfg.read_stored_settings())

    def test_only_the_keys_that_moved_are_written(self):
        conf = self.config(cleanup_model="some/model")
        conf.save()
        outside = cfg.Config()
        outside["speech_margin_db"] = 15.0
        outside.save()
        conf.merge({"cleanup_model": "other/model"},
                   {"cleanup_model": "some/model"})
        conf.save()
        stored = self.read_config_file()
        self.assertEqual(stored["cleanup_model"], "other/model")
        self.assertEqual(stored["speech_margin_db"], 15.0)

    def test_a_key_the_window_left_alone_takes_the_disk_value(self):
        """The heart of it: a widget holding what it was given must not
        count as an edit, so the change made outside the window survives
        the window's own Save."""
        conf = self.config(cleanup_model="some/model")
        conf.save()
        outside = cfg.Config()
        outside["cleanup_model"] = "outside/model"
        outside.save()
        conf.merge({"cleanup_model": "some/model"},   # the widget never moved
                   {"cleanup_model": "some/model"})
        self.assertEqual(conf["cleanup_model"], "outside/model")

    def test_a_key_changed_on_both_sides_is_the_window_s(self):
        """An edit somebody can see beats one they cannot."""
        conf = self.config(cleanup_model="some/model")
        conf.save()
        outside = cfg.Config()
        outside["cleanup_model"] = "outside/model"
        outside.save()
        conf.merge({"cleanup_model": "other/model"},
                   {"cleanup_model": "some/model"})
        self.assertEqual(conf["cleanup_model"], "other/model")

    def test_a_broken_file_at_merge_time_falls_back_to_what_is_held(self):
        """Half a write from somewhere else, or an editor that lost its way:
        the merge must not turn a Save into defaults over garbage, so it
        starts from what the Config already holds plus the edits."""
        conf = self.config(openai_api_key="sk-mine", cleanup_model="some/model")
        cfg.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        cfg.CONFIG_FILE.write_text("{not json any more", encoding="utf-8")
        conf.merge({"cleanup_model": "other/model"},
                   {"cleanup_model": "some/model"})
        conf.save()
        stored = self.read_config_file()
        self.assertEqual(stored["cleanup_model"], "other/model")
        self.assertEqual(stored["openai_api_key"], "sk-mine")

    def test_a_broken_file_is_left_where_it_is_by_the_merge(self):
        """Quarantining is load()'s call to make; a quiet probe in the
        middle of a save has no business moving files around."""
        conf = self.config(cleanup_model="some/model")
        conf.save()
        cfg.CONFIG_FILE.write_text("{not json any more", encoding="utf-8")
        conf.merge({"cleanup_model": "other/model"},
                   {"cleanup_model": "some/model"})
        conf.save()
        self.assertFalse((cfg.CONFIG_DIR / "config.json.corrupt").exists())

    def test_a_corner_under_its_old_name_is_migrated_by_the_merge(self):
        """The merge reads the disk a second way, so the touches load()
        gives a stored value have to happen to it too."""
        conf = self.config(overlay_corner="top-left")
        conf.save()
        outside = cfg.Config()
        outside["overlay_corner"] = "sağ-üst"
        outside.save()
        conf.merge({"cleanup_model": "some/model"},   # the corner never moved
                   {"cleanup_model": "some/model"})
        self.assertEqual(conf["overlay_corner"], "top-right")

    def test_a_prompt_an_old_version_copied_in_is_dropped_by_the_merge(self):
        old = "the 1.2 default prompt, whatever it said"
        with mock.patch.object(cfg, "LEGACY_PROMPTS", {cfg._fingerprint(old)}):
            self.write_config({"cleanup_prompt": old})
            conf = cfg.Config()          # the load drops it from memory
            conf.merge({}, {})           # a Save that changed nothing at all
            self.assertEqual(conf["cleanup_prompt"], "")


class Keys(DikteTest):
    def test_a_stored_key_is_used(self):
        conf = self.config(openai_api_key="  sk-stored  ")
        self.assertEqual(conf.openai_key(), "sk-stored")

    def test_the_environment_is_the_fallback(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-env"}):
            self.assertEqual(cfg.Config().openai_key(), "sk-env")

    def test_a_stored_key_beats_the_environment(self):
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-env"}):
            conf = self.config(openrouter_api_key="sk-stored")
            self.assertEqual(conf.openrouter_key(), "sk-stored")

    def test_no_key_anywhere(self):
        self.assertEqual(cfg.Config().openai_key(), "")

    def test_every_provider_falls_back_to_the_variable_of_its_own_name(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "gsk-env"}):
            self.assertEqual(cfg.Config().groq_key(), "gsk-env")

    def test_the_google_key_is_read_the_same_way(self):
        """One key, two uses: speech to text and cleanup share it."""
        conf = self.config(google_api_key="AIza-stored")
        self.assertEqual(conf.google_key(), "AIza-stored")
        with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": "AIza-env"}):
            self.assertEqual(cfg.Config().google_key(), "AIza-env")

    def test_the_zai_key_is_read_the_same_way(self):
        """The coding plan key, read by cleanup and the minutes both."""
        conf = self.config(zai_api_key="zk-stored")
        self.assertEqual(conf.zai_key(), "zk-stored")
        with mock.patch.dict(os.environ, {"ZAI_API_KEY": "zk-env"}):
            self.assertEqual(cfg.Config().zai_key(), "zk-env")

    def test_no_provider_key_can_reach_the_tests_from_the_environment(self):
        """That fallback is why the suite empties these before importing
        anything: a key in the developer's own environment would answer for
        the tests that ask what happens when there is none, and they would
        pass here and fail on a machine that had one."""
        import tests
        for setting in cfg.DEFAULTS:
            if not setting.endswith("_api_key"):
                continue
            with self.subTest(setting=setting):
                self.assertIn(setting.upper(), tests.SCRUBBED_KEYS)


class TranscribeTarget(DikteTest):
    def test_this_machine_by_default(self):
        target = cfg.Config().transcribe_target()
        self.assertEqual(target.provider, "local")
        self.assertEqual(target.api_key, "")
        # Empty on purpose: the server picks a port when it starts, and reading
        # a setting must not be what starts it.
        self.assertEqual(target.base_url, "")

    def test_openai_when_it_is_picked(self):
        target = self.config(transcribe_provider="openai",
                             openai_api_key="sk-test").transcribe_target()
        self.assertEqual(target.provider, "openai")
        self.assertEqual(target.service, "OpenAI")
        self.assertEqual(target.api_key, "sk-test")
        self.assertEqual(target.base_url, api.OPENAI_URL)
        self.assertEqual(target.model, cfg.DEFAULTS["transcribe_model"])

    def test_openrouter_when_it_is_picked(self):
        conf = self.config(transcribe_provider="openrouter",
                           openrouter_api_key="sk-or-test",
                           openrouter_transcribe_model="openai/whisper-1")
        target = conf.transcribe_target()
        self.assertEqual(target.provider, "openrouter")
        self.assertEqual(target.service, "OpenRouter")
        self.assertEqual(target.api_key, "sk-or-test")
        self.assertEqual(target.model, "openai/whisper-1")

    def test_groq_when_it_is_picked(self):
        conf = self.config(transcribe_provider="groq", groq_api_key="gsk-test",
                           groq_transcribe_model="whisper-large-v3")
        target = conf.transcribe_target()
        self.assertEqual(target.provider, "groq")
        self.assertEqual(target.service, "Groq")
        self.assertEqual(target.api_key, "gsk-test")
        self.assertEqual(target.base_url, api.GROQ_URL)
        self.assertEqual(target.model, "whisper-large-v3")

    def test_the_custom_server_when_it_is_picked(self):
        conf = self.config(transcribe_provider="custom",
                           custom_base_url="https://stt.example/v1",
                           custom_api_key="k", custom_transcribe_model="m")
        target = conf.transcribe_target()
        self.assertEqual(target.provider, "custom")
        self.assertEqual(target.service, "Custom server")
        self.assertEqual(target.api_key, "k")
        self.assertEqual(target.base_url, "https://stt.example/v1")
        self.assertEqual(target.model, "m")

    def test_the_custom_server_is_named_in_the_language_shown(self):
        """Its name is a phrase rather than a brand, so it is translated."""
        self.addCleanup(i18n.set_language, i18n.language())
        conf = self.config(transcribe_provider="custom",
                           custom_base_url="https://stt.example/v1")
        i18n.set_language("tr")
        self.assertEqual(conf.transcribe_target().service, "Özel sunucu")

    def test_google_when_it_is_picked(self):
        conf = self.config(transcribe_provider="google",
                           google_api_key="AIza-test",
                           google_transcribe_model="gemini-3.5-flash")
        target = conf.transcribe_target()
        self.assertEqual(target.provider, "google")
        self.assertEqual(target.service, "Google AI Studio")
        self.assertEqual(target.api_key, "AIza-test")
        self.assertEqual(target.base_url, api.GOOGLE_URL)
        self.assertEqual(target.model, "gemini-3.5-flash")

    def test_google_reads_its_key_out_of_the_environment_too(self):
        with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": "AIza-env"}):
            conf = self.config(transcribe_provider="google")
            self.assertEqual(conf.transcribe_target().api_key, "AIza-env")

    def test_a_provider_this_version_has_never_heard_of(self):
        """A config written by a fork, or by a version that dropped one."""
        target = self.config(transcribe_provider="deepgram").transcribe_target()
        self.assertEqual(target.provider, "openai")

    def test_a_self_hosted_endpoint(self):
        conf = self.config(transcribe_provider="openai",
                           openai_base_url="http://localhost:8080/v1")
        self.assertEqual(conf.transcribe_target().base_url, "http://localhost:8080/v1")


class CleanupPrompt(DikteTest):
    def test_the_default_follows_the_interface_language(self):
        self.assertEqual(cfg.Config().cleanup_prompt(), cfg.CLEANUP_PROMPT_EN)
        # Building a Config applies the stored language, so it is set there
        # rather than around it.
        self.write_config({"ui_language": "tr"})
        self.assertEqual(cfg.Config().cleanup_prompt(), cfg.CLEANUP_PROMPT_TR)

    def test_the_turkish_one_writes_figures_the_turkish_way(self):
        """A comma for the decimals, dots for the thousands, the percent sign
        in front, the currency after - and no figure changed."""
        for example in ("12,5", "1.250.000", "%12", "1.250.000 TL", "14.30"):
            self.assertIn(example, cfg.CLEANUP_PROMPT_TR)
        self.assertIn("yuvarlama", cfg.CLEANUP_PROMPT_TR)

    def test_a_prompt_of_your_own(self):
        conf = self.config(cleanup_prompt="  Only fix punctuation.  ")
        self.assertEqual(conf.cleanup_prompt(), "Only fix punctuation.")

    def test_the_glossary_is_appended(self):
        conf = self.config(transcribe_prompt="Paraşüt, OpenFrame")
        self.assertIn("Paraşüt, OpenFrame", conf.cleanup_prompt())

    def test_no_glossary_means_no_rule_about_one(self):
        self.assertEqual(cfg.Config().cleanup_prompt(), cfg.CLEANUP_PROMPT_EN)

    def test_subtitles_use_their_own_prompt(self):
        conf = cfg.Config()
        self.assertNotEqual(conf.cleanup_prompt(subtitles=True), conf.cleanup_prompt())
        self.assertEqual(conf.cleanup_prompt(subtitles=True),
                         cfg.FILE_CLEANUP_PROMPT_EN)

    def test_a_subtitle_prompt_of_your_own(self):
        conf = self.config(file_cleanup_prompt="Keep the stamps.")
        self.assertEqual(conf.cleanup_prompt(subtitles=True), "Keep the stamps.")
        self.assertEqual(conf.cleanup_prompt(), cfg.CLEANUP_PROMPT_EN)

    def test_timestamps_add_a_rule_about_them(self):
        conf = cfg.Config()
        self.assertGreater(len(conf.cleanup_prompt(with_timestamps=True)),
                           len(conf.cleanup_prompt()))

    def test_speakers_bring_the_names_in_with_them(self):
        conf = self.config(meeting_self_name="Yusuf", meeting_other_name="Ayşe")
        prompt = conf.cleanup_prompt(with_speakers=True)
        self.assertIn("Yusuf", prompt)
        self.assertIn("Ayşe", prompt)


class Participants(DikteTest):
    def test_nobody_named(self):
        self.assertEqual(cfg.Config().participants(), "")

    def test_the_two_sides_come_first(self):
        conf = self.config(meeting_self_name="Yusuf", meeting_other_name="Ayşe",
                           meeting_participants="Mehmet")
        self.assertEqual(conf.participants(), "Yusuf\nAyşe\nMehmet")

    def test_commas_and_newlines_both_separate(self):
        conf = self.config(meeting_participants="Ayşe, Mehmet\nZeynep")
        self.assertEqual(conf.participants().splitlines(),
                         ["Ayşe", "Mehmet", "Zeynep"])

    def test_a_name_listed_twice_appears_once(self):
        conf = self.config(meeting_self_name="Yusuf",
                           meeting_participants="yusuf, Ayşe")
        self.assertEqual(conf.participants(), "Yusuf\nAyşe")

    def test_blank_entries_are_dropped(self):
        conf = self.config(meeting_participants="Ayşe,,  ,\nMehmet")
        self.assertEqual(conf.participants(), "Ayşe\nMehmet")

    def test_participants_from_a_row_are_merged_without_repeats(self):
        conf = self.config(meeting_participants="Ayşe Yılmaz")
        self.assertEqual(conf.participants("ayşe yılmaz\nMehmet Kaya"),
                         "Ayşe Yılmaz\nMehmet Kaya")


class TheCreditMeter(DikteTest):
    """Review focus 5: the seconds sent to ElevenLabs, counted here by the
    month; a cap only ever reroutes meetings, never dictation."""

    NOV = __import__("datetime").datetime(2026, 11, 5, 10, 0)
    DEC = __import__("datetime").datetime(2026, 12, 1, 0, 0, 1)

    def test_seconds_sent_to_elevenlabs_add_up(self):
        cfg.add_usage("elevenlabs", 90.5, now=self.NOV)
        cfg.add_usage("elevenlabs", 30, now=self.NOV)
        self.assertEqual(cfg.usage_seconds(now=self.NOV), 120.5)
        self.assertTrue(str(cfg.USAGE_FILE).startswith(self.root))

    def test_other_providers_and_nothing_are_not_counted(self):
        for provider, seconds in (("openai", 60), ("custom", 60), ("local", 60),
                                  ("elevenlabs", 0), ("elevenlabs", -5),
                                  ("elevenlabs", float("inf"))):
            cfg.add_usage(provider, seconds, now=self.NOV)
        self.assertEqual(cfg.usage_seconds(now=self.NOV), 0)
        self.assertFalse(cfg.USAGE_FILE.exists())

    def test_a_new_month_starts_from_nothing(self):
        cfg.add_usage("elevenlabs", 600, now=self.NOV)
        self.assertEqual(cfg.usage_seconds(now=self.DEC), 0)
        cfg.add_usage("elevenlabs", 60, now=self.DEC)
        self.assertEqual(cfg.usage_seconds(now=self.DEC), 60)

    def test_a_file_that_will_not_read_counts_as_nothing(self):
        cfg.USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
        cfg.USAGE_FILE.write_text("{not json", encoding="utf-8")
        self.assertEqual(cfg.usage_seconds(now=self.NOV), 0)
        cfg.add_usage("elevenlabs", 60, now=self.NOV)
        self.assertEqual(cfg.usage_seconds(now=self.NOV), 60)

    def test_a_count_that_cannot_be_written_never_stops_the_work(self):
        with mock.patch.object(cfg.os, "replace", side_effect=OSError("disk full")), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            cfg.add_usage("elevenlabs", 60, now=self.NOV)
        self.assertIn("could not count", err.getvalue())

    def test_a_count_is_not_worth_a_process(self):
        """Restricting a file costs a process on Windows, before the paste;
        the count is one number in a directory that is private already."""
        with mock.patch.object(cfg, "restrict_to_owner") as restricted:
            cfg.add_usage("elevenlabs", 60, now=self.NOV)
        restricted.assert_not_called()
        self.assertEqual(cfg.usage_seconds(now=self.NOV), 60)

    def test_a_reader_in_the_way_is_waited_out(self):
        """The home window reads the count twice a second, and on Windows a
        file held open for reading cannot be replaced."""
        real, tries = os.replace, []

        def replace(src, dst):
            tries.append(dst)
            if len(tries) < 3:
                raise PermissionError(13, "in use")
            real(src, dst)

        cfg.add_usage("elevenlabs", 60, now=self.NOV)
        with mock.patch.object(cfg.os, "replace", side_effect=replace):
            cfg.add_usage("elevenlabs", 30, now=self.NOV)
        self.assertEqual(cfg.usage_seconds(now=self.NOV), 90)

    def test_a_lock_that_cannot_be_had_stops_nothing(self):
        with mock.patch.object(cfg, "_process_files_lock",
                               side_effect=PermissionError(13, "locked")) as lock, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            cfg.add_usage("groq", 60, now=self.NOV)
            lock.assert_not_called()
            cfg.add_usage("elevenlabs", 60, now=self.NOV)
        self.assertIn("could not count", err.getvalue())

    def capped(self, **settings):
        values = dict(transcribe_provider="elevenlabs", elevenlabs_api_key="sk_e",
                      meeting_transcribe_provider="elevenlabs",
                      custom_base_url="https://stt.example/v1",
                      elevenlabs_monthly_cap_minutes=10)
        values.update(settings)
        cfg.add_usage("elevenlabs", 600)
        return self.config(**values)

    def test_a_reached_cap_sends_meetings_to_the_custom_server(self):
        conf = self.capped()
        self.assertTrue(conf.meeting_capped())
        self.assertEqual(conf.meeting_target().provider, "custom")
        self.assertEqual(conf.transcribe_target().provider, "elevenlabs")

    def test_no_cap_no_custom_server_or_room_left_keeps_elevenlabs(self):
        for settings in ({"elevenlabs_monthly_cap_minutes": 0},
                         {"custom_base_url": ""},
                         {"elevenlabs_monthly_cap_minutes": 11},
                         # Addresses every request would be refused at: the
                         # meeting would be sat through, then not transcribed.
                         {"custom_base_url": "http://stt.example:8000/v1"},
                         {"custom_base_url": "ftp://stt.example/v1"}):
            with self.subTest(**settings):
                conf = self.capped(**settings)
                self.assertFalse(conf.meeting_capped())
                self.assertEqual(conf.meeting_target().provider, "elevenlabs")
                cfg.USAGE_FILE.unlink()

    def test_meetings_on_another_provider_are_not_capped(self):
        """Dictation on ElevenLabs can reach the cap while meetings go to
        Groq; a meeting must not then be said to go to the custom server."""
        conf = self.capped(meeting_transcribe_provider="groq", groq_api_key="gsk")
        self.assertFalse(conf.meeting_capped())
        self.assertEqual(conf.meeting_target().provider, "groq")

    def test_the_cap_is_off_by_default(self):
        self.assertEqual(cfg.DEFAULTS["elevenlabs_monthly_cap_minutes"], 0)


class MeetingSettings(DikteTest):
    def test_the_hint_carries_the_names_and_the_glossary(self):
        conf = self.config(transcribe_prompt="OpenFrame", meeting_self_name="Yusuf")
        self.assertEqual(conf.meeting_hint(), "OpenFrame\nYusuf")

    def test_the_names_end_the_hint(self):
        """A Whisper model keeps the end of a long prompt and drops its start,
        so after a long glossary the names must still be at the end."""
        glossary = "\n".join(f"terim{n}" for n in range(60))
        conf = self.config(transcribe_prompt=glossary, meeting_self_name="Yusuf",
                           meeting_participants="Ayşe Kaya")
        self.assertTrue(conf.meeting_hint().endswith("Yusuf\nAyşe Kaya"))

    def test_the_hint_with_neither(self):
        self.assertEqual(cfg.Config().meeting_hint(), "")

    def test_the_speaker_labels_fall_back_to_the_language(self):
        self.assertEqual(cfg.Config().speaker_names(), ("Me", "Other side"))
        self.write_config({"ui_language": "tr"})
        self.assertEqual(cfg.Config().speaker_names(), ("Ben", "Karşı taraf"))

    def test_named_speakers_are_used_as_given(self):
        conf = self.config(meeting_self_name="Yusuf", meeting_other_name="Ayşe")
        self.assertEqual(conf.speaker_names(), ("Yusuf", "Ayşe"))

    def test_the_meeting_prompt_lists_who_was_there(self):
        conf = self.config(meeting_self_name="Yusuf", meeting_other_name="Ayşe")
        self.assertIn("Yusuf", conf.meeting_prompt())

    def test_the_meeting_prompt_with_nobody_named(self):
        self.assertEqual(cfg.Config().meeting_prompt(), cfg.MEETING_PROMPT_EN)

    def test_unknown_mode_values_load_as_ask(self):
        """A mode a fork or a future version spelled differently is neither
        off nor licence to record without asking: it reads as the default."""
        self.write_config({"teams_meetings": "x"})
        self.assertEqual(cfg.Config()["teams_meetings"], "ask")
        for mode in ("off", "ask", "auto"):
            with self.subTest(mode=mode):
                self.write_config({"teams_meetings": mode})
                self.assertEqual(cfg.Config()["teams_meetings"], mode)


class History(DikteTest):
    def entry(self, text):
        return {"ts": "2026-08-01 10:00:00", "text": text, "raw": text}

    def test_nothing_written_yet(self):
        self.assertEqual(cfg.read_history(), [])

    def test_what_goes_in_comes_out_newest_last(self):
        for text in ("first", "second"):
            cfg.append_history(self.entry(text))
        self.assertEqual([row["text"] for row in cfg.read_history()],
                         ["first", "second"])

    def test_a_limit_reads_the_tail(self):
        for index in range(5):
            cfg.append_history(self.entry(str(index)))
        self.assertEqual([row["text"] for row in cfg.read_history(2)], ["3", "4"])

    def test_a_limit_of_zero_reads_everything(self):
        for index in range(3):
            cfg.append_history(self.entry(str(index)))
        self.assertEqual(len(cfg.read_history(0)), 3)

    def test_a_line_that_is_not_json_is_skipped_rather_than_fatal(self):
        cfg.append_history(self.entry("good"))
        with open(cfg.HISTORY_FILE, "a", encoding="utf-8") as fh:
            fh.write("half a line, no newline at the end of the world\n")
        cfg.append_history(self.entry("also good"))
        self.assertEqual([row["text"] for row in cfg.read_history()],
                         ["good", "also good"])

    def test_turkish_survives_the_round_trip(self):
        cfg.append_history(self.entry("Öğleden sonra görüşürüz."))
        self.assertEqual(cfg.read_history()[0]["text"], "Öğleden sonra görüşürüz.")

    def test_trimming_keeps_the_newest(self):
        for index in range(10):
            cfg.append_history(self.entry(str(index)))
        cfg.trim_history(3)
        self.assertEqual([row["text"] for row in cfg.read_history()],
                         ["7", "8", "9"])

    def test_a_limit_of_zero_keeps_everything(self):
        for index in range(4):
            cfg.append_history(self.entry(str(index)))
        cfg.trim_history(0)
        self.assertEqual(len(cfg.read_history()), 4)

    def test_a_dictation_appended_while_a_delete_is_writing_is_kept(self):
        """The window deletes by reading the file, dropping the rows and
        writing the rest back, on its own thread; the worker appends on
        another. An append that landed between the read and the write was
        written over by the rows read before it: a dictation gone from the
        history seconds after it was pasted."""
        cfg.append_history(self.entry("old"))
        writing, go = threading.Event(), threading.Event()
        real = cfg._write_history

        def slow(lines):
            writing.set()
            go.wait(5)
            real(lines)

        with mock.patch.object(cfg, "_write_history", slow):
            deleter = threading.Thread(
                target=cfg.delete_history, args=([self.entry("old")],))
            deleter.start()
            self.assertTrue(writing.wait(5))
            appender = threading.Thread(
                target=cfg.append_history, args=(self.entry("new"),))
            appender.start()
            appender.join(0.3)
            go.set()
            deleter.join(5)
            appender.join(5)
        self.assertEqual([row["text"] for row in cfg.read_history()], ["new"])

    def test_another_process_cannot_append_inside_a_delete_transaction(self):
        """The tray application and ``dikte-cli`` edit the same journal.

        Pausing the deleting process after its read makes the old lost-update
        window deterministic: the appending process must wait until the whole
        read/change/replace transaction has finished.
        """
        cfg.append_history(self.entry("old"))
        data = str(cfg.DATA_DIR)
        old = repr(self.entry("old"))
        common = (
            "import pathlib,sys,time\n"
            "import config as cfg\n"
            "p=pathlib.Path(sys.argv[1])\n"
            "cfg.DATA_DIR=p\n"
            "cfg.HISTORY_FILE=p/'history.jsonl'\n"
            "cfg.MEETINGS_FILE=p/'meetings.jsonl'\n"
        )
        delete_code = common + (
            "real=cfg._write_history\n"
            "def slow(lines):\n"
            "    (p/'delete-ready').write_text('ready')\n"
            "    limit=time.time()+10\n"
            "    while not (p/'delete-release').exists():\n"
            "        if time.time()>limit: raise TimeoutError('release')\n"
            "        time.sleep(.01)\n"
            "    real(lines)\n"
            "cfg._write_history=slow\n"
            f"cfg.delete_history([{old}])\n"
        )
        append_code = common + (
            "(p/'append-ready').write_text('ready')\n"
            f"cfg.append_history({self.entry('new')!r})\n"
            "(p/'append-done').write_text('done')\n"
        )
        deleter = subprocess.Popen([sys.executable, "-c", delete_code, data],
                                   cwd=pathlib.Path(__file__).parents[1])
        appender = None
        try:
            ready = cfg.DATA_DIR / "delete-ready"
            deadline = time.time() + 5
            while not ready.exists() and time.time() < deadline:
                time.sleep(.01)
            self.assertTrue(ready.exists(), "the deleting process did not reach the write")
            appender = subprocess.Popen([sys.executable, "-c", append_code, data],
                                        cwd=pathlib.Path(__file__).parents[1])
            append_ready = cfg.DATA_DIR / "append-ready"
            deadline = time.time() + 5
            while not append_ready.exists() and time.time() < deadline:
                time.sleep(.01)
            self.assertTrue(append_ready.exists(), "the appending process did not start")
            time.sleep(.2)
            self.assertFalse((cfg.DATA_DIR / "append-done").exists(),
                             "the other process entered the delete transaction")
        finally:
            (cfg.DATA_DIR / "delete-release").write_text("release")
            deleter.wait(5)
            if appender is not None:
                appender.wait(5)
        self.assertEqual([row["text"] for row in cfg.read_history()], ["new"])

    def test_trimming_a_file_that_is_already_short_enough(self):
        cfg.append_history(self.entry("only one"))
        cfg.trim_history(200)
        self.assertEqual(len(cfg.read_history()), 1)

    def test_trimming_before_anything_was_written(self):
        cfg.trim_history(10)   # must not raise

    def test_deleting_matches_on_content_not_on_position(self):
        """The worker may have appended a row since the list was read."""
        rows = [self.entry("a"), self.entry("b"), self.entry("c")]
        for row in rows:
            cfg.append_history(row)
        cfg.delete_history([rows[1]])
        self.assertEqual([row["text"] for row in cfg.read_history()], ["a", "c"])

    def test_deleting_is_insensitive_to_key_order(self):
        cfg.append_history({"ts": "now", "text": "hello"})
        cfg.delete_history([{"text": "hello", "ts": "now"}])
        self.assertEqual(cfg.read_history(), [])

    def test_deleting_nothing_touches_nothing(self):
        cfg.append_history(self.entry("a"))
        cfg.delete_history([])
        self.assertEqual(len(cfg.read_history()), 1)

    def test_clearing(self):
        cfg.append_history(self.entry("a"))
        cfg.clear_history()
        self.assertEqual(cfg.read_history(), [])

    def test_clearing_a_history_that_is_not_there(self):
        cfg.clear_history()   # must not raise


class HistoryNotUtf8(DikteTest):
    """A torn Turkish letter, or a history saved back as ANSI: the rows are
    read with the bad bytes replaced rather than the read raising - the
    home reads it as the application starts."""

    def write_bytes(self):
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        cfg.HISTORY_FILE.write_bytes(
            b'{"text": "g\xfczel", "ts": "t-1", "duration": 1.0}\n'
            b'{"text": "fine", "ts": "t-2", "duration": 1.0}\n')

    def test_it_is_read(self):
        self.write_bytes()
        rows = cfg.read_history()
        self.assertEqual([row["ts"] for row in rows], ["t-1", "t-2"])

    def test_it_is_trimmed(self):
        self.write_bytes()
        cfg.trim_history(1)
        self.assertEqual([row["ts"] for row in cfg.read_history()], ["t-2"])

    def test_a_trim_keeps_the_bytes_of_the_rows_it_keeps(self):
        """A history saved back in ANSI keeps its letters through a trim: the
        rows kept are written as they were read, not through a decoding
        that put a replacement character over every one of them."""
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        rows = [b'{"text": "old", "ts": "t-0", "duration": 1.0}\n',
                b'{"text": "g\xfczel", "ts": "t-1", "duration": 1.0}\n',
                b'{"text": "\xe7ok", "ts": "t-2", "duration": 1.0}\n']
        cfg.HISTORY_FILE.write_bytes(b"".join(rows))
        cfg.trim_history(2)
        self.assertEqual(cfg.HISTORY_FILE.read_bytes(), rows[1] + rows[2])

    def test_a_delete_keeps_the_bytes_of_the_rows_it_keeps(self):
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        rows = [b'{"text": "go", "ts": "t-0", "duration": 1.0}\n',
                b'{"text": "g\xfczel", "ts": "t-1", "duration": 1.0}\n']
        cfg.HISTORY_FILE.write_bytes(b"".join(rows))
        cfg.delete_history([{"text": "go", "ts": "t-0", "duration": 1.0}])
        self.assertEqual(cfg.HISTORY_FILE.read_bytes(), rows[1])

    def test_a_row_with_a_bad_byte_can_still_be_deleted(self):
        self.write_bytes()
        cfg.delete_history([cfg.read_history()[0]])
        self.assertEqual([row["ts"] for row in cfg.read_history()], ["t-2"])


class MeetingsNotUtf8(DikteTest):
    """The meetings index saved back in another encoding: read with the
    character replaced, rather than the read raising - the main window
    reads it as the application starts."""

    def test_it_is_read(self):
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        cfg.MEETINGS_FILE.write_bytes(
            b'{"base": "20260911-120000", "title": "Toplant\xfd", '
            b'"ts": "t", "duration": 1.0, "status": "done"}\n')
        self.assertEqual([row["base"] for row in cfg.read_meetings()],
                         ["20260911-120000"])


class Meetings(DikteTest):
    def entry(self, base, **changes):
        row = {"base": base, "ts": "2026-08-01 10:00", "title": "",
               "duration": 60.0, "status": "recorded", "error": "", "model": ""}
        row.update(changes)
        return row

    def test_nothing_recorded_yet(self):
        self.assertEqual(cfg.read_meetings(), [])

    def orphan_wav(self, name):
        cfg.MEETINGS_DIR.mkdir(parents=True, exist_ok=True)
        path = cfg.MEETINGS_DIR / name
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(2)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\0" * 16000 * 2 * 2)
        return path

    def test_a_recording_missing_from_the_index_is_recovered(self):
        self.orphan_wav("20260919-120000.wav")
        rows = cfg.read_meetings()
        self.assertEqual([row["base"] for row in rows], ["20260919-120000"])
        self.assertEqual(rows[0]["status"], "recorded")
        self.assertAlmostEqual(rows[0]["duration"], 1.0)

    def test_a_complete_temporary_recording_is_renamed_and_recovered(self):
        tmp = self.orphan_wav("20260919-120001.wav.tmp")
        rows = cfg.read_meetings()
        recovered = cfg.MEETINGS_DIR / "20260919-120001.wav"
        self.assertFalse(tmp.exists())
        self.assertTrue(recovered.exists())
        self.assertEqual([row["base"] for row in rows], ["20260919-120001"])

    def test_an_invalid_temporary_recording_is_left_for_manual_recovery(self):
        cfg.MEETINGS_DIR.mkdir(parents=True, exist_ok=True)
        tmp = cfg.MEETINGS_DIR / "20260919-120002.wav.tmp"
        tmp.write_bytes(b"not a wave")
        self.assertEqual(cfg.read_meetings(), [])
        self.assertTrue(tmp.exists())

    def test_the_document_and_the_recording_share_a_stem(self):
        doc, wav = cfg.meeting_paths("20260801-100000")
        self.assertEqual(doc.name, "20260801-100000.md")
        self.assertEqual(wav.name, "20260801-100000.wav")
        self.assertEqual(doc.parent, cfg.MEETINGS_DIR)

    def test_saving_and_reading_back(self):
        cfg.save_meeting(self.entry("a"))
        cfg.save_meeting(self.entry("b"))
        self.assertEqual([row["base"] for row in cfg.read_meetings()], ["a", "b"])

    def test_saving_the_same_base_replaces_rather_than_appends(self):
        cfg.save_meeting(self.entry("a"))
        cfg.save_meeting(self.entry("a", status="done"))
        rows = cfg.read_meetings()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "done")

    def test_a_row_updated_while_another_is_deleted_keeps_its_update(self):
        """The pipeline updates the meeting it is writing up from its
        thread while the Minutes tab deletes another one from the
        interface's: the delete wrote back the rows it had read, and the
        update between the two was gone - a meeting marked done that the
        list still called failed."""
        cfg.save_meeting(self.entry("a"))
        cfg.save_meeting(self.entry("b"))
        writing, go = threading.Event(), threading.Event()
        real = cfg._write_meetings

        def slow(rows):
            writing.set()
            go.wait(5)
            real(rows)

        with mock.patch.object(cfg, "_write_meetings", slow):
            deleter = threading.Thread(target=cfg.delete_meetings, args=(["b"],))
            deleter.start()
            self.assertTrue(writing.wait(5))
            updater = threading.Thread(
                target=cfg.update_meeting, args=("a",), kwargs={"status": "done"})
            updater.start()
            updater.join(0.3)
            go.set()
            deleter.join(5)
            updater.join(5)
        self.assertEqual([(row["base"], row["status"]) for row in cfg.read_meetings()],
                         [("a", "done")])

    @linux_only
    def test_the_index_is_readable_by_nobody_else(self):
        """It names every meeting and points at its recording."""
        cfg.save_meeting(self.entry("a"))
        cfg.update_meeting("a", status="done")
        self.assertEqual(cfg.MEETINGS_FILE.stat().st_mode & 0o777, 0o600)

    @windows_only
    def test_the_index_is_readable_by_nobody_else_on_windows(self):
        """The same guard as the keys get, for a file that says who met whom
        and where an hour of their conversation is sitting."""
        self.enterContext(restricting_for_real())
        cfg.save_meeting(self.entry("a"))
        cfg.update_meeting("a", status="done")
        entries = acl_entries(cfg.MEETINGS_FILE)
        self.assertTrue(entries)
        self.assertEqual([e for e in entries if "(I)" in e], [],
                         "an inherited entry can reach past this account")
        self.assertTrue([e for e in entries
                         if getpass.getuser().lower() in e.lower()],
                        "the account that owns the meetings cannot read them")

    @linux_only
    def test_the_data_directory_is_kept_to_the_account(self):
        """The meetings, the recordings and the history all land in here."""
        cfg.save_meeting(self.entry("a"))
        self.assertEqual(cfg.DATA_DIR.stat().st_mode & 0o777, 0o700)

    def test_a_row_with_no_base_is_ignored(self):
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        cfg.MEETINGS_FILE.write_text(
            json.dumps({"title": "orphan"}) + "\n" + json.dumps(self.entry("a")) + "\n",
            encoding="utf-8")
        self.assertEqual([row["base"] for row in cfg.read_meetings()], ["a"])

    def test_a_broken_line_is_skipped(self):
        cfg.save_meeting(self.entry("a"))
        with open(cfg.MEETINGS_FILE, "a", encoding="utf-8") as fh:
            fh.write("{oh dear\n")
        self.assertEqual(len(cfg.read_meetings()), 1)

    def test_updating_patches_and_hands_the_row_back(self):
        cfg.save_meeting(self.entry("a"))
        row = cfg.update_meeting("a", status="done", title="Kickoff")
        self.assertEqual(row["status"], "done")
        self.assertEqual(cfg.read_meetings()[0]["title"], "Kickoff")

    def test_updating_one_that_is_gone(self):
        self.assertIsNone(cfg.update_meeting("nope", status="done"))

    def test_deleting_takes_the_files_with_it(self):
        cfg.save_meeting(self.entry("a"))
        doc, wav = cfg.meeting_paths("a")
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text("# minutes", encoding="utf-8")
        wav.write_bytes(b"RIFF")
        cfg.delete_meetings(["a"])
        self.assertEqual(cfg.read_meetings(), [])
        self.assertFalse(doc.exists())
        self.assertFalse(wav.exists())

    def test_deleting_a_row_whose_files_are_already_gone(self):
        cfg.save_meeting(self.entry("a"))
        cfg.delete_meetings(["a"])   # must not raise
        self.assertEqual(cfg.read_meetings(), [])

    def test_a_row_whose_base_points_outside_is_ignored(self):
        """The index sits beside the recordings as text and can be edited by
        hand, and the delete follows what a row says: a base holding a
        separator or a parent would unlink a file that is no meeting's.
        Such a row never existed as far as the list is concerned."""
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        cfg.MEETINGS_FILE.write_text(
            json.dumps(self.entry("..\\escape")) + "\n"
            + json.dumps(self.entry("dir/escape")) + "\n"
            + json.dumps(self.entry("..")) + "\n"
            + json.dumps(self.entry("a")) + "\n",
            encoding="utf-8")
        self.assertEqual([row["base"] for row in cfg.read_meetings()], ["a"])

    def test_a_delete_whose_base_points_outside_deletes_nothing(self):
        """The delete verb takes a name typed at a terminal: one holding a
        path is refused rather than followed out of the meetings."""
        outside = cfg.MEETINGS_DIR / "../../outside.md"
        outside.parent.mkdir(parents=True, exist_ok=True)
        outside.write_text("not a meeting", encoding="utf-8")
        cfg.delete_meetings(["../../outside"])
        self.assertTrue(outside.exists())

    def test_a_base_that_is_not_a_name_is_not_saved(self):
        with self.assertRaises(ValueError):
            cfg.save_meeting(self.entry("dir/a"))


    def test_deleting_nothing(self):
        cfg.save_meeting(self.entry("a"))
        cfg.delete_meetings([])
        self.assertEqual(len(cfg.read_meetings()), 1)


class Recoveries(DikteTest):
    """The paths a user was told their recording is at. The startup sweep
    of the temp directory spares exactly these, however the file is named
    and however old: what was advertised is not the sweep's to take."""

    def test_a_named_path_is_remembered_and_read_back(self):
        one = self.path("one.wav")
        two = self.path("two.wav")
        cfg.add_recovery(str(one))
        cfg.add_recovery(str(two))
        self.assertEqual(cfg.read_recoveries(),
                         {str(pathlib.Path(one).resolve()),
                          str(pathlib.Path(two).resolve())})

    def test_naming_a_path_twice_keeps_one_of_it(self):
        cfg.add_recovery(str(self.path("again.wav")))
        cfg.add_recovery(str(self.path("again.wav")))
        self.assertEqual(len(cfg.read_recoveries()), 1)

    def test_two_processes_merge_paths_without_losing_the_first(self):
        """Hold process A after its read; B must wait for A's whole write."""
        ready = self.path("a-ready")
        b_read = self.path("b-read")
        release = self.path("a-release")
        script = """
import pathlib, sys, time
import config as cfg
data, path, ready, release = map(pathlib.Path, sys.argv[1:])
cfg.DATA_DIR = data
cfg.RECOVERIES_FILE = data / 'recoveries.json'
cfg._restrict_windows = lambda path: None
if ready.name == 'a-ready':
    original = cfg._write_recoveries
    def paused(known):
        ready.touch()
        until = time.monotonic() + 10
        while not release.exists() and time.monotonic() < until:
            time.sleep(.01)
        original(known)
    cfg._write_recoveries = paused
else:
    original = cfg.read_recoveries
    def marked():
        found = original()
        ready.touch()
        return found
    cfg.read_recoveries = marked
cfg.add_recovery(path)
"""
        data = str(cfg.DATA_DIR)
        one = str(self.path("one.wav"))
        two = str(self.path("two.wav"))
        first = subprocess.Popen([sys.executable, "-c", script, data, one,
                                  str(ready), str(release)], cwd=pathlib.Path(__file__).parents[1])
        second = None
        try:
            until = time.monotonic() + 10
            while not ready.exists() and time.monotonic() < until:
                time.sleep(.01)
            self.assertTrue(ready.exists())
            second = subprocess.Popen([sys.executable, "-c", script, data, two,
                                       str(b_read), str(release)], cwd=pathlib.Path(__file__).parents[1])
            # B may run first under the old thread-only lock. With the process
            # lock it waits until A has committed its ledger.
            until = time.monotonic() + 2
            while not b_read.exists() and time.monotonic() < until:
                time.sleep(.01)
        finally:
            release.touch()
            first.wait(timeout=10)
            if second is not None:
                second.wait(timeout=10)
        self.assertEqual((first.returncode, second.returncode), (0, 0))
        self.assertEqual(cfg.read_recoveries(),
                         {str(pathlib.Path(one).resolve()),
                          str(pathlib.Path(two).resolve())})

    def test_an_unreadable_or_absent_ledger_is_no_entries(self):
        self.assertEqual(cfg.read_recoveries(), set())
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        cfg.RECOVERIES_FILE.write_text("not json", encoding="utf-8")
        self.assertEqual(cfg.read_recoveries(), set())
        # Unparseable is not empty: a ledger that cannot be read is moved
        # aside rather than left standing with nothing behind it, so the
        # next write starts clean (found in review).
        self.assertFalse(cfg.RECOVERIES_FILE.exists())
        self.assertTrue(cfg.RECOVERIES_FILE.with_suffix(".json.corrupt").exists())
        cfg.add_recovery(str(self.path("after.wav")))
        self.assertEqual(cfg.read_recoveries(),
                         {str(pathlib.Path(self.path("after.wav")).resolve())})

    def test_an_unknown_theme_reads_as_the_system_look(self):
        """A theme a fork or a future version spelled differently is not a
        palette: painting the window in the fallback while the box says
        "System default" would be the unasked repaint this line does not do
        to anybody (found in review)."""
        self.write_config({"ui_theme": "midnight"})
        self.assertEqual(cfg.Config().data["ui_theme"], "system")

    def test_a_ledger_that_is_not_utf8_is_broken_not_a_crash(self):
        """A power cut, or a hand that saved it back as ANSI with a Turkish
        letter in a path: the ledger is set aside like any broken one, and
        nothing that reads it - the start of every launch among them -
        raises."""
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        cfg.RECOVERIES_FILE.write_bytes(b'["C:\\Users\\\xdeule\\a.wav"]')
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cfg.read_recoveries(), set())
            cfg.prune_recoveries()
            self.assertIsNone(cfg.sweep_spares())
        self.assertTrue(cfg.RECOVERIES_FILE.with_suffix(".json.corrupt").exists())

    def test_a_broken_ledger_set_aside_long_ago_no_longer_holds_the_sweep(self):
        """Sparing every recording is for the while somebody could still be
        acting on a note about one; a broken copy a month old has spoken
        its piece, and the sweep goes back to its ledger."""
        cfg.DATA_DIR.mkdir(parents=True, exist_ok=True)
        corrupt = cfg.RECOVERIES_FILE.with_suffix(".json.corrupt")
        corrupt.write_bytes(bytes(8))
        month = time.time() - 31 * 24 * 3600
        os.utime(corrupt, (month, month))
        self.assertEqual(cfg.sweep_spares(), set())

    def test_a_refused_lock_down_still_records_the_path(self):
        """The ledger can be the one thing between a failure and the sweep:
        a lock-down that is refused is said, and the path is recorded
        anyway, rather than the whole entry going unwritten."""
        with mock.patch.object(cfg, "restrict_to_owner",
                               side_effect=OSError("icacls refused")), \
                contextlib.redirect_stderr(io.StringIO()):
            cfg.add_recovery(str(self.path("told.wav")))
        self.assertEqual(cfg.read_recoveries(),
                         {str(pathlib.Path(self.path("told.wav")).resolve())})

    def test_pruning_takes_only_what_is_gone(self):
        gone = self.path("gone.wav")
        here = self.path("here.wav")
        pathlib.Path(here).write_bytes(b"RIFF")
        cfg.add_recovery(str(gone))
        cfg.add_recovery(str(here))
        cfg.prune_recoveries()
        self.assertEqual(cfg.read_recoveries(),
                         {str(pathlib.Path(here).resolve())})


class Defaults(unittest.TestCase):
    """The table itself, which every command line and settings tab reads."""

    def test_no_setting_defaults_to_none(self):
        """cli._coerce switches on the type of the default, so there has to be one."""
        for key, value in cfg.DEFAULTS.items():
            with self.subTest(key=key):
                self.assertIsNotNone(value)

    def test_the_prompts_ship_empty_so_the_default_can_improve(self):
        for key in ("cleanup_prompt", "file_cleanup_prompt", "meeting_prompt",
                    "assistant_prompt"):
            with self.subTest(key=key):
                self.assertEqual(cfg.DEFAULTS[key], "")

    def test_the_keys_ship_empty(self):
        self.assertEqual(cfg.DEFAULTS["openai_api_key"], "")
        self.assertEqual(cfg.DEFAULTS["openrouter_api_key"], "")

    def test_the_disallowed_tools_ship_empty(self):
        """The fence, the nonce and the audit log are already holding the
        line, and flipping this to deny Bash before anyone has run the real
        CLIs end to end would break voice workflows that were never asked
        about it. The setting is the one flip the owner makes."""
        self.assertEqual(cfg.DEFAULTS["assistant_disallowed_tools"], "")

    def test_the_disallowed_tools_stay_the_string_they_were_typed(self):
        """The separators are split where the list is used, not where it is
        stored, so a value off the command line keeps its commas."""
        self.assertEqual(cli._coerce("assistant_disallowed_tools", "Bash, WebFetch"),
                         "Bash, WebFetch")

    def test_the_google_cleanup_model_has_a_default(self):
        """It is a name Google answers to rather than an OpenRouter id, so
        it cannot be left to whichever setting was there first."""
        self.assertEqual(cfg.DEFAULTS["cleanup_google_model"],
                         "gemini-3.5-flash-lite")

    def test_the_zai_cleanup_model_has_a_default(self):
        """A GLM name on the coding plan's endpoint, which is not an id any
        other provider would answer to."""
        self.assertEqual(cfg.DEFAULTS["cleanup_zai_model"], "glm-4.6")
        self.assertEqual(cfg.DEFAULTS["zai_api_key"], "")
        self.assertEqual(cfg.DEFAULTS["zai_base_url"], api.ZAI_URL)

    def test_the_cleanup_provider_default_is_left_alone(self):
        self.assertEqual(cfg.DEFAULTS["cleanup_provider"], "openrouter")

    def test_ending_a_recording_on_silence_is_off_until_it_is_asked_for(self):
        """Press-to-talk is what the whole interface is built around, and it
        must not change under anybody who did not ask for it."""
        self.assertEqual(cfg.DEFAULTS["vad_stop_seconds"], 0)

    def test_the_echo_gate_is_on_by_default(self):
        """It only ever keeps audio out of an upload whose transcript the
        pipeline drops anyway, so there is nothing to opt into. No row in
        the settings window either: a config flip is the whole switch."""
        self.assertIs(cfg.DEFAULTS["meeting_echo_gate"], True)

    def test_the_words_for_the_marks_are_on_by_default(self):
        """The swap runs on this machine, before the cleanup model, and
        costs nothing; anybody it surprises is switching it off, not on."""
        self.assertIs(cfg.DEFAULTS["spoken_punctuation"], True)

    def test_the_extra_spoken_words_ship_empty(self):
        """A power-user knob with no row in the settings window: the fixed
        table is the whole feature until somebody writes lines of their own."""
        self.assertEqual(cfg.DEFAULTS["spoken_punctuation_extra"], "")

    def test_every_language_specific_prompt_has_both_languages(self):
        for name in ("CLEANUP_PROMPT", "FILE_CLEANUP_PROMPT", "MEETING_PROMPT",
                     "ASSISTANT_PROMPT"):
            for suffix in ("EN", "TR"):
                with self.subTest(prompt=f"{name}_{suffix}"):
                    self.assertTrue(getattr(cfg, f"{name}_{suffix}").strip())




class Profiles(DikteTest):
    def test_none_by_default(self):
        self.assertEqual(cfg.Config()["profiles"], [])

    def test_the_default_list_is_nobody_s_to_change(self):
        """A shallow copy of DEFAULTS handed every Config the one list."""
        conf = cfg.Config()
        conf["profiles"].append({"match": "code"})
        self.assertEqual(cfg.DEFAULTS["profiles"], [])
        self.assertEqual(cfg.Config()["profiles"], [])

    def test_the_list_survives_a_save_and_a_merge(self):
        rows = [{"match": "*teams*", "language": "tr", "paste_shortcut": "",
                 "rules": "Informal."}]
        conf = self.config(profiles=rows)
        conf.save()
        self.assertEqual(cfg.Config()["profiles"], rows)
        conf.merge({"profiles": rows}, {"profiles": []})
        self.assertEqual(conf["profiles"], rows)


class LocalCleanup(DikteTest):
    def test_local_target_carries_the_snapshot_backend_settings(self):
        conf = self.config(transcribe_provider="local", local_model="model-a.gguf",
                           local_threads=3, local_gpu=False,
                           local_binary="whisper-a")
        frozen = conf.snapshot()
        conf["local_model"] = "model-b.gguf"
        conf["local_threads"] = 8
        target = frozen.transcribe_target()
        self.assertEqual(target.model, "model-a.gguf")
        self.assertEqual(target.local_settings, {
            "model": "model-a.gguf", "threads": 3,
            "gpu": False, "binary": "whisper-a",
            "models_dir": str(ggml.models_dir())})
        self.assertEqual(conf.transcribe_target().local_settings["model"],
                         "model-b.gguf")

    def test_local_llm_settings_come_from_the_snapshot(self):
        conf = self.config(local_llm_model="llm-a.gguf", local_llm_threads=2,
                           local_llm_context=4096)
        frozen = conf.snapshot()
        conf["local_llm_model"] = "llm-b.gguf"
        self.assertEqual(frozen.local_llm_settings()["model"], "llm-a.gguf")
        self.assertEqual(frozen.local_llm_settings()["threads"], 2)
        self.assertEqual(frozen.local_llm_settings()["context"], 4096)

    def test_the_local_model_is_what_the_history_records(self):
        conf = self.config(cleanup_provider="local",
                           local_llm_model="gemma-3-4b-it-Q4_K_M.gguf")
        self.assertEqual(cleanup.provider(conf), "local")
        self.assertEqual(cleanup.model(conf), "gemma-3-4b-it-Q4_K_M.gguf")

    def test_it_needs_no_program_on_the_path(self):
        # whisper.cpp and llama.cpp are fetched rather than installed, so unlike
        # Claude Code and Codex there is no executable to look for.
        self.assertEqual(cleanup.executable("local"), "")

    def test_choosing_a_cleanup_provider_leaves_the_meeting_model_alone(self):
        # The setting is OpenRouter's meeting model, read when the minutes
        # go there; picking another cleanup provider must not rewrite it.
        conf = self.config(cleanup_provider="local")
        self.assertEqual(conf["meeting_model"], cfg.DEFAULTS["meeting_model"])

    def test_only_the_cleanup_setting_asks_for_the_local_model(self):
        self.assertFalse(cfg.Config().uses_local_llm())
        self.assertTrue(self.config(cleanup_provider="local").uses_local_llm())


class MeetingTarget(DikteTest):
    """Meetings and files may go to a provider of their own: dictation on a
    server at home, an hour-long meeting on ElevenLabs."""

    def test_the_same_as_dictation_until_one_is_picked(self):
        self.assertEqual(cfg.DEFAULTS["meeting_transcribe_provider"], "")
        conf = self.config(transcribe_provider="custom",
                           custom_base_url="https://stt.example/v1",
                           custom_transcribe_model="turbo")
        self.assertEqual(conf.meeting_target(), conf.transcribe_target())

    def test_a_provider_of_their_own_with_its_own_model(self):
        conf = self.config(transcribe_provider="custom",
                           custom_base_url="https://stt.example/v1",
                           custom_transcribe_model="turbo",
                           meeting_transcribe_provider="elevenlabs",
                           elevenlabs_api_key="sk_e")
        target = conf.meeting_target()
        self.assertEqual((target.provider, target.service, target.api_key, target.model),
                         ("elevenlabs", "ElevenLabs", "sk_e", "scribe_v2"))
        self.assertEqual(conf.transcribe_target().model, "turbo")

    def test_meetings_on_this_machine_while_dictation_is_hosted(self):
        conf = self.config(transcribe_provider="openai", openai_api_key="sk",
                           meeting_transcribe_provider="local",
                           local_model="ggml-base.bin")
        target = conf.meeting_target()
        self.assertEqual((target.provider, target.base_url, target.model),
                         ("local", "", "ggml-base.bin"))
        self.assertEqual(conf.transcribe_target().provider, "openai")

    def test_openrouter_meetings_keep_its_audio_file_model(self):
        conf = self.config(meeting_transcribe_provider="openrouter",
                           openrouter_file_model="google/chirp-3")
        self.assertEqual(conf.meeting_target().file_model, "google/chirp-3")

    def test_scribe_is_sent_the_glossary_as_keyterms_unless_switched_off(self):
        """On by default: the glossary did nothing for Scribe until it was."""
        self.assertIs(cfg.DEFAULTS["scribe_keyterms"], True)
        conf = self.config(transcribe_provider="elevenlabs", elevenlabs_api_key="sk_e")
        self.assertTrue(conf.transcribe_target().keyterms)
        self.assertTrue(conf.meeting_target().keyterms)
        conf["scribe_keyterms"] = False
        self.assertFalse(conf.transcribe_target().keyterms)
        self.assertFalse(conf.meeting_target().keyterms)

    def test_a_provider_this_version_has_never_heard_of_is_dictation_s(self):
        """Not the hosted fallback dictation lands on: a meeting is not sent
        somewhere nobody chose."""
        conf = self.config(transcribe_provider="groq", groq_api_key="gsk",
                           meeting_transcribe_provider="deepgram")
        self.assertEqual(conf.meeting_target(), conf.transcribe_target())

    def test_one_read_off_disk_is_shown_as_dictation_s(self):
        self.write_config({"meeting_transcribe_provider": "deepgram"})
        self.assertEqual(cfg.Config()["meeting_transcribe_provider"], "")
        self.write_config({"meeting_transcribe_provider": "elevenlabs"})
        self.assertEqual(cfg.Config()["meeting_transcribe_provider"], "elevenlabs")

    def test_ready_is_asked_of_the_provider_meetings_go_to(self):
        conf = self.config(transcribe_provider="openai", openai_api_key="sk",
                           meeting_transcribe_provider="elevenlabs")
        self.assertTrue(conf.transcribe_ready())
        self.assertFalse(conf.meeting_ready())
        conf["elevenlabs_api_key"] = "sk_e"
        self.assertTrue(conf.meeting_ready())

    def test_a_meeting_server_needs_an_address_it_would_be_let_through_at(self):
        conf = self.config(transcribe_provider="openai", openai_api_key="sk",
                           meeting_transcribe_provider="custom",
                           custom_base_url="http://192.168.1.20:8000/v1")
        self.assertFalse(conf.meeting_ready())
        conf["custom_base_url"] = "https://stt.example/v1"
        self.assertTrue(conf.meeting_ready())

    def test_ready_follows_dictation_when_they_share_it(self):
        conf = self.config(transcribe_provider="openai")
        self.assertFalse(conf.meeting_ready())
        conf["openai_api_key"] = "sk"
        self.assertTrue(conf.meeting_ready())


class ReadyToRun(DikteTest):
    def setUp(self):
        super().setUp()
        self.patch_attr(ggml, "MODELS_DIR", self.path("models"))

    def install(self, name):
        path = ggml.whisper_model_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"model")

    def test_a_missing_program_is_not_ready(self):
        with mock.patch("shutil.which", return_value=None):
            self.install("ggml-base.bin")
            conf = self.config(local_model="ggml-base.bin")
            self.assertFalse(conf.transcribe_ready())

    def test_a_missing_model_is_not_ready_either(self):
        with mock.patch("shutil.which", return_value="/usr/bin/whisper-server"):
            conf = self.config(local_model="ggml-base.bin")
            self.assertFalse(conf.transcribe_ready())

    def test_both_halves_in_place(self):
        with mock.patch("shutil.which", return_value="/usr/bin/whisper-server"):
            self.install("ggml-base.bin")
            conf = self.config(local_model="ggml-base.bin")
            self.assertTrue(conf.transcribe_ready())

    def test_a_hosted_provider_is_ready_when_it_has_a_key(self):
        conf = self.config(transcribe_provider="openai", openai_api_key="sk-test")
        self.assertTrue(conf.transcribe_ready())

    def test_the_custom_server_is_ready_with_an_address_and_no_key(self):
        """A server of one's own may take no key at all; what it cannot do
        without is the address."""
        self.assertTrue(self.config(transcribe_provider="custom",
                                    custom_base_url="https://stt.example/v1")
                        .transcribe_ready())
        self.assertFalse(self.config(transcribe_provider="custom",
                                     custom_base_url="  ").transcribe_ready())

    def test_the_custom_server_is_not_ready_at_an_address_it_would_refuse(self):
        """Every request to it would be turned down, so "ready" would only
        let a whole meeting be recorded first."""
        for base in ("http://192.168.1.20:8000/v1", "ftp://stt.example/v1",
                     "stt.example/v1"):
            with self.subTest(base=base):
                self.assertFalse(self.config(transcribe_provider="custom",
                                             custom_base_url=base)
                                 .transcribe_ready())
        self.assertTrue(self.config(transcribe_provider="custom",
                                    custom_base_url="http://127.0.0.1:8000/v1")
                        .transcribe_ready())

    def test_how_long_a_model_may_sit_unused(self):
        """Ten minutes by default; off means kept; a window is a minute at
        the least, since the spin box starts there."""
        self.assertEqual(self.config().idle_seconds(), 600)
        self.assertEqual(self.config(local_idle_unload=False).idle_seconds(), 0)
        self.assertEqual(self.config(local_idle_minutes=0).idle_seconds(), 60)
        self.assertEqual(self.config(local_idle_minutes=25).idle_seconds(), 1500)

    def test_the_window_reaches_both_servers(self):
        conf = self.config(local_idle_minutes=3)
        with mock.patch.object(ggml.whisper, "set_idle") as whisper, \
                mock.patch.object(ggml.llm, "set_idle") as llm:
            conf.apply_local()
        whisper.assert_called_once_with(180)
        llm.assert_called_once_with(180)

    def test_the_settings_reach_the_servers(self):
        conf = self.config(local_model="ggml-base.bin", local_threads=4,
                           local_gpu=False, local_llm_model="gemma.gguf",
                           local_llm_context=4096)
        conf.apply_local()
        self.addCleanup(ggml.whisper.configure, model="", threads=0, gpu=True)
        self.assertEqual(ggml.whisper.settings()["model"], "ggml-base.bin")
        self.assertEqual(ggml.whisper.settings()["threads"], 4)
        self.assertFalse(ggml.whisper.settings()["gpu"])
        self.assertEqual(ggml.llm.settings()["context"], 4096)


if __name__ == "__main__":
    unittest.main()
