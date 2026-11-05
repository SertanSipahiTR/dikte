"""The terminal interface, which is the part a script depends on.

Output is a contract as much as an interface: --json prints one object on
stdout, progress goes to stderr so it never lands in a pipe, and the exit code
says which of the four things happened. Nothing here starts an instance; the
socket is faked, and everything that runs locally runs for real.
"""

import contextlib
import io
import json
import sys
import unittest
from unittest import mock

import api
import assistant
import cleanup
import cli
import config as cfg
import hotkey
import hub
import i18n
import ipc
import meeting
from tests.support import DikteTest, fake_urlopen, http_error


class Options:
    """The parsed command line, as much of it as the printers read."""

    def __init__(self, **values):
        self.json = False
        self.quiet = False
        for key, value in values.items():
            setattr(self, key, value)


@contextlib.contextmanager
def captured():
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        yield out, err


class Printing(unittest.TestCase):
    def test_plain_output_is_the_thing_a_person_wanted(self):
        with captured() as (out, err):
            code = cli.out(Options(), {"ok": True, "text": "hello"}, "hello")
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "hello")
        self.assertEqual(err.getvalue(), "")

    def test_json_output_is_one_object(self):
        with captured() as (out, _):
            cli.out(Options(json=True), {"ok": True, "text": "hello"}, "hello")
        self.assertEqual(json.loads(out.getvalue()), {"ok": True, "text": "hello"})

    def test_nothing_to_say_prints_nothing(self):
        with captured() as (out, _):
            cli.out(Options(), {"ok": True})
        self.assertEqual(out.getvalue(), "")

    def test_progress_never_reaches_stdout(self):
        with captured() as (out, err):
            cli.note(Options(), "Transcribing…")
        self.assertEqual(out.getvalue(), "")
        self.assertIn("Transcribing…", err.getvalue())

    def test_quiet_keeps_progress_off_stderr_too(self):
        with captured() as (_, err):
            cli.note(Options(quiet=True), "Transcribing…")
        self.assertEqual(err.getvalue(), "")

    def test_a_failure_goes_to_stderr_and_returns_one(self):
        with captured() as (out, err):
            code = cli.fail(Options(), "no microphone")
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("no microphone", err.getvalue())

    def test_a_failure_as_json_stays_on_stdout(self):
        with captured() as (out, err):
            code = cli.fail(Options(json=True), "no microphone", 3, running=False)
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out.getvalue()),
                         {"ok": False, "error": "no microphone", "running": False})
        self.assertEqual(err.getvalue(), "")


class Coerce(unittest.TestCase):
    """A value off the command line, in the type the setting is stored as."""

    def test_a_string_stays_a_string(self):
        self.assertEqual(cli._coerce("cleanup_model", "some/model"), "some/model")

    def test_the_words_that_mean_true(self):
        for raw in ("1", "true", "TRUE", "yes", "on", " True "):
            with self.subTest(raw=raw):
                self.assertIs(cli._coerce("cleanup_enabled", raw), True)

    def test_the_words_that_mean_false(self):
        for raw in ("0", "false", "no", "off"):
            with self.subTest(raw=raw):
                self.assertIs(cli._coerce("cleanup_enabled", raw), False)

    def test_anything_else_is_not_a_boolean(self):
        with self.assertRaises(ValueError):
            cli._coerce("cleanup_enabled", "maybe")

    def test_a_whole_number(self):
        self.assertEqual(cli._coerce("history_limit", "50"), 50)
        self.assertEqual(cli._coerce("history_limit", "50.9"), 50)

    def test_a_number_with_a_fraction(self):
        self.assertEqual(cli._coerce("silence_db", "-42.5"), -42.5)

    def test_a_list_setting_is_given_as_json(self):
        self.assertEqual(cli._coerce("profiles", '[{"match": "code"}]'),
                         [{"match": "code"}])
        with self.assertRaises(ValueError):
            cli._coerce("profiles", "code")
        with self.assertRaises(ValueError):
            cli._coerce("profiles", '{"match": "code"}')

    def test_something_that_is_not_a_number(self):
        with self.assertRaises(ValueError):
            cli._coerce("history_limit", "lots")

    def test_a_boolean_is_settled_before_it_is_read_as_a_number(self):
        """bool is a subclass of int, so the order of the checks matters."""
        self.assertIs(cli._coerce("cleanup_enabled", "1"), True)


class Masking(unittest.TestCase):
    def test_a_key_is_shown_by_its_last_four(self):
        self.assertEqual(cli._mask("openai_api_key", "sk-abcdefgh1234"), "…1234")

    def test_an_empty_key_is_not_masked_into_something(self):
        self.assertEqual(cli._mask("openai_api_key", ""), "")

    def test_anything_that_is_not_a_key_is_shown(self):
        self.assertEqual(cli._mask("cleanup_model", "some/model"), "some/model")

    def test_both_keys_are_covered(self):
        for key in cli.SECRET_KEYS:
            with self.subTest(key=key):
                self.assertTrue(cli._mask(key, "sk-secret").startswith("…"))

    def test_the_key_of_every_provider_is_covered(self):
        """The test above draws its list from the tuple it is checking, so it
        passes whatever that tuple happens to hold. This one asks the provider
        table instead, which is what gains a row when a provider is added."""
        for provider, who in cfg.TRANSCRIBERS.items():
            with self.subTest(provider=provider, setting=who.key):
                self.assertEqual(cli._mask(who.key, "sk-secret"), "…cret")

    def test_nothing_named_like_a_credential_is_printed_in_full(self):
        """A key that belongs to no provider is still a key."""
        for setting in cfg.DEFAULTS:
            if not setting.endswith("_api_key"):
                continue
            with self.subTest(setting=setting):
                self.assertEqual(cli._mask(setting, "sk-secret"), "…cret")


class Parser(unittest.TestCase):
    """Every verb has to parse, and keep the flag that was typed before it."""

    def parse(self, *argv):
        return cli.build_parser().parse_args(list(argv))

    def test_no_verb_at_all_is_the_settings_window(self):
        # argparse leaves the dest as None; run() is what turns it into "".
        opts = self.parse()
        self.assertIsNone(opts.verb)
        self.assertEqual(opts.func, cli.cmd_plain)

    def test_every_global_shortcut_runs_a_verb_that_exists(self):
        """A shortcut registers a command line; a verb the parser never heard of
        is a key that does nothing at all when it is pressed."""
        for name, spec in hotkey.SHORTCUTS.items():
            with self.subTest(name=name):
                opts = self.parse(spec.verb)
                self.assertTrue(callable(opts.func))

    def test_every_shortcut_can_be_installed_and_removed_by_name(self):
        for name in hotkey.SHORTCUTS:
            with self.subTest(name=name):
                self.assertEqual(self.parse("shortcut", "install", name).which,
                                 name)
                self.assertEqual(self.parse("shortcut", "remove", name).which,
                                 name)

    def test_every_verb_is_wired_to_something(self):
        for verb in ("record", "toggle", "start", "stop", "cancel", "ask",
                     "assist", "session", "transcribe", "meeting", "meetings", "history",
                     "config", "prompt", "devices", "models", "test-key",
                     "doctor", "shortcut", "status", "subscribe", "settings",
                     "restart", "quit", "help"):
            with self.subTest(verb=verb):
                argv = [verb]
                if verb == "transcribe":
                    argv.append("clip.mp3")
                opts = self.parse(*argv)
                self.assertEqual(opts.verb, verb)
                self.assertTrue(callable(opts.func))

    def test_the_old_spellings_still_parse(self):
        for verb in ("ask-cancel", "ask-reset", "meeting-cancel", "pause"):
            with self.subTest(verb=verb):
                self.assertEqual(self.parse(verb).verb, verb)

    def test_a_flag_typed_before_the_verb_survives(self):
        self.assertTrue(self.parse("--json", "status").json)

    def test_a_flag_typed_after_the_verb_works_too(self):
        self.assertTrue(self.parse("status", "--json").json)

    def test_a_flag_before_the_verb_is_not_overwritten_by_the_default(self):
        opts = self.parse("--quiet", "record")
        self.assertTrue(opts.quiet)

    def test_a_command_to_the_agent_is_taken_as_written(self):
        opts = self.parse("ask", "book", "it", "for", "Thursday")
        self.assertEqual(opts.text, ["book", "it", "for", "Thursday"])

    def test_a_command_with_no_text_is_a_recording(self):
        self.assertEqual(self.parse("ask").text, [])

    def test_the_subcommands_of_a_group(self):
        self.assertEqual(self.parse("config", "get", "cleanup_model").key,
                         "cleanup_model")
        self.assertEqual(self.parse("history", "list", "--limit", "5").limit, 5)
        self.assertEqual(self.parse("meetings", "show", "3").which, "3")

    def test_a_group_with_no_subcommand_asks_for_one(self):
        with captured():
            self.assertEqual(self.parse("config").func(Options()), 2)

    def test_the_three_way_flags_start_out_undecided(self):
        """--cleanup and --no-cleanup both given as nothing means the setting."""
        opts = self.parse("transcribe", "clip.mp3")
        self.assertIsNone(opts.cleanup)
        self.assertIsNone(opts.timestamps)
        self.assertFalse(self.parse("transcribe", "clip.mp3", "--no-cleanup").cleanup)
        self.assertTrue(self.parse("transcribe", "clip.mp3", "--cleanup").cleanup)

    def test_a_setting_that_is_not_a_choice_is_refused(self):
        with self.assertRaises(SystemExit), captured():
            self.parse("models", "--provider", "ollama")

    def test_a_flag_that_falls_back_to_the_setting(self):
        self.assertIs(cli._pick(None, True), True)
        self.assertIs(cli._pick(False, True), False)

    def test_the_listening_verb_is_in_the_help(self):
        """A waybar or a script cannot subscribe to a verb it cannot see."""
        self.assertIn("subscribe", cli.build_parser().format_help())

    def test_the_version_is_said_and_that_is_all(self):
        """A packager's first question, answerable with nothing running."""
        with captured() as (out, err):
            with self.assertRaises(SystemExit) as raised:
                self.parse("--version")
        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(out.getvalue().strip(), f"dikte {hub.VERSION}")
        self.assertEqual(err.getvalue(), "")


class ConfigCommands(DikteTest):
    def run_cmd(self, func, **values):
        with captured() as (out, err):
            code = func(Options(**values))
        return code, out.getvalue(), err.getvalue()

    def test_reading_a_setting(self):
        code, out, _ = self.run_cmd(cli.cmd_config_get, key="cleanup_model")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), cfg.DEFAULTS["cleanup_model"])

    def test_reading_a_setting_that_is_not_a_string(self):
        _, out, _ = self.run_cmd(cli.cmd_config_get, key="history_limit")
        self.assertEqual(out.strip(), str(cfg.DEFAULTS["history_limit"]))

    def test_a_setting_nobody_has(self):
        code, _, err = self.run_cmd(cli.cmd_config_get, key="no_such_setting")
        self.assertEqual(code, 2)
        self.assertIn("unknown setting", err)

    def test_writing_a_setting_reaches_the_file(self):
        with mock.patch.object(ipc, "send"):
            code, _, _ = self.run_cmd(cli.cmd_config_set, key="cleanup_model",
                                      value="some/model")
        self.assertEqual(code, 0)
        self.assertEqual(cfg.Config()["cleanup_model"], "some/model")

    def test_a_running_instance_is_told_to_read_it_back(self):
        """It would otherwise write its own copy back over the change."""
        with mock.patch.object(ipc, "send") as send:
            self.run_cmd(cli.cmd_config_set, key="cleanup_model", value="some/model")
        send.assert_called_once_with("reload")

    def test_writing_a_boolean(self):
        with mock.patch.object(ipc, "send"):
            self.run_cmd(cli.cmd_config_set, key="cleanup_enabled", value="off")
        self.assertIs(cfg.Config()["cleanup_enabled"], False)

    def test_a_value_a_choice_does_not_offer_is_turned_away(self):
        """Loading it again would have put it back to the default without a
        word, after the command had said it was set."""
        with mock.patch.object(ipc, "send"):
            code, _, err = self.run_cmd(cli.cmd_config_set,
                                        key="meeting_transcribe_provider",
                                        value="elevenlab")
        self.assertEqual(code, 2)
        self.assertIn("elevenlab", err)
        self.assertIn("elevenlabs", err)
        self.assertEqual(cfg.Config()["meeting_transcribe_provider"], "")

    def test_every_choice_is_still_taken(self):
        for key, value in (("meeting_transcribe_provider", ""),
                           ("meeting_transcribe_provider", "elevenlabs"),
                           ("transcribe_provider", "local"),
                           ("cleanup_provider", "openrouter"),
                           ("assistant_provider", "claude"),
                           ("ui_theme", "nord"), ("ui_language", "tr"),
                           ("overlay_corner", "top-right"), ("teams_meetings", "off")):
            with self.subTest(key=key, value=value), mock.patch.object(ipc, "send"):
                code, _, _ = self.run_cmd(cli.cmd_config_set, key=key, value=value)
                self.assertEqual(code, 0)
                self.assertEqual(cfg.Config()[key], value)

    def test_a_value_of_the_wrong_type(self):
        with mock.patch.object(ipc, "send"):
            code, _, err = self.run_cmd(cli.cmd_config_set,
                                        key="history_limit", value="lots")
        self.assertEqual(code, 2)
        # A number says only what could not be converted; a boolean names the
        # setting as well, because "true or false" needs the context.
        self.assertIn("lots", err)

    def test_a_key_is_masked_when_it_is_written_back(self):
        with mock.patch.object(ipc, "send"):
            _, out, _ = self.run_cmd(cli.cmd_config_set, key="openai_api_key",
                                     value="sk-abcdefgh1234")
        self.assertNotIn("sk-abcdefgh", out)
        self.assertIn("1234", out)

    def test_the_listing_masks_the_keys(self):
        with mock.patch.object(ipc, "send"):
            self.run_cmd(cli.cmd_config_set, key="openai_api_key",
                         value="sk-abcdefgh1234")
        _, out, _ = self.run_cmd(cli.cmd_config_list, reveal=False)
        self.assertNotIn("sk-abcdefgh", out)

    def test_a_key_belongs_to_whoever_asked_for_it_by_name(self):
        with mock.patch.object(ipc, "send"):
            self.run_cmd(cli.cmd_config_set, key="openai_api_key",
                         value="sk-abcdefgh1234")
        _, out, _ = self.run_cmd(cli.cmd_config_list, reveal=True)
        self.assertIn("sk-abcdefgh1234", out)

    def test_the_listing_shortens_a_long_value(self):
        with mock.patch.object(ipc, "send"):
            self.run_cmd(cli.cmd_config_set, key="cleanup_prompt", value="x" * 200)
        _, out, _ = self.run_cmd(cli.cmd_config_list, reveal=False)
        self.assertNotIn("x" * 100, out)

    def test_resetting_one_setting(self):
        with mock.patch.object(ipc, "send"):
            self.run_cmd(cli.cmd_config_set, key="cleanup_model", value="some/model")
            code, _, _ = self.run_cmd(cli.cmd_config_reset, key=["cleanup_model"],
                                      all=False)
        self.assertEqual(code, 0)
        self.assertEqual(cfg.Config()["cleanup_model"], cfg.DEFAULTS["cleanup_model"])

    def test_resetting_nothing_asks_what_to_reset(self):
        code, _, err = self.run_cmd(cli.cmd_config_reset, key=[], all=False)
        self.assertEqual(code, 2)
        self.assertIn("--all", err)

    def test_resetting_everything(self):
        with mock.patch.object(ipc, "send"):
            self.run_cmd(cli.cmd_config_set, key="cleanup_model", value="some/model")
            self.run_cmd(cli.cmd_config_reset, key=[], all=True)
        self.assertEqual(cfg.Config()["cleanup_model"], cfg.DEFAULTS["cleanup_model"])

    def test_where_things_are_stored(self):
        _, out, _ = self.run_cmd(cli.cmd_config_path, json=True)
        paths = json.loads(out)
        self.assertEqual(paths["config"], str(cfg.CONFIG_FILE))
        self.assertEqual(paths["history"], str(cfg.HISTORY_FILE))

    def test_the_prompt_a_run_would_really_send(self):
        _, out, _ = self.run_cmd(cli.cmd_prompt, which="cleanup")
        self.assertEqual(out.strip(), cfg.CLEANUP_PROMPT_EN.strip())

    def test_all_four_prompts_at_once(self):
        _, out, _ = self.run_cmd(cli.cmd_prompt, which=None, json=True)
        self.assertEqual(set(json.loads(out)["prompts"]),
                         {"cleanup", "subtitles", "meeting", "agent"})


class Providers(DikteTest):
    """The terminal reaches every provider the settings window does."""

    def run_cmd(self, func, **values):
        with captured() as (out, err):
            code = func(Options(**values))
        return code, out.getvalue(), err.getvalue()

    def test_a_provider_the_settings_window_offers_is_a_choice_here_too(self):
        parser = cli.build_parser()
        for provider in cfg.TRANSCRIBERS:
            with self.subTest(provider=provider):
                opts = parser.parse_args(["models", "--provider", provider])
                self.assertEqual(opts.provider, provider)
                self.assertEqual(parser.parse_args(["test-key", provider]).which,
                                 provider)

    def test_every_agent_the_settings_window_offers_is_a_choice_here_too(self):
        for provider in assistant.PROVIDERS:
            with self.subTest(provider=provider):
                opts = cli.build_parser().parse_args(
                    ["ask", "--provider", provider, "hi"])
                self.assertEqual(opts.provider, provider)

    def test_the_model_list_is_read_from_the_chosen_provider(self):
        self.write_config({"groq_api_key": "gsk-test"})
        with fake_urlopen({"data": [{"id": "whisper-large-v3"}]}) as calls:
            code, out, _ = self.run_cmd(cli.cmd_models, provider="groq",
                                        transcription=False)
        self.assertEqual(code, 0)
        self.assertEqual(calls[0].full_url, "https://api.groq.com/openai/v1/models")
        self.assertEqual(out.strip(), "whisper-large-v3")

    def test_a_key_that_is_not_there_is_reported_under_its_own_name(self):
        code, out, _ = self.run_cmd(cli.cmd_test_key, which="groq")
        self.assertEqual(code, 1)
        self.assertIn("groq", out)
        self.assertIn("Groq", out)


class Doctor(DikteTest):
    """One pass over everything the settings window checks behind its buttons."""

    def run_doctor(self, as_json=True, **settings):
        self.write_config(settings)
        with mock.patch.object(ipc, "send", return_value=None), \
                captured() as (out, _err):
            cli.cmd_doctor(Options(json=as_json))
        return json.loads(out.getvalue()) if as_json else out.getvalue()

    def test_cleanup_on_openrouter_is_a_question_about_the_key(self):
        reply = self.run_doctor(cleanup_model="some/model")
        self.assertEqual(reply["cleanup"]["provider"], "openrouter")
        self.assertEqual(reply["cleanup"]["model"], "some/model")
        self.assertIn("OpenRouter key, cleaning up on some/model",
                      self.run_doctor(as_json=False, cleanup_model="some/model"))

    def test_hosted_cleanup_reports_its_own_key(self):
        for provider, setting, label in (
                ("google", "google_api_key", "Google AI Studio"),
                ("zai", "zai_api_key", "Z.ai")):
            with self.subTest(provider=provider):
                reply = self.run_doctor(cleanup_provider=provider,
                                        **{setting: "test-key"})
                self.assertTrue(reply["cleanup"]["key"])
                self.assertIn(f"{label} key", self.run_doctor(
                    as_json=False, cleanup_provider=provider,
                    **{setting: "test-key"}))

    def test_local_transcription_is_readiness_not_a_missing_key(self):
        with mock.patch.object(cfg.Config, "local_whisper_ready", return_value=True):
            reply = self.run_doctor(transcribe_provider="local",
                                    local_model="ggml-large.bin")
            said = self.run_doctor(as_json=False, transcribe_provider="local",
                                   local_model="ggml-large.bin")
        self.assertIsNone(reply["transcription"]["key"])
        self.assertTrue(reply["transcription"]["ready"])
        self.assertIn("Local whisper ready", said)
        self.assertNotIn("Local whisper key", said)

    def test_only_programs_this_platform_could_have_are_looked_for(self):
        """Every line here is a tick or a cross, and a cross against a program
        that does not exist on the platform reads as something to go and fix."""
        reply = self.run_doctor()
        linux = {"pw-record", "wl-copy", "ydotool", "pactl", "kwriteconfig6"}
        looked_for = set(reply["programs"])
        if sys.platform == "win32":
            self.assertEqual(looked_for & linux, set())
        else:
            self.assertTrue(looked_for & linux)

    def test_a_custom_server_with_no_key_is_not_ticked_for_one(self):
        """What it needs is an address; a key it may do without, and a tick
        beside "key" read as one being there."""
        said = self.run_doctor(as_json=False, transcribe_provider="custom",
                               custom_base_url="https://stt.example/v1")
        self.assertNotIn("Custom server key", said)
        self.assertIn("Custom server address", said)
        self.assertIn("no key", said)

    def test_ffmpeg_is_wanted_everywhere(self):
        self.assertIn("ffmpeg", self.run_doctor()["programs"])

    def test_cleanup_on_a_cli_is_a_question_about_the_program(self):
        reply = self.run_doctor(cleanup_provider="codex",
                                cleanup_codex_model="gpt-5.4")
        self.assertEqual(reply["cleanup"]["provider"], "codex")
        self.assertEqual(reply["cleanup"]["model"], "gpt-5.4")
        self.assertIn("codex", reply["programs"])
        self.assertIn("codex, cleaning up on gpt-5.4",
                      self.run_doctor(as_json=False, cleanup_provider="codex",
                                      cleanup_codex_model="gpt-5.4"))

    def test_every_provider_that_can_be_set_can_be_reported_on(self):
        """The cleanup line looks a program up by name, and the one that runs
        on this machine has none: it used to reach the table with an empty
        name and raise, so `dikte doctor` answered a shipped setting with a
        traceback."""
        for provider in cleanup.PROVIDERS:
            with self.subTest(provider=provider):
                said = self.run_doctor(as_json=False,
                                       cleanup_provider=provider)
                self.assertIn("cleaning up", said)

    def test_cleaning_up_here_with_no_model_is_a_cross_rather_than_a_blank(self):
        """local_llm_model is empty until something has been downloaded, and
        a line that trails off after "cleaning up on" is the one question
        doctor exists to answer left unanswered."""
        said = self.run_doctor(as_json=False, cleanup_provider="local",
                               local_llm_model="")
        self.assertIn("✗ cleaning up here, but no local model is chosen", said)
        chosen = self.run_doctor(as_json=False, cleanup_provider="local",
                                 local_llm_model="qwen3-4b.gguf")
        self.assertIn("✓ cleaning up on qwen3-4b.gguf", chosen)


class EveryProviderIsAsked(DikteTest):
    """A provider added to the table joins --provider and test-key for free.

    Being asked is not the same as being understood. Three of the four answer
    OpenAI's /models; Google has an API of its own and OpenRouter reports
    credit instead. Google was added to the table and taught to the settings
    window, and the command line went on sending it a request it does not
    speak - so `dikte test-key` called a working key broken, and the one test
    that covered this only checked that argparse accepted the name.
    """

    def asked(self, run):
        """The URLs one command reached for, and the headers it sent.

        What comes back is not the point and is the wrong shape for one
        endpoint or another whatever is handed over, so a reply that cannot
        be read is allowed to fail: the question is which service was asked.
        """
        with fake_urlopen({"data": [{"id": "whisper-1"}]}) as calls, \
                captured():
            try:
                run()
            except Exception:      # noqa: BLE001 - the reply, not the request
                pass
        return [(call.full_url, dict(call.headers)) for call in calls]

    @staticmethod
    def reachable(who):
        """A key, and an address for the one provider that ships without."""
        return {who.key: "a-key",
                who.url: cfg.DEFAULTS[who.url] or "https://stt.example/v1"}

    def test_each_provider_answers_with_models_of_its_own(self):
        """What matters is that the command line understands the provider,
        not that it goes to the network for it: one of them publishes two
        transcription models and nothing else, so its list is simply known.
        Where a request is made, it has to be one that provider answers."""
        for provider, who in cfg.TRANSCRIBERS.items():
            with self.subTest(provider=provider):
                self.write_config(self.reachable(who))
                # One reply carrying every shape asked for, so the loop can
                # stay one loop: OpenAI's data list and Google's models list
                # are different words for the same question.
                reply = {
                    "data": [{"id": "whisper-1"}],
                    "models": [{"name": "models/gemini-3.5-flash",
                                "supportedGenerationMethods": ["generateContent"]}],
                }
                with fake_urlopen(reply) as calls, captured() as (out, _err):
                    cli.cmd_models(Options(json=True, provider=provider,
                                           transcription=False))
                answered = json.loads(out.getvalue())
                self.assertTrue(answered["models"],
                                f"{provider} offered nothing")
                if not calls:
                    continue
                url = calls[0].full_url
                headers = {n.lower() for n in calls[0].headers}
                expected = self.reachable(who)[who.url].rstrip("/")
                self.assertTrue(url.startswith(expected),
                                f"{provider} was sent to {url}")
                # Reaching the right host is not the same as speaking to it.
                # Google's path and OpenAI's are different words entirely.
                self.assertIn("/models", url)
                if provider == "google":
                    self.assertIn("x-goog-api-key", headers)

    def test_a_key_is_tested_against_the_service_that_holds_it(self):
        for provider, who in cfg.TRANSCRIBERS.items():
            with self.subTest(provider=provider):
                self.write_config(self.reachable(who))
                asked = self.asked(lambda: cli.cmd_test_key(
                    Options(json=True, which=provider)))
                self.assertTrue(asked, f"{provider} was never checked")
                url, _headers = asked[0]
                expected = self.reachable(who)[who.url].rstrip("/")
                self.assertTrue(url.startswith(expected),
                                f"{provider} was checked at {url}")

    def test_all_leaves_out_a_custom_server_nobody_set_up(self):
        """It has no address until somebody types one, and a server nobody
        uses is not a key that failed."""
        self.write_config({})

        def status(name, key, base, service):
            if name == "custom":
                api.custom_base(base, service)
            return "fine"

        with mock.patch.object(api, "key_status", side_effect=status), \
                captured() as (out, _err):
            code = cli.cmd_test_key(Options(json=True, which="all"))
        reply = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        self.assertIsNone(reply["keys"]["custom"]["ok"])
        self.assertIn("no address", reply["keys"]["custom"]["message"])

        self.write_config({"ui_language": "tr"})
        self.addCleanup(i18n.set_language, "en")
        with mock.patch.object(api, "key_status", side_effect=status), \
                captured() as (out, _err):
            cli.cmd_test_key(Options(json=True, which="all"))
        self.assertEqual(json.loads(out.getvalue())["keys"]["custom"]["message"],
                         "adres girilmemiş, atlandı")

    def test_the_custom_server_is_named_in_the_language_of_the_rest(self):
        self.write_config({"ui_language": "tr",
                           "custom_base_url": "https://stt.example/v1"})
        self.addCleanup(i18n.set_language, "en")
        with fake_urlopen(http_error(403, '{"detail": "Not authenticated"}')), \
                captured() as (out, _err):
            cli.cmd_test_key(Options(json=True, which="custom"))
        message = json.loads(out.getvalue())["keys"]["custom"]["message"]
        self.assertIn("Özel sunucu", message)

    def test_google_is_asked_with_its_own_header(self):
        """Its key goes in a header of its own name; sent as a bearer token
        it is simply not a key, and the answer says the request was bad."""
        self.write_config({"google_api_key": "AIza-test"})
        asked = self.asked(lambda: cli.cmd_test_key(
            Options(json=True, which="google")))
        _url, headers = asked[0]
        lowered = {name.lower(): value for name, value in headers.items()}
        self.assertEqual(lowered.get("X-goog-api-key".lower()), "AIza-test")
        self.assertNotIn("authorization", lowered)


class Finding(DikteTest):
    def test_no_history_at_all(self):
        self.assertIsNone(cli._find_history("last"))

    def test_the_newest_entry(self):
        for text in ("first", "second"):
            cfg.append_history({"ts": "now", "text": text})
        self.assertEqual(cli._find_history("last")["text"], "second")
        self.assertEqual(cli._find_history("1")["text"], "second")
        self.assertEqual(cli._find_history("2")["text"], "first")

    def test_counting_past_the_end(self):
        cfg.append_history({"ts": "now", "text": "only one"})
        self.assertIsNone(cli._find_history("2"))
        self.assertIsNone(cli._find_history("0"))

    def test_something_that_is_not_a_number(self):
        cfg.append_history({"ts": "now", "text": "only one"})
        self.assertIsNone(cli._find_history("yesterday"))

    def test_a_meeting_by_its_stem(self):
        for base in ("20260801-100000", "20260802-110000"):
            cfg.save_meeting({"base": base, "status": "done"})
        self.assertEqual(cli._find_meeting("20260801-100000")["base"],
                         "20260801-100000")

    def test_a_meeting_by_the_start_of_its_stem(self):
        for base in ("20260801-100000", "20260801-110000"):
            cfg.save_meeting({"base": base, "status": "done"})
        self.assertEqual(cli._find_meeting("20260801-1")["base"], "20260801-110000")

    def test_a_meeting_by_the_date_it_was_recorded(self):
        """A stem is all digits too, so a date must not be read as a position."""
        for base in ("20260801-100000", "20260801-140000", "20260802-110000"):
            cfg.save_meeting({"base": base, "status": "done"})
        self.assertEqual(cli._find_meeting("20260801")["base"], "20260801-140000")

    def test_a_meeting_by_position(self):
        for base in ("20260801-100000", "20260802-110000"):
            cfg.save_meeting({"base": base, "status": "done"})
        self.assertEqual(cli._find_meeting("1")["base"], "20260802-110000")
        self.assertEqual(cli._find_meeting("2")["base"], "20260801-100000")
        self.assertEqual(cli._find_meeting("last")["base"], "20260802-110000")

    def test_a_position_wins_while_there_are_that_many_meetings(self):
        """Counting back is what a small number has always meant, and a stem
        never starts with one: it starts with the year."""
        for base in ("20260801-100000", "20260802-110000"):
            cfg.save_meeting({"base": base, "status": "done"})
        self.assertEqual(cli._find_meeting("2")["base"], "20260801-100000")

    def test_counting_past_the_end_finds_nothing_rather_than_the_wrong_one(self):
        cfg.save_meeting({"base": "20260801-100000", "status": "done"})
        self.assertIsNone(cli._find_meeting("9"))
        self.assertIsNone(cli._find_meeting("0"))

    def test_a_meeting_nobody_recorded(self):
        cfg.save_meeting({"base": "20260801-100000", "status": "done"})
        self.assertIsNone(cli._find_meeting("20261231"))


class MailingTheMinutes(DikteTest):
    """`dikte meetings mail <which>`: the minutes as a draft in Outlook, the
    way the Minutes tab's button opens it. Never sent."""

    def meeting(self, status="done", document=True):
        base = "20261105-100000"
        cfg.save_meeting({"base": base, "status": status, "title": "Bütçe",
                          "participants": "Ali\nAyşe"})
        if not document:
            return
        doc_path, _ = cfg.meeting_paths(base)
        doc_path.parent.mkdir(parents=True, exist_ok=True)
        doc_path.write_text(meeting.build_document(
            "Bütçe", "2026-11-05 10:00", 600, "## Özet\nTamam.", "[00:00] Ben: x"),
            encoding="utf-8")

    def mail(self, *argv, **draft):
        with mock.patch.object(cli.outlook, "draft_mail", **draft) as call, \
                captured() as (out, err):
            code = cli.run(["meetings", "mail", *argv])
        return code, out.getvalue(), err.getvalue(), call

    def test_the_minutes_open_as_a_draft(self):
        self.meeting()
        code, out, _, call = self.mail("--json", "1")
        self.assertEqual(code, 0)
        to, subject, html = call.call_args.args
        self.assertEqual((to, subject), (["Ali", "Ayşe"], "Bütçe"))
        self.assertIn("Tamam.", html)
        self.assertTrue(json.loads(out)["ok"])

    def test_a_meeting_without_minutes_is_not_mailed(self):
        self.meeting(status="transcribed")
        code, _, err, call = self.mail("1")
        self.assertEqual(code, 1)
        call.assert_not_called()
        self.assertIn("no minutes", err)

    def test_written_minutes_whose_file_is_gone_are_said_to_be_missing(self):
        """A meeting marked done was answered "no minutes have been written
        for it yet" beside "status": "done" (found in review)."""
        self.meeting(document=False)
        code, out, _, call = self.mail("--json", "1")
        self.assertEqual(code, 1)
        call.assert_not_called()
        doc_path, _ = cfg.meeting_paths("20261105-100000")
        self.assertEqual(json.loads(out), {
            "ok": False, "error": f"The minutes file is missing: {doc_path}",
            "base": "20261105-100000", "status": "done"})

    def test_an_outlook_it_cannot_reach_is_said(self):
        self.meeting()
        code, _, err, _ = self.mail("1", side_effect=cli.outlook.Unavailable(
            "Outlook is not running."))
        self.assertEqual(code, 1)
        self.assertIn("Outlook is not running.", err)

    def test_no_such_meeting(self):
        code, _, err, call = self.mail("1")
        self.assertEqual(code, 1)
        call.assert_not_called()


class WithoutAnInstance(DikteTest):
    """Nothing is listening on the socket, which is three different things.

    A verb that can start the application does; one that asks for a state the
    application is already in succeeds; anything else fails with code 3.
    """

    def run_verb(self, argv):
        # launch_gui replaces this process with the application, so it never
        # comes back in real use and must not be allowed to here. Stdin is an
        # empty pipe, the way a script leaves it, so the ask verb reads it and
        # finds no question there.
        with mock.patch.object(ipc, "send", return_value=None), \
                mock.patch.object(cli, "launch_gui") as launch, \
                mock.patch.object(sys, "stdin", io.StringIO()), \
                captured() as (out, err):
            code = cli.run(argv)
        return code, out.getvalue(), err.getvalue(), launch

    def test_pressing_the_key_on_a_fresh_login_starts_it_recording(self):
        """What the KDE shortcut has always relied on."""
        _, _, _, launch = self.run_verb(["toggle"])
        launch.assert_called_once_with("toggle")

    def test_every_verb_that_opens_a_window_can_start_it(self):
        for verb in ("settings", "toggle", "ask", "meeting"):
            with self.subTest(verb=verb):
                self.assertTrue(self.run_verb([verb])[3].called)

    def test_a_verb_asked_to_wait_starts_nothing(self):
        """There would be no run to wait for; the process would just be replaced."""
        _, _, _, launch = self.run_verb(["toggle", "--wait"])
        launch.assert_not_called()

    def test_asking_it_to_stop_when_it_is_not_going_is_not_a_failure(self):
        for verb in ("cancel", "quit", "restart", "ask-reset", "pause"):
            with self.subTest(verb=verb):
                code, _, _, _ = self.run_verb([verb])
                self.assertEqual(code, 0)

    def test_anything_else_says_nothing_is_running(self):
        # assist starts a question as often as it stops one, and a start
        # that came to nothing is not the state that was asked for.
        for argv in (["record"], ["start"], ["assist"]):
            with self.subTest(argv=argv):
                code, _, err, _ = self.run_verb(argv)
                self.assertEqual(code, cli.NOT_RUNNING)
                self.assertIn("not running", err)

    def test_status_answers_the_question_rather_than_failing_it(self):
        """"Is it running" has an answer when it is not, and it goes to stdout."""
        code, out, _, _ = self.run_verb(["status"])
        self.assertEqual(code, cli.NOT_RUNNING)
        self.assertIn("not running", out)

    def test_status_as_json_says_so_in_a_field(self):
        _, out, _, _ = self.run_verb(["--json", "status"])
        self.assertFalse(json.loads(out)["running"])

    def test_status_says_when_the_recording_is_held(self):
        reply = {"ok": True, "running": True, "dictation": "recording",
                 "paused": True, "ask": "idle", "meeting": "idle",
                 "agent": "Claude", "listener": True}
        with mock.patch.object(ipc, "send", return_value=reply), \
                captured() as (out, _):
            cli.run(["status"])
        self.assertIn("dictation: recording  (paused)", out.getvalue())

    def test_status_names_the_application_the_recording_is_for(self):
        reply = {"ok": True, "running": True, "dictation": "recording",
                 "paused": False, "ask": "idle", "meeting": "idle",
                 "agent": "Claude", "listener": True,
                 "application": "ms-teams.exe", "profile": "*teams*"}
        with mock.patch.object(ipc, "send", return_value=reply), \
                captured() as (out, _):
            cli.run(["status"])
        self.assertIn("application: ms-teams.exe  (profile: *teams*)", out.getvalue())
        reply.update({"application": "outlook.exe", "profile": ""})
        with mock.patch.object(ipc, "send", return_value=reply), \
                captured() as (out, _):
            cli.run(["status"])
        self.assertIn("application: outlook.exe", out.getvalue())
        self.assertNotIn("profile", out.getvalue())

    def test_the_answer_says_so_in_json_too(self):
        code, out, _, _ = self.run_verb(["--json", "record"])
        self.assertEqual(code, cli.NOT_RUNNING)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["running"])

    def test_a_verb_that_needs_nothing_running_still_works(self):
        with captured() as (out, _):
            code = cli.run(["config", "get", "cleanup_model"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), cfg.DEFAULTS["cleanup_model"])


class Replies(DikteTest):
    """What the instance said, turned into output and an exit code."""

    def run_verb(self, argv, reply):
        with mock.patch.object(ipc, "send", return_value=reply), \
                captured() as (out, err):
            code = cli.run(argv)
        return code, out.getvalue(), err.getvalue()

    def test_a_dictation_prints_its_transcript(self):
        code, out, _ = self.run_verb(["stop", "--wait"],
                                     {"ok": True, "text": "Book it for Thursday."})
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "Book it for Thursday.")

    def test_invalid_duration_or_timeout_never_reaches_ipc(self):
        cases = (("record", "--seconds"), ("record", "--timeout"),
                 ("stop", "--timeout"), ("meeting", "--timeout"))
        for verb, flag in cases:
            for value in ("nan", "inf", "-1", "2147483.648"):
                with self.subTest(verb=verb, flag=flag, value=value), \
                        mock.patch.object(ipc, "send") as send, \
                        captured():
                    with self.assertRaises(SystemExit) as stopped:
                        cli.build_parser().parse_args([verb, flag, value])
                    self.assertEqual(stopped.exception.code, 2)
                    send.assert_not_called()

    def test_a_dictation_that_failed(self):
        code, out, err = self.run_verb(["stop", "--wait"],
                                       {"ok": False, "error": "No speech detected"})
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("No speech", err)

    def test_a_warning_goes_to_stderr_beside_the_answer(self):
        code, out, err = self.run_verb(
            ["stop", "--wait"],
            {"ok": True, "text": "hello", "warning": "cleanup failed"})
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "hello")
        self.assertIn("cleanup failed", err)

    def test_a_verb_with_nothing_to_say_prints_nothing(self):
        code, out, _ = self.run_verb(["restart"], {"ok": True})
        self.assertEqual(code, 0)
        self.assertEqual(out, "")

    def test_cancelling_something_that_is_not_running_is_not_a_failure(self):
        with mock.patch.object(ipc, "send", return_value={"ok": True, "legacy": True}), \
                captured():
            self.assertEqual(cli.run(["cancel"]), 0)


class Listening(DikteTest):
    """dikte subscribe: the running instance telling this terminal what it is
    doing, one line at a time, for as long as it does.

    The lines are printed verbatim - each one is already a JSON object, so
    --json is tolerated with nothing to add - and the only two endings are
    quiet ones: the instance going away, or a Ctrl+C.
    """

    class Stream:
        """QLocalSocket as the listening verb reads it."""

        def __init__(self, *events, connected=True, interrupt_after=None):
            self.connected = connected
            self.events = list(events)
            self.interrupt_after = interrupt_after
            self.written = b""
            self.disconnected = False
            self._waits = 0
            self.gone = False

        def connectToServer(self, name):
            pass

        def waitForConnected(self, ms):
            return self.connected

        def write(self, data):
            self.written += bytes(data)

        def flush(self):
            pass

        def waitForBytesWritten(self, ms):
            return True

        def waitForReadyRead(self, ms):
            self._waits += 1
            if (self.interrupt_after is not None
                    and self._waits > self.interrupt_after):
                raise KeyboardInterrupt
            if self.events:
                return True
            self.gone = self.interrupt_after is None
            return False

        def readAll(self):
            return self.events.pop(0) if self.events else b""

        def state(self):
            return (ipc.QLocalSocket.LocalSocketState.UnconnectedState
                    if self.gone
                    else ipc.QLocalSocket.LocalSocketState.ConnectedState)

    def run_verb(self, socket):
        with captured() as (out, err):
            with mock.patch.object(ipc, "QLocalSocket", return_value=socket):
                code = cli.cmd_subscribe(Options(verb="subscribe"))
        return code, out.getvalue(), err.getvalue()

    def test_the_events_are_printed_as_they_come(self):
        code, out, err = self.run_verb(self.Stream(
            b'{"event": "state", "kind": "dictation", "state": "recording"}\n'))
        self.assertEqual(code, 0)
        self.assertEqual(
            out,
            '{"event": "state", "kind": "dictation", "state": "recording"}\n')
        self.assertEqual(err, "")

    def test_no_instance_running_is_the_usual_not_running(self):
        code, out, err = self.run_verb(self.Stream(connected=False))
        self.assertEqual(code, cli.NOT_RUNNING)
        self.assertIn("not running", err)

    def test_a_ctrl_c_ends_the_stream_cleanly(self):
        code, out, err = self.run_verb(self.Stream(interrupt_after=1))
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()


class Output(unittest.TestCase):
    """What the terminal is handed, before anything is written to it.

    Windows starts a program on the machine's legacy code page rather than on
    UTF-8, and the check marks the status lines are built from are not in it.
    print() raises on that instead of mangling the character, so a command
    that has run perfectly well ends in a traceback.
    """

    class FakeStream:
        def __init__(self, encoding):
            self.encoding = encoding
            self.asked = []

        def reconfigure(self, **kwargs):
            self.asked.append(kwargs)
            self.encoding = kwargs.get("encoding", self.encoding)

    def test_a_legacy_code_page_is_turned_into_utf8(self):
        stream = self.FakeStream("cp1254")
        cli.speak_utf8(stream)
        self.assertEqual(stream.asked, [{"encoding": "utf-8", "errors": "replace"}])

    def test_a_console_already_on_utf8_is_left_alone(self):
        stream = self.FakeStream("utf-8")
        cli.speak_utf8(stream)
        self.assertEqual(stream.asked, [])

    def test_a_stream_that_cannot_be_reconfigured_is_not_an_error(self):
        """A pipe, a file somebody redirected into, or a captured stream in a
        test runner. None of them is a reason for the command to fail."""
        cli.speak_utf8(io.StringIO())

    def test_the_glyphs_the_status_lines_use_survive_it(self):
        for glyph in ("\u2713", "\u2717", "\u2192"):
            with self.subTest(glyph=glyph):
                self.assertEqual(glyph.encode("utf-8").decode("utf-8"), glyph)
