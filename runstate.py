"""The three machines, the microphone's owner, and who waits on what.

Dictation, a command for the agent and a meeting are three runs going side
by side, and this is the part of the application that says which of them is
doing what: the states, which of the first two holds the microphone, whether
the next run pastes, and the requests waiting to be told how a run ended.
Nothing in here touches Qt. Every move is a plain method that says whether
it happened, and the application does the overlay, the tray and the timers
around it - so the rules are one small object that is tested as rules, and
a step that becomes asynchronous cannot break an invariant nobody wrote
down. The ones that broke: "the owner is set exactly while a recording is
under way", "a start can be taken for a recording", "a request can read the
state straight after the start".
"""

IDLE, RECORDING, BUSY = "idle", "recording", "busy"
# Dictation and a command for the agent are two runs of the same machinery,
# kept apart so that neither waits on the other: an agent can spend a minute
# thinking, and having dictation blocked for that minute is the whole
# problem. They share only the microphone, which is one device and so can
# serve one of them at a time.
DICTATION, ASK = "dictation", "ask"
# A meeting runs alongside dictation rather than through it: writing up an
# hour of audio takes minutes, and dictation should not be held hostage to it.
MEETING = "meeting"
M_IDLE, M_RECORDING, M_WORKING = "idle", "recording", "working"


def _cancelled():
    # What goes over the socket is read by a program as often as by a
    # person, so it stays in one language; only what a run itself said
    # travels through translated.
    return {"ok": False, "cancelled": True, "error": "cancelled"}


class RunState:
    """What the runs are doing, and the rules for moving them.

    `changed(kind, state)` is told every move, with the machine that made
    it, so the application can announce it and redraw the tray.
    """

    def __init__(self, changed=None):
        self._changed = changed or (lambda kind, state: None)
        self.state = IDLE
        self.ask_state = IDLE
        # A meeting is recording or not, and the recordings that ended are
        # written up one after the other: the next meeting may start while
        # the last is still being written, so the two are kept apart and
        # `meeting_state` is read off them.
        self.meeting_recording = False
        # Oldest first. Each item is {"base", "run", "recording_error",
        # "entry"}: the run its stop's waiter is answered under, what went
        # wrong with its recording, and its history line once the audio has
        # landed (None until then).
        self.minutes_queue = []
        # Which of the two the microphone is serving, or None. Set from the
        # start until the audio has landed - through the stop, the finisher
        # writing the file, and its `stopped` queued and not yet arrived.
        self.recorder_owner = None
        # Whether the next run pastes, when the request said so instead of
        # leaving it to the setting.
        self.paste_override = {}
        # A request that asked to be told how its run ended waits in here
        # until the run gets there, keyed by which of the three it waits on.
        self.waiters = {}
        # Which recording is the current one, so a timer set for the run
        # that started it cannot stop the one that came after.
        self.run_id = 0
        # The run each owner is on, by that number, and the dictations
        # recorded and not yet finished, oldest first: a request waits on
        # the run it started or stopped, and is answered by that run and
        # no other, now that dictations queue and end in their own time.
        self.current = {}
        self.queued = []
        # A meeting start arriving during shutdown must be dropped, not obeyed.
        self.quitting = False
        self.meeting_base = ""
        self.meeting_message = ""
        self.meeting_capture_state = "idle"
        self.meeting_capture_message = ""
        self.meeting_warning = ""
        self.meeting_warning_acknowledged = True
        self.meeting_recording_error = ""
        # Whether the recording is held: not taking sound in, the microphone
        # still this run's. Not a state of its own - the run is recording
        # all the while - so it is a flag, cleared by the moves of the run
        # that took it and by no other run's finishing.
        self.paused = False
        self.paused_owner = None
        # Dictations recorded and not yet answered for. The next one can be
        # spoken while the last is still being cleaned up: each is finished
        # and reported in the order it was spoken, and a request that waited
        # is answered once the count is back at zero, since the run it
        # stopped is the last of them.
        self.transcripts_pending = 0
        # Whether the recording in progress goes out to the live transcriber
        # as it is captured, and the run waiting on that transcriber's
        # answer: (owner, wav_path, duration, rms_values, wants_paste, profile).
        self.live_on = False
        self.live_run = None
        # Recordings that landed while that answer was awaited, in order:
        # they take their turn behind it, or the second would be pasted
        # before the first.
        self.after_live = []
        # A command cancelled between its stop and its audio landing: the
        # delivery is turned away when it comes. Held as the number of the
        # run it was set on, so that a recording that fails instead of
        # delivering - too short, unwritable - cannot leave it standing for
        # the next command to walk into.
        self.ask_cancel_pending = None

    # ---- dictation and the agent ------------------------------------------

    @property
    def recording(self):
        """True while the microphone is serving either of the two.

        Read off the states rather than off recorder_owner, which outlives
        the recording: it is still set between the stop and the audio
        arriving, and the microphone is free in that gap.
        """
        return RECORDING in (self.state, self.ask_state)

    def state_of(self, owner):
        return self.ask_state if owner == ASK else self.state

    def _move(self, owner, state):
        if owner == self.paused_owner:
            self.paused = False
            self.paused_owner = None
        if owner == ASK:
            self.ask_state = state
        else:
            self.state = state
        self._changed(owner, state)

    def try_start(self, owner, begin):
        """Give the microphone to `owner`, if it is free, and begin().

        True when the recording began. False when it could not - the
        other one is recording, this one is still working, or the audio of
        the last stop is still on its way - or when the recorder refused
        it, with nothing of this start left behind.
        """
        # A dictation may start while the last is still being worked, once
        # its audio has landed: recorder_owner is still set until then, and a
        # capture started while the finisher copies the buffer would have its
        # copy walk off with the new one's opening. The agent waits for its
        # own turn: one conversation, one command at a time.
        taken = (self.ask_state != IDLE if owner == ASK
                 else self.state == RECORDING)
        if taken or self.recording or self.recorder_owner:
            # A choice not to paste belongs to a run, and a refused start
            # has none: left standing, it rode on the next start that took,
            # and that run's words stayed off the window they were meant
            # for. The owner's own run keeps its choice while it holds the
            # microphone or its audio is on its way: the choice may be that
            # run's, made at its start or at its stop.
            if self.state_of(owner) != RECORDING and self.recorder_owner != owner:
                self.paste_override.pop(owner, None)
            return False
        self.recorder_owner = owner
        self.run_id += 1
        self.current[owner] = self.run_id
        if not begin():
            # A missing program has said so through recorder_failed(),
            # which already put the owner back; a stop still finishing
            # says nothing, and the press did nothing - the next one will.
            self.recorder_owner = None
            self.paste_override.pop(owner, None)
            return False
        self._move(owner, RECORDING)
        return True

    def stop(self, owner):
        """The recording is over and the audio on its way: True when there
        was one to stop."""
        if self.state_of(owner) != RECORDING:
            return False
        self._move(owner, BUSY)
        return True

    def toggle_pause(self):
        """Hold the recording where it is, or take it up again: whether it
        is held now, or None when nothing is recording."""
        if not self.recording:
            return None
        self.paused = not self.paused
        # The hold belongs to the recording that took it: the other machine
        # finishing its own run underneath must not take it off.
        self.paused_owner = ((ASK if self.ask_state == RECORDING else DICTATION)
                             if self.paused else None)
        return self.paused

    def recorded(self):
        """The audio has landed: whose it is, and whether that run pastes."""
        owner, self.recorder_owner = self.recorder_owner, None
        if owner == DICTATION:
            self.transcripts_pending += 1
            self.queued.append(self.current.get(DICTATION, 0))
        return owner, self.paste_override.pop(owner, None)

    def recorder_failed(self):
        """The microphone itself could not run: whose start that was."""
        owner, self.recorder_owner = self.recorder_owner, None
        self.paste_override.pop(owner, None)
        return owner

    def ended(self, owner, payload):
        """The run is over, well or badly, and whoever waited is told.

        A dictation is one of a queue, finished oldest first: the state
        follows the queue down, never over a recording in progress or
        one whose audio is still on its way, and whoever waited on this
        run is told, whatever else is still in the queue.
        """
        if owner != DICTATION:
            self._move(owner, IDLE)
            self.settle(owner, payload)
            return
        run = self.queued.pop(0) if self.queued else self.current.get(DICTATION, 0)
        self.transcripts_pending = max(0, self.transcripts_pending - 1)
        if self.state != RECORDING:
            target = (BUSY if self.transcripts_pending
                      or self.recorder_owner == DICTATION else IDLE)
            if self.state != target:
                self._move(DICTATION, target)
        self.settle(DICTATION, payload, run)

    def cancel(self):
        """Throw away whichever recording is running: whose it was, or
        None when there was none."""
        if not self.recording:
            return None
        owner = ASK if self.ask_state == RECORDING else DICTATION
        self.recorder_owner = None
        # Only the run that ended: the two go on side by side, so the
        # answer a waiting one was given has to survive the other being
        # thrown away.
        self.paste_override.pop(owner, None)
        self.dropped(owner, _cancelled())
        return owner

    def dropped(self, owner, payload):
        """A recording over before it reached the pipeline - thrown away,
        or the microphone failed under it. The state is whatever the queue
        says, and whoever waited on it is told now: a run that never joined
        the queue is not answered by the queue."""
        target = (BUSY if owner == DICTATION and self.transcripts_pending
                  else IDLE)
        if self.state_of(owner) != target:
            self._move(owner, target)
        self.settle(owner, payload)

    # ---- the live answer and the command's stop gap -------------------------

    def take_live_run(self):
        """The run waiting on the live answer, which waits no longer: None
        when there was none."""
        run, self.live_run = self.live_run, None
        return run

    def take_after_live(self):
        """The runs held behind the live answer, oldest first, which are
        held no longer."""
        held, self.after_live = self.after_live, []
        return held

    def take_asks_after_live(self):
        """The commands held behind another run's live answer, taken out of
        the line; the dictations keep their places in it."""
        held = self.take_after_live()
        self.after_live = [run for run in held if run[0] != ASK]
        return [run for run in held if run[0] == ASK]

    def hold_ask_cancel(self):
        """A command cancelled between its stop and its audio landing: the
        delivery of that run, and of no other, is turned away."""
        self.ask_cancel_pending = self.current.get(ASK)

    def called_off(self, owner):
        """Whether the run whose audio is landing is the command cancelled
        in its stop gap."""
        return (owner == ASK and self.ask_cancel_pending is not None
                and self.ask_cancel_pending == self.current.get(ASK))

    # ---- the meeting --------------------------------------------------------

    @property
    def meeting_state(self):
        """Recording wins over writing up: what the tray shows is the
        meeting in the room, not the one behind it."""
        if self.meeting_recording:
            return M_RECORDING
        return M_WORKING if self.minutes_queue else M_IDLE

    @property
    def working_base(self):
        """The base of the write-up being waited on, so a finished or a
        failure arriving from any other run can be told from the real one."""
        return self.minutes_queue[0]["base"] if self.minutes_queue else ""

    def _end_recording(self):
        # What the capture said while it ran decides the warning that stays
        # on after it, unless the recording itself failed.
        if self.meeting_capture_state != "failed":
            if self.meeting_capture_state == "recovering":
                self.meeting_warning = (
                    "Recording ended while audio was reconnecting. "
                    "Some audio may be missing.")
            elif self.meeting_capture_state == "recording" and self.meeting_warning:
                self.meeting_warning = (
                    "Recording ended with audio interruptions. "
                    "Some audio may be missing.")
            self.meeting_capture_state = "stopped"
            self.meeting_capture_message = ""
        self.meeting_recording = False

    def _minutes_moved(self):
        if not self.minutes_queue:
            # Nothing is being written up, so there is no message to show.
            self.meeting_message = ""
        self._changed(MEETING, self.meeting_state)

    def meeting_started(self, base):
        # Meetings need run ids for the same reason queued dictations do: a
        # synchronous stop failure can finish before the socket request gets
        # back from stop(), and a later meeting must never answer that older
        # request.  The id is assigned only once the recorder really started.
        self.run_id += 1
        self.current[MEETING] = self.run_id
        self.meeting_base = base
        self.meeting_capture_state = "recording"
        self.meeting_capture_message = ""
        self.meeting_warning = ""
        self.meeting_warning_acknowledged = True
        self.meeting_recording_error = ""
        self.meeting_recording = True
        self._changed(MEETING, self.meeting_state)

    def meeting_capture_changed(self, state, message):
        """Capture health survives the independent write-up state machine."""
        if not self.meeting_recording:
            return False
        if state not in ("recording", "recovering", "failed"):
            return False
        previous = self.meeting_capture_state
        self.meeting_capture_state = state
        self.meeting_capture_message = message
        if state != "recording" or previous == "recovering":
            self.meeting_warning = message
            self.meeting_warning_acknowledged = False
        if state == "failed":
            self.meeting_recording_error = message
        self._changed(MEETING, self.meeting_state)
        return True

    def acknowledge_meeting_warning(self):
        self.meeting_warning_acknowledged = True
        self._changed(MEETING, self.meeting_state)

    def stop_meeting(self):
        """The hour is over and the write-up begins: True when there was a
        meeting to stop."""
        if not self.meeting_recording:
            return False
        # The recording's error and run go with it, since the next meeting
        # may start before this one is written up and overwrite both.
        self.minutes_queue.append({
            "base": self.meeting_base,
            "run": self.current.get(MEETING, 0),
            "recording_error": self.meeting_recording_error,
            "entry": None,
        })
        self._end_recording()
        self._minutes_moved()
        return True

    def minutes_landed(self, base, entry):
        """The audio of a stopped meeting is saved: its history line."""
        for item in self.minutes_queue:
            if item["base"] == base:
                item["entry"] = entry
                return

    def next_minutes(self):
        """The meeting to write up now: the oldest, once its audio has
        landed, else None."""
        if self.minutes_queue and self.minutes_queue[0]["entry"] is not None:
            return self.minutes_queue[0]
        return None

    def queue_minutes(self, base, entry):
        """A meeting found on disk at start-up, still to be written up:
        nobody is waiting on it."""
        self.minutes_queue.append(
            {"base": base, "run": 0, "recording_error": "", "entry": entry})
        self._minutes_moved()

    def cancel_meeting(self):
        """Throw away the recording under way; the queue is not touched."""
        if not self.meeting_recording:
            return False
        self.meeting_ended(_cancelled())
        return True

    def cancel_meeting_work(self):
        """Stop the minutes being written. Stopped is not failed, so the
        run ends without an answer of its own and is settled here. Only the
        one being written is stopped; the next in line goes on."""
        if not self.minutes_queue:
            return False
        item = self.minutes_queue.pop(0)
        self.settle(MEETING, _cancelled(), run=item["run"])
        self._minutes_moved()
        return True

    def meeting_ended(self, payload):
        """The recording is over without an answer of its own: the recorder
        died, or the recording was thrown away. It never joins the queue."""
        if not self.meeting_recording:
            return
        self._end_recording()
        self._minutes_moved()
        self.settle(MEETING, payload)

    def meeting_over(self, base, payload):
        """A write-up came back: the queue item it was for, which is then
        over; None for one from another run, or after the waiting was
        called off, which ends nothing."""
        for item in self.minutes_queue:
            if item["base"] == base:
                self.minutes_queue.remove(item)
                self._minutes_moved()
                self.settle(MEETING, payload, run=item["run"])
                return item
        return None

    # ---- who waits ----------------------------------------------------------

    def wait(self, kind, reply, run=None):
        """Register a reply before an operation that may finish synchronously.

        Returns the run chosen, primarily so a caller that abandons the
        operation can identify exactly the registration it made.
        """
        if run is None:
            run = self.current.get(kind, 0)
        self.waiters.setdefault((kind, run), []).append(reply)
        return run

    def answer(self, kind, before, after, wait, reply):
        """Reply now, or once the run this request set going is over."""
        if not wait:
            reply({"ok": True, "state": after})
        elif after == before:
            # Nothing moved: the microphone is held by the other one, or
            # this one is still working, or there was nothing to stop. Say
            # so rather than wait for a run that was never started.
            reply({"ok": False, "state": after,
                   "error": f"nothing was started; {kind} is {after}"})
        else:
            self.wait(kind, reply)

    def settle(self, kind, payload, run=None):
        """Tell whoever was waiting on this run how it ended: the run named,
        or the one its kind is on now."""
        if run is None:
            run = self.current.get(kind, 0)
        for reply in self.waiters.pop((kind, run), []):
            reply(payload)
