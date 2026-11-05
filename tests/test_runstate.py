"""The three machines, the microphone's owner, and who waits on what.

Nothing here touches Qt, a recorder or a socket: RunState is the part of the
application that used to be spread through Dikte as invisible invariants -
"recorder_owner set means a recording is under way", "a start can be taken
for a recording", "a request can read the state straight after the start" -
each of which broke, quietly, the moment a synchronous step became an
asynchronous one. Written out as one small object they are tested as what
they are: rules, with no tray icon in the way.
"""

import unittest

from runstate import (ASK, BUSY, DICTATION, IDLE, M_IDLE, M_RECORDING,
                      M_WORKING, MEETING, RECORDING, RunState)


def taken():
    """A recorder that takes the start."""
    return True


def refused():
    """A recorder that will not: no program, or a stop still finishing."""
    return False


class Told:
    """Every move the machines made, in order, as the application hears it."""

    def __init__(self):
        self.moves = []

    def __call__(self, kind, state):
        self.moves.append((kind, state))


class StartingARun(unittest.TestCase):

    def test_a_start_takes_the_microphone_and_goes_to_recording(self):
        told = Told()
        runs = RunState(changed=told)
        self.assertTrue(runs.try_start(DICTATION, taken))
        self.assertEqual(runs.state, RECORDING)
        self.assertEqual(runs.recorder_owner, DICTATION)
        self.assertEqual(told.moves, [(DICTATION, RECORDING)])

    def test_the_agent_s_start_moves_its_own_machine_alone(self):
        runs = RunState()
        self.assertTrue(runs.try_start(ASK, taken))
        self.assertEqual(runs.ask_state, RECORDING)
        self.assertEqual(runs.state, IDLE)
        self.assertEqual(runs.recorder_owner, ASK)

    def test_a_start_the_recorder_refused_leaves_nothing_behind(self):
        """Every start used to be taken for a recording: the state went to
        recording with no recorder under it, and the next press "stopped"
        that into a busy nothing ever ended."""
        told = Told()
        runs = RunState(changed=told)
        runs.paste_override[DICTATION] = True
        self.assertFalse(runs.try_start(DICTATION, refused))
        self.assertEqual(runs.state, IDLE)
        self.assertIsNone(runs.recorder_owner)
        self.assertEqual(runs.paste_override, {})
        self.assertEqual(told.moves, [])

    def test_the_owner_is_set_while_the_recorder_is_asked(self):
        """A recorder with no program says so through `failed` before its
        start returns, and that failure belongs to whoever asked - which
        has to be known by then."""
        runs = RunState()
        seen = []

        def begin():
            seen.append(runs.recorder_owner)
            return False

        runs.try_start(ASK, begin)
        self.assertEqual(seen, [ASK])

    def test_a_start_while_the_other_is_recording_is_refused(self):
        runs = RunState()
        runs.try_start(DICTATION, taken)
        asked = []
        self.assertFalse(runs.try_start(ASK, lambda: asked.append(True) or True))
        self.assertEqual(asked, [], "the recorder was asked for a second start")
        self.assertEqual(runs.ask_state, IDLE)
        self.assertEqual(runs.recorder_owner, DICTATION)

    def test_a_start_while_the_last_stop_is_still_finishing_is_refused(self):
        """After a stop the owner stays set until the audio has landed: the
        finisher is writing it, or its `stopped` is queued. A start taken in
        that gap took the owner over, and the previous dictation's audio
        went to the agent as a command."""
        runs = RunState()
        runs.try_start(DICTATION, taken)
        runs.stop(DICTATION)
        asked = []
        self.assertFalse(runs.try_start(ASK, lambda: asked.append(True) or True))
        self.assertEqual(asked, [])
        self.assertEqual(runs.recorder_owner, DICTATION)
        self.assertEqual(runs.ask_state, IDLE)

    def test_the_agent_is_free_while_the_dictation_is_transcribed(self):
        """The two share the microphone and nothing else: an agent can
        spend a minute thinking, and dictation blocked for that minute is
        the whole problem."""
        runs = RunState()
        runs.try_start(DICTATION, taken)
        runs.stop(DICTATION)
        runs.recorded()
        self.assertEqual(runs.state, BUSY)
        self.assertTrue(runs.try_start(ASK, taken))
        self.assertEqual(runs.ask_state, RECORDING)

    def test_a_start_while_its_audio_is_still_on_its_way_is_refused(self):
        """Between the stop and the audio landing the recorder's finisher
        is still copying the buffer; a capture started now would have its
        copy walk off with the new one's opening."""
        runs = RunState()
        runs.try_start(DICTATION, taken)
        runs.stop(DICTATION)
        self.assertFalse(runs.try_start(DICTATION, taken))
        self.assertEqual(runs.state, BUSY)

    def test_every_taken_start_is_a_new_run(self):
        """A timer set for the run that started it must not stop the one
        that came after; the number is what tells them apart."""
        runs = RunState()
        runs.try_start(DICTATION, taken)
        first = runs.run_id
        runs.stop(DICTATION)
        runs.recorded()
        runs.ended(DICTATION, {"ok": True})
        runs.try_start(DICTATION, taken)
        self.assertNotEqual(runs.run_id, first)


    def test_a_refused_start_leaves_no_paste_choice_behind(self):
        """A choice not to paste belongs to a run, and a refused start has
        none: left standing, it rode on the next run that did start - the
        command spoken next from the shortcut stayed off the window it was
        meant for. The home's button and a terminal's --no-paste both set it
        before asking."""
        runs = RunState()
        runs.try_start(DICTATION, lambda: True)
        runs.stop(DICTATION)            # its audio still on the way
        runs.paste_override[ASK] = False
        self.assertFalse(runs.try_start(ASK, lambda: True))
        self.assertNotIn(ASK, runs.paste_override)

    def test_a_refused_start_keeps_the_choice_of_the_run_whose_audio_is_on_its_way(self):
        """Stop in the home window, then the shortcut before the audio lands:
        the start is refused, and the choice not to paste is the stopped
        run's - dropping it pasted the home's dictation into whatever had
        focus."""
        runs = RunState()
        runs.try_start(DICTATION, lambda: True)
        runs.paste_override[DICTATION] = False     # the home's Stop
        runs.stop(DICTATION)
        self.assertFalse(runs.try_start(DICTATION, lambda: True))
        owner, wants_paste = runs.recorded()
        self.assertEqual(owner, DICTATION)
        self.assertIs(wants_paste, False)

    def test_a_refused_start_keeps_the_choice_of_the_recording_in_progress(self):
        runs = RunState()
        runs.paste_override[DICTATION] = False
        self.assertTrue(runs.try_start(DICTATION, lambda: True))
        self.assertFalse(runs.try_start(DICTATION, lambda: True))
        self.assertIs(runs.paste_override.get(DICTATION), False)


class StoppingAndEnding(unittest.TestCase):

    def test_a_stop_moves_to_busy_and_keeps_the_owner(self):
        told = Told()
        runs = RunState(changed=told)
        runs.try_start(DICTATION, taken)
        self.assertTrue(runs.stop(DICTATION))
        self.assertEqual(runs.state, BUSY)
        self.assertEqual(runs.recorder_owner, DICTATION,
                         "the audio is still on its way to this owner")
        self.assertEqual(told.moves[-1], (DICTATION, BUSY))

    def test_a_stop_of_nothing_does_nothing(self):
        told = Told()
        runs = RunState(changed=told)
        self.assertFalse(runs.stop(DICTATION))
        self.assertFalse(runs.stop(ASK))
        self.assertEqual(told.moves, [])

    def test_recording_is_read_off_the_states_and_not_off_the_owner(self):
        """The owner outlives the recording - it is still set between the
        stop and the audio arriving - and the microphone is free then."""
        runs = RunState()
        runs.try_start(ASK, taken)
        self.assertTrue(runs.recording)
        runs.stop(ASK)
        self.assertFalse(runs.recording)
        self.assertEqual(runs.recorder_owner, ASK)

    def test_the_audio_goes_to_its_owner_with_the_paste_choice(self):
        runs = RunState()
        runs.paste_override[ASK] = False
        runs.try_start(ASK, taken)
        runs.stop(ASK)
        self.assertEqual(runs.recorded(), (ASK, False))
        self.assertIsNone(runs.recorder_owner)
        self.assertEqual(runs.paste_override, {})

    def test_a_run_that_said_nothing_about_pasting_leaves_it_to_the_setting(self):
        runs = RunState()
        runs.try_start(DICTATION, taken)
        runs.stop(DICTATION)
        self.assertEqual(runs.recorded(), (DICTATION, None))

    def test_a_run_that_ended_goes_idle_and_tells_who_waited(self):
        told = Told()
        runs = RunState(changed=told)
        replies = []
        runs.try_start(DICTATION, taken)
        runs.answer(DICTATION, IDLE, RECORDING, True, replies.append)
        runs.stop(DICTATION)
        runs.recorded()
        runs.ended(DICTATION, {"ok": True, "text": "hello"})
        self.assertEqual(runs.state, IDLE)
        self.assertEqual(replies, [{"ok": True, "text": "hello"}])
        self.assertEqual(told.moves[-1], (DICTATION, IDLE))

    def test_a_microphone_that_would_not_start_belongs_to_whoever_asked(self):
        """The recorder says `failed` from inside its start; the owner it
        is about is put back there and then, and the start comes back
        refused with nothing more to undo."""
        runs = RunState()
        runs.paste_override[ASK] = True

        def begin():
            self.assertEqual(runs.recorder_failed(), ASK)
            return False

        self.assertFalse(runs.try_start(ASK, begin))
        self.assertIsNone(runs.recorder_owner)
        self.assertEqual(runs.paste_override, {})
        self.assertEqual(runs.ask_state, IDLE)


class Cancelling(unittest.TestCase):

    def test_a_cancel_throws_the_recording_away_and_says_so(self):
        runs = RunState()
        replies = []
        runs.try_start(DICTATION, taken)
        runs.answer(DICTATION, IDLE, RECORDING, True, replies.append)
        self.assertEqual(runs.cancel(), DICTATION)
        self.assertEqual(runs.state, IDLE)
        self.assertIsNone(runs.recorder_owner)
        self.assertEqual(replies, [{"ok": False, "cancelled": True,
                                    "error": "cancelled"}])

    def test_a_cancelled_dictation_clears_its_own_paste_choice(self):
        """`dikte record` always says whether to paste, so the choice is
        set on every one; a recording thrown away must not leave it behind
        to answer for the next dictation started from the tray."""
        runs = RunState()
        runs.paste_override[DICTATION] = False
        runs.try_start(DICTATION, taken)
        self.assertEqual(runs.cancel(), DICTATION)
        self.assertEqual(runs.paste_override, {})

    def test_a_cancel_ends_only_the_run_that_was_recording(self):
        """The two go on side by side, so the answer a waiting dictation
        was given has to survive the agent's recording being thrown away."""
        runs = RunState()
        runs.paste_override[DICTATION] = True
        runs.try_start(DICTATION, taken)
        runs.stop(DICTATION)
        runs.recorded()
        runs.paste_override[DICTATION] = True
        runs.paste_override[ASK] = False
        runs.try_start(ASK, taken)
        self.assertEqual(runs.cancel(), ASK)
        self.assertEqual(runs.ask_state, IDLE)
        self.assertEqual(runs.state, BUSY)
        self.assertEqual(runs.paste_override, {DICTATION: True})

    def test_a_cancel_with_nothing_recording_does_nothing(self):
        told = Told()
        runs = RunState(changed=told)
        self.assertIsNone(runs.cancel())
        self.assertEqual(told.moves, [])


class Queueing(unittest.TestCase):
    """The next dictation can be spoken while the last is still being
    cleaned up: each is finished, pasted and reported in the order it was
    spoken, and whoever waited is answered once the queue is empty, since
    the run they stopped is the last of it."""

    def landed(self, runs):
        """One dictation recorded, its audio handed to the pipeline."""
        runs.try_start(DICTATION, taken)
        runs.stop(DICTATION)
        runs.recorded()

    def test_a_dictation_may_start_while_the_last_is_still_being_worked(self):
        runs = RunState()
        self.landed(runs)
        self.assertEqual(runs.state, BUSY)
        self.assertEqual(runs.transcripts_pending, 1)
        self.assertTrue(runs.try_start(DICTATION, taken))
        self.assertEqual(runs.state, RECORDING)

    def test_the_agent_still_waits_for_its_own_turn(self):
        """One conversation, one command at a time."""
        runs = RunState()
        runs.try_start(ASK, taken)
        runs.stop(ASK)
        runs.recorded()
        self.assertFalse(runs.try_start(ASK, taken))
        self.assertEqual(runs.ask_state, BUSY)

    def test_the_state_follows_the_queue_down(self):
        runs = RunState()
        self.landed(runs)
        self.landed(runs)
        self.assertEqual(runs.transcripts_pending, 2)
        runs.ended(DICTATION, {"ok": True})
        self.assertEqual(runs.state, BUSY)
        self.assertEqual(runs.transcripts_pending, 1)
        runs.ended(DICTATION, {"ok": True})
        self.assertEqual(runs.state, IDLE)
        self.assertEqual(runs.transcripts_pending, 0)

    def test_a_recording_in_progress_is_not_moved_by_the_last_run_ending(self):
        runs = RunState()
        self.landed(runs)
        runs.try_start(DICTATION, taken)
        runs.ended(DICTATION, {"ok": True})
        self.assertEqual(runs.state, RECORDING)
        runs.stop(DICTATION)
        runs.recorded()
        runs.ended(DICTATION, {"ok": True})
        self.assertEqual(runs.state, IDLE)

    def test_a_request_that_started_the_next_run_is_not_answered_by_the_last(self):
        """The last dictation's transcript normally lands while the next is
        still being spoken; the terminal that started the next one is
        waiting for that one, not for whatever ends first."""
        runs = RunState()
        self.landed(runs)
        replies = []
        runs.try_start(DICTATION, taken)
        runs.answer(DICTATION, BUSY, RECORDING, True, replies.append)
        runs.ended(DICTATION, {"ok": True, "text": "the first"})
        self.assertEqual(replies, [])
        runs.stop(DICTATION)
        runs.recorded()
        runs.ended(DICTATION, {"ok": True, "text": "the second"})
        self.assertEqual(replies, [{"ok": True, "text": "the second"}])

    def test_a_request_that_stopped_the_last_run_is_answered_by_that_run(self):
        """A recording thrown away after it never answers for the run before
        it, which is still being worked and will answer for itself."""
        runs = RunState()
        runs.try_start(DICTATION, taken)
        runs.stop(DICTATION)
        replies = []
        runs.answer(DICTATION, RECORDING, BUSY, True, replies.append)
        runs.recorded()
        runs.try_start(DICTATION, taken)
        self.assertEqual(runs.cancel(), DICTATION)
        self.assertEqual(replies, [])
        runs.ended(DICTATION, {"ok": True, "text": "the first"})
        self.assertEqual(replies, [{"ok": True, "text": "the first"}])

    def test_the_last_run_ending_leaves_the_state_busy_while_the_next_audio_lands(self):
        runs = RunState()
        self.landed(runs)
        runs.try_start(DICTATION, taken)
        runs.stop(DICTATION)                 # its audio still on its way
        runs.ended(DICTATION, {"ok": True})  # the first is done
        self.assertEqual(runs.state, BUSY)
        runs.recorded()
        runs.ended(DICTATION, {"ok": True})
        self.assertEqual(runs.state, IDLE)

    def test_the_agent_s_waiter_survives_a_dictation_starting_meanwhile(self):
        runs = RunState()
        runs.try_start(ASK, taken)
        replies = []
        runs.answer(ASK, IDLE, RECORDING, True, replies.append)
        runs.stop(ASK)
        runs.recorded()
        runs.try_start(DICTATION, taken)
        runs.ended(ASK, {"ok": True, "text": "answer"})
        self.assertEqual(replies, [{"ok": True, "text": "answer"}])

    def test_a_cancel_answers_at_once_and_leaves_the_queue_working(self):
        runs = RunState()
        self.landed(runs)
        runs.try_start(DICTATION, taken)
        replies = []
        runs.answer(DICTATION, BUSY, RECORDING, True, replies.append)
        self.assertEqual(runs.cancel(), DICTATION)
        self.assertEqual(replies[0]["cancelled"], True)
        self.assertEqual(runs.state, BUSY)
        runs.ended(DICTATION, {"ok": True})
        self.assertEqual(runs.state, IDLE)


class Holding(unittest.TestCase):
    """A pause is not a stop: the microphone stays this run's and what has
    been said so far stays. It is not a state of its own either - the run
    is still recording - so it is a flag every move clears."""

    def test_nothing_recording_means_nothing_to_hold(self):
        runs = RunState()
        self.assertIsNone(runs.toggle_pause())
        self.assertFalse(runs.paused)

    def test_a_recording_is_held_and_taken_up_again(self):
        runs = RunState()
        runs.try_start(DICTATION, taken)
        self.assertIs(runs.toggle_pause(), True)
        self.assertTrue(runs.paused)
        self.assertIs(runs.toggle_pause(), False)
        self.assertFalse(runs.paused)

    def test_the_agent_s_recording_can_be_held_too(self):
        runs = RunState()
        runs.try_start(ASK, taken)
        self.assertIs(runs.toggle_pause(), True)

    def test_a_stop_ends_the_hold(self):
        runs = RunState()
        runs.try_start(DICTATION, taken)
        runs.toggle_pause()
        runs.stop(DICTATION)
        self.assertFalse(runs.paused)
        self.assertIsNone(runs.toggle_pause())

    def test_a_cancel_ends_the_hold(self):
        runs = RunState()
        runs.try_start(DICTATION, taken)
        runs.toggle_pause()
        runs.cancel()
        self.assertFalse(runs.paused)

    def test_the_other_run_finishing_does_not_take_the_hold_off(self):
        """The agent's answer landing while a dictation is held used to clear
        the hold, and the resume then held it again: the recorder was never
        taken off it. A hold belongs to the recording that took it."""
        runs = RunState()
        runs.try_start(ASK, taken)
        runs.stop(ASK)
        runs.recorded()
        runs.try_start(DICTATION, taken)
        self.assertIs(runs.toggle_pause(), True)
        runs.ended(ASK, {"ok": True, "text": "done"})
        self.assertTrue(runs.paused)
        self.assertIs(runs.toggle_pause(), False)
        self.assertFalse(runs.paused)

    def test_the_next_start_takes_sound_in(self):
        runs = RunState()
        runs.try_start(DICTATION, taken)
        runs.toggle_pause()
        runs.cancel()
        runs.try_start(DICTATION, taken)
        self.assertFalse(runs.paused)


class WhoWaits(unittest.TestCase):
    """A request can ask to be answered late: not when the recording starts
    but when the transcript is there."""

    def test_a_request_that_does_not_wait_is_told_the_state(self):
        runs = RunState()
        replies = []
        runs.answer(DICTATION, IDLE, RECORDING, False, replies.append)
        self.assertEqual(replies, [{"ok": True, "state": "recording"}])

    def test_a_request_that_waits_on_nothing_moving_is_told_so(self):
        """Nothing moved: the microphone is held by the other one, or this
        one is still working, or there was nothing to stop. Said rather
        than waited on, or the terminal would wait for a run that was
        never started."""
        runs = RunState()
        replies = []
        runs.answer(ASK, IDLE, IDLE, True, replies.append)
        self.assertEqual(replies, [{"ok": False, "state": "idle",
                                    "error": "nothing was started; ask is idle"}])

    def test_a_request_that_waits_is_kept_until_the_run_ends(self):
        runs = RunState()
        replies = []
        runs.answer(MEETING, M_IDLE, M_RECORDING, True, replies.append)
        self.assertEqual(replies, [])
        runs.settle(MEETING, {"ok": True, "title": "Kickoff"})
        self.assertEqual(replies, [{"ok": True, "title": "Kickoff"}])

    def test_a_settled_run_forgets_who_waited_on_it(self):
        runs = RunState()
        replies = []
        runs.answer(DICTATION, IDLE, RECORDING, True, replies.append)
        runs.settle(DICTATION, {"ok": True})
        runs.settle(DICTATION, {"ok": False})
        self.assertEqual(replies, [{"ok": True}])

    def test_each_run_has_waiters_of_its_own(self):
        runs = RunState()
        dictation, ask = [], []
        runs.answer(DICTATION, IDLE, RECORDING, True, dictation.append)
        runs.answer(ASK, IDLE, RECORDING, True, ask.append)
        runs.settle(ASK, {"ok": True, "answer": "done"})
        self.assertEqual(dictation, [])
        self.assertEqual(ask, [{"ok": True, "answer": "done"}])


class StartingAMeeting(unittest.TestCase):
    def test_capture_health_survives_writeup_and_acknowledgement(self):
        runs = RunState()
        runs.meeting_started("first")
        runs.meeting_capture_changed("recovering", "Reconnecting microphone")
        self.assertEqual(runs.meeting_state, M_RECORDING)
        self.assertFalse(runs.meeting_warning_acknowledged)
        runs.meeting_capture_changed("recording", "Audio restored; gap marked")
        self.assertEqual(runs.meeting_warning, "Audio restored; gap marked")
        runs.meeting_capture_changed("failed", "Device unavailable")
        runs.stop_meeting()
        runs.meeting_over("first", {"ok": True})
        self.assertEqual(runs.meeting_warning, "Device unavailable")
        self.assertEqual(runs.meeting_recording_error, "Device unavailable")
        runs.acknowledge_meeting_warning()
        self.assertTrue(runs.meeting_warning_acknowledged)
        self.assertEqual(runs.meeting_recording_error, "Device unavailable")
        runs.meeting_started("second")
        self.assertEqual(runs.meeting_capture_state, "recording")
        self.assertEqual(runs.meeting_warning, "")
        self.assertEqual(runs.meeting_recording_error, "")

    def test_late_capture_status_does_not_change_a_finished_meeting(self):
        runs = RunState()
        runs.meeting_started("first")
        runs.stop_meeting()
        self.assertFalse(runs.meeting_capture_changed("recovering", "late"))
        self.assertEqual(runs.meeting_warning, "")

    def test_a_started_meeting_records_under_its_base(self):
        told = Told()
        runs = RunState(changed=told)
        runs.meeting_started("20260907-100000")
        self.assertEqual(runs.meeting_state, M_RECORDING)
        self.assertEqual(runs.meeting_base, "20260907-100000")
        self.assertEqual(told.moves, [(MEETING, M_RECORDING)])

    def test_each_meeting_has_a_run_number_of_its_own(self):
        runs = RunState()
        runs.meeting_started("20260907-100000")
        first = runs.current[MEETING]
        runs.meeting_ended({"ok": True})
        runs.meeting_started("20260907-110000")
        self.assertNotEqual(runs.current[MEETING], first)


class EndingAMeeting(unittest.TestCase):

    def test_ending_a_recovered_recording_replaces_the_live_warning(self):
        for finish in ("stop_meeting", "cancel_meeting"):
            with self.subTest(finish=finish):
                runs = RunState()
                runs.meeting_started("first")
                runs.meeting_capture_changed("recovering", "Reconnecting")
                runs.meeting_capture_changed("recording", "Recording continues")
                self.assertTrue(getattr(runs, finish)())
                expected = ("Recording ended with audio interruptions. "
                            "Some audio may be missing.")
                self.assertEqual(runs.meeting_warning, expected)
                self.assertEqual(runs.meeting_capture_state, "stopped")
                self.assertFalse(runs.meeting_warning_acknowledged)
                if finish == "stop_meeting":
                    self.assertTrue(runs.meeting_over("first", {"ok": True}))
                    self.assertEqual(runs.meeting_warning, expected)

    def test_ending_a_recovered_recording_preserves_acknowledgement(self):
        runs = RunState()
        runs.meeting_started("first")
        runs.meeting_capture_changed("recovering", "Reconnecting")
        runs.meeting_capture_changed("recording", "Recording continues")
        runs.acknowledge_meeting_warning()
        runs.stop_meeting()
        self.assertTrue(runs.meeting_warning_acknowledged)
        self.assertNotIn("continues", runs.meeting_warning)

    def working(self, base="20260907-100000"):
        runs = RunState()
        runs.meeting_started(base)
        self.assertTrue(runs.stop_meeting())
        return runs

    def test_stopping_a_meeting_waits_on_that_run(self):
        runs = self.working()
        self.assertEqual(runs.meeting_state, M_WORKING)
        self.assertEqual(runs.working_base, "20260907-100000")

    def test_stopping_a_meeting_that_is_not_recording_does_nothing(self):
        runs = RunState()
        self.assertFalse(runs.stop_meeting())
        self.assertEqual(runs.meeting_state, M_IDLE)

    def test_the_answer_of_the_run_waited_on_ends_it(self):
        runs = self.working()
        replies = []
        runs.answer(MEETING, M_RECORDING, M_WORKING, True, replies.append)
        runs.meeting_message = "Transcribing the meeting…"
        self.assertTrue(runs.meeting_over("20260907-100000",
                                          {"ok": True, "title": "Kickoff"}))
        self.assertEqual(runs.meeting_state, M_IDLE)
        self.assertEqual(replies, [{"ok": True, "title": "Kickoff"}])
        self.assertEqual(runs.working_base, "")
        self.assertEqual(runs.meeting_message, "")

    def test_the_answer_of_another_run_ends_nothing(self):
        """The CLI providers cannot be interrupted, so a called-off run's
        answer can come back minutes later, while a new meeting is being
        waited on: it must not end the new run's waiting, or swear a
        stopped meeting was written up."""
        runs = self.working("20260907-110000")
        replies = []
        runs.answer(MEETING, M_RECORDING, M_WORKING, True, replies.append)
        self.assertFalse(runs.meeting_over("20260907-100000", {"ok": True}))
        self.assertEqual(runs.meeting_state, M_WORKING)
        self.assertEqual(replies, [])

    def test_an_answer_after_the_waiting_was_called_off_ends_nothing(self):
        runs = self.working()
        replies = []
        runs.answer(MEETING, M_RECORDING, M_WORKING, True, replies.append)
        self.assertTrue(runs.cancel_meeting_work())
        self.assertEqual(runs.meeting_state, M_IDLE)
        self.assertEqual(replies, [{"ok": False, "cancelled": True,
                                    "error": "cancelled"}])
        self.assertFalse(runs.meeting_over("20260907-100000", {"ok": True}))
        self.assertEqual(replies[1:], [])

    def test_stopping_the_minutes_with_none_being_written_does_nothing(self):
        runs = RunState()
        self.assertFalse(runs.cancel_meeting_work())

    def test_cancelling_a_meeting_throws_it_away(self):
        runs = RunState()
        replies = []
        runs.meeting_started("20260907-100000")
        runs.answer(MEETING, M_IDLE, M_RECORDING, True, replies.append)
        self.assertTrue(runs.cancel_meeting())
        self.assertEqual(runs.meeting_state, M_IDLE)
        self.assertEqual(replies, [{"ok": False, "cancelled": True,
                                    "error": "cancelled"}])
        self.assertFalse(runs.cancel_meeting())

    def test_a_meeting_that_ended_elsewhere_tells_who_waited(self):
        """The recorder itself dying, or a recording saved while the
        previous meeting is still being written up: the run is over
        without an answer of its own."""
        runs = RunState()
        replies = []
        runs.meeting_started("20260907-100000")
        runs.answer(MEETING, M_IDLE, M_RECORDING, True, replies.append)
        runs.meeting_ended({"ok": False, "error": "the sound device went away"})
        self.assertEqual(runs.meeting_state, M_IDLE)
        self.assertEqual(replies, [{"ok": False,
                                    "error": "the sound device went away"}])


class MeetingsInARow(unittest.TestCase):
    """A meeting can start while the last one is still being written up, and
    the write-ups go one after the other, each answering its own stop."""

    def ended(self, *bases):
        runs = RunState()
        for base in bases:
            runs.meeting_started(base)
            runs.stop_meeting()
        return runs

    def test_a_meeting_can_start_while_the_last_one_is_written_up(self):
        runs = RunState()
        runs.meeting_started("A")
        runs.stop_meeting()
        runs.meeting_started("B")
        self.assertEqual(runs.meeting_state, M_RECORDING)
        self.assertEqual((runs.working_base, runs.meeting_base), ("A", "B"))

    def test_meetings_are_written_up_in_the_order_they_ended(self):
        runs = self.ended("A", "B")
        runs.minutes_landed("B", {"base": "B"})
        runs.minutes_landed("A", {"base": "A"})
        self.assertEqual(runs.next_minutes()["base"], "A")
        runs.meeting_over("A", {"ok": True})
        self.assertEqual(runs.next_minutes()["base"], "B")
        self.assertEqual(runs.meeting_state, M_WORKING)
        runs.meeting_over("B", {"ok": True})
        self.assertEqual(runs.meeting_state, M_IDLE)

    def test_each_waiting_stop_is_answered_by_its_own_write_up(self):
        runs = RunState()
        for base in ("A", "B"):
            runs.meeting_started(base)
            runs.answer(MEETING, M_RECORDING, M_WORKING, True,
                        lambda payload, base=base: told.append((base, payload)))
            runs.stop_meeting()
        told = []
        runs.meeting_over("B", {"ok": True, "base": "B"})
        self.assertEqual(told, [("B", {"ok": True, "base": "B"})])
        runs.meeting_over("A", {"ok": True, "base": "A"})
        self.assertEqual(told[1:], [("A", {"ok": True, "base": "A"})])

    def test_the_recording_error_travels_with_its_meeting(self):
        runs = RunState()
        runs.meeting_started("A")
        runs.meeting_capture_changed("failed", "Device unavailable")
        runs.stop_meeting()
        runs.meeting_started("B")
        self.assertEqual(runs.meeting_recording_error, "")
        item = runs.meeting_over("A", {"ok": True})
        self.assertEqual(item["recording_error"], "Device unavailable")

    def test_the_next_write_up_waits_for_its_audio_to_land(self):
        runs = self.ended("A")
        self.assertIsNone(runs.next_minutes())
        runs.minutes_landed("A", {"base": "A"})
        self.assertEqual(runs.next_minutes()["entry"], {"base": "A"})

    def test_a_resumed_meeting_is_queued_with_nobody_waiting(self):
        runs = RunState()
        runs.queue_minutes("A", {"base": "A"})
        self.assertEqual(runs.meeting_state, M_WORKING)
        self.assertEqual(runs.next_minutes()["base"], "A")
        item = runs.meeting_over("A", {"ok": True})
        self.assertEqual(item["run"], 0)
        self.assertEqual(runs.meeting_state, M_IDLE)

    def test_stopping_the_minutes_stops_only_the_one_being_written(self):
        runs = RunState()
        replies = []
        runs.meeting_started("A")
        runs.answer(MEETING, M_RECORDING, M_WORKING, True, replies.append)
        runs.stop_meeting()
        runs.meeting_started("B")
        runs.stop_meeting()
        runs.minutes_landed("B", {"base": "B"})
        self.assertTrue(runs.cancel_meeting_work())
        self.assertEqual(replies, [{"ok": False, "cancelled": True,
                                    "error": "cancelled"}])
        self.assertEqual(runs.next_minutes()["base"], "B")

    def test_cancelling_a_recording_leaves_the_queue_alone(self):
        runs = self.ended("A")
        runs.meeting_started("B")
        self.assertTrue(runs.cancel_meeting())
        self.assertEqual(runs.meeting_state, M_WORKING)
        self.assertEqual(runs.working_base, "A")


class TheLiveAnswerAndTheStopGap(unittest.TestCase):
    """The run waiting on the live transcriber's answer, the runs held
    behind it, and a command cancelled between its stop and its audio
    landing (council review D1): kept here with the other runs rather
    than on the application, where every fix round found a seam."""

    def test_nothing_waits_and_nothing_is_called_off_at_first(self):
        runs = RunState()
        self.assertIs(runs.live_on, False)
        self.assertIsNone(runs.live_run)
        self.assertEqual(runs.after_live, [])
        self.assertIsNone(runs.ask_cancel_pending)

    def test_the_run_waiting_on_the_answer_is_taken_once(self):
        runs = RunState()
        run = (DICTATION, "a.wav", 1.0, [], None, None)
        runs.live_run = run
        self.assertEqual(runs.take_live_run(), run)
        self.assertIsNone(runs.live_run)
        self.assertIsNone(runs.take_live_run())

    def test_the_runs_held_behind_it_are_let_go_in_order(self):
        runs = RunState()
        first = (DICTATION, "a.wav", 1.0, [], None, None)
        second = (ASK, "b.wav", 1.0, [], None, None)
        runs.after_live.extend([first, second])
        self.assertEqual(runs.take_after_live(), [first, second])
        self.assertEqual(runs.after_live, [])

    def test_the_commands_held_behind_it_leave_the_dictations_in_line(self):
        runs = RunState()
        first = (DICTATION, "a.wav", 1.0, [], None, None)
        command = (ASK, "b.wav", 1.0, [], None, None)
        third = (DICTATION, "c.wav", 1.0, [], None, None)
        runs.after_live.extend([first, command, third])
        self.assertEqual(runs.take_asks_after_live(), [command])
        self.assertEqual(runs.after_live, [first, third])
        self.assertEqual(runs.take_asks_after_live(), [])

    def test_a_cancel_in_the_stop_gap_holds_for_its_own_run_alone(self):
        runs = RunState()
        self.assertTrue(runs.try_start(ASK, taken))
        runs.stop(ASK)
        self.assertFalse(runs.called_off(ASK))
        runs.hold_ask_cancel()
        self.assertEqual(runs.ask_cancel_pending, runs.current[ASK])
        self.assertTrue(runs.called_off(ASK))
        # A dictation's audio is never the command's.
        self.assertFalse(runs.called_off(DICTATION))
        # Left standing, it is not the next command's to walk into.
        runs.recorded()
        runs.ended(ASK, {"ok": False})
        self.assertTrue(runs.try_start(ASK, taken))
        self.assertFalse(runs.called_off(ASK))


class TellingTheApplication(unittest.TestCase):

    def test_every_move_is_told_with_the_machine_that_made_it(self):
        told = Told()
        runs = RunState(changed=told)
        runs.try_start(DICTATION, taken)
        runs.stop(DICTATION)
        runs.recorded()
        runs.try_start(ASK, taken)
        runs.ended(DICTATION, {"ok": True})
        runs.meeting_started("b")
        runs.stop_meeting()
        self.assertEqual(told.moves, [
            (DICTATION, RECORDING), (DICTATION, BUSY), (ASK, RECORDING),
            (DICTATION, IDLE), (MEETING, M_RECORDING), (MEETING, M_WORKING),
        ])

    def test_a_run_state_with_nobody_to_tell_still_moves(self):
        runs = RunState()
        runs.try_start(DICTATION, taken)
        self.assertEqual(runs.state, RECORDING)


if __name__ == "__main__":
    unittest.main()
