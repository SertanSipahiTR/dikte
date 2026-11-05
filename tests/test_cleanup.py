"""Who cleans the transcript up, and what they are asked.

The CLIs are faked at cleanup._run, the one call into subprocess: what the
tests read is the argument list
each one is given, where the answer is picked up from, and what happens to the
chain when the program is missing, slow or unhappy. The OpenRouter path is the
one that was always there and is checked here only for still being taken.
"""

import contextlib
import io
import os
import re
import subprocess
import json
import unittest
from unittest import mock

import api
import cleanup
import config as cfg
import ggml
from tests.support import (
    DikteTest,
    fake_urlopen,
    sent_json,
    url_error,
    windows_only,
)
from tests.test_api import FakeServer, chat_reply


class Call(list):
    """The argument list a run was given, with what went in beside it."""
    stdin = None
    system_prompt = None
    cwd = None


def fake_run(stdout="", code=0, stderr="", last_message=""):
    """Stand in for cleanup._run, writing the file Codex would have written."""
    calls = []

    def run(cmd, **kwargs):
        call = Call(cmd)
        call.stdin = kwargs.get("input")
        call.cwd = kwargs.get("cwd")
        # Gone once the run is over, so read here, where the program would.
        if "--system-prompt-file" in cmd:
            with open(cmd[cmd.index("--system-prompt-file") + 1],
                      encoding="utf-8") as fh:
                call.system_prompt = fh.read()
        calls.append(call)
        if last_message and "-o" in cmd:
            with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as fh:
                fh.write(last_message)
        return subprocess.CompletedProcess(cmd, code, stdout, stderr)

    return mock.patch.object(cleanup, "_run", side_effect=run), calls


class TheLocalModel(DikteTest):
    """llama.cpp on this machine, held for the length of the request so the
    idle unload does not take the model away from a block still being
    cleaned up."""

    def test_the_model_is_held_while_it_answers(self):
        seen = []
        server = mock.Mock()
        server.serve.return_value = "http://127.0.0.1:1/v1"
        server.settings.return_value = {"context": 0}
        server.holding = False

        @contextlib.contextmanager
        def busy(aborter=None, settings=None):
            server.holding = True
            try:
                yield
            finally:
                server.holding = False

        server.busy = busy
        self.patch_attr(ggml, "llm", server)

        def answer(*args, **kwargs):
            seen.append(server.holding)
            return "Clean."

        with mock.patch.object(api, "cleanup", side_effect=answer):
            self.assertEqual(cleanup._local("dirty", self.config(), "rules", 30),
                             "Clean.")
        self.assertEqual(seen, [True])
        self.assertFalse(server.holding)


class Provider(DikteTest):
    def test_the_default_is_still_openrouter(self):
        self.assertEqual(cleanup.provider(self.config()), "openrouter")

    def test_a_provider_this_version_does_not_have(self):
        self.assertEqual(
            cleanup.provider(self.config(cleanup_provider="ollama")), "openrouter")

    def test_each_one_is_recognised(self):
        for name in cleanup.PROVIDERS:
            with self.subTest(name=name):
                self.assertEqual(
                    cleanup.provider(self.config(cleanup_provider=name)), name)

    def test_what_each_one_runs(self):
        self.assertEqual(cleanup.executable("claude"), "claude")
        self.assertEqual(cleanup.executable("codex"), "codex")
        self.assertEqual(cleanup.executable("agy"), "agy")
        self.assertEqual(cleanup.executable("openrouter"), "")
        self.assertEqual(cleanup.executable("google"), "")
        self.assertEqual(cleanup.executable("zai"), "")

    def test_the_model_named_in_the_history_is_the_one_that_did_it(self):
        self.assertEqual(cleanup.model(self.config(cleanup_model="some/model")),
                         "some/model")
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="claude")), "haiku")
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="claude",
                                      cleanup_claude_model="opus")), "opus")
        # Codex on its own default has no model id to report, only a name.
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="codex")), "codex")
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="codex",
                                      cleanup_codex_model="gpt-5.4")), "gpt-5.4")
        # Antigravity is left on its own default the way Codex is.
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="agy")), "agy")
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="agy",
                                      cleanup_agy_model="gemini-3.7-flash-low")),
            "gemini-3.7-flash-low")
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="google",
                                      cleanup_google_model="gemini-2.5-flash")),
            "gemini-2.5-flash")
        self.assertEqual(
            cleanup.model(self.config(cleanup_provider="zai",
                                      cleanup_zai_model="glm-4.5-flash")),
            "glm-4.5-flash")


class OpenRouter(DikteTest):
    def test_it_is_still_one_request_with_the_settings_as_they_were(self):
        conf = self.config(openrouter_api_key="sk-or-test",
                           cleanup_model="some/model", cleanup_reasoning="low")
        with mock.patch.object(api, "cleanup", return_value="Done.") as call:
            self.assertEqual(cleanup.run("uh, done", conf, "the rules"), "Done.")
        text, key, model, prompt = call.call_args.args
        self.assertEqual((text, key, model, prompt),
                         ("uh, done", "sk-or-test", "some/model", "the rules"))
        self.assertEqual(call.call_args.kwargs["reasoning"], "low")

    def test_no_cli_is_started_for_it(self):
        conf = self.config(openrouter_api_key="sk-or-test")
        patcher, calls = fake_run(stdout="never")
        with patcher, mock.patch.object(api, "cleanup", return_value="Done."):
            cleanup.run("uh, done", conf, "the rules")
        self.assertEqual(calls, [])


class GoogleAIStudio(DikteTest):
    def test_it_is_one_request_on_the_google_key_and_model(self):
        conf = self.config(cleanup_provider="google",
                           google_api_key="AIza-test",
                           cleanup_google_model="gemini-3.5-flash",
                           google_base_url="https://google-proxy.example/v1beta")
        with mock.patch.object(api, "cleanup", return_value="Done.") as call:
            self.assertEqual(cleanup.run("uh, done", conf, "the rules"),
                             "Done.")
        text, key, model, prompt = call.call_args.args
        self.assertEqual((text, key, model, prompt),
                         ("uh, done", "AIza-test", "gemini-3.5-flash",
                          "the rules"))
        self.assertEqual(call.call_args.kwargs["provider"], "google")
        self.assertEqual(call.call_args.kwargs["service"], "Google AI Studio")
        self.assertEqual(call.call_args.kwargs["base_url"],
                         "https://google-proxy.example/v1beta")

    def test_the_key_falls_back_to_the_environment(self):
        """One key, two uses: the speech side already reads it this way."""
        conf = self.config(cleanup_provider="google")
        with mock.patch.dict(os.environ, {"GOOGLE_API_KEY": "AIza-env"}), \
                mock.patch.object(api, "cleanup", return_value="Done.") as call:
            cleanup.run("uh, done", conf, "the rules")
        self.assertEqual(call.call_args.args[1], "AIza-env")

    def test_no_cli_is_started_for_it_either(self):
        conf = self.config(cleanup_provider="google", google_api_key="AIza-test")
        patcher, calls = fake_run(stdout="never")
        with patcher, mock.patch.object(api, "cleanup", return_value="Done."):
            cleanup.run("uh, done", conf, "the rules")
        self.assertEqual(calls, [])


class Zai(DikteTest):
    def test_it_is_one_request_on_the_zai_key_and_model(self):
        conf = self.config(cleanup_provider="zai", zai_api_key="zk-test",
                           cleanup_zai_model="glm-4.6")
        with mock.patch.object(api, "cleanup", return_value="Done.") as call:
            self.assertEqual(cleanup.run("uh, done", conf, "the rules"),
                             "Done.")
        text, key, model, prompt = call.call_args.args
        self.assertEqual((text, key, model, prompt),
                         ("uh, done", "zk-test", "glm-4.6", "the rules"))
        self.assertEqual(call.call_args.kwargs["provider"], "zai")
        self.assertEqual(call.call_args.kwargs["service"], "Z.ai")
        # The endpoint is a setting, so the coding plan's base is passed on
        # rather than buried in the protocol: bigmodel.cn is one edit away.
        self.assertEqual(call.call_args.kwargs["base_url"],
                         conf["zai_base_url"])
        self.assertNotIn("reasoning", call.call_args.kwargs)

    def test_the_key_falls_back_to_the_environment(self):
        conf = self.config(cleanup_provider="zai")
        with mock.patch.dict(os.environ, {"ZAI_API_KEY": "zk-env"}), \
                mock.patch.object(api, "cleanup", return_value="Done.") as call:
            cleanup.run("uh, done", conf, "the rules")
        self.assertEqual(call.call_args.args[1], "zk-env")

    def test_no_cli_is_started_for_it_either(self):
        conf = self.config(cleanup_provider="zai", zai_api_key="zk-test")
        patcher, calls = fake_run(stdout="never")
        with patcher, mock.patch.object(api, "cleanup", return_value="Done."):
            cleanup.run("uh, done", conf, "the rules")
        self.assertEqual(calls, [])


class ClaudeCode(DikteTest):
    def setUp(self):
        super().setUp()
        self.conf = self.config(cleanup_provider="claude")
        self.patch_attr(cleanup.shutil, "which", lambda name: f"/usr/bin/{name}")

    def run_cleanup(self, text="uh, book it", **kwargs):
        patcher, calls = fake_run(**kwargs)
        with patcher:
            answer = cleanup.run(text, self.conf, "the rules")
        return answer, calls[0]

    def test_the_transcript_goes_in_fenced_on_stdin_and_the_rules_in_a_file(self):
        """Neither on the command line: npm installs the CLI as a .cmd shim,
        which cmd.exe runs, and cmd.exe cuts an argument at its first newline
        and runs what follows a `"&`. The fence alone is three lines."""
        answer, cmd = self.run_cleanup(stdout="Book it.\n")
        self.assertEqual(answer, "Book it.")
        self.assertEqual(cmd[:2], ["/usr/bin/claude", "-p"])
        self.assertRegex(cmd.stdin, r"\A<transcript-([0-9a-f]{16})>\nuh, book it"
                                    r"\n</transcript-\1>\Z")
        self.assertEqual(cmd.system_prompt, "the rules")
        self.assertNotIn("--system-prompt", cmd)
        self.assertFalse([arg for arg in cmd if "\n" in arg or "book it" in arg])
        self.assertEqual(cmd[cmd.index("--model") + 1], "haiku")

    def test_the_rules_file_does_not_stay_behind(self):
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertFalse(os.path.exists(cmd[cmd.index("--system-prompt-file") + 1]))

    def test_the_program_is_started_by_the_path_it_was_found_at(self):
        """which() answering is not the same as the name being runnable.
        Windows CreateProcess appends .exe and nothing else, so a CLI that
        npm installed as a .cmd shim is found here and cannot be started by
        name: the check passes and every run fails with a file-not-found."""
        self.patch_attr(cleanup.shutil, "which",
                        lambda name: f"C:\\node\\{name}.CMD")
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertEqual(cmd[0], "C:\\node\\claude.CMD")

    def test_it_is_given_nothing_to_run_and_nothing_to_remember(self):
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertIn("--strict-mcp-config", cmd)
        self.assertIn("--no-session-persistence", cmd)

    def test_the_thinking_setting_is_carried_over_in_its_own_words(self):
        self.conf["cleanup_reasoning"] = "none"
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertEqual(cmd[cmd.index("--effort") + 1], "low")

    def test_no_thinking_setting_means_no_flag(self):
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertNotIn("--effort", cmd)

    def test_a_model_of_your_own(self):
        self.conf["cleanup_claude_model"] = "claude-sonnet-5"
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertEqual(cmd[cmd.index("--model") + 1], "claude-sonnet-5")

    def test_an_answer_of_nothing_is_a_failure_rather_than_an_empty_paste(self):
        with self.assertRaises(cleanup.CleanupError):
            self.run_cleanup(stdout="   \n")

    def test_the_last_line_of_the_complaint_is_what_gets_shown(self):
        with self.assertRaises(cleanup.CleanupError) as caught:
            self.run_cleanup(code=1, stderr="a warning\nout of credit\n")
        self.assertEqual(str(caught.exception), "out of credit")

    def test_a_failure_is_the_same_kind_the_chain_already_catches(self):
        # worker, the file transcriber and the meeting all keep the raw
        # transcript when an ApiError comes out of here.
        self.assertTrue(issubclass(cleanup.CleanupError, api.ApiError))

    def test_a_program_that_is_not_installed_says_so_before_running_anything(self):
        self.patch_attr(cleanup.shutil, "which", lambda name: "")
        with self.assertRaises(cleanup.CleanupError) as caught:
            self.run_cleanup(stdout="Book it.")
        self.assertIn("claude", str(caught.exception))

    def test_a_run_that_never_ends(self):
        def run(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd, 180)

        with mock.patch.object(cleanup, "_run", side_effect=run):
            with self.assertRaises(cleanup.CleanupError) as caught:
                cleanup.run("uh, book it", self.conf, "the rules")
        self.assertIn("180", str(caught.exception))


class Codex(DikteTest):
    def setUp(self):
        super().setUp()
        self.conf = self.config(cleanup_provider="codex")
        self.patch_attr(cleanup.shutil, "which", lambda name: f"/usr/bin/{name}")

    def run_cleanup(self, text="uh, book it", **kwargs):
        patcher, calls = fake_run(**kwargs)
        with patcher:
            answer = cleanup.run(text, self.conf, "the rules")
        return answer, calls[0]

    def test_the_rules_ride_in_front_of_the_transcript_on_stdin(self):
        """The `-` is Codex's word for stdin; on the command line the whole
        body would be cut at its first newline by a .cmd shim."""
        answer, cmd = self.run_cleanup(last_message="Book it.\n")
        self.assertEqual(answer, "Book it.")
        self.assertEqual(cmd[:2], ["/usr/bin/codex", "exec"])
        self.assertEqual(cmd[-1], "-")
        self.assertRegex(
            cmd.stdin,
            r"\Athe rules\n\n---\n\n<transcript-([0-9a-f]{16})>\nuh, book it"
            r"\n</transcript-\1>\Z")
        self.assertFalse([arg for arg in cmd if "\n" in arg or "book it" in arg])

    def test_the_answer_is_read_from_the_file_rather_than_the_noise_on_stdout(self):
        answer, _ = self.run_cleanup(
            stdout="workdir: /home\nmodel: gpt-5.4\ntokens used 400\n",
            last_message="Book it.",
        )
        self.assertEqual(answer, "Book it.")

    def test_that_file_does_not_stay_behind(self):
        _, cmd = self.run_cleanup(last_message="Book it.")
        self.assertFalse(os.path.exists(cmd[cmd.index("-o") + 1]))

    def test_it_may_read_but_not_write_and_has_nobody_to_ask(self):
        _, cmd = self.run_cleanup(last_message="Book it.")
        self.assertEqual(cmd[cmd.index("--sandbox") + 1], "read-only")
        self.assertIn('approval_policy="never"', cmd)
        self.assertIn("--ephemeral", cmd)

    def test_the_model_is_left_alone_until_one_is_typed_in(self):
        _, cmd = self.run_cleanup(last_message="Book it.")
        self.assertNotIn("-m", cmd)
        self.conf["cleanup_codex_model"] = "gpt-5.4"
        _, cmd = self.run_cleanup(last_message="Book it.")
        self.assertEqual(cmd[cmd.index("-m") + 1], "gpt-5.4")

    def test_the_thinking_setting_lands_on_the_nearest_rung_codex_has(self):
        self.conf["cleanup_reasoning"] = "xhigh"
        _, cmd = self.run_cleanup(last_message="Book it.")
        self.assertIn('model_reasoning_effort="high"', cmd)

    def test_an_answer_of_nothing(self):
        with self.assertRaises(cleanup.CleanupError):
            self.run_cleanup(stdout="tokens used 400", last_message="")


class Antigravity(DikteTest):
    """agy runs the same way Codex does, the rules in front of the
    transcript; but it is a program of its own rather than npm's .cmd shim,
    so the body rides on the command line and stdin stays empty."""

    def setUp(self):
        super().setUp()
        self.conf = self.config(cleanup_provider="agy")
        self.patch_attr(cleanup.shutil, "which", lambda name: f"/usr/bin/{name}")

    def run_cleanup(self, text="uh, book it", **kwargs):
        patcher, calls = fake_run(**kwargs)
        with patcher:
            answer = cleanup.run(text, self.conf, "the rules")
        return answer, calls[0]

    def test_the_rules_ride_in_front_of_the_transcript(self):
        answer, cmd = self.run_cleanup(stdout="Book it.\n")
        self.assertEqual(answer, "Book it.")
        self.assertEqual(cmd[:2], ["/usr/bin/agy", "-p"])
        self.assertRegex(
            cmd[2],
            r"\Athe rules\n\n---\n\n<transcript-([0-9a-f]{16})>\nuh, book it"
            r"\n</transcript-\1>\Z")
        self.assertEqual(cmd.stdin, "")

    def test_a_cmd_shim_is_sent_the_transcript_on_stdin(self):
        """npm installs its CLIs as .cmd shims, and cmd.exe reads a shim's
        arguments by rules of its own: a `"` closes the quoting and an `&`
        after it starts a command, as the user. A transcript is dictated
        words, not a command line, so a shim gets it on stdin instead; a
        native agy keeps taking it as an argument."""
        self.patch_attr(cleanup.shutil, "which",
                        lambda name: f"C:\\npm\\{name}.cmd")
        answer, cmd = self.run_cleanup(stdout="Book it.\n")
        self.assertEqual(answer, "Book it.")
        self.assertNotIn("-p", cmd)
        self.assertEqual(cmd[cmd.index("--input-format") + 1], "stream-json")
        self.assertIn("uh, book it", cmd.stdin)

    def test_it_starts_somewhere_of_its_own_and_takes_no_slash_commands(self):
        """Without --new-project agy works in whichever project it was last
        in; a transcript that begins with a slash is still a transcript."""
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertIn("--new-project", cmd)
        self.assertIn("--disable-slash-commands", cmd)
        self.assertEqual(cmd[cmd.index("--output-format") + 1], "text")
        self.assertNotEqual(cmd.cwd, os.path.expanduser("~"))
        self.assertFalse(os.path.exists(cmd.cwd),
                         "the isolated cleanup directory was left behind")

    def test_it_is_not_left_to_give_up_before_the_caller_does(self):
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertEqual(cmd[cmd.index("--print-timeout") + 1], "180s")

    def test_the_model_is_left_alone_until_one_is_typed_in(self):
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertNotIn("--model", cmd)
        self.conf["cleanup_agy_model"] = "gemini-3.7-flash-low"
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertEqual(cmd[cmd.index("--model") + 1], "gemini-3.7-flash-low")

    def test_the_thinking_setting_lands_on_the_nearest_rung_agy_has(self):
        self.conf["cleanup_reasoning"] = "max"
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertEqual(cmd[cmd.index("--effort") + 1], "high")

    def test_no_thinking_setting_means_no_flag(self):
        _, cmd = self.run_cleanup(stdout="Book it.")
        self.assertNotIn("--effort", cmd)

    def test_an_hour_of_meeting_travels_on_stdin_rather_than_the_command_line(self):
        """Windows cuts a command line at 32,767 characters, and the minutes
        hand the whole transcript over in one piece."""
        _, cmd = self.run_cleanup(text="word " * 8000, stdout="Book it.")
        self.assertNotIn("-p", cmd)
        self.assertEqual(cmd[cmd.index("--input-format") + 1], "stream-json")
        self.assertFalse([arg for arg in cmd if len(arg) > 1000])
        sent = json.loads(cmd.stdin.strip())
        self.assertIn("<transcript-", sent["message"]["content"])
        self.assertTrue(sent["message"]["content"].startswith("the rules"))

    def test_an_answer_of_nothing_is_a_failure_rather_than_an_empty_paste(self):
        with self.assertRaises(cleanup.CleanupError):
            self.run_cleanup(stdout="   ")

    def test_a_program_that_is_not_installed_says_so_before_running_anything(self):
        self.patch_attr(cleanup.shutil, "which", lambda name: "")
        with self.assertRaises(cleanup.CleanupError) as caught:
            self.run_cleanup(stdout="Book it.")
        self.assertIn("agy", str(caught.exception))


@windows_only
class ThroughTheShim(DikteTest):
    """The CLIs as npm installs them here, run for real: a .cmd file, which
    cmd.exe reads by rules of its own - the line ends at the first newline,
    a `"` closes a quote and an `&` after it starts a command. The rules and
    the transcript go in by a file and by the pipe, and every line of them
    has to arrive.
    """

    RULES = "rule one\nrule two, he said \"ok\" & echo INJECTED\nrule three"
    SAID = "uh, book it\nand say %USERNAME% out loud"

    def shim(self, name, answer):
        """A .cmd that keeps what it was fed, writes the -o file Codex would
        and prints the answer Claude would."""
        here = self.path("shim")
        here.mkdir()
        fed = here / "stdin.txt"
        path = here / f"{name}.cmd"
        path.write_text(
            "@echo off\r\n"
            f'findstr /r "^" > "{fed}"\r\n'
            ":loop\r\n"
            'if "%~1"=="" goto done\r\n'
            f'if "%~1"=="-o" echo {answer}> "%~2"\r\n'
            "shift\r\n"
            "goto loop\r\n"
            ":done\r\n"
            f"echo {answer}\r\n", encoding="ascii")
        return path, fed

    def what_arrived(self, fed):
        return fed.read_text(encoding="utf-8").replace("\r\n", "\n").rstrip("\n")

    def test_every_line_reaches_claude(self):
        path, fed = self.shim("claude", "Book it.")
        self.patch_attr(cleanup.shutil, "which", lambda name: str(path))
        conf = self.config(cleanup_provider="claude")
        self.assertEqual(cleanup.run(self.SAID, conf, self.RULES), "Book it.")
        arrived = self.what_arrived(fed)
        self.assertIn(self.SAID, arrived)
        self.assertTrue(arrived.startswith("<transcript-"))

    def test_every_line_reaches_codex(self):
        path, fed = self.shim("codex", "Book it.")
        self.patch_attr(cleanup.shutil, "which", lambda name: str(path))
        conf = self.config(cleanup_provider="codex")
        self.assertEqual(cleanup.run(self.SAID, conf, self.RULES), "Book it.")
        arrived = self.what_arrived(fed)
        self.assertTrue(arrived.startswith(self.RULES + "\n\n---\n\n<transcript-"))
        self.assertIn(self.SAID, arrived)


if __name__ == "__main__":
    unittest.main()


class Here(DikteTest):
    """llama.cpp, answering the request OpenRouter answers."""

    def setUp(self):
        super().setUp()
        self.conf = self.config(cleanup_provider="local",
                                local_llm_model="gemma.gguf")
        self.server = FakeServer()
        self.patch_attr(ggml, "llm", self.server)

    def test_the_address_comes_from_the_server_it_starts(self):
        with fake_urlopen(chat_reply("Done.")) as calls:
            self.assertEqual(cleanup.run("uh, done", self.conf, "the rules"),
                             "Done.")
        self.assertEqual(self.server.starts, 1)
        self.assertEqual(calls[0].full_url,
                         "http://127.0.0.1:9999/v1/chat/completions")

    def test_no_key_is_wanted_and_none_is_sent(self):
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertNotIn("Authorization", calls[0].headers)

    def test_thinking_is_turned_off_in_the_words_llama_cpp_uses(self):
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertEqual(sent_json(calls[0])["chat_template_kwargs"],
                         {"enable_thinking": False})

    def test_the_models_own_default_asks_for_nothing(self):
        self.conf["local_llm_reasoning"] = ""
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertNotIn("chat_template_kwargs", sent_json(calls[0]))

    def test_a_reply_longer_than_the_transcript_is_cut_off(self):
        # A small model will repeat the transcript until the context is full,
        # and every one of those tokens is a second of somebody waiting.
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("x" * 4000, self.conf, "the rules")
        self.assertEqual(sent_json(calls[0])["max_tokens"], 4000)

    def test_a_short_dictation_still_gets_room_to_answer(self):
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertEqual(sent_json(calls[0])["max_tokens"], 512)

    def test_a_model_told_to_think_is_given_room_to_think_in(self):
        """llama.cpp counts the thinking towards max_tokens along with the
        answer it precedes, so a ceiling sized for the answer alone left a
        model that thinks nothing to answer with: the reply came back
        empty, all of it thinking."""
        self.conf["local_llm_reasoning"] = "low"
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertEqual(sent_json(calls[0])["max_tokens"], 512 + 512)

    def test_the_rungs_double_and_the_models_own_default_is_the_middle(self):
        self.assertEqual(api.local_ceiling("x" * 100, "minimal"), 512 + 256)
        self.assertEqual(api.local_ceiling("x" * 100, "medium"), 512 + 1024)
        self.assertEqual(api.local_ceiling("x" * 100, "max"), 512 + 8192)
        self.assertEqual(api.local_ceiling("x" * 100, ""), 512 + 1024)
        self.assertEqual(api.local_ceiling("x" * 100, "none"), 512)

    def test_the_ceiling_stays_below_what_the_context_leaves(self):
        """The whole context is the real limit whatever is asked for: a
        ceiling above it is not a ceiling, because the runaway it exists to
        stop would run to the end of the context instead."""
        prompt, text = "p" * 1000, "t" * 3000
        # 2048 of context less (4000 characters / 2) of prompt and text.
        self.assertEqual(api.local_ceiling(text, "none", 2048, prompt), 256)
        self.assertEqual(api.local_ceiling(text, "none", 6000, prompt), 3000)
        self.assertEqual(api.local_ceiling(text, "none", 0, prompt), 3000)

    def test_the_server_s_context_is_what_the_ceiling_is_measured_against(self):
        self.conf["local_llm_reasoning"] = "none"
        self.conf["local_llm_context"] = 1024
        with fake_urlopen(chat_reply("Done.")) as calls:
            cleanup.run("x" * 3000, self.conf, "the rules")
        # 1024 less (3009 characters / 2) is under the floor: the floor.
        self.assertEqual(sent_json(calls[0])["max_tokens"], 256)

    def test_a_reply_that_was_all_thinking_names_the_setting_that_fixes_it(self):
        reply = {"choices": [{"message": {"content": "", "reasoning": "hmm"}}]}
        with fake_urlopen(reply), self.assertRaises(api.ApiError) as caught:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertIn("Thinking", str(caught.exception))

    def test_a_server_that_will_not_start_is_the_error_shown(self):
        self.patch_attr(ggml, "llm", FakeServer(fails="llama.cpp is not installed"))
        with self.assertRaises(api.ApiError) as caught:
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertIn("llama.cpp", str(caught.exception))

    def test_a_server_that_dies_mid_request_says_what_it_printed(self):
        self.patch_attr(ggml, "llm", FakeServer(log="out of memory"))
        with fake_urlopen(url_error("connection reset")):
            with self.assertRaises(api.ApiError) as caught:
                cleanup.run("uh, done", self.conf, "the rules")
        self.assertIn("out of memory", str(caught.exception))

    def test_no_cli_is_started_for_it(self):
        patcher, calls = fake_run(stdout="never")
        with patcher, fake_urlopen(chat_reply("Done.")):
            cleanup.run("uh, done", self.conf, "the rules")
        self.assertEqual(calls, [])


class SpokenPunctuation(unittest.TestCase):
    """The word-for-a-mark swap, which runs on this machine before any model
    sees the transcript. Pure text in, pure text out: no config, no calls."""

    def test_each_turkish_word_leaves_its_mark(self):
        for word, mark in (
            ("nokta", "."), ("virgül", ","), ("soru işareti", "?"),
            ("ünlem", "!"), ("iki nokta", ":"), ("noktalı virgül", ";"),
            ("açık parantez", "("), ("kapat parantezi", ")"),
            ("yeni satır", "\n"), ("yeni paragraf", "\n\n"),
        ):
            with self.subTest(word=word):
                out = cleanup.spoken_punctuation(f"Söyle {word} ve geç",
                                                 language="tr")
                self.assertIn(mark, out)
                self.assertNotIn(word, out)

    def test_each_english_word_leaves_its_mark(self):
        for word, mark in (
            ("period", "."), ("comma", ","), ("question mark", "?"),
            ("exclamation mark", "!"), ("semicolon", ";"),
            ("open parenthesis", "("), ("close parenthesis", ")"),
            ("new line", "\n"), ("new paragraph", "\n\n"),
        ):
            with self.subTest(word=word):
                out = cleanup.spoken_punctuation(f"say {word} and go",
                                                 language="en")
                self.assertIn(mark, out)
                self.assertNotIn(word, out)

    # ---- the words follow the speech language ---------------------------

    def test_a_turkish_dictation_hears_only_the_turkish_words(self):
        self.assertEqual(cleanup.spoken_punctuation("bir nokta iki",
                                                    language="tr"),
                         "bir. iki")
        self.assertEqual(cleanup.spoken_punctuation("a period of adjustment",
                                                    language="tr"),
                         "a period of adjustment")

    def test_an_english_dictation_hears_only_the_english_words(self):
        self.assertEqual(cleanup.spoken_punctuation("one period two",
                                                    language="en"),
                         "one. two")
        self.assertEqual(cleanup.spoken_punctuation("önemli bir nokta bu",
                                                    language="en"),
                         "önemli bir nokta bu")

    def test_a_language_nobody_lists_hears_both_sets(self):
        for code in ("", "auto", "de"):
            with self.subTest(language=code):
                self.assertEqual(cleanup.spoken_punctuation(
                    "bir nokta period iki", language=code), "bir.. iki")

    def test_the_words_that_are_just_words_never_become_marks(self):
        """The words for a dash and the English word for a colon are ordinary
        words in a sentence as well - a tire goes flat, a soup takes a dash
        of salt, cancer of the colon - so no language default swaps them."""
        for language in ("tr", "en", "", "auto"):
            for text in ("the tire was flat", "a dash of salt",
                         "colon cancer"):
                with self.subTest(language=language, text=text):
                    self.assertEqual(
                        cleanup.spoken_punctuation(text, language=language),
                        text)

    def test_period_and_comma_are_the_accepted_trade(self):
        """Kept on purpose, the way every dictation tool keeps them: whoever
        says the word for a mark almost always means the mark, and only the
        words of the other speech language are spared."""
        self.assertEqual(cleanup.spoken_punctuation("a period of adjustment",
                                                    language="en"),
                         "a. of adjustment")
        self.assertEqual(cleanup.spoken_punctuation("önemli bir nokta bu",
                                                    language="tr"),
                         "önemli bir. bu")

    def test_the_words_work_in_any_case(self):
        self.assertEqual(cleanup.spoken_punctuation("bir nokta iki"),
                         "bir. iki")
        self.assertEqual(cleanup.spoken_punctuation("bir Nokta iki"),
                         "bir. iki")
        self.assertEqual(cleanup.spoken_punctuation("BİR NOKTA İKİ"),
                         "BİR. İKİ")

    def test_properly_capitalised_turkish_is_still_the_word(self):
        """The re module's case folding pairs i with İ but not ı with I, so
        "VİRGÜL" and "NOKTALI" have to be tried as forms of their own."""
        self.assertEqual(cleanup.spoken_punctuation("bir VİRGÜL iki"),
                         "bir, iki")
        self.assertEqual(cleanup.spoken_punctuation("bir NOKTALI VİRGÜL iki"),
                         "bir; iki")
        self.assertEqual(cleanup.spoken_punctuation("bir AÇIK PARANTEZ iki"),
                         "bir (iki")

    def test_a_word_inside_a_larger_word_is_left_alone(self):
        """Turkish suffix tolerance is out of scope: "noktalamadı" is a word
        in its own right, not the word for a period wearing a suffix."""
        self.assertEqual(cleanup.spoken_punctuation(
            "noktalamadı periodically virgüllü"),
            "noktalamadı periodically virgüllü")

    def test_a_mark_attaches_to_the_word_before_it(self):
        self.assertEqual(cleanup.spoken_punctuation(
            "book it for Thursday nokta"), "book it for Thursday.")

    def test_one_space_follows_a_mark_that_has_company(self):
        self.assertEqual(cleanup.spoken_punctuation("uh virgül book it"),
                         "uh, book it")

    def test_a_mark_does_not_eat_the_line_break_after_it(self):
        self.assertEqual(cleanup.spoken_punctuation("bitti nokta\ndevam"),
                         "bitti.\ndevam")

    def test_a_new_line_breaks_the_line(self):
        self.assertEqual(cleanup.spoken_punctuation("bir şey yeni satır devamı"),
                         "bir şey\ndevamı")

    def test_a_new_paragraph_leaves_a_blank_line(self):
        self.assertEqual(cleanup.spoken_punctuation(
            "bir şey yeni paragraf devamı"), "bir şey\n\ndevamı")

    def test_an_opening_parenthesis_belongs_to_what_follows_it(self):
        self.assertEqual(cleanup.spoken_punctuation(
            "Paraşüt açık parantez kelime kapat parantezi"),
            "Paraşüt (kelime)")

    def test_a_dash_keeps_a_space_on_each_side(self):
        """The word for it is one an ordinary sentence uses, so no default
        offers it; as an extra rule of your own it keeps its spacing."""
        self.assertEqual(cleanup.spoken_punctuation("kelime tire kelime",
                                                    extra="tire=—"),
                         "kelime — kelime")

    def test_two_word_marks_win_over_their_single_word_parts(self):
        self.assertEqual(cleanup.spoken_punctuation("şey iki nokta oldu"),
                         "şey: oldu")

    def test_text_without_any_of_the_words_is_untouched(self):
        text = "Paraşüt, OpenFrame ve öteki — şeyler\nyeni satırda değil"
        self.assertEqual(cleanup.spoken_punctuation(text), text)

    # ---- the extra list --------------------------------------------------

    def test_an_extra_word_of_your_own_is_applied(self):
        self.assertEqual(
            cleanup.spoken_punctuation("gülümseme bitti", extra="gülümseme=:)"),
            ":) bitti")

    def test_an_extra_line_can_override_a_fixed_word(self):
        self.assertEqual(
            cleanup.spoken_punctuation("tamam nokta", extra="nokta=…"),
            "tamam…")

    def test_malformed_extra_lines_are_ignored(self):
        for broken in ("nokta", "=.", "", "   =   "):
            with self.subTest(line=broken):
                self.assertEqual(
                    cleanup.spoken_punctuation("tamam nokta", extra=broken),
                    "tamam.")

    def test_an_empty_extra_leaves_the_fixed_map_alone(self):
        self.assertEqual(cleanup.spoken_punctuation("bir virgül iki", extra=""),
                         "bir, iki")


class TheCleanerTable(DikteTest):
    """Every cleanup provider is one row of cleanup.CLEANERS.

    Adding Z.ai touched eight files, because what a provider is was a
    branch in each of them: which setting holds its model, whether it has a
    key and which, which program it runs, how it is run, what the box calls
    it. One row holds all of that now, and the fake one here has no code of
    the real ones behind it: what reads the rows is what is being tested.
    """

    def echo(self, key="echo_api_key"):
        row = cleanup.Cleaner(
            label="Echo", key=key, model="cleanup_echo_model", fallback="",
            executable="",
            run=lambda text, conf, system_prompt, timeout, aborter:
            f"echo: {text} / {conf['cleanup_echo_model']}")
        return mock.patch.dict(cleanup.CLEANERS, {"echo": row})

    def test_the_providers_are_the_rows_in_order(self):
        self.assertEqual(cleanup.PROVIDERS, tuple(cleanup.CLEANERS))

    def test_a_cleanup_goes_through_the_row(self):
        conf = self.config(cleanup_provider="echo", cleanup_echo_model="e-1")
        with self.echo():
            self.assertEqual(cleanup.provider(conf), "echo")
            self.assertEqual(cleanup.run("hi", conf, "rules"), "echo: hi / e-1")
            self.assertEqual(cleanup.model(conf), "e-1")
            self.assertEqual(cleanup.executable("echo"), "")

    def test_the_model_falls_back_where_the_row_says(self):
        conf = self.config(cleanup_provider="echo", cleanup_echo_model="  ")
        with self.echo():
            self.assertEqual(cleanup.model(conf), "  ")
            with mock.patch.dict(cleanup.CLEANERS, {
                    "echo": cleanup.CLEANERS["echo"]._replace(fallback="e-default")}):
                self.assertEqual(cleanup.model(conf), "e-default")

    def test_every_key_a_row_names_is_a_setting_config_reads(self):
        keyed = {name for name, row in cleanup.CLEANERS.items() if row.key}
        self.assertEqual(keyed, {"openrouter", "google", "zai"})
        for name in keyed:
            with self.subTest(name=name):
                self.assertIn(cleanup.CLEANERS[name].key, cfg.DEFAULTS)
                self.assertIn(cleanup.CLEANERS[name].model, cfg.DEFAULTS)

    def test_the_rows_that_run_a_program_are_the_three_agents(self):
        self.assertEqual({name for name, row in cleanup.CLEANERS.items()
                          if row.executable}, {"claude", "codex", "agy"})
        self.assertEqual(cleanup.CLEANERS["claude"].fallback, "haiku")
        self.assertEqual(cleanup.CLEANERS["codex"].fallback, "codex")
        self.assertEqual(cleanup.CLEANERS["agy"].fallback, "agy")

    def test_the_labels_are_the_ones_the_settings_window_shows(self):
        import settings_api
        self.assertEqual(settings_api.CLEANUP_PROVIDERS,
                         [(row.label, name)
                          for name, row in cleanup.CLEANERS.items()])


class TheFigureCheck(unittest.TestCase):
    def test_the_check_reads_what_was_heard(self):
        with mock.patch.object(cleanup, "run", return_value="Birim fiyat 3,60 TL."):
            self.assertEqual(
                cleanup.checked("birim fiyat üç, altmış lira", None, "",
                                heard="birim fiyat üç virgül altmış lira"),
                ("Birim fiyat 3,60 TL.", []))

    def test_a_changed_figure_keeps_the_text_handed_over(self):
        with mock.patch.object(cleanup, "run", return_value="3,75 TL"):
            self.assertEqual(cleanup.checked("3,60 TL", None, "", heard="3,60 lira"),
                             ("3,60 TL", ["3,75", "3,60"]))

    def test_a_check_that_breaks_keeps_the_cleanup(self):
        """The check is a safeguard; one that fails must not cost the cleanup."""
        with mock.patch.object(cleanup, "run", return_value="Temiz."), \
                mock.patch.object(cleanup.figures, "changed", side_effect=ValueError), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cleanup.checked("ham", None, ""), ("Temiz.", []))
        self.assertIn("figure check failed", err.getvalue())
