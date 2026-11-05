"""Transcribing a file: splitting it, stamping it, and writing subtitles.

to_srt is the awkward one. The text is the authority on wording and the segments
on timing, and they meet at a whole-second stamp that a cleanup model was asked
to leave alone. It has to survive a model that wrapped a line, dropped one, or
made up a stamp nobody recorded.
"""

import contextlib
import io
import os
import time
import unittest
import wave
from unittest import mock

import api
import filetranscribe as ft
from tests.support import DikteTest, make_wav, silence, tone


class Timestamps(unittest.TestCase):
    def test_under_an_hour(self):
        self.assertEqual(ft.format_timestamp(0), "00:00")
        self.assertEqual(ft.format_timestamp(65.9), "01:05")
        self.assertEqual(ft.format_timestamp(599), "09:59")

    def test_past_an_hour_the_hours_show(self):
        self.assertEqual(ft.format_timestamp(3600), "1:00:00")
        self.assertEqual(ft.format_timestamp(3725), "1:02:05")

    def test_srt_wants_milliseconds_and_a_comma(self):
        self.assertEqual(ft.srt_timestamp(0), "00:00:00,000")
        self.assertEqual(ft.srt_timestamp(1.5), "00:00:01,500")
        self.assertEqual(ft.srt_timestamp(3725.25), "01:02:05,250")

    def test_a_negative_start_is_pulled_up_to_zero(self):
        self.assertEqual(ft.srt_timestamp(-3), "00:00:00,000")


class ToSrt(unittest.TestCase):
    def test_nothing_to_do(self):
        self.assertEqual(ft.to_srt("", []), "")
        self.assertEqual(ft.to_srt("no stamps here", []), "")

    def test_a_cue_takes_its_timing_from_the_segment_it_came_from(self):
        srt = ft.to_srt("[00:01] Hello there.", [(1.25, 2.75, "hello there")])
        self.assertIn("00:00:01,250 --> 00:00:02,750", srt)
        self.assertIn("Hello there.", srt)

    def test_the_text_wins_on_wording(self):
        """Cleanup edits survive; only the timing comes from the segments."""
        srt = ft.to_srt("[00:01] Hello there.", [(1.0, 2.0, "uh hello uh there")])
        self.assertIn("Hello there.", srt)
        self.assertNotIn("uh", srt)

    def test_cues_are_numbered_from_one(self):
        srt = ft.to_srt("[00:00] One\n[00:02] Two",
                        [(0.0, 1.0, "One"), (2.0, 3.0, "Two")])
        self.assertTrue(srt.startswith("1\n"))
        self.assertIn("\n2\n", srt)

    def test_a_wrapped_line_joins_the_cue_above_it(self):
        srt = ft.to_srt("[00:01] Hello there,\nand welcome.",
                        [(1.0, 4.0, "hello there and welcome")])
        self.assertIn("Hello there, and welcome.", srt)
        self.assertEqual(srt.count(" --> "), 1)

    def test_a_stamp_nobody_recorded_still_gets_timing(self):
        srt = ft.to_srt("[00:05] Invented.", [])
        self.assertIn("00:00:05,000 --> ", srt)

    def test_a_cue_with_no_end_runs_until_the_next_one(self):
        srt = ft.to_srt("[00:00] One\n[00:04] Two", [])
        self.assertIn("00:00:00,000 --> 00:00:04,000", srt)

    def test_the_last_cue_gets_a_minimum_length(self):
        srt = ft.to_srt("[00:10] Last words.", [])
        self.assertIn("00:00:10,000 --> 00:00:11,500", srt)

    def test_a_cue_is_cut_short_when_the_next_one_starts_first(self):
        """Whisper's end times overlap now and then; subtitles must not."""
        srt = ft.to_srt("[00:00] One\n[00:02] Two",
                        [(0.0, 9.0, "One"), (2.0, 3.0, "Two")])
        self.assertIn("00:00:00,000 --> 00:00:02,000", srt)

    def test_blank_lines_and_empty_cues_are_dropped(self):
        srt = ft.to_srt("[00:00] One\n\n[00:02]\n[00:03] Three", [])
        self.assertEqual(srt.count(" --> "), 2)

    def test_the_hour_form_of_a_stamp_is_understood(self):
        srt = ft.to_srt("[1:02:05] Late.", [])
        self.assertIn("01:02:05,000", srt)

    def test_the_file_ends_with_a_newline(self):
        self.assertTrue(ft.to_srt("[00:00] One", []).endswith("\n"))


class SplitText(unittest.TestCase):
    def test_short_text_stays_whole(self):
        self.assertEqual(ft.split_text("hello", False), ["hello"])

    def test_a_long_transcript_is_broken_up(self):
        text = " ".join(["word"] * 8000)
        blocks = ft.split_text(text, False)
        self.assertGreater(len(blocks), 1)
        for block in blocks:
            self.assertLessEqual(len(block), ft.CLEANUP_CHUNK_CHARS)

    def test_nothing_is_lost_in_the_splitting(self):
        text = " ".join(f"word{index}" for index in range(4000))
        self.assertEqual(" ".join(ft.split_text(text, False)), text)

    def test_a_timestamped_transcript_is_never_broken_mid_line(self):
        text = "\n".join(f"[00:{index:02d}] a line of some length here"
                         for index in range(600))
        blocks = ft.split_text(text, True)
        self.assertGreater(len(blocks), 1)
        for block in blocks:
            for line in block.splitlines():
                self.assertTrue(line.startswith("["))

    def test_a_single_line_longer_than_the_limit_is_kept_whole(self):
        text = "x" * (ft.CLEANUP_CHUNK_CHARS + 100)
        self.assertEqual(ft.split_text(text, True), [text])


class TrimSilence(DikteTest):
    """Cutting the quiet parts out before anything is uploaded.

    A meeting is two channels of the same length, each quiet for as long as
    the other side is talking, so an hour of meeting is two hours to pay for
    however little was said. What comes back has to be put back on the
    original clock, or every timestamp in the document is wrong.
    """

    def wav(self, *parts, name="in.wav"):
        joined = b"".join(parts)
        return make_wav(self.path(name), joined)

    def test_the_quiet_middle_is_gone_from_the_file(self):
        path = self.wav(tone(1.0), silence(4.0), tone(1.0))
        out = str(self.path("trimmed.wav"))
        kept = ft.trim_silence(path, out, [(0.0, 1.0), (5.0, 6.0)])
        self.assertTrue(kept)
        self.assertAlmostEqual(ft.wav_seconds(out), 2.0, places=1)

    def test_what_was_kept_says_where_it_came_from(self):
        path = self.wav(tone(1.0), silence(4.0), tone(1.0))
        out = str(self.path("trimmed.wav"))
        kept = ft.trim_silence(path, out, [(0.0, 1.0), (5.0, 6.0)])
        # A moment a tenth of a second into the second kept piece is 5.1
        # seconds into what was recorded.
        self.assertAlmostEqual(ft.restore_time(1.1, kept), 5.1, places=2)

    def test_the_first_piece_needs_no_shifting(self):
        path = self.wav(tone(1.0), silence(4.0), tone(1.0))
        out = str(self.path("trimmed.wav"))
        kept = ft.trim_silence(path, out, [(0.0, 1.0), (5.0, 6.0)])
        self.assertAlmostEqual(ft.restore_time(0.4, kept), 0.4, places=2)

    def test_a_time_past_the_end_lands_on_the_end(self):
        """A model may hand back a time a hair past what it was given, and
        that must not throw the whole document off."""
        path = self.wav(tone(1.0), silence(4.0), tone(1.0))
        out = str(self.path("trimmed.wav"))
        kept = ft.trim_silence(path, out, [(0.0, 1.0), (5.0, 6.0)])
        self.assertAlmostEqual(ft.restore_time(99.0, kept), 6.0, places=1)

    def test_nothing_worth_keeping_is_said_so_rather_than_an_empty_file(self):
        path = self.wav(silence(2.0))
        out = str(self.path("trimmed.wav"))
        self.assertEqual(ft.trim_silence(path, out, []), [])

    def test_segments_come_back_on_the_original_clock(self):
        path = self.wav(tone(1.0), silence(4.0), tone(1.0))
        out = str(self.path("trimmed.wav"))
        kept = ft.trim_silence(path, out, [(0.0, 1.0), (5.0, 6.0)])
        moved = ft.restore_times([(0.0, 0.8, "bir"), (1.0, 1.9, "iki")], kept)
        self.assertAlmostEqual(moved[0][0], 0.0, places=2)
        self.assertAlmostEqual(moved[0][1], 0.8, places=2)
        self.assertAlmostEqual(moved[1][0], 5.0, places=2)
        self.assertAlmostEqual(moved[1][1], 5.9, places=2)
        self.assertEqual([text for _, _, text in moved], ["bir", "iki"])

    def test_a_start_heard_in_the_quiet_before_a_cut_belongs_to_the_next_piece(self):
        """Each piece keeps a little quiet on either side. A cue a model starts
        a moment early lands in the quiet the piece before ends on, and putting
        it there moved its start back over the whole pause that was cut out."""
        kept = [ft.Kept(0.0, 0.0, 1.0), ft.Kept(1.0, 5.0, 1.0)]
        moved = ft.restore_times([(0.85, 1.6, "iki")], kept, pad=0.3)
        self.assertAlmostEqual(moved[0][0], 5.0, places=2)
        self.assertAlmostEqual(moved[0][1], 5.6, places=2)

    def test_an_end_heard_in_the_quiet_after_a_cut_belongs_to_the_piece_before(self):
        kept = [ft.Kept(0.0, 0.0, 1.0), ft.Kept(1.0, 5.0, 1.0)]
        moved = ft.restore_times([(0.1, 1.2, "bir")], kept, pad=0.3)
        self.assertAlmostEqual(moved[0][0], 0.1, places=2)
        self.assertAlmostEqual(moved[0][1], 1.0, places=2)

    def test_without_a_pad_the_times_move_as_they_did(self):
        kept = [ft.Kept(0.0, 0.0, 1.0), ft.Kept(1.0, 5.0, 1.0)]
        moved = ft.restore_times([(0.85, 1.6, "iki")], kept)
        self.assertAlmostEqual(moved[0][0], 0.85, places=2)

    def test_a_cue_wholly_in_the_quiet_between_two_pieces_still_runs_forwards(self):
        kept = [ft.Kept(0.0, 0.0, 1.0), ft.Kept(1.0, 5.0, 1.0)]
        start, end, _ = ft.restore_times([(0.9, 1.1, "hm")], kept, pad=0.3)[0]
        self.assertLessEqual(start, end)

    def test_the_audio_that_survives_is_the_loud_part(self):
        """Not only the right length - the right seconds."""
        path = self.wav(silence(1.0), tone(1.0), silence(1.0))
        out = str(self.path("trimmed.wav"))
        ft.trim_silence(path, out, [(1.0, 2.0)])
        with contextlib.closing(wave.open(out, "rb")) as kept:
            frames = kept.readframes(kept.getnframes())
        loudest = max(abs(int.from_bytes(frames[i:i + 2], "little", signed=True))
                      for i in range(0, len(frames) - 1, 2))
        self.assertGreater(loudest, 1000, "the silence was kept instead")


class SplitWav(DikteTest):
    def wav(self, seconds, name="in.wav"):
        return make_wav(self.path(name), silence(seconds))

    def test_a_short_file_is_handed_back_as_it_is(self):
        path = self.wav(2)
        self.assertEqual(ft.split_wav(path, self.root), [(path, 0.0)])

    def test_a_long_file_is_cut_at_the_chunk_length(self):
        path = self.wav(5)
        chunks = ft.split_wav(path, self.root, 2, overlap=0)
        self.assertEqual([offset for _, offset in chunks], [0, 2, 4])

    def test_the_chunks_add_up_to_the_original(self):
        path = self.wav(5)
        chunks = ft.split_wav(path, self.root, 2, overlap=0)
        total = 0
        for chunk_path, _ in chunks:
            with contextlib.closing(wave.open(chunk_path, "rb")) as wav:
                total += wav.getnframes()
                self.assertEqual(wav.getframerate(), 16000)
        self.assertEqual(total, 5 * 16000)

    def test_the_chunks_do_not_write_over_each_other(self):
        path = self.wav(5)
        chunks = ft.split_wav(path, self.root, 2, overlap=0)
        self.assertEqual(len({chunk for chunk, _ in chunks}), len(chunks))

    def test_a_chunk_starts_inside_the_one_before_it(self):
        """The cut is what makes whisper lose the thread, so nobody hears only
        one side of it."""
        path = self.wav(10)
        chunks = ft.split_wav(path, self.root, 4, overlap=1)
        self.assertEqual([offset for _, offset in chunks], [0, 3, 6])
        with contextlib.closing(wave.open(chunks[1][0], "rb")) as wav:
            self.assertEqual(wav.getnframes(), 4 * 16000)

    def test_an_overlap_is_never_more_than_half_a_chunk(self):
        path = self.wav(10)
        chunks = ft.split_wav(path, self.root, 4, overlap=60)
        self.assertEqual([offset for _, offset in chunks], [0, 2, 4, 6])

    def test_a_tail_the_chunk_before_already_holds_is_not_cut_again(self):
        path = self.wav(9)
        chunks = ft.split_wav(path, self.root, 4, overlap=1)
        # 0-4, 3-7, 6-9: a fourth starting at 9 would be the last second again.
        self.assertEqual([offset for _, offset in chunks], [0, 3, 6])


class Stitch(unittest.TestCase):
    """Each call is one chunk's cues, already moved to the recording's time,
    and the time that chunk starts at."""

    def test_the_first_chunk_is_taken_as_it_is(self):
        segments = [(0.0, 1.0, "one"), (1.0, 2.0, "two")]
        self.assertEqual(ft.stitch([], segments, 0.0), segments)

    def test_the_cue_the_cut_ran_through_is_replaced(self):
        collected = [(0.0, 4.0, "a whole sentence"), (4.0, 5.0, "cut in ha")]
        incoming = [(3.0, 4.0, "sentence"), (4.0, 6.0, "cut in half")]
        self.assertEqual(ft.stitch(collected, incoming, 3.0),
                         [(0.0, 4.0, "a whole sentence"), (4.0, 6.0, "cut in half")])

    def test_the_chunk_before_gives_way_where_the_new_telling_starts(self):
        """The two chunks put the sentence in different cues. A cue of the
        chunk before that began ahead of the new telling stays, cut off where
        that telling begins: a word said twice is a smaller loss than a
        sentence said never, and the cues still run forwards."""
        collected = [(0.0, 3.0, "one"), (3.0, 5.0, "two"), (5.0, 6.0, "three cut")]
        incoming = [(2.0, 4.5, "one and two"), (4.5, 7.0, "two and three whole")]
        stitched = ft.stitch(collected, incoming, 2.0)
        self.assertEqual(stitched, [(0.0, 3.0, "one"), (3.0, 4.5, "two"),
                                    (4.5, 7.0, "two and three whole")])
        for before, after in zip(stitched, stitched[1:]):
            self.assertLessEqual(before[1], after[0])

    def test_a_cue_the_two_chunks_end_a_moment_apart_is_kept(self):
        """Measured on a home server's turbo, 18 minutes in four-minute
        chunks: the chunk before ended a 22-word sentence at 653.4 s, this
        one began the next at 653.3 s, and the sentence was in neither."""
        collected = [(624.7, 636.1, "rapor"), (640.0, 653.4, "geçen hafta, duyurdu"),
                     (653.4, 687.8, "bu teoriler...")]
        incoming = [(630.0, 636.1, "hemen hemen"), (640.0, 648.6, "geçen hafta"),
                    (648.6, 653.3, "duyurdu"), (653.3, 663.6, "bu teoriler, yapmak"),
                    (663.6, 670.9, "ve çevreleri")]
        self.assertEqual(ft.stitch(collected, incoming, 630.0), [
            (624.7, 636.1, "rapor"), (640.0, 653.3, "geçen hafta, duyurdu"),
            (653.3, 663.6, "bu teoriler, yapmak"), (663.6, 670.9, "ve çevreleri")])

    def test_a_cue_whose_opening_only_the_chunk_before_kept_stays(self):
        """The new telling begins past the middle of a cue; what it does not
        say is in a cue of its own that was not kept."""
        collected = [(640.0, 653.4, "geçen hafta, duyurdu"), (653.4, 687.8, "bu...")]
        incoming = [(640.0, 646.6, "geçen hafta"), (646.6, 653.5, "duyurdu bu"),
                    (653.5, 663.6, "teoriler")]
        self.assertEqual(ft.stitch(collected, incoming, 630.0), [
            (640.0, 646.6, "geçen hafta, duyurdu"), (646.6, 653.5, "duyurdu bu"),
            (653.5, 663.6, "teoriler")])

    def test_a_cue_told_again_a_moment_later_is_said_once(self):
        """Two chunks put the start of the same sentence a few tenths apart."""
        collected = [(0.0, 3.0, "one"), (5.0, 9.0, "two"), (9.0, 10.0, "three cut")]
        incoming = [(5.4, 9.2, "two"), (9.2, 11.0, "three whole")]
        self.assertEqual(ft.stitch(collected, incoming, 4.0), [
            (0.0, 3.0, "one"), (5.4, 9.2, "two"), (9.2, 11.0, "three whole")])

    def test_coarse_cues_lose_nothing_ahead_of_the_new_chunk(self):
        """A server that answers in 30-second blocks: the block the new
        chunk's start fell in was dropped whole, and the 25 seconds of it
        before that start were in no chunk at all."""
        collected = [(155.0, 185.0, "a"), (185.0, 215.0, "b"), (215.0, 240.0, "c cut")]
        incoming = [(210.0, 239.0, "c whole"), (239.0, 268.0, "d")]
        self.assertEqual(ft.stitch(collected, incoming, 210.0), [
            (155.0, 185.0, "a"), (185.0, 210.0, "b"),
            (210.0, 239.0, "c whole"), (239.0, 268.0, "d")])

    def test_the_cue_the_cut_ran_through_gives_way_however_little_overlaps(self):
        """The new chunk heard all of it; its words stop where the chunk did."""
        collected = [(0.0, 3.0, "whole"), (3.0, 10.0, "cut fragm")]
        incoming = [(9.0, 14.0, "cut fragment whole")]
        self.assertEqual(ft.stitch(collected, incoming, 3.0),
                         [(0.0, 3.0, "whole"), (9.0, 14.0, "cut fragment whole")])

    def test_a_last_cue_the_new_chunk_heard_only_the_end_of_stays(self):
        """One side of a meeting says a sentence and goes quiet; the next
        chunk starts in the middle of it."""
        collected = [(150.0, 180.0, "önce"),
                     (200.0, 215.0, "Toplantıyı yarın saat üçte yapalım")]
        incoming = [(210.2, 215.1, "üçte yapalım")]
        self.assertEqual(ft.stitch(collected, incoming, 210.0), [
            (150.0, 180.0, "önce"),
            (200.0, 210.2, "Toplantıyı yarın saat"),
            (210.2, 215.1, "üçte yapalım")])

    def test_a_last_cue_that_ends_before_the_new_telling_stays(self):
        collected = [(0.0, 3.0, "a"), (3.0, 5.0, "b")]
        incoming = [(6.0, 8.0, "c")]
        self.assertEqual(ft.stitch(collected, incoming, 2.0),
                         [(0.0, 3.0, "a"), (3.0, 5.0, "b"), (6.0, 8.0, "c")])

    def test_a_chunk_before_that_spoke_only_in_the_overlap_is_not_said_twice(self):
        collected = [(212.0, 220.0, "A"), (220.0, 240.0, "B cut")]
        incoming = [(211.0, 221.0, "A"), (221.0, 245.0, "B whole")]
        self.assertEqual(ft.stitch(collected, incoming, 210.0),
                         [(211.0, 221.0, "A"), (221.0, 245.0, "B whole")])

    def test_a_cue_cut_off_keeps_its_speaker(self):
        collected = [(0.0, 4.0, "x", 1), (4.0, 6.0, "cut", 1)]
        incoming = [(3.8, 6.0, "whole", 0)]
        self.assertEqual(ft.stitch(collected, incoming, 3.5),
                         [(0.0, 3.8, "x", 1), (3.8, 6.0, "whole", 0)])

    def test_a_chunk_that_came_back_without_times_is_kept_whole(self):
        """A server that answers with the text alone: there is nothing to
        line it up by, and dropping it lost the whole chunk."""
        collected = [(0.0, 214.0, "long"), (215.0, 240.0, "cut")]
        stitched = ft.stitch(collected, [(210.0, 210.0, "all of chunk two")], 210.0,
                             untimed=True)
        self.assertEqual([cue[2] for cue in stitched], ["long", "cut", "all of chunk two"])
        for before, after in zip(stitched, stitched[1:]):
            self.assertLessEqual(before[0], after[0])

    def test_a_timed_chunk_of_one_moment_is_lined_up_like_any_other(self):
        """One word with a start and no length is still a time: taken for
        text alone, it went after the chunk before and was said twice."""
        collected = [(0.0, 214.0, "long"), (215.0, 240.0, "cut")]
        self.assertEqual(ft.stitch(collected, [(230.0, 230.0, "cut")], 210.0),
                         [(0.0, 214.0, "long"), (230.0, 230.0, "cut")])

    def test_a_cue_reported_just_past_the_new_chunk_s_start_keeps_its_first_word(self):
        """It really began a moment before the new chunk did, which heard it
        without its first word; the chunk before has that word alone."""
        collected = [(1650.0, 1679.0, "a"), (1680.01, 1700.0, "w1 w2 w3 w4 cut")]
        incoming = [(1680.0, 1705.0, "w2 w3 w4 cut whole")]
        self.assertEqual(ft.stitch(collected, incoming, 1680.0), [
            (1650.0, 1679.0, "a"), (1680.0, 1680.0, "w1"),
            (1680.0, 1705.0, "w2 w3 w4 cut whole")])

    def test_words_a_long_turn_and_the_new_chunk_both_tell_are_said_once(self):
        """A turn begun before the new chunk stays, and the new chunk tells
        its end again: two minutes of one voice was the overlap said twice."""
        collected = [(100.0, 238.0, "a b c d e f g", 0), (238.0, 240.0, "h", 0)]
        incoming = [(180.0, 239.0, "d e f g", 0), (239.0, 250.0, "h i", 0)]
        self.assertEqual(ft.stitch(collected, incoming, 180.0), [
            (100.0, 180.0, "a b c", 0), (180.0, 239.0, "d e f g", 0),
            (239.0, 250.0, "h i", 0)])

    def test_a_retold_tail_is_found_whatever_its_case_and_marks(self):
        collected = [(100.0, 238.0, "Bir iki, üç dört."), (238.0, 240.0, "beş")]
        incoming = [(180.0, 239.0, "üç Dört"), (239.0, 250.0, "beş altı")]
        self.assertEqual(ft.stitch(collected, incoming, 180.0)[0],
                         (100.0, 180.0, "Bir iki,"))

    def test_a_turn_whose_last_word_the_cut_took_off_is_said_once(self):
        """The cut halves the last word of a turn that runs across it, so
        the end of the turn never reads like the new telling word for word."""
        collected = [(100.0, 240.0, "a b c d e f g h bu", 0)]
        incoming = [(180.0, 300.0, "e f g h budget i j", 0)]
        self.assertEqual(ft.stitch(collected, incoming, 180.0)[0],
                         (100.0, 180.0, "a b c d", 0))

    def test_a_word_heard_otherwise_in_the_retold_part_still_finds_it(self):
        collected = [(100.0, 238.0, "a b c d e f g h i"), (238.0, 240.0, "j")]
        incoming = [(180.0, 239.0, "d e f x h i"), (239.0, 250.0, "j k")]
        self.assertEqual(ft.stitch(collected, incoming, 180.0)[0],
                         (100.0, 180.0, "a b c"))

    def test_a_word_heard_otherwise_among_the_opening_ones_finds_no_earlier_saying(self):
        """Found in a simulation over English text: with one of the new
        telling's three opening words heard otherwise at the cut, they were
        found only where the turn had said them before, and all it said
        between was lost. Said twice is better than lost."""
        turn = ("so the budget is fine for now and I think that we should wait"
                " and see how it goes and then I think thad we should move on"
                " to the next item on the agenda which is the hiring plan for"
                " the spring and the new offi")
        collected = [(100.0, 240.0, turn, 0)]
        incoming = [(225.0, 260.0, "I think that we should move on to the next item"
                     " on the agenda which is the hiring plan for the spring and the"
                     " new office after that", 0)]
        self.assertEqual(ft.stitch(collected, incoming, 180.0)[0],
                         (100.0, 225.0, turn, 0))

    def test_a_phrase_said_again_at_the_cut_keeps_its_first_saying(self):
        """The same at the end of a cue, as one says a thing twice to set it
        right: few words follow there, and they were not looked at."""
        turn = "so the plan is I think that I think thad we go"
        self.assertEqual(ft.stitch([(100.0, 240.0, turn, 0)],
                                   [(230.0, 260.0, "I think that we go now and then on", 0)],
                                   180.0)[0],
                         (100.0, 230.0, turn, 0))

    def test_a_new_chunk_begun_inside_a_phrase_said_twice_finds_the_second(self):
        """Its opening words, with the cue's halved last word let off, are
        the cue's end word for word; the three after them were the first
        saying, and its first word was lost."""
        self.assertEqual(ft.stitch([(100.0, 240.0, "so please send the file se", 0)],
                                   [(230.0, 260.0, "the file send the file today", 0)],
                                   180.0)[0],
                         (100.0, 230.0, "so please send", 0))

    def test_a_cue_the_cut_did_not_reach_keeps_its_last_word(self):
        """Its end was put past the seam, but no cut halved its last word:
        that word is speech, and the next cue says the two before it again."""
        collected = [(200.0, 223.0, "okay"), (225.0, 233.5, "we talked about it and then left"),
                     (233.5, 240.0, "and then we ca")]
        incoming = [(223.5, 228.2, "okay we talked about it and then left"),
                    (233.4, 241.0, "and then we came back")]
        self.assertEqual([cue[2] for cue in ft.stitch(collected, incoming, 210.0)],
                         ["okay", "we talked about it and then left", "and then we came back"])

    def test_a_cue_the_cut_did_not_reach_keeps_a_phrase_it_set_right(self):
        """The few words after the opening three at its end are looked at
        too: none of them was halved."""
        collected = [(200.0, 223.0, "okay"), (225.0, 233.5, "please send the file now"),
                     (233.5, 240.0, "send the file to")]
        incoming = [(223.5, 228.2, "okay please send the file now"),
                    (233.4, 241.0, "send the file today")]
        self.assertEqual([cue[2] for cue in ft.stitch(collected, incoming, 210.0)],
                         ["okay", "please send the file now", "send the file today"])

    def test_a_last_cue_ended_before_its_chunk_did_keeps_its_last_word(self):
        """Found by a review: the chunk before ran to 240 s, and its last
        cue ended at 238, so no cut halved "left"."""
        self.assertEqual(ft.stitch([(225.0, 238.0, "we talked about it and then we left")],
                                   [(215.0, 224.9, "earlier"),
                                    (233.0, 241.0, "and then we came back")],
                                   210.0, reach=240.0), [
            (225.0, 233.0, "we talked about it and then we left"),
            (233.0, 241.0, "and then we came back")])

    def test_a_cut_cue_s_whole_words_after_the_opening_three_are_looked_at(self):
        """Its last word is halved and left out; the one before it is whole,
        and told otherwise."""
        self.assertEqual(ft.stitch([(225.0, 240.0, "we talked about it and then we left ea")],
                                   [(215.0, 224.9, "earlier"),
                                    (233.0, 241.0, "and then we came back early")],
                                   210.0, reach=240.0)[0],
                         (225.0, 233.0, "we talked about it and then we left ea"))

    def test_a_retelling_found_only_past_the_places_tried_keeps_the_cue(self):
        """A cue that says the same three words every few is looked at only
        so far back: said twice is better than looked for at every one."""
        told = [word for group in range(9)
                for word in ["a", "b", "c", *(f"w{group}{index}" for index in range(6))]]
        old = " ".join(["p", "q", "r", *told[:-2], "misheard", "halv"])
        self.assertEqual(ft._untold(old, [(0.0, 1.0, " ".join(told + ["more"]))], []), old)

    def test_a_looping_cue_is_stitched_in_good_time(self):
        """A cue that loops three words before going on, told again by a
        chunk that loops them the whole way, took 35 s a seam at 2400 words."""
        old = " ".join(["a", "b", "c"] * 400 + [f"w{index}" for index in range(1200)])
        new = " ".join(["a", "b", "c"] * 800)
        began = time.perf_counter()
        ft.stitch([(100.0, 240.0, old)], [(180.0, 300.0, new)], 180.0)
        self.assertLess(time.perf_counter() - began, 3.0)

    def test_the_new_telling_s_cut_first_word_does_not_hide_the_rest(self):
        """The new chunk starts in the middle of a word."""
        collected = [(100.0, 238.0, "a b c delta e f g"), (238.0, 240.0, "h")]
        incoming = [(180.0, 239.0, "ta e f g"), (239.0, 250.0, "h i")]
        self.assertEqual(ft.stitch(collected, incoming, 180.0)[0],
                         (100.0, 180.0, "a b c delta"))

    def test_three_words_alike_followed_by_others_are_not_a_retelling(self):
        collected = [(100.0, 238.0, "d e f p q r s t u"), (238.0, 240.0, "x")]
        incoming = [(180.0, 239.0, "d e f g h"), (239.0, 250.0, "x y")]
        self.assertEqual(ft.stitch(collected, incoming, 180.0)[0],
                         (100.0, 180.0, "d e f p q r s t u"))

    def test_a_phrase_said_twice_keeps_both_when_the_new_first_copy_was_dropped(self):
        """The new chunk's own copy of the first one ended before the cut
        cue began and was not kept: the copy it kept is the second one."""
        collected = [(200.0, 227.5, "so we are done"), (228.0, 236.5, "Thank you."),
                     (236.5, 240.0, "and good")]
        incoming = [(227.9, 229.1, "Thank you."), (233.0, 236.6, "Thank you."),
                    (236.6, 241.0, "and goodbye")]
        self.assertEqual([cue[2] for cue in ft.stitch(collected, incoming, 210.0)],
                         ["so we are done", "Thank you.", "Thank you.", "and goodbye"])

    def test_a_phrase_said_twice_keeps_both_when_it_ends_a_longer_cue(self):
        """The same, the phrase at the end of a cue: taking it off left the
        cue shorter than the new chunk's dropped telling of it."""
        collected = [(200.0, 225.5, "so we are done"), (226.0, 236.5, "okay then thank you"),
                     (236.5, 240.0, "and good")]
        incoming = [(225.9, 229.1, "okay then thank you"), (233.0, 236.6, "thank you"),
                    (236.6, 241.0, "and goodbye")]
        self.assertEqual([cue[2] for cue in ft.stitch(collected, incoming, 210.0)],
                         ["so we are done", "okay then thank you", "thank you", "and goodbye"])

    def test_a_dropped_cue_just_reaching_into_a_retold_one_does_not_keep_it(self):
        """Measured on a home server's turbo: the cue before ended half a
        second into the retold one and is no telling of it."""
        collected = [(432.8, 440.7, "Çocuklar koruyucu bakıma alınır."),
                     (440.7, 449.7, "Özellikle yazın popüler bir akşam yemeği, ekmeği..."),
                     (449.7, 450.0, "Altyazı M.K.")]
        incoming = [(420.0, 426.7, "Hindistan yedi kale kaybetti."),
                    (432.8, 441.2, "Çocuklar koruyucu bakıma alınır."),
                    (447.1, 457.7, "Özellikle yazın popüler bir akşam yemeği, ekmek, zeytinyağı")]
        self.assertEqual([cue[2] for cue in ft.stitch(collected, incoming, 420.0)], [
            "Çocuklar koruyucu bakıma alınır.",
            "Özellikle yazın popüler bir akşam yemeği, ekmek, zeytinyağı"])

    def test_one_word_alike_is_not_taken_for_a_retelling(self):
        collected = [(100.0, 238.0, "a b c"), (238.0, 240.0, "x")]
        incoming = [(180.0, 239.0, "c d"), (239.0, 250.0, "x y")]
        self.assertEqual(ft.stitch(collected, incoming, 180.0)[0],
                         (100.0, 180.0, "a b c"))

    def test_another_voice_s_words_are_not_taken_off_a_turn(self):
        collected = [(100.0, 238.0, "a b c d", 0), (238.0, 240.0, "x", 1)]
        incoming = [(180.0, 239.0, "c d", 1), (239.0, 250.0, "x y", 1)]
        self.assertEqual(ft.stitch(collected, incoming, 180.0)[0],
                         (100.0, 180.0, "a b c d", 0))

    def test_a_cue_the_new_chunk_tells_whole_gives_way(self):
        collected = [(0.0, 3.0, "p"), (5.0, 9.0, "two long words"), (9.0, 10.0, "cut")]
        incoming = [(8.0, 11.0, "two long words, cut whole")]
        self.assertEqual(ft.stitch(collected, incoming, 4.5), [
            (0.0, 3.0, "p"), (8.0, 11.0, "two long words, cut whole")])

    def test_a_cut_cue_the_new_chunk_began_in_a_cue_it_did_not_keep_stays(self):
        """The new chunk put the cut cue's opening words in a cue ending a
        tenth before it, which is not kept: the cut cue is their only telling."""
        collected = [(200.0, 215.0, "a"), (225.0, 238.0, "b c d")]
        incoming = [(210.0, 224.9, "x b c"), (230.0, 245.0, "d e")]
        self.assertEqual(ft.stitch(collected, incoming, 210.0), [
            (200.0, 215.0, "a"), (225.0, 230.0, "b c d"), (230.0, 245.0, "d e")])

    def test_a_cue_said_over_another_is_kept_from_one_chunk(self):
        """Two voices at once: a cue that ends before the last one starts
        but after the new telling begins was in neither chunk's share."""
        collected = [(230.0, 245.0, "long", 0), (241.0, 242.0, "yes", 1),
                     (243.0, 299.0, "more", 0)]
        incoming = [(240.5, 244.8, "long tail", 0), (241.0, 242.0, "yes", 1),
                    (244.8, 299.5, "more", 0)]
        stitched = ft.stitch(collected, incoming, 240.0)
        self.assertEqual([cue[2] for cue in stitched].count("yes"), 1)

    def test_a_cue_begun_before_the_new_chunk_stays_however_near_the_seam(self):
        """Its opening is in no other chunk, however close the seam is."""
        collected = [(200.0, 209.5, "p"), (209.5, 222.0, "WORDS q"), (222.0, 239.0, "r")]
        incoming = [(210.3, 230.0, "q r"), (230.0, 250.0, "s")]
        self.assertEqual(ft.stitch(collected, incoming, 210.0), [
            (200.0, 209.5, "p"), (209.5, 210.3, "WORDS q"),
            (210.3, 230.0, "q r"), (230.0, 250.0, "s")])

    def test_a_cue_begun_a_second_and_a_half_before_the_new_telling_stays(self):
        collected = [(0.0, 3.0, "a"), (8.5, 12.0, "x"), (12.0, 13.0, "cut")]
        incoming = [(6.0, 8.4, "before"), (10.0, 13.5, "x tail, cut whole")]
        self.assertEqual(ft.stitch(collected, incoming, 5.0), [
            (0.0, 3.0, "a"), (8.5, 10.0, "x"), (10.0, 13.5, "x tail, cut whole")])

    def test_cues_with_start_times_only_are_lined_up_like_any_other(self):
        """A server that sends a start and no end: every cue is a moment
        long, and the chunk is still timed."""
        collected = [(200.0, 200.0, "a"), (220.0, 220.0, "b"), (235.0, 235.0, "c")]
        incoming = [(210.0, 210.0, "a2"), (220.0, 220.0, "b"), (235.0, 235.0, "c"),
                    (245.0, 245.0, "d")]
        self.assertEqual(ft.stitch(collected, incoming, 210.0), [
            (200.0, 200.0, "a"), (220.0, 220.0, "b"), (235.0, 235.0, "c"),
            (245.0, 245.0, "d")])

    def test_an_untimed_chunk_is_followed_by_a_timed_one(self):
        collected = [(0.0, 0.0, "all of chunk one")]
        incoming = [(210.0, 220.0, "x"), (220.0, 250.0, "y")]
        self.assertEqual(ft.stitch(collected, incoming, 210.0), [
            (0.0, 0.0, "all of chunk one"), (210.0, 220.0, "x"), (220.0, 250.0, "y")])

    def test_a_short_cue_whose_new_copy_was_not_kept_stays(self):
        """The new chunk heard "yes" a moment later, in a cue that ends
        before the cut one begins and so is not kept."""
        collected = [(0.0, 4.5, "a"), (5.0, 5.9, "yes"), (6.0, 9.0, "next cut")]
        incoming = [(5.1, 5.7, "yes"), (5.7, 9.5, "next whole")]
        self.assertEqual([cue[2] for cue in ft.stitch(collected, incoming, 3.0)],
                         ["a", "yes", "next whole"])

    def test_a_sentence_the_chunks_split_differently_is_kept(self):
        collected = [(1482.8, 1486.0, "A B C D E"), (1486.1, 1499.8, "F cut")]
        incoming = [(1482.4, 1483.7, "A B C"), (1483.7, 1488.6, "D E F G"),
                    (1488.6, 1500.0, "H")]
        self.assertEqual([cue[2] for cue in ft.stitch(collected, incoming, 1470.0)],
                         ["A B C", "D E F G", "H"])

    def test_an_earlier_cue_begun_well_before_stays_when_every_new_cue_is_kept(self):
        collected = [(0.0, 3.0, "a"), (5.0, 9.0, "two long"), (9.0, 10.0, "cut")]
        incoming = [(8.0, 11.0, "long, cut whole")]
        self.assertEqual(ft.stitch(collected, incoming, 4.5), [
            (0.0, 3.0, "a"), (5.0, 8.0, "two long"), (8.0, 11.0, "long, cut whole")])

    def test_cues_that_meet_at_the_seam_stay_whole(self):
        """Back to back is how whisper writes them."""
        collected = [(0.0, 5.0, "a"), (5.0, 9.0, "b"), (9.0, 10.0, "cut")]
        incoming = [(4.0, 9.0, "b"), (9.0, 12.0, "cut whole")]
        self.assertEqual(ft.stitch(collected, incoming, 4.0), [
            (0.0, 5.0, "a"), (5.0, 9.0, "b"), (9.0, 12.0, "cut whole")])

    def test_a_cut_last_cue_that_stays_keeps_its_speaker(self):
        collected = [(150.0, 180.0, "önce", 0), (200.0, 215.0, "yapalım", 1)]
        incoming = [(210.2, 215.1, "yapalım", 0)]
        self.assertEqual(ft.stitch(collected, incoming, 210.0)[1],
                         (200.0, 210.2, "yapalım", 1))

    def test_a_chunk_with_nothing_in_it_takes_nothing_away(self):
        collected = [(0.0, 4.0, "one")]
        self.assertEqual(ft.stitch(collected, [], 3.0), collected)

    def test_a_chunk_that_heard_only_what_was_already_heard_adds_nothing(self):
        collected = [(0.0, 4.0, "one"), (4.0, 5.0, "two")]
        self.assertEqual(ft.stitch(collected, [(1.0, 2.0, "one")], 1.0), collected)


class Untimed(unittest.TestCase):
    def test_text_alone_is_one_cue_of_no_length_at_the_start(self):
        self.assertTrue(ft.untimed([(0.0, 0.0, "the whole thing")]))
        self.assertTrue(ft.untimed([(0.0, 0.0, "the whole thing", None)]))

    def test_a_moment_anywhere_else_is_a_time(self):
        self.assertFalse(ft.untimed([(3.0, 3.0, "yes")]))
        self.assertFalse(ft.untimed([(0.0, 0.0, "a"), (1.0, 2.0, "b")]))
        self.assertFalse(ft.untimed([]))


class Within(unittest.TestCase):
    """A chunk's cues, kept to what a chunk that long can have heard."""

    def test_a_cue_past_the_end_goes_and_one_running_past_is_cut(self):
        self.assertEqual(ft.within([(0.0, 5.0, "a"), (238.0, 245.0, "b"),
                                    (269.7, 280.0, "ghost")], 240.0),
                         [(0.0, 5.0, "a"), (238.0, 240.0, "b")])

    def test_a_last_word_put_a_moment_late_stays_at_the_end(self):
        self.assertEqual(ft.within([(240.3, 240.6, "son")], 240.0),
                         [(240.0, 240.0, "son")])
        self.assertEqual(ft.within([(241.0, 242.0, "ghost")], 240.0), [])

    def test_the_speaker_stays_with_the_cue(self):
        self.assertEqual(ft.within([(238.0, 245.0, "b", 1)], 240.0),
                         [(238.0, 240.0, "b", 1)])

    def test_text_alone_is_left_as_it_is(self):
        self.assertEqual(ft.within([(0.0, 0.0, "all")], 240.0), [(0.0, 0.0, "all")])

class ChunkSeconds(DikteTest):
    def file(self, size):
        path = self.path("audio.mp3")
        with open(path, "wb") as fh:
            fh.write(b"\x00" * size)
        return path

    def test_a_file_that_fits_is_not_cut_at_all(self):
        self.assertEqual(ft.chunk_seconds(self.file(1024), 600), 0.0)

    def test_a_file_over_the_limit_is_cut_by_what_it_measured(self):
        # The upload constraint wins before the fifteen minute time limit.
        seconds = ft.chunk_seconds(self.file(ft.UPLOAD_LIMIT * 2), 1200)
        self.assertGreater(seconds, 500)
        self.assertLess(seconds, 600)

    def test_a_file_with_no_length_is_left_whole(self):
        self.assertEqual(ft.chunk_seconds(self.file(ft.UPLOAD_LIMIT * 2), 0), 0.0)

    def test_google_is_cut_smaller_because_of_how_it_is_sent(self):
        """The other three take a form, and the bytes go in as bytes. Google
        takes JSON with the audio base64 inside it, which is a third larger
        than what it stands for: a full chunk at the shared limit arrives as
        33 MB of request body, over a ceiling of 20."""
        for provider in ("openai", "groq", "openrouter"):
            with self.subTest(provider=provider):
                self.assertEqual(api.upload_limit(provider), ft.UPLOAD_LIMIT)
        google = api.upload_limit("google")
        self.assertLess(google, ft.UPLOAD_LIMIT)
        self.assertLess(google * 4 / 3, 20 * 1000 * 1000,
                        "base64 of a full chunk still passes the ceiling")

    def test_the_provider_decides_where_a_file_is_cut(self):
        big = self.file(ft.UPLOAD_LIMIT * 2)
        shared = ft.chunk_seconds(big, 1200)
        google = ft.chunk_seconds(big, 1200, provider="google")
        self.assertGreater(shared, 0.0)
        self.assertGreater(google, 0.0)
        self.assertLess(google, shared, "google was cut no smaller")

    def test_a_file_google_can_hold_is_still_left_whole(self):
        small = self.file(api.upload_limit("google") // 2)
        self.assertEqual(ft.chunk_seconds(small, 600, provider="google"), 0.0)


class Chunks(DikteTest):
    """What each provider is handed, and in how many pieces."""

    def setUp(self):
        super().setUp()
        self.wav = make_wav(self.path("audio.wav"), silence(3))
        self.worker = ft.FileTranscriber(self.config())

    def target(self, provider):
        return api.Target(provider, provider, "key", "https://example.test", "whisper-1")

    def test_a_model_on_this_machine_is_handed_the_wav(self):
        """Nothing is uploaded, so the encoder would cost quality for nothing."""
        with mock.patch.object(ft, "_to_mp3") as encode:
            chunks = self.worker._chunks(self.wav, self.root, self.target("local"), True)
        self.assertEqual(chunks, [(self.wav, 0.0, 3.0)])
        encode.assert_not_called()

    def test_a_cue_a_chunk_could_not_have_heard_takes_nothing_from_the_next(self):
        """A model wrote a cue past the end of its chunk. Left in, it stood
        for the chunk's last cue, and the next chunk gave way to it."""
        wav = make_wav(self.path("long-local.wav"), silence(5))
        worker = ft.FileTranscriber(self.config(transcribe_provider="local"))
        done = []
        worker.finished.connect(lambda text, segments: done.append(segments))
        answer = [(0.2, 0.4, "word"), (3.2, 3.6, "ghost")]
        with mock.patch.object(ft, "WAV_CHUNK_SECONDS", 2), \
                mock.patch.object(ft, "OVERLAP_SECONDS", 1), \
                mock.patch.object(ft, "_to_wav", return_value=wav), \
                mock.patch.object(ft.shutil, "which", return_value="ffmpeg"), \
                mock.patch.object(api, "transcribe_segments", return_value=answer):
            worker._work(wav, True, False)
        self.assertEqual([(round(start, 1), text) for start, _, text in done[0]],
                         [(0.2, "word"), (1.2, "word"), (2.2, "word"), (3.2, "word"),
                          (6.2, "ghost")])

    def test_each_chunk_is_stitched_knowing_where_the_one_before_ended(self):
        """Only a last cue that reached that far can have had a word halved."""
        wav = make_wav(self.path("long-local.wav"), silence(5))
        worker = ft.FileTranscriber(self.config(transcribe_provider="local"))
        with mock.patch.object(ft, "WAV_CHUNK_SECONDS", 2), \
                mock.patch.object(ft, "OVERLAP_SECONDS", 1), \
                mock.patch.object(ft, "_to_wav", return_value=wav), \
                mock.patch.object(ft.shutil, "which", return_value="ffmpeg"), \
                mock.patch.object(ft, "stitch", wraps=ft.stitch) as stitched, \
                mock.patch.object(api, "transcribe_segments",
                                  return_value=[(0.2, 0.4, "word")]):
            worker._work(wav, True, False)
        self.assertEqual([(call.args[2], call.kwargs.get("reach"))
                          for call in stitched.call_args_list],
                         [(0.0, None), (1.0, 2.0), (2.0, 3.0), (3.0, 4.0)])

    def test_the_last_chunk_keeps_a_cue_put_late_since_nothing_hears_it_again(self):
        wav = make_wav(self.path("short.wav"), silence(2))
        worker = ft.FileTranscriber(self.config(transcribe_provider="local"))
        done = []
        worker.finished.connect(lambda text, segments: done.append(segments))
        answer = [(0.2, 0.4, "word"), (3.5, 4.0, "late last words")]
        with mock.patch.object(ft, "_to_wav", return_value=wav), \
                mock.patch.object(ft.shutil, "which", return_value="ffmpeg"), \
                mock.patch.object(api, "transcribe_segments", return_value=answer):
            worker._work(wav, True, False)
        self.assertEqual([text for _, _, text in done[0]], ["word", "late last words"])

    def test_a_hosted_chunk_says_how_long_it_is(self):
        wav = make_wav(self.path("long.wav"), silence(120))

        def encode(path, workdir, name, *args):
            size = ft.UPLOAD_LIMIT * 2 if name == "audio.mp3" else 1024
            out = os.path.join(workdir, name)
            with open(out, "wb") as fh:
                fh.write(b"\x00" * size)
            return out

        with mock.patch.object(ft, "_to_mp3", side_effect=encode):
            chunks = self.worker._chunks(wav, self.root, self.target("openrouter"), True)
        for (_, offset, seconds), following in zip(chunks, chunks[1:] + [None]):
            self.assertGreater(seconds, 0.0)
            if following is None:
                self.assertAlmostEqual(offset + seconds, 120.0, places=1)
            else:
                self.assertAlmostEqual(offset + seconds,
                                       following[1] + ft.OVERLAP_SECONDS, places=1)

    def test_a_long_local_file_is_streamed_in_bounded_chunks_with_offsets(self):
        wav = make_wav(self.path("long-local.wav"), silence(5))
        worker = ft.FileTranscriber(self.config(
            transcribe_provider="local", transcribe_prompt="Technical terms"))
        done = []
        seen = []
        worker.finished.connect(lambda text, segments: done.append((text, segments)))
        def transcribe(_target, path, **kwargs):
            self.assertEqual(kwargs["prompt"], "Technical terms")
            with contextlib.closing(wave.open(path, "rb")) as source:
                self.assertLessEqual(source.getnframes(), 2 * source.getframerate())
            seen.append(path)
            self.assertLessEqual(len([name for name in os.listdir(os.path.dirname(path))
                                      if name.startswith("chunk-")]), 1)
            return [(0.2, 0.4, "word")]
        with mock.patch.object(ft, "WAV_CHUNK_SECONDS", 2), \
                mock.patch.object(ft, "OVERLAP_SECONDS", 1), \
                mock.patch.object(ft, "_to_wav", return_value=wav), \
                mock.patch.object(ft.shutil, "which", return_value="ffmpeg"), \
                mock.patch.object(api, "transcribe_segments", side_effect=transcribe):
            worker._work(wav, True, False)
        self.assertEqual(len(seen), 4)
        self.assertEqual([round(start, 1) for start, _, _ in done[0][1]],
                         [0.2, 1.2, 2.2, 3.2])

    def test_cancellation_interrupts_a_chunk_while_it_is_written(self):
        wav = make_wav(self.path("long-local.wav"), silence(5))
        aborter = api.Aborter()
        checks = [0]
        original = aborter.check
        def check():
            checks[0] += 1
            if checks[0] == 2:
                aborter.abort()
            original()
        with mock.patch.object(aborter, "check", side_effect=check):
            with self.assertRaises(api.Aborted):
                next(ft.iter_wav_chunks(wav, self.root, 4, 0, aborter))
        self.assertEqual(checks[0], 2)

    def test_a_hosted_model_is_handed_one_mp3(self):
        with mock.patch.object(ft, "_to_mp3", side_effect=lambda p, d, name, *a:
                               make_wav(os.path.join(d, name), silence(1))):
            chunks = self.worker._chunks(self.wav, self.root,
                                         self.target("openrouter"), True)
        self.assertEqual(len(chunks), 1)
        self.assertTrue(chunks[0][0].endswith("audio.mp3"))

    def test_a_file_too_big_to_upload_is_cut_and_encoded_in_pieces(self):
        wav = make_wav(self.path("long.wav"), silence(120))

        def encode(path, workdir, name, *args):
            # The whole file is over the limit; the pieces are not.
            size = ft.UPLOAD_LIMIT * 2 if name == "audio.mp3" else 1024
            out = os.path.join(workdir, name)
            with open(out, "wb") as fh:
                fh.write(b"\x00" * size)
            return out

        with mock.patch.object(ft, "_to_mp3", side_effect=encode):
            chunks = self.worker._chunks(wav, self.root,
                                         self.target("openrouter"), True)
        self.assertGreater(len(chunks), 1)
        self.assertEqual(chunks[0][1], 0.0)
        for path, *_ in chunks:
            self.assertTrue(path.endswith(".mp3"))


class Transcriber(DikteTest):
    """The chain, with ffmpeg and both API calls faked."""

    def setUp(self):
        super().setUp()
        self.source = make_wav(self.path("input.wav"), tone(1.0))
        self.conf = self.config(openrouter_api_key="sk-or-test")

    def test_start_hands_the_thread_a_settings_snapshot(self):
        worker = ft.FileTranscriber(self.conf)
        with mock.patch.object(ft.threading, "Thread") as thread:
            worker.start(self.source, False, False)
        frozen = thread.call_args.kwargs["args"][3]
        self.conf["language"] = "en"
        self.assertIsNot(frozen, self.conf)
        self.assertNotEqual(frozen["language"], self.conf["language"])

    def run_chain(self, timestamps=False, cleanup=False, transcript="raw text",
                  segments=None, cleaned="clean text", fail=None):
        worker = ft.FileTranscriber(self.conf)
        done, failures, progress = [], [], []
        worker.finished.connect(lambda *args: done.append(args))
        worker.failed.connect(failures.append)
        worker.progress.connect(progress.append)

        def to_wav(path, workdir, aborter=None):
            return make_wav(self.path("converted.wav"), tone(1.0))

        with mock.patch.object(ft, "_to_wav", side_effect=to_wav), \
                mock.patch.object(ft, "_to_mp3",
                                  side_effect=lambda path, *a, **k: path), \
                mock.patch.object(ft.shutil, "which", return_value="/usr/bin/ffmpeg"), \
                mock.patch.object(api, "transcribe",
                                  side_effect=fail or (lambda *a, **k: transcript)), \
                mock.patch.object(api, "transcribe_segments",
                                  return_value=segments or [(0.0, 1.0, "raw text")]), \
                mock.patch.object(api, "cleanup", return_value=cleaned) as cleanup_call:
            # The chain is run here rather than through start(): its signals are
            # emitted from the worker thread, and a queued connection would need
            # an event loop to deliver them. This is the same code, one frame down.
            worker._work(self.source, timestamps, cleanup)
        return done, failures, progress, cleanup_call

    def test_plain_text_out(self):
        done, failures, _, _ = self.run_chain()
        self.assertEqual(failures, [])
        self.assertEqual(done[0][0], "raw text")

    def test_cleanup_replaces_the_text(self):
        done, _, _, _ = self.run_chain(cleanup=True)
        self.assertEqual(done[0][0], "clean text")

    def test_a_cleanup_that_changed_a_figure_leaves_the_text_as_heard(self):
        with mock.patch.object(ft.cleanup, "run", return_value="Fiyat 3,75 TL."), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ft.FileTranscriber(self.conf)._cleanup(
                "fiyat 3,60 TL", False, self.conf), "fiyat 3,60 TL")

    def test_cleanup_is_told_it_is_writing_subtitles(self):
        _, _, _, cleanup_call = self.run_chain(cleanup=True)
        prompt = cleanup_call.call_args.args[3]
        self.assertEqual(prompt, self.conf.cleanup_prompt(subtitles=True))

    def test_timestamps_come_back_as_segments_and_as_stamped_lines(self):
        done, _, _, _ = self.run_chain(
            timestamps=True, segments=[(0.0, 0.4, "one"), (0.5, 0.9, "two")])
        text, segments = done[0]
        self.assertEqual(text, "[00:00] one\n[00:00] two")
        self.assertEqual(len(segments), 2)

    def test_a_stand_in_model_says_so_once_before_the_chunks(self):
        """A --srt run needs the times, and where a provider keeps them to one
        model that model hears the file whatever the setting says. The note
        goes out on progress - which the command line turns into a stderr
        line - once per run, before the first chunk, not once per chunk."""
        self.conf["transcribe_provider"] = "openrouter"
        _, _, progress, _ = self.run_chain(timestamps=True)
        said = [line for line in progress if "whisper-1" in line]
        self.assertEqual(len(said), 1)
        self.assertIn("openai/gpt-4o-transcribe", said[0])
        self.assertLess(progress.index(said[0]),
                        progress.index("Transcribing…"))

    def test_a_file_goes_to_the_provider_meetings_and_files_are_set_to(self):
        self.conf["transcribe_provider"] = "groq"
        self.conf["meeting_transcribe_provider"] = "openrouter"
        sent = []

        def transcribe(target, *_args, **_kwargs):
            sent.append(target.provider)
            return [(0.0, 1.0, "x")]

        worker = ft.FileTranscriber(self.conf)
        with mock.patch.object(api, "transcribe_segments", side_effect=transcribe), \
                mock.patch.object(ft, "_to_wav", side_effect=lambda *a, **k: make_wav(
                    self.path("converted.wav"), tone(1.0))), \
                mock.patch.object(ft, "_to_mp3", side_effect=lambda path, *a, **k: path), \
                mock.patch.object(ft.shutil, "which", return_value="/usr/bin/ffmpeg"):
            worker._work(self.source, True, False)
        self.assertEqual(sent, ["openrouter"])

    def test_a_plain_run_says_nothing_even_where_the_model_would_differ(self):
        """Without the times there is no swap: the chosen model hears it."""
        self.conf["transcribe_provider"] = "openrouter"
        _, _, progress, _ = self.run_chain(timestamps=False)
        self.assertFalse([line for line in progress if "whisper-1" in line])

    def test_a_provider_whose_models_all_give_times_says_nothing(self):
        self.conf["transcribe_provider"] = "groq"
        _, _, progress, _ = self.run_chain(timestamps=True)
        self.assertFalse([line for line in progress
                          if "whisper-large-v3-turbo" in line])

    def test_no_ffmpeg_installed(self):
        worker = ft.FileTranscriber(self.conf)
        failures = []
        worker.failed.connect(failures.append)
        with mock.patch.object(ft.shutil, "which", return_value=None):
            worker._work(self.source, False, False)
        self.assertIn("ffmpeg", failures[0])

    def test_a_failure_nobody_foresaw_still_ends_the_run(self):
        """A reply whose "text" is a number raises AttributeError out of the
        reader, and nothing caught it: the thread died in silence, the
        window's buttons stayed disabled, and `dikte transcribe` waited
        for good. The dictation and the meeting both end on every kind."""
        def odd(*args, **kwargs):
            raise AttributeError("'int' object has no attribute 'strip'")
        done, failures, _, _ = self.run_chain(fail=odd)
        self.assertEqual(done, [])
        self.assertEqual(len(failures), 1)
        self.assertIn("strip", failures[0])

    def test_an_api_failure_is_reported_rather_than_raised(self):
        def boom(*args, **kwargs):
            raise api.ApiError("OpenAI rejected the API key")
        _, failures, _, _ = self.run_chain(fail=boom)
        self.assertIn("rejected", failures[0])

    def test_empty_text_is_not_sent_to_cleanup(self):
        _, _, _, cleanup_call = self.run_chain(cleanup=True, transcript="")
        cleanup_call.assert_not_called()

    def test_a_stopped_run_is_not_a_failure(self):
        def stopped(*args, **kwargs):
            raise api.Aborted
        done, failures, progress, _ = self.run_chain(fail=stopped)
        self.assertEqual(failures, [])
        self.assertEqual(done, [])
        self.assertEqual(progress[-1], "Stopped.")

    def test_the_request_is_handed_the_stop_to_watch(self):
        worker = ft.FileTranscriber(self.conf)
        with mock.patch.object(ft, "_to_wav", side_effect=lambda *a: self.source), \
                mock.patch.object(ft, "_to_mp3",
                                  side_effect=lambda path, *a, **k: path), \
                mock.patch.object(ft.shutil, "which", return_value="/usr/bin/ffmpeg"), \
                mock.patch.object(api, "transcribe", return_value="text") as call:
            worker._work(self.source, False, False)
        self.assertIs(call.call_args.kwargs["aborter"], worker._abort)

    def test_stopping_a_local_run_aborts_only_its_own_request(self):
        """The server may also be serving dictation from a different job."""
        worker = ft.FileTranscriber(self.conf)
        worker._local = mock.Mock()
        worker.stop()
        self.assertTrue(worker._abort.aborted)
        worker._local.stop.assert_not_called()

    def test_a_run_that_is_over_leaves_the_model_alone(self):
        worker = ft.FileTranscriber(self.conf)
        worker.stop()
        self.assertTrue(worker._abort.aborted)

    def test_a_second_start_while_one_is_running_is_ignored(self):
        worker = ft.FileTranscriber(self.conf)
        worker._thread = mock.Mock(is_alive=lambda: True)
        self.assertTrue(worker.busy)
        worker.start(self.source, False, False)
        self.assertTrue(worker.busy)


if __name__ == "__main__":
    unittest.main()
