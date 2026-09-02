"""The silence check, which decides whether a recording is worth an API call."""

import unittest

import vad
from tests.support import DikteTest

CHUNK = 1024 / 16000  # what worker.py feeds it: one chunk of the level meter


def levels(*, quiet=0.0005, loud=0.2, quiet_chunks=40, loud_chunks=20):
    """A recording as its per-chunk RMS values: a noise floor, then speech."""
    return [quiet] * quiet_chunks + [loud] * loud_chunks


class ToDb(unittest.TestCase):
    def test_silence_does_not_take_the_logarithm_of_zero(self):
        self.assertEqual(vad.to_db(0.0), -120.0)
        self.assertEqual(vad.to_db(-1.0), -120.0)

    def test_full_scale_is_zero_db(self):
        self.assertEqual(vad.to_db(1.0), 0.0)

    def test_half_scale_is_about_minus_six(self):
        self.assertAlmostEqual(vad.to_db(0.5), -6.02, places=2)


class VoicedSpans(unittest.TestCase):
    """Where in a recording somebody is speaking.

    is_silent answers for a whole file, which is only enough to skip one
    outright. A meeting is two channels of the same length, and each is
    quiet for as long as the other side is talking - so what is paid for is
    twice the meeting however little was said. This is what says which parts
    are worth sending.
    """

    def spans(self, values, **kwargs):
        return [(round(start, 3), round(end, 3))
                for start, end in vad.voiced_spans(values, CHUNK, **kwargs)]

    def test_a_recording_with_nothing_in_it_has_no_spans(self):
        self.assertEqual(self.spans([0.0005] * 60), [])

    def test_speech_all_the_way_through_is_one_span(self):
        found = self.spans([0.2] * 60)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][0], 0.0)
        self.assertAlmostEqual(found[0][1], 60 * CHUNK, places=2)

    def test_two_turns_with_a_long_pause_are_two_spans(self):
        # Speech, four seconds of nothing, speech.
        values = [0.2] * 20 + [0.0005] * 63 + [0.2] * 20
        self.assertEqual(len(self.spans(values)), 2)

    def test_a_breath_between_sentences_does_not_split_them(self):
        """Cutting there would hand the model a word with its start missing
        and gain a fifth of a second. The quiet run at the front is what
        gives the gate a floor to measure against, so this goes through the
        relative test rather than the flat-level one."""
        values = [0.0005] * 30 + [0.2] * 20 + [0.0005] * 4 + [0.2] * 20
        self.assertEqual(len(self.spans(values)), 1)

    def test_speech_with_no_pause_in_it_is_not_mistaken_for_a_silent_room(self):
        """Both read as a level that never moves; only how loud it is tells
        them apart, which is what the absolute floor is for."""
        self.assertEqual(len(self.spans([0.2] * 60)), 1)
        self.assertEqual(self.spans([0.0005] * 60), [])

    def test_a_span_keeps_a_little_of_what_came_before_it(self):
        """A word begins quietly. Cutting on the first loud frame clips the
        consonant off the front of it."""
        values = [0.0005] * 40 + [0.2] * 20
        start, _end = self.spans(values)[0]
        self.assertLess(start, 40 * CHUNK)

    def test_the_padding_does_not_run_off_either_end(self):
        values = [0.2] * 20
        start, end = self.spans(values)[0]
        self.assertGreaterEqual(start, 0.0)
        self.assertLessEqual(end, 20 * CHUNK + 0.001)

    def test_nothing_at_all_is_no_spans_rather_than_a_crash(self):
        self.assertEqual(vad.voiced_spans([], CHUNK), [])


def db_level(value):
    """A block level, straight from its decibels."""
    return 10 ** (value / 20.0)


class EchoGated(unittest.TestCase):
    """The mic's block levels with its echo of the far side held down.

    A microphone hearing the other side through the speakers puts the same
    speech on both channels, and both of them are billed for before the
    transcript drops ours. Energy can say which blocks of ours hold nothing
    but that echo: the far side is talking there, and the mic sits far below
    it. The decision mirrors what the text-level echo test asks - the same
    words at the same time - but it happens before the audio is sent.
    """

    # The far side as its loopback reads it: quiet, then talking.
    FAR = [db_level(-80)] * 30 + [db_level(-20)] * 30

    def gated_db(self, mine, theirs=FAR, **kwargs):
        return [round(vad.to_db(v), 1)
                for v in vad.echo_gated(mine, theirs, **kwargs)]

    def test_the_echo_of_a_talking_far_side_is_held_to_the_mics_own_floor(self):
        # The mic's floor here is -60; the echo lands 15 dB under the far
        # side, which speaker playback leaves in a mic every time.
        mic = [db_level(-60)] * 30 + [db_level(-35)] * 30
        self.assertEqual(self.gated_db(mic), [-60.0] * 60)

    def test_ten_db_under_the_far_side_is_where_the_echo_starts(self):
        # Nine and a half under stays - the boundary is the far side of
        # quiet speech - and ten and a half under goes. The half decibel
        # keeps the comparison off the float edge, the same way the
        # live-silence tests do it.
        mic = ([db_level(-60)] * 30 + [db_level(-29.5)] * 15
               + [db_level(-30.5)] * 15)
        self.assertEqual(self.gated_db(mic),
                         [-60.0] * 30 + [-29.5] * 15 + [-60.0] * 15)

    def test_talking_over_the_far_side_is_not_suppressed(self):
        """A person speaking dominates their own microphone - whoever is
        closest to it wins - so genuine local speech lands within a few dB
        of the far side at worst. That is what the two conditions together
        guarantee: a block is held down only when the far side is voiced
        AND the mic sits ten whole dB under it, and a speaking user is on
        the wrong side of both."""
        louder = [db_level(-60)] * 30 + [db_level(-15.0)] * 30
        self.assertEqual(self.gated_db(louder)[30:], [-15.0] * 30)
        few_db_under = [db_level(-60)] * 30 + [db_level(-23.0)] * 30
        self.assertEqual(self.gated_db(few_db_under)[30:], [-23.0] * 30)

    def test_a_far_side_that_is_not_talking_leaves_the_mic_alone(self):
        # Headphones with the far side quiet: nothing on the loopback is
        # voiced, so however quiet the mic is there is nothing it could be
        # an echo of.
        silent_far = [db_level(-80)] * 60
        mic = [db_level(-60)] * 30 + [db_level(-45.0)] * 30
        self.assertEqual(self.gated_db(mic, silent_far),
                         [-60.0] * 30 + [-45.0] * 30)

    def test_a_quiet_mic_under_a_talking_far_side_masks_nothing_worth_sending(self):
        """The headphone wearer's mic while the far side talks: held down,
        but those blocks sat under the absolute floor anyway and would have
        been trimmed as near-silence. The gate only removes."""
        mic = [db_level(-60)] * 30 + [db_level(-57.0)] * 30
        gated = vad.echo_gated(mic, self.FAR)
        self.assertEqual([round(vad.to_db(v), 1) for v in gated[30:]],
                         [-60.0] * 30)
        self.assertEqual(vad.voiced_spans(gated, CHUNK),
                         vad.voiced_spans(mic, CHUNK))

    def test_a_far_side_that_never_stops_talking_still_counts_as_voiced(self):
        # Continuous speech leaves the loopback no floor worth the name, so
        # the absolute floor decides - the same way voiced_spans does for a
        # channel whose level never moves.
        nonstop_far = [db_level(-25.0)] * 60
        mic = [db_level(-60)] * 30 + [db_level(-40.0)] * 30
        self.assertEqual(self.gated_db(mic, nonstop_far)[30:], [-60.0] * 30)

    def test_the_masking_never_lowers_the_mics_own_floor(self):
        """Held-down blocks land on the floor, not under it: a floor dragged
        down would drag the speech gate down with it, and quiet noise would
        walk in through the front door."""
        mic = ([db_level(-70)] * 6 + [db_level(-60)] * 14
               + [db_level(-35)] * 40)
        gated = vad.echo_gated(mic, [db_level(-20)] * 60)
        self.assertEqual(vad._percentile(sorted(gated), 0.10),
                         db_level(-60))

    def test_a_mic_that_is_nearly_all_echo_still_finds_its_own_floor(self):
        """Mostly echo: the far side talks 95% of the meeting, so the mic's
        global p10 lands on the echo itself and the gate holds open. The
        floor has to come from the blocks where the far side was quiet -
        those hold the mic's own noise, whatever else the channel does."""
        mine = [db_level(-60)] * 3 + [db_level(-35)] * 57
        theirs = [db_level(-80)] * 3 + [db_level(-20)] * 57
        self.assertEqual(self.gated_db(mine, theirs), [-60.0] * 60)

    def test_a_mic_with_plenty_of_far_side_silence_is_unchanged(self):
        # Thirty quiet percent already puts the global p10 under the echo;
        # the floor placement must not move it.
        mine = [db_level(-60)] * 18 + [db_level(-35)] * 42
        theirs = [db_level(-80)] * 18 + [db_level(-20)] * 42
        self.assertEqual(self.gated_db(mine, theirs), [-60.0] * 60)

    def test_nothing_in_either_channel(self):
        self.assertEqual(vad.echo_gated([], []), [])
        self.assertEqual(vad.echo_gated([db_level(-30)], []),
                         [db_level(-30)])


class Percentile(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(vad._percentile([], 0.5), 0.0)

    def test_does_not_run_off_the_end(self):
        self.assertEqual(vad._percentile([1, 2, 3], 1.0), 3)

    def test_picks_by_position(self):
        self.assertEqual(vad._percentile([0, 1, 2, 3, 4, 5, 6, 7, 8, 9], 0.1), 1)


class Analyse(unittest.TestCase):
    def test_no_chunks_at_all(self):
        stats = vad.analyse([], CHUNK)
        self.assertEqual(stats["voiced_seconds"], 0.0)
        self.assertEqual(stats["dynamic_db"], 0.0)
        self.assertEqual(stats["speech_db"], -120.0)

    def test_speech_rises_above_the_floor(self):
        stats = vad.analyse(levels(), CHUNK)
        self.assertGreater(stats["speech_db"], stats["noise_db"])
        self.assertGreater(stats["dynamic_db"], 10.0)
        self.assertGreater(stats["voiced_seconds"], 0.3)

    def test_a_flat_recording_has_no_dynamics_and_no_voice(self):
        stats = vad.analyse([0.02] * 60, CHUNK)
        self.assertEqual(stats["dynamic_db"], 0.0)
        self.assertEqual(stats["voiced_seconds"], 0.0)

    def test_voiced_seconds_follow_the_chunk_length(self):
        short = vad.analyse(levels(), CHUNK)
        long = vad.analyse(levels(), CHUNK * 2)
        self.assertAlmostEqual(long["voiced_seconds"], short["voiced_seconds"] * 2)

    def test_a_wider_margin_counts_fewer_chunks_as_voice(self):
        wide = vad.analyse(levels(loud=0.005), CHUNK, margin_db=40.0)
        narrow = vad.analyse(levels(loud=0.005), CHUNK, margin_db=3.0)
        self.assertLess(wide["voiced_seconds"], narrow["voiced_seconds"])


class IsSilent(unittest.TestCase):
    def test_speech_passes(self):
        self.assertFalse(vad.is_silent(vad.analyse(levels(), CHUNK)))

    def test_everything_below_the_absolute_floor(self):
        stats = vad.analyse([0.00001] * 60, CHUNK)
        self.assertTrue(vad.is_silent(stats))

    def test_a_single_loud_chunk_is_not_long_enough_to_be_a_word(self):
        stats = vad.analyse(levels(loud_chunks=1), CHUNK)
        self.assertTrue(vad.is_silent(stats))
        self.assertLess(stats["voiced_seconds"], 0.3)

    def test_steady_hiss_near_the_floor(self):
        # Loud enough to clear the absolute floor, but the level never moves,
        # which is a fan rather than a voice.
        stats = vad.analyse([0.0025] * 60, CHUNK)
        self.assertGreater(stats["speech_db"], -55.0)
        self.assertTrue(vad.is_silent(stats))

    def test_a_level_that_never_moves_is_never_speech_however_loud(self):
        """The floor is the whole recording, so nothing can rise above it.

        This is what settles a flat recording, at any volume: the margin rule
        gets there before the dynamics rule ever does.
        """
        stats = vad.analyse([0.25] * 60, CHUNK)
        self.assertEqual(stats["voiced_seconds"], 0.0)
        self.assertTrue(vad.is_silent(stats))

    def test_flat_dynamics_alone_do_not_reject_a_loud_recording(self):
        stats = {"speech_db": -20.0, "noise_db": -24.0,
                 "dynamic_db": 4.0, "voiced_seconds": 1.0}
        self.assertFalse(vad.is_silent(stats))

    def test_flat_dynamics_do_reject_one_sitting_near_the_floor(self):
        stats = {"speech_db": -50.0, "noise_db": -54.0,
                 "dynamic_db": 4.0, "voiced_seconds": 1.0}
        self.assertTrue(vad.is_silent(stats))

    def test_the_thresholds_are_honoured(self):
        stats = vad.analyse(levels(), CHUNK)
        self.assertTrue(vad.is_silent(stats, silence_db=-1.0))
        self.assertTrue(vad.is_silent(stats, min_voiced_seconds=999.0))


class SilenceWatch(unittest.TestCase):
    """When a recording still running is allowed to end itself.

    is_silent and voiced_spans answer for a recording that has already
    been stopped. Hands-free dictation needs the same relative test live:
    the user said everything they wanted, and the quiet after the last
    word is the second keypress they did not have to press.
    """

    STEP = CHUNK  # one sample per chunk, the cadence the meter pushes

    def run_in(self, watch, level, seconds):
        watch.feed(level, seconds)
        return seconds + self.STEP

    def quiet_then_speech(self, watch, quiet=0.0005, loud=0.2):
        """A room's noise settling, then the user talking; returns when the
        last word ended."""
        t = 0.0
        for _ in range(50):
            t = self.run_in(watch, quiet, t)
        for _ in range(30):
            t = self.run_in(watch, loud, t)
        return t - self.STEP

    def test_quiet_noise_then_speech_then_silence_fires_after_the_gap(self):
        """The floor settles on the quiet noise first, so the speech rises a
        clear margin above it and the silence that follows counts as the
        end of what was said."""
        watch = vad.SilenceWatch(stop_seconds=1.0)
        speech_ended = self.quiet_then_speech(watch)
        self.assertFalse(watch.should_stop(speech_ended + 0.5))
        self.assertTrue(watch.should_stop(speech_ended + 1.5))

    def test_a_level_that_never_moves_never_counts_as_voice(self):
        """A fan, a hiss: constant noise, however long it runs."""
        watch = vad.SilenceWatch(stop_seconds=1.0)
        t = 0.0
        for _ in range(200):
            t = self.run_in(watch, 0.0025, t)
        self.assertFalse(watch.should_stop(t + 60.0))

    def test_silence_from_the_start_never_fires(self):
        """A recording with no word in it is the silence check's to discard,
        not this one's to stop."""
        watch = vad.SilenceWatch(stop_seconds=1.0)
        t = 0.0
        for _ in range(100):
            t = self.run_in(watch, 0.0005, t)
        self.assertFalse(watch.should_stop(t + 60.0))

    def test_a_level_just_under_the_margin_does_not_count_as_voice(self):
        watch = vad.SilenceWatch(stop_seconds=1.0)
        just_under = 0.0005 * 10 ** (9.5 / 20)   # 9.5 dB over the floor
        t = 0.0
        for _ in range(50):
            t = self.run_in(watch, 0.0005, t)
        for _ in range(50):
            t = self.run_in(watch, just_under, t)
        for _ in range(50):
            t = self.run_in(watch, 0.0005, t)
        self.assertFalse(watch.should_stop(t + 60.0))

    def test_a_watch_set_to_zero_never_stops_anything(self):
        watch = vad.SilenceWatch(stop_seconds=0)
        speech_ended = self.quiet_then_speech(watch)
        self.assertFalse(watch.should_stop(speech_ended + 3600.0))

    def test_speech_still_ongoing_is_not_cut_off_once_the_leading_silence_washes_out(self):
        """A steady talker: half a second of room, then ten straight seconds
        of voice at one level. Three seconds in, the floor window holds
        nothing but the speech, so the margin test alone would call the rest
        of the sentence silence and stop the recording mid-word."""
        watch = vad.SilenceWatch(stop_seconds=2.0)
        t = 0.0
        for _ in range(int(round(0.5 / self.STEP))):
            t = self.run_in(watch, db_level(-60), t)
        for _ in range(int(round(10.0 / self.STEP))):
            t = self.run_in(watch, db_level(-20), t)
            self.assertFalse(watch.should_stop(t))
        speech_ended = t - self.STEP
        for _ in range(int(round(3.0 / self.STEP))):
            t = self.run_in(watch, db_level(-60), t)
        self.assertFalse(watch.should_stop(speech_ended + 1.5))
        self.assertTrue(watch.should_stop(speech_ended + 2.5))

    def test_a_steady_talker_who_varies_a_few_db_is_not_cut_off_either(self):
        """Real speech holds together within a few dB of its own peak; the
        worst pair of a +/-3 dB talker still counts as talking."""
        watch = vad.SilenceWatch(stop_seconds=2.0)
        t = 0.0
        for _ in range(int(round(0.5 / self.STEP))):
            t = self.run_in(watch, db_level(-60), t)
        for index in range(int(round(10.0 / self.STEP))):
            t = self.run_in(watch, db_level(-17 if index % 2 else -23), t)
            self.assertFalse(watch.should_stop(t))
        for _ in range(int(round(3.0 / self.STEP))):
            t = self.run_in(watch, db_level(-60), t)
        self.assertTrue(watch.should_stop(t))

    def test_speech_from_the_very_start_still_ends_the_recording(self):
        """A user already talking when the recording starts leaves no quiet
        for a floor; the absolute one stands in until some can exist, so
        the first word counts and the silence after it still stops things."""
        watch = vad.SilenceWatch(stop_seconds=1.0, silence_db=-55.0)
        t = 0.0
        for _ in range(30):
            t = self.run_in(watch, 0.2, t)
        speech_ended = t - self.STEP
        for _ in range(50):
            t = self.run_in(watch, 0.0005, t)
        self.assertFalse(watch.should_stop(speech_ended + 0.5))
        self.assertTrue(watch.should_stop(speech_ended + 1.5))


class Hallucinations(DikteTest):
    def test_a_stock_phrase_from_a_short_clip(self):
        self.assertTrue(vad.looks_like_hallucination("Altyazı M.K.", 2.0))
        self.assertTrue(vad.looks_like_hallucination("Thanks for watching!", 2.0))

    def test_the_same_phrase_repeated(self):
        self.assertTrue(vad.looks_like_hallucination(
            "Altyazı M.K. Altyazı M.K. Altyazı M.K.", 3.0))

    def test_a_long_clip_is_believed(self):
        # Somebody who talks for half a minute and lands on the phrase meant it.
        self.assertFalse(vad.looks_like_hallucination("Thanks for watching", 30.0))

    def test_real_speech_is_kept(self):
        self.assertFalse(vad.looks_like_hallucination("Bugün toplantı var.", 2.0))
        self.assertFalse(vad.looks_like_hallucination("Send it on Thursday.", 2.0))

    def test_an_empty_transcript_counts_as_invented(self):
        self.assertTrue(vad.looks_like_hallucination("   ", 2.0))
        self.assertTrue(vad.looks_like_hallucination("...", 2.0))

    def test_matching_ignores_case_punctuation_and_turkish_letters(self):
        for text in ("altyazi mk", "ALTYAZI M.K.", "Altyazı  M.K.!"):
            with self.subTest(text=text):
                self.assertTrue(vad.looks_like_hallucination(text, 2.0))

    def test_the_boundary_is_the_max_duration(self):
        self.assertTrue(vad.looks_like_hallucination("you", 6.0))
        self.assertFalse(vad.looks_like_hallucination("you", 6.1))


if __name__ == "__main__":
    unittest.main()
