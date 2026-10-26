"""Noticing a meeting in Teams' desktop app, and what to do about it.

Teams tells nobody that a meeting has started, so the meeting is read off
two things it cannot help showing. One is the record Windows keeps of which
program holds the microphone: Teams takes it at the join screen, keeps it
through a mute, and lets go within a second of leaving - and for about a
second now and then while joining or in a call. The other is the buttons on
its windows, read through UI Automation: "Join now" on the join screen, the
hang-up button while in a call, and the microphone button, whose name says
whether it is muted. Both are only ever read; nothing in Teams is pressed.

The module has three parts. TeamsTracker holds the rules: it is handed
what one poll saw and answers with what the application should do about
it, as plain tuples. Nothing in it touches Qt, Windows or a clock - the
time is the `now` each call is given - so it is tested as rules, the way
runstate.py is. The readers ask Windows: the microphone record, Teams'
windows and their buttons, and the sound devices Teams uses. Like
focus.py, they answer with nothing anywhere but Windows, and the module
imports on any platform. TeamsWatcher puts the two together for the
application: it reads on a thread of its own, hands each reading to a
tracker on the GUI thread, and says what the tracker calls for in Qt
signals.
"""

import contextlib
import functools
import os
import sys
import threading
import time
import traceback
from dataclasses import dataclass

from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot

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


def meeting_name(title, prejoin):
    """The meeting's name in a window's title, for the card: Teams' title
    is "<name> | Microsoft Teams", and a join screen's puts a label before
    the name ("Meeting join | <name> | ..."), in the language Teams speaks.
    The name may hold " | " itself. A title of one part is the bare product,
    a window Teams has not named yet, and has no name; any other is the name."""
    parts = title.split(" | ")
    if len(parts) == 1:
        return "" if title.strip() == "Microsoft Teams" else title
    parts = parts[:-1]
    return " | ".join(parts[1:] if prejoin else parts)


def _held(since, now, seconds):
    """Whether something true since `since` has been true for `seconds`."""
    return since is not None and now - since >= seconds


class TeamsTracker:
    """What Teams' signals add up to, one poll at a time.

    `observe` and `answer` return the actions to take, in order, as tuples
    whose first item names them:

        ("ask", kind, name)            put the question on the card; kind is
                                       "meeting", "call" or "unknown", and
                                       name the meeting's (meeting_name)
        ("withdraw",)                  take back a question nobody answered
        ("start", kind, title, asked)  start recording; asked is True when
                                       the user said "Record"
        ("mute", muted)                True, False or None (nobody knows);
                                       told after a start, then on a change
        ("stop",)                      stop the recording this started
        ("limited",)                   only the microphone can be gone by;
                                       said once in the tracker's life
        ("busy", name)                 a second meeting is not recorded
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
            out += self._follow_the_windows(windows, obs.mic_in_use, now,
                                            obs.recording_elsewhere)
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
        about it now, nor once their recording stops. That meeting is a call
        on show; a join screen is the next meeting's, which waits, and is
        asked about once their recording stops - a question about it taken
        back now included, which nobody answered."""
        for w in windows or ():
            if w.in_call:
                self._record(w.hwnd).declined = True
        if self.fallback:
            self._record(_NO_WINDOW).declined = True
        if self.question is not None:
            self._record(self.question).asked = False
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

    def _follow_the_windows(self, windows, mic_in_use, now, elsewhere):
        out = []
        if self.question is not None and self.question not in self._latest:
            out += self._drop_question()
        if self.recording_hwnd is not None:
            out += self._follow_the_recording(self._latest.get(self.recording_hwnd),
                                              mic_in_use, now)
        if elsewhere:
            # A join screen waits for the other recording to stop.
            return out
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
            return [("busy", meeting_name(w.title, w.prejoin))]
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
        return [("ask", kind, meeting_name(w.title, w.prejoin))]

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


# ---- reading Teams on Windows -------------------------------------------------

# Windows' record of which programs hold the microphone, and Teams' entry in
# it, by its package name.
_MIC_STORE = (r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager"
              r"\ConsentStore\microphone")
_TEAMS_MIC_ENTRY = "MSTeams_8wekyb3d8bbwe"
# Teams' program - its windows' and its media process's - and the class of
# the windows it shows itself, its meetings and its calls in.
_TEAMS_PROGRAM = "ms-teams.exe"
_TEAMS_WINDOW_CLASS = "TeamsWebView"
# The buttons a meeting is read off, by AutomationId.
_JOIN_BUTTON = "prejoin-join-button"
_HANGUP_BUTTON = "hangup-button"
_MIC_BUTTON = "microphone-button"
# How long switching off waits for the reading thread to finish the read it
# is in: one read of Teams' windows takes a few hundred milliseconds.
_STOP_WAIT = 1.0

if sys.platform == "win32":
    import ctypes
    import winreg
    from ctypes import wintypes

    # Instances of their own, so that the prototypes set here meet nobody
    # else's on ctypes.windll.
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _ole32 = ctypes.WinDLL("ole32")

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                 ctypes.POINTER(wintypes.DWORD)]
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL,
                                       wintypes.LPCWSTR]
    _kernel32.CreateEventW.restype = wintypes.HANDLE
    _kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    _kernel32.WaitForMultipleObjects.argtypes = [
        wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD]
    _kernel32.WaitForMultipleObjects.restype = wintypes.DWORD
    _advapi32.RegNotifyChangeKeyValue.argtypes = [
        wintypes.HKEY, wintypes.BOOL, wintypes.DWORD, wintypes.HANDLE, wintypes.BOOL]
    _advapi32.RegNotifyChangeKeyValue.restype = wintypes.LONG
    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    _ole32.CoInitializeEx.restype = ctypes.c_long
    _ole32.CoUninitialize.argtypes = []
    _ole32.CoUninitialize.restype = None
    _ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    _ole32.CoTaskMemFree.restype = None

_COINIT_MULTITHREADED = 0x0
_COINIT_APARTMENTTHREADED = 0x2
_S_OK = 0
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_REG_NOTIFY_CHANGE_NAME = 0x1
_REG_NOTIFY_CHANGE_LAST_SET = 0x4
_WAIT_OBJECT_0 = 0
_INFINITE = 0xFFFFFFFF
# Core Audio's data flows, the device role read here, and the states asked
# about (mmdeviceapi.h, audiosessiontypes.h).
_E_RENDER, _E_CAPTURE = 0, 1
_E_CONSOLE = 0
_DEVICE_STATE_ACTIVE = 0x1
_AUDIO_SESSION_STATE_ACTIVE = 1

# What has been said on stderr already: a reader that fails fails at every
# read, three times a second through a meeting.
_said = set()
# Taken while comtypes is imported for the first time (see _import_comtypes).
_comtypes_import = threading.Lock()
# What each thread reads Teams' windows with: COM objects belong to the
# thread that made them.
_local = threading.local()


def mic_in_use():
    """Whether Teams holds the microphone now, by Windows' record of it.

    Teams' entry carries when it last took the microphone and when it let
    go; the time it let go is 0 while it holds it. False when there is no
    entry - Teams has never asked for the microphone - and anywhere but
    Windows.
    """
    if sys.platform != "win32":
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            _MIC_STORE + "\\" + _TEAMS_MIC_ENTRY) as entry:
            started = _registry_number(entry, "LastUsedTimeStart")
            stopped = _registry_number(entry, "LastUsedTimeStop")
    except OSError:
        return False
    # Taken at some time, and not let go since.
    return bool(started) and not stopped


def mute_from_name(name):
    """Teams' mute, read off its microphone button's name, which says what
    pressing it would do: "Unmute mic ..." while muted, "Mute mic ..." while
    not. Any other name - another language, a renamed button - is None:
    the mute is not known."""
    if name.startswith("Unmute mic"):
        return True
    if name.startswith("Mute mic"):
        return False
    return None


def read_windows(teams_has_mic=False):
    """Teams' windows, with the buttons found on them: (uia_ok, windows).

    The windows are Teams' visible top-level TeamsWebView windows, found
    afresh on every read, since Teams may have restarted since the last. A
    minimised window is visible to Windows, and listed: Teams minimises a
    meeting's window while its screen is shared, and the meeting goes on in
    it. Each window is read with a single search for the three buttons -
    but a meeting's compact view, which is listed as part of its meeting,
    with nothing on it, and not searched (_read_folding_views).

    A search walks the window's whole tree on Teams' side, a tenth of a
    second and more (measured on this machine; asking one button its name
    takes half a millisecond), so a window found in a call keeps its
    microphone button. While Teams holds the microphone - the caller has
    just read it, `teams_has_mic` - later reads only ask that button its
    name, and the window is taken to be still in its call: Teams holds the
    microphone through a call, and the rules end none while it does. Once
    the button stops answering - Teams has drawn it anew - the window is
    searched again. Without the microphone every window is searched, so
    that a call's end is seen in the window itself, whatever becomes of a
    button kept from it.

    A read that fails on any one window fails as a whole, (False, ()):
    the rules take a window missing from a read that worked to be closed.
    (False, ()) as well when UI Automation cannot be started, and anywhere
    but Windows.
    """
    if sys.platform != "win32":
        return False, ()
    with _com() as joined_here:
        try:
            return _read_windows(teams_has_mic)
        finally:
            if joined_here:
                # COM leaves this thread with the block, and what was made
                # in it goes first.
                _local.__dict__.pop("windows", None)


def teams_endpoints():
    """The devices Teams records from and plays to, as (microphone,
    speakers): the endpoint ids (IMMDevice.GetId, the ids soundcard knows
    devices by) of the first device holding an ACTIVE capture, and an
    ACTIVE render session, of a Teams process. "" for either that is not
    found or cannot be read, and anywhere but Windows."""
    if sys.platform != "win32":
        return "", ""
    with _com():
        return _read_endpoints(_teams_endpoint)


def default_endpoints():
    """Windows' default recording and playback devices for the console
    role, as (microphone, speakers) endpoint ids. "" for either there is
    none of or that cannot be read, and anywhere but Windows."""
    if sys.platform != "win32":
        return "", ""
    with _com():
        return _read_endpoints(_default_endpoint)


def _say_once(message):
    if message not in _said:
        _said.add(message)
        print(f"dikte: Teams: {message}", file=sys.stderr)


def _registry_number(key, name):
    try:
        return winreg.QueryValueEx(key, name)[0]
    except FileNotFoundError:
        return 0


@contextlib.contextmanager
def _com():
    """The calling thread in COM while the block runs. Yields whether this
    call is what brought it in, so that what is made in the block can be
    let go before it leaves.

    The thread joins the multithreaded apartment, unless it is in a
    single-threaded one already - Qt's GUI thread is - which serves as well.
    """
    hr = _ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
    try:
        _import_comtypes(_COINIT_MULTITHREADED if hr >= 0 else _COINIT_APARTMENTTHREADED)
        yield hr == _S_OK
    finally:
        if hr >= 0:
            _ole32.CoUninitialize()


def _import_comtypes(apartment):
    """Import comtypes, the first time on a thread that is in COM.

    comtypes joins the thread that first imports it, as a single-threaded
    apartment unless sys.coinit_flags says otherwise, and does not import
    at all on a thread in the other one: it is told the one this thread is
    in. Not installed, it is missed by what uses it, which says so.
    """
    with _comtypes_import:
        if "comtypes" in sys.modules:
            return
        sys.coinit_flags = apartment
        try:
            import comtypes  # noqa: F401
        except ImportError:
            pass
        finally:
            del sys.coinit_flags


def _read_windows(teams_has_mic):
    reader = getattr(_local, "windows", None)
    if reader is None:
        try:
            reader = _local.windows = _WindowReader.start()
        except Exception as exc:
            _say_once(f"UI Automation could not be started ({exc!r})")
            return False, ()
    return reader.read(_teams_windows(), teams_has_mic)


def _teams_windows():
    """Teams' visible top-level TeamsWebView windows, as (hwnd, title)."""
    handles = []

    def collect(hwnd, _):
        handles.append(hwnd)
        return True

    _user32.EnumWindows(_WNDENUMPROC(collect), 0)
    programs = {}   # pid -> program, for this read only
    shown = []
    for hwnd in handles:
        if _class_name(hwnd) != _TEAMS_WINDOW_CLASS or not _user32.IsWindowVisible(hwnd):
            continue
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in programs:
            programs[pid.value] = _program(pid.value)
        if programs[pid.value] == _TEAMS_PROGRAM:
            shown.append((hwnd, _window_title(hwnd)))
    return shown


def _class_name(hwnd):
    name = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, name, len(name))
    return name.value


def _window_title(hwnd):
    # Another program's window: its caption is read without a message to
    # it, so a hung Teams cannot hang the read here.
    title = ctypes.create_unicode_buffer(_user32.GetWindowTextLengthW(hwnd) + 1)
    _user32.GetWindowTextW(hwnd, title, len(title))
    return title.value


def _program(pid):
    """A process's program by its file name, lower-cased, or "" when it
    cannot be told (focus.py reads the focused window's the same way)."""
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        path = ctypes.create_unicode_buffer(size.value)
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            return ""
        return os.path.basename(path.value).lower()
    finally:
        _kernel32.CloseHandle(handle)


class _WindowReader:
    """UI Automation as one thread reads Teams' windows with it: one
    search for the three buttons, and the microphone buttons of the windows
    found in a call, by window (read_windows says why).

    `uia` is an IUIAutomation, `buttons` the condition that finds the three
    buttons, `descendants` the scope searched, and `error` what UI
    Automation raises (comtypes' COMError); start() makes them.
    """

    def __init__(self, uia, buttons, descendants, error):
        self._uia, self._buttons = uia, buttons
        self._descendants, self._error = descendants, error
        self._in_call = {}   # hwnd -> its microphone button

    @classmethod
    def start(cls):
        """UI Automation, started on this thread."""
        import comtypes.client

        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as lib

        uia = comtypes.client.CreateObject(lib.CUIAutomation, interface=lib.IUIAutomation)
        join, hangup, mic = (uia.CreatePropertyCondition(lib.UIA_AutomationIdPropertyId, button)
                             for button in (_JOIN_BUTTON, _HANGUP_BUTTON, _MIC_BUTTON))
        return cls(uia, uia.CreateOrCondition(uia.CreateOrCondition(join, hangup), mic),
                   lib.TreeScope_Descendants, comtypes.COMError)

    def read(self, shown, teams_has_mic):
        """(uia_ok, windows) for the windows `shown`, as (hwnd, title)."""
        for hwnd in self._in_call.keys() - {hwnd for hwnd, _ in shown}:
            # Closed: Windows may hand its handle to another window.
            del self._in_call[hwnd]
        try:
            return True, _read_folding_views(
                shown, functools.partial(self._window, teams_has_mic=teams_has_mic))
        except self._error:
            return False, ()

    def _window(self, hwnd, title, teams_has_mic):
        # Taken out, and put back only by a read of the window that works.
        button = self._in_call.pop(hwnd, None)
        if button is not None and teams_has_mic:
            try:
                muted = mute_from_name(button.CurrentName)
            except self._error:
                pass   # drawn anew, or gone: searched for below
            else:
                self._in_call[hwnd] = button
                return TeamsWindow(hwnd, title, prejoin=False, in_call=True, muted=muted)
        found = self._uia.ElementFromHandle(hwnd).FindAll(self._descendants,
                                                          self._buttons)
        buttons = {}
        for i in range(found.Length):
            element = found.GetElement(i)
            buttons.setdefault(element.CurrentAutomationId, element)
        mic = buttons.get(_MIC_BUTTON)
        in_call = _HANGUP_BUTTON in buttons
        muted = None if mic is None else mute_from_name(mic.CurrentName)
        # Kept only beside the hang-up button: a window whose microphone
        # button is drawn a moment before it would never be searched again,
        # and never be seen in its call. The sharing bar carries the
        # microphone button alone, and is searched every time.
        if mic is not None and in_call:
            self._in_call[hwnd] = mic
        return TeamsWindow(hwnd, title, prejoin=_JOIN_BUTTON in buttons,
                           in_call=in_call, muted=muted)


def _read_folding_views(shown, search):
    """The windows `shown`, as (hwnd, title), each read by `search(hwnd,
    title)` - all but a meeting's secondary views, which are listed with
    nothing on them, and not searched.

    Beside a meeting's own window, minimised, Teams opens a compact view of
    the meeting titled after it ("Meeting compact view | code session |
    Microsoft Teams" beside "code session | Microsoft Teams"), with a
    hang-up and a microphone button of its own. Read as it is, it would be a
    meeting of its own: a "busy" for every compact view Teams opens, and a
    question or a recording tied to a window that closes as soon as the
    meeting's own is shown again. Listed blank, it does not vanish from the
    read, and the meeting is followed through its own window, listed beside
    it. A view is a window whose title ends with " | " and another listed
    window's title - titles rather than words, so that the rule holds in
    any language Teams speaks. A title of one part ("Microsoft Teams",
    which a window carries before Teams names it) makes no window a view of
    it: every Teams title ends in it.
    """
    titles = [title for _, title in shown]
    views = {title for title in titles
             if any(" | " in other and title.endswith(" | " + other) for other in titles)}
    return tuple(TeamsWindow(hwnd, title, prejoin=False, in_call=False, muted=None)
                 if title in views else search(hwnd, title)
                 for hwnd, title in shown)


def _read_endpoints(endpoint):
    """(microphone, speakers) by `endpoint(enumerator, flow)`."""
    try:
        enumerator = _device_enumerator()
        return endpoint(enumerator, _E_CAPTURE), endpoint(enumerator, _E_RENDER)
    except Exception as exc:
        _say_once(f"the sound devices could not be read ({exc!r})")
        return "", ""


def _teams_endpoint(enumerator, flow):
    """The first device of `flow` on which a Teams process holds an ACTIVE
    session - one it has held and let go of stays on the list, inactive -
    by its id, or ""."""
    audio = _core_audio()
    programs = {}   # pid -> program, for this read only
    devices = enumerator.EnumAudioEndpoints(flow, _DEVICE_STATE_ACTIVE)
    for i in range(devices.GetCount()):
        device = devices.Item(i)
        manager = device.Activate(audio.IAudioSessionManager2._iid_, audio.CLSCTX_ALL,
                                  None).QueryInterface(audio.IAudioSessionManager2)
        sessions = manager.GetSessionEnumerator()
        for s in range(sessions.GetCount()):
            session = sessions.GetSession(s).QueryInterface(audio.IAudioSessionControl2)
            if session.GetState() != _AUDIO_SESSION_STATE_ACTIVE:
                continue
            pid = session.GetProcessId()
            if pid not in programs:
                programs[pid] = _program(pid)
            if programs[pid] == _TEAMS_PROGRAM:
                return _device_id(device)
    return ""


def _default_endpoint(enumerator, flow):
    try:
        device = enumerator.GetDefaultAudioEndpoint(flow, _E_CONSOLE)
    except _core_audio().COMError:
        # No such device: nothing plugged in to play or record with.
        return ""
    return _device_id(device)


def _device_enumerator():
    audio = _core_audio()
    return audio.CoCreateInstance(audio.CLSID_MMDeviceEnumerator,
                                  interface=audio.IMMDeviceEnumerator,
                                  clsctx=audio.CLSCTX_INPROC_SERVER)


def _device_id(device):
    pointer = device.GetId()
    try:
        return ctypes.wstring_at(pointer)
    finally:
        _ole32.CoTaskMemFree(pointer)


@functools.cache
def _core_audio():
    """Core Audio's interfaces as comtypes declares them: AudioSessions.cs
    in experiments/teams-desktop-probe/measure, cut down to the calls made
    here. A table is spelled out up to the last method called; the methods
    named without arguments are never called and only hold their places."""
    from types import SimpleNamespace

    import comtypes
    from comtypes import COMMETHOD, GUID, STDMETHOD, IUnknown

    hresult, out, pointer = ctypes.HRESULT, ["out"], ctypes.POINTER

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [
            COMMETHOD([], hresult, "Activate",
                      (["in"], pointer(GUID), "iid"), (["in"], wintypes.DWORD, "clsctx"),
                      (["in"], ctypes.c_void_p, "params"),
                      (out, pointer(pointer(IUnknown)), "interface")),
            STDMETHOD(hresult, "OpenPropertyStore", []),
            # An LPWSTR the caller frees, so taken as the bare pointer.
            COMMETHOD([], hresult, "GetId", (out, pointer(ctypes.c_void_p), "id")),
        ]

    class IMMDeviceCollection(IUnknown):
        _iid_ = GUID("{0BD7A1BE-7A1A-44DB-8397-CC5392387B5E}")
        _methods_ = [
            COMMETHOD([], hresult, "GetCount", (out, pointer(wintypes.UINT), "count")),
            COMMETHOD([], hresult, "Item", (["in"], wintypes.UINT, "index"),
                      (out, pointer(pointer(IMMDevice)), "device")),
        ]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [
            COMMETHOD([], hresult, "EnumAudioEndpoints",
                      (["in"], ctypes.c_int, "flow"), (["in"], wintypes.DWORD, "mask"),
                      (out, pointer(pointer(IMMDeviceCollection)), "devices")),
            COMMETHOD([], hresult, "GetDefaultAudioEndpoint",
                      (["in"], ctypes.c_int, "flow"), (["in"], ctypes.c_int, "role"),
                      (out, pointer(pointer(IMMDevice)), "device")),
        ]

    class IAudioSessionControl2(IUnknown):
        _iid_ = GUID("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")
        _methods_ = [
            COMMETHOD([], hresult, "GetState", (out, pointer(ctypes.c_int), "state")),
            STDMETHOD(hresult, "GetDisplayName", []),
            STDMETHOD(hresult, "SetDisplayName", []),
            STDMETHOD(hresult, "GetIconPath", []),
            STDMETHOD(hresult, "SetIconPath", []),
            STDMETHOD(hresult, "GetGroupingParam", []),
            STDMETHOD(hresult, "SetGroupingParam", []),
            STDMETHOD(hresult, "RegisterAudioSessionNotification", []),
            STDMETHOD(hresult, "UnregisterAudioSessionNotification", []),
            STDMETHOD(hresult, "GetSessionIdentifier", []),
            STDMETHOD(hresult, "GetSessionInstanceIdentifier", []),
            COMMETHOD([], hresult, "GetProcessId", (out, pointer(wintypes.DWORD), "pid")),
        ]

    class IAudioSessionEnumerator(IUnknown):
        _iid_ = GUID("{E2F5BB11-0570-40CA-ACDD-3AA01277DEE8}")
        _methods_ = [
            COMMETHOD([], hresult, "GetCount", (out, pointer(ctypes.c_int), "count")),
            COMMETHOD([], hresult, "GetSession", (["in"], ctypes.c_int, "index"),
                      (out, pointer(pointer(IUnknown)), "session")),
        ]

    class IAudioSessionManager2(IUnknown):
        _iid_ = GUID("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
        _methods_ = [
            STDMETHOD(hresult, "GetAudioSessionControl", []),
            STDMETHOD(hresult, "GetSimpleAudioVolume", []),
            COMMETHOD([], hresult, "GetSessionEnumerator",
                      (out, pointer(pointer(IAudioSessionEnumerator)), "sessions")),
        ]

    return SimpleNamespace(
        CLSID_MMDeviceEnumerator=GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"),
        CLSCTX_ALL=comtypes.CLSCTX_ALL,
        CLSCTX_INPROC_SERVER=comtypes.CLSCTX_INPROC_SERVER,
        CoCreateInstance=comtypes.CoCreateInstance,
        COMError=comtypes.COMError,
        IMMDeviceEnumerator=IMMDeviceEnumerator,
        IAudioSessionManager2=IAudioSessionManager2,
        IAudioSessionControl2=IAudioSessionControl2,
    )


# ---- watching ---------------------------------------------------------------

# Which signal each of the tracker's actions is said in.
_SIGNALS = {"ask": "asked", "withdraw": "withdrawn", "start": "start_requested",
            "mute": "mute_changed", "stop": "stop_requested", "limited": "limited",
            "busy": "busy"}


class _Run:
    """One run of the reading thread, and how the GUI thread stops it: an
    event the thread waits on beside the microphone record."""

    def __init__(self, wake_event=None):
        self.stopping = False
        self.thread = None
        # Readings made by the thread, and handled on the GUI thread, by
        # number: what the tracker wants is known as of the last handled.
        self.emitted = 0
        self.handled = 0
        self._lock = threading.Lock()
        self.wake_event = wake_event

    def stop(self):
        self.stopping = True
        with self._lock:
            if self.wake_event:
                _kernel32.SetEvent(self.wake_event)

    def close(self):
        """Let the event go: by the thread, as it ends."""
        with self._lock:
            if self.wake_event:
                _kernel32.CloseHandle(self.wake_event)
            self.wake_event = None


class TeamsWatcher(QObject):
    """Teams watched for meetings, and what the rules make of it said in
    signals, on the thread the watcher was made on - the GUI thread.

    Teams is read on a daemon thread of its own, in COM's multithreaded
    apartment, so that nothing on the GUI thread ever waits on Teams. The
    thread spends no time waiting for a meeting: it sleeps until Windows
    says its record of who holds the microphone has changed
    (RegNotifyChangeKeyValue). From the moment Teams holds the microphone
    until the tracker lets the meeting go, it reads every POLL_SECONDS.
    Teams' windows are read when Teams holds the microphone or the tracker
    wants them read (wants_uia); a reading that leaves them unread says
    they were read and nothing was on show (uia_ok, no windows), which is
    true then: nothing is asked or recorded, and no meeting holds the
    microphone. Each reading crosses to this thread in a signal, numbered,
    and the tracker runs here. What the tracker wants is known on the
    reading thread as of the last reading handled here; while one it sent
    is still on its way, it reads the windows, and reads again in
    POLL_SECONDS, whatever it last knew.

    The thread runs only on Windows and only while the mode is not "off".
    set_mode("off") tells it to stop and does not wait for it - the GUI
    thread never waits on a read of Teams - takes back a question still on
    the card, and leaves a recording under way alone: it is stopped by
    hand. A reading still on its way from a stopped thread is dropped.
    Switched on again, the watcher starts afresh, and knows nothing of a
    recording it started before: set_recording_elsewhere(True) tells it of
    one still running. shutdown(), for the application's exit, stops the
    thread and waits for it, up to _STOP_WAIT, so that it lets go of COM
    before the process does.
    """

    asked = pyqtSignal(str, str)                 # kind, the meeting's name
    withdrawn = pyqtSignal()
    start_requested = pyqtSignal(str, str, bool)  # kind, title, asked
    stop_requested = pyqtSignal()
    mute_changed = pyqtSignal(object)            # True, False or None (not known)
    limited = pyqtSignal()
    busy = pyqtSignal(str)                       # the name not recorded
    # A reading, from the reading thread: its run and number, whether Teams
    # holds the microphone, uia_ok, the windows, and when it was made.
    _reading = pyqtSignal(object, int, bool, bool, object, float)

    def __init__(self, mode="off", parent=None):
        super().__init__(parent)
        self._tracker = TeamsTracker(mode)
        self._elsewhere = False
        # What the reading thread goes by, set here after every call into
        # the tracker: whether to read the windows, and whether to keep
        # reading every POLL_SECONDS rather than wait for the microphone.
        self._wants_uia = False
        self._following = False
        self._run = None
        self._stopped = []   # runs told to stop, perhaps still finishing a read
        self._reading.connect(self._observe)
        self._start_reading()

    @property
    def mode(self):
        """"off", "ask" or "auto"."""
        return self._tracker.mode

    def set_mode(self, mode):
        """"off", "ask" or "auto"; the class says what switching does."""
        if mode == self._tracker.mode:
            return
        if mode == "off":
            self._stop_reading()   # without waiting for it
            on_card = self._tracker.question is not None and not self._tracker.answered
            self._tracker.mode = "off"
            if on_card:
                self.withdrawn.emit()
        elif self._tracker.mode == "off":
            self._tracker = TeamsTracker(mode)
            self._start_reading()
        else:
            self._tracker.mode = mode
        self._pace()

    def answer(self, record):
        """The card's "Record" (True) or "Not this time". A click that
        comes when no question is open - on a card already taken back - is
        dropped, so that it cannot land on a question put after it."""
        self._act(self._tracker.answer(record, time.monotonic()))

    def recording_ended(self):
        """The recording this started was stopped or cancelled by hand."""
        self._tracker.recording_ended()
        self._pace()

    def set_recording_elsewhere(self, elsewhere):
        """Whether a meeting recording this did not start is under way."""
        self._elsewhere = bool(elsewhere)

    def shutdown(self):
        """Stop reading, and wait for the thread - and any switched off a
        moment before, still finishing a read - up to _STOP_WAIT in all:
        for the application's exit."""
        self._stop_reading()
        deadline = time.monotonic() + _STOP_WAIT
        for run in self._stopped:
            run.thread.join(max(0.0, deadline - time.monotonic()))
        self._stopped = []

    # ---- the GUI thread ----------------------------------------------------

    @pyqtSlot(object, int, bool, bool, object, float)
    def _observe(self, run, number, mic_in_use, uia_ok, windows, now):
        if run is not self._run:
            return
        observation = Observation(mic_in_use=mic_in_use, uia_ok=uia_ok,
                                  windows=windows, recording_elsewhere=self._elsewhere)
        self._act(self._tracker.observe(observation, now))
        # Handled only now, with what the tracker wants told to the thread:
        # a read made while the signals were going out - the card going up -
        # is still made as if behind. Never backwards, should a slot have
        # handled a later reading in an event loop of its own.
        run.handled = max(run.handled, number)

    def _act(self, actions):
        for name, *args in actions:
            getattr(self, _SIGNALS[name]).emit(*args)
        self._pace()

    def _pace(self):
        self._wants_uia = self._tracker.wants_uia
        # From Teams taking the microphone until the tracker lets the
        # meeting go, which takes readings to come and tell it so.
        self._following = self._tracker.watching

    def _start_reading(self):
        if sys.platform != "win32" or self._tracker.mode == "off":
            return
        run = self._run = _Run(_kernel32.CreateEventW(None, False, False, None))
        run.thread = threading.Thread(target=self._read_loop, args=(run,),
                                      name="teams-watcher", daemon=True)
        run.thread.start()

    def _stop_reading(self):
        """Tell the thread to stop, without waiting for it."""
        run, self._run = self._run, None
        if run is not None:
            run.stop()
            self._stopped = [old for old in self._stopped if old.thread.is_alive()] + [run]

    # ---- the reading thread ------------------------------------------------

    def _read_loop(self, run):
        with _com():
            changed = _kernel32.CreateEventW(None, False, False, None)
            events = (wintypes.HANDLE * 2)(changed, run.wake_event)
            store = _open_mic_store()
            armed = False
            try:
                while not run.stopping:
                    if store is not None and not armed:
                        # Before the read, so that a change made during it
                        # is not missed.
                        armed = _watch(store, changed)
                    try:
                        soon = self._poll(run)
                    except Exception:
                        _say_once(traceback.format_exc())
                        soon = True
                    wait = round(POLL_SECONDS * 1000) if soon else _INFINITE
                    if _kernel32.WaitForMultipleObjects(2, events, False, wait) == _WAIT_OBJECT_0:
                        armed = False
            finally:
                if store is not None:
                    store.Close()
                _kernel32.CloseHandle(changed)
                # Let go on this thread, while it is still in COM.
                _local.__dict__.pop("windows", None)
                run.close()

    def _poll(self, run):
        """One reading, handed to the GUI thread. Answers whether to read
        again in POLL_SECONDS rather than wait for the microphone record."""
        # A reading still on its way may change what the tracker wants:
        # until it has been handled, the windows are read rather than said
        # to be empty, and the thread does not go to sleep.
        behind = run.handled < run.emitted
        mic = mic_in_use()
        if mic or self._wants_uia or behind:
            try:
                uia_ok, windows = read_windows(teams_has_mic=mic)
            except Exception:
                _say_once(traceback.format_exc())
                uia_ok, windows = False, ()
        else:
            uia_ok, windows = True, ()
        run.emitted += 1
        self._reading.emit(run, run.emitted, mic, uia_ok, windows, time.monotonic())
        return mic or self._following or behind


def _open_mic_store():
    """Windows' record of who holds the microphone, opened to be watched;
    None when it cannot be, and then only a stop wakes the thread."""
    try:
        return winreg.OpenKey(winreg.HKEY_CURRENT_USER, _MIC_STORE, 0,
                              winreg.KEY_NOTIFY | winreg.KEY_READ)
    except OSError as exc:
        _say_once(f"the microphone record cannot be watched ({exc})")
        return None


def _watch(store, event):
    """Have `event` set at the next change anywhere under the record:
    Teams' entry is one of its subkeys. Answers whether it will be."""
    status = _advapi32.RegNotifyChangeKeyValue(
        store.handle, True, _REG_NOTIFY_CHANGE_NAME | _REG_NOTIFY_CHANGE_LAST_SET,
        event, True)
    if status:
        _say_once(f"the microphone record cannot be watched ({ctypes.FormatError(status)})")
    return status == 0
