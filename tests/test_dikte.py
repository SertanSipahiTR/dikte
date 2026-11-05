"""The main application: what it is wired to, and its platform edges.

The rules of the runs - which state is which, who holds the microphone, who
waits on what - are RunState's and tested in test_runstate with nothing
else in the way. What is tested here is the wiring around them: that a
start the recorder refused shows no indicator, that a meeting starts the
recorder with the right target without requiring speech first, that
the tray and the socket say what the machines are doing. Every Dikte here
is built the way run_app builds one, on a real config and fake machines.
"""

import contextlib
import io
import json

import os
import signal
import subprocess
import sys
import threading
import time
import types
import unittest
from unittest import mock

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QTimer
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon

import audio
import cleanup
import config as cfg
import dikte
import ggml
import hub
import meeting
import meetingcontrol
import outlook
import teams
import teamscard
import worker
from i18n import t
from overlay import Overlay
from runstate import DICTATION, M_WORKING, RunState
from tests.support import DikteTest, linux_only, tone, windows_only

def fake_parts(**real):
    """The machines a Dikte is wired to, each a Mock unless a real one is
    given. A Mock recorder takes every start; a test that wants a refusal
    says so on its start()."""
    parts = {name: real.get(name, mock.Mock()) for name in dikte.Parts._fields}
    # What quit asks of them: a fake pipeline holds no unfinished runs and a
    # fake recorder no recording it wrote unheard.
    for name in ("pipeline", "ask_pipeline"):
        if name not in real:
            parts[name].unfinished.return_value = []
    if "recorder" not in real:
        parts["recorder"].take_landed.return_value = None
    if "meeting_recorder" not in real:
        parts["meeting_recorder"].capture_issues = []
        parts["meeting_recorder"].failure_reason = ""
    if "teams" not in real:
        # A watcher whose mode is what it was last told, as the real one's is.
        watcher = parts["teams"]
        watcher.mode = "off"
        watcher.set_mode.side_effect = lambda mode: setattr(watcher, "mode", mode)
    return dikte.Parts(**parts)


def built(conf, **real):
    """A Dikte built the way run_app builds one, on fakes: the config is a
    real one, and every machine it is wired to is a Mock unless given here.
    The tray is one of them, so nothing lands in the system tray."""
    app = QApplication.instance() or QApplication([])
    return dikte.Dikte(app, conf, fake_parts(**real))


class FirstWindow(DikteTest):
    """What a start that is not a second instance opens first."""

    def test_a_meeting_asked_for_needs_only_meetings_ready(self):
        conf = self.config(transcribe_provider="local",
                           meeting_transcribe_provider="elevenlabs",
                           elevenlabs_api_key="sk_e")
        self.assertFalse(conf.transcribe_ready())
        self.assertTrue(dikte.ready_for(conf, "meeting"))
        self.assertFalse(dikte.ready_for(conf, "toggle"))

    def test_dictation_asked_for_needs_dictation_ready(self):
        conf = self.config(transcribe_provider="groq", groq_api_key="gsk",
                           meeting_transcribe_provider="elevenlabs")
        self.assertTrue(dikte.ready_for(conf, "toggle"))
        self.assertTrue(dikte.ready_for(conf, ""))
        self.assertFalse(dikte.ready_for(conf, "meeting"))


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



class TheRealParts(DikteTest):
    """What run_app wires a Dikte to, built for real once and checked for
    what they are: nothing else in the suite constructs them."""

    def test_the_parts_are_the_machines_the_application_runs_on(self):
        QApplication.instance() or QApplication([])
        conf = self.config(overlay_corner="top-right", overlay_screen="DP-2")
        parts = dikte.build_parts(conf)
        self.assertIsInstance(parts.overlay, Overlay)
        self.assertIsInstance(parts.ask_overlay, Overlay)
        self.assertIs(parts.ask_overlay.below, parts.overlay)
        self.assertTrue(parts.ask_overlay.dismissable)
        self.assertEqual(parts.overlay.corner, "top-right")
        self.assertEqual(parts.overlay.screen_name, "DP-2")
        self.assertEqual(parts.ask_overlay.screen_name, "DP-2")
        self.assertIsInstance(parts.recorder, audio.Recorder)
        self.assertIsInstance(parts.pipeline, worker.Pipeline)
        self.assertIsInstance(parts.ask_pipeline, worker.Pipeline)
        self.assertIsNot(parts.pipeline, parts.ask_pipeline)
        self.assertIsInstance(parts.meeting_recorder, audio.MeetingRecorder)
        self.assertIsInstance(parts.meetings, meeting.MeetingPipeline)
        self.assertTrue(hasattr(parts.evdev, "triggered"))
        self.assertIsInstance(parts.tray, QSystemTrayIcon)
        self.assertIsInstance(parts.teams, teams.TeamsWatcher)
        # Nothing is read of Teams until the settings say how to watch it.
        self.assertEqual(parts.teams.mode, "off")
        self.assertIsInstance(parts.teams_card, teamscard.TeamsCard)
        self.assertEqual(parts.teams_card.corner, "top-right")
        self.assertEqual(parts.teams_card.screen_name, "DP-2")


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


@contextlib.contextmanager
def threads_held():
    """threading with every thread kept back: a target waits in the list
    this yields, in the order it was started, until the test runs it - a
    worker still busy while the GUI thread has moved on."""
    held = []

    class Thread:
        def __init__(self, target, daemon=False):
            self.target = target

        def start(self):
            held.append(self.target)

    with mock.patch.object(dikte.threading, "Thread", Thread):
        yield held



class MeetingsNeedTimes(DikteTest):
    """A meeting is written up by who said what and when, so its transcription
    asks for segment times. Google is a chat model told to transcribe: it
    answers with the words and nothing else, and the request is refused.

    That refusal arrived after the recording. Somebody could sit through an
    hour and be told at the end that the provider they were on cannot do this,
    in a message about subtitles. Nothing anywhere said so beforehand, though
    it is known the moment the meeting starts.
    """

    def setUp(self):
        super().setUp()
        # The keys fall back to the environment, and this machine may have
        # some: a "no key" here has to mean none anywhere.
        self.enterContext(mock.patch.dict(os.environ))
        for name in ("OPENROUTER_API_KEY", "GOOGLE_API_KEY", "ZAI_API_KEY",
                     "GROQ_API_KEY"):
            os.environ.pop(name, None)

    def instance(self, provider, openrouter_key="sk-or-test",
                 cleanup_provider="openrouter", google_key="AIza-test",
                 zai_key="zk-test"):
        conf = self.config(transcribe_provider=provider, groq_api_key="a-key",
                           cleanup_provider=cleanup_provider,
                           openrouter_api_key=openrouter_key,
                           google_api_key=google_key, zai_api_key=zai_key)
        app = built(conf)
        app.meeting.meeting_recorder.active = True
        return app

    def start(self, app):
        with mock.patch.object(dikte.Dikte, "_report") as report, \
                mock.patch.object(dikte.Dikte, "_prewarm_for_recording"), \
                threads_that_run_inline():
            app.start_meeting()
        return report

    def test_a_provider_with_no_times_is_turned_down_before_the_hour(self):
        app = self.instance("google")
        report = self.start(app)
        report.assert_called_once()
        self.assertFalse(app.meeting.meeting_recorder.start.called,
                         "it recorded anyway")
        said = report.call_args.args[0]
        self.assertIn("Google AI Studio", said)

    def test_a_provider_that_can_answer_records(self):
        app = self.instance("groq")
        report = self.start(app)
        self.assertFalse(report.called)
        self.assertTrue(app.meeting.meeting_recorder.start.called)
        self.assertEqual(app.runs.meeting_state, dikte.M_RECORDING)

    def test_a_transcriber_that_is_not_ready_is_turned_down_before_the_hour(self):
        app = self.instance("groq")
        app.conf["groq_api_key"] = ""
        report = self.start(app)
        report.assert_called_once()
        self.assertFalse(app.meeting.meeting_recorder.start.called)
        self.assertIn("Groq", report.call_args.args[0])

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
        self.assertFalse(app.meeting.meeting_recorder.start.called)
        self.assertIn("OpenRouter", report.call_args.args[0])

    def test_a_local_cleanup_starts_the_meeting_with_no_key_anywhere(self):
        """The minutes follow the cleanup provider, and the local one needs
        no key: the old refusal was about a key such a setup has no use for
        anywhere. A model that is missing says so at write-up time, on the
        row, like any other late failure."""
        app = self.instance("groq", openrouter_key="", cleanup_provider="local")
        report = self.start(app)
        self.assertFalse(report.called)
        self.assertTrue(app.meeting.meeting_recorder.start.called)

    def test_a_google_cleanup_with_a_key_starts_the_meeting(self):
        """The Google key is the one speech to text already uses, so a setup
        that transcribes there needs nothing new to be written up."""
        app = self.instance("groq", cleanup_provider="google")
        report = self.start(app)
        self.assertFalse(report.called)
        self.assertTrue(app.meeting.meeting_recorder.start.called)

    def test_a_google_cleanup_with_no_key_is_turned_down_before_the_hour(self):
        app = self.instance("groq", cleanup_provider="google", google_key="")
        report = self.start(app)
        report.assert_called_once()
        self.assertFalse(app.meeting.meeting_recorder.start.called)
        self.assertIn("Google AI Studio", report.call_args.args[0])

    def test_a_zai_cleanup_with_a_key_starts_the_meeting(self):
        """The Z.ai key is the one a coding plan already opens, so a setup
        that cleans up there needs nothing new to be written up."""
        app = self.instance("groq", cleanup_provider="zai")
        report = self.start(app)
        self.assertFalse(report.called)
        self.assertTrue(app.meeting.meeting_recorder.start.called)

    def test_a_zai_cleanup_with_no_key_is_turned_down_before_the_hour(self):
        app = self.instance("groq", cleanup_provider="zai", zai_key="")
        report = self.start(app)
        report.assert_called_once()
        self.assertFalse(app.meeting.meeting_recorder.start.called)
        self.assertIn("Z.ai", report.call_args.args[0])

    def test_a_cli_cleanup_starts_the_meeting_with_no_key_either(self):
        app = self.instance("groq", openrouter_key="", cleanup_provider="claude")
        with mock.patch("shutil.which", return_value="/usr/bin/claude"):
            report = self.start(app)
        self.assertFalse(report.called)
        self.assertTrue(app.meeting.meeting_recorder.start.called)

    def test_a_cli_that_is_not_installed_is_said_before_the_hour(self):
        """Claude Code and Codex are looked for at the start for the same
        reason the key is: a CLI that cannot run cannot write the minutes
        any more than a missing key can, and finding that out at the end
        costs the whole recording."""
        app = self.instance("groq", cleanup_provider="codex")
        with mock.patch("shutil.which", return_value=None):
            report = self.start(app)
        report.assert_called_once()
        self.assertFalse(app.meeting.meeting_recorder.start.called)
        self.assertIn("codex", report.call_args.args[0])

    def test_a_cleaner_with_a_key_of_its_own_is_asked_for_it_before_the_hour(self):
        """The pre-flight key check reads the cleaner's own row, so a
        provider added with a key of its own cannot sail through the check
        and refuse an hour later - the very failure the check exists to
        prevent. There is no second table here to forget."""
        row = cleanup.Cleaner(label="Echo", key="echo_api_key",
                              model="cleanup_echo_model", fallback="",
                              executable="", run=None)
        with mock.patch.dict(cleanup.CLEANERS, {"echo": row}):
            app = self.instance("groq", cleanup_provider="echo")
            app.conf["echo_api_key"] = ""       # a setting of its own, empty
            report = self.start(app)
            report.assert_called_once()
            self.assertFalse(app.meeting.meeting_recorder.start.called)
            self.assertIn("Echo", report.call_args.args[0])
            app.conf["echo_api_key"] = "e-key"
            report = self.start(app)
            self.assertFalse(report.called)
            self.assertTrue(app.meeting.meeting_recorder.start.called)


class MeetingsStartWithoutSpeech(DikteTest):
    """Opening the real devices is the start check; a quiet room is valid."""

    def instance(self, meeting_mic="Mikrofon (Toplantı)", mic="Mikrofon"):
        conf = self.config(transcribe_provider="groq", groq_api_key="a-key",
                           openrouter_api_key="sk-or-test",
                           meeting_mic_target=meeting_mic, mic_target=mic)
        app = built(conf)
        app.meeting.meeting_recorder.active = True
        return app

    def start(self, app):
        with mock.patch.object(dikte.Dikte, "_report") as report, \
                mock.patch.object(dikte.Dikte, "_prewarm_for_recording"), \
                mock.patch.object(audio, "mic_probe",
                                  side_effect=AssertionError("speech was sampled")) as listened:
            app.start_meeting()
        return report, listened

    def test_a_quiet_microphone_does_not_keep_the_meeting_from_starting(self):
        app = self.instance()
        report, listened = self.start(app)
        self.assertFalse(report.called)
        listened.assert_not_called()
        app.meeting.meeting_recorder.start.assert_called_once()
        self.assertEqual(app.runs.meeting_state, dikte.M_RECORDING)

    def test_the_chosen_meeting_microphone_is_opened_by_the_recorder(self):
        app = self.instance()
        report, _ = self.start(app)
        self.assertFalse(report.called)
        app.meeting.meeting_recorder.start.assert_called_once()
        started = app.meeting.meeting_recorder.start.call_args.args
        self.assertEqual(started[1], "Mikrofon (Toplantı)")
        self.assertEqual(app.runs.meeting_state, dikte.M_RECORDING)
        app.overlay.show_meeting.assert_called_once()
        self.assertTrue(app.meeting.meeting_ticker.isActive())

    def test_without_a_meeting_microphone_the_recorder_uses_the_dictation_one(self):
        app = self.instance(meeting_mic="")
        self.start(app)
        self.assertEqual(app.meeting.meeting_recorder.start.call_args.args[1], "Mikrofon")

    def test_a_recorder_that_would_not_start_leaves_the_meeting_idle(self):
        """The meeting recorder says what went wrong through `failed`; the
        start is not taken for a meeting on top of that."""
        app = self.instance()
        app.meeting.meeting_recorder.active = False
        report, _ = self.start(app)
        app.meeting.meeting_recorder.start.assert_called_once()
        self.assertEqual(app.runs.meeting_state, dikte.M_IDLE)
        self.assertFalse(app.overlay.show_meeting.called)


class MeetingStartRequests(DikteTest):
    """A meeting moves directly to recording when its devices open."""

    def instance(self):
        conf = self.config(transcribe_provider="groq", groq_api_key="a-key",
                           openrouter_api_key="sk-or-test",
                           meeting_mic_target="Mikrofon (Toplantı)",
                           mic_target="Mikrofon")
        app = built(conf)
        app.meeting.meeting_recorder.active = True
        return app

    def test_a_second_start_does_not_open_a_second_recorder(self):
        app = self.instance()
        with mock.patch.object(dikte.Dikte, "_prewarm_for_recording"):
            app.start_meeting()
            app.start_meeting()
        app.meeting.meeting_recorder.start.assert_called_once()

    def test_reservation_failure_answers_without_opening_recorder(self):
        for command in ("meeting", "meeting-start"):
            with self.subTest(command=command):
                app = self.instance()
                replies = []
                with mock.patch.object(meeting, "new_base",
                                       side_effect=OSError("disk full")), \
                        mock.patch.object(dikte.Dikte, "_report") as report:
                    app.handle({"cmd": command, "wait": True}, replies.append)
                self.assertEqual(len(replies), 1)
                self.assertFalse(replies[0]["ok"])
                self.assertIn("disk full", replies[0]["error"])
                self.assertEqual(app.runs.meeting_state, dikte.M_IDLE)
                app.meeting.meeting_recorder.start.assert_not_called()
                report.assert_called_once()

    def test_a_request_that_waits_is_kept_until_the_meeting_ends(self):
        app = self.instance()
        replies = []
        with mock.patch.object(dikte.Dikte, "_prewarm_for_recording"):
            app.handle({"cmd": "meeting-start", "wait": True}, replies.append)
        app.meeting.meeting_recorder.start.assert_called_once()
        self.assertEqual(replies, [], "answered before the meeting had ended")
        run = app.runs.current[dikte.MEETING]
        self.assertEqual(app.runs.waiters,
                         {(dikte.MEETING, run): [replies.append]})

    def test_a_waiting_stop_hears_a_recorder_failure_that_arrives_inside_stop(self):
        """The recorder can fail before stop_meeting() returns.  The request
        must already be waiting then, or the failure is settled into nobody
        and the terminal waits on a meeting that is already idle."""
        app = self.instance()
        with mock.patch.object(dikte.Dikte, "_prewarm_for_recording"):
            app.start_meeting()
        app.meeting.meeting_recorder.stop.side_effect = (
            lambda: app.meeting._on_meeting_error("Recording too short"))
        replies = []

        app.handle({"cmd": "meeting-stop", "wait": True}, replies.append)

        self.assertEqual(replies, [{"ok": False,
                                    "error": "Recording too short"}])
        self.assertEqual(app.runs.waiters, {})

    def test_cancelled_writeup_does_not_restart_from_late_audio_signal(self):
        app = self.instance()
        with mock.patch.object(dikte.Dikte, "_prewarm_for_recording"):
            app.start_meeting()
        base = app.runs.meeting_base
        app.stop_meeting()
        app.cancel_meeting_work()
        _, wav_path = cfg.meeting_paths(base)
        with mock.patch.object(cfg, "save_meeting") as saved:
            app.meeting._on_meeting_recorded(str(wav_path), 1.0)
        self.assertEqual(saved.call_args.args[0]["base"], base)
        app.meeting.meetings.run.assert_not_called()

    def test_a_write_up_called_off_before_its_audio_landed_stays_off_after_a_restart(self):
        app = self.instance()
        with mock.patch.object(dikte.Dikte, "_prewarm_for_recording"):
            app.start_meeting()
        base = app.runs.meeting_base
        app.stop_meeting()
        app.cancel_meeting_work()
        _, wav_path = cfg.meeting_paths(base)
        app.meeting._on_meeting_recorded(str(wav_path), 1.0)
        app.overlay.show_done.assert_not_called()
        again = built(self.config(), meetings=mock.Mock(busy=False))
        again.meeting.meetings.run.assert_not_called()

    def test_a_request_that_does_not_wait_is_told_it_is_recording(self):
        app = self.instance()
        replies = []
        with mock.patch.object(dikte.Dikte, "_prewarm_for_recording"):
            app.handle({"cmd": "meeting-start"}, replies.append)
        self.assertEqual(replies, [{"ok": True, "state": "recording"}])

    def test_a_start_during_quit_opens_nothing(self):
        app = self.instance()
        app.runs.quitting = True
        app.start_meeting()
        self.assertFalse(app.meeting.meeting_recorder.start.called)

    def test_a_refusal_from_the_settings_opens_no_recorder(self):
        app = self.instance()
        app.conf["transcribe_provider"] = "google"
        app.conf["google_api_key"] = "a-key"
        with mock.patch.object(dikte.Dikte, "_report") as report:
            app.start_meeting()
            report.assert_called_once()
        self.assertFalse(app.meeting.meeting_recorder.start.called)


class MeetingsInARow(DikteTest):
    """A meeting may start while the last one is written up; the recordings
    that end meanwhile are written up one after the other, oldest first."""

    def instance(self):
        conf = self.config(transcribe_provider="groq", groq_api_key="a-key",
                           openrouter_api_key="sk-or-test",
                           meeting_mic_target="Mikrofon (Toplantı)",
                           mic_target="Mikrofon")
        app = built(conf)
        app.meeting.meeting_recorder.active = True
        app.meeting.meetings.busy = False
        # A pipeline that takes a run is busy until the test says it is done.
        app.meeting.meetings.run.side_effect = (
            lambda entry: setattr(app.meeting.meetings, "busy", True) or True)
        return app

    def record(self, app, failed=""):
        """One meeting, recorded and stopped; its base."""
        with mock.patch.object(dikte.Dikte, "_prewarm_for_recording"):
            app.start_meeting()
        base = app.runs.meeting_base
        if failed:
            app.runs.meeting_capture_changed("failed", failed)
        app.stop_meeting()
        _, wav_path = cfg.meeting_paths(base)
        app.meeting._on_meeting_recorded(str(wav_path), 1.0)
        app.meeting._on_meeting_recorder_settled(str(wav_path))
        return base

    def test_a_meeting_starts_while_the_last_one_is_written_up(self):
        app = self.instance()
        self.record(app)
        self.assertTrue(app.meeting.meetings.busy)
        with mock.patch.object(dikte.Dikte, "_prewarm_for_recording"):
            app.start_meeting()
        self.assertEqual(app.meeting.meeting_recorder.start.call_count, 2)
        self.assertEqual(app.runs.meeting_state, dikte.M_RECORDING)

    def test_the_next_meeting_is_written_up_when_the_last_one_finishes(self):
        app = self.instance()
        first = self.record(app)
        second = self.record(app)
        app.meeting.meetings.run.assert_called_once()
        self.assertEqual(app.meeting.meetings.run.call_args.args[0]["base"], first)
        app.meeting.meetings.busy = False
        app.meeting._on_meeting_finished(first, "T")
        self.assertEqual(app.meeting.meetings.run.call_count, 2)
        self.assertEqual(app.meeting.meetings.run.call_args.args[0]["base"], second)

    def test_a_write_up_started_from_settings_holds_the_queue_back(self):
        app = self.instance()
        app.meeting.meetings.busy = True
        first = self.record(app)
        app.meeting.meetings.run.assert_not_called()
        app.meeting._on_meeting_finished("20260101-000000", "Settings run")
        app.meeting.meetings.run.assert_not_called()
        app.meeting.meetings.busy = False
        app.meeting._on_meeting_finished("20260101-000000", "Settings run")
        app.meeting.meetings.run.assert_called_once()
        self.assertEqual(app.meeting.meetings.run.call_args.args[0]["base"], first)

    def test_the_tray_offers_a_new_meeting_during_a_write_up(self):
        app = self.instance()
        self.record(app)
        self.assertEqual(app.runs.meeting_state, M_WORKING)
        app._refresh_tray()
        self.assertTrue(app.meeting_action.isEnabled())
        self.assertEqual(app.meeting_action.text(), t("Record a meeting"))
        self.assertTrue(app.meeting_work_cancel_action.isEnabled())
        self.assertFalse(app.meeting_cancel_action.isEnabled())

    def test_a_waiting_start_during_a_write_up_waits_on_the_new_meeting(self):
        app = self.instance()
        first = self.record(app)
        replies = []
        with mock.patch.object(dikte.Dikte, "_prewarm_for_recording"):
            app.handle({"cmd": "meeting-start", "wait": True}, replies.append)
        second = app.runs.meeting_base
        self.assertEqual(replies, [])
        app.stop_meeting()
        _, wav_path = cfg.meeting_paths(second)
        app.meeting._on_meeting_recorded(str(wav_path), 1.0)
        app.meeting._on_meeting_recorder_settled(str(wav_path))
        app.meeting.meetings.busy = False
        app.meeting._on_meeting_finished(first, "A")
        self.assertEqual(replies, [])
        app.meeting.meetings.busy = False
        app.meeting._on_meeting_finished(second, "B")
        self.assertEqual(len(replies), 1)
        self.assertTrue(replies[0]["ok"])
        self.assertEqual(replies[0]["base"], second)

    def test_status_names_the_meetings_waiting_to_be_written(self):
        app = self.instance()
        first = self.record(app)
        second = self.record(app)
        self.assertEqual(app.status()["meeting_queue"], [first, second])

    def test_queued_meetings_are_picked_up_after_a_restart(self):
        conf = self.config()
        waiting = meeting.new_entry("20260801-100000", 60.0)
        waiting["queued"] = True
        cfg.save_meeting(waiting)
        cfg.save_meeting(dict(meeting.new_entry("20260801-090000", 60.0),
                              status="done"))
        cfg.save_meeting(dict(meeting.new_entry("20260801-080000", 60.0),
                              queued=True, status="failed"))
        app = built(conf, meetings=mock.Mock(busy=False))
        app.meeting.meetings.run.assert_called_once()
        self.assertEqual(app.meeting.meetings.run.call_args.args[0]["base"],
                         "20260801-100000")
        self.assertEqual(app.status()["meeting_queue"], ["20260801-100000"])

    def test_an_interrupted_meeting_says_so_when_it_is_written_up_later(self):
        app = self.instance()
        first = self.record(app, failed="the sound device went away")
        with mock.patch.object(dikte.Dikte, "_prewarm_for_recording"):
            app.start_meeting()
        app.meeting.meetings.busy = False
        app.meeting._on_meeting_finished(first, "Kickoff")
        self.assertEqual(app.tray.showMessage.call_args.args[0],
                         t("Dikte: interrupted meeting written up"))


    def test_the_next_meeting_follows_a_write_up_that_was_called_off(self):
        app = self.instance()
        with mock.patch.object(dikte.QTimer, "singleShot") as timer:
            first = self.record(app)
            second = self.record(app)
            timer.reset_mock()
            app.meeting._minutes_retry = False       # no retry armed, as after a restart
            app.cancel_meeting_work()        # the first one's thread is still alive
            app.meeting.meetings.run.assert_called_once()
            app.meeting.meetings.busy = False        # ... and now it has exited
            timer.call_args.args[1]()
        self.assertEqual(app.meeting.meetings.run.call_count, 2)
        self.assertEqual(app.meeting.meetings.run.call_args.args[0]["base"], second)

    def test_back_to_back_write_ups_wait_for_the_thread_that_just_finished(self):
        """The pipeline's thread is still alive when its finished signal is
        handled, so the next write-up starts from the retry, not at once."""
        app = self.instance()
        with mock.patch.object(dikte.QTimer, "singleShot") as timer:
            first = self.record(app)
            second = self.record(app)
            timer.reset_mock()
            app.meeting._minutes_retry = False
            app.meeting._on_meeting_finished(first, "T")      # busy is still True
            app.meeting.meetings.run.assert_called_once()
            app.meeting.meetings.busy = False
            timer.call_args.args[1]()
        self.assertEqual(app.meeting.meetings.run.call_count, 2)
        self.assertEqual(app.meeting.meetings.run.call_args.args[0]["base"], second)

    def test_a_write_up_called_off_is_not_picked_up_after_a_restart(self):
        app = self.instance()
        base = self.record(app)
        app.cancel_meeting_work()
        row = next(r for r in cfg.read_meetings() if r["base"] == base)
        self.assertFalse(row["queued"])


class TeamsMeetings(DikteTest):
    """What Dikte does with what the Teams watcher says: the question put
    on the card only when the meeting could be written up, the recording
    taken from Teams' own devices, named from the calendar, muted with
    Teams, and stopped by Teams only when Teams started it.

    The watcher and the card are fakes. The devices and the calendar are
    read through patched readers, on threads that run where they are
    started, unless a test holds them back."""

    TEAMS = ("{mic}", "{spk}")
    DEFAULTS = ("{m0}", "{s0}")

    def setUp(self):
        super().setUp()
        self.used = self.patch_attr(teams, "teams_endpoints",
                                    mock.Mock(return_value=self.TEAMS))
        self.default = self.patch_attr(teams, "default_endpoints",
                                       mock.Mock(return_value=self.DEFAULTS))
        self.calendar = self.patch_attr(outlook, "current_meeting",
                                        mock.Mock(return_value=None))
        self.patch_attr(dikte.Dikte, "_prewarm_for_recording", mock.Mock())

    def instance(self, **settings):
        conf = self.config(**{"transcribe_provider": "groq", "groq_api_key": "a-key",
                              "openrouter_api_key": "sk-or-test",
                              "meeting_mic_target": "Headset", "mic_target": "Mikrofon",
                              "meeting_system_target": "Speakers (Realtek)",
                              **settings})
        app = built(conf)
        app.meeting.meeting_recorder.active = True
        app.meeting.meetings.busy = False
        # The name a recording still under way at the end holds is let go,
        # as its recorder's settling would, before the test's folder goes.
        self.addCleanup(lambda: meeting.release_base(app.runs.meeting_base))
        return app

    def emit(self, part, signal, *args):
        """A fake part's signal, delivered to whatever Dikte connected to it."""
        for call in getattr(part, signal).connect.call_args_list:
            call.args[0](*args)

    def teams_start(self, app, title="Weekly", asked=True, kind="meeting"):
        """Teams asking for a recording, its devices and calendar read at once."""
        with threads_that_run_inline():
            self.emit(app.meeting.teams, "start_requested", kind, title, asked)

    def land(self, app):
        """Stop the meeting by hand and let its audio land: its row."""
        base = app.runs.meeting_base
        app.stop_meeting()
        _, wav_path = cfg.meeting_paths(base)
        app.meeting._on_meeting_recorded(str(wav_path), 1.0)
        app.meeting._on_meeting_recorder_settled(str(wav_path))
        return next(row for row in cfg.read_meetings() if row["base"] == base)

    def started_from(self, app):
        """The devices the last recording was started on."""
        return app.meeting.meeting_recorder.start.call_args.args[1:3]

    def test_a_question_is_not_shown_when_the_meeting_could_not_be_written_up(self):
        # In "auto", which the user turned on, every question says why.
        app = self.instance(teams_meetings="auto", openrouter_api_key="")
        with mock.patch.object(dikte.Dikte, "_report") as report:
            self.emit(app.meeting.teams, "asked", "call", "Ayşe")
            self.emit(app.meeting.teams, "asked", "unknown", "")
        self.assertEqual(report.call_count, 2)
        self.assertIn("OpenRouter", report.call_args.args[0])
        app.meeting.teams_card.ask.assert_not_called()
        self.assertEqual(app.meeting.teams.answer.call_args_list, [mock.call(False)] * 2)
        # One that can be written up is asked about.
        app = self.instance()
        self.emit(app.meeting.teams, "asked", "call", "Ayşe")
        app.meeting.teams_card.ask.assert_called_once_with("call", "Ayşe")
        app.meeting.teams.answer.assert_not_called()

    def test_a_custom_server_it_would_refuse_is_said_before_the_meeting(self):
        """A LAN address over plain http is turned down on the first
        request; said now, rather than after the hour has been sat through,
        and in words about the address rather than about a key."""
        app = self.instance(transcribe_provider="custom",
                            custom_base_url="http://192.168.1.20:8000/v1")
        message = app.meeting._meeting_readiness()
        self.assertIn("address", message)
        self.assertNotIn("API key", message)

    def test_the_provider_meetings_go_to_is_the_one_asked_before_one(self):
        app = self.instance(meeting_transcribe_provider="custom",
                            custom_base_url="http://192.168.1.20:8000/v1")
        self.assertTrue(app.conf.transcribe_ready())
        self.assertIn("address", app.meeting._meeting_readiness())

    def test_a_meeting_may_start_on_its_own_provider_while_dictation_cannot(self):
        app = self.instance(groq_api_key="", meeting_transcribe_provider="custom",
                            custom_base_url="https://stt.example/v1")
        self.assertFalse(app.conf.transcribe_ready())
        self.assertIsNone(app.meeting._meeting_readiness())

    def test_in_ask_a_meeting_that_could_not_be_written_up_is_said_once_a_session(self):
        """"Ask" is the default, so it reaches users who never set a
        meeting up: the first question of the session says why in the tray,
        and the rest are turned down without a word, the corner left alone
        (the user's decision on the final review)."""
        app = self.instance(openrouter_api_key="")
        app.tray.showMessage.reset_mock()
        with mock.patch.object(dikte.Dikte, "_report") as report:
            self.emit(app.meeting.teams, "asked", "meeting", "Weekly")
            app.tray.showMessage.assert_called_once()
            _, message, icon, _ = app.tray.showMessage.call_args.args
            self.assertEqual(message, app.meeting._meeting_readiness())
            self.assertIn("OpenRouter", message)
            self.assertEqual(icon, QSystemTrayIcon.MessageIcon.Warning)
            app.meeting.teams.answer.assert_called_once_with(False)
            app.tray.showMessage.reset_mock()
            app.meeting.teams.answer.reset_mock()
            self.emit(app.meeting.teams, "asked", "call", "Ayşe")
            app.tray.showMessage.assert_not_called()
            app.meeting.teams.answer.assert_called_once_with(False)
        report.assert_not_called()
        app.meeting.teams_card.ask.assert_not_called()

    def test_record_on_the_card_answers_the_watcher(self):
        app = self.instance()
        self.emit(app.meeting.teams_card, "record_clicked")
        app.meeting.teams.answer.assert_called_once_with(True)
        app.meeting.teams.answer.reset_mock()
        self.emit(app.meeting.teams_card, "skip_clicked")
        app.meeting.teams.answer.assert_called_once_with(False)

    def test_a_teams_start_records_from_teams_devices_when_they_differ(self):
        app = self.instance()
        self.teams_start(app)
        self.assertEqual(self.started_from(app), ("{mic}", "{spk}"))
        self.assertEqual(app.runs.meeting_state, dikte.M_RECORDING)

    def test_a_teams_start_on_the_default_devices_keeps_following_them(self):
        """Given no device, the recorder follows Windows' default, and with
        it Teams, should the default change mid-meeting; the Headset in the
        settings is not what Teams is talking into."""
        self.used.return_value = self.DEFAULTS
        app = self.instance()
        self.teams_start(app)
        self.assertEqual(self.started_from(app), ("", ""))

    def test_unknown_teams_devices_fall_back_to_the_settings(self):
        self.used.return_value = ("", "")
        app = self.instance()
        self.teams_start(app)
        self.assertEqual(self.started_from(app), ("Headset", "Speakers (Realtek)"))
        # Each direction on its own.
        self.used.return_value = ("{mic}", "")
        app = self.instance()
        self.teams_start(app)
        self.assertEqual(self.started_from(app), ("{mic}", "Speakers (Realtek)"))

    def test_the_outlook_subject_and_names_land_in_the_row(self):
        """Whichever of the devices and the calendar is read first."""
        self.calendar.return_value = {"subject": "  Bütçe \n toplantısı ",
                                      "participants": "Ada Yılmaz\nBob Kaya"}
        for reversed_ in (False, True):
            with self.subTest(calendar_first=reversed_):
                app = self.instance()
                with threads_held() as held:
                    self.emit(app.meeting.teams, "start_requested", "meeting",
                              "Bütçe toplantısı | Microsoft Teams", True)
                for target in (held[::-1] if reversed_ else held):
                    target()
                row = self.land(app)
                self.assertEqual(row["subject"], "Bütçe toplantısı")
                self.assertEqual(row["participants"], "Ada Yılmaz\nBob Kaya")
                self.assertEqual(self.calendar.call_args.args[0],
                                 "Bütçe toplantısı | Microsoft Teams")

    def test_the_calendar_is_left_alone_when_it_is_not_wanted(self):
        self.calendar.return_value = {"subject": "Budget", "participants": "Ada"}
        app = self.instance(teams_outlook=False)
        self.teams_start(app)
        self.calendar.assert_not_called()
        self.assertNotIn("subject", self.land(app))

    def test_a_hanging_outlook_does_not_hold_the_meeting_up(self):
        app = self.instance()
        asked, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def hanging(title, now):
            asked.set()
            release.wait(10)
            return {"subject": "Too late", "participants": "Ada"}

        self.calendar.side_effect = hanging
        began = time.monotonic()
        self.emit(app.meeting.teams, "start_requested", "meeting", "Weekly", True)
        while (not app.meeting.meeting_recorder.start.called
               and time.monotonic() - began < 3.5):
            QApplication.processEvents()
            time.sleep(0.01)
        self.assertTrue(app.meeting.meeting_recorder.start.called,
                        "the recording waited on Outlook")
        self.assertTrue(asked.wait(1), "Outlook was never asked")
        self.assertNotIn("subject", self.land(app))

    def test_an_outlook_answer_that_comes_too_late_is_dropped(self):
        self.calendar.return_value = {"subject": "Budget", "participants": "Ada"}
        clock = mock.Mock(side_effect=[0.0, outlook.OUTLOOK_TIMEOUT + 1])
        self.patch_attr(meetingcontrol, "time", types.SimpleNamespace(monotonic=clock))
        app = self.instance()
        self.teams_start(app)
        self.calendar.assert_called_once()
        row = self.land(app)
        self.assertNotIn("subject", row)
        self.assertNotIn("participants", row)

    def test_the_calendar_answer_joins_only_the_meeting_it_was_asked_for(self):
        self.calendar.return_value = {"subject": "Budget", "participants": "Ada"}
        app = self.instance()
        with threads_held() as held:
            self.emit(app.meeting.teams, "start_requested", "meeting", "Budget", True)
        devices, calendar = held
        devices()
        first = self.land(app)          # over before the calendar answered
        app.start_meeting()             # the next one, by hand
        calendar()
        second = self.land(app)
        self.assertNotIn("subject", first)
        self.assertNotIn("subject", second)
        self.assertNotIn("participants", second)

    def test_auto_start_shows_the_recording_card(self):
        app = self.instance(teams_meetings="auto")
        self.teams_start(app, title="Weekly | Microsoft Teams", asked=False)
        # The card says the meeting's name; the calendar is asked with the
        # title as Teams wrote it.
        app.meeting.teams_card.recording.assert_called_once_with("Weekly")
        self.assertEqual(self.calendar.call_args.args[0], "Weekly | Microsoft Teams")
        # Said "Record" to, the card has already closed itself.
        app = self.instance()
        self.teams_start(app, title="Weekly", asked=True)
        app.meeting.teams_card.recording.assert_not_called()

    def test_the_first_mute_is_applied_right_after_the_start(self):
        """A meeting joined muted records muted from the first block: the
        mute is told while the devices are still being read, and the start
        resets the recorder to unmuted."""
        app = self.instance()
        with threads_held() as held:
            self.emit(app.meeting.teams, "start_requested", "meeting", "Weekly", True)
            self.emit(app.meeting.teams, "mute_changed", True)
        app.meeting.meeting_recorder.start.assert_not_called()
        app.meeting.meeting_recorder.set_mic_muted.assert_not_called()
        for target in held:
            target()
        calls = [name for name, *_ in app.meeting.meeting_recorder.method_calls]
        self.assertEqual(calls[calls.index("start") + 1], "set_mic_muted")
        app.meeting.meeting_recorder.set_mic_muted.assert_called_once_with(True)
        # And a change after that goes straight through.
        self.emit(app.meeting.teams, "mute_changed", False)
        app.meeting.meeting_recorder.set_mic_muted.assert_called_with(False)

    def test_only_a_teams_recording_is_stopped_by_teams(self):
        app = self.instance()
        app.start_meeting()
        self.emit(app.meeting.teams, "stop_requested")
        app.meeting.meeting_recorder.stop.assert_not_called()
        self.assertTrue(app.runs.meeting_recording)
        self.emit(app.meeting.teams, "mute_changed", True)
        app.meeting.meeting_recorder.set_mic_muted.assert_not_called()

    def test_a_stop_teams_asked_for_is_not_told_back(self):
        app = self.instance()
        self.teams_start(app)
        self.emit(app.meeting.teams, "stop_requested")
        app.meeting.meeting_recorder.stop.assert_called_once()
        self.assertFalse(app.runs.meeting_recording)
        app.meeting.teams.recording_ended.assert_not_called()

    def test_a_hand_stopped_teams_recording_is_not_asked_again(self):
        ends = {
            "stopped by hand": lambda app: app.stop_meeting(),
            "thrown away by hand": lambda app: app.cancel_meeting(),
            "thrown away on the card":
                lambda app: self.emit(app.meeting.teams_card, "cancel_clicked"),
            "cut short by the recorder":
                lambda app: app.meeting._on_meeting_error("the device went away"),
        }
        for name, end in ends.items():
            with self.subTest(end=name):
                app = self.instance(teams_meetings="auto")
                self.teams_start(app, asked=False)
                end(app)
                self.assertFalse(app.runs.meeting_recording)
                app.meeting.teams.recording_ended.assert_called_once_with()
        # A meeting recorded by hand was never Teams' to begin with.
        app = self.instance()
        app.start_meeting()
        app.stop_meeting()
        app.meeting.teams.recording_ended.assert_not_called()

    def test_the_card_of_an_ended_teams_recording_cannot_cancel_the_next(self):
        """The card offers to throw the recording away only while there is
        nothing of value in it: once the recording it announced is over it
        goes, and a click already on its way throws nothing away."""
        ends = {
            "stopped by hand": lambda app: app.stop_meeting(),
            "stopped by Teams": lambda app: self.emit(app.meeting.teams, "stop_requested"),
        }
        for name, end in ends.items():
            with self.subTest(end=name):
                app = self.instance(teams_meetings="auto")
                self.teams_start(app, asked=False)
                end(app)
                app.meeting.teams_card.put_away.assert_called_once_with()
                _, wav_path = cfg.meeting_paths(app.runs.meeting_base)
                app.meeting._on_meeting_recorded(str(wav_path), 1.0)
                app.meeting._on_meeting_recorder_settled(str(wav_path))
                app.start_meeting()          # the next one, by hand
                self.emit(app.meeting.teams_card, "cancel_clicked")
                app.meeting.meeting_recorder.cancel.assert_not_called()
                self.assertTrue(app.runs.meeting_recording)

    def test_an_unknown_mute_is_noted_in_the_row(self):
        app = self.instance()
        self.teams_start(app)
        self.emit(app.meeting.teams, "mute_changed", True)
        self.emit(app.meeting.teams, "mute_changed", None)
        app.meeting.meeting_recorder.set_mic_muted.assert_called_with(False)
        self.assertTrue(self.land(app)["mute_unknown"])
        # A mute that was known all along leaves no note.
        app = self.instance()
        self.teams_start(app)
        self.emit(app.meeting.teams, "mute_changed", True)
        self.assertNotIn("mute_unknown", self.land(app))

    def test_switching_teams_off_mid_meeting_leaves_the_recording_alone(self):
        app = self.instance(teams_meetings="auto")
        self.teams_start(app, asked=False)
        app.conf["teams_meetings"] = "off"
        app._apply_settings()
        app.meeting.teams.set_mode.assert_called_with("off")
        self.assertTrue(app.runs.meeting_recording)
        app.meeting.meeting_recorder.stop.assert_not_called()
        app.meeting.meeting_recorder.cancel.assert_not_called()

    def test_a_recording_teams_was_switched_off_for_records_the_microphone(self):
        """Its mute is no longer followed: a mute kept on would silence the
        rest of the meeting, so the microphone is recorded and the minutes
        say the mute was not known. The recording is the user's to end."""
        app = self.instance()
        self.teams_start(app)
        self.emit(app.meeting.teams, "mute_changed", True)
        app.conf["teams_meetings"] = "off"
        app._apply_settings()
        app.meeting.meeting_recorder.set_mic_muted.assert_called_with(False)
        self.assertTrue(self.land(app)["mute_unknown"])
        app.meeting.teams.recording_ended.assert_not_called()

    def test_teams_is_told_of_a_recording_it_did_not_start(self):
        app = self.instance()
        elsewhere = app.meeting.teams.set_recording_elsewhere
        app.start_meeting()
        elsewhere.assert_called_with(True)
        self.land(app)
        elsewhere.assert_called_with(False)
        self.teams_start(app)
        elsewhere.assert_called_with(False)
        # Switched off and on again, the watcher starts afresh and finds
        # the recording it started somebody else's.
        app.conf["teams_meetings"] = "off"
        app._apply_settings()
        app.conf["teams_meetings"] = "ask"
        app._apply_settings()
        elsewhere.assert_called_with(True)
        self.emit(app.meeting.teams, "stop_requested")
        self.assertTrue(app.runs.meeting_recording)

    def test_a_start_while_the_last_recording_settles_waits_for_it(self):
        """In "auto" one reading can end a meeting and start the next: the
        start waits for the last recorder to let go, and is not refused."""
        app = self.instance()
        app.start_meeting()
        first = app.runs.meeting_base
        app.stop_meeting()
        self.teams_start(app)
        app.meeting.meeting_recorder.start.assert_called_once()
        _, wav_path = cfg.meeting_paths(first)
        app.meeting._on_meeting_recorded(str(wav_path), 1.0)
        app.meeting._on_meeting_recorder_settled(str(wav_path))
        self.assertEqual(app.meeting.meeting_recorder.start.call_count, 2)
        self.assertEqual(self.started_from(app), ("{mic}", "{spk}"))
        self.assertTrue(app.runs.meeting_recording)
        app.meeting.teams.recording_ended.assert_not_called()

    def test_a_meeting_over_before_its_recording_could_start_is_not_recorded(self):
        app = self.instance()
        with threads_held() as held:
            self.emit(app.meeting.teams, "start_requested", "meeting", "Weekly", True)
            self.emit(app.meeting.teams, "stop_requested")
        for target in held:
            target()
        app.meeting.meeting_recorder.start.assert_not_called()
        app.meeting.teams.recording_ended.assert_not_called()

    def test_a_start_dikte_turns_down_is_handed_back_to_teams(self):
        """Teams must not believe it records a meeting nobody does."""
        app = self.instance(teams_meetings="auto", openrouter_api_key="")
        with mock.patch.object(dikte.Dikte, "_report") as report:
            self.teams_start(app, asked=False)
        report.assert_called_once()
        app.meeting.meeting_recorder.start.assert_not_called()
        app.meeting.teams.recording_ended.assert_called_once_with()
        app.meeting.teams_card.recording.assert_not_called()

    def test_what_teams_says_in_passing_reaches_the_tray_and_the_card(self):
        app = self.instance()
        self.emit(app.meeting.teams, "limited")
        self.assertEqual(app.tray.showMessage.call_args.args[1],
                         t("Teams' window could not be read, so meetings are "
                           "recognised only by the microphone and the mute "
                           "state is unknown."))
        self.emit(app.meeting.teams, "busy", "Standup")
        self.assertEqual(app.tray.showMessage.call_args.args[1],
                         t("A meeting is already being recorded, so {title} "
                           "is not.", title="Standup"))
        self.emit(app.meeting.teams, "withdrawn")
        app.meeting.teams_card.withdraw.assert_called_once_with()

    def test_a_busy_note_for_a_window_without_a_name_has_no_gap_in_it(self):
        app = self.instance()
        self.emit(app.meeting.teams, "busy", "")
        self.assertEqual(app.tray.showMessage.call_args.args[1],
                         t("A meeting is already being recorded, so this one "
                           "is not."))

    def test_status_says_how_teams_is_watched(self):
        app = self.instance(teams_meetings="auto")
        self.assertEqual(app.status()["teams"], "auto")
        app.conf["teams_meetings"] = "off"
        app._apply_settings()
        self.assertEqual(app.status()["teams"], "off")

    def test_quitting_lets_go_of_teams(self):
        app = self.instance()
        with mock.patch.object(dikte.ggml, "stop_all"):
            app.shutdown()
        app.meeting.teams.shutdown.assert_called_once_with()


class MeetingAudioWarnings(DikteTest):

    def test_capture_status_is_connected_to_the_controller(self):
        app = built(self.config())
        app.meeting.meeting_recorder.capture_status.connect.assert_called_once_with(
            app.meeting._on_meeting_capture_status)

    def test_recovery_stays_visible_without_stopping_the_meeting(self):
        app = built(self.config())
        app.runs.meeting_started("20260930-120000")
        app.meeting._on_meeting_capture_status("recovering", "Reconnecting microphone")
        self.assertEqual(app.runs.meeting_state, dikte.M_RECORDING)
        app.meeting.meeting_recorder.stop.assert_not_called()
        app.meeting._on_meeting_capture_status("recording", "Audio restored; gap marked")
        self.assertEqual(app.runs.meeting_warning, "Audio restored; gap marked")
        self.assertFalse(app.runs.meeting_warning_acknowledged)
        self.assertIsNone(app.meeting._meeting_alert)

    def test_device_death_persists_details_and_never_announces_complete_audio(self):
        app = built(self.config())
        base = "20260930-120000"
        app.runs.meeting_started(base)
        app.meeting.meeting_recorder.failure_reason = "Microphone unavailable"
        issue = {"channel": "microphone", "start": 60.0,
                 "end": None, "reason": "Device disappeared"}
        app.meeting.meeting_recorder.capture_issues = [issue]
        with mock.patch.object(app.app, "beep") as beep:
            app.meeting._on_meeting_capture_status("failed", "Microphone unavailable")
            alert = app.meeting._meeting_alert
            self.addCleanup(app.acknowledge_meeting_warning)
            self.assertFalse(alert.isModal())
            self.assertTrue(alert.isVisible())
            app.meeting._on_meeting_died()
            beep.assert_called_once()
        self.assertEqual(app.runs.meeting_state, M_WORKING)
        app.meeting.meeting_recorder.stop.assert_called_once()
        with mock.patch.object(cfg, "save_meeting") as saved:
            app.meeting._on_meeting_recorded(str(cfg.MEETINGS_DIR / f"{base}.wav"), 60.0)
        entry = saved.call_args.args[0]
        self.assertEqual(entry["recording_error"], "Microphone unavailable")
        self.assertEqual(entry["recording_issues"], [issue])
        issue["reason"] = "changed after save"
        self.assertEqual(entry["recording_issues"][0]["reason"], "Device disappeared")
        app.meeting._on_meeting_finished(base, "Partial meeting")
        app.overlay.show_done.assert_not_called()
        self.assertTrue(alert.isVisible())
        self.assertFalse(app.runs.meeting_warning_acknowledged)
        self.assertIn("saved part", app.tray.showMessage.call_args.args[1])
        alert.accept()
        self.assertIsNone(app.meeting._meeting_alert)
        self.assertTrue(app.runs.meeting_warning_acknowledged)
        self.assertEqual(app.runs.meeting_recording_error, "Microphone unavailable")

    def test_interruption_does_not_replace_a_dictation_indicator(self):
        app = built(self.config())
        app.runs.meeting_started("20260930-120000")
        app.runs.state = dikte.RECORDING
        app.meeting.meeting_recorder.failure_reason = "Device unavailable"
        with mock.patch.object(app.meeting, "_show_meeting_interruption"):
            app.meeting._on_meeting_died()
        app.overlay.show_busy.assert_not_called()
        app.overlay.show_error.assert_not_called()
        self.assertEqual(app.runs.state, dikte.RECORDING)

    def test_a_low_microphone_warning_does_not_stop_the_meeting(self):
        app = built(self.config())
        app.runs.meeting_started("20260918-120000")
        app.meeting._on_meeting_warning("The microphone is almost silent")
        self.assertEqual(app.runs.meeting_state, dikte.M_RECORDING)
        app.tray.showMessage.assert_called_once()
        title, message, icon, timeout = app.tray.showMessage.call_args.args
        self.assertEqual(title, "Dikte")
        self.assertIn("almost silent", message)
        self.assertEqual(icon, QSystemTrayIcon.MessageIcon.Warning)
        self.assertEqual(timeout, 12000)


class MeetingIndexRecovery(DikteTest):
    def test_an_index_write_failure_names_the_audio_and_the_recovery(self):
        app = built(self.config())
        base = "20260919-120000"
        app.runs.meeting_started(base)
        app.runs.stop_meeting()
        wav = str(cfg.MEETINGS_DIR / f"{base}.wav")
        with mock.patch.object(cfg, "save_meeting", side_effect=OSError("busy")):
            app.meeting._on_meeting_recorded(wav, 60.0)
        self.assertEqual(app.runs.meeting_state, dikte.M_IDLE)
        message = app.tray.showMessage.call_args.args[1]
        self.assertIn(wav, message)
        self.assertIn("automatically", message)
        self.assertNotIn("try again", message)


class WhenTheRecorderRefuses(DikteTest):
    """A start the recorder did not take, seen from the application.

    Every start was taken for a recording: the state went to recording
    with no recorder under it, the next press "stopped" it into busy, and
    nothing ever arrived to end that. Worse, a start pressed while the
    last stop was still finishing was refused in silence, and the owner
    it had already taken sent the previous recording's audio to the
    wrong pipeline - a dictation, run as a command to the agent.
    """

    def instance(self):
        # The real recorder, wired as run_app wires it: a Mock never refuses.
        app = built(self.config(), recorder=audio.Recorder())
        self.enterContext(mock.patch.object(dikte.Dikte, "_prewarm_for_recording"))
        self.report = self.enterContext(mock.patch.object(dikte.Dikte, "_report"))
        return app

    def test_a_recorder_that_would_not_start_leaves_the_machine_idle(self):
        app = self.instance()
        app.runs.paste_override[dikte.DICTATION] = True
        with mock.patch.object(audio, "recording_command", return_value=[]):
            app.start()
            self.assertEqual(app.runs.state, dikte.IDLE)
            self.assertIsNone(app.runs.recorder_owner)
            self.assertEqual(app.runs.paste_override, {})
            self.assertFalse(app.overlay.show_recording.called)
            self.assertFalse(app.ticker.isActive())
            self.report.assert_called_once()
            # What the refusal says depends on the machine: the recorder
            # missing, or - with ffmpeg installed and no device named - no
            # microphone to record from.
            self.assertRegex(self.report.call_args.args[0],
                             r"recorder|microphone")
            # The next press is a start again, not a stop of nothing.
            app.last_toggle.invalidate()
            app._toggle()
            self.assertEqual(app.runs.state, dikte.IDLE)

    def test_a_start_while_the_last_stop_is_still_finishing_does_nothing(self):
        app = self.instance()
        app.runs.state = dikte.BUSY              # stopped; audio not landed yet
        app.runs.recorder_owner = dikte.DICTATION
        app.recorder._finisher = mock.Mock(is_alive=lambda: True)
        app.start_ask()
        self.assertEqual(app.runs.ask_state, dikte.IDLE)
        self.assertEqual(app.runs.recorder_owner, dikte.DICTATION)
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
        app.runs.state = dikte.BUSY
        app.runs.recorder_owner = dikte.DICTATION
        app.recorder._finisher = None
        with mock.patch.object(audio, "recording_command",
                               return_value=["a-recorder"]), \
                mock.patch.object(audio.subprocess, "Popen") as popen:
            app.start_ask()
        self.assertFalse(popen.called)
        self.assertEqual(app.runs.ask_state, dikte.IDLE)
        self.assertEqual(app.runs.recorder_owner, dikte.DICTATION)


class ARecorderThatDiesOnItsOwn(DikteTest):
    """The capture program quit partway through: the microphone went away,
    or the recorder crashed. What was captured is worth keeping, so the
    stop is pressed for the user and they are told why - the alternative
    was a run standing there, indicator alight, until they noticed the
    waveform had gone still."""

    def instance(self):
        app = built(self.config(transcribe_provider="groq"))
        app.recorder.start.return_value = True
        self.enterContext(mock.patch.object(dikte.Dikte, "_prewarm_for_recording"))
        return app

    def test_a_dictation_that_lost_its_microphone_is_stopped_and_kept(self):
        app = self.instance()
        app.start()
        self.assertEqual(app.runs.state, dikte.RECORDING)
        app._on_recorder_died()
        self.assertEqual(app.runs.state, dikte.BUSY)
        self.assertTrue(app.recorder.stop.called)
        self.assertTrue(app.overlay.show_busy.called)
        self.assertTrue(app.tray.showMessage.called)

    def test_a_command_that_lost_its_microphone_is_stopped_the_same_way(self):
        app = self.instance()
        app.start_ask()
        self.assertEqual(app.runs.ask_state, dikte.RECORDING)
        app._on_recorder_died()
        self.assertEqual(app.runs.ask_state, dikte.BUSY)
        self.assertTrue(app.recorder.stop.called)

    def test_a_death_nobody_is_recording_for_is_ignored(self):
        """The user pressed the stop first, or the death was queued behind
        one that already ended: the stop path delivers the words, and a
        late death stops nothing and says nothing."""
        app = self.instance()
        app.runs.state = dikte.BUSY
        app._on_recorder_died()
        self.assertFalse(app.recorder.stop.called)
        self.assertFalse(app.tray.showMessage.called)


class ARecordingFromStartToEnd(DikteTest):
    """The wiring around a dictation and a command to the agent: the
    indicator, the ticker, the recorder and the pipeline each told at
    the right moment, and the answer down the socket at the end."""

    def instance(self, **settings):
        settings.setdefault("transcribe_provider", "groq")
        app = built(self.config(**settings))
        app.recorder.start.return_value = True
        return app

    def test_a_start_shows_the_indicator_and_runs_the_clock(self):
        app = self.instance(mic_target="Mikrofon", max_seconds=120)
        app.start()
        self.assertEqual(app.runs.state, dikte.RECORDING)
        app.recorder.start.assert_called_once_with("Mikrofon", 120)
        app.overlay.show_recording.assert_called_once()
        self.assertTrue(app.ticker.isActive())
        self.assertFalse(app.ask_overlay.show_recording.called)

    def test_the_agent_s_start_uses_its_own_indicator(self):
        app = self.instance()
        app.start_ask()
        self.assertEqual(app.runs.ask_state, dikte.RECORDING)
        app.ask_overlay.show_recording.assert_called_once_with(asking=True)
        self.assertFalse(app.overlay.show_recording.called)

    def test_a_stop_asks_the_recorder_and_says_transcribing(self):
        app = self.instance()
        app.start()
        app.stop()
        self.assertEqual(app.runs.state, dikte.BUSY)
        app.recorder.stop.assert_called_once()
        app.overlay.show_busy.assert_called_once()
        self.assertFalse(app.ticker.isActive())

    def test_the_audio_goes_to_the_pipeline_of_whoever_recorded_it(self):
        app = self.instance()
        app.handle({"cmd": "start", "paste": False}, lambda *_: None)
        app.stop()
        app._on_recorded("said.wav", 2.0, [0.1])
        app.pipeline.run.assert_called_once_with("said.wav", 2.0, [0.1],
                                                 paste=False, profile=None)
        self.assertFalse(app.ask_pipeline.run.called)

    def test_the_agent_s_audio_goes_to_the_agent_s_pipeline(self):
        app = self.instance()
        app.start_ask()
        app.stop_ask()
        app._on_recorded("asked.wav", 3.0, [])
        app.ask_pipeline.run.assert_called_once_with("asked.wav", 3.0, [],
                                                     ask=True, paste=None,
                                                     profile=None)

    def test_a_finished_dictation_answers_who_waited(self):
        app = self.instance()
        replies = []
        app.handle({"cmd": "start", "wait": True}, replies.append)
        app.stop()
        app._on_recorded("said.wav", 2.0, [])
        app._on_finished("raw words", "Clean words.", "")
        self.assertEqual(app.runs.state, dikte.IDLE)
        self.assertEqual(replies, [{"ok": True, "text": "Clean words.",
                                    "raw": "raw words", "warning": ""}])
        app.overlay.show_done.assert_called_once()

    def test_a_failed_cleanup_says_so(self):
        app = self.instance()
        with mock.patch.object(app, "_cue") as cue:
            app._on_finished("raw", "raw", "rate limited")
        cue.assert_called_once_with("failed")
        self.assertIn("cleanup failed", app.overlay.show_warning.call_args.args[0])
        self.assertEqual(app.tray.showMessage.call_args.args[0], "Dikte: cleanup failed")

    def test_a_changed_figure_is_not_called_a_failed_cleanup(self):
        """The cleanup ran and answered; what it wrote was not used, and the
        text pasted is what was said."""
        app = self.instance()
        warning = dikte.worker.figure_warning(["3,75", "3,60"])
        with mock.patch.object(app, "_cue") as cue:
            app._on_finished("fiyat 3,60", "fiyat 3,60", warning)
        cue.assert_called_once_with("done")
        self.assertEqual(app.overlay.show_warning.call_args.args[0], warning)
        title = app.tray.showMessage.call_args.args[0]
        self.assertNotIn("failed", title)
        self.assertEqual(title, "Dikte: kept as it was heard")

    def test_a_retry_that_kept_a_figure_is_not_called_failed(self):
        app = self.instance()
        warning = dikte.worker.figure_warning(["3,75", "3,60"])
        with mock.patch.object(app, "_cue") as cue:
            app._on_retry_finished("fiyat 3,60", "fiyat 3,60", warning)
        cue.assert_called_once_with("done")
        self.assertEqual(app.tray.showMessage.call_args.args[:2],
                         ("Dikte: kept as it was heard", warning))

    def test_a_cancel_dismisses_the_indicator_of_the_run_it_threw_away(self):
        app = self.instance()
        replies = []
        app.handle({"cmd": "ask", "wait": True}, replies.append)
        app.cancel()
        self.assertEqual(app.runs.ask_state, dikte.IDLE)
        app.recorder.cancel.assert_called_once()
        app.ask_overlay.dismiss.assert_called_once()
        self.assertFalse(app.overlay.dismiss.called)
        self.assertEqual(replies, [{"ok": False, "cancelled": True,
                                    "error": "cancelled"}])

    def test_a_request_that_waits_on_a_held_microphone_is_told_at_once(self):
        app = self.instance()
        app.start()
        replies = []
        app.handle({"cmd": "ask", "wait": True}, replies.append)
        self.assertEqual(replies, [{"ok": False, "state": "idle",
                                    "error": "nothing was started; ask is idle"}])

    def test_a_timed_recording_stops_its_own_run_and_no_other(self):
        app = self.instance()
        app.handle({"cmd": "record", "seconds": 0.05}, lambda *_: None)
        first = app.runs.run_id
        app.cancel()
        app.start()
        self.assertNotEqual(app.runs.run_id, first)
        app._auto_stop(first)
        self.assertEqual(app.runs.state, dikte.RECORDING,
                         "the first run's timer stopped the second")
        app._auto_stop(app.runs.run_id)
        self.assertEqual(app.runs.state, dikte.BUSY)

    def test_a_meeting_start_does_not_disarm_a_timed_dictation(self):
        app = self.instance()
        app.handle({"cmd": "record", "seconds": 5}, lambda *_: None)
        dictation_run = app.runs.current[dikte.DICTATION]
        app.runs.meeting_started("meeting-base")
        self.assertNotEqual(app.runs.run_id, dictation_run)
        app._auto_stop(dictation_run)
        self.assertEqual(app.runs.state, dikte.BUSY)

    def test_invalid_ipc_duration_replies_before_recording_starts(self):
        for value in ("nan", "inf", "-inf", -1, 2147483.648,
                      "not a number", None):
            with self.subTest(value=value):
                app = self.instance()
                answers = []
                app.handle({"cmd": "record", "seconds": value}, answers.append)
                self.assertEqual(len(answers), 1)
                self.assertFalse(answers[0]["ok"])
                self.assertFalse(app.recorder.start.called)
                self.assertEqual(app.runs.state, dikte.IDLE)


class AQueueOfDictations(DikteTest):
    """The next dictation spoken while the last is still being cleaned up:
    the corner belongs to the recording, and the last run's progress and
    result must not wipe the waveform mid-sentence."""

    def instance(self):
        app = built(self.config(transcribe_provider="groq"))
        app.recorder.start.return_value = True
        return app

    def landed(self, app):
        app.start()
        app.stop()
        app._on_recorded("said.wav", 2.0, [0.1])

    def test_the_next_dictation_starts_while_the_last_is_worked(self):
        app = self.instance()
        self.landed(app)
        self.assertEqual(app.runs.state, dikte.BUSY)
        app.toggle()
        self.assertEqual(app.runs.state, dikte.RECORDING)
        self.assertEqual(app.recorder.start.call_count, 2)

    def test_the_last_run_s_result_reaches_the_tray_while_the_recording_goes_on(self):
        """Pasted with no word of it otherwise: the corner is the recording's."""
        app = self.instance()
        self.landed(app)
        app.toggle()
        app._on_finished("raw", "The first sentence.", "")
        self.assertTrue(app.tray.showMessage.called)
        self.assertIn("The first sentence.", app.tray.showMessage.call_args.args[1])

    def test_the_last_run_s_progress_and_result_leave_the_recording_alone(self):
        app = self.instance()
        self.landed(app)
        app.toggle()
        app.overlay.reset_mock()
        app._on_stage("Cleaning up…")
        app._on_finished("raw", "The first.", "")
        self.assertFalse(app.overlay.show_busy.called)
        self.assertFalse(app.overlay.show_done.called)
        self.assertEqual(app.runs.state, dikte.RECORDING)

    def test_with_nothing_recording_the_result_shows_as_before(self):
        app = self.instance()
        self.landed(app)
        app._on_stage("Cleaning up…")
        app.overlay.show_busy.assert_called_with("Cleaning up…")
        app._on_finished("raw", "The first.", "")
        app.overlay.show_done.assert_called_once()
        self.assertEqual(app.runs.state, dikte.IDLE)


class TheApplicationSpokenTo(DikteTest):
    """The profile is chosen as the recording starts, by the program behind
    the focused window, and rides with the run to the pipeline."""

    PROFILES = [{"match": "*teams*", "language": "tr", "rules": "Informal.",
                 "paste_shortcut": ""},
                {"match": "code", "language": "en", "rules": "",
                 "paste_shortcut": ""}]

    def instance(self, focused="ms-teams.exe", profiles=None):
        app = built(self.config(transcribe_provider="groq",
                                profiles=self.PROFILES if profiles is None
                                else profiles))
        app.recorder.start.return_value = True
        self.patch_attr(dikte.focus, "application", lambda: focused)
        return app

    def test_the_profile_of_the_focused_application_rides_with_the_run(self):
        app = self.instance()
        app.start()
        app.stop()
        app._on_recorded("said.wav", 2.0, [0.1])
        self.assertEqual(app.pipeline.run.call_args.kwargs["profile"],
                         self.PROFILES[0])

    def test_an_application_with_no_profile_runs_on_the_general_settings(self):
        app = self.instance(focused="outlook.exe")
        app.start()
        app.stop()
        app._on_recorded("said.wav", 2.0, [0.1])
        self.assertIsNone(app.pipeline.run.call_args.kwargs["profile"])

    def test_the_command_to_the_agent_is_for_an_application_too(self):
        app = self.instance(focused="code.exe")
        app.start_ask()
        app.stop_ask()
        app._on_recorded("said.wav", 2.0, [0.1])
        self.assertEqual(app.ask_pipeline.run.call_args.kwargs["profile"],
                         self.PROFILES[1])

    def test_the_status_says_which_application_and_profile(self):
        app = self.instance()
        app.start()
        status = app.status()
        self.assertEqual(status["application"], "ms-teams.exe")
        self.assertEqual(status["profile"], "*teams*")

    def test_the_status_of_an_idle_dikte_names_no_application(self):
        app = self.instance()
        status = app.status()
        self.assertEqual(status["application"], "")
        self.assertEqual(status["profile"], "")


class TranscribingAsItIsSpoken(DikteTest):
    """ElevenLabs' realtime socket, opened with the recording and asked for
    its answer at the stop; the recording is kept and transcribed the slow
    way whenever the socket lets the run down."""

    def instance(self, **settings):
        settings.setdefault("transcribe_provider", "elevenlabs")
        settings.setdefault("elevenlabs_api_key", "sk_x")
        settings.setdefault("elevenlabs_live", True)
        app = built(self.config(**settings))
        app.recorder.start.return_value = True
        app.live.busy = False
        return app

    def test_a_start_opens_the_socket_and_taps_the_recorder(self):
        app = self.instance(language="tr")
        app.start()
        app.live.start.assert_called_once_with("sk_x", "tr", app.conf["elevenlabs_base_url"],
                                               prompt="")
        self.assertIs(app.recorder.chunk_sink, app.live.feed)

    def test_the_socket_is_told_the_glossary_while_the_terms_are_on(self):
        app = self.instance(transcribe_prompt="Paraşüt, Acme")
        app.start()
        self.assertEqual(app.live.start.call_args.kwargs["prompt"], "Paraşüt, Acme")
        app = self.instance(transcribe_prompt="Paraşüt, Acme", scribe_keyterms=False)
        app.start()
        self.assertEqual(app.live.start.call_args.kwargs["prompt"], "")

    def test_the_profile_s_language_is_the_one_the_socket_is_told(self):
        app = self.instance(language="tr",
                            profiles=[{"match": "code", "language": "en"}])
        self.patch_attr(dikte.focus, "application", lambda: "code.exe")
        app.start()
        self.assertEqual(app.live.start.call_args.args[1], "en")

    def test_a_stop_asks_the_socket_and_the_answer_goes_to_the_pipeline(self):
        app = self.instance()
        app.start()
        app.stop()
        app._on_recorded("said.wav", 2.0, [0.1])
        app.live.finish.assert_called_once()
        self.assertFalse(app.pipeline.run.called)
        app._on_live_done("Book it.")
        app.pipeline.run.assert_called_once_with("said.wav", 2.0, [0.1], paste=None,
                                                 profile=None, text="Book it.")

    def test_a_socket_that_let_the_run_down_falls_back_to_the_recording(self):
        app = self.instance()
        app.start()
        app.stop()
        app._on_recorded("said.wav", 2.0, [0.1])
        app._on_live_failed("the socket dropped")
        app.pipeline.run.assert_called_once_with("said.wav", 2.0, [0.1], paste=None,
                                                 profile=None)

    def test_what_is_heard_so_far_reaches_the_corner(self):
        app = self.instance()
        app.start()
        app._on_partial("book it")
        app.overlay.set_partial.assert_called_with("book it")

    def test_the_agent_s_command_is_transcribed_live_too(self):
        app = self.instance()
        app.start_ask()
        app._on_partial("book it")
        app.ask_overlay.set_partial.assert_called_with("book it")
        app.stop_ask()
        app._on_recorded("asked.wav", 3.0, [])
        app.live.finish.assert_called_once()
        app._on_live_done("Book it.")
        app.ask_pipeline.run.assert_called_once_with(
            "asked.wav", 3.0, [], ask=True, paste=None, profile=None, text="Book it.")

    def test_a_dictation_spoken_while_the_last_awaits_its_answer_keeps_its_turn(self):
        """The first run waits on the socket; the second, spoken meanwhile,
        went the usual way and reached the pipeline first, so it was pasted
        before the one said before it."""
        app = self.instance()
        app.start()
        app.stop()
        app._on_recorded("first.wav", 2.0, [0.1])
        app.live.busy = True                   # still answering for the first
        app.start()
        app.stop()
        app._on_recorded("second.wav", 1.0, [0.1])
        self.assertFalse(app.pipeline.run.called)
        app._on_live_done("Book it.")
        self.assertEqual([call.args[0] for call in app.pipeline.run.call_args_list],
                         ["first.wav", "second.wav"])
        self.assertEqual(app.pipeline.run.call_args_list[0].kwargs["text"], "Book it.")
        self.assertNotIn("text", app.pipeline.run.call_args_list[1].kwargs)

    def test_a_quit_while_the_answer_is_awaited_keeps_the_recording(self):
        app = self.instance()
        app.start()
        app.stop()
        app._on_recorded("said.wav", 2.0, [0.1])
        app.shutdown()
        app.live.cancel.assert_called()
        app.pipeline.keep_recording.assert_called_once_with("said.wav")

    def test_cancelling_a_command_waiting_on_its_live_answer_starts_nothing(self):
        """The cancel reached a pipeline with nothing in it; the answer then
        arrived, the run started, and a command somebody called off ran
        anyway with its cancellation cleared."""
        app = self.instance()
        app.start_ask()
        app.stop_ask()
        app._on_recorded("asked.wav", 3.0, [])
        app.cancel_ask()
        app.live.cancel.assert_called_once()
        app._on_live_done("Book it.")
        self.assertFalse(app.ask_pipeline.run.called)
        self.assertEqual(app.runs.ask_state, dikte.IDLE)

    def test_a_command_waiting_behind_a_live_dictation_is_cancelled_too(self):
        """Behind another run's answer: nothing of the command's is on the
        socket, so cancelling it leaves the socket open for the run that is
        using it."""
        app = self.instance()
        app.start()
        app.stop()
        app._on_recorded("first.wav", 2.0, [0.1])   # waits on the socket
        app.start_ask()
        app.stop_ask()
        app._on_recorded("asked.wav", 3.0, [])      # held behind it
        app.cancel_ask()
        app.live.cancel.assert_not_called()
        self.assertEqual(app.runs.ask_state, dikte.IDLE)
        app.ask_pipeline.discard_recording.assert_called_once_with("asked.wav")
        app._on_live_done("Book it.")
        app.pipeline.run.assert_called_once_with("first.wav", 2.0, [0.1],
                                                 paste=None, profile=None,
                                                 text="Book it.")
        app.ask_pipeline.run.assert_not_called()

    def test_cancelling_the_command_that_owns_the_live_answer_frees_what_waited_behind_it(self):
        """The socket is dropped for its own run, and a cancel emits nothing,
        so the dictation recorded behind it is released here and now through
        the recording it already has - not left waiting on an answer that
        will never come, wedging the machine busy for good."""
        app = self.instance()
        app.start_ask()
        app.stop_ask()
        app._on_recorded("asked.wav", 3.0, [])
        app.start()
        app.stop()
        app._on_recorded("said.wav", 2.0, [0.1])
        app.cancel_ask()
        app.live.cancel.assert_called_once()
        self.assertEqual(app.runs.ask_state, dikte.IDLE)
        app.ask_pipeline.discard_recording.assert_called_once_with("asked.wav")
        app.pipeline.run.assert_called_once_with("said.wav", 2.0, [0.1],
                                                 paste=None, profile=None)
        app._on_live_done("late")    # an answer nobody waits for starts nothing
        self.assertEqual(app.pipeline.run.call_count, 1)

    def test_a_cancel_while_the_audio_is_still_landing_holds_for_the_delivery(self):
        """Stopped, its WAV still being written by the finisher: the cancel
        used to mark a pipeline with nothing in it, and the delivery then
        ran the command with its cancellation cleared."""
        for live in (True, False):
            with self.subTest(live=live):
                app = (self.instance() if live
                       else built(self.config(transcribe_provider="groq",
                                              groq_api_key="gsk")))
                app.recorder.start.return_value = True
                app.start_ask()
                app.stop_ask()
                self.assertEqual(app.runs.ask_state, dikte.BUSY)
                app.cancel_ask()
                self.assertEqual(app.runs.ask_state, dikte.IDLE)
                app._on_recorded("asked.wav", 3.0, [])
                app.ask_pipeline.run.assert_not_called()
                app.ask_pipeline.discard_recording.assert_called_once_with(
                    "asked.wav")
                app._on_live_done("late") if live else None
                app.ask_pipeline.run.assert_not_called()
                self.assertIsNone(app.runs.live_run)

    def test_a_cancelled_short_recording_does_not_take_the_next_command(self):
        """The recorder refuses a too-short recording by failing rather than
        delivering: the cancel flag set for it stayed standing, and the next
        command's healthy audio was thrown away with nobody left to answer
        for it, the machine wedged busy."""
        app = self.instance()
        app.start_ask()
        app.stop_ask()
        app.cancel_ask()
        self.assertEqual(app.runs.ask_state, dikte.IDLE)
        # The recorder gives up on the audio instead of handing it over.
        app._on_recorder_error("Recording too short, speak for at least 0.3 s")
        self.assertEqual(app.runs.ask_state, dikte.IDLE)
        # The next command is nobody's casualty.
        app.start_ask()
        app.stop_ask()
        app._on_recorded("asked.wav", 1.0, [])
        app._on_live_done("Book it.")
        app.ask_pipeline.run.assert_called_once()
        app.ask_pipeline.discard_recording.assert_not_called()

    def test_a_stale_cancel_never_reaches_a_later_command(self):
        """The flag belongs to the run it was set on, by number. A later
        run - the only kind that can follow, the microphone being held
        until the cancelled one ends one way or the other - is not that
        run, and a flag left by a path nobody foresaw does not reach it."""
        app = self.instance()
        app.runs.try_start(dikte.ASK, lambda: True)
        app.runs.stop(dikte.ASK)
        app.runs.ask_cancel_pending = 0          # of a run two starts ago
        app._on_recorded("asked.wav", 1.0, [])
        app._on_live_done("Book it.")
        app.ask_pipeline.run.assert_called_once()
        app.ask_pipeline.discard_recording.assert_not_called()
        self.assertIsNone(app.runs.ask_cancel_pending)

    def test_the_cancel_key_reaches_a_command_waiting_on_its_live_answer(self):
        """The global cancel, not only the tray's Stop, calls off a command
        whose answer has not arrived."""
        app = self.instance()
        app.start_ask()
        app.stop_ask()
        app._on_recorded("asked.wav", 3.0, [])
        app.cancel()
        self.assertEqual(app.runs.ask_state, dikte.IDLE)
        app._on_live_done("Book it.")
        app.ask_pipeline.run.assert_not_called()

    def test_a_command_waiting_on_its_live_answer_is_kept_as_one(self):
        """Kept through its own pipeline, and named for what it was in the
        note the user is told to read."""
        app = self.instance()
        app.start_ask()
        app.stop_ask()
        app._on_recorded("asked.wav", 3.0, [])
        import io
        heard = io.StringIO()
        with mock.patch.object(dikte.ggml, "stop_all"), \
                contextlib.redirect_stderr(heard):
            app.shutdown()
        app.ask_pipeline.keep_recording.assert_called_once_with("asked.wav")
        self.assertIn("command", heard.getvalue())

    def test_a_quit_while_a_second_recording_runs_keeps_the_waiting_live_run(self):
        """A dictation spoken while the last waits on its answer must not
        keep that one from being kept: the recovery of what is already said
        does not wait for the microphone to come free."""
        app = self.instance()
        app.start()
        app.stop()
        app._on_recorded("first.wav", 2.0, [0.1])
        app.start()
        with mock.patch.object(dikte.ggml, "stop_all"):
            app.shutdown()
        app.pipeline.keep_recording.assert_called_once_with("first.wav")
        self.assertIsNone(app.runs.live_run)

    def test_a_cancel_closes_the_socket(self):
        app = self.instance()
        app.start()
        app.cancel()
        app.live.cancel.assert_called_once()

    def test_the_switch_off_opens_nothing(self):
        app = self.instance(elevenlabs_live=False)
        app.start()
        app.stop()
        app._on_recorded("said.wav", 2.0, [0.1])
        self.assertFalse(app.live.start.called)
        self.assertIsNone(app.recorder.chunk_sink)
        app.pipeline.run.assert_called_once_with("said.wav", 2.0, [0.1], paste=None,
                                                 profile=None)

    def test_another_provider_never_opens_it(self):
        app = self.instance(transcribe_provider="groq", groq_api_key="gsk")
        app.start()
        self.assertFalse(app.live.start.called)

    def test_no_key_opens_nothing(self):
        app = self.instance(elevenlabs_api_key="")
        with mock.patch.dict(os.environ, {"ELEVENLABS_API_KEY": ""}):
            app.start()
        self.assertFalse(app.live.start.called)

    def test_a_socket_still_finishing_the_last_run_is_left_to_it(self):
        """One socket; the next dictation spoken before its answer arrives
        runs the slow way rather than tangling with it."""
        app = self.instance()
        app.live.busy = True
        app.start()
        self.assertFalse(app.live.start.called)
        self.assertIsNone(app.recorder.chunk_sink)


class RunningWithoutAConsole(DikteTest):
    """A windowed build has no stderr at all: every note the program makes,
    a migration that could not move the settings, a meeting whose failure
    could not be written down, went nowhere. They go to a log file instead."""

    def test_what_is_said_on_stderr_lands_in_a_log(self):
        with mock.patch.object(dikte.sys, "stderr", None), \
                mock.patch.object(dikte.sys, "stdout", None):
            dikte.log_when_windowed()
            # Closed at the end, or the open log keeps the sandbox from
            # being removed on Windows.
            self.addCleanup(dikte.sys.stderr.close)
            print("dikte: something went wrong", file=dikte.sys.stderr)
            dikte.sys.stderr.flush()
        log = cfg.DATA_DIR / "dikte.log"
        self.assertIn("something went wrong", log.read_text(encoding="utf-8"))

    def test_with_a_console_nothing_changes(self):
        before = dikte.sys.stderr
        dikte.log_when_windowed()
        self.assertIs(dikte.sys.stderr, before)
        self.assertFalse((cfg.DATA_DIR / "dikte.log").exists())

    def test_the_windowed_log_is_restricted_before_it_is_written(self):
        with mock.patch.object(dikte.sys, "stderr", None), \
                mock.patch.object(dikte.sys, "stdout", None), \
                mock.patch.object(cfg, "restrict_to_owner") as restrict:
            dikte.log_when_windowed()
            self.addCleanup(dikte.sys.stderr.close)
        restrict.assert_called_once_with(cfg.DATA_DIR / "dikte.log")

    def test_existing_log_is_restricted_again_before_append(self):
        log = cfg.DATA_DIR / "dikte.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("previous\n", encoding="utf-8")
        with mock.patch.object(dikte.sys, "stderr", None), \
                mock.patch.object(cfg, "restrict_to_owner") as restrict:
            dikte.log_when_windowed()
            self.addCleanup(dikte.sys.stderr.close)
        restrict.assert_called_once_with(log)

    def test_acl_failure_does_not_append_to_existing_log(self):
        log = cfg.DATA_DIR / "dikte.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("previous\n", encoding="utf-8")
        with mock.patch.object(dikte.sys, "stderr", None), \
                mock.patch.object(cfg, "restrict_to_owner",
                                  side_effect=OSError("denied")):
            dikte.log_when_windowed()
            self.assertIsNone(dikte.sys.stderr)
        self.assertEqual(log.read_text(encoding="utf-8"), "previous\n")


class TheIndicatorsSettings(DikteTest):
    def test_a_save_moves_both_indicators(self):
        app = built(self.config(transcribe_provider="groq"))
        app.conf["overlay_corner"] = "top-left"
        app.conf["overlay_screen"] = "HDMI-1"
        app._apply_settings()
        for indicator in (app.overlay, app.ask_overlay):
            self.assertEqual(indicator.corner, "top-left")
            self.assertEqual(indicator.screen_name, "HDMI-1")


class HoldingARecording(DikteTest):
    """Pause and resume: the recorder told, the indicator told, the status
    saying so, and the clock leaving the held time out."""

    def instance(self, **settings):
        settings.setdefault("transcribe_provider", "groq")
        app = built(self.config(**settings))
        app.recorder.start.return_value = True
        return app

    def test_a_hold_reaches_the_recorder_the_indicator_and_the_status(self):
        app = self.instance()
        app.start()
        app.toggle_pause()
        app.recorder.pause.assert_called_once_with(True)
        app.overlay.set_paused.assert_called_once_with(True)
        self.assertIs(app.status()["paused"], True)
        app.toggle_pause()
        app.recorder.pause.assert_called_with(False)
        app.overlay.set_paused.assert_called_with(False)
        self.assertIs(app.status()["paused"], False)

    def test_nothing_recording_means_nothing_to_hold(self):
        app = self.instance()
        app.toggle_pause()
        app.recorder.pause.assert_not_called()
        self.assertIs(app.status()["paused"], False)

    def test_the_agent_s_recording_is_held_on_its_own_indicator(self):
        app = self.instance()
        app.start_ask()
        app.toggle_pause()
        app.ask_overlay.set_paused.assert_called_once_with(True)
        app.overlay.set_paused.assert_not_called()

    def test_the_verb_and_the_key_both_hold_it(self):
        app = self.instance()
        app.start()
        replies = []
        app.handle({"cmd": "pause"}, replies.append)
        self.assertEqual(replies, [{"ok": True}])
        self.assertIs(app.status()["paused"], True)
        app._on_evdev("pause")
        self.assertIs(app.status()["paused"], False)

    def test_a_stop_ends_the_hold(self):
        app = self.instance()
        app.start()
        app.toggle_pause()
        app.stop()
        self.assertIs(app.status()["paused"], False)

    def clock(self, app, ms):
        app.elapsed = mock.Mock(elapsed=lambda: ms[0])

    def test_a_held_recording_is_not_ended_by_the_clock(self):
        """The longest-it-may-be limit and the silence watch are measured
        against what will be transcribed, and nothing is being added to
        that while it is held."""
        app = self.instance(max_seconds=1)
        app.start()
        ms = [500]
        self.clock(app, ms)
        app.toggle_pause()
        ms[0] = 5000
        app._tick()
        self.assertEqual(app.runs.state, dikte.RECORDING)
        app.recorder.stop.assert_not_called()

    def test_the_clock_leaves_the_held_time_out(self):
        app = self.instance(max_seconds=120)
        app.start()
        ms = [1000]
        self.clock(app, ms)
        app.toggle_pause()
        ms[0] = 3000
        app._tick()
        app.overlay.set_seconds.assert_called_with(1.0)
        app.toggle_pause()
        ms[0] = 4000
        app._tick()
        app.overlay.set_seconds.assert_called_with(2.0)

    def test_the_tray_offers_the_hold_while_recording_only(self):
        app = self.instance()
        self.assertFalse(app.pause_action.isEnabled())
        app.start()
        self.assertTrue(app.pause_action.isEnabled())
        self.assertEqual(app.pause_action.text(), t("Pause the recording"))
        app.toggle_pause()
        self.assertEqual(app.pause_action.text(), t("Resume the recording"))


    def test_the_agent_finishing_does_not_take_the_hold_off(self):
        app = self.instance()
        app.start_ask()
        app.stop_ask()
        app._on_recorded("asked.wav", 1.0, [])
        app.start()
        app.toggle_pause()
        app._on_ask_finished("q", "done", "")
        app.toggle_pause()
        self.assertEqual([call.args for call in app.recorder.pause.call_args_list],
                         [(True,), (False,)])


class SpeculativeWarmup(DikteTest):
    """What the starts do about the local models before the first request.

    A local dictation used to pay the model load (5-30s) after the
    recording, on the request that transcribed it - while the user had been
    talking all along and the microphone was the only thing busy. The
    starts now load what the speech will need in the background, so the
    load disappears into the dictation window instead of following it.
    """

    class Server:
        """A ggml server as far as the warmup goes: serve() counted, and
        able to raise the way a missing binary does. Never running, as far
        as the tray that asks is concerned."""

        running = False

        def __init__(self, error=None):
            self.served = 0
            self.error = error
            # What a failure in the warm-up is named by, the way a real
            # server carries its program.
            self.program = ggml.Program("whisper", "", "", "")

        def serve(self):
            self.served += 1
            if self.error:
                raise self.error

    def begin(self, method, app, whisper, llm):
        """Run one of the three recording starts with the servers faked."""
        with contextlib.ExitStack() as stack:
            for patch in (mock.patch.object(dikte.ggml, "whisper", whisper),
                          mock.patch.object(dikte.ggml, "llm", llm),
                          mock.patch.object(dikte.Dikte, "_report"),
                          mock.patch.object(app.conf, "transcribe_ready",
                                            return_value=True),
                          mock.patch.object(app.conf, "meeting_ready",
                                            return_value=True),
                          threads_that_run_inline()):
                stack.enter_context(patch)
            getattr(app, method)()

    def instance(self, transcribe_provider="local",
                 cleanup_provider="openrouter", cleanup_enabled=True,
                 recorder_active=True, meeting_transcribe_provider=""):
        # Built before the servers are faked: the config hands the real
        # ones their settings on the way in, as it does in run_app.
        app = built(self.config(transcribe_provider=transcribe_provider,
                                cleanup_provider=cleanup_provider,
                                cleanup_enabled=cleanup_enabled,
                                meeting_transcribe_provider=meeting_transcribe_provider))
        app.recorder.active = recorder_active
        app.recorder.start.return_value = recorder_active
        app.meeting.meeting_recorder.active = True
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
        app = self.instance(cleanup_provider="local")
        whisper, llm = self.Server(), self.Server()
        self.begin("start_meeting", app, whisper, llm)
        self.assertEqual(whisper.served, 1)
        self.assertEqual(llm.served, 1)

    def test_a_meeting_warms_the_provider_meetings_go_to(self):
        app = self.instance(cleanup_provider="local", transcribe_provider="groq",
                            meeting_transcribe_provider="local")
        whisper, llm = self.Server(), self.Server()
        self.begin("start_meeting", app, whisper, llm)
        self.assertEqual(whisper.served, 1)

    def test_a_meeting_elsewhere_does_not_warm_the_dictation_model(self):
        app = self.instance(cleanup_provider="local", transcribe_provider="local",
                            meeting_transcribe_provider="groq")
        whisper, llm = self.Server(), self.Server()
        self.begin("start_meeting", app, whisper, llm)
        self.assertEqual(whisper.served, 0)

    def test_the_local_server_is_kept_while_meetings_run_on_it(self):
        app = self.instance(transcribe_provider="groq",
                            meeting_transcribe_provider="local")
        with mock.patch.object(dikte.ggml.whisper, "stop") as stop:
            app._apply_local()
        stop.assert_not_called()

    def test_the_local_server_is_let_go_when_nothing_runs_on_it(self):
        app = self.instance(transcribe_provider="groq",
                            meeting_transcribe_provider="openrouter")
        with mock.patch.object(dikte.ggml.whisper, "stop") as stop:
            app._apply_local()
        stop.assert_called_once_with(wait=False)

    def test_a_serve_that_fails_does_not_stop_the_recording(self):
        """The warmup is a guess about the future, so its failure is not
        the recording's: the models that load badly say so later, on the
        request that needed them, where the user can act on it."""
        app = self.instance(cleanup_provider="local")
        whisper = self.Server(error=ggml.LocalError("no binary"))
        llm = self.Server()
        self.begin("start", app, whisper, llm)
        self.assertEqual(app.runs.state, dikte.RECORDING)
        self.assertTrue(app.recorder.start.called)
        self.assertEqual(llm.served, 1)

    def test_a_recorder_that_would_not_start_warms_nothing(self):
        app = self.instance(cleanup_provider="local", recorder_active=False)
        whisper, llm = self.Server(), self.Server()
        self.begin("start", app, whisper, llm)
        self.assertEqual(whisper.served, 0)
        self.assertEqual(llm.served, 0)


class HandsFreeStopping(DikteTest):
    """A recording that ends itself when the silence says it is over.

    The second keypress is the one thing every other dictation tool had
    that this one did not: their users press once, talk, and the tool
    stops on its own. Here the recording watches the level the meter
    already pushes, and once the user has spoken and then gone quiet for
    the gap they chose, it takes the same road the keypress would have.
    """

    def instance(self, **settings):
        settings.setdefault("transcribe_provider", "groq")   # nothing to warm
        app = built(self.config(**settings))
        app.recorder.start.return_value = True
        # The clock is the test's to set.
        app.elapsed = mock.Mock()
        app.elapsed.elapsed.return_value = 0.0
        return app

    def heard(self, app, seconds, level):
        """One level sample at seconds into the recording, as _on_level gets it."""
        app.elapsed.elapsed.return_value = seconds * 1000.0
        app._on_level(level)

    def tick(self, app, seconds):
        app.elapsed.elapsed.return_value = seconds * 1000.0
        app._tick()

    def dictated(self, app):
        """Two seconds of quiet, one of speech, then the room goes quiet."""
        for step in range(20):
            self.heard(app, step * 0.1, 0.0005)
        for step in range(20, 30):
            self.heard(app, step * 0.1, 0.2)
        return 3.0   # when the last word ended

    def test_the_recording_ends_itself_once_the_user_has_gone_quiet(self):
        app = self.instance(vad_stop_seconds=1.0)
        app.start()
        speech_ended = self.dictated(app)
        self.tick(app, speech_ended + 0.5)
        self.assertEqual(app.runs.state, dikte.RECORDING)
        self.assertFalse(app.recorder.stop.called)
        self.tick(app, speech_ended + 1.5)
        self.assertEqual(app.runs.state, dikte.BUSY)
        self.assertTrue(app.recorder.stop.called)

    def test_with_the_setting_at_zero_nothing_stops_early(self):
        app = self.instance()
        app.start()
        speech_ended = self.dictated(app)
        self.tick(app, speech_ended + 120.0)
        self.assertEqual(app.runs.state, dikte.RECORDING)
        self.assertFalse(app.recorder.stop.called)

    def test_the_agent_recording_ends_itself_the_same_way(self):
        app = self.instance(vad_stop_seconds=1.0)
        app.start_ask()
        speech_ended = self.dictated(app)
        self.tick(app, speech_ended + 1.5)
        self.assertEqual(app.runs.ask_state, dikte.BUSY)
        self.assertTrue(app.recorder.stop.called)

    def test_the_longest_a_recording_may_be_ends_it_as_well(self):
        app = self.instance(max_seconds=30)
        app.start()
        self.tick(app, 29.0)
        self.assertEqual(app.runs.state, dikte.RECORDING)
        self.tick(app, 30.0)
        self.assertEqual(app.runs.state, dikte.BUSY)

    def test_a_meeting_is_not_ended_by_the_silence(self):
        """An hour of meeting is half somebody else talking, so the watch
        that ends a dictation on quiet has no business with one."""
        app = self.instance(vad_stop_seconds=1.0)
        app.runs.meeting_started("20260801-100000")
        app.meeting.meeting_elapsed = mock.Mock()
        app.meeting.meeting_elapsed.elapsed.return_value = 120.0 * 1000.0
        app.meeting._on_meeting_levels(0.2, 0.0005)
        app.meeting._meeting_tick()
        self.assertEqual(app.runs.meeting_state, dikte.M_RECORDING)
        self.assertFalse(app.meeting.meeting_recorder.stop.called)


class StoppingTheMinutes(DikteTest):
    """Writing the minutes up is the one job long enough to be called off.

    The abort plumbing has to reach the request the worker thread is blocked
    inside: an hour of transcript is minutes of a model thinking, and a stop
    that waits for the next step between calls is a stop that does nothing
    until the work it was meant to stop is already done.
    """

    def instance(self, state):
        app = built(self.config())
        if state == M_WORKING:
            app.runs.queue_minutes("20260801-100000", {"base": "20260801-100000"})
        return app

    def test_the_socket_verb_stops_the_pipeline(self):
        app = self.instance(dikte.M_IDLE)
        replies = []
        app.handle({"cmd": "meeting-work-cancel"}, replies.append)
        app.meeting.meetings.stop.assert_called_once_with()
        self.assertEqual(replies, [{"ok": True}])

    def test_stopping_ends_the_working_state(self):
        """A stopped run emits neither finished nor failed, so the state is
        settled by the stop itself rather than waited on."""
        app = self.instance(M_WORKING)
        waiter = mock.Mock()
        app.runs.waiters[(dikte.MEETING, 0)] = [waiter]
        app.handle({"cmd": "meeting-work-cancel"}, lambda *_: None)
        app.meeting.meetings.stop.assert_called_once_with()
        self.assertEqual(app.runs.meeting_state, dikte.M_IDLE)
        waiter.assert_called_once_with(
            {"ok": False, "cancelled": True, "error": "cancelled"})


class TheLateAnswerOfAStoppedRun(DikteTest):
    """What arrives after "Stop the minutes" was obeyed.

    The CLI providers cannot be interrupted, so their answer can come back
    minutes after the stop - by which time the waiting was called off, or a
    new meeting is already on. A finished or a failure that is not from the
    run the state machine is waiting on ends nothing and announces nothing,
    or it would clobber the new state and swear a stopped meeting was
    written up.
    """

    def instance(self, state, working_base="20260801-100000"):
        app = built(self.config())
        if state == M_WORKING:
            app.runs.queue_minutes(working_base, {"base": working_base})
        self.told = []
        app.runs.waiters[(dikte.MEETING, 0)] = [self.told.append]
        return app

    def test_a_finished_from_another_run_ends_nothing(self):
        """A new meeting was stopped and is being waited on while the
        called-off one's CLI is still thinking; the old answer must not end
        the new run's waiting."""
        app = self.instance(M_WORKING, working_base="20260802-090000")
        app.meeting._on_meeting_finished("20260801-100000", "Kickoff")
        self.assertEqual(app.runs.meeting_state, M_WORKING)
        self.assertFalse(app.overlay.show_done.called)
        self.assertFalse(app.tray.showMessage.called)
        self.assertEqual(self.told, [])

    def test_a_finished_that_arrives_after_the_waiting_was_called_off(self):
        app = self.instance(dikte.M_IDLE)
        app.meeting._on_meeting_finished("20260801-100000", "Kickoff")
        self.assertEqual(app.runs.meeting_state, dikte.M_IDLE)
        self.assertFalse(app.overlay.show_done.called)
        self.assertFalse(app.tray.showMessage.called)
        self.assertEqual(self.told, [])

    def test_a_failure_nobody_is_waiting_on_says_nothing(self):
        app = self.instance(dikte.M_IDLE)
        app.meeting._on_meeting_failed("20260801-100000", "the CLI died")
        self.assertEqual(app.runs.meeting_state, dikte.M_IDLE)
        self.assertFalse(app.overlay.show_error.called)
        self.assertFalse(app.tray.showMessage.called)
        self.assertEqual(self.told, [])

    def test_the_answer_of_the_run_being_waited_on_still_lands(self):
        app = self.instance(M_WORKING, working_base="20260801-100000")
        app.meeting._on_meeting_finished("20260801-100000", "Kickoff")
        self.assertEqual(app.runs.meeting_state, dikte.M_IDLE)
        app.overlay.show_done.assert_called_once()
        app.tray.showMessage.assert_called_once()
        self.assertEqual(len(self.told), 1)
        self.assertTrue(self.told[0]["ok"])
        self.assertEqual(self.told[0]["title"], "Kickoff")

    def test_the_failure_of_the_run_being_waited_on_still_lands(self):
        app = self.instance(M_WORKING, working_base="20260801-100000")
        app.meeting._on_meeting_failed("20260801-100000", "the CLI died")
        self.assertEqual(app.runs.meeting_state, dikte.M_IDLE)
        app.overlay.show_error.assert_called_once()
        self.assertEqual(self.told, [{"ok": False, "base": "20260801-100000",
                                      "error": "the CLI died"}])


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

    class FakeListener:
        """One whose `running` tells the truth about start and stop, which
        is what the retire's promise and the status line are both read off."""

        def __init__(self):
            self.running = False
            self.starts = 0
            self.triggered = mock.Mock()
            self.failed = mock.Mock()

        def start(self, shortcuts):
            self.running = True
            self.starts += 1

        def stop(self):
            self.running = False

    def instance(self, since_the_press, listener_required=False):
        """A Dikte whose listener saw the toggle key since_the_press ms
        ago, built on a desktop with or without a register of its own."""
        self.write_config({"evdev_hotkey": True})
        self.enterContext(mock.patch.object(
            dikte.hotkey, "listener_required", return_value=listener_required))
        app = built(cfg.Config(), evdev=self.FakeListener())
        timer = mock.Mock()
        timer.elapsed.return_value = since_the_press
        app.last_evdev = {"toggle": timer}
        return app

    def fire(self, app):
        """Run _external as the socket would deliver a toggle, with the
        toggle itself counted rather than done."""
        handled = []
        app._external("toggle", lambda: handled.append(True))
        return bool(handled)

    def test_a_desktop_register_catching_up_retires_the_listener(self):
        app = self.instance(since_the_press=10)
        self.assertFalse(self.fire(app))
        self.assertFalse(app.evdev.running)

    def test_nothing_is_retired_where_the_listener_is_all_there_is(self):
        app = self.instance(since_the_press=10, listener_required=True)
        self.assertTrue(self.fire(app))
        self.assertTrue(app.evdev.running)

    def test_an_arrival_long_after_the_press_is_somebody_typing(self):
        app = self.instance(since_the_press=dikte.ECHO_MS + 1)
        self.assertTrue(self.fire(app))
        self.assertTrue(app.evdev.running)

    def test_an_echo_suspicion_turns_the_listener_off_without_writing(self):
        """The session keeps the fix: the setting in memory flips, so nothing
        downstream starts the listener again. The file on disk is untouched,
        which is what makes a wrong guess survivable."""
        app = self.instance(since_the_press=10)
        before = cfg.CONFIG_FILE.read_bytes()
        self.fire(app)
        self.assertFalse(app.evdev.running)
        self.assertIs(app.conf["evdev_hotkey"], False)
        self.assertEqual(cfg.CONFIG_FILE.read_bytes(), before)

    def test_the_retire_says_so_through_the_tray(self):
        app = self.instance(since_the_press=10)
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
        self.fire(self.instance(since_the_press=10))
        fresh = built(cfg.Config(), evdev=self.FakeListener())
        self.assertEqual(fresh.evdev.starts, 1)
        self.assertTrue(fresh.evdev.running)

    def test_a_reload_after_a_retire_keeps_the_listener_off(self):
        """A `dikte config set` in the middle of a session reloads the
        file, where the retire wrote nothing and the setting is still on.
        Reading it back started the listener again, which is the one thing
        the tray message promised would not happen until a restart."""
        app = self.instance(since_the_press=10)
        self.assertEqual(app.evdev.starts, 1)
        self.fire(app)
        self.assertFalse(app.evdev.running)
        app.reload_settings()
        self.assertEqual(app.evdev.starts, 1,
                         "the reload started the listener again")
        self.assertFalse(app.evdev.running)
        self.assertIs(app.status()["listener"], False)

    def pressed(self, name):
        """A Dikte whose listener saw `name`'s key a moment ago, with the
        machines behind that verb taken out of the way."""
        app = self.instance(since_the_press=10)
        app.last_evdev = {name: app.last_evdev["toggle"]}
        return app

    def test_the_socket_s_cancel_pause_and_meeting_are_checked_for_an_echo(self):
        for cmd, name in (("cancel", "cancel"), ("pause", "pause"),
                          ("meeting", "meeting")):
            with self.subTest(cmd=cmd):
                app = self.pressed(name)
                with mock.patch.object(app.meeting, "toggle_meeting") as toggled, \
                        mock.patch.object(app, "cancel") as cancelled, \
                        mock.patch.object(app, "toggle_pause") as paused:
                    app.handle({"cmd": cmd}, lambda payload: None)
                toggled.assert_not_called()
                cancelled.assert_not_called()
                paused.assert_not_called()
                self.assertFalse(app.evdev.running)

    def test_the_window_s_cancel_pause_and_meeting_are_never_an_echo(self):
        """The home window and the tray call the actions themselves: a
        click right behind the key is the user, never the desktop catching
        up, and must not cost them the listener."""
        for method, name in (("cancel", "cancel"), ("toggle_pause", "pause"),
                             ("toggle_meeting", "meeting")):
            with self.subTest(method=method):
                app = self.pressed(name)
                with mock.patch.object(app.meeting, "toggle_meeting"):
                    getattr(app, method)()
                self.assertTrue(app.evdev.running)


class TheMeetingController(DikteTest):
    """The meetings and Teams are a controller of their own: built with
    the application on the meeting parts, wired to them, reached through
    the entry points the socket, the tray and the home window use, and
    taken down at the quit in its place among the rest."""

    def test_the_application_builds_it_on_the_meeting_parts(self):
        parts = fake_parts()
        app = dikte.Dikte(QApplication.instance() or QApplication([]),
                          self.config(), parts)
        self.assertIsInstance(app.meeting, meetingcontrol.MeetingController)
        self.assertIs(app.meeting.app, app)
        self.assertIs(app.meeting.meeting_recorder, parts.meeting_recorder)
        self.assertIs(app.meeting.meetings, parts.meetings)
        self.assertIs(app.meeting.teams, parts.teams)
        self.assertIs(app.meeting.teams_card, parts.teams_card)

    def test_the_meeting_parts_are_wired_to_the_controller(self):
        app = built(self.config())
        controller = app.meeting

        def slots(part, signal):
            return [call.args[0] for call in getattr(part, signal).connect.call_args_list]

        recorder, meetings = controller.meeting_recorder, controller.meetings
        watcher, card = controller.teams, controller.teams_card
        self.assertEqual(slots(recorder, "levels"), [controller._on_meeting_levels])
        self.assertEqual(slots(recorder, "stopped"), [controller._on_meeting_recorded])
        self.assertEqual(slots(recorder, "died"), [controller._on_meeting_died])
        self.assertEqual(slots(recorder, "warned"), [controller._on_meeting_warning])
        self.assertEqual(slots(recorder, "failed"), [controller._on_meeting_error])
        self.assertEqual(slots(recorder, "settled"),
                         [controller._on_meeting_recorder_settled])
        # The tray hears a step before the bus does, as it always has.
        self.assertEqual(slots(meetings, "progress"),
                         [controller._on_meeting_progress,
                          controller._announce_meeting_progress])
        self.assertEqual(slots(meetings, "finished"),
                         [controller._on_meeting_finished,
                          controller._announce_meeting_finished])
        self.assertEqual(slots(meetings, "failed"),
                         [controller._on_meeting_failed,
                          controller._announce_meeting_failed])
        self.assertEqual(slots(watcher, "asked"), [controller._on_teams_asked])
        self.assertEqual(slots(watcher, "withdrawn"), [card.withdraw])
        self.assertEqual(slots(watcher, "start_requested"), [controller._on_teams_start])
        self.assertEqual(slots(watcher, "stop_requested"), [controller._on_teams_stop])
        self.assertEqual(slots(watcher, "mute_changed"), [controller._on_teams_mute])
        self.assertEqual(slots(watcher, "limited"), [controller._on_teams_limited])
        self.assertEqual(slots(watcher, "busy"), [controller._on_teams_busy])
        self.assertEqual(slots(card, "cancel_clicked"), [controller._on_card_cancel])
        slots(card, "record_clicked")[0]()
        slots(card, "skip_clicked")[0]()
        self.assertEqual(watcher.answer.call_args_list,
                         [mock.call(True), mock.call(False)])

    def test_a_meeting_left_queued_is_written_up_at_startup(self):
        row = {"base": "20261105-090000", "ts": "t", "title": "", "duration": 1.0,
               "status": "recorded", "queued": True}
        cfg.save_meeting(row)
        app = built(self.config(), meetings=mock.Mock(busy=False))
        app.meeting.meetings.run.assert_called_once()
        self.assertEqual(app.meeting.meetings.run.call_args.args[0]["base"],
                         row["base"])

    def test_the_public_entry_points_hand_over_to_the_controller(self):
        app = built(self.config())
        extra = {"subject": "Budget"}
        for name, args, kwargs, handed in (
                ("toggle_meeting", (), {}, mock.call()),
                ("start_meeting", (), {},
                 mock.call(None, None, source="manual", extra=None)),
                ("start_meeting", ("Headset", "Speakers"),
                 {"source": "teams", "extra": extra},
                 mock.call("Headset", "Speakers", source="teams", extra=extra)),
                ("stop_meeting", (), {}, mock.call()),
                ("cancel_meeting", (), {}, mock.call()),
                ("cancel_meeting_work", (), {}, mock.call()),
                ("acknowledge_meeting_warning", (), {}, mock.call())):
            with self.subTest(name=name, args=args):
                with mock.patch.object(app.meeting, name,
                                       return_value="what it said") as reached:
                    said = getattr(app, name)(*args, **kwargs)
                self.assertEqual(reached.call_args_list, [handed])
                if name in ("toggle_meeting", "start_meeting"):
                    # The socket's request reads its error off these two.
                    self.assertEqual(said, "what it said")

    def test_the_tray_s_meeting_actions_reach_the_controller(self):
        app = built(self.config())
        for action, name in ((app.meeting_action, "toggle_meeting"),
                             (app.meeting_cancel_action, "cancel_meeting"),
                             (app.meeting_work_cancel_action, "cancel_meeting_work")):
            with self.subTest(name=name), \
                    mock.patch.object(app.meeting, name) as reached:
                action.setEnabled(True)
                action.trigger()
            reached.assert_called_once_with()

    def test_the_quit_takes_the_meeting_down_in_this_order(self):
        """Teams let go of first, then a write-up in flight; the windows'
        file jobs; the dictation after that; then the meeting's recorder
        stopped, waited for and its file claimed and indexed; the card and
        the alert; and the overlays last."""
        app = built(self.config())
        controller = app.meeting
        order = []

        def note(what, result=None):
            return lambda *args, **kwargs: order.append(what) or result

        app.home = mock.Mock()
        app.home.stop_work.side_effect = note("home jobs")
        app.home.hide.side_effect = note("home hidden")
        app.settings_window = mock.Mock()
        app.settings_window.file.stop.side_effect = note("settings job")
        app.overlay = mock.Mock()
        app.overlay.dismiss.side_effect = note("overlay")
        app.ask_overlay = mock.Mock()
        app.ask_overlay.dismiss.side_effect = note("ask overlay")

        controller.teams.shutdown.side_effect = note("teams")
        controller.meetings.busy = True
        controller.meetings.stop.side_effect = note("minutes")
        self.assertTrue(app.runs.try_start(DICTATION, lambda: True))
        app.recorder.stop.side_effect = note("dictation")
        app.runs.meeting_started("20261105-100000")
        controller.meeting_recorder.stop.side_effect = note("meeting stopped")
        controller.meeting_recorder.wait_finished.side_effect = (
            lambda timeout: order.append(("waited", timeout)) or True)
        controller.meeting_recorder.take_landed.side_effect = note(
            "landed", ("20261105-100000.wav", 2.0))
        controller.teams_card.hide.side_effect = note("card")
        controller._meeting_alert = mock.Mock()
        controller._meeting_alert.close.side_effect = note("alert")
        with mock.patch.object(dikte.ggml, "stop_all"), \
                mock.patch.object(cfg, "save_meeting", side_effect=note("indexed")), \
                mock.patch.object(meeting, "release_base", side_effect=note("released")), \
                contextlib.redirect_stderr(io.StringIO()):
            app.shutdown()
        self.assertEqual(order, ["teams", "minutes", "home jobs", "home hidden",
                                 "settings job", "dictation", "meeting stopped",
                                 ("waited", 8), "landed", "indexed", "released",
                                 "card", "alert", "overlay", "ask overlay"])


class ErrorsOfTheOtherMachines(DikteTest):
    """A failure of the meeting recorder or of the shortcut listener is
    reported where a dictation's is - and used to be handled as one: the
    dictation machine was set to idle and its waiting request told the
    meeting's error, while the dictation's own run went on underneath.
    On Windows every Save re-registers the shortcuts, and a combination
    another program holds reaches the listener's `failed` mid-dictation.
    """

    def instance(self):
        app = built(self.config())
        app.runs.state = dikte.BUSY
        app.runs.meeting_started("20260801-100000")
        self.dictation_told, self.meeting_told = [], []
        app.runs.waiters = {(dikte.DICTATION, 0): [self.dictation_told.append],
                            (dikte.MEETING, app.runs.current[dikte.MEETING]):
                                [self.meeting_told.append]}
        app.overlay.state = "meeting"
        return app

    def test_a_meeting_recorder_that_failed_leaves_the_dictation_alone(self):
        app = self.instance()
        with mock.patch.object(dikte.Dikte, "_report") as report:
            app.meeting._on_meeting_error("the sound device went away")
        self.assertEqual(app.runs.state, dikte.BUSY)
        self.assertEqual(app.runs.meeting_state, dikte.M_IDLE)
        self.assertEqual(self.dictation_told, [])
        self.assertEqual(len(self.meeting_told), 1)
        self.assertFalse(self.meeting_told[0]["ok"])
        report.assert_not_called()
        self.assertEqual(app.tray.showMessage.call_args.args[1],
                         "the sound device went away")

    def test_a_listener_that_failed_leaves_the_dictation_alone(self):
        app = self.instance()
        with mock.patch.object(dikte.Dikte, "_report") as report:
            app._on_listener_error("another program holds Ctrl+Space")
        self.assertEqual(app.runs.state, dikte.BUSY)
        self.assertEqual(self.dictation_told, [])
        report.assert_called_once_with("another program holds Ctrl+Space",
                                       app.overlay)

    def test_a_microphone_that_failed_belongs_to_whoever_asked(self):
        """The recorder's own failure is the one that ends a dictation:
        said on the dictation's indicator, and told to its request."""
        app = built(self.config(transcribe_provider="groq"))
        app.recorder.start.return_value = True
        replies = []
        app.handle({"cmd": "ask", "wait": True}, replies.append)
        with mock.patch.object(dikte.Dikte, "_report") as report:
            app._on_recorder_error("Could not start recording: gone")
        self.assertEqual(app.runs.ask_state, dikte.IDLE)
        self.assertIsNone(app.runs.recorder_owner)
        report.assert_called_once_with("Could not start recording: gone",
                                       app.ask_overlay)
        self.assertEqual(replies, [{"ok": False,
                                    "error": "Could not start recording: gone"}])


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



class StatusSaysWhichDikte(DikteTest):
    def test_the_version_is_in_the_status(self):
        """A `dikte status` from a newer CLI at an older instance had only
        a missing field to go on; the instance says which dikte it is."""
        app = built(self.config())
        self.assertEqual(app.status()["version"], hub.VERSION)

    def test_the_status_says_what_every_machine_is_doing(self):
        app = built(self.config(assistant_provider="codex",
                                transcribe_provider="groq"))
        app.recorder.start.return_value = True
        app.start()
        app.runs.queue_minutes("20260801-100000", {"base": "20260801-100000"})
        app.runs.meeting_message = "Transcribing the meeting…"
        status = app.status()
        self.assertEqual(status["dictation"], "recording")
        self.assertEqual(status["ask"], "idle")
        self.assertEqual(status["meeting"], "working")
        self.assertEqual(status["meeting_message"], "Transcribing the meeting…")
        self.assertEqual(status["agent"], "Codex")


class TheTray(DikteTest):
    """What the icon and its menu say about the machines."""

    def instance(self):
        app = built(self.config(transcribe_provider="groq"))
        app.recorder.start.return_value = True
        return app

    def test_the_settings_entry_opens_the_window_whatever_the_signal_sends(self):
        """Qt hands a triggered signal's checked bool to the slot, and the
        menu entry once died on that False with a KeyError nobody saw but
        the log: the settings never opened from the tray again."""
        app = self.instance()
        app.settings_action.triggered.emit(True)
        self.assertIsNotNone(app.settings_window)
        self.assertTrue(app.settings_window.isVisible())
        app.settings_window.close()
        app.settings_action.triggered.emit(False)
        self.assertIsNotNone(app.settings_window)
        self.assertTrue(app.settings_window.isVisible())

    def test_open_settings_lands_on_the_tab_asked_for(self):
        app = self.instance()
        app.open_settings()
        window = app.settings_window
        for name, index in window.tab_index.items():
            with self.subTest(tab=name):
                app.open_settings(tab=name)
                self.assertEqual(window.tabs.currentIndex(), index)
        # And the signal bools are not a tab: the window opens where it
        # was, which is what the guard is for.
        current = window.tabs.currentIndex()
        app.open_settings(False)
        self.assertIsNotNone(app.settings_window)
        self.assertEqual(window.tabs.currentIndex(), current)

    def test_the_socket_s_settings_verb_opens_the_window(self):
        app = self.instance()
        replies = []
        app.handle({"cmd": "settings"}, replies.append)
        self.assertEqual(replies, [{"ok": True}])
        self.assertIsNotNone(app.settings_window)

    def test_a_dictation_takes_the_icon_and_the_agent_s_start_is_blocked(self):
        app = self.instance()
        app.start()
        self.assertFalse(app.ask_action.isEnabled(),
                         "the agent could be started on a held microphone")
        self.assertTrue(app.cancel_action.isEnabled())
        self.assertEqual(app.toggle_action.text(), "Stop and transcribe")
        app.tray.setToolTip.assert_called_with("Dikte: recording")

    def loaded(self, whisper=False, llm=False, unloads=True):
        for name, running in (("whisper", whisper), ("llm", llm)):
            self.patch_attr(ggml, name, mock.Mock(
                running=running, unload=mock.Mock(return_value=unloads)))

    def test_the_menu_offers_to_give_a_loaded_model_s_memory_back(self):
        """A local model holds its memory whether or not anything is using
        it, so the menu says which are loaded and offers to give it back."""
        app = self.instance()
        self.loaded()
        app._refresh_tray()
        self.assertEqual(app.unload_action.text(), t("No model loaded"))
        self.assertFalse(app.unload_action.isEnabled())
        self.loaded(whisper=True)
        app._refresh_tray()
        self.assertEqual(app.unload_action.text(), t("Unload the model"))
        self.assertTrue(app.unload_action.isEnabled())
        self.loaded(whisper=True, llm=True)
        app._refresh_tray()
        self.assertEqual(app.unload_action.text(), t("Unload the models"))

    def test_unloading_by_hand_asks_each_server_and_says_when_one_is_busy(self):
        app = self.instance()
        self.loaded(whisper=True, llm=True)
        app.unload_models()
        ggml.whisper.unload.assert_called_once_with()
        ggml.llm.unload.assert_called_once_with()
        self.assertFalse(app.tray.showMessage.called)
        self.loaded(whisper=True, unloads=False)
        app.unload_models()
        self.assertTrue(app.tray.showMessage.called)

    def test_a_meeting_speaks_last(self):
        """It runs for an hour and then works for minutes, so it would
        otherwise own the icon for most of the day."""
        app = self.instance()
        app.runs.meeting_started("20260907-100000")
        app.tray.setToolTip.assert_called_with("Dikte: in a meeting")
        app.start()
        app.tray.setToolTip.assert_called_with("Dikte: recording")
        self.assertTrue(app.meeting_cancel_action.isEnabled())

    def test_the_agent_thinking_leaves_dictation_free(self):
        app = self.instance()
        app.start_ask()
        app.stop_ask()
        app._on_recorded("asked.wav", 2.0, [])
        self.assertTrue(app.toggle_action.isEnabled())
        self.assertTrue(app.ask_cancel_action.isEnabled())
        self.assertFalse(app.reset_action.isEnabled())
        app.tray.setToolTip.assert_called_with("Dikte: talking to Claude")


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
        app = built(self.config(), recorder=recorder)
        app.runs.state = dikte.BUSY
        return app, proc, results

    def test_the_wav_is_on_disk_when_shutdown_returns(self):
        app, proc, results = self.mid_stop()
        self.assertTrue(app.recorder._finisher.is_alive())
        # The recorder is let go only once the quit is already under way -
        # not before it, or there would be nothing left for the quit to
        # have to wait out.
        threading.Timer(0.2, proc.released.set).start()
        with mock.patch.object(dikte.ggml, "stop_all"):
            app.shutdown()
        self.assertFalse(app.recorder._finisher.is_alive())
        QApplication.instance().processEvents()
        self.assertEqual(len(results), 1)
        self.addCleanup(os.unlink, results[0][0])
        self.assertTrue(os.path.exists(results[0][0]))
        self.assertTrue(app.runs.quitting)

    def test_the_wav_that_landed_unheard_is_kept_and_named(self):
        """Nobody takes the file off the recorder's hands once the loop its
        announcement was queued for is gone: waiting it out put it on disk
        under a scratch name, and the startup sweep took it a day later.
        The quit keeps it, the way it keeps a live run's."""
        app, proc, results = self.mid_stop()
        app.runs.recorder_owner = dikte.DICTATION
        threading.Timer(0.2, proc.released.set).start()
        with mock.patch.object(dikte.ggml, "stop_all"), \
                contextlib.redirect_stderr(io.StringIO()):
            app.shutdown()
        app.pipeline.keep_recording.assert_called_once()
        landed = app.pipeline.keep_recording.call_args.args[0]
        self.addCleanup(lambda: os.path.exists(landed) and os.unlink(landed))
        self.assertTrue(os.path.exists(landed))

    def test_a_recording_in_progress_is_stopped_and_kept(self):
        """Quit, a restart or the end of the session in the middle of a
        dictation: what was said so far is a recording like any other, and
        it is kept and named rather than thrown away."""
        from tests.test_audio import SlowToLeaveProcess
        proc = SlowToLeaveProcess(tone(1.0))
        recorder = audio.Recorder()
        self.patch_attr(audio, "recording_command",
                        lambda target="": ["a-recorder"])
        with mock.patch.object(subprocess, "Popen", return_value=proc):
            recorder.start()
        recorder._thread.join(timeout=5)
        app = built(self.config(), recorder=recorder)
        self.assertTrue(app.runs.try_start(dikte.DICTATION, lambda: True))
        threading.Timer(0.2, proc.released.set).start()
        with mock.patch.object(dikte.ggml, "stop_all"), \
                contextlib.redirect_stderr(io.StringIO()):
            app.shutdown()
        app.pipeline.keep_recording.assert_called_once()
        landed = app.pipeline.keep_recording.call_args.args[0]
        self.addCleanup(lambda: os.path.exists(landed) and os.unlink(landed))
        self.assertTrue(os.path.exists(landed))


class QuittingDuringAMeeting(DikteTest):
    def test_shutdown_waits_for_closed_wav_and_indexes_it(self):
        from tests.test_audio import SlowToLeaveProcess
        from tests.support import stereo, tone

        proc = SlowToLeaveProcess(stereo(tone(1.0), tone(1.0)))
        recorder = audio.MeetingRecorder()
        base = meeting.new_base()
        _, wav_path = cfg.meeting_paths(base)
        with contextlib.ExitStack() as stack:
            if sys.platform == "win32":
                stack.enter_context(mock.patch.object(
                    audio, "_open_capture_windows", return_value=proc))
            else:
                stack.enter_context(mock.patch.object(audio.shutil, "which",
                                                      return_value="ffmpeg"))
                stack.enter_context(mock.patch.object(
                    subprocess, "Popen", return_value=proc))
            self.assertTrue(recorder.start(str(wav_path), "mic", "speakers"))
            recorder._thread.join(timeout=5)
            app = built(self.config(), meeting_recorder=recorder)
            app.runs.meeting_started(base)
            release = threading.Timer(0.2, proc.released.set)
            release.start()
            with mock.patch.object(dikte.ggml, "stop_all"):
                app.shutdown()
            release.join(timeout=5)
        self.assertTrue(wav_path.exists())
        self.assertEqual([row["base"] for row in cfg.read_meetings()], [base])
        self.assertFalse(cfg.meeting_claim_path(base).exists())

    def test_cancel_then_shutdown_waits_and_discards_audio(self):
        from tests.test_audio import SlowToLeaveProcess
        from tests.support import stereo, tone

        proc = SlowToLeaveProcess(stereo(tone(1.0), tone(1.0)))
        recorder = audio.MeetingRecorder()
        base = meeting.new_base()
        _, wav_path = cfg.meeting_paths(base)
        with contextlib.ExitStack() as stack:
            if sys.platform == "win32":
                stack.enter_context(mock.patch.object(
                    audio, "_open_capture_windows", return_value=proc))
            else:
                stack.enter_context(mock.patch.object(audio.shutil, "which",
                                                      return_value="ffmpeg"))
                stack.enter_context(mock.patch.object(
                    subprocess, "Popen", return_value=proc))
            self.assertTrue(recorder.start(str(wav_path), "mic", "speakers"))
            recorder._thread.join(timeout=5)
            app = built(self.config(), meeting_recorder=recorder)
            app.runs.meeting_started(base)
            app.cancel_meeting()
            self.assertTrue(recorder._finisher.is_alive())
            release = threading.Timer(0.2, proc.released.set)
            release.start()
            with mock.patch.object(dikte.ggml, "stop_all"):
                app.shutdown()
            release.join(timeout=5)
        self.assertFalse(recorder._finisher.is_alive())
        self.assertFalse(wav_path.exists())
        self.assertFalse(wav_path.with_suffix(".wav.tmp").exists())
        self.assertFalse(any(row["base"] == base for row in cfg.read_meetings()))
        self.assertFalse(cfg.meeting_claim_path(base).exists())

    def test_cancel_completion_releases_claim_on_qt_thread(self):
        from tests.test_audio import FakeProcess
        from tests.support import stereo, tone

        proc = FakeProcess(stereo(tone(1.0), tone(1.0)))
        recorder = audio.MeetingRecorder()
        base = meeting.new_base()
        _, wav_path = cfg.meeting_paths(base)
        with contextlib.ExitStack() as stack:
            if sys.platform == "win32":
                stack.enter_context(mock.patch.object(
                    audio, "_open_capture_windows", return_value=proc))
            else:
                stack.enter_context(mock.patch.object(audio.shutil, "which",
                                                      return_value="ffmpeg"))
                stack.enter_context(mock.patch.object(
                    subprocess, "Popen", return_value=proc))
            self.assertTrue(recorder.start(str(wav_path), "mic", "speakers"))
            recorder._thread.join(timeout=5)
            app = built(self.config(), meeting_recorder=recorder)
            app.runs.meeting_started(base)
            app.cancel_meeting()
            self.assertTrue(recorder.wait_finished(timeout=5))
            QApplication.instance().processEvents()
        self.assertFalse(cfg.meeting_claim_path(base).exists())
        self.assertFalse(wav_path.exists())


class AStopHeardAfterTheQuit(DikteTest):
    """A stop's announcement delivered once the quit has run - should the
    loop turn once more after it. Nothing is started past the quit; a
    recording the quit did not keep is kept, and one it already moved is
    not named twice."""

    def test_it_starts_nothing_and_is_kept(self):
        app = built(self.config())
        app.start()
        app.stop()
        app.runs.quitting = True
        wav = self.path("late.wav")
        wav.write_bytes(b"late")
        with contextlib.redirect_stderr(io.StringIO()):
            app._on_recorded(str(wav), 1.0, [0.1])
        app.pipeline.run.assert_not_called()
        app.pipeline.keep_recording.assert_called_once_with(str(wav))

    def test_one_the_quit_already_moved_is_not_kept_again(self):
        app = built(self.config())
        app.start()
        app.stop()
        app.runs.quitting = True
        with contextlib.redirect_stderr(io.StringIO()):
            app._on_recorded(str(self.path("moved-already.wav")), 1.0, [0.1])
        app.pipeline.run.assert_not_called()
        app.pipeline.keep_recording.assert_not_called()


class QuittingWithDictationsInThePipeline(DikteTest):
    """A dictation handed to the pipeline is the pipeline's until its words
    reach the history. A quit in that time - seconds after speaking, or with
    dictations queued behind a slow cleanup - used to leave its recording
    in the temp directory, named to nobody, for the sweep to take a day
    later."""

    def test_what_the_pipeline_had_not_finished_is_kept_and_named(self):
        conf = self.config()
        pipeline = worker.Pipeline(conf)
        gate, started = threading.Event(), threading.Event()

        def work(*args, **kwargs):
            started.set()
            gate.wait(5)

        pipeline._work = work
        first = self.path("first.wav")
        second = self.path("second.wav")
        first.write_bytes(b"one")
        second.write_bytes(b"two")
        pipeline.run(str(first), 1.0)
        self.assertTrue(started.wait(5))
        pipeline.run(str(second), 1.0)
        app = built(conf, pipeline=pipeline)
        heard = io.StringIO()
        with mock.patch.object(dikte.ggml, "stop_all"), \
                contextlib.redirect_stderr(heard):
            app.shutdown()
        gate.set()
        pipeline._thread.join(timeout=5)
        kept = sorted(p.read_bytes() for p in cfg.RECORDINGS_DIR.glob("*.wav"))
        self.assertEqual(kept, [b"one", b"two"])
        self.assertEqual(heard.getvalue().count("the recording is kept"), 2)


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



class AWaiterWhoseTerminalHungUp(DikteTest):
    """A `--wait` request whose terminal closed before its run was over.

    The socket is freed the moment it hangs up (disconnected, then
    deleteLater), and the reply kept for it among the waiters is then a
    reply to nobody. It raised a RuntimeError out of settle(), which had
    already taken the whole list: whoever else was waiting on the same run
    was never answered, and their terminal waited for good.
    """

    def test_the_others_waiting_on_the_run_are_still_answered(self):
        gone = QLocalSocket()
        heard = []
        runs = RunState()
        runs.waiters[(DICTATION, 0)] = [dikte.replier(gone), heard.append]
        sip.delete(gone)
        runs.settle(DICTATION, {"ok": True, "state": "idle"})
        self.assertEqual(heard, [{"ok": True, "state": "idle"}])
        self.assertEqual(runs.waiters, {})


class Subscribing(DikteTest):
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
        app = built(self.config(transcribe_provider="groq"))
        for conn in conns:
            app.bus.add(conn)
        return app

    def dispatch(self, app, conn, request):
        """The wiring run_app gives one connection, with the reply it gives."""
        app.handle(request, dikte.replier(conn), lambda: app.bus.add(conn))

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
        app.handle({"cmd": "subscribe"}, replies.append)
        self.assertEqual(replies,
                         [{"ok": False, "error": "unknown command: subscribe"}])

    def test_a_verb_that_is_not_subscribing_is_answered_once_and_let_go(self):
        """The pin on the one-shot flow: nothing about the new request
        changes what every other verb has always gotten."""
        conn = self.Conn()
        app = self.instance()
        self.dispatch(app, conn, {"cmd": "meeting-work-cancel"})
        app.meeting.meetings.stop.assert_called_once_with()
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
        worker_thread = threading.Thread(
            target=lambda: bus.announce({"event": "stage", "mode": "dictation",
                                         "message": "Transcribing…"}))
        worker_thread.start()
        worker_thread.join(timeout=5)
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
        """Every move the machines make goes out as it is made, with the
        machine that made it."""
        conn = self.Conn()
        app = self.instance(conn)
        app.recorder.start.return_value = True
        app.start()
        app.stop()
        app.runs.meeting_started("20260907-100000")
        app.runs.stop_meeting()
        self.assertEqual(self.heard(conn), [
            {"event": "state", "kind": "dictation", "state": "recording"},
            {"event": "state", "kind": "dictation", "state": "busy"},
            {"event": "state", "kind": "meeting", "state": "recording"},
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
        app.meeting._announce_meeting_progress("20260901-120000",
                                       "Transcribing the meeting…")
        app.meeting._announce_meeting_finished("20260901-120000", "Kickoff")
        app.meeting._announce_meeting_failed("20260901-120000", "the CLI died")
        self.assertEqual(self.heard(conn), [
            {"event": "meeting", "phase": "progress",
             "base": "20260901-120000",
             "message": "Transcribing the meeting…"},
            {"event": "meeting", "phase": "finished",
             "base": "20260901-120000", "title": "Kickoff"},
            {"event": "meeting", "phase": "failed",
             "base": "20260901-120000", "error": "the CLI died"},
        ])


class ACommandCalledOffInItsStopGap(DikteTest):
    """Cancelled between its stop and its audio landing: what lands is
    thrown away under the keep-audio policy, at a quit as anywhere else,
    and not kept as a run the quit could not finish."""

    def gap_cancelled(self):
        app = built(self.config())
        app.start()
        app.stop()
        app._on_recorded("dictation.wav", 1.0, [0.1])    # a dictation in the pipeline
        app.start_ask()
        app.stop_ask()
        app.cancel_ask()                                  # in the stop gap
        wav = self.path("called-off.wav")
        wav.write_bytes(b"RIFF")
        return app, str(wav)

    def test_the_quit_throws_it_away(self):
        app, wav = self.gap_cancelled()
        app.recorder.take_landed.return_value = wav
        with mock.patch.object(dikte.ggml, "stop_all"), \
                contextlib.redirect_stderr(io.StringIO()):
            app.shutdown()
        app.ask_pipeline.discard_recording.assert_called_once_with(wav)
        app.ask_pipeline.keep_recording.assert_not_called()

    def test_so_does_its_announcement_heard_after_the_quit(self):
        app, wav = self.gap_cancelled()
        app.runs.quitting = True
        with contextlib.redirect_stderr(io.StringIO()):
            app._on_recorded(wav, 1.0, [0.1])
        app.ask_pipeline.discard_recording.assert_called_once_with(wav)
        app.ask_pipeline.keep_recording.assert_not_called()


class ARequestThatDoesNothing(DikteTest):
    """A terminal's --no-paste belongs to the run the request starts or
    stops. A request that starts and stops nothing - a stop with nothing
    recording, a command while the agent is busy - leaves no choice behind
    for the next run started by key."""

    def test_a_stop_with_nothing_recording(self):
        app = built(self.config())
        app._dictation_request("stop", {"paste": False}, lambda payload: None)
        self.assertNotIn(dikte.DICTATION, app.runs.paste_override)

    def test_a_command_while_the_agent_is_busy(self):
        app = built(self.config())
        app.start_ask()
        app.stop_ask()
        app._on_recorded("asked.wav", 1.0, [0.1])       # the agent at work
        app._ask_request({"paste": False}, lambda payload: None)
        self.assertNotIn(dikte.ASK, app.runs.paste_override)

    def test_a_timed_start_that_was_refused_times_nothing(self):
        """`record --seconds N` while a dictation by key is going: the start
        is refused, and its timer used to stop the user's own recording N
        seconds later."""
        app = built(self.config())
        app.start()                                    # by key
        with mock.patch.object(dikte.QTimer, "singleShot") as timer:
            app._dictation_request("start", {"seconds": 5}, lambda payload: None)
        timer.assert_not_called()

    def test_a_request_that_stops_a_run_keeps_its_choice(self):
        app = built(self.config())
        app.start()
        app._dictation_request("stop", {"paste": False}, lambda payload: None)
        owner, wants_paste = app.runs.recorded()
        self.assertIs(wants_paste, False)


class SelectionAssist(DikteTest):
    """The key that asks about the selected text: read the selection, record
    the instruction, and show what comes back in a window that pastes
    nothing on its own."""

    def instance(self, **settings):
        app = built(self.config(**settings))
        self.enterContext(mock.patch.object(dikte.Dikte, "_prewarm_for_recording"))
        self.enterContext(mock.patch.object(dikte.selection, "supported",
                                            return_value=True))
        self.enterContext(mock.patch.object(dikte.focus, "foreground_window",
                                            return_value=4242))
        self.grab = self.enterContext(mock.patch.object(
            dikte.selection, "Grab",
            return_value=StillGrab(dikte.selection.Selection("merhaba", "read"))))
        self.no_grab = self.enterContext(mock.patch.object(
            dikte.selection, "NoGrab",
            return_value=StillGrab(dikte.selection.Selection("", "not read"))))
        self.addCleanup(lambda: app.answer_window and app.answer_window.close())
        return app

    def press(self, app):
        app.last_toggle.invalidate()
        app._on_evdev("assist")

    def test_the_key_does_nothing_while_the_feature_is_off(self):
        app = self.instance(selection_assist=False)
        self.press(app)
        self.assertEqual(app.runs.ask_state, dikte.IDLE)
        self.grab.assert_not_called()

    def test_the_key_does_nothing_where_the_selection_cannot_be_read(self):
        app = self.instance(selection_assist=True)
        with mock.patch.object(dikte.selection, "supported", return_value=False):
            self.press(app)
        self.assertEqual(app.runs.ask_state, dikte.IDLE)
        self.grab.assert_not_called()

    def test_the_key_reads_the_selection_then_records_the_instruction(self):
        app = self.instance(selection_assist=True)
        self.press(app)
        self.grab.assert_called_once_with()
        self.assertEqual(app.runs.ask_state, dikte.RECORDING)
        self.assertEqual(app._assist.hwnd, 4242)
        app.ask_overlay.show_recording.assert_called_once_with(asking=True)

    def test_the_key_presses_nothing_while_the_last_audio_is_on_its_way(self):
        """Right after a dictation's stop the microphone is not free yet, so
        the start would be turned down: no copy is pressed for it either."""
        app = self.instance(selection_assist=True)
        app.runs.recorder_owner = dikte.DICTATION
        self.press(app)
        self.grab.assert_not_called()
        self.no_grab.assert_not_called()
        self.assertEqual(app.runs.ask_state, dikte.IDLE)

    def test_the_key_is_left_to_other_programs_while_the_feature_is_off(self):
        """A registered key is taken from every other program: while the
        feature is off it would do nothing here and nothing there either."""
        for on, bound in ((False, ""), (True, "Ctrl+Shift+J")):
            with self.subTest(on=on):
                app = self.instance(selection_assist=on, evdev_hotkey=True,
                                    selection_assist_shortcut="Ctrl+Shift+J")
                app._apply_settings()
                self.assertEqual(app.evdev.start.call_args.args[0]["assist"],
                                 bound)

    def test_codex_gets_no_grab_at_all(self):
        app = self.instance(selection_assist=True, assistant_provider="codex")
        self.press(app)
        self.grab.assert_not_called()
        self.no_grab.assert_called_once_with()

    def test_the_strip_says_what_was_read(self):
        app = self.instance(selection_assist=True)
        self.press(app)
        app._show_grab_note()
        app.ask_overlay.set_note.assert_called_with("Selected (7 characters): merhaba")

    def test_a_second_press_stops_the_recording(self):
        app = self.instance(selection_assist=True)
        self.press(app)
        self.press(app)
        self.assertEqual(app.runs.ask_state, dikte.BUSY)

    def test_the_grab_rides_along_with_the_recording_to_the_pipeline(self):
        app = self.instance(selection_assist=True)
        self.press(app)
        grab = app._assist.grab
        self.press(app)
        app._on_recorded("said.wav", 2.0, [])
        self.assertIs(app.ask_pipeline.run.call_args.kwargs["assist"], grab)

    def test_an_ordinary_command_after_a_selection_one_carries_no_grab(self):
        app = self.instance(selection_assist=True)
        self.press(app)
        app.cancel()
        app.last_toggle.invalidate()
        app._toggle_ask()
        app.last_toggle.invalidate()
        app._toggle_ask()
        app._on_recorded("said.wav", 2.0, [])
        self.assertIsNone(app.ask_pipeline.run.call_args.kwargs.get("assist"))

    def test_the_answer_opens_the_window_and_answers_the_waiter(self):
        app = self.instance(selection_assist=True)
        self.press(app)
        replies = []
        app.runs.waiters[dikte.ASK] = [replies.append]
        app._on_assist_finished("make it polite", dikte.selection.EDIT, "Hello",
                                "merhaba", "")
        self.assertTrue(app.answer_window.can_apply)
        self.assertEqual(app.answer_window.text(), "Hello")
        self.assertIsNone(app._assist)
        self.assertEqual(app.runs.ask_state, dikte.IDLE)

    def test_a_clipboard_that_did_not_go_back_is_said_in_the_window_too(self):
        """The strip that said it is gone by the time the answer comes."""
        app = self.instance(selection_assist=True)
        self.grab.return_value = StillGrab(
            dikte.selection.Selection("merhaba", "read", lost=True))
        self.press(app)
        app._on_assist_finished("make it polite", dikte.selection.EDIT, "Hello",
                                "merhaba", "")
        label = app.answer_window.selection.text()
        self.assertIn("merhaba", label)
        self.assertIn("could not be put back", label)

    def test_an_answer_comes_without_apply(self):
        app = self.instance(selection_assist=True)
        self.press(app)
        app._on_assist_finished("what is it", dikte.selection.ANSWER, "A greeting.",
                                "merhaba", "")
        self.assertFalse(app.answer_window.can_apply)

    def test_apply_pastes_over_the_selection_in_the_window_it_came_from(self):
        app = self.instance(selection_assist=True)
        self.press(app)
        app._on_assist_finished("make it polite", dikte.selection.EDIT, "Hello",
                                "merhaba", "")
        with mock.patch.object(dikte.selection, "apply") as apply:
            app.answer_window._apply_fn("Hello there")
        apply.assert_called_once_with("Hello there", "merhaba", 4242,
                                      app.conf["paste_shortcut"])

    def test_a_new_answer_replaces_the_window_of_the_last_one(self):
        app = self.instance(selection_assist=True)
        self.press(app)
        app._on_assist_finished("x", dikte.selection.ANSWER, "first", "merhaba", "")
        first = app.answer_window
        self.press(app)
        app._on_assist_finished("y", dikte.selection.ANSWER, "second", "merhaba", "")
        self.assertIsNot(app.answer_window, first)
        self.assertFalse(first.isVisible())

    def test_a_cancelled_selection_question_leaves_nothing_behind(self):
        app = self.instance(selection_assist=True)
        self.press(app)
        app._on_ask_cancelled()
        self.assertIsNone(app._assist)

    def test_a_failed_selection_question_leaves_nothing_behind(self):
        app = self.instance(selection_assist=True)
        self.press(app)
        with mock.patch.object(dikte.Dikte, "_report"):
            app._on_ask_error("Claude exited with code 1.")
        self.assertIsNone(app._assist)

    def test_the_socket_can_press_the_key_too(self):
        app = self.instance(selection_assist=True)
        replies = []
        app.handle({"cmd": "assist"}, replies.append)
        self.assertEqual(app.runs.ask_state, dikte.RECORDING)


class StillGrab:
    """A read of the selection that is already over."""

    reads = True
    done = True

    def __init__(self, read):
        self.read = read

    def result(self, timeout=None):
        return self.read


if __name__ == "__main__":
    unittest.main()
