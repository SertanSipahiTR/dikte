#!/usr/bin/env python3
"""Dikte: press Ctrl+Space, talk, press again to transcribe, clean up and paste.

This is the application: the tray icon, the wiring around the runs whose
rules are runstate.py, and the socket the terminal talks to. Every verb it
answers is in cli.py, which is also what runs
`dikte.py --help`; the only argument handled here is --gui, which is how the
command line says "there is no instance to talk to, so be one".
"""

import collections
import contextlib
import datetime
import json
import math
import os
import pathlib
import shutil
import signal
import socket
import sys
import copy
import threading
import time
import traceback

# A Wayland client cannot place a window in a screen corner, so the indicator
# is drawn through XWayland.
if os.environ.get("XDG_SESSION_TYPE") == "wayland" and os.environ.get("DISPLAY"):
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PyQt6.QtCore import (QObject, QElapsedTimer, QSocketNotifier, QTimer, Qt,  # noqa: E402
                          pyqtSignal)
from PyQt6.QtGui import QAction  # noqa: E402
from PyQt6.QtNetwork import QLocalServer, QLocalSocket  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon  # noqa: E402

import api  # noqa: E402
import assistant  # noqa: E402
import audio  # noqa: E402
import cleanup  # noqa: E402
import cli  # noqa: E402
import config as cfg  # noqa: E402
import cues  # noqa: E402
import focus  # noqa: E402
import ggml  # noqa: E402
import hotkey  # noqa: E402
import hub  # noqa: E402
import i18n  # noqa: E402
import ipc  # noqa: E402
import meeting  # noqa: E402
import outlook  # noqa: E402
import paths  # noqa: E402
import selection  # noqa: E402
import spawn  # noqa: E402
import teams  # noqa: E402
import trayicon  # noqa: E402
import vad  # noqa: E402
import worker  # noqa: E402
from answer_window import AnswerWindow  # noqa: E402
from i18n import t  # noqa: E402
from meeting import MeetingPipeline  # noqa: E402
from overlay import Overlay  # noqa: E402
from stream import LiveTranscriber  # noqa: E402
from runstate import (ASK, BUSY, DICTATION, IDLE, M_IDLE, M_RECORDING,  # noqa: E402
                      M_WORKING, MEETING, RECORDING, RunState)
from settings_ui import SettingsWindow  # noqa: E402
from teamscard import TeamsCard  # noqa: E402
from worker import Pipeline  # noqa: E402

SERVER_NAME = ipc.SERVER_NAME
# The KDE shortcut answers a key press by launching a whole Python process, so
# its toggle lands well after the built-in listener has handled the same press.
# Anything arriving inside this window is that echo, not a second press.
ECHO_MS = 2000

# How long the indicator stays up at the start of a meeting. Long enough to see
# both halves of the waveform move, which is the one check that matters, and
# short enough not to sit in the corner for the rest of the hour.
PEEK_MS = 12000

# What a listener may owe before it is let go. A subscriber that stays
# connected but never reads is not gone the way a disconnected socket
# is: every line written sits in the socket's send buffer - this
# process's memory - for as long as the instance lives, so past this
# much owed the listener is dropped rather than fed.
LISTENER_BACKLOG_CAP = 1 << 20


class EventBus(QObject):
    """The running instance telling whoever listens what it is doing.

    A waybar or a script has nothing to poll: it subscribes once and reads a
    line per event for as long as the instance lives. The events start in
    worker threads - a pipeline's stages, a meeting being written up - and a
    QLocalSocket must not be written from a thread it does not belong to,
    so announce() only emits a signal, and publish(), the slot that signal
    lands in on the GUI thread, is the one place that ever writes.
    """

    announced = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.announced.connect(self.publish)
        self._listeners = []

    def add(self, conn):
        """One more listener. A connection already listening is left as it
        is, so a subscriber saying so twice does not hear everything twice."""
        if conn not in self._listeners:
            self._listeners.append(conn)

    def announce(self, event):
        """Say it from any thread; it is published where it belongs."""
        self.announced.emit(event)

    def publish(self, event):
        """One JSON line to every live listener, and a listener that is no
        longer there is dropped without a word, which is all a listener
        going away ever says."""
        line = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
        for conn in list(self._listeners):
            try:
                if conn.state() != QLocalSocket.LocalSocketState.ConnectedState:
                    raise OSError("the listener is gone")
                # A subscriber that never reads must not grow this
                # process's memory forever: past the cap it owes more
                # than a listener is kept for, and is let go the same
                # quiet way a dead connection is.
                if conn.bytesToWrite() > LISTENER_BACKLOG_CAP:
                    raise OSError("the listener is not reading")
                conn.write(line)
                conn.flush()
            except (OSError, RuntimeError):
                self._listeners.remove(conn)
                # Let go means closed as well: a listener dropped for not
                # reading would otherwise stay connected, and kept, for as
                # long as it liked.
                try:
                    conn.disconnectFromServer()
                except RuntimeError:
                    pass


class Handoff(QObject):
    """Work a thread of its own has finished, finished on the GUI thread.

    A reading of Teams' devices or of the Outlook calendar waits on COM, and
    the GUI thread waits on nothing of the kind, so it is made on a worker;
    what comes of it moves the runs and the windows, which belong here. The
    worker hands over a call, and the signal carries it to the thread this
    object was made on.
    """

    handed = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.handed.connect(self._run)

    def call(self, fn):
        """Have fn() made on this object's thread, from any thread."""
        self.handed.emit(fn)

    def _run(self, fn):
        fn()


class TeamsStart:
    """A recording Teams asked for, while what it needs is read off the GUI
    thread: the devices, without which it cannot start, and the calendar,
    which it does not wait for."""

    def __init__(self, title, asked):
        self.title = title
        self.asked = asked            # "Record" was said, rather than "auto"
        self.devices = None           # (Teams', Windows' defaults), once read
        # The mute, told right after the start was asked for. False is also
        # what nothing told means: the recorder starts unmuted.
        self.mute = False
        self.extra = {}               # the calendar's subject and names
        self.base = ""                # the recording's, once it has started


def replier(conn):
    """The one answer a connection gets, and then it is done.

    A request that waited for its run may find the terminal gone by the
    time the answer is ready, which is a closed socket and not an error -
    or a socket freed altogether, since one is deleted with its disconnect,
    and that is not an error either: the reply is to nobody, and the others
    waiting on the same run are answered after it.
    """
    def reply(payload):
        try:
            if conn.state() != QLocalSocket.LocalSocketState.ConnectedState:
                return
            conn.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            conn.flush()
            conn.disconnectFromServer()
        except RuntimeError:
            pass
    return reply


def serve(server, handle, bus):
    """Hand every connection the server accepts to handle(request, reply,
    subscribe), and let it go when it is done.

    A connection is a child of the server, and Qt frees a child with its
    parent and not before: a status asked for once a second, as a bar does,
    left a dead socket per second in this process for as long as it ran.
    """
    def on_connection():
        conn = server.nextPendingConnection()
        if conn is None:
            return
        conn.disconnected.connect(conn.deleteLater)
        reply = replier(conn)

        def subscribe():
            """The other outcome a connection can be given: kept, and spoken
            to from here on rather than answered once."""
            bus.add(conn)

        conn.readyRead.connect(
            make_reader(conn, lambda request: handle(request, reply, subscribe)))

    server.newConnection.connect(on_connection)


# The machines the application is wired to. Built for real by build_parts,
# and by the tests out of fakes, so that a Dikte is always built the one
# way run_app builds it rather than out of __new__ and a bag of attributes.
# A question about the selected text while it runs: the read of the selection,
# the window it was read from (where Apply pastes), and that window's profile
# (whose key Apply pastes with).
AssistRun = collections.namedtuple("AssistRun", "grab hwnd profile")

Parts = collections.namedtuple(
    "Parts", "overlay ask_overlay recorder pipeline ask_pipeline "
             "meeting_recorder meetings evdev tray live teams teams_card")


def build_parts(conf):
    """The real ones: the two indicators, the recorders, the pipelines, the
    shortcut listener, the tray icon, and Teams' watcher and card."""
    threading.Thread(target=audio.prewarm_meeting, daemon=True).start()
    overlay = Overlay(conf["overlay_corner"], screen_name=conf["overlay_screen"],
                      theme_name=conf["ui_theme"])
    return Parts(
        overlay=overlay,
        # The agent's indicator sits on top of the dictation one when both
        # are up, and drops into the corner when it is alone there.
        ask_overlay=Overlay(conf["overlay_corner"], below=overlay,
                            dismissable=True, screen_name=conf["overlay_screen"],
                            theme_name=conf["ui_theme"]),
        recorder=audio.Recorder(),
        pipeline=Pipeline(conf),
        ask_pipeline=Pipeline(conf),
        meeting_recorder=audio.MeetingRecorder(),
        meetings=MeetingPipeline(conf),
        evdev=hotkey.listener(),
        tray=QSystemTrayIcon(),
        live=LiveTranscriber(),
        # Off until the settings are applied, which say how to watch.
        teams=teams.TeamsWatcher(),
        teams_card=TeamsCard(conf["overlay_corner"], screen_name=conf["overlay_screen"],
                             theme_name=conf["ui_theme"]),
    )


class Dikte:
    """The wiring: what each machine is told when the runs move.

    The runs themselves - the three states, who holds the microphone, who
    waits on what - are `self.runs`, a RunState, and the decisions about
    them are made there; the two that are not yet are the queue behind a
    live answer and a cancel that arrived before its run did (`_live_run`,
    `_after_live`, `_ask_cancel_pending`). What is here is what happens
    around a decision:
    the indicator shown, the ticker started, the recorder asked, the tray
    redrawn, the socket answered.
    """

    def __init__(self, app, conf, parts):
        self.app = app
        self.conf = conf
        self.cues = cues.AudioCues(conf["audio_cues"])
        # Set by run_app, which builds the home window after this; the
        # settings' Save tells it what changed.
        self.home = None
        self.overlay = parts.overlay
        self.ask_overlay = parts.ask_overlay
        self.recorder = parts.recorder
        self.pipeline = parts.pipeline
        self.ask_pipeline = parts.ask_pipeline
        self.meeting_recorder = parts.meeting_recorder
        self.meetings = parts.meetings
        self.evdev = parts.evdev
        self.tray = parts.tray
        self.live = parts.live
        self.teams = parts.teams
        self.teams_card = parts.teams_card
        self.settings_window = None
        self._meeting_alert = None
        # Who started the meeting being recorded, "manual" or "teams", and
        # what its row is to carry besides: the calendar's subject and
        # names, and whether Teams' mute could not be followed.
        self._meeting_source = "manual"
        self._meeting_extra = {}
        # The recording Teams asked for that has not started yet: its
        # devices are being read, or the last recorder is still letting go.
        self._teams_start = None
        # The recording the card says has started by itself, by its base:
        # the card's cancel is for that one and no other.
        self._card_base = ""
        # Whether the tray has said this session why Teams' questions are
        # turned down in "ask" (_on_teams_asked).
        self._teams_unready_told = False
        self._handoff = Handoff()
        # Whether the built-in listener has been retired for this session.
        # The retire writes nothing, so a reload reads the setting back on
        # from the file, and without remembering that here the reload would
        # start the listener again and undo the promise the tray showed.
        self._listener_retired = False
        self._tray_connected = False
        # What a subscriber is told, carried over from the worker threads the
        # events start in and written only on this one.
        self.bus = EventBus()
        self.runs = RunState(changed=self._on_state_changed)
        # The application the recording in progress is for, and its
        # profile: chosen as the recording starts, handed to the pipeline
        # with the audio.
        self._application = ""
        self._profile = None
        # Whether the recording in progress goes out to the live transcriber
        # as it is captured, and the run waiting on that transcriber's
        # answer: (owner, wav_path, duration, rms_values, wants_paste, profile).
        self._live_on = False
        self._live_run = None
        # A command cancelled between its stop and its audio landing: the
        # delivery is turned away when it comes. Held as the number of the
        # run it was set on, so that a recording that fails instead of
        # delivering - too short, unwritable - cannot leave it standing for
        # the next command to walk into.
        self._ask_cancel_pending = None
        # Recordings that landed while that answer was awaited, in order:
        # they take their turn behind it, or the second would be pasted
        # before the first.
        self._after_live = []
        # The question about the selected text being asked, if one is: the
        # agent takes one command at a time, so there is at most one.
        self._assist = None
        # The window the last such question answered in, until the next.
        self.answer_window = None
        # Asks the read of the selection, every tenth of a second, whether it
        # is over, so the strip can say what goes along.
        self._grab_timer = QTimer()
        self._grab_timer.setInterval(100)
        self._grab_timer.timeout.connect(self._show_grab_note)

        self.recorder.level.connect(self._on_level)
        self.recorder.stopped.connect(self._on_recorded)
        self.recorder.failed.connect(self._on_recorder_error)
        self.recorder.died.connect(self._on_recorder_died)
        self.live.partial.connect(self._on_partial)
        self.live.done.connect(self._on_live_done)
        self.live.failed.connect(self._on_live_failed)
        self.pipeline.stage.connect(self._on_stage)
        self.pipeline.finished.connect(self._on_finished)
        self.pipeline.failed.connect(self._on_error)
        self.pipeline.cancelled.connect(self._on_dictation_cancelled)
        self.pipeline.retry_stage.connect(self._on_stage)
        self.pipeline.retry_finished.connect(self._on_retry_finished)
        self.pipeline.retry_failed.connect(self._on_retry_failed)
        self.pipeline.retry_cancelled.connect(self._refresh_history)
        self.ask_pipeline.stage.connect(self.ask_overlay.show_busy)
        self.ask_pipeline.finished.connect(self._on_ask_finished)
        self.ask_pipeline.failed.connect(self._on_ask_error)
        self.ask_pipeline.cancelled.connect(self._on_ask_cancelled)
        self.ask_pipeline.assisted.connect(self._on_assist_finished)
        self.meeting_recorder.levels.connect(self._on_meeting_levels)
        self.meeting_recorder.stopped.connect(self._on_meeting_recorded)
        self.meeting_recorder.died.connect(self._on_meeting_died)
        self.meeting_recorder.warned.connect(self._on_meeting_warning)
        self.meeting_recorder.capture_status.connect(self._on_meeting_capture_status)
        self.meeting_recorder.failed.connect(self._on_meeting_error)
        self.meeting_recorder.settled.connect(self._on_meeting_recorder_settled)
        self.meetings.progress.connect(self._on_meeting_progress)
        self.meetings.finished.connect(self._on_meeting_finished)
        self.meetings.failed.connect(self._on_meeting_failed)
        self.teams.asked.connect(self._on_teams_asked)
        self.teams.withdrawn.connect(self.teams_card.withdraw)
        self.teams.start_requested.connect(self._on_teams_start)
        self.teams.stop_requested.connect(self._on_teams_stop)
        self.teams.mute_changed.connect(self._on_teams_mute)
        self.teams.limited.connect(self._on_teams_limited)
        self.teams.busy.connect(self._on_teams_busy)
        self.teams_card.record_clicked.connect(lambda: self.teams.answer(True))
        self.teams_card.skip_clicked.connect(lambda: self.teams.answer(False))
        self.teams_card.cancel_clicked.connect(self._on_card_cancel)
        self.evdev.triggered.connect(self._on_evdev)
        self.evdev.failed.connect(self._on_listener_error)
        # What a subscriber hears: the runs' progress lines and the meeting's
        # steps. Said through the bus, so a stage reached inside a worker
        # thread is still written on this one.
        self.pipeline.stage.connect(
            lambda message: self._announce_stage(DICTATION, message))
        self.ask_pipeline.stage.connect(
            lambda message: self._announce_stage(ASK, message))
        self.meetings.progress.connect(self._announce_meeting_progress)
        self.meetings.finished.connect(self._announce_meeting_finished)
        self.meetings.failed.connect(self._announce_meeting_failed)

        self.elapsed = QElapsedTimer()
        self.meeting_elapsed = QElapsedTimer()
        self._meeting_finishing = False
        self._minutes_retry = False
        self.last_toggle = QElapsedTimer()
        self.last_evdev = {}
        # How long the recording has been held, in all, and since when: the
        # clock the limit and the silence watch read leaves the held time out.
        self._paused_ms = 0
        self._paused_at = 0
        self.ticker = QTimer()
        self.ticker.setInterval(100)
        self.ticker.timeout.connect(self._tick)
        self.meeting_ticker = QTimer()
        self.meeting_ticker.setInterval(500)
        self.meeting_ticker.timeout.connect(self._meeting_tick)

        self._apply_settings()
        self.tray.show()
        self._resume_queued_minutes()

    # ---- tray ----------------------------------------------------------

    def _build_tray(self):
        # Keep menu and actions on self: PyQt does not take ownership when they
        # are only passed to addAction(), and garbage collection eats them.
        self.menu = QMenu()
        self.toggle_action = QAction(t("Start recording"), self.menu)
        self.toggle_action.triggered.connect(self._toggle)
        self.menu.addAction(self.toggle_action)

        # Named in _refresh_tray, which is where the chosen provider is known.
        self.ask_action = QAction("", self.menu)
        self.ask_action.triggered.connect(self._toggle_ask)
        self.menu.addAction(self.ask_action)

        self.reset_action = QAction(t("Start a new conversation"), self.menu)
        self.reset_action.triggered.connect(self.reset_conversation)
        self.menu.addAction(self.reset_action)

        self.ask_cancel_action = QAction("", self.menu)
        self.ask_cancel_action.triggered.connect(self.cancel_ask)
        self.ask_cancel_action.setEnabled(False)
        self.menu.addAction(self.ask_cancel_action)

        self.cancel_action = QAction(t("Discard the recording"), self.menu)
        # The inner method, so that a menu click is never mistaken for the KDE
        # shortcut echoing the built-in listener's press.
        self.cancel_action.triggered.connect(self._cancel)
        self.cancel_action.setEnabled(False)
        self.menu.addAction(self.cancel_action)
        self.transcription_cancel_action = QAction(t("Stop transcription"), self.menu)
        self.transcription_cancel_action.triggered.connect(self.pipeline.cancel)
        self.menu.addAction(self.transcription_cancel_action)
        self.pause_action = QAction(t("Pause the recording"), self.menu)
        self.pause_action.triggered.connect(self._toggle_pause)
        self.pause_action.setEnabled(False)
        self.menu.addAction(self.pause_action)
        self.menu.addSeparator()

        self.meeting_action = QAction(t("Record a meeting"), self.menu)
        self.meeting_action.triggered.connect(self._toggle_meeting)
        self.menu.addAction(self.meeting_action)

        self.meeting_cancel_action = QAction(t("Discard the meeting"), self.menu)
        self.meeting_cancel_action.triggered.connect(self.cancel_meeting)
        self.meeting_cancel_action.setEnabled(False)
        self.menu.addAction(self.meeting_cancel_action)

        self.meeting_work_cancel_action = QAction(t("Stop the minutes"), self.menu)
        self.meeting_work_cancel_action.triggered.connect(self.cancel_meeting_work)
        self.meeting_work_cancel_action.setEnabled(False)
        self.menu.addAction(self.meeting_work_cancel_action)
        self.menu.addSeparator()

        # Named in _refresh_tray, which is where the loaded models are known.
        self.unload_action = QAction("", self.menu)
        self.unload_action.triggered.connect(self.unload_models)
        self.menu.addAction(self.unload_action)

        self.home_action = QAction(t("Home window"), self.menu)
        self.home_action.triggered.connect(self.open_home)
        self.menu.addAction(self.home_action)

        self.settings_action = QAction(t("Settings…"), self.menu)
        self.settings_action.triggered.connect(self.open_settings)
        self.menu.addAction(self.settings_action)

        self.restart_action = QAction(t("Restart"), self.menu)
        self.restart_action.triggered.connect(self.restart)
        self.menu.addAction(self.restart_action)
        self.menu.addSeparator()

        self.quit_action = QAction(t("Quit"), self.menu)
        self.quit_action.triggered.connect(lambda: quit_application(self.app))
        self.menu.addAction(self.quit_action)

        self.tray.setContextMenu(self.menu)
        # A model unloads itself in the background, so what the unload row
        # says goes stale between state changes. Refreshed as the menu opens,
        # which is the only moment anybody reads it.
        self.menu.aboutToShow.connect(self._refresh_tray)
        self.tray.setToolTip(t("Dikte: ready"))
        # Once, not once per build: this runs again on every Apply and every
        # reload, and each connection is another call for the same click.
        if not self._tray_connected:
            self.tray.activated.connect(self._tray_clicked)
            self._tray_connected = True
        self._set_icon("audio-input-microphone")

    def _tray_clicked(self, reason):
        if reason != QSystemTrayIcon.ActivationReason.Trigger:
            return
        # The icon ends whatever is being recorded rather than only a dictation.
        # The two shortcuts are each tied to their own mode, on purpose, but the
        # icon is one button: having it refuse to stop a recording it can see is
        # just a button that does nothing.
        if self.runs.ask_state == RECORDING:
            self._toggle_ask()
        else:
            self._toggle()

    def _set_icon(self, name):
        # The desktop's own icon where there is one, and a drawn one where
        # there is not. Both branches used to ask a theme, and a platform with
        # no theme has no answer to either: the tray got a blank square.
        self.tray.setIcon(trayicon.icon(name))

    # ---- what the runs say ----------------------------------------------

    def _on_state_changed(self, kind, state):
        """Every move of the three machines lands here: said to whoever
        subscribed, and shown on the tray."""
        self._announce({"event": "state", "kind": kind, "state": state})
        self._refresh_tray()

    def _announce(self, event):
        """Say it to whoever subscribed; there is often nobody."""
        self.bus.announce(event)

    def _announce_stage(self, mode, message):
        """One of the two runs' progress lines, tagged with which run it is,
        because the two go side by side and a listener cannot tell a
        dictation's "Transcribing…" from an answer's without the tag."""
        self._announce({"event": "stage", "mode": mode, "message": message})

    def _announce_meeting_progress(self, base, message):
        self._announce({"event": "meeting", "phase": "progress",
                        "base": base, "message": message})

    def _announce_meeting_finished(self, base, title):
        self._announce({"event": "meeting", "phase": "finished",
                        "base": base, "title": title})

    def _announce_meeting_failed(self, base, error):
        self._announce({"event": "meeting", "phase": "failed",
                        "base": base, "error": error})

    def _refresh_tray(self):
        runs = self.runs
        labels = {
            IDLE: ("Start recording", "audio-input-microphone", "Dikte: ready"),
            RECORDING: ("Stop and transcribe", "media-record", "Dikte: recording"),
            BUSY: ("Working…", "view-refresh", "Dikte: working"),
        }
        label, icon, tip = labels[runs.state]
        agent = assistant.display_name(self.conf)

        # Working the last dictation is no reason to refuse the next: it
        # waits its turn in the pipeline, once the last audio has landed.
        can_start = ((runs.state == IDLE and not runs.recording)
                     or (runs.state == BUSY and not runs.recording
                         and not runs.recorder_owner))
        if runs.state == BUSY and can_start:
            label = "Start recording"
        self.toggle_action.setText(t(label))
        # Free while the other one is thinking, blocked only while it is holding
        # the microphone.
        self.toggle_action.setEnabled(runs.state == RECORDING or can_start)
        asked = i18n.name(agent, "dative")
        self.ask_action.setText(
            t("Stop and ask {name}", name=asked) if runs.ask_state == RECORDING
            else t("Ask {name}", name=asked)
        )
        self.ask_action.setEnabled(
            runs.ask_state == RECORDING
            or (runs.ask_state == IDLE and not runs.recording)
        )
        self.reset_action.setEnabled(runs.ask_state != BUSY)
        self.cancel_action.setEnabled(runs.recording)
        self.transcription_cancel_action.setEnabled(bool(self.pipeline.busy))
        self.pause_action.setText(t("Resume the recording") if runs.paused
                                  else t("Pause the recording"))
        self.pause_action.setEnabled(runs.recording)
        # A local model holds its memory whether or not anything is using
        # it, so the menu says which of the two are loaded and offers to give
        # it back.
        loaded = [server for server in (ggml.whisper, ggml.llm) if server.running]
        self.unload_action.setText(
            t("Unload the models") if len(loaded) > 1
            else t("Unload the model") if loaded
            else t("No model loaded"))
        self.unload_action.setEnabled(bool(loaded))
        # A command to the agent is the one job long enough to be worth calling
        # off once it is already running.
        self.ask_cancel_action.setText(
            t("Stop {name}", name=i18n.name(agent, "accusative"))
        )
        self.ask_cancel_action.setEnabled(runs.ask_state == BUSY)

        # The agent speaks through the icon only when dictation has nothing to
        # say, since dictation is the one being waited on in front of a screen.
        if runs.state == IDLE and runs.ask_state != IDLE:
            if runs.ask_state == RECORDING:
                icon, tip = "media-record", "Dikte: recording for Claude"
            else:
                icon, tip = "view-refresh", "Dikte: talking to Claude"
        if runs.paused:
            icon, tip = "media-playback-pause", "Dikte: paused"

        # A new meeting can always be started: one being written up does not
        # hold the room, so only a recording turns the action into "end it".
        self.meeting_action.setText(
            t("End the meeting and write it up") if runs.meeting_recording
            else t("Record a meeting"))
        self.meeting_action.setEnabled(True)
        self.meeting_cancel_action.setEnabled(runs.meeting_recording)
        # The one part of a meeting that can still be called off once it is
        # recorded: the minutes are minutes of waiting with nothing to show.
        self.meeting_work_cancel_action.setEnabled(bool(runs.minutes_queue))

        # A meeting speaks last: it runs for an hour and then works for minutes,
        # so it would otherwise own the icon for most of the day.
        if (runs.state == IDLE and runs.ask_state == IDLE
                and runs.meeting_warning
                and not runs.meeting_warning_acknowledged):
            self._set_icon("dialog-warning")
            self.tray.setToolTip(t(runs.meeting_warning))
            return
        if (runs.state == IDLE and runs.ask_state == IDLE
                and runs.meeting_state != M_IDLE):
            if runs.meeting_state == M_RECORDING:
                icon, tip = "media-record", t("Dikte: in a meeting")
            else:
                icon = "view-refresh"
                tip = runs.meeting_message or t("Dikte: writing the meeting up")
            self._set_icon(icon)
            self.tray.setToolTip(tip)
            return
        self._set_icon(icon)
        self.tray.setToolTip(t(tip))

    # ---- actions ---------------------------------------------------------

    def toggle(self):
        """A toggle from outside this process: the KDE shortcut, or the CLI."""
        self._external("toggle", self._toggle)

    def toggle_ask(self):
        self._external("ask", self._toggle_ask)

    def toggle_assist(self):
        self._external("assist", self._toggle_assist)

    def toggle_meeting(self):
        return self._external("meeting", self._toggle_meeting)

    def cancel(self):
        self._external("cancel", self._cancel)

    def toggle_pause(self):
        self._external("pause", self._toggle_pause)

    def _external(self, name, handler):
        # The built-in listener sees the key press the instant it happens, so a
        # toggle arriving right behind one is the KDE shortcut catching up on
        # that same press. Its lateness is also the proof we were waiting for
        # that the shortcut is live, which leaves the listener with nothing to
        # do but double every press.
        #
        # Only where there is a desktop register to catch up, though. Nothing
        # echoes the listener on Windows, so an arrival that looks like one is
        # somebody running the verb from a terminal, and retiring for it would
        # turn off the only thing there catching keys at all.
        timer = self.last_evdev.get(name)
        if (not hotkey.listener_required() and self.evdev.running
                and timer is not None and timer.elapsed() < ECHO_MS):
            self._retire_listener()
            return
        return handler()

    def _on_evdev(self, name):
        timer = self.last_evdev.get(name)
        if timer is None:
            timer = self.last_evdev[name] = QElapsedTimer()
        timer.restart()
        handlers = {"meeting": self._toggle_meeting, "ask": self._toggle_ask,
                    "assist": self._toggle_assist,
                    "cancel": self._cancel, "pause": self._toggle_pause}
        handlers.get(name, self._toggle)()

    def _retire_listener(self):
        # For this session only, and nothing written: the echo is a guess from
        # timing, and a guess that fired at a script's second toggle must not
        # take the setting away for good. A restart brings the listener back;
        # the setting in Settings is the one thing that turns it off for good.
        self.evdev.stop()
        self.conf["evdev_hotkey"] = False
        # Remembered apart from the setting, which a reload reads back on
        # from the file: the promise is "off until Dikte restarts", and the
        # reload must not be what breaks it.
        self._listener_retired = True
        self.tray.showMessage(
            "Dikte",
            t("The shortcut seems to be echoing, so the built-in listener is "
              "off until Dikte restarts."),
            QSystemTrayIcon.MessageIcon.Information, 8000,
        )

    # ---- requests off the socket ------------------------------------------
    #
    # Every request is answered, and a request can ask to be answered late: not
    # when the recording starts but when the transcript is there. That is what
    # makes a terminal, or something driving one, able to use this at all rather
    # than only able to press its buttons.

    def handle(self, request, reply, subscribe=None):
        cmd = str(request.get("cmd") or "settings").strip()
        if cmd == "subscribe":
            # The one request that is obeyed rather than answered: the
            # connection is registered for events and stays open, and a
            # subscriber never gets the one-shot reply the other verbs do.
            # What it gets instead is one JSON line per event, for as long
            # as the instance lives, and nothing is ever asked of it again.
            # Called with nobody to register with - the way an instance from
            # before this existed would be - the request falls through to
            # the unknown-command answer at the bottom.
            if subscribe is not None:
                subscribe()
                return
        if cmd in ("toggle", "start", "stop", "record"):
            self._dictation_request(cmd, request, reply)
        elif cmd == "ask":
            self._ask_request(request, reply)
        elif cmd in ("meeting", "meeting-start", "meeting-stop"):
            self._meeting_request(cmd, request, reply)
        elif cmd == "status":
            reply(self.status())
        else:
            handler = {
                "cancel": self.cancel,
                "pause": self.toggle_pause,
                "assist": self.toggle_assist,
                "ask-cancel": self.cancel_ask,
                "ask-reset": self.reset_conversation,
                "meeting-cancel": self.cancel_meeting,
                "meeting-work-cancel": self.cancel_meeting_work,
                "settings": self.open_settings,
                "home": self.open_home,
                "reload": self.reload_settings,
                "restart": self.restart,
                "quit": lambda: quit_application(self.app),
            }.get(cmd)
            if handler is None:
                reply({"ok": False, "error": f"unknown command: {cmd}"})
                return
            if cmd in ("restart", "quit"):
                # Answer while there is still something to answer with.
                reply({"ok": True})
                QTimer.singleShot(120, handler)
                return
            handler()
            reply({"ok": True})

    def _dictation_request(self, cmd, request, reply):
        runs = self.runs
        seconds = 0.0
        if cmd in ("start", "record"):
            try:
                seconds = float(request.get("seconds", 0))
            except (TypeError, ValueError, OverflowError):
                reply({"ok": False, "error": "seconds must be a finite nonnegative number"})
                return
            if not math.isfinite(seconds) or not 0 <= seconds <= 2147483.647:
                reply({"ok": False, "error": "seconds must be a finite nonnegative number within the timer limit"})
                return
        before = runs.state
        # Only a request that said something about pasting changes it, so that
        # the stop half of a `start --paste` does not undo the start half.
        earlier = runs.paste_override.get(DICTATION, _UNSET)
        if "paste" in request:
            runs.paste_override[DICTATION] = request["paste"]
        if cmd == "toggle":
            self.toggle()
        elif cmd == "stop":
            self.stop()
        else:
            self.start()
            # Only a recording this request started is timed: one already
            # going by key refused the start, and is the user's to stop.
            if seconds > 0 and before != RECORDING and runs.state == RECORDING:
                run = runs.current.get(DICTATION)
                QTimer.singleShot(int(seconds * 1000), lambda: self._auto_stop(run))
        if "paste" in request and runs.state == before:
            _put_back(runs.paste_override, DICTATION, earlier)
        runs.answer(DICTATION, before, runs.state, request.get("wait"), reply)

    def _ask_request(self, request, reply):
        runs = self.runs
        before = runs.ask_state
        earlier = runs.paste_override.get(ASK, _UNSET)
        if "paste" in request:
            runs.paste_override[ASK] = request["paste"]
        self.toggle_ask()
        if "paste" in request and runs.ask_state == before:
            _put_back(runs.paste_override, ASK, earlier)
        runs.answer(ASK, before, runs.ask_state, request.get("wait"), reply)

    def _meeting_request(self, cmd, request, reply):
        runs = self.runs
        before = runs.meeting_state
        # Register a waiting stop before invoking the recorder. The finisher
        # normally answers later, but an immediate failure may answer here.
        waits_on_stop = (bool(request.get("wait"))
                         and before == M_RECORDING
                         and cmd in ("meeting", "meeting-stop"))
        if waits_on_stop:
            runs.wait(MEETING, reply)
        if cmd == "meeting":
            error = self.toggle_meeting()
        elif cmd == "meeting-start":
            error = self.start_meeting()
        else:
            self.stop_meeting()
            error = None
        if error:
            reply({"ok": False, "error": error})
            return
        if not waits_on_stop:
            runs.answer(MEETING, before, runs.meeting_state,
                        request.get("wait"), reply)

    def _auto_stop(self, run):
        """The end of a `record --seconds`, if that recording is still the one."""
        if self.runs.current.get(DICTATION) == run and self.runs.state == RECORDING:
            self.stop()

    def status(self):
        recording = RECORDING in (self.runs.state, self.runs.ask_state)
        return {
            "ok": True,
            "running": True,
            "dictation": self.runs.state,
            "paused": self.runs.paused,
            "ask": self.runs.ask_state,
            "meeting": self.runs.meeting_state,
            "meeting_base": self.meetings.running_base,
            "meeting_queue": [item["base"] for item in self.runs.minutes_queue],
            "meeting_message": self.runs.meeting_message,
            "meeting_capture_state": self.runs.meeting_capture_state,
            "meeting_capture_message": self.runs.meeting_capture_message,
            "meeting_recording_error": self.runs.meeting_recording_error,
            "meeting_warning": (t(self.runs.meeting_warning)
                                if not self.runs.meeting_warning_acknowledged else ""),
            "agent": assistant.display_name(self.conf),
            "provider": assistant.provider(self.conf),
            "application": self._application if recording else "",
            "profile": ((self._profile or {}).get("match", "") or ""
                        if recording else ""),
            "listener": self.evdev.running,
            "teams": self.teams.mode,
            "version": hub.VERSION,
        }

    def reload_settings(self):
        """Read the config file back after something outside changed it."""
        self.conf.load()
        self._apply_settings()

    def _toggle(self):
        # Two /dev/input nodes can carry the same keyboard, and a menu click can
        # land on top of a key press; swallow the immediate repeat.
        if self._repeated():
            return
        if self.runs.state == RECORDING:
            self.stop()
        else:
            # Idle, or still working the last one: the next dictation can
            # be spoken meanwhile and waits its turn in the pipeline. The
            # start is refused on its own while the last audio is still on
            # its way, which is the one moment the microphone is not free.
            self.start()

    def _toggle_ask(self):
        if self._repeated():
            return
        if self.runs.ask_state == RECORDING:
            self.stop_ask()
        elif self.runs.ask_state == IDLE:
            self.start_ask()

    def _toggle_assist(self):
        """The selection key: read the selection and start a question, or stop
        the one being recorded. Nothing at all while the feature is off,
        whatever is still bound to the key."""
        if not (self.conf["selection_assist"] and selection.supported()):
            return
        if self._repeated():
            return
        if self.runs.ask_state == RECORDING:
            self.stop_ask()
        elif self.runs.ask_state == IDLE:
            self.start_assist()

    def _repeated(self):
        if self.last_toggle.isValid() and self.last_toggle.elapsed() < 400:
            return True
        self.last_toggle.restart()
        return False

    def start(self):
        if not self.runs.try_start(DICTATION, self._capture):
            return
        self.overlay.show_recording()
        self._cue("start")
        self._prewarm_for_recording()

    def start_ask(self):
        if not self.runs.try_start(ASK, self._capture):
            return
        self._assist = None
        self.ask_overlay.show_recording(asking=True)
        self._cue("start")
        self._prewarm_for_recording()

    def start_assist(self):
        """Read the selection, then record what to do with it."""
        # What try_start below would turn down, asked first: the copy is a
        # key press into the user's window, and one pressed for a start that
        # does not happen is a clipboard round trip for nothing. The last
        # dictation's audio still on its way holds the microphone too.
        if (not (self.conf["selection_assist"] and selection.supported())
                or self.runs.ask_state != IDLE or self.runs.recording
                or self.runs.recorder_owner):
            return
        # Before anything else, while the window holding the selection still
        # has the keyboard: the copy is a key press into it. An agent that is
        # never sent a selection gets none read at all.
        hwnd = focus.foreground_window()
        grab = (selection.Grab() if assistant.can_run_tool_free(self.conf)
                else selection.NoGrab())
        if not self.runs.try_start(ASK, self._capture):
            # The read finishes on its thread and puts the clipboard back;
            # nobody asks it for what it read.
            return
        self._assist = AssistRun(grab, hwnd, self._profile)
        self.ask_overlay.show_recording(asking=True)
        self._cue("start")
        self._prewarm_for_recording()
        self._grab_timer.start()

    def _show_grab_note(self):
        """Say under the strip what goes along, once the read is over, while
        the instruction is still being recorded and can be cancelled."""
        run = self._assist
        if run is None or self.runs.ask_state != RECORDING:
            self._grab_timer.stop()
            return
        if not run.grab.done:
            return
        self._grab_timer.stop()
        self.ask_overlay.set_note(selection.note(run.grab.result(0)))

    def _capture(self):
        """What holding the microphone means here: the clock, the ticker, a
        fresh silence watch, and the recorder itself. True when it took the
        start; False when it refused, with the ticker stopped again."""
        self.elapsed.restart()
        self._paused_ms = self._paused_at = 0
        self.ticker.start()
        # A fresh watch per recording: the last one's floor says nothing
        # about this one's room. Meetings are left out on purpose - an hour
        # of one is half the other side talking, which is not silence to
        # anybody who wants the minutes.
        self.silence = vad.SilenceWatch(self.conf["speech_margin_db"],
                                        self.conf["vad_stop_seconds"],
                                        self.conf["silence_db"])
        # Now rather than at the paste: this is the window the words are
        # for, whatever has focus by the time they land.
        self._application = focus.application()
        self._profile = focus.matching(self.conf["profiles"], self._application)
        # The tap goes on before the recorder starts, or the first chunks
        # would be captured before anybody listened for them.
        self._live_on = self._live_wanted()
        self.recorder.chunk_sink = self.live.feed if self._live_on else None
        if self.recorder.start(self.conf["mic_target"], self.conf["max_seconds"]):
            if self._live_on:
                language = ((self._profile or {}).get("language") or ""
                            ).strip().lower() or self.conf["language"]
                self.live.start(self.conf.api_key("elevenlabs_api_key"), language,
                                self.conf["elevenlabs_base_url"])
            return True
        self._live_on = False
        self.recorder.chunk_sink = None
        self.ticker.stop()
        return False

    def _live_wanted(self):
        """Whether this recording is transcribed as it is spoken: ElevenLabs
        with the switch on and a key, and its one socket not still busy
        answering for the last run."""
        conf = self.conf
        return bool(conf["transcribe_provider"] == "elevenlabs"
                    and conf["elevenlabs_live"]
                    and conf.api_key("elevenlabs_api_key")
                    and not self.live.busy)

    def _prewarm_for_recording(self, meeting=False):
        """Load the local models while the user is still talking.

        The user spends the whole dictation window speaking; that is free
        time the model load (5-30s) can disappear into, instead of the
        first request paying it after the speech has ended. Fire-and-forget
        like the preload warm: serve() on a server that is already up is a
        cheap no-op check, so no count is kept, and one that fails says so
        where the user can act on it, on the request itself. Nothing is
        warmed for the cloud providers - no TLS pre-open; that
        investigation was looked into and dropped.
        """
        servers = []
        heard_by = (self.conf.meeting_provider() if meeting
                    else self.conf["transcribe_provider"])
        if heard_by == "local":
            servers.append(ggml.whisper)
        if self.conf["cleanup_enabled"] and cleanup.provider(self.conf) == "local":
            servers.append(ggml.llm)

        def warm():
            for server in servers:
                try:
                    server.serve()
                except Exception as exc:
                    # The request that needs it reports the real error; this
                    # is only so a bug in serve() leaves a trace rather than
                    # a confusing failure at press-time with nothing before it.
                    print(f"dikte: warming {server.program.name} failed: {exc}",
                          file=sys.stderr)

        if servers:
            threading.Thread(target=warm, daemon=True).start()

    def stop(self):
        if not self.runs.stop(DICTATION):
            return
        self.ticker.stop()
        self.overlay.show_busy(t("Transcribing…"))
        self.recorder.stop()

    def stop_ask(self):
        if not self.runs.stop(ASK):
            return
        self.ticker.stop()
        self.ask_overlay.show_busy(t("Transcribing…"))
        self.recorder.stop()

    def _cancel(self):
        """Throw away whichever recording is running; with none running,
        call off a command waiting on its live answer."""
        if not self.runs.recording:
            if self._cancel_live_ask():
                return
            if self.runs.recorder_owner == ASK:
                self._cancel_ask_gap()
            return
        self.ticker.stop()
        self._drop_live()
        self.recorder.cancel()
        owner = self.runs.cancel()
        (self.ask_overlay if owner == ASK else self.overlay).dismiss()

    def cancel_ask(self):
        """Call off the agent: still recording, already working, or waiting
        on the live answer that would start it."""
        if self.runs.ask_state == RECORDING:
            self._cancel()
            return
        if self.runs.recorder_owner == ASK:
            self._cancel_ask_gap()
            return
        if self._cancel_live_ask():
            return
        if self.runs.ask_state == BUSY:
            self.ask_overlay.show_busy(t("Stopping…"))
            self.ask_pipeline.cancel()

    def _cancel_ask_gap(self):
        """A command whose recording has stopped but whose audio has not
        landed: the cancel holds for the delivery, and what arrives is
        thrown away under the same policy as any cancelled run. Marking
        only the pipeline lost the cancel: the delivery started the run
        with the flag cleared."""
        self._ask_cancel_pending = self.runs.current.get(ASK)
        self._drop_live()
        # In case anything of it still slips into the pipeline.
        self.ask_pipeline.cancel()
        self._on_ask_cancelled()

    def _cancel_live_ask(self):
        """A command whose live answer has not arrived, or one waiting behind
        another run's answer: called off here, so an answer arriving anyway
        starts nothing. True when there was one.

        The socket is dropped only when the command is the run the socket is
        answering for, and a cancel emits nothing - that is what a cancel is -
        so whatever else waited behind it is released here and now, through
        the recording it already has, rather than left waiting on an answer
        that will never come.
        """
        if self._live_run is not None and self._live_run[0] == ASK:
            run, self._live_run = self._live_run, None
            held, self._after_live = self._after_live, []
            self.live.cancel()
            # In case anything of it still slips into the pipeline.
            self.ask_pipeline.cancel()
            self.ask_pipeline.discard_recording(run[1])
            self._on_ask_cancelled()
            for other in held:
                if other[0] == ASK:
                    self.ask_pipeline.discard_recording(other[1])
                    self._on_ask_cancelled()
                else:
                    self._start_run(*other)
            return True
        held, self._after_live = self._after_live, []
        waiting = [run for run in held if run[0] == ASK]
        self._after_live = [run for run in held if run[0] != ASK]
        if not waiting:
            return False
        # Behind a dictation's answer: nothing of this command's is on the
        # socket, so it stays open for the run that is using it.
        self.ask_pipeline.cancel()
        for run in waiting:
            self.ask_pipeline.discard_recording(run[1])
        self._on_ask_cancelled()
        return True

    def reset_conversation(self):
        """Drop the thread Claude has been following, so the next command starts
        a conversation of its own."""
        assistant.clear_session()
        self.ask_overlay.show_done(
            t("{name} starts fresh next time.",
              name=assistant.display_name(self.conf)), 2500
        )

    def _recording_overlay(self):
        return self.ask_overlay if self.runs.recorder_owner == ASK else self.overlay

    def _toggle_pause(self):
        """Hold the recording where it is, or take it up again.

        A pause is not a stop: the microphone stays ours and what has been
        said so far stays in the buffer. What is said while it is held is
        dropped, so the phone call in the middle of a dictation never
        reaches the model and the sentence around it is still one sentence.
        """
        paused = self.runs.toggle_pause()
        if paused is None:
            return
        if paused:
            self._paused_at = self.elapsed.elapsed()
        else:
            self._paused_ms += self.elapsed.elapsed() - self._paused_at
        self.recorder.pause(paused)
        self._recording_overlay().set_paused(paused)
        self._refresh_tray()

    def _recorded_seconds(self):
        """Wall clock less whatever was held: the length of what will be
        transcribed, which is what the limit and the silence watch have to
        be measured against too. A held recording is as long now as it was
        when it was held."""
        now = self._paused_at if self.runs.paused else self.elapsed.elapsed()
        return max(0.0, (now - self._paused_ms) / 1000.0)

    def _on_level(self, level):
        self._recording_overlay().push_level(level)
        self.silence.feed(level, self._recorded_seconds())

    def _tick(self):
        seconds = self._recorded_seconds()
        self._recording_overlay().set_seconds(seconds)
        # Nothing is being added to the recording while it is held, so
        # neither limit below has anything new to measure.
        if self.runs.paused:
            return
        # The second way a recording ends, alongside the longest-it-may-be
        # one above: the user said everything they wanted, and the silence
        # said so.
        if seconds >= self.conf["max_seconds"] or self.silence.should_stop(seconds):
            (self.stop_ask if self.runs.recorder_owner == ASK else self.stop)()

    # ---- meetings ---------------------------------------------------------

    def _toggle_meeting(self):
        if self.runs.meeting_recording:
            return self.stop_meeting()
        return self.start_meeting()

    def _meeting_readiness(self):
        """What keeps a meeting from being written up, or None.

        Asked before the recording rather than found out at the end. A
        meeting is written up by who said what and when, so a provider that
        answers without times cannot finish one - and the refusal used to
        arrive after the hour had already been sat through, in a message
        about subtitles. Teams' question is put only once this has passed,
        or "Record" would be answered with an error.
        """
        target = self.conf.meeting_target()
        if not self.conf.meeting_ready() and target.provider == "custom":
            return t(
                "{service} has no address it can be reached at. Set an https:// "
                "address under Settings → API and models before recording.",
                service=target.service)
        if not self.conf.meeting_ready():
            return t(
                "{service} is not ready to transcribe the meeting. Add its API "
                "key, or install and download the configured local model, under "
                "Settings → API and models before recording.",
                service=target.service)
        if not api.gives_timestamps(target.provider):
            return t(
                "{service} returns the words without timestamps, and a meeting "
                "needs them to tell who said what. Pick another provider under "
                "Settings → API and models before recording.",
                service=target.service)
        # The minutes are written by whoever cleans the transcript up, so
        # what a meeting needs before it is worth sitting through is down to
        # that setting: an OpenRouter key, the Google key the speech may
        # already be using, the Z.ai key a coding plan opens, or the CLI a
        # provider runs. The local model is asked for itself at write-up
        # time, where a failure lands on the row and can be retried;
        # everything else is checked here, because finding it out at the
        # end costs the whole hour.
        cleaner = cleanup.CLEANERS[cleanup.provider(self.conf)]
        if cleaner.key and not self.conf.api_key(cleaner.key):
            return t(
                "Writing up a meeting is done by {service}, and there is "
                "no key for it. Add one under Settings → API and models "
                "before recording.", service=cleaner.label)
        binary = cleaner.executable
        if binary and not shutil.which(binary):
            return t(
                "The minutes are written by whoever cleans the transcript "
                "up, and {binary} is not installed. Install it, or have "
                "OpenRouter clean up instead, under Settings → API and "
                "models.", binary=binary)
        return None

    def start_meeting(self, mic_target=None, system_target=None, source="manual",
                      extra=None):
        """Record a meeting. A device left None is the one in the settings;
        `source` is who started it, "manual" or "teams", and `extra` what its
        row carries besides (subject, participants, mute_unknown)."""
        if (self.runs.meeting_recording or self.runs.quitting
                or self._meeting_finishing):
            return
        problem = self._meeting_readiness()
        if problem:
            self._report(problem, self.overlay)
            return
        if mic_target is None:
            mic_target = self.conf["meeting_mic_target"] or self.conf["mic_target"]
        if system_target is None:
            system_target = self.conf["meeting_system_target"]
        # Opening the actual meeting devices is the readiness check. Silence is
        # a valid beginning: the user may be listening, and the right channel
        # may already contain everyone else. The recorder reports a device that
        # cannot be opened; low microphone signal is warned about without
        # throwing the meeting away.
        try:
            base = meeting.new_base()
        except OSError as exc:
            message = t("Could not reserve a meeting recording: {error}",
                        error=exc)
            self._report(message, self.overlay)
            return message
        _, wav_path = cfg.meeting_paths(base)
        self.cues.cancel()
        started = self.meeting_recorder.start(
            str(wav_path), mic_target, system_target,
            self.conf["meeting_max_seconds"],
        )
        if started is False or (started is not True
                                and not self.meeting_recorder.active):
            meeting.release_base(base)
            return  # start() has already said what went wrong
        self._meeting_source = source
        self._meeting_extra = dict(extra or {})
        # A meeting recorded by hand is not Teams' to ask about.
        self.teams.set_recording_elsewhere(source != "teams")
        self.meeting_elapsed.restart()
        self.meeting_ticker.start()
        self.overlay.show_meeting()
        QTimer.singleShot(PEEK_MS, self._conceal_meeting_overlay)
        if self._meeting_alert is not None:
            self._meeting_alert.close()
        self.runs.meeting_started(base)
        self._prewarm_for_recording(meeting=True)

    def stop_meeting(self):
        self._stop_meeting()

    def _stop_meeting(self, told_by_teams=False):
        if not self.runs.stop_meeting():
            return
        self._meeting_recording_over(told_by_teams)
        self.meeting_ticker.stop()
        if self.runs.state == IDLE and not self.runs.meeting_recording_error:
            self.overlay.show_busy(t("Ending the meeting…"))
        self._meeting_finishing = True
        self.meeting_recorder.stop()

    def cancel_meeting(self):
        if self.runs.meeting_state != M_RECORDING:
            return
        self._meeting_recording_over()
        self.meeting_ticker.stop()
        self._meeting_finishing = True
        self.meeting_recorder.cancel()
        if self.overlay.state == "meeting":
            self.overlay.dismiss()
        self.runs.cancel_meeting()

    def cancel_meeting_work(self):
        """Stop the minutes being written; the transcript is kept for a retry."""
        # The pipeline is told first and whatever the state: a run started
        # from Settings is the same pipeline.
        self.meetings.stop()
        head = self.runs.working_base
        if self.runs.cancel_meeting_work():
            # Called off on purpose: not to be picked up again at the next start.
            try:
                cfg.update_meeting(head, queued=False)
            except OSError as exc:
                print(f"dikte: could not update the meeting list: {exc}",
                      file=sys.stderr)
            # The stopped run ends without an answer, so nothing else moves
            # the queue on; the pipeline is still busy until its thread exits,
            # and the retry starts the next one then.
            self._run_next_minutes()

    def _meeting_recording_over(self, told_by_teams=False):
        """Teams told that no meeting is being recorded now. One it started
        and did not stop itself - stopped or thrown away by hand, cut short
        by the recorder or the length limit - is over for its meeting too,
        which is not asked about again. The card that announced it goes:
        its offer to throw the recording away was for that one alone."""
        if self._meeting_source == "teams":
            self.teams_card.put_away()
            if not told_by_teams:
                self.teams.recording_ended()
        self._meeting_source = "manual"
        self.teams.set_recording_elsewhere(False)

    # ---- Teams ------------------------------------------------------------

    def _teams_recording(self):
        """Whether the meeting being recorded is one Teams started."""
        return self.runs.meeting_recording and self._meeting_source == "teams"

    def _on_teams_asked(self, kind, title):
        """The question goes on the card only if the meeting could be
        written up: found out after "Record", the refusal would come with
        the meeting already under way.

        In "ask", the default, why not is said once a session in the tray
        and every question turned down without a word after that: it
        reaches users who never set a meeting up, at every meeting they
        join. "Auto" was turned on by hand, and says why each time."""
        problem = self._meeting_readiness()
        if problem:
            if self.conf["teams_meetings"] == "auto":
                self._report(problem, self.overlay)
            elif not self._teams_unready_told:
                self._teams_unready_told = True
                self.tray.showMessage("Dikte", problem,
                                      QSystemTrayIcon.MessageIcon.Warning, 12000)
            self.teams.answer(False)
            return
        self.teams_card.ask(kind, title)

    def _on_teams_start(self, _kind, title, asked):
        """Teams asks for a recording. Its devices are read on a thread of
        their own, COM being nothing the GUI thread waits on, and the
        recording starts as soon as they are back. The calendar is asked
        meanwhile and not waited for - it takes a second or two, which would
        be cut off the start of every meeting - and what it says joins the
        recording if it comes within OUTLOOK_TIMEOUT."""
        request = self._teams_start = TeamsStart(title, asked)

        def read_devices():
            found = teams.teams_endpoints(), teams.default_endpoints()
            self._handoff.call(lambda: self._on_teams_devices(request, found))

        threading.Thread(target=read_devices, daemon=True).start()
        if not self.conf["teams_outlook"]:
            return

        def read_calendar():
            began = time.monotonic()
            found = outlook.current_meeting(title, datetime.datetime.now())
            # Later than that, the answer is dropped without a word.
            if found and time.monotonic() - began <= outlook.OUTLOOK_TIMEOUT:
                self._handoff.call(lambda: self._on_calendar(request, found))

        threading.Thread(target=read_calendar, daemon=True).start()

    def _on_teams_devices(self, request, found):
        if request is not self._teams_start:
            return   # the meeting ended, or Teams was switched off, meanwhile
        request.devices = found
        # The last recording is still letting go of its recorder - in "auto"
        # one reading can end a meeting and start the next: the start waits
        # for it in _on_meeting_recorder_settled rather than being refused.
        if not self._meeting_finishing:
            self._start_teams_recording(request)

    def _start_teams_recording(self, request):
        self._teams_start = None
        # Each direction on its own. A device Teams was not found using is
        # the one in the settings. One that is Windows' default is not named,
        # so the recorder goes on following the default, and with it Teams;
        # any other is named, since the one in the settings is not what Teams
        # is using.
        (used_mic, used_speakers), (default_mic, default_speakers) = request.devices
        mic, speakers = (
            setting if not used else "" if used == default else used
            for used, default, setting in (
                (used_mic, default_mic,
                 self.conf["meeting_mic_target"] or self.conf["mic_target"]),
                (used_speakers, default_speakers, self.conf["meeting_system_target"])))
        run = self.runs.current.get(MEETING)
        self.start_meeting(mic, speakers, source="teams", extra=request.extra)
        if self.runs.current.get(MEETING) == run:
            # Turned down - nothing to write it up with, a meeting already
            # recorded by hand, a recorder that would not open: Teams must
            # not go on believing it is recorded.
            self.teams.recording_ended()
            return
        request.base = self.runs.meeting_base
        # The start reset the recorder to unmuted.
        self._on_teams_mute(request.mute)
        if not request.asked:
            self._card_base = request.base
            self.teams_card.recording(teams.meeting_name(request.title, False))

    def _on_card_cancel(self):
        """The card's "Cancel the recording": only ever the recording it
        announced, should a click land after that one has ended and another
        begun."""
        if self.runs.meeting_recording and self.runs.meeting_base == self._card_base:
            self.cancel_meeting()

    def _on_calendar(self, request, found):
        """The meeting's subject and names from Outlook: for the request's
        recording alone, whether it has started yet or not."""
        subject = " ".join(str(found.get("subject") or "").split())
        names = found.get("participants") or ""
        named = {key: value for key, value in (("subject", subject),
                                               ("participants", names)) if value}
        request.extra.update(named)
        if request.base and request.base == self.runs.meeting_base:
            self._meeting_extra.update(named)

    def _on_teams_stop(self):
        """Teams' meeting is over: a start still on its way is dropped, and
        the recording stopped if Teams started it - one started by hand is
        the user's to end."""
        self._teams_start = None
        if self._teams_recording():
            self._stop_meeting(told_by_teams=True)

    def _on_teams_mute(self, muted):
        """True, False, or None when Teams' mute cannot be read: the
        microphone is recorded then, and the minutes say the mute was not
        known."""
        if self._teams_recording():
            self.meeting_recorder.set_mic_muted(muted is True)
            if muted is None:
                self._meeting_extra["mute_unknown"] = True
        elif self._teams_start is not None:
            # Told right after the start, which is still on its way.
            self._teams_start.mute = muted

    def _on_teams_limited(self):
        self.tray.showMessage(
            "Dikte",
            t("Teams' window could not be read, so meetings are recognised "
              "only by the microphone and the mute state is unknown."),
            QSystemTrayIcon.MessageIcon.Warning, 12000)

    def _on_teams_busy(self, title):
        self.tray.showMessage(
            "Dikte",
            t("A meeting is already being recorded, so {title} is not.",
              title=title) if title else
            t("A meeting is already being recorded, so this one is not."),
            QSystemTrayIcon.MessageIcon.Information, 8000)

    def _teams_switched_off(self):
        """Nothing Teams asked for is started now, and a recording it
        started is left running, the user's to stop. Its mute is no longer
        followed, so the microphone is recorded from here on and the minutes
        say the mute was not known; and Teams, watched again, finds it a
        recording somebody else started."""
        self._teams_start = None
        if self._teams_recording():
            self._on_teams_mute(None)
            self._meeting_source = "manual"
            self.teams.set_recording_elsewhere(True)

    def _conceal_meeting_overlay(self):
        if self.overlay.state == "meeting":
            self.overlay.dismiss()

    def _on_meeting_levels(self, mine, theirs):
        self.overlay.push_levels(mine, theirs)

    def _meeting_tick(self):
        seconds = self.meeting_elapsed.elapsed() / 1000.0
        if self.overlay.state == "meeting":
            self.overlay.set_seconds(seconds)
        if (self.runs.state == IDLE
                and (not self.runs.meeting_warning
                     or self.runs.meeting_warning_acknowledged)):
            self.tray.setToolTip(
                t("Dikte: in a meeting ({time})", time=_clock(seconds))
            )
        if seconds >= self.conf["meeting_max_seconds"]:
            self.stop_meeting()

    def _on_meeting_recorded(self, path, duration):
        self.meeting_recorder.take_landed()
        if self.runs.quitting:
            # shutdown() already claimed and indexed the closed file while
            # Qt's queued stop signal could not be delivered.
            return
        base = pathlib.Path(path).stem
        entry = self._meeting_entry(base, duration)
        # A write-up called off before its audio landed is no longer queued,
        # and must not be picked up again at the next start.
        waiting = any(item["base"] == base for item in self.runs.minutes_queue)
        entry["queued"] = waiting
        try:
            cfg.save_meeting(entry)
        except OSError as exc:
            self._on_meeting_index_failed(base, path, str(exc))
            return
        self.runs.minutes_landed(base, entry)
        self._run_next_minutes()
        if (waiting and self.runs.state == IDLE
                and not self.runs.meeting_recording_error):
            self.overlay.show_done(t("Meeting recorded, writing it up…"), 4000)

    def _run_next_minutes(self):
        """Write up the oldest recording that has landed, if the pipeline is
        free: a run started from Settings holds the queue back until it ends."""
        item = None if self.runs.quitting else self.runs.next_minutes()
        if item is None:
            return
        # The pipeline's thread can outlive the signal that announced its
        # end by a moment, so a busy pipeline is asked again shortly.
        if self.meetings.busy or not self.meetings.run(item["entry"]):
            if not self._minutes_retry:
                self._minutes_retry = True
                QTimer.singleShot(300, self._retry_next_minutes)

    def _retry_next_minutes(self):
        self._minutes_retry = False
        self._run_next_minutes()

    def _resume_queued_minutes(self):
        """Recordings that were waiting to be written up when Dikte last
        closed, in the order they were made."""
        for row in cfg.read_meetings():
            if row.get("queued") and row.get("status") in ("recorded", "transcribed"):
                self.runs.queue_minutes(row["base"], row)
        self._run_next_minutes()

    def _meeting_entry(self, base, duration):
        entry = meeting.new_entry(base, duration)
        # The next meeting starts only once this one's recorder has let go,
        # after its audio has landed, so what is kept is still this one's.
        entry.update(self._meeting_extra)
        entry["queued"] = True
        issues = self.meeting_recorder.capture_issues
        if issues:
            entry["recording_issues"] = copy.deepcopy(issues)
        reason = self.meeting_recorder.failure_reason or self.runs.meeting_recording_error
        if reason:
            entry["recording_error"] = reason
        return entry

    def _on_meeting_progress(self, _base, message):
        self.runs.meeting_message = message
        if (self.runs.state == IDLE and self.runs.meeting_state == M_WORKING
                and (not self.runs.meeting_warning
                     or self.runs.meeting_warning_acknowledged)):
            self.tray.setToolTip(message)

    def _on_meeting_finished(self, base, title):
        # A stopped run can still come back with an answer - the CLI providers
        # cannot be interrupted - and one from another run, or after the
        # waiting was called off, is not this run's to end.
        doc_path, _ = cfg.meeting_paths(base)
        item = self.runs.meeting_over(base, {"ok": True, "base": base,
                                             "title": title,
                                             "path": str(doc_path)})
        self._run_next_minutes()
        if item is None:
            return
        if item["recording_error"]:
            self.tray.showMessage(
                t("Dikte: interrupted meeting written up"),
                t("The minutes cover only the saved part of the meeting. "
                  "Recording stopped early.\n\n{title}\n{path}",
                  title=title, path=doc_path),
                QSystemTrayIcon.MessageIcon.Warning, 12000,
            )
            return
        if self.runs.state == IDLE:
            self.overlay.show_done(t("Meeting written up: {title}", title=title), 5000)
        self.tray.showMessage(
            t("Dikte: the meeting is written up"), f"{title}\n{doc_path}",
            QSystemTrayIcon.MessageIcon.Information, 10000,
        )

    def _on_meeting_failed(self, base, error):
        # The same door, for the failure of a run nobody is waiting on.
        item = self.runs.meeting_over(base, {"ok": False, "base": base,
                                             "error": error})
        self._run_next_minutes()
        if item is None:
            return
        first_line = error.strip().splitlines()[0]
        if self.runs.state == IDLE:
            self.overlay.show_error(t("Meeting failed: {error}", error=first_line))
        self.tray.showMessage(
            t("Dikte: the meeting could not be written up"),
            t("{error}\n\nThe recording has been kept. Settings → Minutes can "
              "try again.", error=error),
            QSystemTrayIcon.MessageIcon.Warning, 12000,
        )

    def _on_meeting_index_failed(self, base, path, error):
        """The WAV landed but its Minutes row did not.

        A later Minutes read scans complete WAV files and repairs the index;
        this message names the durable copy and that real recovery path rather
        than promising a retry against a row that does not exist yet.
        """
        item = self.runs.meeting_over(base, {"ok": False, "base": base,
                                             "error": error, "path": path})
        self._run_next_minutes()
        if item is None:
            return
        if self.runs.state == IDLE:
            self.overlay.show_error(t("Meeting index failed: {error}", error=error))
        self.tray.showMessage(
            t("Dikte: the recording needs recovery"),
            t("{error}\n\nThe recording is safe at {path}. Dikte will add it "
              "automatically when Settings → Minutes is opened again.",
              error=error, path=path),
            QSystemTrayIcon.MessageIcon.Warning, 15000,
        )

    def _on_meeting_error(self, message):
        """The recorder itself could not run."""
        self.meeting_ticker.stop()
        if self.overlay.state == "meeting":
            self.overlay.dismiss()
        if self.runs.meeting_recording:
            self.runs.meeting_ended({"ok": False, "error": message})
            self._meeting_recording_over()
        else:
            # The recorder failed inside stop(), after the recording was
            # queued: the failure belongs to the newest one whose audio never
            # landed, and its waiting request hears it.
            lost = [item for item in self.runs.minutes_queue
                    if item["entry"] is None]
            if lost:
                self.runs.meeting_over(lost[-1]["base"],
                                       {"ok": False, "error": message})
                self._run_next_minutes()
        # Reported where a dictation's error is, and no more than that: it
        # went through _on_error once, which set the dictation to idle and
        # told its waiting request the meeting's error, with the dictation's
        # own run still going underneath.
        if self.runs.state == IDLE:
            self._report(message, self.overlay)
        else:
            self.tray.showMessage("Dikte", message,
                                  QSystemTrayIcon.MessageIcon.Warning, 12000)

    def _on_meeting_recorder_settled(self, path):
        # Failed or cancelled recordings leave only the empty name reservation.
        # A complete WAV, index row or still-open temporary file is untouched.
        meeting.release_base(pathlib.Path(path).stem)
        self._meeting_finishing = False
        # A recording Teams asked for while this one was letting go.
        request = self._teams_start
        if request is not None and request.devices is not None:
            self._start_teams_recording(request)

    def _on_meeting_warning(self, message):
        """The recording continues; make the audio concern visible once."""
        self.tray.showMessage(
            "Dikte", message, QSystemTrayIcon.MessageIcon.Warning, 12000)

    def _on_meeting_capture_status(self, state, message):
        if not self.runs.meeting_capture_changed(state, message):
            return
        self._announce({"event": "meeting", "phase": "capture", "state": state,
                        "base": self.runs.meeting_base, "message": message})
        if state == "recovering":
            self.tray.showMessage("Dikte", message,
                                  QSystemTrayIcon.MessageIcon.Warning, 12000)
        elif state == "failed":
            self._show_meeting_interruption(message)
        if self.home is not None:
            self.home.refresh()

    def _show_meeting_interruption(self, message):
        if self._meeting_alert is not None:
            self._meeting_alert.setInformativeText(message)
            return
        alert = QMessageBox()
        alert.setWindowTitle(t("Dikte: recording interrupted"))
        alert.setIcon(QMessageBox.Icon.Critical)
        alert.setTextFormat(Qt.TextFormat.PlainText)
        alert.setText(t("Meeting recording stopped. Audio is no longer being saved."))
        alert.setInformativeText(message)
        alert.setStandardButtons(QMessageBox.StandardButton.Ok)
        alert.button(QMessageBox.StandardButton.Ok).setText(t("Acknowledge"))
        alert.setModal(False)
        alert.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        alert.finished.connect(self.acknowledge_meeting_warning)
        self._meeting_alert = alert
        alert.show()
        self.app.beep()

    def acknowledge_meeting_warning(self, *_):
        alert, self._meeting_alert = self._meeting_alert, None
        if alert is not None:
            alert.finished.disconnect(self.acknowledge_meeting_warning)
            alert.close()
            alert.deleteLater()
        self.runs.acknowledge_meeting_warning()
        if self.home is not None:
            self.home.refresh()

    def _on_listener_error(self, message):
        """The shortcut listener could not run, or was refused a key. Said
        on the dictation's indicator, since that is what the key starts; the
        dictation that may be running is not touched."""
        self._report(message, self.overlay)

    def _on_meeting_died(self):
        if self.runs.meeting_state != M_RECORDING:
            return
        reason = self.meeting_recorder.failure_reason or t(
            "The recording stopped on its own; the sound device may have gone "
            "away. Keeping what was captured.")
        if self.runs.meeting_capture_state != "failed":
            self._on_meeting_capture_status("failed", reason)
        self.tray.showMessage(
            "Dikte",
            reason,
            QSystemTrayIcon.MessageIcon.Warning, 10000,
        )
        self.stop_meeting()

    def _on_recorded(self, wav_path, duration, rms_values):
        # Heard: the file is the pipeline's now, not the quit's to keep.
        self.recorder.take_landed()
        if self.runs.quitting:
            # Past the quit nothing is started, should the loop still deliver
            # a stop's announcement; the recording is dealt with like the
            # rest of what the quit could not finish. One the quit already
            # moved is not there to be kept, or named, again.
            if os.path.exists(wav_path):
                self._settle_on_the_way_out(self.runs.recorder_owner or DICTATION,
                                            wav_path)
            return
        owner, wants_paste = self.runs.recorded()
        profile, self._profile = self._profile, None
        self.recorder.chunk_sink = None
        if self._called_off(owner):
            # Cancelled while its audio was still on its way: thrown away
            # here, and nothing that arrives late starts it.
            self.ask_pipeline.discard_recording(wav_path)
            return
        self._cue("stop")
        # A flag from a run that never delivered, or none: spent, not inherited.
        self._ask_cancel_pending = None
        run = (owner, wav_path, duration, rms_values, wants_paste, profile)
        if self._live_run is not None:
            # An answer is still awaited for the run before this one, which
            # goes first: this one waits its turn behind it.
            self._after_live.append(run)
            return
        if self._live_on:
            # The socket has the words already; its answer starts the run,
            # and its failure starts it the usual way.
            self._live_on = False
            self._live_run = run
            self.live.finish()
            return
        self._start_run(*run)

    def _release_after_live(self):
        held, self._after_live = self._after_live, []
        for run in held:
            self._start_run(*run)

    def _start_run(self, owner, wav_path, duration, rms_values, wants_paste,
                   profile, **extra):
        if owner == ASK:
            if self._assist is not None:
                extra["assist"] = self._assist.grab
            self.ask_pipeline.run(wav_path, duration, rms_values, ask=True,
                                  paste=wants_paste, profile=profile, **extra)
        else:
            self.pipeline.run(wav_path, duration, rms_values, paste=wants_paste,
                              profile=profile, **extra)

    def _on_partial(self, text):
        # Under the waveform of whichever recording is on; the two never are
        # at once, since the one socket serves one recording at a time.
        if self.runs.ask_state == RECORDING:
            self.ask_overlay.set_partial(text)
        elif self.runs.state == RECORDING:
            self.overlay.set_partial(text)

    def _on_live_done(self, text):
        run, self._live_run = self._live_run, None
        if run:
            self._start_run(*run, text=text)
        self._release_after_live()

    def _on_live_failed(self, message):
        # Mid-recording, the tap is turned off and the stop will go the usual
        # way; after the stop, the usual way starts now. Either way the
        # recording is kept and nothing said is lost, only the head start.
        print(f"dikte: live transcription: {message}; transcribing the "
              f"recording instead", file=sys.stderr)
        self._live_on = False
        self.recorder.chunk_sink = None
        run, self._live_run = self._live_run, None
        if run:
            self._start_run(*run)
        self._release_after_live()

    def _on_stage(self, message):
        # The corner belongs to the recording when one is on: the last run's
        # progress must not wipe the waveform mid-sentence.
        if self.runs.state != RECORDING:
            self.overlay.show_busy(message)

    def _on_finished(self, _raw, text, warning):
        self._cue("failed" if warning else "done")
        if warning:
            # The text was still pasted, but cleanup did not run. Say so loudly:
            # a rejected key otherwise looks exactly like working dictation.
            if self.runs.state != RECORDING:
                self.overlay.show_warning(
                    t("Pasted raw, cleanup failed: {error}",
                      error=warning.splitlines()[0])
                )
            self.tray.showMessage(
                t("Dikte: cleanup failed"), warning,
                QSystemTrayIcon.MessageIcon.Warning, 10000,
            )
        else:
            action = t("Pasted") if self.conf["auto_paste"] else t("Copied")
            said = t("{action}: {preview}", action=action, preview=_preview(text))
            if self.runs.state != RECORDING:
                self.overlay.show_done(said)
            else:
                # The corner is the recording's; the tray says it instead.
                self.tray.showMessage("Dikte", said,
                                      QSystemTrayIcon.MessageIcon.Information, 3000)
        self.runs.ended(DICTATION, {"ok": True, "text": text, "raw": _raw,
                                    "warning": warning})

    def _on_ask_finished(self, _raw, text, warning):
        self._cue("failed" if warning else "done")
        agent = assistant.display_name(self.conf)
        if warning:
            # A tool the agent was not allowed to touch otherwise looks exactly
            # like a job that worked: the reply reads perfectly normal.
            self.ask_overlay.show_warning(
                t("{name} answered, but: {error}",
                  name=agent, error=warning.splitlines()[0])
            )
            self.tray.showMessage(
                t("Dikte: {name} could not do all of it", name=agent),
                f"{warning}\n\n{text}", QSystemTrayIcon.MessageIcon.Warning, 10000,
            )
        else:
            # Longer than a dictation's flash: this one is an answer, and it is
            # worth being able to read the start of it in the corner.
            self.ask_overlay.show_done(
                t("{name}: {preview}", name=agent, preview=_preview(text)), 6000
            )
        self.runs.ended(ASK, {"ok": True, "answer": text, "question": _raw,
                              "warning": warning, "agent": agent})

    def _on_assist_finished(self, instruction, kind, text, selected, warning):
        """Show what came back in a window of its own, which pastes nothing
        until Apply is pressed."""
        run, self._assist = self._assist, None
        self._cue("failed" if warning else "done")
        agent = assistant.display_name(self.conf)
        if warning:
            self.ask_overlay.show_warning(
                t("{name} answered, but: {error}",
                  name=agent, error=warning.splitlines()[0]))
        else:
            self.ask_overlay.show_done(
                t("{name}: {preview}", name=agent, preview=_preview(text)), 3000)
        if self.answer_window is not None:
            self.answer_window.close()
            self.answer_window.deleteLater()
        hwnd = run.hwnd if run is not None else 0
        paste_shortcut = worker.paste_key(run.profile if run is not None else None,
                                          self.conf)
        read = run.grab.result(0) if run is not None else None
        if read is None:
            note = ""
        elif not selected:
            note = selection.note(read)
        elif read.lost:
            # Said here as well: the strip that said it is gone by now.
            note = t("The clipboard could not be put back as it was.")
        else:
            note = ""
        window = AnswerWindow(
            instruction, text, selected=selected,
            can_apply=selection.can_apply(kind, selected) and bool(hwnd),
            apply_fn=lambda edited: selection.apply(edited, selected, hwnd,
                                                    paste_shortcut),
            agent=agent, note=note, theme_name=self.conf["ui_theme"])
        # Why an Apply came back unpasted, in the corner as well.
        window.applied.connect(
            lambda error: error and self.ask_overlay.show_warning(error.splitlines()[0]))
        self.answer_window = window
        window.show()
        self.runs.ended(ASK, {"ok": True, "answer": text, "question": instruction,
                              "warning": warning, "agent": agent, "assist": True})

    def _on_ask_cancelled(self):
        self._assist = None
        self.ask_overlay.show_done(t("Stopped."), 2000)
        self.runs.ended(ASK, {"ok": False, "cancelled": True, "error": "stopped"})

    def _on_dictation_cancelled(self):
        if not self.runs.recording:
            self.overlay.show_done(t("Stopped."), 2000)
        self.runs.ended(DICTATION, {"ok": False, "cancelled": True, "error": "stopped"})

    def _drop_live(self):
        """A recording thrown away takes its socket with it."""
        if self._live_on:
            self._live_on = False
            self.recorder.chunk_sink = None
            self.live.cancel()

    def _on_recorder_died(self):
        """The capture program quit on its own partway through a recording:
        the microphone went away, or the recorder crashed. What was
        captured is worth keeping, so the stop is pressed for the user -
        the buffer is written out and transcribed as any stop's is - and
        they are told why the recording ended early, rather than left
        watching a waveform that has gone still."""
        if self.runs.state == RECORDING:
            self._say_microphone_gone()
            self.stop()
        elif self.runs.ask_state == RECORDING:
            self._say_microphone_gone()
            self.stop_ask()

    def _say_microphone_gone(self):
        self.tray.showMessage(
            "Dikte",
            t("The microphone went away mid-recording; keeping what was "
              "captured."),
            QSystemTrayIcon.MessageIcon.Warning, 10000,
        )

    def _on_recorder_error(self, message):
        """The microphone itself could not run, so it belongs to whoever asked."""
        owner = self.runs.recorder_failed()
        self._cue("failed")
        self.ticker.stop()
        self._drop_live()
        if owner == ASK:
            # The audio this cancel was holding out for will never arrive:
            # spent here, on the run it belonged to, and not left standing
            # for the next command to walk into.
            self._ask_cancel_pending = None
        self._report(message, self.ask_overlay if owner == ASK else self.overlay)
        # Dropped rather than ended: this recording never reached the
        # pipeline, so the queue has nothing to say about it.
        self.runs.dropped(owner, {"ok": False, "error": message})

    def _on_error(self, message):
        self._cue("failed")
        self._refresh_history()
        if self.runs.state == RECORDING:
            # The corner is the recording's; the tray says it instead.
            self.tray.showMessage("Dikte", message,
                                  QSystemTrayIcon.MessageIcon.Warning, 8000)
        else:
            self._report(message, self.overlay)
        self.runs.ended(DICTATION, {"ok": False, "error": message})

    def _on_ask_error(self, message):
        self._assist = None
        self._cue("failed")
        self._report(message, self.ask_overlay)
        self.runs.ended(ASK, {"ok": False, "error": message})

    def _report(self, message, overlay):
        first_line = message.strip().splitlines()[0]
        overlay.show_error(first_line)
        if len(message) > len(first_line):
            self.tray.showMessage("Dikte", message, QSystemTrayIcon.MessageIcon.Warning, 8000)

    def unload_models(self):
        """Give the memory back now rather than when the idle window closes."""
        held = [server for server in (ggml.whisper, ggml.llm)
                if not server.unload()]
        self._refresh_tray()
        if held:
            self.tray.showMessage(
                "Dikte",
                t("A model is loading or answering right now. Try again in a "
                  "moment."),
                QSystemTrayIcon.MessageIcon.Information, 5000)

    # ---- settings ---------------------------------------------------------

    def _cue(self, name):
        # An older job must not play into the microphone of the next one,
        # and a meeting may be capturing the speaker output at the same time.
        if (self.runs.quitting or self.runs.meeting_state == M_RECORDING
                or self.meeting_recorder.active or self._meeting_finishing):
            self.cues.cancel()
            return
        if self.runs.recording and name != "start":
            return
        self.cues.play(name)

    def retry_dictation(self, row):
        """A history retry has no recording state or waiting CLI request."""
        if self.runs.quitting:
            return False
        return self.pipeline.run(row.get("audio", ""), row.get("duration", 0),
                                 retry=row)

    def _refresh_history(self, *_):
        if self.home is not None:
            self.home.refresh_results()
            self.home.history_tab.reload()
        if self.settings_window is not None:
            self.settings_window.history.reload()

    def _on_retry_finished(self, raw, text, warning):
        self._refresh_history()
        self._cue("failed" if warning else "done")
        if not self.runs.recording:
            self.overlay.show_done(t("Copied: {preview}", preview=_preview(text)))
        self.tray.showMessage("Dikte", warning or t("Copied: {preview}",
                                                  preview=_preview(text)),
                              QSystemTrayIcon.MessageIcon.Warning if warning
                              else QSystemTrayIcon.MessageIcon.Information, 5000)

    def _on_retry_failed(self, message):
        self._refresh_history()
        self._cue("failed")
        self.tray.showMessage("Dikte", message,
                              QSystemTrayIcon.MessageIcon.Warning, 8000)

    def open_home(self):
        """Bring the main window back after its cross put it away. The tray
        is where it lives on from: without this, closing it was the last
        anyone saw of it until a restart."""
        if self.home is not None:
            self.home.setWindowState(self.home.windowState() & ~Qt.WindowState.WindowMinimized)
            self.home.show()
            self.home.raise_()
            self.home.activateWindow()

    def open_settings(self, tab=None):
        # Signals hand their checked bool to this method - a menu action's
        # triggered, a button's clicked - and a False tab is not a tab. The
        # regression this guards was the settings never opening from the
        # tray or the home window's gear, with a KeyError nobody saw but
        # the log. The membership check is the same guard completed: a
        # string that names no tab would die the same death.
        if not (isinstance(tab, str)
                and tab in SettingsWindow.TAB_NAMES):
            tab = None
        if self.settings_window is None:
            self.settings_window = SettingsWindow(self.conf, self.meetings)
            self.settings_window.applied.connect(self._apply_settings)
            self.settings_window.finished.connect(self._settings_closed)
            self.settings_window.history.retry_requested.connect(self.retry_dictation)
        if tab is not None:
            self.settings_window.tabs.setCurrentIndex(
                self.settings_window.tab_index[tab])
        self.settings_window.setWindowState(
            self.settings_window.windowState() & ~Qt.WindowState.WindowMinimized)
        self.settings_window.show()
        self.settings_window.raise_()
        self.settings_window.activateWindow()

    def _settings_closed(self, *_):
        # Don't drop the object while its own signal is still being delivered.
        QTimer.singleShot(0, lambda: setattr(self, "settings_window", None))

    def _apply_local(self):
        """Pass the local settings on, and hold the models ready if asked to.

        Loading a model takes a second or two for whisper and longer for an LLM.
        Doing it while Dikte starts rather than on the first dictation is the
        whole reason a server is kept alive instead of running the program once
        per recording; the checkboxes are there for the machine whose memory is
        wanted elsewhere.
        """
        self.conf.apply_local()
        wanted = []
        if self.conf["transcribe_provider"] == "local":
            if self.conf["local_preload"] and self.conf.local_whisper_ready():
                wanted.append((ggml.whisper, "whisper"))
        elif self.conf.meeting_provider() != "local":
            # The memory back when it is not in use; without waiting out a
            # load in flight, since this is the interface's thread. Meetings
            # that run on it keep it, so one being transcribed is not cut
            # off by a Save.
            ggml.whisper.stop(wait=False)
        if self.conf.uses_local_llm():
            if self.conf["local_llm_preload"] and self.conf.local_llm_ready():
                wanted.append((ggml.llm, "llama"))
        else:
            ggml.llm.stop(wait=False)

        def warm():
            for server, name in wanted:
                try:
                    server.serve()
                except ggml.LocalError as exc:
                    # Not worth an indicator: the first dictation raises the
                    # same thing where the user can act on it.
                    print(f"dikte: {name}: {exc}", file=sys.stderr)

        if wanted:
            threading.Thread(target=warm, daemon=True).start()

    def _apply_settings(self):
        self.cues.set_enabled(self.conf["audio_cues"])
        if self.home is not None:
            self.home.on_settings_applied()
        for indicator in (self.overlay, self.ask_overlay, self.teams_card):
            # A theme chosen under General paints what is on screen, not
            # only the next window.
            indicator.set_theme(self.conf["ui_theme"])
            indicator.corner = self.conf["overlay_corner"]
            indicator.screen_name = self.conf["overlay_screen"]
        self.teams.set_mode(self.conf["teams_meetings"])
        if self.conf["teams_meetings"] == "off":
            self._teams_switched_off()
        self._apply_local()
        self._build_tray()
        self._refresh_tray()
        if not self._listener_retired and (
                self.conf["evdev_hotkey"] or hotkey.listener_required()):
            self.evdev.start(self._bindings())
        else:
            self.evdev.stop()

    def _bindings(self):
        """What each global key is set to. The selection key only while the
        feature is on: registered, a key is taken from every other program,
        and while the feature is off it would do nothing here either."""
        wanted = {name: self.conf[spec.setting]
                  for name, spec in hotkey.SHORTCUTS.items()}
        if not (self.conf["selection_assist"] and selection.supported()):
            wanted["assist"] = ""
        return wanted

    def restart(self):
        """Replace this process with a fresh one, picking up code and settings."""
        if self.settings_window is not None:
            self.settings_window.close()
        self.shutdown()
        QLocalServer.removeServer(SERVER_NAME)
        ipc.relaunch("--gui")

    def shutdown(self):
        runs = self.runs
        runs.quitting = True
        self.cues.cancel()
        self.evdev.stop()
        # Waited for, briefly, so that its thread lets go of COM before
        # the process does; a recording it started is closed below.
        self.teams.shutdown()
        # The jobs the windows started, stopped the way closing each window
        # would have: the settings window's and the home window's file runs,
        # and a meeting's write-up in flight - its transcript kept for a
        # retry. Without this a quit killed them in silence and lost the
        # words, where the dictation and meeting recordings are kept.
        if self.home is not None:
            self.home.stop_work()
            self.home.hide()
        if self.settings_window is not None:
            self.settings_window.file.stop()
        # A write-up in flight, whoever started it: the minutes page's
        # "Write it up" runs the worker without the meeting machine moving.
        if runs.minutes_queue or self.meetings.busy:
            self.meetings.stop()
        # Whatever waits on a live answer will not happen now: its recording
        # is kept, where the File tab can try again from it. Ahead of the
        # recording branch on purpose, so a dictation spoken meanwhile does
        # not keep the one before it from being kept.
        waiting, self._live_run = self._live_run, None
        held, self._after_live = self._after_live, []
        if waiting is not None:
            self.live.cancel()
        for run in ([waiting] if waiting is not None else []) + held:
            self._keep_on_the_way_out(run[0], run[1])
        if runs.recording:
            # What was being said is a recording like any other: stopped
            # rather than thrown away, and kept.
            owner = ASK if runs.ask_state == RECORDING else DICTATION
            self._drop_live()
            self.recorder.stop()
            self.recorder.wait_finished()
            self._keep_on_the_way_out(owner, self.recorder.take_landed())
        elif runs.state == BUSY or runs.ask_state == BUSY:
            # A stop has been asked for and its finishing is still running on
            # the daemon thread: the WAV it is writing is the dictation, and
            # the loop the announcement of it was queued for is about to be
            # gone. Waited for here, bounded, so the file lands on disk even
            # though nobody is left to hear about it - and kept, since
            # nobody is left to take it either.
            owner = runs.recorder_owner or DICTATION
            self.recorder.wait_finished()
            self._settle_on_the_way_out(owner, self.recorder.take_landed())
        # What the pipelines hold and will not finish now: the run being
        # worked on, until its words reached the history, and every one
        # queued behind it - seconds after speaking, or behind a slow
        # cleanup, the recording is still the only copy of what was said.
        for owner, pipeline in ((DICTATION, self.pipeline), (ASK, self.ask_pipeline)):
            for wav_path in pipeline.unfinished():
                self._keep_on_the_way_out(owner, wav_path)
        # A meeting in progress is closed properly rather than thrown away: the
        # WAV ends up valid and listed, ready to be written up after the restart.
        if runs.meeting_state == M_RECORDING:
            self.meeting_ticker.stop()
            self.meeting_recorder.stop()
        if (self._meeting_finishing
                or runs.meeting_recording or runs.minutes_queue):
            finished = self.meeting_recorder.wait_finished(timeout=8)
            # Queued Qt signals will not run after the application exits.
            # Claim the closed file here, once, so Minutes can resume it.
            landed = self.meeting_recorder.take_landed()
            if isinstance(landed, tuple) and len(landed) == 2:
                try:
                    cfg.save_meeting(self._meeting_entry(runs.meeting_base,
                                                        landed[1]))
                except OSError as exc:
                    cfg.add_recovery(landed[0])
                    print(f"dikte: could not index meeting at quit: {exc}",
                          file=sys.stderr)
            if finished and runs.meeting_base:
                meeting.release_base(runs.meeting_base)
        self.overlay.dismiss()
        self.ask_overlay.dismiss()
        self.teams_card.hide()
        if self._meeting_alert is not None:
            self._meeting_alert.close()
        # Also on the restart path, which replaces the process without ever
        # reaching atexit and would otherwise leave the models in memory.
        ggml.stop_all()
        self.tray.hide()

    def _called_off(self, owner):
        """Whether the run whose audio is landing is the command cancelled
        in its stop gap."""
        return (owner == ASK and self._ask_cancel_pending is not None
                and self._ask_cancel_pending == self.runs.current.get(ASK))

    def _settle_on_the_way_out(self, owner, wav_path):
        """A recording landing at a quit: kept, or - a command called off in
        its stop gap - put to the keep-audio policy like any cancelled run
        rather than kept as one the quit could not finish."""
        if wav_path and self._called_off(owner):
            self.ask_pipeline.discard_recording(wav_path)
            return
        self._keep_on_the_way_out(owner, wav_path)

    def _keep_on_the_way_out(self, owner, wav_path):
        """Keep a recording whose run will not happen: through its own
        pipeline, and named for what it was in the note the user is told
        to read."""
        if not wav_path:
            return
        pipeline = self.ask_pipeline if owner == ASK else self.pipeline
        kept = pipeline.keep_recording(wav_path)
        what = "a command for the agent" if owner == ASK else "a dictation"
        print(f"dikte: {what} was not finished before quitting; "
              f"the recording is kept: {kept or wav_path}", file=sys.stderr)


# A request that starts and stops nothing leaves the paste choices as it
# found them: its choice had no run to belong to, and left standing it rode
# on the next run started by key.
_UNSET = object()


def _put_back(overrides, owner, earlier):
    if earlier is _UNSET:
        overrides.pop(owner, None)
    else:
        overrides[owner] = earlier


def _preview(text):
    line = text.replace("\n", " ")
    return line[:48] + ("…" if len(line) > 48 else "")


def _clock(seconds):
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours}:{minutes:02d}:{secs:02d}" if hours
            else f"{minutes}:{secs:02d}")


def log_when_windowed():
    """A windowed build has no console: sys.stderr is None, and every note
    the program makes, a migration that could not move the settings, a
    meeting whose failure could not be written down, went nowhere. They go
    to a file in the data directory instead, kept to a size."""
    if sys.stderr is not None:
        return
    try:
        cfg.make_private_dir(cfg.DATA_DIR)
        log = cfg.DATA_DIR / "dikte.log"
        if not log.exists():
            log.touch()
        # Retry on every launch, including a file created before an ACL
        # failure. Never append private diagnostics to an unprotected log.
        cfg.restrict_to_owner(log)
        mode = "w" if log.exists() and log.stat().st_size > 1_000_000 else "a"
        handle = open(log, mode, encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        return
    sys.stderr = handle
    if sys.stdout is None:
        sys.stdout = handle


def ready_for(conf, command):
    """Whether what the start was asked for could run: a meeting on the
    provider meetings go to, anything else on dictation's."""
    return conf.meeting_ready() if command == "meeting" else conf.transcribe_ready()


def main():
    log_when_windowed()
    # A build carries its own ffmpeg: in front of PATH before anything looks
    # for one.
    spawn.add_bundled_tools()
    # Before anything is read: what an earlier Dikte left in the old places
    # on Windows is moved to where this one reads, once, and what a crash
    # left in the temp directory goes - anything the ledger says a user was
    # told their recording is at staying put, and the ledger's own dead
    # entries going with the sweep.
    paths.migrate()
    cfg.prune_recoveries()
    paths.sweep_temp()
    argv = sys.argv[1:]
    if argv == ["--gui-smoke"]:
        return gui_smoke()
    # Anything typed at a terminal is the command line's business, including
    # --help and the verbs that only need a message sent. It comes back here
    # with --gui when it turns out there is no instance to send one to.
    if "--gui" not in argv and "--autostart" not in argv:
        return cli.run(argv)
    return run_app([arg for arg in argv if arg != "--gui"])


def gui_smoke():
    """Bounded packaged-GUI check used by the Windows release build.

    It loads the platform plugin, creates a top-level window and renders the
    shipped icon without claiming the live application's IPC name or touching
    audio devices.
    """
    from PyQt6.QtWidgets import QWidget

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Dikte")
    app.setWindowIcon(trayicon.application())
    window = QWidget()
    window.setWindowTitle("Dikte build smoke test")
    window.show()
    app.processEvents()
    window.close()
    app.processEvents()
    return 0


def _shutdown_signals():
    """The signals that mean the session is ending, as many as there are here.

    Windows has no SIGHUP, and closing a session there does not arrive as a
    signal at all; SIGINT and SIGTERM are what is left to hang a handler on.
    """
    named = ("SIGINT", "SIGTERM", "SIGHUP")
    return tuple(getattr(signal, name) for name in named
                 if hasattr(signal, name))


def install_excepthook():
    """Own the uncaught-exception hook before the event loop starts.

    An exception nobody caught inside a Qt slot does not unwind to any try
    block of ours: PyQt6 hands it to sys.excepthook, and the default one it
    finds makes it call qFatal - abort() - which ends the process on the spot
    and skips atexit, the thing that shuts a started transcription server
    down. A hook of our own is the other path PyQt6 offers: the exception is
    said on stderr like every other note and dropped, and the event loop
    carries on past the slot that raised.
    """
    def note_uncaught(kind, value, tb):
        print("dikte: unhandled exception, the app continues:",
              file=sys.stderr)
        traceback.print_exception(kind, value, tb, file=sys.stderr)

    sys.excepthook = note_uncaught


def quit_application(app):
    """End the application: on the first ask, whatever windows are open.

    Qt closes the visible windows before it quits and gives up if one refuses,
    and the home window does refuse - it puts itself away instead - so a quit
    asked for with it open only hid it and the second one worked. The windows
    are closed here first; the one that hides is hidden by then, and the quit
    finds nothing left to ask. aboutToQuit still runs shutdown(), once.
    """
    for window in app.topLevelWidgets():
        if window.isVisible():
            window.close()
    app.quit()


def install_signal_handlers(app):
    """Quit properly on the signals a session sends, rather than dying where we stand.

    Qt spends its time blocked inside C, and a Python signal handler only runs
    between bytecodes, so on its own it would not run until the next event
    arrived, which for an idle tray icon may be never. set_wakeup_fd writes the
    signal number to a socket instead, and a notifier turns that into an event
    Qt does deliver.

    Worth the trouble because of what shutdown() does: a logout sends SIGTERM,
    and without this a whisper.cpp or llama.cpp server outlives the session
    holding its model in memory. SIGKILL cannot be caught at all, which is what
    ggml.sweep() is for.

    Returns the objects it made; they have to stay alive to keep working.
    """
    reader, writer = socket.socketpair()
    reader.setblocking(False)
    writer.setblocking(False)
    signal.set_wakeup_fd(writer.fileno())
    notifier = QSocketNotifier(reader.fileno(), QSocketNotifier.Type.Read)

    def woken():
        with contextlib.suppress(OSError):
            reader.recv(64)
        quit_application(app)   # aboutToQuit runs shutdown()

    notifier.activated.connect(woken)
    for sig in _shutdown_signals():
        # A handler that does nothing, so that the default action, stopping the
        # process where it stands, is replaced by the wakeup above.
        signal.signal(sig, lambda *_: None)
    return reader, writer, notifier


def make_reader(conn, dispatch):
    """The readyRead slot for one connection: whole lines, one request each.

    A connection delivers itself in pieces - readyRead fires per arrival,
    not per request - so the lines in it are collected whole before any of
    them is handed on: half a JSON object parsed where it stood failed and
    went through as a bare verb, and an empty arrival went through as "",
    which handle() reads as "settings". A peer that never ends a line is
    dropped rather than listened to without end.
    """
    reader = ipc.LineReader()

    def read():
        try:
            lines = reader.feed(conn.readAll())
        except ValueError:
            conn.disconnectFromServer()
            return
        for line in lines:
            request = ipc.parse_request(line.decode("utf-8", "replace"))
            if request is not None:
                dispatch(request)
    return read


def run_app(args):
    autostart = "--autostart" in args
    args = [arg for arg in args if arg != "--autostart"]
    command = args[0] if args else ""

    # Asked before anything is built. The socket is what normally settles this,
    # by being answered - but a launch that finds nobody spends a second
    # building all of the below before it listens, and a second launch inside
    # that gap finds nobody too. The bind that would catch that on Linux
    # succeeds on Windows for both of them, so the question is put to something
    # that can only be answered once.
    claim = ipc.claim_single_instance()
    if not claim.held:
        # Whoever holds it is up by now, so the verb goes to them instead of
        # being lost - which is what a second click of the shortcut meant.
        if not autostart:
            ipc.send(command or "home")
        return 0

    # Before anything Qt runs a slot, so that one which raises is a line on
    # stderr rather than the end of the process.
    install_excepthook()

    app = QApplication(sys.argv)
    app.setApplicationName("Dikte")
    app.setDesktopFileName("dikte")
    # What every window and message box starts with. On Linux the desktop
    # file above is what a window manager looks up; Windows reads none of
    # that and shows its stock icon until something says otherwise.
    app.setWindowIcon(trayicon.application())
    app.setQuitOnLastWindowClosed(False)
    # Before Dikte is built, because building it is what may start a server, and
    # a signal arriving in the middle of that would otherwise take the default
    # action and leave the server behind. A signal this early lands in the
    # socket and is delivered as soon as the event loop starts. Held in a name
    # so that the notifier and its socket outlive this function.
    signal_plumbing = install_signal_handlers(app)  # noqa: F841

    if not QSystemTrayIcon.isSystemTrayAvailable():
        print("dikte: no system tray found, running anyway")

    conf = cfg.Config()
    # Before anything of ours is started: a server from a Dikte that was
    # killed outright is still holding a model in memory.
    ggml.sweep()
    dikte = Dikte(app, conf, build_parts(conf))

    # The face of the application: the home window opens at startup, and
    # lives with the tray after that - closing it puts it away rather than
    # ending anything.
    from home_ui import HomeWindow
    home = HomeWindow(dikte)
    dikte.home = home
    home.history_tab.retry_requested.connect(dikte.retry_dictation)
    if not (autostart and conf["start_in_tray"]
            and QSystemTrayIcon.isSystemTrayAvailable()):
        home.show()

    server = QLocalServer()
    # Qt puts the socket in /tmp, so keep it to this user: commands like
    # "quit" should not be reachable by anyone else on the machine.
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    QLocalServer.removeServer(SERVER_NAME)
    if not server.listen(SERVER_NAME):
        print(f"dikte: could not open the IPC socket: {server.errorString()}")

    serve(server, dikte.handle, dikte.bus)
    app.aboutToQuit.connect(dikte.shutdown)

    # A transcription provider that cannot run yet - a missing API key, a
    # model nobody has downloaded - means nothing can work, so the settings
    # window is the only useful thing to open.
    if command == "settings" or not ready_for(dikte.conf, command):
        dikte.open_settings()
    elif command == "toggle":
        QTimer.singleShot(0, dikte.toggle)
    elif command == "ask":
        QTimer.singleShot(0, dikte.toggle_ask)
    elif command == "meeting":
        QTimer.singleShot(0, dikte.toggle_meeting)

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
