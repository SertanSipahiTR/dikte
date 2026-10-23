"""Noticing a meeting in Teams' desktop app, and what to do about it.

Teams tells nobody that a meeting has started, so the meeting is read off
two things it cannot help showing. One is the record Windows keeps of which
program holds the microphone: Teams takes it at the join screen, keeps it
through a mute, and lets go within a second of leaving - and for about a
second now and then while joining or in a call. The other is the buttons on
its windows, read through UI Automation: "Join now" on the join screen, the
hang-up button while in a call, and the microphone button, whose name says
whether it is muted. Both are only ever read; nothing in Teams is pressed.

This part holds the rules. TeamsTracker is handed what one poll saw and
answers with what the application should do about it, as plain tuples.
Nothing in it touches Qt, Windows or a clock - the time is the `now` each
call is given - so it is tested as rules, the way runstate.py is, and it
imports on any platform.
"""

from dataclasses import dataclass

# How often Teams' windows are read while a meeting may be under way.
POLL_SECONDS = 0.3
# How long the hang-up button has to stay gone, with the microphone let go,
# before a meeting is over: joining and calls let go of the microphone for
# about a second, and this is that second with room to spare.
END_GRACE = 5.0
# How long Teams may hold the microphone with no window showing a join
# screen or a call - or with its windows unreadable - before the microphone
# is all that is gone by.
FALLBACK_AFTER = 20.0
# How long the microphone has to stay free before a meeting known only by
# it is over, and before the decisions taken about the last meeting are
# forgotten.
FALLBACK_END_GRACE = 10.0
# How long the card saying an automatic recording has started offers to
# cancel it (teamscard.py).
AUTO_CARD_SECONDS = 15

# The window the fallback's question and recording are about, which is
# none: the null handle, which no real window has.
_NO_WINDOW = 0
# The mute before any has been told for a recording.
_UNTOLD = object()


@dataclass(frozen=True)
class TeamsWindow:
    """One of Teams' windows, as a read of its buttons found it."""

    hwnd: int
    title: str
    prejoin: bool          # the join screen's button (prejoin-join-button)
    in_call: bool          # the hang-up button (hangup-button)
    # From microphone-button's name; None when there is no such button or
    # its name is not one of those known, which is not the same as unmuted.
    muted: bool | None


@dataclass(frozen=True)
class Observation:
    """What one poll saw.

    `windows` is believed only when `uia_ok`: a read that failed says
    nothing about which windows are there, least of all that they have all
    closed.
    """

    mic_in_use: bool
    uia_ok: bool
    windows: tuple[TeamsWindow, ...]
    recording_elsewhere: bool   # a meeting recording Teams did not start is under way


@dataclass
class _Window:
    """What has been decided about one window in the meeting under way."""

    seen_prejoin: bool = False   # its join screen was seen: a meeting, not a call
    asked: bool = False          # a question about it has been put
    declined: bool = False       # "Not this time", or somebody else's to record
    busy_told: bool = False      # told it is not recorded because another one is


def _is_meeting(window):
    """A join screen or a call: a window a meeting can be seen in."""
    return window.prejoin or window.in_call


def _held(since, now, seconds):
    """Whether something true since `since` has been true for `seconds`."""
    return since is not None and now - since >= seconds


class TeamsTracker:
    """What Teams' signals add up to, one poll at a time.

    `observe` and `answer` return the actions to take, in order, as tuples
    whose first item names them:

        ("ask", kind, title)           put the question on the card; kind is
                                       "meeting", "call" or "unknown"
        ("withdraw",)                  take back a question nobody answered
        ("start", kind, title, asked)  start recording; asked is True when
                                       the user said "Record"
        ("mute", muted)                True, False or None (nobody knows);
                                       told after a start, then on a change
        ("stop",)                      stop the recording this started
        ("limited",)                   only the microphone can be gone by;
                                       said once in the tracker's life
        ("busy", title)                a second meeting is not recorded
                                       because one already is; once a window

    A window whose join screen was seen is a meeting and follows the mode;
    one found in a call without it is a call, and a call is always asked
    about. A recording belongs to the window it started in, and ends when
    that window closes, or when its hang-up button and Teams' hold on the
    microphone have both been gone for END_GRACE.

    When the windows cannot be read for FALLBACK_AFTER, or Teams holds the
    microphone that long with no join screen or call on show, the meeting
    is followed by the microphone alone until one can be read again: always
    asked about, never started unasked, over once the microphone has been
    free for FALLBACK_END_GRACE, its mute unknown.

    The meeting - everything from Teams taking the microphone - is over
    when the microphone has been free for FALLBACK_END_GRACE with no join
    screen or call left on show, and what was decided about its windows is
    forgotten with it.
    """

    def __init__(self, mode):
        self.limited_told = False
        self._forget()
        self._mode = mode

    @property
    def mode(self):
        """"off", "ask" or "auto". Switched off, the tracker forgets the
        meeting under way, a recording included: that is stopped by hand."""
        return self._mode

    @mode.setter
    def mode(self, mode):
        self._mode = mode
        if mode == "off":
            self._forget()

    @property
    def wants_uia(self):
        """Whether Teams' windows should be read at the next poll: while
        Teams holds the microphone, or a question or a recording is under
        way. Waiting for the microphone costs no reads at all."""
        # mic_busy_since is set exactly while the microphone is in use.
        return (self.mic_busy_since is not None or self.question is not None
                or self.recording_hwnd is not None)

    def observe(self, obs, now):
        """The actions one poll's observation calls for."""
        if self._mode == "off":
            return []
        if not self.watching:
            if not obs.mic_in_use:
                return []
            self.watching = True
        windows = obs.windows if obs.uia_ok else None
        self._clock(obs, windows, now)
        out = []
        if not self.fallback:
            unreadable = _held(self.uia_bad_since, now, FALLBACK_AFTER)
            if unreadable or _held(self.mic_busy_since, now, FALLBACK_AFTER):
                out += self._fall_back(obs.recording_elsewhere, unreadable)
        elif windows is not None:
            out += self._read_again(windows)
        if obs.recording_elsewhere:
            out += self._leave_to_the_other_recording(windows)
        if self.fallback:
            out += self._follow_the_microphone(obs.mic_in_use, now)
        elif windows is not None:
            out += self._follow_the_windows(windows, obs.mic_in_use, now)
        if (not obs.mic_in_use and self.recording_hwnd is None
                and _held(self.mic_free_since, now, FALLBACK_END_GRACE)
                and not any(_is_meeting(w) for w in windows or ())):
            out += self._drop_question()
            self._forget()
        return out

    def answer(self, record, now):
        """The click on the card: "Record" (True) or "Not this time".

        The card closes itself on the click, so nothing here withdraws it,
        and a click on a question already taken back does nothing. `now` is
        when it came; what an answer decides does not wait on the clock.
        """
        if self._mode == "off" or self.question is None or self.answered:
            return []
        hwnd = self.question
        if not record:
            self._record(hwnd).declined = True
            self.question = None
            return []
        self.answered = True
        if hwnd == _NO_WINDOW:
            # Nothing that could be seen is coming to wait for.
            return self._start("unknown", "", hwnd, None, asked=True)
        shown = self._latest[hwnd]
        if shown.in_call:
            return self._start(self._kind(hwnd), shown.title, hwnd, shown.muted,
                               asked=True)
        return []

    def recording_ended(self):
        """The recording this started was stopped or cancelled by hand:
        nothing is left to stop, and its meeting is not asked about again."""
        if self.recording_hwnd is not None:
            self._record(self.recording_hwnd).declined = True
            self._stop()

    # ---- the rules ---------------------------------------------------------

    def _forget(self):
        """Back to waiting for Teams to take the microphone."""
        self.watching = False
        self._windows = {}          # hwnd -> _Window, in this meeting
        self._latest = {}           # hwnd -> TeamsWindow, from the last read that worked
        self.fallback = False
        # Whether no read has worked since falling back for unreadable
        # windows: a call found then may have been there all along.
        self.blind = False
        self.question = None        # the window the question is about
        self.answered = False       # "Record" was said, and waits on the join
        self.recording_hwnd = None
        self.mute = _UNTOLD
        self.mic_free_since = None
        # Since when the microphone has been in use with no join screen or
        # call on show: counted again from every read that showed one.
        self.mic_busy_since = None
        self.uia_bad_since = None
        self.call_gone_since = None

    def _record(self, hwnd):
        return self._windows.setdefault(hwnd, _Window())

    def _kind(self, hwnd):
        return "meeting" if self._record(hwnd).seen_prejoin else "call"

    def _clock(self, obs, windows, now):
        """Keep the times the rules count from, and what the windows showed."""
        if obs.mic_in_use:
            self.mic_free_since = None
            if self.mic_busy_since is None or any(_is_meeting(w) for w in windows or ()):
                self.mic_busy_since = now
        else:
            self.mic_busy_since = None
            if self.mic_free_since is None:
                self.mic_free_since = now
        if windows is None:
            if self.uia_bad_since is None:
                self.uia_bad_since = now
            return
        self.uia_bad_since = None
        self._latest = {w.hwnd: w for w in windows}
        for w in windows:
            if w.prejoin:
                self._record(w.hwnd).seen_prejoin = True

    def _fall_back(self, elsewhere, unreadable):
        """Only the microphone counts until a window shows a meeting again.
        A question about a window goes - the fallback asks its own - and
        that window is asked about again once it can be read."""
        self.fallback = True
        self.blind = unreadable
        if self.question is not None:
            self._record(self.question).asked = False
        out = self._drop_question()
        if not self.limited_told and not elsewhere:
            self.limited_told = True
            out.append(("limited",))
        return out

    def _read_again(self, windows):
        """A read that worked while only the microphone counts. Once it
        shows a join screen or a call, the windows are followed again, and
        with them the mute and the window a recording belongs to. A
        recording the fallback started itself goes to the one call on show;
        until there is exactly one, the microphone still decides."""
        calls = [w for w in windows if w.in_call]
        if self.recording_hwnd == _NO_WINDOW and len(calls) == 1:
            self.recording_hwnd = calls[0].hwnd
        if self.recording_hwnd == _NO_WINDOW or not any(map(_is_meeting, windows)):
            # The windows can be read, so a call that opens from here on
            # is one that was seen to open.
            self.blind = False
            return []
        fallback = self._windows.pop(_NO_WINDOW, None)
        if fallback is not None and fallback.declined:
            # Turned down, or its recording stopped by hand, as a meeting
            # nobody could name. A call is that meeting when it may have
            # been there unseen all along, or its window was already known
            # (a lobby that showed neither button). One that has just
            # opened, or a join screen, is a meeting still to come.
            for w in calls:
                if self.blind or w.hwnd in self._windows:
                    self._record(w.hwnd).declined = True
        self.fallback = False
        return self._drop_question()

    def _leave_to_the_other_recording(self, windows):
        """A meeting somebody else is recording is theirs: nothing is asked
        about it now, nor once their recording stops."""
        for w in windows or ():
            if _is_meeting(w):
                self._record(w.hwnd).declined = True
        if self.fallback:
            self._record(_NO_WINDOW).declined = True
        return self._drop_question()

    def _follow_the_microphone(self, mic_in_use, now):
        if self.recording_hwnd is not None:
            if not mic_in_use and _held(self.mic_free_since, now, FALLBACK_END_GRACE):
                return self._stop()
            return self._tell_mute(None)
        fallback = self._record(_NO_WINDOW)
        # A meeting turned down under its own name is not asked about again
        # as one nobody can name.
        if (not mic_in_use or fallback.asked
                or any(r.declined for r in self._windows.values())):
            return []
        fallback.asked = True
        self.question = _NO_WINDOW
        return [("ask", "unknown", "")]

    def _follow_the_windows(self, windows, mic_in_use, now):
        out = []
        if self.question is not None and self.question not in self._latest:
            out += self._drop_question()
        if self.recording_hwnd is not None:
            out += self._follow_the_recording(self._latest.get(self.recording_hwnd),
                                              mic_in_use, now)
        for w in windows:
            if _is_meeting(w):
                out += self._consider(w)
        return out

    def _follow_the_recording(self, shown, mic_in_use, now):
        if shown is None:
            return self._stop()
        if shown.in_call:
            self.call_gone_since = None
            return self._tell_mute(shown.muted)
        # The mute is taken only off a call: the microphone button goes with
        # the hang-up button, and its going says nothing about the mute.
        if self.call_gone_since is None:
            self.call_gone_since = now
        if not mic_in_use and _held(max(self.call_gone_since, self.mic_free_since),
                                    now, END_GRACE):
            return self._stop()
        return []

    def _consider(self, w):
        """A join screen or a call on show: ask, start, or say it is not
        recorded because another meeting is."""
        rec = self._record(w.hwnd)
        if rec.declined or w.hwnd == self.recording_hwnd:
            return []
        if self.recording_hwnd is not None:
            if rec.busy_told:
                return []
            rec.busy_told = True
            return [("busy", w.title)]
        kind = self._kind(w.hwnd)
        if self.question == w.hwnd:
            if self.answered and w.in_call:
                return self._start(kind, w.title, w.hwnd, w.muted, asked=True)
            return []
        if kind == "meeting" and self._mode == "auto":
            if w.in_call:
                return self._start(kind, w.title, w.hwnd, w.muted, asked=False)
            return []
        # One question on the card at a time.
        if self.question is not None or rec.asked:
            return []
        rec.asked = True
        self.question = w.hwnd
        return [("ask", kind, w.title)]

    def _start(self, kind, title, hwnd, muted, asked):
        out = self._drop_question()
        self.recording_hwnd = hwnd
        self.call_gone_since = None
        # The recorder starts unmuted, so the first mute is told whatever
        # was told before.
        self.mute = _UNTOLD
        out.append(("start", kind, title, asked))
        return out + self._tell_mute(muted)

    def _stop(self):
        # Joined again from the same window, it is asked about again: the
        # answer was for the part that has ended.
        self._record(self.recording_hwnd).asked = False
        self.recording_hwnd = None
        self.call_gone_since = None
        return [("stop",)]

    def _tell_mute(self, muted):
        if muted == self.mute:
            return []
        self.mute = muted
        return [("mute", muted)]

    def _drop_question(self):
        """Forget the question, taking it back if nobody has answered it."""
        out = [("withdraw",)] if self.question is not None and not self.answered else []
        self.question = None
        self.answered = False
        return out
