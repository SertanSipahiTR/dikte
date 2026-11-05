"""The meetings and Teams: what the meeting machines are told when the runs move.

A meeting runs alongside dictation rather than through it, and so does the
code for it: the meeting recorder, the pipeline that writes the minutes up,
the Teams watcher and its card, and what each is told, live here, apart
from the Dikte class in dikte.py that builds this and keeps the public
entry points the socket, the tray and the home window call. The rules of
the meeting machine are RunState's, as the others' are.

What the meetings share with the rest of the application - the config, the
runs, the indicator, the tray, the cues, the home window, the report and
the announcement - is the application's, and is reached through it every
time it is used, never kept here.
"""

import copy
import datetime
import pathlib
import shutil
import sys
import threading
import time

from PyQt6.QtCore import QElapsedTimer, QTimer, Qt
from PyQt6.QtWidgets import QMessageBox, QSystemTrayIcon

import api
import cleanup
import config as cfg
import meeting
import outlook
import teams
from i18n import t
from runstate import IDLE, M_RECORDING, M_WORKING, MEETING

# How long the indicator stays up at the start of a meeting. Long enough to see
# both halves of the waveform move, which is the one check that matters, and
# short enough not to sit in the corner for the rest of the hour.
PEEK_MS = 12000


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


def _clock(seconds):
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return (f"{hours}:{minutes:02d}:{secs:02d}" if hours
            else f"{minutes}:{secs:02d}")


class MeetingController:
    """The meeting and Teams half of the application.

    `app` is the Dikte this belongs to, and `parts` the machines it was
    built on, of which the meeting recorder, the minutes pipeline, the
    Teams watcher and its card are this half's.
    """

    def __init__(self, app, parts):
        self.app = app
        self.meeting_recorder = parts.meeting_recorder
        self.meetings = parts.meetings
        self.teams = parts.teams
        self.teams_card = parts.teams_card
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
        # What a subscriber hears of the meeting's steps: said through the
        # application's bus, after the tray has been told, so a step reached
        # inside a worker thread is still written on the GUI thread.
        self.meetings.progress.connect(self._announce_meeting_progress)
        self.meetings.finished.connect(self._announce_meeting_finished)
        self.meetings.failed.connect(self._announce_meeting_failed)

        self.meeting_elapsed = QElapsedTimer()
        self._meeting_finishing = False
        self._minutes_retry = False
        self.meeting_ticker = QTimer()
        self.meeting_ticker.setInterval(500)
        self.meeting_ticker.timeout.connect(self._meeting_tick)

    def _announce_meeting_progress(self, base, message):
        self.app._announce({"event": "meeting", "phase": "progress",
                            "base": base, "message": message})

    def _announce_meeting_finished(self, base, title):
        self.app._announce({"event": "meeting", "phase": "finished",
                            "base": base, "title": title})

    def _announce_meeting_failed(self, base, error):
        self.app._announce({"event": "meeting", "phase": "failed",
                            "base": base, "error": error})

    # ---- meetings ---------------------------------------------------------

    def toggle_meeting(self):
        if self.app.runs.meeting_recording:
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
        conf = self.app.conf
        target = conf.meeting_target()
        if not conf.meeting_ready() and target.provider == "custom":
            return t(
                "{service} has no address it can be reached at. Set an https:// "
                "address under Settings → API and models before recording.",
                service=target.service)
        if not conf.meeting_ready():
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
        cleaner = cleanup.CLEANERS[cleanup.provider(conf)]
        if cleaner.key and not conf.api_key(cleaner.key):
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
        app = self.app
        if (app.runs.meeting_recording or app.runs.quitting
                or self._meeting_finishing):
            return
        problem = self._meeting_readiness()
        if problem:
            app._report(problem, app.overlay)
            return
        if mic_target is None:
            mic_target = app.conf["meeting_mic_target"] or app.conf["mic_target"]
        if system_target is None:
            system_target = app.conf["meeting_system_target"]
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
            app._report(message, app.overlay)
            return message
        _, wav_path = cfg.meeting_paths(base)
        app.cues.cancel()
        started = self.meeting_recorder.start(
            str(wav_path), mic_target, system_target,
            app.conf["meeting_max_seconds"],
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
        app.overlay.show_meeting()
        QTimer.singleShot(PEEK_MS, self._conceal_meeting_overlay)
        if self._meeting_alert is not None:
            self._meeting_alert.close()
        app.runs.meeting_started(base)
        app._prewarm_for_recording(meeting=True)

    def stop_meeting(self):
        self._stop_meeting()

    def _stop_meeting(self, told_by_teams=False):
        runs = self.app.runs
        if not runs.stop_meeting():
            return
        self._meeting_recording_over(told_by_teams)
        self.meeting_ticker.stop()
        if runs.state == IDLE and not runs.meeting_recording_error:
            self.app.overlay.show_busy(t("Ending the meeting…"))
        self._meeting_finishing = True
        self.meeting_recorder.stop()

    def cancel_meeting(self):
        if self.app.runs.meeting_state != M_RECORDING:
            return
        self._meeting_recording_over()
        self.meeting_ticker.stop()
        self._meeting_finishing = True
        self.meeting_recorder.cancel()
        if self.app.overlay.state == "meeting":
            self.app.overlay.dismiss()
        self.app.runs.cancel_meeting()

    def cancel_meeting_work(self):
        """Stop the minutes being written; the transcript is kept for a retry."""
        # The pipeline is told first and whatever the state: a run started
        # from Settings is the same pipeline.
        self.meetings.stop()
        head = self.app.runs.working_base
        if self.app.runs.cancel_meeting_work():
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
        return self.app.runs.meeting_recording and self._meeting_source == "teams"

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
            if self.app.conf["teams_meetings"] == "auto":
                self.app._report(problem, self.app.overlay)
            elif not self._teams_unready_told:
                self._teams_unready_told = True
                self.app.tray.showMessage("Dikte", problem,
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
            self.app._handoff.call(lambda: self._on_teams_devices(request, found))

        threading.Thread(target=read_devices, daemon=True).start()
        if not self.app.conf["teams_outlook"]:
            return

        def read_calendar():
            began = time.monotonic()
            found = outlook.current_meeting(title, datetime.datetime.now())
            # Later than that, the answer is dropped without a word.
            if found and time.monotonic() - began <= outlook.OUTLOOK_TIMEOUT:
                self.app._handoff.call(lambda: self._on_calendar(request, found))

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
        conf, runs = self.app.conf, self.app.runs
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
                 conf["meeting_mic_target"] or conf["mic_target"]),
                (used_speakers, default_speakers, conf["meeting_system_target"])))
        run = runs.current.get(MEETING)
        self.start_meeting(mic, speakers, source="teams", extra=request.extra)
        if runs.current.get(MEETING) == run:
            # Turned down - nothing to write it up with, a meeting already
            # recorded by hand, a recorder that would not open: Teams must
            # not go on believing it is recorded.
            self.teams.recording_ended()
            return
        request.base = runs.meeting_base
        # The start reset the recorder to unmuted.
        self._on_teams_mute(request.mute)
        if not request.asked:
            self._card_base = request.base
            self.teams_card.recording(teams.meeting_name(request.title, False))

    def _on_card_cancel(self):
        """The card's "Cancel the recording": only ever the recording it
        announced, should a click land after that one has ended and another
        begun."""
        runs = self.app.runs
        if runs.meeting_recording and runs.meeting_base == self._card_base:
            self.cancel_meeting()

    def _on_calendar(self, request, found):
        """The meeting's subject and names from Outlook: for the request's
        recording alone, whether it has started yet or not."""
        subject = " ".join(str(found.get("subject") or "").split())
        names = found.get("participants") or ""
        named = {key: value for key, value in (("subject", subject),
                                               ("participants", names)) if value}
        request.extra.update(named)
        if request.base and request.base == self.app.runs.meeting_base:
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
        self.app.tray.showMessage(
            "Dikte",
            t("Teams' window could not be read, so meetings are recognised "
              "only by the microphone and the mute state is unknown."),
            QSystemTrayIcon.MessageIcon.Warning, 12000)

    def _on_teams_busy(self, title):
        self.app.tray.showMessage(
            "Dikte",
            t("A meeting is already being recorded, so {title} is not.",
              title=title) if title else
            t("A meeting is already being recorded, so this one is not."),
            QSystemTrayIcon.MessageIcon.Information, 8000)

    def teams_switched_off(self):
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

    # ---- the recording and the minutes ------------------------------------

    def _conceal_meeting_overlay(self):
        if self.app.overlay.state == "meeting":
            self.app.overlay.dismiss()

    def _on_meeting_levels(self, mine, theirs):
        self.app.overlay.push_levels(mine, theirs)

    def _meeting_tick(self):
        runs = self.app.runs
        seconds = self.meeting_elapsed.elapsed() / 1000.0
        if self.app.overlay.state == "meeting":
            self.app.overlay.set_seconds(seconds)
        if (runs.state == IDLE
                and (not runs.meeting_warning
                     or runs.meeting_warning_acknowledged)):
            self.app.tray.setToolTip(
                t("Dikte: in a meeting ({time})", time=_clock(seconds))
            )
        if seconds >= self.app.conf["meeting_max_seconds"]:
            self.stop_meeting()

    def _on_meeting_recorded(self, path, duration):
        runs = self.app.runs
        self.meeting_recorder.take_landed()
        if runs.quitting:
            # shutdown_late() already claimed and indexed the closed file while
            # Qt's queued stop signal could not be delivered.
            return
        base = pathlib.Path(path).stem
        entry = self._meeting_entry(base, duration)
        # A write-up called off before its audio landed is no longer queued,
        # and must not be picked up again at the next start.
        waiting = any(item["base"] == base for item in runs.minutes_queue)
        entry["queued"] = waiting
        try:
            cfg.save_meeting(entry)
        except OSError as exc:
            self._on_meeting_index_failed(base, path, str(exc))
            return
        runs.minutes_landed(base, entry)
        self._run_next_minutes()
        if (waiting and runs.state == IDLE
                and not runs.meeting_recording_error):
            self.app.overlay.show_done(t("Meeting recorded, writing it up…"), 4000)

    def _run_next_minutes(self):
        """Write up the oldest recording that has landed, if the pipeline is
        free: a run started from Settings holds the queue back until it ends."""
        runs = self.app.runs
        item = None if runs.quitting else runs.next_minutes()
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

    def resume_queued_minutes(self):
        """Recordings that were waiting to be written up when Dikte last
        closed, in the order they were made."""
        for row in cfg.read_meetings():
            if row.get("queued") and row.get("status") in ("recorded", "transcribed"):
                self.app.runs.queue_minutes(row["base"], row)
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
        reason = (self.meeting_recorder.failure_reason
                  or self.app.runs.meeting_recording_error)
        if reason:
            entry["recording_error"] = reason
        return entry

    def _on_meeting_progress(self, _base, message):
        runs = self.app.runs
        runs.meeting_message = message
        if (runs.state == IDLE and runs.meeting_state == M_WORKING
                and (not runs.meeting_warning
                     or runs.meeting_warning_acknowledged)):
            self.app.tray.setToolTip(message)

    def _on_meeting_finished(self, base, title):
        runs = self.app.runs
        # A stopped run can still come back with an answer - the CLI providers
        # cannot be interrupted - and one from another run, or after the
        # waiting was called off, is not this run's to end.
        doc_path, _ = cfg.meeting_paths(base)
        item = runs.meeting_over(base, {"ok": True, "base": base,
                                        "title": title,
                                        "path": str(doc_path)})
        self._run_next_minutes()
        if item is None:
            return
        if item["recording_error"]:
            self.app.tray.showMessage(
                t("Dikte: interrupted meeting written up"),
                t("The minutes cover only the saved part of the meeting. "
                  "Recording stopped early.\n\n{title}\n{path}",
                  title=title, path=doc_path),
                QSystemTrayIcon.MessageIcon.Warning, 12000,
            )
            return
        if runs.state == IDLE:
            self.app.overlay.show_done(t("Meeting written up: {title}", title=title), 5000)
        self.app.tray.showMessage(
            t("Dikte: the meeting is written up"), f"{title}\n{doc_path}",
            QSystemTrayIcon.MessageIcon.Information, 10000,
        )

    def _on_meeting_failed(self, base, error):
        runs = self.app.runs
        # The same door, for the failure of a run nobody is waiting on.
        item = runs.meeting_over(base, {"ok": False, "base": base,
                                        "error": error})
        self._run_next_minutes()
        if item is None:
            return
        first_line = error.strip().splitlines()[0]
        if runs.state == IDLE:
            self.app.overlay.show_error(t("Meeting failed: {error}", error=first_line))
        self.app.tray.showMessage(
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
        runs = self.app.runs
        item = runs.meeting_over(base, {"ok": False, "base": base,
                                        "error": error, "path": path})
        self._run_next_minutes()
        if item is None:
            return
        if runs.state == IDLE:
            self.app.overlay.show_error(t("Meeting index failed: {error}", error=error))
        self.app.tray.showMessage(
            t("Dikte: the recording needs recovery"),
            t("{error}\n\nThe recording is safe at {path}. Dikte will add it "
              "automatically when Settings → Minutes is opened again.",
              error=error, path=path),
            QSystemTrayIcon.MessageIcon.Warning, 15000,
        )

    def _on_meeting_error(self, message):
        """The recorder itself could not run."""
        runs = self.app.runs
        self.meeting_ticker.stop()
        if self.app.overlay.state == "meeting":
            self.app.overlay.dismiss()
        if runs.meeting_recording:
            runs.meeting_ended({"ok": False, "error": message})
            self._meeting_recording_over()
        else:
            # The recorder failed inside stop(), after the recording was
            # queued: the failure belongs to the newest one whose audio never
            # landed, and its waiting request hears it.
            lost = [item for item in runs.minutes_queue
                    if item["entry"] is None]
            if lost:
                runs.meeting_over(lost[-1]["base"],
                                  {"ok": False, "error": message})
                self._run_next_minutes()
        # Reported where a dictation's error is, and no more than that: it
        # went through _on_error once, which set the dictation to idle and
        # told its waiting request the meeting's error, with the dictation's
        # own run still going underneath.
        if runs.state == IDLE:
            self.app._report(message, self.app.overlay)
        else:
            self.app.tray.showMessage("Dikte", message,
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
        self.app.tray.showMessage(
            "Dikte", message, QSystemTrayIcon.MessageIcon.Warning, 12000)

    def _on_meeting_capture_status(self, state, message):
        runs = self.app.runs
        if not runs.meeting_capture_changed(state, message):
            return
        self.app._announce({"event": "meeting", "phase": "capture", "state": state,
                            "base": runs.meeting_base, "message": message})
        if state == "recovering":
            self.app.tray.showMessage("Dikte", message,
                                      QSystemTrayIcon.MessageIcon.Warning, 12000)
        elif state == "failed":
            self._show_meeting_interruption(message)
        if self.app.home is not None:
            self.app.home.refresh()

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
        self.app.app.beep()

    def acknowledge_meeting_warning(self, *_):
        alert, self._meeting_alert = self._meeting_alert, None
        if alert is not None:
            alert.finished.disconnect(self.acknowledge_meeting_warning)
            alert.close()
            alert.deleteLater()
        self.app.runs.acknowledge_meeting_warning()
        if self.app.home is not None:
            self.app.home.refresh()

    def _on_meeting_died(self):
        runs = self.app.runs
        if runs.meeting_state != M_RECORDING:
            return
        reason = self.meeting_recorder.failure_reason or t(
            "The recording stopped on its own; the sound device may have gone "
            "away. Keeping what was captured.")
        if runs.meeting_capture_state != "failed":
            self._on_meeting_capture_status("failed", reason)
        self.app.tray.showMessage(
            "Dikte",
            reason,
            QSystemTrayIcon.MessageIcon.Warning, 10000,
        )
        self.stop_meeting()

    @property
    def finishing(self):
        """A meeting stopped whose recording has not landed yet."""
        return self._meeting_finishing

    # ---- the quit -----------------------------------------------------------

    def shutdown_early(self):
        """The quit's first half, ahead of the dictation's: Teams let go of,
        and a write-up in flight stopped, its transcript kept for a retry."""
        # Waited for, briefly, so that its thread lets go of COM before
        # the process does; a recording it started is closed in
        # shutdown_late(), with the meeting's recorder.
        self.teams.shutdown()
        # A write-up in flight, whoever started it: the minutes page's
        # "Write it up" runs the worker without the meeting machine moving.
        if self.app.runs.minutes_queue or self.meetings.busy:
            self.meetings.stop()

    def shutdown_late(self):
        """The quit's second half, once the dictation's is done: a meeting in
        progress closed properly rather than thrown away - the WAV ends up
        valid and listed, ready to be written up after the restart - and
        the card and the alert put away."""
        runs = self.app.runs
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
        self.teams_card.hide()
        if self._meeting_alert is not None:
            self._meeting_alert.close()
