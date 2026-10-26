"""Noticing a Teams meeting: the rules that turn what Teams shows into actions.

TeamsTracker is handed what one poll saw - whether Teams holds the
microphone, and its windows with the join, hang-up and microphone buttons
on them - and answers with what the application should do: ask, start,
mute, stop. No Qt, no Windows and no clock in the rules: time is the `now`
each call is given, so a meeting of an hour is a handful of lines, and the
measured awkwardness of the real signals (the microphone let go for a
second while joining, one read of the buttons failing mid-meeting) is
written down as rules rather than left to a live Teams.

Below the rules: the readers, run once against this machine, whether Teams
is open on it or not, and the watcher that carries their readings to the
rules and the rules' answers out as signals, fed readings by hand.
"""

import threading
import unittest
from unittest import mock

import teams
from teams import END_GRACE, FALLBACK_AFTER, FALLBACK_END_GRACE
from tests.support import linux_only, windows_only

TITLE = "Weekly sync | Microsoft Teams"
JOIN_TITLE = "Meeting join | Weekly sync | Microsoft Teams"
CALL_TITLE = "Echo | Microsoft Teams"
OTHER_JOIN_TITLE = "Meeting join | Budget | Microsoft Teams"
NAME = "Weekly sync"   # what the card shows of TITLE and JOIN_TITLE


def w(hwnd=1, title=TITLE, prejoin=False, in_call=False, muted=None):
    """One Teams window, as a read of its buttons comes back."""
    return teams.TeamsWindow(hwnd=hwnd, title=title, prejoin=prejoin,
                             in_call=in_call, muted=muted)


def obs(*windows, mic=True, uia=True, elsewhere=False):
    """What one poll saw: by default Teams holding the microphone, its
    windows read, and no other meeting being recorded."""
    return teams.Observation(mic_in_use=mic, uia_ok=uia, windows=windows,
                             recording_elsewhere=elsewhere)


PREJOIN = w(title=JOIN_TITLE, prejoin=True)
IN_MEETING = w(in_call=True, muted=False)
# Teams' own main window: open the whole time, and neither a join screen
# nor a call.
MAIN = w(hwnd=5, title="Chat | Microsoft Teams")


class Tracking(unittest.TestCase):

    def recording(self, mode="auto"):
        """A tracker recording the meeting in window 1, unmuted: joined at
        t=1 and last seen in the call at t=10."""
        tracker = teams.TeamsTracker(mode)
        tracker.observe(obs(PREJOIN), 0.0)
        if mode == "ask":
            tracker.answer(True, 0.5)
        started = tracker.observe(obs(IN_MEETING), 1.0)
        self.assertEqual(started[0][0], "start")
        tracker.observe(obs(IN_MEETING), 10.0)
        return tracker

    def test_off_does_nothing(self):
        tracker = teams.TeamsTracker("off")
        self.assertEqual(tracker.observe(obs(PREJOIN), 0.0), [])
        self.assertEqual(tracker.observe(obs(IN_MEETING), 1.0), [])
        self.assertEqual(tracker.observe(obs(uia=False), 1.0 + FALLBACK_AFTER), [])
        self.assertEqual(tracker.answer(True, 30.0), [])
        self.assertFalse(tracker.wants_uia)
        # Switched off mid-meeting, the recording is left to whoever stops
        # it by hand: its window closing is not a stop any more.
        tracker = self.recording()
        tracker.mode = "off"
        self.assertEqual(tracker.observe(obs(MAIN), 11.0), [])
        self.assertFalse(tracker.wants_uia)

    def test_the_prejoin_screen_asks_once(self):
        tracker = teams.TeamsTracker("ask")
        self.assertEqual(tracker.observe(obs(PREJOIN), 0.0),
                         [("ask", "meeting", NAME)])
        self.assertEqual(tracker.observe(obs(PREJOIN), 0.3), [])
        self.assertEqual(tracker.observe(obs(PREJOIN), 0.6), [])
        self.assertTrue(tracker.wants_uia)

    def test_record_at_prejoin_starts_on_join_not_before(self):
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(PREJOIN), 0.0)
        self.assertEqual(tracker.answer(True, 1.0), [])
        self.assertEqual(tracker.observe(obs(PREJOIN), 1.3), [])
        self.assertEqual(tracker.observe(obs(PREJOIN), 4.0), [])
        self.assertEqual(tracker.observe(obs(IN_MEETING), 5.0),
                         [("start", "meeting", TITLE, True), ("mute", False)])

    def test_an_answer_after_joining_starts_at_once(self):
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(PREJOIN), 0.0)
        # Joined with the card still up: it stays up, nothing starts.
        self.assertEqual(tracker.observe(obs(IN_MEETING), 4.0), [])
        self.assertEqual(tracker.observe(obs(IN_MEETING), 8.0), [])
        self.assertEqual(tracker.answer(True, 9.0),
                         [("start", "meeting", TITLE, True), ("mute", False)])

    def test_not_this_time_is_not_asked_again_in_that_meeting(self):
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(PREJOIN), 0.0)
        self.assertEqual(tracker.answer(False, 1.0), [])
        self.assertEqual(tracker.observe(obs(PREJOIN), 1.3), [])
        self.assertEqual(tracker.observe(obs(IN_MEETING), 2.0), [])
        self.assertEqual(tracker.observe(obs(IN_MEETING, mic=False), 3.0), [])
        self.assertEqual(tracker.observe(obs(IN_MEETING), 4.0), [])
        # The meeting is over once the microphone has been free a while
        # with no meeting window left, and with it the decision: the next
        # meeting is asked about, even in a window Windows hands the same
        # handle.
        self.assertEqual(tracker.observe(obs(MAIN, mic=False), 10.0), [])
        self.assertEqual(
            tracker.observe(obs(MAIN, mic=False), 10.0 + FALLBACK_END_GRACE), [])
        self.assertEqual(tracker.observe(obs(PREJOIN), 30.0),
                         [("ask", "meeting", NAME)])

    def test_auto_starts_a_meeting_on_join_without_asking(self):
        tracker = teams.TeamsTracker("auto")
        self.assertEqual(tracker.observe(obs(PREJOIN), 0.0), [])
        self.assertTrue(tracker.wants_uia)
        self.assertEqual(tracker.observe(obs(IN_MEETING), 3.0),
                         [("start", "meeting", TITLE, False), ("mute", False)])

    def test_a_call_is_asked_even_in_auto(self):
        call = w(title=CALL_TITLE, in_call=True, muted=False)
        for mode in ("ask", "auto"):
            with self.subTest(mode=mode):
                tracker = teams.TeamsTracker(mode)
                self.assertEqual(tracker.observe(obs(call), 0.0),
                                 [("ask", "call", "Echo")])
                self.assertEqual(tracker.observe(obs(call), 0.3), [])
                self.assertEqual(tracker.answer(True, 2.0),
                                 [("start", "call", CALL_TITLE, True),
                                  ("mute", False)])

    def test_mute_is_told_only_when_it_changes(self):
        tracker = self.recording()
        self.assertEqual(tracker.observe(obs(w(in_call=True, muted=False)), 11.0), [])
        self.assertEqual(tracker.observe(obs(w(in_call=True, muted=True)), 12.0),
                         [("mute", True)])
        self.assertEqual(tracker.observe(obs(w(in_call=True, muted=True)), 13.0), [])
        # A button whose name cannot be read is a mute nobody knows, which
        # is told as such rather than taken for an open microphone.
        self.assertEqual(tracker.observe(obs(w(in_call=True, muted=None)), 14.0),
                         [("mute", None)])
        self.assertEqual(tracker.observe(obs(w(in_call=True, muted=False)), 15.0),
                         [("mute", False)])
        # A recording starts unmuted, so the next one is told its mute
        # again even when it is the value told last.
        self.assertEqual(tracker.observe(obs(MAIN), 16.0), [("stop",)])
        other = w(hwnd=2, title=OTHER_JOIN_TITLE, prejoin=True)
        self.assertEqual(tracker.observe(obs(MAIN, other), 17.0), [])
        joined = w(hwnd=2, in_call=True, muted=False)
        self.assertEqual(tracker.observe(obs(MAIN, joined), 18.0),
                         [("start", "meeting", TITLE, False), ("mute", False)])

    def test_a_meeting_joined_muted_starts_muted(self):
        muted = w(in_call=True, muted=True)
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(PREJOIN), 0.0)
        tracker.answer(True, 1.0)
        self.assertEqual(tracker.observe(obs(muted), 2.0),
                         [("start", "meeting", TITLE, True), ("mute", True)])
        # Answered only after joining muted: the same, at the answer.
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(PREJOIN), 0.0)
        tracker.observe(obs(muted), 2.0)
        self.assertEqual(tracker.answer(True, 3.0),
                         [("start", "meeting", TITLE, True), ("mute", True)])

    def test_a_one_second_microphone_blip_is_not_the_end(self):
        tracker = self.recording()
        # Teams lets go of the microphone for a second, and the hang-up
        # button is missing from that one read as well.
        self.assertEqual(tracker.observe(obs(w(), mic=False), 11.0), [])
        self.assertEqual(tracker.observe(obs(w(), mic=False), 11.7), [])
        self.assertEqual(tracker.observe(obs(IN_MEETING), 12.0), [])
        self.assertEqual(tracker.observe(obs(IN_MEETING), 12.0 + END_GRACE), [])
        self.assertEqual(
            tracker.observe(obs(IN_MEETING), 12.0 + FALLBACK_END_GRACE), [])

    def test_leave_stops_after_the_grace(self):
        tracker = self.recording()
        # Left: the window stays on its "you left" screen, the microphone free.
        left = obs(w(), mic=False)
        self.assertEqual(tracker.observe(left, 20.0), [])
        self.assertEqual(tracker.observe(left, 20.0 + END_GRACE - 0.3), [])
        self.assertEqual(tracker.observe(left, 20.0 + END_GRACE), [("stop",)])
        self.assertFalse(tracker.wants_uia)
        self.assertEqual(tracker.observe(left, 20.0 + FALLBACK_END_GRACE), [])
        # The two have to hold together: a hang-up button missing while
        # Teams still holds the microphone is not a leave, and the grace
        # counts from the moment both are true.
        tracker = self.recording()
        self.assertEqual(tracker.observe(obs(w()), 10.5), [])
        self.assertEqual(tracker.observe(obs(w()), 10.5 + END_GRACE + 1.0), [])
        released = 17.0
        self.assertEqual(tracker.observe(obs(w(), mic=False), released), [])
        self.assertEqual(
            tracker.observe(obs(w(), mic=False), released + END_GRACE - 0.5), [])
        self.assertEqual(
            tracker.observe(obs(w(), mic=False), released + END_GRACE), [("stop",)])

    def test_a_closed_meeting_window_stops_at_once(self):
        tracker = self.recording()
        # Teams has not even let go of the microphone yet.
        self.assertEqual(tracker.observe(obs(MAIN), 11.0), [("stop",)])
        self.assertEqual(tracker.observe(obs(MAIN), 11.3), [])

    def test_a_single_failed_read_mid_meeting_changes_nothing(self):
        tracker = self.recording()
        self.assertEqual(tracker.observe(obs(uia=False), 11.0), [])
        self.assertEqual(tracker.observe(obs(IN_MEETING), 11.3), [])
        # Nor at the join screen: the card is neither taken down nor put up
        # a second time.
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(PREJOIN), 0.0)
        self.assertEqual(tracker.observe(obs(uia=False), 0.3), [])
        self.assertEqual(tracker.observe(obs(PREJOIN), 0.6), [])

    def test_a_second_meeting_window_does_not_ask_while_recording(self):
        other = w(hwnd=2, title=OTHER_JOIN_TITLE, prejoin=True)
        other_joined = w(hwnd=2, title="Budget | Microsoft Teams", in_call=True)
        for mode in ("ask", "auto"):
            with self.subTest(mode=mode):
                tracker = self.recording(mode)
                self.assertEqual(tracker.observe(obs(IN_MEETING, other), 11.0),
                                 [("busy", "Budget")])
                self.assertEqual(tracker.observe(obs(IN_MEETING, other), 11.3), [])
                self.assertEqual(
                    tracker.observe(obs(IN_MEETING, other_joined), 12.0), [])

    def test_nothing_is_asked_while_another_meeting_records(self):
        call = w(hwnd=3, title=CALL_TITLE, in_call=True)
        for mode in ("ask", "auto"):
            with self.subTest(mode=mode):
                tracker = teams.TeamsTracker(mode)
                self.assertEqual(tracker.observe(obs(PREJOIN, elsewhere=True), 0.0), [])
                self.assertEqual(
                    tracker.observe(obs(IN_MEETING, call, elsewhere=True), 1.0), [])
                # Nor once that recording is stopped with the meeting still
                # going: the meeting was somebody else's to record.
                self.assertEqual(tracker.observe(obs(IN_MEETING, call), 2.0), [])
                # Nor a meeting Teams' window says nothing about.
                tracker = teams.TeamsTracker(mode)
                self.assertEqual(tracker.observe(obs(MAIN, elsewhere=True), 0.0), [])
                self.assertEqual(
                    tracker.observe(obs(MAIN, elsewhere=True), FALLBACK_AFTER), [])
        # A question already on the card is taken back.
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(PREJOIN), 0.0)
        self.assertEqual(tracker.observe(obs(PREJOIN, elsewhere=True), 1.0),
                         [("withdraw",)])

    def test_a_join_screen_seen_while_another_meeting_records_waits_for_it_to_stop(self):
        """Only a call on show is the meeting being recorded by hand. The
        next meeting's join screen, opened meanwhile, is that meeting's own:
        once the other recording stops it is asked about, or started on
        joining, like any other (found in review)."""
        other = w(hwnd=2, title=CALL_TITLE, in_call=True, muted=False)
        joined = w(in_call=True, muted=False)
        after_it = {"ask": ([("ask", "meeting", NAME)], []),
                    "auto": ([], [("start", "meeting", TITLE, False),
                                  ("mute", False)])}
        for mode, (joining, joining_done) in after_it.items():
            with self.subTest(mode=mode):
                tracker = teams.TeamsTracker(mode)
                self.assertEqual(tracker.observe(obs(MAIN, other, elsewhere=True), 0.0), [])
                self.assertEqual(
                    tracker.observe(obs(MAIN, other, PREJOIN, elsewhere=True), 1.0), [])
                self.assertEqual(
                    tracker.observe(obs(MAIN, other, PREJOIN, elsewhere=True), 1.3), [])
                # The other meeting left, and its recording stopped by hand.
                self.assertEqual(tracker.observe(obs(MAIN, PREJOIN), 2.0), joining)
                self.assertEqual(tracker.observe(obs(MAIN, joined), 4.0), joining_done)
                self.assertEqual(tracker.observe(obs(MAIN, joined), 30.0), [])
        # A question it took back is put again: it was never answered.
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(PREJOIN), 0.0)
        self.assertEqual(tracker.observe(obs(PREJOIN, elsewhere=True), 1.0),
                         [("withdraw",)])
        self.assertEqual(tracker.observe(obs(PREJOIN), 2.0),
                         [("ask", "meeting", NAME)])

    def test_a_recording_stopped_by_hand_is_not_asked_again(self):
        for mode in ("ask", "auto"):
            with self.subTest(mode=mode):
                tracker = self.recording(mode)
                tracker.recording_ended()
                self.assertEqual(tracker.observe(obs(IN_MEETING), 11.0), [])
                self.assertEqual(
                    tracker.observe(obs(w(in_call=True, muted=True)), 12.0), [])
                # Its window closing is no stop either: nothing is recording.
                self.assertEqual(tracker.observe(obs(MAIN), 13.0), [])

    def test_no_recognisable_window_falls_back_to_asking(self):
        tracker = teams.TeamsTracker("ask")
        self.assertEqual(tracker.observe(obs(MAIN), 0.0), [])
        self.assertEqual(tracker.observe(obs(MAIN), FALLBACK_AFTER - 0.3), [])
        self.assertEqual(tracker.observe(obs(MAIN), FALLBACK_AFTER),
                         [("limited",), ("ask", "unknown", "")])
        self.assertEqual(tracker.observe(obs(MAIN), FALLBACK_AFTER + 0.3), [])
        # Nothing to wait for that could be seen: the answer starts it, and
        # the mute is one nobody knows.
        self.assertEqual(tracker.answer(True, FALLBACK_AFTER + 1.0),
                         [("start", "unknown", "", True), ("mute", None)])

    def test_fallback_never_starts_by_itself_in_auto(self):
        tracker = teams.TeamsTracker("auto")
        self.assertEqual(tracker.observe(obs(uia=False), 0.0), [])
        self.assertEqual(tracker.observe(obs(uia=False), FALLBACK_AFTER - 0.3), [])
        self.assertEqual(tracker.observe(obs(uia=False), FALLBACK_AFTER),
                         [("limited",), ("ask", "unknown", "")])
        self.assertEqual(tracker.observe(obs(uia=False), FALLBACK_AFTER + 5.0), [])
        # The microphone let go with nobody answering: the card comes down.
        self.assertEqual(tracker.observe(obs(uia=False, mic=False), 30.0), [])
        self.assertEqual(
            tracker.observe(obs(uia=False, mic=False), 30.0 + FALLBACK_END_GRACE),
            [("withdraw",)])
        # The warning is said once for the life of the application.
        self.assertEqual(tracker.observe(obs(uia=False), 50.0), [])
        self.assertEqual(tracker.observe(obs(uia=False), 50.0 + FALLBACK_AFTER),
                         [("ask", "unknown", "")])

    def test_fallback_ends_when_the_microphone_stays_free(self):
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(uia=False), 0.0)
        tracker.observe(obs(uia=False), FALLBACK_AFTER)
        self.assertEqual(tracker.answer(True, 21.0),
                         [("start", "unknown", "", True), ("mute", None)])
        self.assertEqual(tracker.observe(obs(uia=False), 25.0), [])
        self.assertEqual(tracker.observe(obs(uia=False, mic=False), 30.0), [])
        self.assertEqual(tracker.observe(obs(uia=False), 31.0), [])
        free = obs(uia=False, mic=False)
        self.assertEqual(tracker.observe(free, 40.0), [])
        self.assertEqual(tracker.observe(free, 40.0 + FALLBACK_END_GRACE - 0.3), [])
        self.assertEqual(tracker.observe(free, 40.0 + FALLBACK_END_GRACE), [("stop",)])
        self.assertFalse(tracker.wants_uia)
        # The next meeting is read again rather than taken to be another
        # one Teams' window says nothing about.
        self.assertEqual(tracker.observe(obs(PREJOIN), 60.0),
                         [("ask", "meeting", NAME)])

    def test_a_question_nobody_answered_is_withdrawn_when_the_meeting_is_gone(self):
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(PREJOIN), 0.0)
        # The join screen closed without joining.
        self.assertEqual(tracker.observe(obs(MAIN), 2.0), [("withdraw",)])
        # A call whose window cannot be read any more: withdrawn when the
        # microphone has been free long enough to call it over.
        call = w(title=CALL_TITLE, in_call=True)
        tracker = teams.TeamsTracker("auto")
        tracker.observe(obs(call), 0.0)
        self.assertEqual(tracker.observe(obs(uia=False, mic=False), 1.0), [])
        self.assertEqual(
            tracker.observe(obs(uia=False, mic=False), 1.0 + FALLBACK_END_GRACE),
            [("withdraw",)])
        # An answered one closed its card when it was clicked.
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(PREJOIN), 0.0)
        tracker.answer(True, 1.0)
        self.assertEqual(tracker.observe(obs(MAIN), 2.0), [])

    def test_a_meeting_joined_again_after_a_leave_is_asked_again(self):
        """Teams' Rejoin takes the microphone back before the meeting is
        over, and the answer given was for the part that ended. Both modes
        treat the rejoin as the new meeting it is (found in review)."""
        rejoined = {"ask": [("ask", "meeting", NAME)],
                    "auto": [("start", "meeting", TITLE, False), ("mute", False)]}
        for mode, expected in rejoined.items():
            with self.subTest(mode=mode):
                tracker = self.recording(mode)
                left = obs(w(), mic=False)
                tracker.observe(left, 11.0)
                self.assertEqual(tracker.observe(left, 11.0 + END_GRACE), [("stop",)])
                self.assertEqual(tracker.observe(obs(IN_MEETING), 18.0), expected)

    def test_a_meeting_after_the_fallback_is_followed_by_its_windows(self):
        """Falling back is for while Teams' windows say nothing. A join
        screen read again ends it, so a meeting that follows a device test
        is neither missed after "Not this time" nor left to a card nobody
        answered (found in review)."""
        for mode in ("ask", "auto"):
            with self.subTest(mode=mode):
                tracker = teams.TeamsTracker(mode)
                tracker.observe(obs(MAIN), 0.0)
                self.assertEqual(tracker.observe(obs(MAIN), FALLBACK_AFTER),
                                 [("limited",), ("ask", "unknown", "")])
                tracker.answer(False, 21.0)
                tracker.observe(obs(MAIN, mic=False), 25.0)
                joining = tracker.observe(obs(MAIN, PREJOIN), 30.0)
                joined = tracker.observe(obs(MAIN, IN_MEETING), 40.0)
                if mode == "ask":
                    self.assertEqual(joining, [("ask", "meeting", NAME)])
                    self.assertEqual(joined, [])
                else:
                    self.assertEqual(joining, [])
                    self.assertEqual(joined, [("start", "meeting", TITLE, False),
                                              ("mute", False)])
        tracker = teams.TeamsTracker("auto")
        tracker.observe(obs(MAIN), 0.0)
        tracker.observe(obs(MAIN), FALLBACK_AFTER)
        self.assertEqual(tracker.observe(obs(MAIN, PREJOIN), 30.0), [("withdraw",)])

    def test_the_mute_comes_back_when_the_windows_read_again(self):
        """Twenty seconds of unreadable windows mid-meeting are not the rest
        of it: once the call reads again its mute is followed, and the
        recording is its window's again (found in review)."""
        muted = w(in_call=True, muted=True)
        tracker = teams.TeamsTracker("auto")
        tracker.observe(obs(PREJOIN), 0.0)
        tracker.observe(obs(muted), 1.0)
        tracker.observe(obs(uia=False), 2.0)
        self.assertEqual(tracker.observe(obs(uia=False), 2.0 + FALLBACK_AFTER),
                         [("limited",), ("mute", None)])
        self.assertEqual(tracker.observe(obs(muted), 23.0), [("mute", True)])
        self.assertEqual(tracker.observe(obs(muted), 23.3), [])
        self.assertEqual(tracker.observe(obs(MAIN), 24.0), [("stop",)])

    def test_a_recording_started_unnamed_is_tied_to_the_call_it_turns_out_to_be(self):
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(uia=False), 0.0)
        tracker.observe(obs(uia=False), FALLBACK_AFTER)
        tracker.answer(True, 21.0)
        # A join screen alone is nothing to tie it to: the microphone still
        # decides.
        self.assertEqual(tracker.observe(obs(PREJOIN), 22.0), [])
        self.assertEqual(tracker.observe(obs(w(in_call=True, muted=True)), 23.0),
                         [("mute", True)])
        self.assertEqual(tracker.observe(obs(MAIN), 24.0), [("stop",)])

    def test_a_meeting_turned_down_unnamed_is_not_asked_again_by_name(self):
        """Nor one whose recording was stopped by hand. The call is the
        meeting that was answered for when the windows could not be read
        until then, or when its window was already known: a lobby that
        showed neither button long enough to fall back."""
        declined = teams.TeamsTracker("ask")
        declined.observe(obs(uia=False), 0.0)
        declined.observe(obs(uia=False), FALLBACK_AFTER)
        declined.answer(False, 21.0)
        stopped = teams.TeamsTracker("auto")
        stopped.observe(obs(uia=False), 0.0)
        stopped.observe(obs(uia=False), FALLBACK_AFTER)
        stopped.answer(True, 21.0)
        stopped.recording_ended()
        lobby = teams.TeamsTracker("ask")
        lobby.observe(obs(PREJOIN), 0.0)
        lobby.answer(True, 1.0)
        lobby.observe(obs(w()), 2.0)
        self.assertEqual(lobby.observe(obs(w()), 2.0 + FALLBACK_AFTER),
                         [("limited",), ("ask", "unknown", "")])
        lobby.answer(False, 23.0)
        for tracker in (declined, stopped, lobby):
            self.assertEqual(tracker.observe(obs(IN_MEETING), 30.0), [])
            self.assertEqual(tracker.observe(obs(IN_MEETING), 30.3), [])

    def test_a_call_after_a_turned_down_device_test_is_asked_about(self):
        """Teams' microphone meter in its settings holds the microphone with
        no meeting on show; "Not this time" said to that is not said to the
        call that opens next, which is a call like any other (found in
        review)."""
        call = w(hwnd=3, title=CALL_TITLE, in_call=True, muted=False)
        for mode in ("ask", "auto"):
            with self.subTest(mode=mode):
                tracker = teams.TeamsTracker(mode)
                tracker.observe(obs(MAIN), 0.0)
                tracker.observe(obs(MAIN), FALLBACK_AFTER)
                tracker.answer(False, 21.0)
                self.assertEqual(tracker.observe(obs(MAIN, call), 25.0),
                                 [("ask", "call", "Echo")])
        # Nor when the windows could not be read at first, but were read
        # again, with no call in them, before the call opened.
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(uia=False), 0.0)
        tracker.observe(obs(uia=False), FALLBACK_AFTER)
        tracker.answer(False, 21.0)
        self.assertEqual(tracker.observe(obs(MAIN), 22.0), [])
        self.assertEqual(tracker.observe(obs(MAIN, call), 25.0),
                         [("ask", "call", "Echo")])

    def test_a_question_the_fallback_took_down_is_asked_again_by_name(self):
        tracker = teams.TeamsTracker("ask")
        tracker.observe(obs(PREJOIN), 0.0)
        tracker.observe(obs(uia=False), 1.0)
        self.assertEqual(tracker.observe(obs(uia=False), 1.0 + FALLBACK_AFTER),
                         [("withdraw",), ("limited",), ("ask", "unknown", "")])
        self.assertEqual(tracker.observe(obs(IN_MEETING), 22.0),
                         [("withdraw",), ("ask", "meeting", NAME)])


class NamingTheMeeting(unittest.TestCase):
    """The card shows the meeting's name, not Teams' window title."""

    def test_an_in_call_title_loses_only_the_product(self):
        self.assertEqual(teams.meeting_name(TITLE, prejoin=False), NAME)

    def test_a_join_title_loses_its_label_too(self):
        self.assertEqual(teams.meeting_name(JOIN_TITLE, prejoin=True), NAME)
        # Whatever language the label is in.
        self.assertEqual(teams.meeting_name(
            "Toplantıya katıl | Bütçe | Microsoft Teams", prejoin=True), "Bütçe")

    def test_a_name_with_a_bar_in_it_is_kept_whole(self):
        self.assertEqual(teams.meeting_name("Q3 | plans | Microsoft Teams", False),
                         "Q3 | plans")
        self.assertEqual(teams.meeting_name(
            "Meeting join | Q3 | plans | Microsoft Teams", True), "Q3 | plans")

    def test_a_title_of_one_part_that_is_not_the_product_is_the_name(self):
        self.assertEqual(teams.meeting_name("Budget review", False), "Budget review")
        self.assertEqual(teams.meeting_name("Budget review", True), "Budget review")

    def test_a_window_teams_has_not_named_yet_has_no_name(self):
        self.assertEqual(teams.meeting_name("Microsoft Teams", False), "")
        self.assertEqual(teams.meeting_name("Meeting join | Microsoft Teams", True), "")


class ReadingTheButtons(unittest.TestCase):
    """The mute is read off the microphone button's name, which says what
    pressing it would do."""

    def test_unmute_mic_means_muted(self):
        self.assertIs(teams.mute_from_name("Unmute mic (Ctrl+Shift+M)"), True)
        self.assertIs(teams.mute_from_name("Unmute mic"), True)

    def test_mute_mic_means_live(self):
        self.assertIs(teams.mute_from_name("Mute mic"), False)
        self.assertIs(teams.mute_from_name("Mute mic (Ctrl+Shift+M)"), False)

    def test_an_unknown_button_name_is_an_unknown_mute(self):
        # A Teams in another language, or with the button renamed.
        for name in ("Mikrofonu aç", ""):
            with self.subTest(name=name):
                self.assertIsNone(teams.mute_from_name(name))


class ReadingTheWindows(unittest.TestCase):
    """Teams shows one meeting in more than one window: beside the meeting's
    own, a compact view titled after it, with hang-up and microphone
    buttons of its own. The reader lists such a view, so that nothing
    vanishes from a read, but as part of the meeting rather than one more."""

    def test_a_meetings_other_views_are_read_as_part_of_it(self):
        meeting = w(hwnd=1, in_call=True, muted=True)
        compact = w(hwnd=2, title="Meeting compact view | " + TITLE, in_call=True, muted=True)
        bar = w(hwnd=3, title="Sharing control bar | " + TITLE, in_call=True, muted=False)
        main = w(hwnd=5, title="Calendar | Microsoft Teams")
        call = w(hwnd=6, title=CALL_TITLE, in_call=True, muted=False)
        # A window before Teams names it: every Teams title ends in this
        # one, and none is taken for a view of it.
        unnamed = w(hwnd=7, title="Microsoft Teams")
        shown = {window.hwnd: window for window in (compact, meeting, bar, main, call, unnamed)}
        searched = []

        def search(hwnd, title):
            searched.append(hwnd)
            return shown[hwnd]

        windows = teams._read_folding_views(
            [(window.hwnd, window.title) for window in shown.values()], search)
        self.assertEqual(windows, (w(hwnd=2, title=compact.title), meeting,
                                   w(hwnd=3, title=bar.title), main, call, unnamed))
        # A view is not searched at all: a search costs Teams a walk over
        # the window's whole tree.
        self.assertEqual(searched, [1, 5, 6, 7])


def off_the_main_thread(read):
    """What `read` returns, read on a thread of its own, as the watcher
    reads. comtypes stays in the apartment of the thread that first imports
    it, and the runner's main thread is in none - offscreen Qt puts it in
    none - so read there, it would be left in the multithreaded one, and
    soundcard, imported on it by a later test, would fail to load."""
    answer = []

    def run():
        try:
            answer.append(read())
        except BaseException as exc:      # noqa: BLE001 - handed to the caller
            answer.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    if isinstance(answer[0], BaseException):
        raise answer[0]
    return answer[0]


class OnThisMachine(unittest.TestCase):
    """The readers against the machine the suite runs on, with Teams open on
    it or not: they answer in the shapes the rules take, and never fail."""

    @windows_only
    def test_the_microphone_record_can_be_read(self):
        self.assertIsInstance(off_the_main_thread(teams.mic_in_use), bool)

    @windows_only
    def test_teams_windows_come_back_as_observations(self):
        uia_ok, windows = off_the_main_thread(teams.read_windows)
        self.assertIsInstance(uia_ok, bool)
        self.assertIsInstance(windows, tuple)
        for window in windows:
            with self.subTest(window=window):
                self.assertIsInstance(window, teams.TeamsWindow)
                self.assertGreater(window.hwnd, 0)

    @windows_only
    def test_endpoints_are_ids_or_empty(self):
        for endpoints in (off_the_main_thread(teams.teams_endpoints),
                          off_the_main_thread(teams.default_endpoints)):
            with self.subTest(endpoints=endpoints):
                self.assertEqual(len(endpoints), 2)
                for endpoint in endpoints:
                    self.assertIsInstance(endpoint, str)
                    if endpoint:
                        self.assertTrue(endpoint.startswith("{"), endpoint)

    @linux_only
    def test_nothing_is_watched_on_linux(self):
        self.assertFalse(teams.mic_in_use())
        self.assertEqual(teams.read_windows(), (False, ()))
        self.assertEqual(teams.teams_endpoints(), ("", ""))
        self.assertEqual(teams.default_endpoints(), ("", ""))


class Gone(Exception):
    """What UI Automation raises for an element, or a window, no longer
    there (a COMError on Windows; the reader is told which class)."""


class FakeElement:
    def __init__(self, automation_id, name=""):
        self.automation_id, self.name, self.gone = automation_id, name, False

    @property
    def CurrentAutomationId(self):
        if self.gone:
            raise Gone()
        return self.automation_id

    @property
    def CurrentName(self):
        if self.gone:
            raise Gone()
        return self.name


class FakeFound:
    def __init__(self, elements):
        self.elements = elements

    @property
    def Length(self):
        return len(self.elements)

    def GetElement(self, index):
        return self.elements[index]


class FakeUia:
    """UI Automation over windows the test draws: hwnd -> the elements a
    search of it finds, or Gone for a window that cannot be read."""

    def __init__(self):
        self.windows, self.searched = {}, []

    def ElementFromHandle(self, hwnd):
        uia = self

        class Root:
            def FindAll(self, scope, condition):
                uia.searched.append(hwnd)
                if uia.windows[hwnd] is Gone:
                    raise Gone()
                return FakeFound(uia.windows[hwnd])

        return Root()


class KeepingTheMicrophoneButton(unittest.TestCase):
    """A window found in a call keeps its microphone button, and is read
    off that one button while Teams holds the microphone; without the
    microphone every window is searched, so that the end of a call is seen
    in the window itself whatever becomes of a button kept from it."""

    def reader(self):
        uia = FakeUia()
        return teams._WindowReader(uia, "the three buttons", "descendants", Gone), uia

    def in_call(self, uia, hwnd=1, name="Mute mic"):
        mic = FakeElement("microphone-button", name)
        uia.windows[hwnd] = [FakeElement("hangup-button", "Leave"), mic]
        return mic

    def test_a_call_is_read_off_its_kept_button_while_teams_holds_the_microphone(self):
        reader, uia = self.reader()
        mic = self.in_call(uia)
        shown = [(1, TITLE)]
        self.assertEqual(reader.read(shown, True), (True, (w(in_call=True, muted=False),)))
        mic.name = "Unmute mic"
        self.assertEqual(reader.read(shown, True), (True, (w(in_call=True, muted=True),)))
        self.assertEqual(uia.searched, [1])

    def test_without_the_microphone_a_window_is_searched_and_its_call_seen_to_end(self):
        reader, uia = self.reader()
        mic = self.in_call(uia)
        shown = [(1, TITLE)]
        reader.read(shown, True)
        # The call is over and its buttons gone from the window, though the
        # button kept from it still answers.
        uia.windows[1] = []
        self.assertEqual(mic.CurrentName, "Mute mic")
        self.assertEqual(reader.read(shown, False), (True, (w(),)))
        self.assertEqual(uia.searched, [1, 1])
        # Nor is it trusted once Teams takes the microphone again.
        self.assertEqual(reader.read(shown, True), (True, (w(),)))
        self.assertEqual(uia.searched, [1, 1, 1])

    def test_a_kept_button_that_stops_answering_is_searched_for_again(self):
        reader, uia = self.reader()
        old = self.in_call(uia)
        shown = [(1, TITLE)]
        reader.read(shown, True)
        old.gone = True
        self.in_call(uia, name="Unmute mic")   # Teams drew it anew
        self.assertEqual(reader.read(shown, True), (True, (w(in_call=True, muted=True),)))
        self.assertEqual(uia.searched, [1, 1])
        # And the new one is kept.
        self.assertEqual(reader.read(shown, True), (True, (w(in_call=True, muted=True),)))
        self.assertEqual(uia.searched, [1, 1])

    def test_a_window_that_cannot_be_read_fails_the_read_and_loses_its_button(self):
        reader, uia = self.reader()
        old = self.in_call(uia)
        self.in_call(uia, hwnd=2)
        shown = [(1, TITLE), (2, TITLE)]
        reader.read(shown, True)
        old.gone = True
        uia.windows[1] = Gone
        self.assertEqual(reader.read(shown, True), (False, ()))
        # Read again, window 1 is searched rather than answered for, and
        # window 2 still answers off its own button.
        self.in_call(uia)
        self.assertEqual(reader.read(shown, True)[0], True)
        self.assertEqual(uia.searched, [1, 2, 1, 1])

    def test_a_closed_window_takes_its_kept_button_with_it(self):
        reader, uia = self.reader()
        self.in_call(uia)
        uia.windows[5] = []
        reader.read([(1, TITLE)], True)
        reader.read([(5, MAIN.title)], True)     # window 1 has closed
        # Windows hands its handle to a new window: that one is searched,
        # not answered for by the closed window's button.
        uia.windows[1] = []
        self.assertEqual(reader.read([(1, "Chat | Microsoft Teams")], True),
                         (True, (w(title="Chat | Microsoft Teams"),)))
        self.assertEqual(uia.searched, [1, 5, 1])


class Watching(unittest.TestCase):
    """The watcher reads on a thread of its own; here each read is made by
    hand (_poll), from readers that answer what the test says, and no
    thread is started."""

    def watcher(self, mode, mic=True, reads=()):
        """A watcher in `mode` whose readers say `mic` and then each of
        `reads` in turn, and the signals it sends, as they come."""
        for patcher in (mock.patch.object(teams, "mic_in_use", return_value=mic),
                        mock.patch.object(teams, "read_windows", side_effect=list(reads)),
                        mock.patch.object(teams.TeamsWatcher, "_start_reading")):
            patcher.start()
            self.addCleanup(patcher.stop)
        watcher = teams.TeamsWatcher(mode)
        # The run a reading thread would have; there is no thread.
        watcher._run = teams._Run()
        heard = []
        watcher.asked.connect(lambda kind, title: heard.append(("asked", kind, title)))
        watcher.withdrawn.connect(lambda: heard.append(("withdrawn",)))
        watcher.start_requested.connect(
            lambda kind, title, asked: heard.append(("start_requested", kind, title, asked)))
        watcher.stop_requested.connect(lambda: heard.append(("stop_requested",)))
        watcher.mute_changed.connect(lambda muted: heard.append(("mute_changed", muted)))
        watcher.limited.connect(lambda: heard.append(("limited",)))
        watcher.busy.connect(lambda title: heard.append(("busy", title)))
        return watcher, heard

    def poll(self, watcher):
        """One reading by hand; whether the thread would read again soon."""
        return watcher._poll(watcher._run)

    def test_the_watcher_turns_observations_into_signals(self):
        muted = w(in_call=True, muted=True)
        watcher, heard = self.watcher("ask", reads=[
            (True, (PREJOIN,)), (True, (IN_MEETING,)), (True, (muted,)), (True, (MAIN,))])
        self.poll(watcher)
        watcher.answer(True)
        self.poll(watcher)
        self.poll(watcher)
        self.poll(watcher)
        self.assertEqual(heard, [("asked", "meeting", NAME),
                                 ("start_requested", "meeting", TITLE, True),
                                 ("mute_changed", False),
                                 ("mute_changed", True),
                                 ("stop_requested",)])
        # A click that comes with no question open - on a card already
        # taken back - is dropped.
        watcher.answer(True)
        self.assertEqual(len(heard), 5)

    def test_teams_windows_are_read_only_while_a_meeting_may_be_under_way(self):
        watcher, heard = self.watcher("ask", mic=False,
                                      reads=[(True, (MAIN,)), (True, (MAIN,))])
        # Nothing holds the microphone and nothing is followed: no window is
        # read, and the thread waits for the microphone record to change.
        self.assertFalse(self.poll(watcher))
        self.assertEqual(teams.read_windows.call_count, 0)
        teams.mic_in_use.return_value = True
        self.assertTrue(self.poll(watcher))
        self.assertEqual(teams.read_windows.call_count, 1)
        # Let go: read once more, since the rules wanted the windows as of
        # the last reading; then, with nothing asked or recorded, left
        # alone, while reads go on until the rules let the meeting go.
        teams.mic_in_use.return_value = False
        self.assertTrue(self.poll(watcher))
        self.assertTrue(self.poll(watcher))
        self.assertEqual(teams.read_windows.call_count, 2)
        self.assertEqual(heard, [])

    def test_a_reading_not_yet_handled_leaves_no_window_unread(self):
        """Readings cross to the GUI thread in a queue, and what the rules
        want is known only once the last one has been handled - all of it,
        signals and all. A reading made before then - Teams letting go of
        the microphone during a read of its windows wakes the thread at
        once, and the GUI thread may still be putting up the card the last
        reading asked for - reads the windows rather than say none are
        there, which would take the question back (found in review)."""
        for case in ("queued", "midway"):
            with self.subTest(case=case):
                watcher, heard = self.watcher("ask", reads=[(True, (PREJOIN,))] * 2)
                held = []
                watcher._reading.disconnect(watcher._observe)
                watcher._reading.connect(lambda *reading: held.append(reading))
                soon = []

                def next_poll():
                    teams.mic_in_use.return_value = False   # let go for a moment
                    soon.append(self.poll(watcher))

                def as_the_card_goes_up(kind, title):
                    if not soon:
                        next_poll()

                self.assertTrue(self.poll(watcher))         # the join screen
                if case == "queued":
                    next_poll()                             # before it is handled
                else:
                    watcher.asked.connect(as_the_card_goes_up)
                while held:
                    watcher._observe(*held.pop(0))
                self.assertEqual(soon, [True])
                self.assertEqual(teams.read_windows.call_count, 2)
                self.assertEqual(heard, [("asked", "meeting", NAME)])
                # Handled: the question on the card wants the windows read still.
                self.assertTrue(watcher._wants_uia)

    def test_switching_off_takes_back_the_question_and_leaves_the_recording_alone(self):
        watcher, heard = self.watcher("ask", reads=[(True, (PREJOIN,))])
        self.poll(watcher)
        watcher.set_mode("off")
        self.assertEqual(watcher.mode, "off")
        self.assertEqual(heard, [("asked", "meeting", NAME), ("withdrawn",)])
        watcher, heard = self.watcher("auto", reads=[(True, (PREJOIN,)), (True, (IN_MEETING,))])
        self.poll(watcher)
        self.poll(watcher)
        watcher.set_mode("off")
        self.assertEqual(heard, [("start_requested", "meeting", TITLE, False),
                                 ("mute_changed", False)])

    def test_switching_off_does_not_wait_for_the_reading_thread_and_shutting_down_does(self):
        """The GUI thread never waits on a read of Teams; the application's
        exit does, so that the thread lets go of COM first."""
        watcher, heard = self.watcher("ask")
        switched_off = watcher._run
        switched_off.thread = mock.Mock()
        watcher.set_mode("off")
        self.assertTrue(switched_off.stopping)
        switched_off.thread.join.assert_not_called()
        # A reading still on its way from the stopped thread is dropped.
        watcher._observe(switched_off, 1, True, True, (PREJOIN,), 0.0)
        self.assertEqual(heard, [])
        # Switched on again and the application exits: it waits for both
        # threads, the one switched off a moment ago as well.
        watcher.set_mode("ask")
        reading = watcher._run = teams._Run()
        reading.thread = mock.Mock()
        watcher.shutdown()
        self.assertTrue(reading.stopping)
        for run in (switched_off, reading):
            run.thread.join.assert_called_once()
            (timeout,), _ = run.thread.join.call_args
            self.assertLessEqual(timeout, teams._STOP_WAIT)


if __name__ == "__main__":
    unittest.main()
