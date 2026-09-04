#!/usr/bin/env python3
"""Dikte: press Ctrl+Space, talk, press again to transcribe, clean up and paste.

This is the application: the tray icon, the state machine, and the socket the
terminal talks to. Every verb it answers is in cli.py, which is also what runs
`dikte.py --help`; the only argument handled here is --gui, which is how the
command line says "there is no instance to talk to, so be one".
"""

import contextlib
import json
import os
import shutil
import signal
import socket
import sys
import threading
import traceback

# A Wayland client cannot place a window in a screen corner, so the indicator
# is drawn through XWayland.
if os.environ.get("XDG_SESSION_TYPE") == "wayland" and os.environ.get("DISPLAY"):
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PyQt6.QtCore import (QObject, QElapsedTimer, QSocketNotifier, QTimer,  # noqa: E402
                          pyqtSignal)
from PyQt6.QtGui import QAction  # noqa: E402
from PyQt6.QtNetwork import QLocalServer, QLocalSocket  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon  # noqa: E402

import api  # noqa: E402
import assistant  # noqa: E402
import audio  # noqa: E402
import cleanup  # noqa: E402
import cli  # noqa: E402
import config as cfg  # noqa: E402
import ggml  # noqa: E402
import hotkey  # noqa: E402
import hub  # noqa: E402
import i18n  # noqa: E402
import ipc  # noqa: E402
import meeting  # noqa: E402
import trayicon  # noqa: E402
import vad  # noqa: E402
from i18n import t  # noqa: E402
from meeting import MeetingPipeline  # noqa: E402
from overlay import Overlay  # noqa: E402
from settings_ui import SettingsWindow  # noqa: E402
from worker import Pipeline  # noqa: E402

SERVER_NAME = ipc.SERVER_NAME
IDLE, RECORDING, BUSY = "idle", "recording", "busy"
# Dictation and a command for the agent are two runs of the same machinery, kept
# apart so that neither waits on the other: an agent can spend a minute thinking,
# and having dictation blocked for that minute is the whole problem. They share
# only the microphone, which is one device and so can serve one of them at a time.
DICTATION, ASK = "dictation", "ask"
# A meeting runs alongside dictation rather than through it: writing up an hour
# of audio takes minutes, and dictation should not be held hostage to it.
MEETING = "meeting"
M_IDLE, M_RECORDING, M_WORKING = "idle", "recording", "working"
# Not a state the meeting is ever in, but the answer a request gets while
# the microphone is being asked (see start_meeting): idle would be wrong.
M_STARTING = "starting"

# The KDE shortcut answers a key press by launching a whole Python process, so
# its toggle lands well after the built-in listener has handled the same press.
# Anything arriving inside this window is that echo, not a second press.
ECHO_MS = 2000

# How long the indicator stays up at the start of a meeting. Long enough to see
# both halves of the waveform move, which is the one check that matters, and
# short enough not to sit in the corner for the rest of the hour.
PEEK_MS = 12000

# The cleanup providers the minutes need a key from, each under the name it is
# refused by; the key getter is the Config method of the provider's own name.
# One table rather than a branch per provider, so the next one to join cleanup
# with a key of its own cannot slip past the check unnoticed - the suite holds
# the table against cleanup.PROVIDERS, and an hour is too long to find out in.
_MINUTES_KEY_PROVIDERS = {
    "openrouter": "OpenRouter",
    "google": "Google AI Studio",
    "zai": "Z.ai",
}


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


def replier(conn):
    """The one answer a connection gets, and then it is done.

    A request that waited for its run may find the terminal gone by the
    time the answer is ready, which is a closed socket and not an error.
    """
    def reply(payload):
        if conn.state() != QLocalSocket.LocalSocketState.ConnectedState:
            return
        conn.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        conn.flush()
        conn.disconnectFromServer()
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


class _ProbeSignal(QObject):
    """The probe thread's one way home.

    The probe is the better part of a second of listening, and the
    first meeting of the day pays the soundcard and numpy imports on
    top of that; run on the interface thread it held the tray, the
    overlay and the socket's answers still for the whole of it. So it
    runs on a thread of its own, which cannot touch Qt - all it does is
    emit, and the queued connection lands the answer on the thread the
    meeting is then started from, or not.
    """

    probed = pyqtSignal(object)

    def __init__(self, arrived, parent=None):
        super().__init__(parent)
        self._arrived = arrived
        self.probed.connect(self._carry)

    def _carry(self, answer):
        self._arrived(answer)


class Dikte:
    # Nobody listening until the socket side is built, and a state change
    # without a listener is still a state change.
    bus = None
    # Whether the built-in listener has been retired for this session. The
    # retire writes nothing, so a reload reads the setting back on from the
    # file, and without remembering that here the reload would start the
    # listener again and undo the promise the tray showed. Only a fresh
    # instance of the application starts clear of it.
    _listener_retired = False
    # Whether a microphone probe is out answering for a start_meeting,
    # so a second start behind it cannot put a second probe - or a
    # second recorder - on the same microphone. A class default because
    # the starts are also reached from instances built bare.
    _meeting_probing = False
    # The same bare-instance default for the flag shutdown raises: a
    # probe answered into a shutdown must be dropped, not obeyed.
    _quitting = False

    # The relay carrying the running probe's answer, held here because
    # an unreferenced QObject is collected with its queued answer still
    # in it - and the meeting would then quietly never start.
    _probe_signal = None

    def __init__(self, app):
        self.app = app
        self.conf = cfg.Config()
        self.state = IDLE
        self.ask_state = IDLE
        # Which of the two the microphone is currently serving, or None.
        self.recorder_owner = None
        self.meeting_state = M_IDLE
        self.meeting_base = ""
        # The base of the run the working state is about, so a finished or a
        # failure arriving from any other run can be told from the real one.
        self._working_base = ""
        self.meeting_message = ""
        self.settings_window = None
        self._quitting = False
        # A request that asked to be told how its run ended waits in here until
        # the run gets there, keyed by which of the three it was waiting on.
        self._waiters = {}
        # Whether the next run pastes, when the request said so instead of
        # leaving it to the setting.
        self.paste_override = {}
        self._tray_connected = False
        # Which recording is the current one, so a timer set for the run that
        # started it cannot stop the one that came after.
        self._run_id = 0
        # What a subscriber is told, carried over from the worker threads the
        # events start in and written only on this one.
        self.bus = EventBus()

        self.overlay = Overlay(self.conf["overlay_corner"])
        # The agent's indicator sits on top of the dictation one when both are
        # up, and drops into the corner when it is alone there.
        self.ask_overlay = Overlay(self.conf["overlay_corner"], below=self.overlay,
                                   dismissable=True)
        self.recorder = audio.Recorder()
        self.pipeline = Pipeline(self.conf)
        self.ask_pipeline = Pipeline(self.conf)
        self.meeting_recorder = audio.MeetingRecorder()
        self.meetings = MeetingPipeline(self.conf)
        self.evdev = hotkey.listener()
        # Before anything of ours is started: a server from a Dikte that was
        # killed outright is still holding a model in memory.
        ggml.sweep()

        self.recorder.level.connect(self._on_level)
        self.recorder.stopped.connect(self._on_recorded)
        self.recorder.failed.connect(self._on_recorder_error)
        self.pipeline.stage.connect(self.overlay.show_busy)
        self.pipeline.finished.connect(self._on_finished)
        self.pipeline.failed.connect(self._on_error)
        self.ask_pipeline.stage.connect(self.ask_overlay.show_busy)
        self.ask_pipeline.finished.connect(self._on_ask_finished)
        self.ask_pipeline.failed.connect(self._on_ask_error)
        self.ask_pipeline.cancelled.connect(self._on_ask_cancelled)
        self.meeting_recorder.levels.connect(self._on_meeting_levels)
        self.meeting_recorder.stopped.connect(self._on_meeting_recorded)
        self.meeting_recorder.died.connect(self._on_meeting_died)
        self.meeting_recorder.failed.connect(self._on_meeting_error)
        self.meetings.progress.connect(self._on_meeting_progress)
        self.meetings.finished.connect(self._on_meeting_finished)
        self.meetings.failed.connect(self._on_meeting_failed)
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
        self.last_toggle = QElapsedTimer()
        self.last_evdev = {}
        self.ticker = QTimer()
        self.ticker.setInterval(100)
        self.ticker.timeout.connect(self._tick)
        self.meeting_ticker = QTimer()
        self.meeting_ticker.setInterval(500)
        self.meeting_ticker.timeout.connect(self._meeting_tick)

        self.tray = QSystemTrayIcon()
        self._apply_settings()
        self.tray.show()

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

        self.settings_action = QAction(t("Settings…"), self.menu)
        self.settings_action.triggered.connect(self.open_settings)
        self.menu.addAction(self.settings_action)

        self.restart_action = QAction(t("Restart"), self.menu)
        self.restart_action.triggered.connect(self.restart)
        self.menu.addAction(self.restart_action)
        self.menu.addSeparator()

        self.quit_action = QAction(t("Quit"), self.menu)
        self.quit_action.triggered.connect(self.app.quit)
        self.menu.addAction(self.quit_action)

        self.tray.setContextMenu(self.menu)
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
        if self.ask_state == RECORDING:
            self._toggle_ask()
        else:
            self._toggle()

    def _set_icon(self, name):
        # The desktop's own icon where there is one, and a drawn one where
        # there is not. Both branches used to ask a theme, and a platform with
        # no theme has no answer to either: the tray got a blank square.
        self.tray.setIcon(trayicon.icon(name))

    # ---- state ----------------------------------------------------------

    @property
    def recording(self):
        """True while the microphone is serving either of the two.

        Read off the states rather than off recorder_owner, which outlives the
        recording: it is still set between stop() and the audio arriving, and
        the microphone is free in that gap.
        """
        return RECORDING in (self.state, self.ask_state)

    def _set_state(self, state):
        self.state = state
        self._announce({"event": "state", "kind": DICTATION, "state": state})
        self._refresh_tray()

    def _set_ask_state(self, state):
        self.ask_state = state
        self._announce({"event": "state", "kind": ASK, "state": state})
        self._refresh_tray()

    def _set_meeting_state(self, state):
        self.meeting_state = state
        if state != M_WORKING:
            # No run is being waited on anymore, so there is no base left
            # for a late answer to match itself against.
            self._working_base = ""
            self.meeting_message = ""
        self._announce({"event": "state", "kind": MEETING, "state": state})
        self._refresh_tray()

    def _announce(self, event):
        """Say it to whoever subscribed; there is often nobody."""
        if self.bus is not None:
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
        labels = {
            IDLE: ("Start recording", "audio-input-microphone", "Dikte: ready"),
            RECORDING: ("Stop and transcribe", "media-record", "Dikte: recording"),
            BUSY: ("Working…", "view-refresh", "Dikte: working"),
        }
        label, icon, tip = labels[self.state]
        agent = assistant.display_name(self.conf)

        self.toggle_action.setText(t(label))
        # Free while the other one is thinking, blocked only while it is holding
        # the microphone.
        self.toggle_action.setEnabled(
            self.state == RECORDING or (self.state == IDLE and not self.recording)
        )
        asked = i18n.name(agent, "dative")
        self.ask_action.setText(
            t("Stop and ask {name}", name=asked) if self.ask_state == RECORDING
            else t("Ask {name}", name=asked)
        )
        self.ask_action.setEnabled(
            self.ask_state == RECORDING
            or (self.ask_state == IDLE and not self.recording)
        )
        self.reset_action.setEnabled(self.ask_state != BUSY)
        self.cancel_action.setEnabled(self.recording)
        # A command to the agent is the one job long enough to be worth calling
        # off once it is already running.
        self.ask_cancel_action.setText(
            t("Stop {name}", name=i18n.name(agent, "accusative"))
        )
        self.ask_cancel_action.setEnabled(self.ask_state == BUSY)

        # The agent speaks through the icon only when dictation has nothing to
        # say, since dictation is the one being waited on in front of a screen.
        if self.state == IDLE and self.ask_state != IDLE:
            if self.ask_state == RECORDING:
                icon, tip = "media-record", "Dikte: recording for Claude"
            else:
                icon, tip = "view-refresh", "Dikte: talking to Claude"

        meeting_labels = {
            M_IDLE: "Record a meeting",
            M_RECORDING: "End the meeting and write it up",
            M_WORKING: "Writing the meeting up…",
        }
        self.meeting_action.setText(t(meeting_labels[self.meeting_state]))
        self.meeting_action.setEnabled(self.meeting_state != M_WORKING)
        self.meeting_cancel_action.setEnabled(self.meeting_state == M_RECORDING)
        # The one part of a meeting that can still be called off once it is
        # recorded: the minutes are minutes of waiting with nothing to show.
        self.meeting_work_cancel_action.setEnabled(self.meeting_state == M_WORKING)

        # A meeting speaks last: it runs for an hour and then works for minutes,
        # so it would otherwise own the icon for most of the day.
        if self.state == IDLE and self.ask_state == IDLE and self.meeting_state != M_IDLE:
            if self.meeting_state == M_RECORDING:
                icon, tip = "media-record", t("Dikte: in a meeting")
            else:
                icon = "view-refresh"
                tip = self.meeting_message or t("Dikte: writing the meeting up")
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

    def toggle_meeting(self):
        self._external("meeting", self._toggle_meeting)

    def cancel(self):
        self._external("cancel", self._cancel)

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
        handler()

    def _on_evdev(self, name):
        timer = self.last_evdev.get(name)
        if timer is None:
            timer = self.last_evdev[name] = QElapsedTimer()
        timer.restart()
        handlers = {"meeting": self._toggle_meeting, "ask": self._toggle_ask,
                    "cancel": self._cancel}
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
                "ask-cancel": self.cancel_ask,
                "ask-reset": self.reset_conversation,
                "meeting-cancel": self.cancel_meeting,
                "meeting-work-cancel": self.cancel_meeting_work,
                "settings": self.open_settings,
                "reload": self.reload_settings,
                "restart": self.restart,
                "quit": self.app.quit,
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
        before = self.state
        # Only a request that said something about pasting changes it, so that
        # the stop half of a `start --paste` does not undo the start half.
        if "paste" in request:
            self.paste_override[DICTATION] = request["paste"]
        if cmd == "toggle":
            self.toggle()
        elif cmd == "stop":
            self.stop()
        else:
            self.start()
            seconds = float(request.get("seconds") or 0)
            if seconds > 0 and self.state == RECORDING:
                run = self._run_id
                QTimer.singleShot(int(seconds * 1000), lambda: self._auto_stop(run))
        self._answer(DICTATION, before, self.state, request, reply)

    def _ask_request(self, request, reply):
        before = self.ask_state
        if "paste" in request:
            self.paste_override[ASK] = request["paste"]
        self.toggle_ask()
        self._answer(ASK, before, self.ask_state, request, reply)

    def _meeting_request(self, cmd, request, reply):
        before = self.meeting_state
        if cmd == "meeting":
            self.toggle_meeting()
        elif cmd == "meeting-start":
            self.start_meeting()
        else:
            self.stop_meeting()
        # A start is under way for as long as the microphone is being asked
        # (see start_meeting), and the state has not moved yet: a request
        # that waits is kept for the answer rather than told nothing was
        # started, and one that does not is told what is happening.
        after = M_STARTING if self._meeting_probing else self.meeting_state
        self._answer(MEETING, before, after, request, reply)

    def _answer(self, kind, before, after, request, reply):
        """Reply now, or once the run this request set going is over."""
        if not request.get("wait"):
            reply({"ok": True, "state": after})
        elif after == before:
            # Nothing moved: the microphone is held by the other one, or this
            # one is still working, or there was nothing to stop. Say so rather
            # than wait for a run that was never started.
            reply({"ok": False, "state": after,
                   "error": f"nothing was started; {kind} is {after}"})
        else:
            self._waiters.setdefault(kind, []).append(reply)

    def _settle(self, kind, payload):
        """Tell whoever was waiting on this run how it ended."""
        for reply in self._waiters.pop(kind, []):
            reply(payload)

    def _auto_stop(self, run):
        """The end of a `record --seconds`, if that recording is still the one."""
        if self._run_id == run and self.state == RECORDING:
            self.stop()

    def status(self):
        return {
            "ok": True,
            "running": True,
            "dictation": self.state,
            "ask": self.ask_state,
            "meeting": self.meeting_state,
            "meeting_base": self.meetings.running_base,
            "meeting_message": self.meeting_message,
            "agent": assistant.display_name(self.conf),
            "provider": assistant.provider(self.conf),
            "listener": self.evdev.running,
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
        if self.state == RECORDING:
            self.stop()
        elif self.state == IDLE:
            self.start()
        # a request during its own BUSY is ignored; nothing queues up

    def _toggle_ask(self):
        if self._repeated():
            return
        if self.ask_state == RECORDING:
            self.stop_ask()
        elif self.ask_state == IDLE:
            self.start_ask()

    def _repeated(self):
        if self.last_toggle.isValid() and self.last_toggle.elapsed() < 400:
            return True
        self.last_toggle.restart()
        return False

    def start(self):
        # An owner still set is audio on its way from the last stop: the
        # finisher writing it, or its `stopped` queued and not yet arrived.
        # A start taken then would be handed that audio as its own.
        if self.state != IDLE or self.recording or self.recorder_owner:
            return
        if not self._begin_recording(DICTATION):
            return
        self.overlay.show_recording()
        self._set_state(RECORDING)
        self._prewarm_for_recording()

    def start_ask(self):
        if self.ask_state != IDLE or self.recording or self.recorder_owner:
            return
        if not self._begin_recording(ASK):
            return
        self.ask_overlay.show_recording(asking=True)
        self._set_ask_state(RECORDING)
        self._prewarm_for_recording()

    def _begin_recording(self, owner):
        """One microphone, so one of the two holds it at a time.

        True when the recorder took it. False when it refused, with nothing
        of this start left behind: a start taken for a recording went to
        recording with no recorder under it, and the press after it
        "stopped" that into a busy nothing ever ended.
        """
        self.recorder_owner = owner
        self._run_id += 1
        self.elapsed.restart()
        self.ticker.start()
        # A fresh watch per recording: the last one's floor says nothing
        # about this one's room. Meetings are left out on purpose - an hour
        # of one is half the other side talking, which is not silence to
        # anybody who wants the minutes.
        self.silence = vad.SilenceWatch(self.conf["speech_margin_db"],
                                        self.conf["vad_stop_seconds"],
                                        self.conf["silence_db"])
        if self.recorder.start(self.conf["mic_target"], self.conf["max_seconds"]):
            return True
        # Refused. A missing program has said so through `failed`, which
        # already put the owner back; a stop still finishing says nothing,
        # and the press did nothing - the next one will.
        self.ticker.stop()
        self.recorder_owner = None
        self.paste_override.pop(owner, None)
        return False

    def _prewarm_for_recording(self):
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
        if self.conf["transcribe_provider"] == "local":
            servers.append(ggml.whisper)
        if self.conf["cleanup_enabled"] and cleanup.provider(self.conf) == "local":
            servers.append(ggml.llm)

        def warm():
            for server in servers:
                try:
                    server.serve()
                except Exception:
                    pass  # The request that needs it reports the real error.

        if servers:
            threading.Thread(target=warm, daemon=True).start()

    def stop(self):
        if self.state != RECORDING:
            return
        self.ticker.stop()
        self._set_state(BUSY)
        self.overlay.show_busy(t("Transcribing…"))
        self.recorder.stop()

    def stop_ask(self):
        if self.ask_state != RECORDING:
            return
        self.ticker.stop()
        self._set_ask_state(BUSY)
        self.ask_overlay.show_busy(t("Transcribing…"))
        self.recorder.stop()

    def _cancel(self):
        """Throw away whichever recording is running."""
        if not self.recording:
            return
        asking = self.ask_state == RECORDING
        self.ticker.stop()
        self.recorder.cancel()
        self.recorder_owner = None
        # Only the run that ended: the two go on side by side, so the answer a
        # waiting one was given has to survive the other being thrown away.
        self.paste_override.pop(ASK if asking else DICTATION, None)
        # What goes over the socket is read by a program as often as by a
        # person, so it stays in one language; only what a run itself said
        # travels through translated.
        dropped = {"ok": False, "cancelled": True, "error": "cancelled"}
        if asking:
            self.ask_overlay.dismiss()
            self._set_ask_state(IDLE)
            self._settle(ASK, dropped)
        else:
            self.overlay.dismiss()
            self._set_state(IDLE)
            self._settle(DICTATION, dropped)

    def cancel_ask(self):
        """Call off the agent, whether it is still recording or already working."""
        if self.ask_state == RECORDING:
            self._cancel()
        elif self.ask_state == BUSY:
            self.ask_overlay.show_busy(t("Stopping…"))
            self.ask_pipeline.cancel()

    def reset_conversation(self):
        """Drop the thread Claude has been following, so the next command starts
        a conversation of its own."""
        assistant.clear_session()
        self.ask_overlay.show_done(
            t("{name} starts fresh next time.",
              name=assistant.display_name(self.conf)), 2500
        )

    def _recording_overlay(self):
        return self.ask_overlay if self.recorder_owner == ASK else self.overlay

    def _on_level(self, level):
        self._recording_overlay().push_level(level)
        self.silence.feed(level, self.elapsed.elapsed() / 1000.0)

    def _tick(self):
        seconds = self.elapsed.elapsed() / 1000.0
        self._recording_overlay().set_seconds(seconds)
        # The second way a recording ends, alongside the longest-it-may-be
        # one above: the user said everything they wanted, and the silence
        # said so.
        if seconds >= self.conf["max_seconds"] or self.silence.should_stop(seconds):
            (self.stop_ask if self.recorder_owner == ASK else self.stop)()

    # ---- meetings ---------------------------------------------------------

    def _toggle_meeting(self):
        if self.meeting_state == M_IDLE:
            self.start_meeting()
        elif self.meeting_state == M_RECORDING:
            self.stop_meeting()

    def start_meeting(self):
        # A probe already out for a start keeps its place: a second press
        # while it listens must not put a second probe, or a second
        # recorder, on the same microphone.
        if self.meeting_state != M_IDLE or self._meeting_probing:
            return
        # Asked here rather than found out at the end. A meeting is written up
        # by who said what and when, so a provider that answers without times
        # cannot finish one - and the refusal used to arrive after the hour
        # had already been sat through, in a message about subtitles.
        target = self.conf.transcribe_target()
        if not api.gives_timestamps(target.provider):
            self._report(t(
                "{service} returns the words without timestamps, and a meeting "
                "needs them to tell who said what. Pick another provider under "
                "Settings → API and models before recording.",
                service=target.service), self.overlay)
            return
        # The minutes are written by whoever cleans the transcript up, so
        # what a meeting needs before it is worth sitting through is down to
        # that setting: an OpenRouter key, the Google key the speech may
        # already be using, the Z.ai key a coding plan opens, or the CLI a
        # provider runs. The local model is asked for itself at write-up
        # time, where a failure lands on the row and can be retried;
        # everything else is checked here, because finding it out at the
        # end costs the whole hour.
        who = cleanup.provider(self.conf)
        service = _MINUTES_KEY_PROVIDERS.get(who, "")
        if service and not getattr(self.conf, f"{who}_key")():
            self._report(t(
                "Writing up a meeting is done by {service}, and there is "
                "no key for it. Add one under Settings → API and models "
                "before recording.", service=service), self.overlay)
            return
        binary = cleanup.executable(who)
        if binary and not shutil.which(binary):
            self._report(t(
                "The minutes are written by whoever cleans the transcript "
                "up, and {binary} is not installed. Install it, or have "
                "OpenRouter clean up instead, under Settings → API and "
                "models.", binary=binary), self.overlay)
            return
        # The last thing asked before the hour is given to it: whether the
        # microphone is carrying anything at all. One muted at the operating
        # system records digital silence happily for as long as the meeting
        # runs - a real recording, found out to be an empty one only with
        # the minutes. A fraction of a second of the mic the meeting would
        # use answers beforehand. A probe that merely errors says nothing
        # either way, so it is stepped over: a meeting that cannot start
        # for a real reason will say so in its own words when it tries.
        # The grab takes as long as it listens and the first meeting pays
        # the soundcard imports besides, so it runs on a thread of its own
        # and the answer comes back through a queued signal: the tray, the
        # overlay and the socket's answers stay live while the microphone
        # is being asked, and the meeting starts the moment it has
        # answered - and not one moment before.
        self._meeting_probing = True
        target = self.conf["meeting_mic_target"] or self.conf["mic_target"]
        signal = self._probe_signal = _ProbeSignal(self._on_mic_probed)

        def listen():
            try:
                probe = audio.mic_probe(target)
            except OSError:
                probe = None
            signal.probed.emit(probe)

        threading.Thread(target=listen, daemon=True).start()

    def _on_mic_probed(self, probe):
        """The microphone's answer, carried back to the interface thread;
        the meeting is started here, or refused here, or dropped here."""
        self._meeting_probing = False
        self._probe_signal = None  # carried; the relay may go
        # A stale answer must not start a meeting: while the microphone
        # was being asked, the state moved on by another road or the
        # whole instance is on its way out, and either way this answer
        # is about a start that is no longer anybody's to make.
        if self._quitting or self.meeting_state != M_IDLE:
            self._settle(MEETING, {
                "ok": False, "state": self.meeting_state,
                "error": ("nothing was started; dikte is quitting"
                          if self._quitting else
                          f"nothing was started; meeting is {self.meeting_state}")})
            return
        if probe is not None and not probe.ok:
            message = t(
                "The microphone is coming through as silence, so the "
                "meeting was not started. Check the mute key, the headset, "
                "and Settings → Meeting, then try again.")
            self._report(message, self.overlay)
            self._settle(MEETING, {"ok": False, "state": M_IDLE, "error": message})
            return
        base = meeting.new_base()
        _, wav_path = cfg.meeting_paths(base)
        self.meeting_recorder.start(
            str(wav_path),
            self.conf["meeting_mic_target"] or self.conf["mic_target"],
            self.conf["meeting_system_target"],
            self.conf["meeting_max_seconds"],
        )
        if not self.meeting_recorder.active:
            return  # start() has already said what went wrong
        self.meeting_base = base
        self.meeting_elapsed.restart()
        self.meeting_ticker.start()
        self.overlay.show_meeting()
        QTimer.singleShot(PEEK_MS, self._conceal_meeting_overlay)
        self._set_meeting_state(M_RECORDING)
        self._prewarm_for_recording()

    def stop_meeting(self):
        if self.meeting_state != M_RECORDING:
            return
        self.meeting_ticker.stop()
        # The run the working state is about to wait on.
        self._working_base = self.meeting_base
        self._set_meeting_state(M_WORKING)
        self.overlay.show_busy(t("Ending the meeting…"))
        self.meeting_recorder.stop()

    def cancel_meeting(self):
        if self.meeting_state != M_RECORDING:
            return
        self.meeting_ticker.stop()
        self.meeting_recorder.cancel()
        if self.overlay.state == "meeting":
            self.overlay.dismiss()
        self._set_meeting_state(M_IDLE)
        self._settle(MEETING, {"ok": False, "cancelled": True, "error": "cancelled"})

    def cancel_meeting_work(self):
        """Stop the minutes being written; the transcript is kept for a retry."""
        # Stopped is not failed, so the run ends without a signal and the state
        # is settled here rather than waited on. The pipeline is told first and
        # whatever the state: a run started from Settings is the same pipeline.
        self.meetings.stop()
        if self.meeting_state != M_WORKING:
            return
        self._set_meeting_state(M_IDLE)
        self._settle(MEETING, {"ok": False, "cancelled": True, "error": "cancelled"})

    def _conceal_meeting_overlay(self):
        if self.overlay.state == "meeting":
            self.overlay.dismiss()

    def _on_meeting_levels(self, mine, theirs):
        self.overlay.push_levels(mine, theirs)

    def _meeting_tick(self):
        seconds = self.meeting_elapsed.elapsed() / 1000.0
        if self.overlay.state == "meeting":
            self.overlay.set_seconds(seconds)
        if self.state == IDLE:
            self.tray.setToolTip(
                t("Dikte: in a meeting ({time})", time=_clock(seconds))
            )
        if seconds >= self.conf["meeting_max_seconds"]:
            self.stop_meeting()

    def _on_meeting_recorded(self, path, duration):
        entry = meeting.new_entry(self.meeting_base, duration)
        try:
            cfg.save_meeting(entry)
        except OSError as exc:
            self._on_meeting_failed(entry["base"], str(exc))
            return
        # On the way out there is no time to write anything up; the recording is
        # on disk and listed, and the Minutes tab can pick it up next time.
        if self._quitting:
            return
        if not self.meetings.run(entry):
            self._set_meeting_state(M_IDLE)
            self._settle(MEETING, {
                "ok": False, "base": entry["base"],
                "error": "recording saved, but the previous meeting is still "
                         "being written up",
            })
            self.tray.showMessage(
                "Dikte",
                t("Recording saved. The previous meeting is still being written "
                  "up, so start this one from Settings → Minutes when it is done."),
                QSystemTrayIcon.MessageIcon.Information, 10000,
            )
            return
        self.overlay.show_done(t("Meeting recorded, writing it up…"), 4000)

    def _on_meeting_progress(self, _base, message):
        self.meeting_message = message
        if self.state == IDLE and self.meeting_state == M_WORKING:
            self.tray.setToolTip(message)

    def _on_meeting_finished(self, base, title):
        # A stopped run can still come back with an answer - the CLI providers
        # cannot be interrupted - and one from another run, or after the
        # waiting was called off, is not this run's to end.
        if self.meeting_state != M_WORKING or base != self._working_base:
            return
        self._set_meeting_state(M_IDLE)
        doc_path, _ = cfg.meeting_paths(base)
        self._settle(MEETING, {"ok": True, "base": base, "title": title,
                               "path": str(doc_path)})
        self.overlay.show_done(t("Meeting written up: {title}", title=title), 5000)
        self.tray.showMessage(
            t("Dikte: the meeting is written up"), f"{title}\n{doc_path}",
            QSystemTrayIcon.MessageIcon.Information, 10000,
        )

    def _on_meeting_failed(self, base, error):
        # The same door, for the failure of a run nobody is waiting on.
        if self.meeting_state != M_WORKING or base != self._working_base:
            return
        self._set_meeting_state(M_IDLE)
        self._settle(MEETING, {"ok": False, "base": base, "error": error})
        first_line = error.strip().splitlines()[0]
        self.overlay.show_error(t("Meeting failed: {error}", error=first_line))
        self.tray.showMessage(
            t("Dikte: the meeting could not be written up"),
            t("{error}\n\nThe recording has been kept. Settings → Minutes can "
              "try again.", error=error),
            QSystemTrayIcon.MessageIcon.Warning, 12000,
        )

    def _on_meeting_error(self, message):
        """The recorder itself could not run."""
        self.meeting_ticker.stop()
        if self.overlay.state == "meeting":
            self.overlay.dismiss()
        self._set_meeting_state(M_IDLE)
        self._settle(MEETING, {"ok": False, "error": message})
        # Reported where a dictation's error is, and no more than that: it
        # went through _on_error once, which set the dictation to idle and
        # told its waiting request the meeting's error, with the dictation's
        # own run still going underneath.
        self._report(message, self.overlay)

    def _on_listener_error(self, message):
        """The shortcut listener could not run, or was refused a key. Said
        on the dictation's indicator, since that is what the key starts; the
        dictation that may be running is not touched."""
        self._report(message, self.overlay)

    def _on_meeting_died(self):
        if self.meeting_state != M_RECORDING:
            return
        self.tray.showMessage(
            "Dikte",
            t("The recording stopped on its own; the sound device may have gone "
              "away. Keeping what was captured."),
            QSystemTrayIcon.MessageIcon.Warning, 10000,
        )
        self.stop_meeting()

    def _on_recorded(self, wav_path, duration, rms_values):
        owner, self.recorder_owner = self.recorder_owner, None
        wants_paste = self.paste_override.pop(owner, None)
        if owner == ASK:
            self.ask_pipeline.run(wav_path, duration, rms_values, ask=True,
                                  paste=wants_paste)
        else:
            self.pipeline.run(wav_path, duration, rms_values, paste=wants_paste)

    def _on_finished(self, _raw, text, warning):
        if warning:
            # The text was still pasted, but cleanup did not run. Say so loudly:
            # a rejected key otherwise looks exactly like working dictation.
            self.overlay.show_warning(
                t("Pasted raw, cleanup failed: {error}", error=warning.splitlines()[0])
            )
            self.tray.showMessage(
                t("Dikte: cleanup failed"), warning,
                QSystemTrayIcon.MessageIcon.Warning, 10000,
            )
        else:
            action = t("Pasted") if self.conf["auto_paste"] else t("Copied")
            self.overlay.show_done(
                t("{action}: {preview}", action=action, preview=_preview(text))
            )
        self._set_state(IDLE)
        self._settle(DICTATION, {"ok": True, "text": text, "raw": _raw,
                                 "warning": warning})

    def _on_ask_finished(self, _raw, text, warning):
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
        self._set_ask_state(IDLE)
        self._settle(ASK, {"ok": True, "answer": text, "question": _raw,
                           "warning": warning, "agent": agent})

    def _on_ask_cancelled(self):
        self.ask_overlay.show_done(t("Stopped."), 2000)
        self._set_ask_state(IDLE)
        self._settle(ASK, {"ok": False, "cancelled": True, "error": "stopped"})

    def _on_recorder_error(self, message):
        """The microphone itself could not run, so it belongs to whoever asked."""
        owner, self.recorder_owner = self.recorder_owner, None
        self.paste_override.pop(owner, None)
        self.ticker.stop()
        (self._on_ask_error if owner == ASK else self._on_error)(message)

    def _on_error(self, message):
        self._report(message, self.overlay)
        self._set_state(IDLE)
        self._settle(DICTATION, {"ok": False, "error": message})

    def _on_ask_error(self, message):
        self._report(message, self.ask_overlay)
        self._set_ask_state(IDLE)
        self._settle(ASK, {"ok": False, "error": message})

    def _report(self, message, overlay):
        first_line = message.strip().splitlines()[0]
        overlay.show_error(first_line)
        if len(message) > len(first_line):
            self.tray.showMessage("Dikte", message, QSystemTrayIcon.MessageIcon.Warning, 8000)

    # ---- settings ---------------------------------------------------------

    def open_settings(self):
        if self.settings_window is None:
            self.settings_window = SettingsWindow(self.conf, self.meetings)
            self.settings_window.applied.connect(self._apply_settings)
            self.settings_window.finished.connect(self._settings_closed)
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
        else:
            ggml.whisper.stop()      # give the memory back when it is not in use
        if self.conf.uses_local_llm():
            if self.conf["local_llm_preload"] and self.conf.local_llm_ready():
                wanted.append((ggml.llm, "llama"))
        else:
            ggml.llm.stop()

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
        self.overlay.corner = self.conf["overlay_corner"]
        self.ask_overlay.corner = self.conf["overlay_corner"]
        self._apply_local()
        self._build_tray()
        self._refresh_tray()
        if not self._listener_retired and (
                self.conf["evdev_hotkey"] or hotkey.listener_required()):
            self.evdev.start({name: self.conf[spec.setting]
                              for name, spec in hotkey.SHORTCUTS.items()})
        else:
            self.evdev.stop()

    def restart(self):
        """Replace this process with a fresh one, picking up code and settings."""
        if self.settings_window is not None:
            self.settings_window.close()
        self.shutdown()
        QLocalServer.removeServer(SERVER_NAME)
        ipc.relaunch("--gui")

    def shutdown(self):
        self._quitting = True
        self.evdev.stop()
        if self.recording:
            self.recorder.cancel()
        elif self.state == BUSY or self.ask_state == BUSY:
            # A stop has been asked for and its finishing is still running on
            # the daemon thread: the WAV it is writing is the dictation, and
            # the loop the announcement of it was queued for is about to be
            # gone. Waited for here, bounded, so the file lands on disk even
            # though nobody is left to hear about it.
            self.recorder.wait_finished()
        # A meeting in progress is closed properly rather than thrown away: the
        # WAV ends up valid and listed, ready to be written up after the restart.
        if self.meeting_state == M_RECORDING:
            self.meeting_ticker.stop()
            self.meeting_recorder.stop()
        self.overlay.dismiss()
        self.ask_overlay.dismiss()
        # Also on the restart path, which replaces the process without ever
        # reaching atexit and would otherwise leave the models in memory.
        ggml.stop_all()
        self.tray.hide()


def _preview(text):
    line = text.replace("\n", " ")
    return line[:48] + ("…" if len(line) > 48 else "")


def _clock(seconds):
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours}:{minutes:02d}:{secs:02d}" if hours
            else f"{minutes}:{secs:02d}")


def main():
    argv = sys.argv[1:]
    # Anything typed at a terminal is the command line's business, including
    # --help and the verbs that only need a message sent. It comes back here
    # with --gui when it turns out there is no instance to send one to.
    if "--gui" not in argv:
        return cli.run(argv)
    return run_app([arg for arg in argv if arg != "--gui"])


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
        app.quit()          # aboutToQuit runs shutdown()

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
        ipc.send(command or "settings")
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

    dikte = Dikte(app)

    server = QLocalServer()
    # Qt puts the socket in /tmp, so keep it to this user: commands like
    # "quit" should not be reachable by anyone else on the machine.
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    QLocalServer.removeServer(SERVER_NAME)
    if not server.listen(SERVER_NAME):
        print(f"dikte: could not open the IPC socket: {server.errorString()}")

    serve(server, dikte.handle, dikte.bus)
    app.aboutToQuit.connect(dikte.shutdown)

    # No key for the chosen transcription provider means nothing can work yet,
    # so the settings window is the only useful thing to open.
    # A transcription provider that cannot run yet, whether that is a missing
    # API key or a model nobody has downloaded, means nothing can work, so the
    # settings window is the only useful thing to open.
    if command == "settings" or not dikte.conf.transcribe_ready():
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
