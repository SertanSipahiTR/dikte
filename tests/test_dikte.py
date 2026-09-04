"""The main application's platform edges.

Most of what dikte.py does needs a tray icon and a session to sit in. What is
here is the part decided before any of that exists and answered differently on
each platform, which is exactly the part a port gets wrong quietly.
"""

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import threading
import unittest
from unittest import mock

from PyQt6.QtCore import QElapsedTimer, QEvent, QTimer
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication

import api
import audio
import cleanup
import config as cfg
import dikte
import ggml
import hub
import i18n
from tests.support import DikteTest, linux_only, tone, windows_only


class ShutdownSignals(unittest.TestCase):
    """Which signals get a handler, so that shutdown() runs before the process
    goes and a whisper.cpp server is not left holding its model."""

    def test_the_two_signals_every_platform_has(self):
        installed = dikte._shutdown_signals()
        self.assertIn(signal.SIGINT, installed)
        self.assertIn(signal.SIGTERM, installed)

    def test_every_one_of_them_is_a_signal_this_platform_defines(self):
        for sig in dikte._shutdown_signals():
            self.assertEqual(getattr(signal, sig.name), sig)

    @linux_only
    def test_a_logout_arrives_as_sighup(self):
        self.assertIn(signal.SIGHUP, dikte._shutdown_signals())

    @windows_only
    def test_windows_has_no_sighup_to_hang_a_handler_on(self):
        self.assertEqual(dikte._shutdown_signals(),
                         (signal.SIGINT, signal.SIGTERM))


class UncaughtExceptions(unittest.TestCase):
    """What happens to an exception nobody caught inside a Qt slot.

    PyQt6's default is to print it and call qFatal, which aborts the process:
    atexit never runs, so a started transcription server is left holding its
    model. A hook of our own is the other path PyQt6 offers - the exception
    is handed to it and the event loop carries on - and run_app installs one.
    """

    def test_the_hook_it_installs_says_the_exception_and_returns(self):
        original = sys.excepthook
        self.addCleanup(setattr, sys, "excepthook", original)
        dikte.install_excepthook()
        self.assertIsNot(sys.excepthook, original)
        try:
            raise RuntimeError("boom")
        except RuntimeError:
            kind, value, tb = sys.exc_info()
        with contextlib.redirect_stderr(io.StringIO()) as captured:
            self.assertIsNone(sys.excepthook(kind, value, tb))
        said = captured.getvalue()
        self.assertIn("dikte:", said)
        self.assertIn("RuntimeError", said)
        self.assertIn("boom", said)

    def test_a_slot_that_raises_leaves_the_event_loop_running(self):
        """Measured here rather than trusted: with a custom hook installed,
        PyQt6 calls it and keeps going. With the default hook the same slot
        aborts the process outright, which no in-process test could survive.
        """
        app = QApplication.instance() or QApplication([])
        hooked = []
        events = []
        original = sys.excepthook

        def note(kind, value, tb):
            hooked.append(value)

        sys.excepthook = note
        self.addCleanup(setattr, sys, "excepthook", original)

        def explode():
            events.append("boom")
            raise RuntimeError("slot exploded")

        def quit_soon():
            # Ran only if the loop survived the slot above.
            events.append("quit")
            app.quit()

        QTimer.singleShot(0, explode)
        QTimer.singleShot(300, quit_soon)
        app.exec()

        self.assertEqual(events, ["boom", "quit"])
        self.assertEqual(len(hooked), 1)
        self.assertIsInstance(hooked[0], RuntimeError)


class PasteOverride(unittest.TestCase):
    """Whether the next run pastes, when a request said so.

    `dikte record` always says so - the flag defaults to False rather than to
    nothing - so the override is set on every one. It was taken back out in
    the one place a run ends well, and a recording that was too short, or
    errored, or was cancelled ends somewhere else. What was left behind then
    answered for the next dictation started from the tray or the shortcut,
    which copied the text and pasted nothing, with no way to tell why.
    """

    def instance(self, owner, asking=False):
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.recorder_owner = owner
        app.paste_override = {owner: False}
        app.state = dikte.RECORDING if not asking else dikte.IDLE
        app.ask_state = dikte.RECORDING if asking else dikte.IDLE
        for name in ("ticker", "recorder", "overlay", "ask_overlay"):
            setattr(app, name, mock.Mock())
        return app

    def quietly(self, *names):
        return [mock.patch.object(dikte.Dikte, name) for name in names]

    def run_quietly(self, method, app, *args):
        patches = self.quietly("_on_error", "_on_ask_error", "_set_state",
                               "_set_ask_state", "_settle")
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            getattr(dikte.Dikte, method)(app, *args)

    def test_a_microphone_that_would_not_start_leaves_nothing_behind(self):
        app = self.instance(dikte.DICTATION)
        self.run_quietly("_on_recorder_error", app, "no microphone")
        self.assertEqual(app.paste_override, {})

    def test_a_cancelled_recording_leaves_nothing_behind(self):
        app = self.instance(dikte.DICTATION)
        self.run_quietly("_cancel", app)
        self.assertEqual(app.paste_override, {})

    def test_the_agent_side_is_cleared_too(self):
        app = self.instance(dikte.ASK, asking=True)
        self.run_quietly("_cancel", app)
        self.assertEqual(app.paste_override, {})

    def test_only_the_run_that_ended_is_cleared(self):
        """The two run side by side, so an agent that failed must not take
        the answer a waiting dictation was given with it."""
        app = self.instance(dikte.ASK, asking=True)
        app.paste_override[dikte.DICTATION] = True
        self.run_quietly("_cancel", app)
        self.assertEqual(app.paste_override, {dikte.DICTATION: True})


def threads_that_run_inline():
    """threading with the wait taken out: a thread's target runs where
    start() is called, so a test reads its result on the next line
    rather than sleeping for a thread it cannot join."""
    class Thread:
        def __init__(self, target, daemon=False):
            self.target = target

        def start(self):
            self.target()

    return mock.patch.object(dikte.threading, "Thread", Thread)


class MeetingsNeedTimes(unittest.TestCase):
    """A meeting is written up by who said what and when, so its transcription
    asks for segment times. Google is a chat model told to transcribe: it
    answers with the words and nothing else, and the request is refused.

    That refusal arrived after the recording. Somebody could sit through an
    hour and be told at the end that the provider they were on cannot do this,
    in a message about subtitles. Nothing anywhere said so beforehand, though
    it is known the moment the meeting starts.
    """

    def instance(self, provider, openrouter_key="sk-or-test",
                 cleanup_provider="openrouter", google_key="AIza-test",
                 zai_key="zk-test"):
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.meeting_state = dikte.M_IDLE
        app.conf = mock.Mock()
        app.conf.transcribe_target.return_value = api.Target(
            provider, "Google AI Studio", "a-key", "https://example", "m")
        app.conf.openrouter_key.return_value = openrouter_key
        app.conf.google_key.return_value = google_key
        app.conf.zai_key.return_value = zai_key
        settings = {"cleanup_provider": cleanup_provider}
        app.conf.__getitem__ = lambda _self, key: settings.get(key, "")
        for name in ("meeting_recorder", "overlay", "meeting_elapsed",
                     "meeting_ticker"):
            setattr(app, name, mock.Mock())
        app.meeting_recorder.active = True
        return app

    def start(self, app):
        with mock.patch.object(dikte.Dikte, "_report") as report, \
                mock.patch.object(dikte.Dikte, "_set_meeting_state"), \
                mock.patch.object(dikte.Dikte, "_conceal_meeting_overlay"), \
                threads_that_run_inline(), \
                mock.patch.object(audio, "mic_probe",
                                  return_value=audio.MicProbe(-6.0, -25.0, True)):
            dikte.Dikte.start_meeting(app)
        return report

    def test_a_provider_with_no_times_is_turned_down_before_the_hour(self):
        app = self.instance("google")
        report = self.start(app)
        report.assert_called_once()
        self.assertFalse(app.meeting_recorder.start.called,
                         "it recorded anyway")
        said = report.call_args.args[0]
        self.assertIn("Google AI Studio", said)

    def test_a_provider_that_can_answer_records(self):
        app = self.instance("groq")
        report = self.start(app)
        self.assertFalse(report.called)
        self.assertTrue(app.meeting_recorder.start.called)

    def test_the_minutes_needing_a_key_is_said_before_the_hour_as_well(self):
        """On OpenRouter the write-up is an OpenRouter job, deliberately:
        what cleans a transcript can be a small model on this machine, and
        summarising an hour of talk is not that job. But somebody with no
        key there recorded the meeting, waited through the transcription,
        and only then was told - having had every reason to think a local
        setup needed no keys at all."""
        app = self.instance("groq", openrouter_key="")
        report = self.start(app)
        report.assert_called_once()
        self.assertFalse(app.meeting_recorder.start.called)
        self.assertIn("OpenRouter", report.call_args.args[0])

    def test_a_local_cleanup_starts_the_meeting_with_no_key_anywhere(self):
        """The minutes follow the cleanup provider, and the local one needs
        no key: the old refusal was about a key such a setup has no use for
        anywhere. A model that is missing says so at write-up time, on the
        row, like any other late failure."""
        app = self.instance("groq", openrouter_key="", cleanup_provider="local")
        report = self.start(app)
        self.assertFalse(report.called)
        self.assertTrue(app.meeting_recorder.start.called)

    def test_a_google_cleanup_with_a_key_starts_the_meeting(self):
        """The Google key is the one speech to text already uses, so a setup
        that transcribes there needs nothing new to be written up."""
        app = self.instance("groq", cleanup_provider="google")
        report = self.start(app)
        self.assertFalse(report.called)
        self.assertTrue(app.meeting_recorder.start.called)

    def test_a_google_cleanup_with_no_key_is_turned_down_before_the_hour(self):
        app = self.instance("groq", cleanup_provider="google", google_key="")
        report = self.start(app)
        report.assert_called_once()
        self.assertFalse(app.meeting_recorder.start.called)
        self.assertIn("Google AI Studio", report.call_args.args[0])

    def test_a_zai_cleanup_with_a_key_starts_the_meeting(self):
        """The Z.ai key is the one a coding plan already opens, so a setup
        that cleans up there needs nothing new to be written up."""
        app = self.instance("groq", cleanup_provider="zai")
        report = self.start(app)
        self.assertFalse(report.called)
        self.assertTrue(app.meeting_recorder.start.called)

    def test_a_zai_cleanup_with_no_key_is_turned_down_before_the_hour(self):
        app = self.instance("groq", cleanup_provider="zai", zai_key="")
        report = self.start(app)
        report.assert_called_once()
        self.assertFalse(app.meeting_recorder.start.called)
        self.assertIn("Z.ai", report.call_args.args[0])

    def test_a_cli_cleanup_starts_the_meeting_with_no_key_either(self):
        app = self.instance("groq", openrouter_key="", cleanup_provider="claude")
        with mock.patch("shutil.which", return_value="/usr/bin/claude"):
            report = self.start(app)
        self.assertFalse(report.called)
        self.assertTrue(app.meeting_recorder.start.called)

    def test_a_cli_that_is_not_installed_is_said_before_the_hour(self):
        """Claude Code and Codex are looked for at the start for the same
        reason the key is: a CLI that cannot run cannot write the minutes
        any more than a missing key can, and finding that out at the end
        costs the whole recording."""
        app = self.instance("groq", cleanup_provider="codex")
        with mock.patch("shutil.which", return_value=None):
            report = self.start(app)
        report.assert_called_once()
        self.assertFalse(app.meeting_recorder.start.called)
        self.assertIn("codex", report.call_args.args[0])

    def test_every_cleanup_provider_with_a_key_of_its_own_is_in_the_table(self):
        """The pre-flight key check is one table, so a provider registered
        in cleanup with a key of its own and no entry here would sail
        through the check and refuse an hour later - the very failure the
        check exists to prevent. The providers left out are exactly the
        ones that need no key anywhere."""
        self.assertEqual(
            set(dikte._MINUTES_KEY_PROVIDERS),
            {name for name in cleanup.PROVIDERS
             if hasattr(cfg.Config, f"{name}_key")})


class MeetingsNeedAMicrophone(unittest.TestCase):
    """Whether the microphone is carrying anything, asked before the hour.

    A meeting was once recorded for thirteen minutes with the microphone
    muted at the operating system: the file came back three quarters
    digital zeros, and that was found out with the minutes, when nothing
    could be done about it. Timestamps and keys are already asked about at
    the start; this is the audio leg of the same asking. A probe that
    cannot answer is not a refusal - a meeting that cannot start for a
    real reason says so itself, through the start that fails.
    """

    DEAD = audio.MicProbe(-11.2, -55.0, False)
    ALIVE = audio.MicProbe(-6.0, -25.0, True)

    def instance(self, meeting_mic="Mikrofon (Toplantı)", mic="Mikrofon"):
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.meeting_state = dikte.M_IDLE
        app.conf = mock.Mock()
        app.conf.transcribe_target.return_value = api.Target(
            "groq", "Groq", "a-key", "https://example", "m")
        app.conf.openrouter_key.return_value = "sk-or-test"
        settings = {"meeting_mic_target": meeting_mic, "mic_target": mic}
        app.conf.__getitem__ = lambda _self, key: settings.get(key, "")
        for name in ("meeting_recorder", "overlay", "meeting_elapsed",
                     "meeting_ticker"):
            setattr(app, name, mock.Mock())
        app.meeting_recorder.active = True
        app._waiters = {}
        return app

    def start(self, app, probe):
        with mock.patch.object(dikte.Dikte, "_report") as report, \
                mock.patch.object(dikte.Dikte, "_set_meeting_state"), \
                mock.patch.object(dikte.Dikte, "_conceal_meeting_overlay"), \
                threads_that_run_inline(), \
                mock.patch.object(audio, "mic_probe", **probe) as listened:
            dikte.Dikte.start_meeting(app)
        return report, listened

    def test_a_microphone_coming_through_as_silence_is_refused_before_the_hour(self):
        app = self.instance()
        report, _ = self.start(app, {"return_value": self.DEAD})
        report.assert_called_once()
        said = report.call_args.args[0]
        self.assertIn("silence", said)
        self.assertIn("meeting was not started", said)
        self.assertFalse(app.meeting_recorder.start.called, "it recorded anyway")
        self.assertEqual(app.meeting_state, dikte.M_IDLE)

    def test_a_healthy_microphone_starts_the_meeting_as_it_always_did(self):
        app = self.instance()
        report, _ = self.start(app, {"return_value": self.ALIVE})
        self.assertFalse(report.called)
        app.meeting_recorder.start.assert_called_once()
        started = app.meeting_recorder.start.call_args.args
        self.assertEqual(started[1], "Mikrofon (Toplantı)")

    def test_the_probe_listens_to_the_microphone_the_meeting_would_record(self):
        app = self.instance()
        _, listened = self.start(app, {"return_value": self.ALIVE})
        listened.assert_called_once_with("Mikrofon (Toplantı)")

    def test_without_a_meeting_microphone_it_listens_to_the_dictation_one(self):
        app = self.instance(meeting_mic="")
        _, listened = self.start(app, {"return_value": self.ALIVE})
        listened.assert_called_once_with("Mikrofon")

    def test_a_probe_that_could_not_listen_is_not_a_refusal(self):
        """A device that would not answer the probe is a matter for the
        start that follows, which has failures and words of its own; being
        told nothing is not being told the microphone is dead."""
        app = self.instance()
        report, _ = self.start(app, {"side_effect": OSError("no such device")})
        self.assertFalse(report.called)
        app.meeting_recorder.start.assert_called_once()


class TheProbeRunsOffTheInterfaceThread(unittest.TestCase):
    """The microphone probe is the one part of starting a meeting that
    takes as long as it listens, and the first meeting of the day pays
    the soundcard and numpy imports on top of that. Run where
    start_meeting ran, it held the tray, the overlay and the socket's
    answers still for the whole of it; now it listens on a thread of its
    own and hands its answer back through a queued signal, and the
    meeting starts the moment the microphone has answered - and not one
    moment before.
    """

    ALIVE = audio.MicProbe(-6.0, -25.0, True)

    def instance(self):
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.meeting_state = dikte.M_IDLE
        app.conf = mock.Mock()
        app.conf.transcribe_target.return_value = api.Target(
            "groq", "Groq", "a-key", "https://example", "m")
        app.conf.openrouter_key.return_value = "sk-or-test"
        settings = {"meeting_mic_target": "Mikrofon (Toplantı)",
                    "mic_target": "Mikrofon"}
        app.conf.__getitem__ = lambda _self, key: settings.get(key, "")
        for name in ("meeting_recorder", "overlay", "meeting_elapsed",
                     "meeting_ticker"):
            setattr(app, name, mock.Mock())
        app.meeting_recorder.active = True
        app._waiters = {}
        return app

    def slow_probe(self, answer):
        """A probe that answers only when the test lets it, and counts
        what it was asked, so a start can be watched from both sides of
        the microphone's answer without waiting on time."""
        answered = threading.Event()
        asked = []

        def probe(target="", seconds=0.8):
            asked.append(target)
            answered.wait(timeout=5)
            return answer

        return answered, probe, asked

    @contextlib.contextmanager
    def starting(self, app, probe):
        """start_meeting's patches held open for as long as the test
        needs them, with the probe's thread left real but remembered, so
        the moment before the microphone answers stands still until the
        test lets it move. The report and the state change are handed
        back for the asking."""
        real_thread = threading.Thread
        made = []

        def thread(target, daemon=False):
            started = real_thread(target=target, daemon=daemon)
            made.append(started)
            return started

        with contextlib.ExitStack() as stack:
            # The answer comes back as a queued event, so there has to
            # be an application to carry it before the probe is put on
            # the microphone, not only once it has answered.
            QApplication.instance() or QApplication([])
            report = stack.enter_context(
                mock.patch.object(dikte.Dikte, "_report"))
            set_state = stack.enter_context(
                mock.patch.object(dikte.Dikte, "_set_meeting_state"))
            stack.enter_context(
                mock.patch.object(dikte.Dikte, "_conceal_meeting_overlay"))
            stack.enter_context(
                mock.patch.object(dikte.threading, "Thread", thread))
            stack.enter_context(
                mock.patch.object(audio, "mic_probe", side_effect=probe))
            yield report, set_state, made

    def let_it_answer(self, answered, made):
        """Let the probe answer, wait its thread out, and hand the
        queued answer over to the thread it was aimed at."""
        answered.set()
        for thread in made:
            thread.join(timeout=5)
        (QApplication.instance() or QApplication([])).processEvents()

    def test_the_start_returns_before_the_microphone_has_answered(self):
        app = self.instance()
        answered, probe, _ = self.slow_probe(self.ALIVE)
        with self.starting(app, probe) as (report, set_state, made):
            dikte.Dikte.start_meeting(app)
            self.assertFalse(app.meeting_recorder.start.called,
                             "the meeting began before the microphone answered")
            self.assertEqual(app.meeting_state, dikte.M_IDLE)
            self.let_it_answer(answered, made)
            app.meeting_recorder.start.assert_called_once()
            set_state.assert_called_once_with(dikte.M_RECORDING)
            self.assertFalse(report.called)

    def answer_arriving_late(self, meanwhile, end_state):
        """A start under a probe that answers only after the world has
        moved: whatever moved must be left exactly as it was, with no
        meeting started and nothing said about it."""
        app = self.instance()
        answered, probe, _ = self.slow_probe(self.ALIVE)
        with self.starting(app, probe) as (report, _set_state, made):
            dikte.Dikte.start_meeting(app)
            meanwhile(app)
            self.let_it_answer(answered, made)
            self.assertFalse(app.meeting_recorder.start.called,
                             "a stale answer started a meeting")
            self.assertFalse(report.called,
                             "a stale answer was spoken of as news")
            self.assertEqual(app.meeting_state, end_state)

    def test_a_probe_answered_after_the_meeting_started_another_way_starts_nothing(self):
        """A stale probe must not start a meeting: the meeting may have
        been started by another road while the microphone was being
        asked, and a second start under it is the recorder's way of
        losing the first hour."""
        self.answer_arriving_late(
            lambda app: setattr(app, "meeting_state", dikte.M_RECORDING),
            dikte.M_RECORDING)

    def test_a_probe_answered_after_a_quit_starts_nothing(self):
        """The instance may be on its way out while the microphone is
        being asked, and a meeting begun by an answer nobody waited for
        anymore is one started into a shutdown."""
        self.answer_arriving_late(lambda app: setattr(app, "_quitting", True),
                                  dikte.M_IDLE)

    def test_a_second_start_while_the_probe_listens_puts_no_second_probe_on_it(self):
        app = self.instance()
        answered, probe, asked = self.slow_probe(self.ALIVE)
        with self.starting(app, probe) as (_report, _set_state, made):
            dikte.Dikte.start_meeting(app)
            dikte.Dikte.start_meeting(app)
            self.let_it_answer(answered, made)
        self.assertEqual(len(made), 1,
                         "a second probe was put on the microphone")
        self.assertEqual(len(asked), 1,
                         "the microphone was asked twice")
        app.meeting_recorder.start.assert_called_once()

    def test_a_request_that_waits_is_kept_until_the_microphone_has_answered(self):
        """`dikte meeting start --wait` read the state straight after the
        start and found it idle - the probe was still listening - so it was
        told nothing was started, and the meeting began a second later
        with nobody waiting on it."""
        app = self.instance()
        answered, probe, _ = self.slow_probe(self.ALIVE)
        replies = []
        with self.starting(app, probe) as (_report, _set_state, made):
            dikte.Dikte._meeting_request(app, "meeting-start", {"wait": True},
                                         replies.append)
            self.assertEqual(replies, [], "answered before the microphone had")
            self.let_it_answer(answered, made)
            app.meeting_recorder.start.assert_called_once()
        self.assertEqual(replies, [], "answered before the meeting had ended")
        self.assertEqual(app._waiters, {dikte.MEETING: [replies.append]})

    def test_a_request_that_does_not_wait_is_told_the_start_is_under_way(self):
        app = self.instance()
        answered, probe, _ = self.slow_probe(self.ALIVE)
        replies = []
        with self.starting(app, probe) as (_report, _set_state, made):
            dikte.Dikte._meeting_request(app, "meeting-start", {}, replies.append)
            self.assertEqual(replies, [{"ok": True, "state": "starting"}])
            self.let_it_answer(answered, made)

    def test_a_waiting_request_hears_the_microphone_s_refusal(self):
        app = self.instance()
        answered, probe, _ = self.slow_probe(audio.MicProbe(-11.2, -55.0, False))
        replies = []
        with self.starting(app, probe) as (_report, _set_state, made):
            dikte.Dikte._meeting_request(app, "meeting-start", {"wait": True},
                                         replies.append)
            self.let_it_answer(answered, made)
        self.assertEqual(len(replies), 1)
        self.assertFalse(replies[0]["ok"])
        self.assertIn("silence", replies[0]["error"])
        self.assertEqual(app._waiters, {})

    def test_a_waiting_request_is_let_go_when_the_answer_arrives_too_late(self):
        app = self.instance()
        answered, probe, _ = self.slow_probe(self.ALIVE)
        replies = []
        with self.starting(app, probe) as (_report, _set_state, made):
            dikte.Dikte._meeting_request(app, "meeting-start", {"wait": True},
                                         replies.append)
            app._quitting = True
            self.let_it_answer(answered, made)
        self.assertEqual(len(replies), 1)
        self.assertFalse(replies[0]["ok"])
        self.assertEqual(app._waiters, {})

    def test_a_refusal_from_the_settings_answers_before_any_probe_is_started(self):
        """The questions that cost nothing - the provider's timestamps,
        the keys, the binary - are answered where they always were: at
        once, before any thread is put on the microphone. A refusal is
        not the place to go listening."""
        app = self.instance()
        app.conf.transcribe_target.return_value = api.Target(
            "google", "Google AI Studio", "a-key", "https://example", "m")
        _answered, probe, asked = self.slow_probe(self.ALIVE)
        with self.starting(app, probe) as (report, _set_state, made):
            dikte.Dikte.start_meeting(app)
            report.assert_called_once()
        self.assertEqual(made, [], "a probe was put on the microphone anyway")
        self.assertEqual(asked, [])


class WhenTheRecorderRefuses(DikteTest):
    """A start the recorder did not take, seen from the state machine.

    Every start was taken for a recording: the state went to recording
    with no recorder under it, the next press "stopped" it into busy, and
    nothing ever arrived to end that. Worse, a start pressed while the
    last stop was still finishing was refused in silence, and the owner
    it had already taken sent the previous recording's audio to the
    wrong pipeline - a dictation, run as a command to the agent.
    """

    def instance(self):
        QApplication.instance() or QApplication([])
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.conf = self.config()
        app.state = app.ask_state = dikte.IDLE
        app.meeting_state = dikte.M_IDLE
        app.recorder_owner = None
        app.paste_override = {}
        app._waiters = {}
        app._run_id = 0
        app.bus = None
        app.elapsed = QElapsedTimer()
        app.last_toggle = QElapsedTimer()
        for name in ("ticker", "overlay", "ask_overlay", "tray",
                     "pipeline", "ask_pipeline"):
            setattr(app, name, mock.Mock())
        # The real one, wired as __init__ wires it: a Mock never refuses.
        app.recorder = audio.Recorder()
        app.recorder.failed.connect(app._on_recorder_error)
        app.recorder.stopped.connect(app._on_recorded)
        self.enterContext(mock.patch.object(dikte.Dikte, "_refresh_tray"))
        self.enterContext(mock.patch.object(dikte.Dikte, "_prewarm_for_recording"))
        self.report = self.enterContext(mock.patch.object(dikte.Dikte, "_report"))
        return app

    def test_a_recorder_that_would_not_start_leaves_the_machine_idle(self):
        app = self.instance()
        app.paste_override[dikte.DICTATION] = True
        with mock.patch.object(audio, "recording_command", return_value=[]):
            app.start()
            self.assertEqual(app.state, dikte.IDLE)
            self.assertIsNone(app.recorder_owner)
            self.assertEqual(app.paste_override, {})
            self.report.assert_called_once()
            self.assertIn("recorder", self.report.call_args.args[0])
            # The next press is a start again, not a stop of nothing.
            app.last_toggle.invalidate()
            app._toggle()
            self.assertEqual(app.state, dikte.IDLE)

    def test_a_start_while_the_last_stop_is_still_finishing_does_nothing(self):
        app = self.instance()
        app.state = dikte.BUSY                   # stopped; audio not landed yet
        app.recorder_owner = dikte.DICTATION
        app.recorder._finisher = mock.Mock(is_alive=lambda: True)
        app.start_ask()
        self.assertEqual(app.ask_state, dikte.IDLE)
        self.assertEqual(app.recorder_owner, dikte.DICTATION)
        self.assertFalse(app.ask_overlay.show_recording.called)
        self.assertFalse(self.report.called)
        # And the dictation's audio, when it lands, goes where it was meant.
        app._on_recorded("said.wav", 2.0, [])
        app.pipeline.run.assert_called_once()
        self.assertFalse(app.ask_pipeline.run.called)

    def test_a_start_after_the_stop_finished_but_before_its_audio_landed_does_nothing(self):
        """The finisher emits `stopped` and dies; the signal is queued, and
        until it arrives the owner is still set and the audio still on its
        way. That gap is the recorder's own start refusing nothing."""
        app = self.instance()
        app.state = dikte.BUSY
        app.recorder_owner = dikte.DICTATION
        app.recorder._finisher = None
        with mock.patch.object(audio, "recording_command",
                               return_value=["a-recorder"]), \
                mock.patch.object(audio.subprocess, "Popen") as popen:
            app.start_ask()
        self.assertFalse(popen.called)
        self.assertEqual(app.ask_state, dikte.IDLE)
        self.assertEqual(app.recorder_owner, dikte.DICTATION)


class SpeculativeWarmup(unittest.TestCase):
    """What the starts do about the local models before the first request.

    A local dictation used to pay the model load (5-30s) after the
    recording, on the request that transcribed it - while the user had been
    talking all along and the microphone was the only thing busy. The
    starts now load what the speech will need in the background, so the
    load disappears into the dictation window instead of following it.
    """

    class Server:
        """A ggml server as far as the warmup goes: serve() counted, and
        able to raise the way a missing binary does."""

        def __init__(self, error=None):
            self.served = 0
            self.error = error

        def serve(self):
            self.served += 1
            if self.error:
                raise self.error

    def warm_synchronously(self):
        """threading with the wait taken out: the warmup target runs where
        start() is called, so a test reads its result on the next line
        rather than sleeping for a thread it cannot join."""
        class Thread:
            def __init__(self, target, daemon=False):
                self.target = target

            def start(self):
                self.target()

        return mock.patch.object(dikte.threading, "Thread", Thread)

    def begin(self, method, app, whisper, llm):
        """Run one of the three recording starts with the servers faked."""
        with contextlib.ExitStack() as stack:
            for patch in (mock.patch.object(dikte.ggml, "whisper", whisper),
                          mock.patch.object(dikte.ggml, "llm", llm),
                          mock.patch.object(dikte.Dikte, "_refresh_tray"),
                          mock.patch.object(dikte.Dikte, "_report"),
                          mock.patch.object(dikte.Dikte, "_set_meeting_state"),
                          mock.patch.object(dikte.Dikte,
                                            "_conceal_meeting_overlay"),
                          mock.patch.object(audio, "mic_probe",
                                            return_value=audio.MicProbe(
                                                -6.0, -25.0, True)),
                          self.warm_synchronously()):
                stack.enter_context(patch)
            getattr(dikte.Dikte, method)(app)

    def instance(self, transcribe_provider="local",
                 cleanup_provider="openrouter", cleanup_enabled=True,
                 recorder_active=True):
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.state = dikte.IDLE
        app.ask_state = dikte.IDLE
        app._run_id = 0
        app.recorder_owner = None
        app.paste_override = {}
        for name in ("overlay", "ask_overlay", "recorder", "elapsed",
                     "ticker"):
            setattr(app, name, mock.Mock())
        app.recorder.active = recorder_active
        app.recorder.start.return_value = recorder_active
        settings = {"transcribe_provider": transcribe_provider,
                    "cleanup_provider": cleanup_provider,
                    "cleanup_enabled": cleanup_enabled,
                    "mic_target": "", "max_seconds": 300}
        app.conf = mock.Mock()
        app.conf.__getitem__ = lambda _self, key: settings.get(key, "")
        return app

    def meeting_instance(self, **settings):
        app = self.instance(recorder_active=True, **settings)
        app.meeting_state = dikte.M_IDLE
        app.conf.transcribe_target.return_value = api.Target(
            settings.get("transcribe_provider", "local"),
            "Local whisper", "", "", "m")
        for name in ("meeting_recorder", "overlay", "meeting_elapsed",
                     "meeting_ticker"):
            setattr(app, name, mock.Mock())
        app.meeting_recorder.active = True
        return app

    def test_a_local_dictation_with_local_cleanup_loads_both_models(self):
        app = self.instance(cleanup_provider="local")
        whisper, llm = self.Server(), self.Server()
        self.begin("start", app, whisper, llm)
        self.assertEqual(whisper.served, 1)
        self.assertEqual(llm.served, 1)

    def test_a_cloud_dictation_with_cloud_cleanup_loads_neither(self):
        app = self.instance(transcribe_provider="groq",
                            cleanup_provider="openrouter")
        whisper, llm = self.Server(), self.Server()
        self.begin("start", app, whisper, llm)
        self.assertEqual(whisper.served, 0)
        self.assertEqual(llm.served, 0)

    def test_a_local_dictation_with_cleanup_off_loads_whisper_only(self):
        app = self.instance(cleanup_provider="local",
                            cleanup_enabled=False)
        whisper, llm = self.Server(), self.Server()
        self.begin("start", app, whisper, llm)
        self.assertEqual(whisper.served, 1)
        self.assertEqual(llm.served, 0)

    def test_the_agent_start_loads_the_models_too(self):
        app = self.instance(cleanup_provider="local")
        whisper, llm = self.Server(), self.Server()
        self.begin("start_ask", app, whisper, llm)
        self.assertEqual(whisper.served, 1)
        self.assertEqual(llm.served, 1)

    def test_the_meeting_start_loads_the_models_too(self):
        app = self.meeting_instance(cleanup_provider="local")
        whisper, llm = self.Server(), self.Server()
        self.begin("start_meeting", app, whisper, llm)
        self.assertEqual(whisper.served, 1)
        self.assertEqual(llm.served, 1)

    def test_a_serve_that_fails_does_not_stop_the_recording(self):
        """The warmup is a guess about the future, so its failure is not
        the recording's: the models that load badly say so later, on the
        request that needed them, where the user can act on it."""
        app = self.instance(cleanup_provider="local")
        whisper = self.Server(error=ggml.LocalError("no binary"))
        llm = self.Server()
        self.begin("start", app, whisper, llm)
        self.assertEqual(app.state, dikte.RECORDING)
        self.assertTrue(app.recorder.start.called)
        self.assertEqual(llm.served, 1)

    def test_a_recorder_that_would_not_start_warms_nothing(self):
        app = self.instance(cleanup_provider="local", recorder_active=False)
        whisper, llm = self.Server(), self.Server()
        self.begin("start", app, whisper, llm)
        self.assertEqual(whisper.served, 0)
        self.assertEqual(llm.served, 0)


class HandsFreeStopping(unittest.TestCase):
    """A recording that ends itself when the silence says it is over.

    The second keypress is the one thing every other dictation tool had
    that this one did not: their users press once, talk, and the tool
    stops on its own. Here the recording watches the level the meter
    already pushes, and once the user has spoken and then gone quiet for
    the gap they chose, it takes the same road the keypress would have.
    """

    def instance(self, **settings):
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.state = dikte.IDLE
        app.ask_state = dikte.IDLE
        app._run_id = 0
        app.recorder_owner = None
        for name in ("overlay", "ask_overlay", "recorder", "ticker"):
            setattr(app, name, mock.Mock())
        app.recorder.active = False   # no models warmed, no real capture
        app.elapsed = mock.Mock()
        app.elapsed.elapsed.return_value = 0.0
        base = {"mic_target": "", "max_seconds": 300,
                "meeting_max_seconds": 14400,
                "speech_margin_db": 10.0, "vad_stop_seconds": 0.0,
                "silence_db": -55.0}
        base.update(settings)
        app.conf = mock.Mock()
        app.conf.__getitem__ = lambda _self, key: base.get(key, "")
        return app

    def start(self, app, asking=False):
        with mock.patch.object(dikte.Dikte, "_refresh_tray"):
            dikte.Dikte.start_ask(app) if asking else dikte.Dikte.start(app)

    def heard(self, app, seconds, level):
        """One level sample at seconds into the recording, as _on_level gets it."""
        app.elapsed.elapsed.return_value = seconds * 1000.0
        dikte.Dikte._on_level(app, level)

    def tick(self, app, seconds):
        app.elapsed.elapsed.return_value = seconds * 1000.0
        # The real stop path runs here, and it ends by redrawing the tray,
        # which a Dikte built with __new__ does not have.
        with mock.patch.object(dikte.Dikte, "_refresh_tray"):
            dikte.Dikte._tick(app)

    def dictated(self, app):
        """Two seconds of quiet, one of speech, then the room goes quiet."""
        for step in range(20):
            self.heard(app, step * 0.1, 0.0005)
        for step in range(20, 30):
            self.heard(app, step * 0.1, 0.2)
        return 3.0   # when the last word ended

    def test_the_recording_ends_itself_once_the_user_has_gone_quiet(self):
        app = self.instance(vad_stop_seconds=1.0)
        self.start(app)
        speech_ended = self.dictated(app)
        self.tick(app, speech_ended + 0.5)
        self.assertEqual(app.state, dikte.RECORDING)
        self.assertFalse(app.recorder.stop.called)
        self.tick(app, speech_ended + 1.5)
        self.assertEqual(app.state, dikte.BUSY)
        self.assertTrue(app.recorder.stop.called)

    def test_with_the_setting_at_zero_nothing_stops_early(self):
        app = self.instance()
        self.start(app)
        speech_ended = self.dictated(app)
        self.tick(app, speech_ended + 120.0)
        self.assertEqual(app.state, dikte.RECORDING)
        self.assertFalse(app.recorder.stop.called)

    def test_the_agent_recording_ends_itself_the_same_way(self):
        app = self.instance(vad_stop_seconds=1.0)
        self.start(app, asking=True)
        speech_ended = self.dictated(app)
        self.tick(app, speech_ended + 1.5)
        self.assertEqual(app.ask_state, dikte.BUSY)
        self.assertTrue(app.recorder.stop.called)

    def test_a_meeting_is_not_ended_by_the_silence(self):
        """An hour of meeting is half somebody else talking, so the watch
        that ends a dictation on quiet has no business with one."""
        app = self.instance(vad_stop_seconds=1.0)
        app.meeting_state = dikte.M_RECORDING
        app.meeting_elapsed = mock.Mock()
        app.meeting_elapsed.elapsed.return_value = 120.0 * 1000.0
        app.meeting_recorder = mock.Mock()
        app.tray = mock.Mock()
        dikte.Dikte._on_meeting_levels(app, 0.2, 0.0005)
        dikte.Dikte._meeting_tick(app)
        self.assertEqual(app.meeting_state, dikte.M_RECORDING)
        self.assertFalse(app.meeting_recorder.stop.called)


class StoppingTheMinutes(unittest.TestCase):
    """Writing the minutes up is the one job long enough to be called off.

    The abort plumbing has to reach the request the worker thread is blocked
    inside: an hour of transcript is minutes of a model thinking, and a stop
    that waits for the next step between calls is a stop that does nothing
    until the work it was meant to stop is already done.
    """

    def instance(self, state):
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.app = mock.Mock()
        app.meetings = mock.Mock()
        app.meeting_state = state
        app.meeting_message = ""
        app._waiters = {}
        return app

    def test_the_socket_verb_stops_the_pipeline(self):
        app = self.instance(dikte.M_IDLE)
        replies = []
        dikte.Dikte.handle(app, {"cmd": "meeting-work-cancel"}, replies.append)
        app.meetings.stop.assert_called_once_with()
        self.assertEqual(replies, [{"ok": True}])

    def test_stopping_ends_the_working_state(self):
        """A stopped run emits neither finished nor failed, so the state is
        settled by the stop itself rather than waited on."""
        app = self.instance(dikte.M_WORKING)
        waiter = mock.Mock()
        app._waiters[dikte.MEETING] = [waiter]
        with mock.patch.object(dikte.Dikte, "_refresh_tray"):
            dikte.Dikte.handle(app, {"cmd": "meeting-work-cancel"},
                               lambda *_: None)
        app.meetings.stop.assert_called_once_with()
        self.assertEqual(app.meeting_state, dikte.M_IDLE)
        waiter.assert_called_once_with(
            {"ok": False, "cancelled": True, "error": "cancelled"})


class TheLateAnswerOfAStoppedRun(unittest.TestCase):
    """What arrives after "Stop the minutes" was obeyed.

    The CLI providers cannot be interrupted, so their answer can come back
    minutes after the stop - by which time the waiting was called off, or a
    new meeting is already on. A finished or a failure that is not from the
    run the state machine is waiting on ends nothing and announces nothing,
    or it would clobber the new state and swear a stopped meeting was
    written up.
    """

    def instance(self, state, working_base="20260801-100000"):
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.meeting_state = state
        app.meeting_message = ""
        app._working_base = working_base if state == dikte.M_WORKING else ""
        app.overlay = mock.Mock()
        app.tray = mock.Mock()
        app._waiters = {}
        app._settle = mock.Mock()
        return app

    def finished(self, app, base, title="Kickoff"):
        with mock.patch.object(dikte.Dikte, "_refresh_tray"):
            dikte.Dikte._on_meeting_finished(app, base, title)

    def failed(self, app, base):
        with mock.patch.object(dikte.Dikte, "_refresh_tray"):
            dikte.Dikte._on_meeting_failed(app, base, "the CLI died")

    def test_a_finished_from_another_run_ends_nothing(self):
        """A new meeting was stopped and is being waited on while the
        called-off one's CLI is still thinking; the old answer must not end
        the new run's waiting."""
        app = self.instance(dikte.M_WORKING, working_base="20260802-090000")
        self.finished(app, "20260801-100000")
        self.assertEqual(app.meeting_state, dikte.M_WORKING)
        self.assertFalse(app.overlay.show_done.called)
        self.assertFalse(app.tray.showMessage.called)
        self.assertFalse(app._settle.called)

    def test_a_finished_that_arrives_after_the_waiting_was_called_off(self):
        app = self.instance(dikte.M_IDLE)
        self.finished(app, "20260801-100000")
        self.assertEqual(app.meeting_state, dikte.M_IDLE)
        self.assertFalse(app.overlay.show_done.called)
        self.assertFalse(app.tray.showMessage.called)
        self.assertFalse(app._settle.called)

    def test_a_failure_nobody_is_waiting_on_says_nothing(self):
        app = self.instance(dikte.M_IDLE)
        self.failed(app, "20260801-100000")
        self.assertEqual(app.meeting_state, dikte.M_IDLE)
        self.assertFalse(app.overlay.show_error.called)
        self.assertFalse(app.tray.showMessage.called)
        self.assertFalse(app._settle.called)

    def test_the_answer_of_the_run_being_waited_on_still_lands(self):
        app = self.instance(dikte.M_WORKING, working_base="20260801-100000")
        self.finished(app, "20260801-100000")
        self.assertEqual(app.meeting_state, dikte.M_IDLE)
        app.overlay.show_done.assert_called_once()
        app.tray.showMessage.assert_called_once()
        app._settle.assert_called_once()
        self.assertTrue(app._settle.call_args.args[1]["ok"])


class EchoSuppression(DikteTest):
    """What a verb off the socket means when the listener just saw the key.

    A KDE shortcut fires by sending its verb down that socket, so one arriving
    right behind a press the listener already handled is the desktop catching
    up on the same press, and the proof that the entry has gone live. Retiring
    the listener there stops every press being handled twice.

    Nothing echoes anything where the listener is the only thing catching keys,
    so the same arrival means somebody typed `dikte toggle`, and retiring for
    it would turn the shortcuts off until the next start.

    The retire is a guess from timing, so it lasts the session and no longer:
    nothing is written, and a Dikte that starts fresh off the same file finds
    the listener on. A script firing the verb right behind a real press looks
    exactly like the desktop echoing it, and must not cost the user the
    setting.
    """

    def instance(self, since_the_press, conf=None):
        timer = mock.Mock()
        timer.elapsed.return_value = since_the_press
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.evdev = mock.Mock(running=True)
        app.last_evdev = {"toggle": timer}
        app.conf = conf if conf is not None else mock.MagicMock()
        app.tray = mock.Mock()
        return app

    def external(self, app):
        """Returns (whether the listener was retired, whether it acted)."""
        handled = []
        with mock.patch.object(dikte.Dikte, "_retire_listener") as retire:
            dikte.Dikte._external(app, "toggle", lambda: handled.append(True))
        return retire.called, bool(handled)

    def fire(self, app):
        """Run _external for real, the way the socket would deliver it."""
        handled = []
        with mock.patch.object(dikte.hotkey, "listener_required",
                               return_value=False):
            dikte.Dikte._external(app, "toggle", lambda: handled.append(True))
        return bool(handled)

    def test_a_desktop_register_catching_up_retires_the_listener(self):
        with mock.patch.object(dikte.hotkey, "listener_required",
                               return_value=False):
            retired, acted = self.external(self.instance(since_the_press=10))
        self.assertTrue(retired)
        self.assertFalse(acted)

    def test_nothing_is_retired_where_the_listener_is_all_there_is(self):
        with mock.patch.object(dikte.hotkey, "listener_required",
                               return_value=True):
            retired, acted = self.external(self.instance(since_the_press=10))
        self.assertFalse(retired)
        self.assertTrue(acted)

    def test_an_arrival_long_after_the_press_is_somebody_typing(self):
        with mock.patch.object(dikte.hotkey, "listener_required",
                               return_value=False):
            retired, acted = self.external(
                self.instance(since_the_press=dikte.ECHO_MS + 1))
        self.assertFalse(retired)
        self.assertTrue(acted)

    def test_an_echo_suspicion_turns_the_listener_off_without_writing(self):
        """The session keeps the fix: the setting in memory flips, so nothing
        downstream starts the listener again. The file on disk is untouched,
        which is what makes a wrong guess survivable."""
        self.write_config({"evdev_hotkey": True})
        before = cfg.CONFIG_FILE.read_bytes()
        app = self.instance(10, conf=cfg.Config())
        acted = self.fire(app)
        self.assertFalse(acted)
        app.evdev.stop.assert_called_once()
        self.assertIs(app.conf["evdev_hotkey"], False)
        self.assertEqual(cfg.CONFIG_FILE.read_bytes(), before)

    def test_the_retire_says_so_through_the_tray(self):
        app = self.instance(10, conf=cfg.Config())
        i18n.set_language("en")
        self.fire(app)
        app.tray.showMessage.assert_called_once()
        title, message = app.tray.showMessage.call_args.args[:2]
        self.assertEqual(title, "Dikte")
        self.assertEqual(
            message,
            "The shortcut seems to be echoing, so the built-in listener is "
            "off until Dikte restarts.")

    def test_a_fresh_dikte_off_the_same_file_starts_the_listener(self):
        """Nothing was written, so a restart is all the way back: the new
        instance reads the file, finds the setting on, and starts."""
        self.write_config({"evdev_hotkey": True})
        self.fire(self.instance(10, conf=cfg.Config()))
        fresh = dikte.Dikte.__new__(dikte.Dikte)
        fresh.conf = cfg.Config()
        fresh.evdev = mock.Mock()
        fresh.overlay = mock.Mock()
        fresh.ask_overlay = mock.Mock()
        with mock.patch.object(dikte.Dikte, "_apply_local"), \
             mock.patch.object(dikte.Dikte, "_build_tray"), \
             mock.patch.object(dikte.Dikte, "_refresh_tray"), \
             mock.patch.object(dikte.hotkey, "listener_required",
                               return_value=False):
            dikte.Dikte._apply_settings(fresh)
        fresh.evdev.start.assert_called_once()

    class FakeListener:
        """One whose `running` tells the truth about start and stop, which
        is what the retire's promise and the status line are both read off."""

        def __init__(self):
            self.running = False
            self.starts = 0

        def start(self, shortcuts):
            self.running = True
            self.starts += 1

        def stop(self):
            self.running = False

    def reloadable_instance(self):
        timer = mock.Mock()
        timer.elapsed.return_value = 10
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.evdev = self.FakeListener()
        app.evdev.running = True    # running, or there is nothing to retire
        app.last_evdev = {"toggle": timer}
        app.conf = cfg.Config()
        app.tray = mock.Mock()
        app.overlay = mock.Mock()
        app.ask_overlay = mock.Mock()
        app.state = dikte.IDLE
        app.ask_state = dikte.IDLE
        app.meeting_state = dikte.M_IDLE
        app.meeting_base = ""
        app.meeting_message = ""
        app.meetings = mock.Mock()
        return app

    def test_a_reload_after_a_retire_keeps_the_listener_off(self):
        """A `dikte config set` in the middle of a session reloads the
        file, where the retire wrote nothing and the setting is still on.
        Reading it back started the listener again, which is the one thing
        the tray message promised would not happen until a restart."""
        self.write_config({"evdev_hotkey": True})
        app = self.reloadable_instance()
        with mock.patch.object(dikte.hotkey, "listener_required",
                               return_value=False):
            self.fire(app)
        self.assertFalse(app.evdev.running)
        with mock.patch.object(dikte.Dikte, "_apply_local"), \
             mock.patch.object(dikte.Dikte, "_build_tray"), \
             mock.patch.object(dikte.Dikte, "_refresh_tray"), \
             mock.patch.object(dikte.hotkey, "listener_required",
                               return_value=False), \
             mock.patch.object(dikte.assistant, "display_name",
                               return_value="Claude"), \
             mock.patch.object(dikte.assistant, "provider",
                               return_value="anthropic"):
            app.reload_settings()
            listener = app.status()["listener"]
        self.assertEqual(app.evdev.starts, 0,
                         "the reload started the listener again")
        self.assertFalse(app.evdev.running)
        self.assertIs(listener, False)


class ErrorsOfTheOtherMachines(unittest.TestCase):
    """A failure of the meeting recorder or of the shortcut listener is
    reported where a dictation's is - and used to be handled as one: the
    dictation machine was set to idle and its waiting request told the
    meeting's error, while the dictation's own run went on underneath.
    On Windows every Save re-registers the shortcuts, and a combination
    another program holds reaches the listener's `failed` mid-dictation.
    """

    def instance(self):
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.state = dikte.BUSY
        app.ask_state = dikte.IDLE
        app.meeting_state = dikte.M_RECORDING
        app.bus = None
        self.dictation_told, self.meeting_told = [], []
        app._waiters = {dikte.DICTATION: [self.dictation_told.append],
                        dikte.MEETING: [self.meeting_told.append]}
        for name in ("overlay", "tray", "meeting_ticker"):
            setattr(app, name, mock.Mock())
        app.overlay.state = "meeting"
        return app

    def test_a_meeting_recorder_that_failed_leaves_the_dictation_alone(self):
        app = self.instance()
        with mock.patch.object(dikte.Dikte, "_refresh_tray"), \
                mock.patch.object(dikte.Dikte, "_report") as report:
            app._on_meeting_error("the sound device went away")
        self.assertEqual(app.state, dikte.BUSY)
        self.assertEqual(app.meeting_state, dikte.M_IDLE)
        self.assertEqual(self.dictation_told, [])
        self.assertEqual(len(self.meeting_told), 1)
        self.assertFalse(self.meeting_told[0]["ok"])
        report.assert_called_once()

    def test_a_listener_that_failed_leaves_the_dictation_alone(self):
        app = self.instance()
        with mock.patch.object(dikte.Dikte, "_report") as report:
            app._on_listener_error("another program holds Ctrl+Space")
        self.assertEqual(app.state, dikte.BUSY)
        self.assertEqual(self.dictation_told, [])
        report.assert_called_once_with("another program holds Ctrl+Space",
                                       app.overlay)


class ServingTheSocket(unittest.TestCase):
    """The connections the server accepts, and what becomes of them.

    Each is a child of the server, and Qt frees a child with its parent
    and not before: a status asked for once a second, as a bar does, left
    a dead socket per second in this process for as long as it ran.
    """

    CLIENT = """
import sys
from PyQt6.QtCore import QCoreApplication
from PyQt6.QtNetwork import QLocalSocket
app = QCoreApplication([])
for _ in range(%d):
    s = QLocalSocket()
    s.connectToServer(%r)
    if not s.waitForConnected(3000):
        sys.exit(1)
    s.write(b'{"cmd": "status"}\\n')
    s.flush()
    s.waitForBytesWritten(3000)
    got = b""
    while b"\\n" not in got:
        if not s.waitForReadyRead(3000):
            sys.exit(2)
        got += bytes(s.readAll())
    s.disconnectFromServer()
"""

    def test_a_connection_that_was_answered_is_freed(self):
        app = QApplication.instance() or QApplication([])
        name = f"dikte-test-{os.getpid()}"
        QLocalServer.removeServer(name)
        server = QLocalServer()
        self.assertTrue(server.listen(name), server.errorString())
        self.addCleanup(server.close)
        served = []
        dikte.serve(server,
                    lambda request, reply, subscribe: (served.append(request),
                                                       reply({"ok": True})),
                    dikte.EventBus())
        client = subprocess.Popen([sys.executable, "-c", self.CLIENT % (12, name)])
        self.addCleanup(client.kill)
        left = []

        def poll():
            if client.poll() is None:
                QTimer.singleShot(20, poll)
                return
            # Deferred deletes are delivered by the loop they were posted
            # in; asked for here, inside it, before the count is taken.
            QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
            left.extend(child for child in server.children()
                        if isinstance(child, QLocalSocket))
            app.quit()

        QTimer.singleShot(20, poll)
        app.exec()
        self.assertEqual(client.returncode, 0, "the client could not get through")
        self.assertEqual(len(served), 12)
        self.assertEqual(left, [], f"{len(left)} answered connections kept")


class StatusSaysWhichDikte(unittest.TestCase):
    def test_the_version_is_in_the_status(self):
        """A `dikte status` from a newer CLI at an older instance had only
        a missing field to go on; the instance says which dikte it is."""
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.state = app.ask_state = dikte.IDLE
        app.meeting_state = dikte.M_IDLE
        app.meeting_message = ""
        app.conf = mock.Mock()
        for name in ("meetings", "evdev"):
            setattr(app, name, mock.Mock())
        with mock.patch.object(dikte.assistant, "display_name", return_value="Claude"), \
                mock.patch.object(dikte.assistant, "provider", return_value="claude"):
            self.assertEqual(app.status()["version"], hub.VERSION)


class QuittingWhileTheStopFinishes(DikteTest):
    """What quit does in the gap between a stop and the WAV landing.

    The stop has been asked for, so the state is BUSY and there is nothing
    left to cancel; the finishing is running on its daemon thread, writing
    the WAV the dictation was for. Quitting there used to kill that thread
    along with the loop - the recording had been taken, and nothing
    anywhere had it. A quit now waits the finishing out, bounded, before
    the loop goes, so the file is on disk even though nobody is left to be
    told about it.

    The transcription pipeline is a daemon thread the app has never waited
    on at quit either; the recording in hand is what this fix saves.
    """

    def mid_stop(self):
        """An app in BUSY whose recorder is still finishing a stop."""
        import subprocess

        from tests.test_audio import SlowToLeaveProcess
        proc = SlowToLeaveProcess(tone(1.0))
        recorder = audio.Recorder()
        results = []
        recorder.stopped.connect(lambda *args: results.append(args))
        self.patch_attr(audio, "recording_command",
                        lambda target="": ["a-recorder"])
        with mock.patch.object(subprocess, "Popen", return_value=proc):
            recorder.start()
        recorder._thread.join(timeout=5)
        recorder.stop()
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.evdev = mock.Mock()
        app.state = dikte.BUSY
        app.ask_state = dikte.IDLE
        app.recorder = recorder
        app.meeting_state = dikte.M_IDLE
        app.overlay = mock.Mock()
        app.ask_overlay = mock.Mock()
        app.tray = mock.Mock()
        return app, proc, results

    def test_the_wav_is_on_disk_when_shutdown_returns(self):
        app, proc, results = self.mid_stop()
        self.assertTrue(app.recorder._finisher.is_alive())
        # The recorder is let go only once the quit is already under way -
        # not before it, or there would be nothing left for the quit to
        # have to wait out.
        threading.Timer(0.2, proc.released.set).start()
        with mock.patch.object(dikte.ggml, "stop_all"):
            dikte.Dikte.shutdown(app)
        self.assertFalse(app.recorder._finisher.is_alive())
        (QApplication.instance() or QApplication([])).processEvents()
        self.assertEqual(len(results), 1)
        self.addCleanup(os.unlink, results[0][0])
        self.assertTrue(os.path.exists(results[0][0]))


class ReadingTheSocket(unittest.TestCase):
    """What the running instance does with what arrives on its socket.

    A connection delivers itself in pieces - readyRead fires per arrival,
    not per request - so the lines in it are collected whole before any of
    them is obeyed. Half a JSON object parsed where it stood used to fail
    and go through as a bare verb, and an empty arrival went through as "",
    which handle() reads as "settings": the window opened by itself.
    """

    class Conn:
        """QLocalSocket, as much of it as the reader of it touches."""

        def __init__(self, chunks):
            self.chunks = list(chunks)
            self.disconnected = False

        def readAll(self):
            return self.chunks.pop(0) if self.chunks else b""

        def disconnectFromServer(self):
            self.disconnected = True

    def deliver(self, chunks):
        """Hand a connection over as Qt would: one arrival at a time."""
        conn = self.Conn(chunks)
        requests = []
        read = dikte.make_reader(conn, requests.append)
        while conn.chunks:
            read()
        return conn, requests

    def test_a_request_arriving_in_pieces_is_obeyed_once(self):
        conn, requests = self.deliver(
            [b'{"cmd": "ask", ', b'"text": "hi"}\n'])
        self.assertEqual(requests, [{"cmd": "ask", "text": "hi"}])
        self.assertFalse(conn.disconnected)

    def test_an_empty_line_opens_nothing(self):
        """The settings window bug: a line that said nothing became the
        command "", which is what handle() reads as "settings"."""
        conn, requests = self.deliver([b"\n", b"   \n"])
        self.assertEqual(requests, [])
        self.assertFalse(conn.disconnected)

    def test_a_bare_verb_is_still_obeyed(self):
        conn, requests = self.deliver([b"toggle\n"])
        self.assertEqual(requests, [{"cmd": "toggle"}])

    def test_words_that_are_not_json_go_as_the_command(self):
        conn, requests = self.deliver([b"nonsense\n"])
        self.assertEqual(requests, [{"cmd": "nonsense"}])

    def test_a_peer_that_never_ends_a_line_is_dropped(self):
        conn, requests = self.deliver([b"x" * ((1 << 20) + 1)])
        self.assertTrue(conn.disconnected)
        self.assertEqual(requests, [])


class Subscribing(unittest.TestCase):
    """The running instance telling whoever listens what it is doing.

    A subscribe request is obeyed rather than answered: the connection is
    registered for events and never sees the one-shot reply the other verbs
    get. What it sees instead is one JSON line per event - a state change, a
    pipeline's stage, a meeting's step - written from the GUI thread alone,
    because the events start in worker threads and a socket must not be
    written from one of those.
    """

    class Conn:
        """QLocalSocket, as much of it as a publisher ever touches."""

        def __init__(self, alive=True, broken=False):
            self.alive = alive
            self.broken = broken
            self.written = b""
            self.disconnected = False
            # What the socket still owes this listener, unread.
            self.backlog = 0

        def bytesToWrite(self):
            return self.backlog

        def state(self):
            return (dikte.QLocalSocket.LocalSocketState.ConnectedState
                    if self.alive
                    else dikte.QLocalSocket.LocalSocketState.UnconnectedState)

        def write(self, data):
            if self.broken:
                raise RuntimeError("wrapped C/C++ object has been deleted")
            self.written += bytes(data)
            return len(data)

        def flush(self):
            pass

        def disconnectFromServer(self):
            self.disconnected = True

    def bus(self, *conns):
        bus = dikte.EventBus()
        for conn in conns:
            bus.add(conn)
        return bus

    def instance(self, *conns):
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.app = mock.Mock()
        app.bus = self.bus(*conns)
        app.state = dikte.IDLE
        app.ask_state = dikte.IDLE
        app.meeting_state = dikte.M_IDLE
        return app

    def dispatch(self, app, conn, request):
        """The wiring run_app gives one connection, with the reply it gives."""
        dikte.Dikte.handle(app, request, dikte.replier(conn),
                           lambda: app.bus.add(conn))

    def heard(self, conn):
        return [json.loads(line)
                for line in conn.written.decode("utf-8").splitlines()]

    def test_a_subscriber_is_registered_rather_than_answered(self):
        conn = self.Conn()
        app = self.instance()
        self.dispatch(app, conn, {"cmd": "subscribe"})
        self.assertIn(conn, app.bus._listeners)
        self.assertEqual(conn.written, b"")
        self.assertFalse(conn.disconnected)

    def test_an_older_instance_knew_no_such_command(self):
        """An instance from before subscribing existed answers with the
        unknown-command error, and a handle() called the way the tests call
        it - with nobody to register with - keeps giving that answer."""
        app = self.instance()
        replies = []
        dikte.Dikte.handle(app, {"cmd": "subscribe"}, replies.append)
        self.assertEqual(replies,
                         [{"ok": False, "error": "unknown command: subscribe"}])

    def test_a_verb_that_is_not_subscribing_is_answered_once_and_let_go(self):
        """The pin on the one-shot flow: nothing about the new request
        changes what every other verb has always gotten."""
        conn = self.Conn()
        app = self.instance()
        app.meetings = mock.Mock()
        app._waiters = {}
        self.dispatch(app, conn, {"cmd": "meeting-work-cancel"})
        app.meetings.stop.assert_called_once_with()
        self.assertEqual(conn.written.count(b"\n"), 1)
        self.assertTrue(conn.written.endswith(b"\n"))
        self.assertTrue(conn.disconnected)

    def test_one_event_is_one_json_line_with_an_end(self):
        conn = self.Conn()
        self.bus(conn).publish({"event": "state", "kind": "dictation",
                                "state": "recording"})
        self.assertEqual(
            conn.written,
            json.dumps({"event": "state", "kind": "dictation",
                        "state": "recording"},
                       ensure_ascii=False).encode("utf-8") + b"\n")

    def test_a_connection_that_never_subscribed_hears_nothing(self):
        quiet, listening = self.Conn(), self.Conn()
        self.bus(listening).publish({"event": "stage", "mode": "dictation",
                                     "message": "Transcribing…"})
        self.assertEqual(quiet.written, b"")
        self.assertNotEqual(listening.written, b"")

    def test_a_dead_listener_is_dropped_without_a_word(self):
        dead, live = self.Conn(alive=False), self.Conn()
        bus = self.bus(dead, live)
        bus.publish({"event": "state", "kind": "meeting",
                     "state": "working"})
        self.assertEqual(dead.written, b"")
        self.assertNotIn(dead, bus._listeners)
        # Dropped is dropped: coming back to life writes nothing more.
        dead.alive = True
        bus.publish({"event": "state", "kind": "meeting", "state": "idle"})
        self.assertEqual(dead.written, b"")
        self.assertIn(live, bus._listeners)

    def test_a_listener_that_died_under_the_pen_is_dropped(self):
        """A socket whose C++ side is gone raises rather than answers, and a
        publisher has nobody left to tell about it."""
        broken = self.Conn(broken=True)
        bus = self.bus(broken)
        bus.publish({"event": "stage", "mode": "ask", "message": "Thinking…"})
        self.assertNotIn(broken, bus._listeners)

    def test_a_listener_past_a_megabyte_owed_is_let_go(self):
        """A subscriber that stays connected but never reads is not gone
        the way a disconnected socket is: every line written sits in the
        socket's send buffer - this process's memory - for as long as
        the instance lives. Past a megabyte owed it is let go, the same
        quiet way a dead connection is, and the line it never read is
        not written to it on the way out."""
        stalled, live = self.Conn(), self.Conn()
        stalled.backlog = dikte.LISTENER_BACKLOG_CAP + 1
        bus = self.bus(stalled, live)
        bus.publish({"event": "state", "kind": "meeting", "state": "idle"})
        self.assertEqual(stalled.written, b"")
        self.assertNotIn(stalled, bus._listeners)
        self.assertTrue(stalled.disconnected, "let go, but left connected")
        self.assertIn(live, bus._listeners)
        self.assertNotEqual(live.written, b"")

    def test_a_listener_owed_no_more_than_the_cap_still_hears(self):
        """The cap is a bound on what a slow reader may owe, not a
        patience with it: one caught up to the very last line written is
        treated as any listener that reads."""
        conn = self.Conn()
        conn.backlog = dikte.LISTENER_BACKLOG_CAP
        bus = self.bus(conn)
        bus.publish({"event": "state", "kind": "meeting", "state": "idle"})
        self.assertIn(conn, bus._listeners)
        self.assertTrue(conn.written.endswith(b"\n"))

    def test_an_event_from_a_worker_thread_is_written_on_this_one(self):
        """The stages of a run are said from inside its thread; the line is
        written only once the event loop has carried it over."""
        conn = self.Conn()
        bus = self.bus(conn)
        worker = threading.Thread(
            target=lambda: bus.announce({"event": "stage", "mode": "dictation",
                                         "message": "Transcribing…"}))
        worker.start()
        worker.join(timeout=5)
        self.assertEqual(conn.written, b"",
                         "the line was written before the event loop ran")
        app = QApplication.instance() or QApplication([])
        app.processEvents()
        self.assertEqual(
            conn.written,
            json.dumps({"event": "stage", "mode": "dictation",
                        "message": "Transcribing…"},
                       ensure_ascii=False).encode("utf-8") + b"\n")

    def test_a_state_change_is_told_as_it_happens(self):
        conn = self.Conn()
        app = self.instance(conn)
        with mock.patch.object(dikte.Dikte, "_refresh_tray"):
            app._set_state(dikte.RECORDING)
            app._set_ask_state(dikte.BUSY)
            app._set_meeting_state(dikte.M_WORKING)
        self.assertEqual(self.heard(conn), [
            {"event": "state", "kind": "dictation", "state": "recording"},
            {"event": "state", "kind": "ask", "state": "busy"},
            {"event": "state", "kind": "meeting", "state": "working"},
        ])

    def test_a_stage_carries_which_of_the_two_runs_it_is(self):
        conn = self.Conn()
        app = self.instance(conn)
        app._announce_stage(dikte.ASK, "Transcribing…")
        self.assertEqual(self.heard(conn),
                         [{"event": "stage", "mode": "ask",
                           "message": "Transcribing…"}])

    def test_the_meeting_steps_carry_the_run_they_are_about(self):
        conn = self.Conn()
        app = self.instance(conn)
        app._announce_meeting_progress("20260901-120000",
                                       "Transcribing the meeting…")
        app._announce_meeting_finished("20260901-120000", "Kickoff")
        app._announce_meeting_failed("20260901-120000", "the CLI died")
        self.assertEqual(self.heard(conn), [
            {"event": "meeting", "phase": "progress",
             "base": "20260901-120000",
             "message": "Transcribing the meeting…"},
            {"event": "meeting", "phase": "finished",
             "base": "20260901-120000", "title": "Kickoff"},
            {"event": "meeting", "phase": "failed",
             "base": "20260901-120000", "error": "the CLI died"},
        ])

    def test_a_dikte_built_bare_still_changes_state(self):
        """The tests build theirs straight out of __new__, with none of the
        socket side; a state change must not need a listener to be there."""
        app = dikte.Dikte.__new__(dikte.Dikte)
        with mock.patch.object(dikte.Dikte, "_refresh_tray"):
            app._set_state(dikte.RECORDING)
        self.assertEqual(app.state, dikte.RECORDING)
