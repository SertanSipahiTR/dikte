"""A two-channel recording turned into minutes.

Attribution is settled by the channels rather than guessed, so the tests care
about what happens at the seams: the microphone picking the other side up
through the speakers, two people talking over each other, and a run that died
after the transcription and must not pay for it twice.
"""

import array
import contextlib
import getpass
import io
import os
import pathlib
import subprocess
import sys
import threading
import unittest
import wave
from unittest import mock

import api
import cleanup
import config as cfg
import filetranscribe as ft
import i18n
import meeting
import vad
from tests.support import (
    DikteTest,
    linux_only,
    make_wav,
    restricting_for_real,
    silence,
    speech,
    stereo,
    tone,
    windows_only,
)
from tests.test_config import acl_entries


def seg(start, end, text, speaker):
    return (start, end, text, speaker)


def heard_segments(path, speech_floor=1000, loud_floor=8000, bridge=64):
    """What a model would report for this file: one (start, end, text) per
    stretch of tone, the times read off the audio itself.

    The tests that pin the clock need a transcription that cannot answer
    with times it was taught: the samples are the only clock this fake
    knows. A tone dips under the floor for a sample or two at every zero
    crossing, so short dips are bridged rather than cut apart, and the
    text says how loud the stretch peaked - the fake's way of telling the
    local speech from the mic's quiet copy of the speakers.
    """
    with contextlib.closing(wave.open(path, "rb")) as src:
        rate = src.getframerate()
        samples = array.array("h")
        samples.frombytes(src.readframes(src.getnframes()))
    samples.append(0)
    out, start, peak, quiet = [], None, 0, 0
    for index, value in enumerate(samples):
        if abs(value) >= speech_floor:
            start = index if start is None else start
            peak = max(peak, abs(value))
            quiet = 0
        elif start is not None:
            quiet += 1
            if quiet > bridge:
                out.append((start / rate, (index - quiet + 1) / rate,
                            "loud" if peak >= loud_floor else "faint"))
                start, peak, quiet = None, 0, 0
    return out


class SplitChannels(DikteTest):
    def stereo_file(self, left, right, name="meeting.wav"):
        return make_wav(self.path(name), stereo(left, right), channels=2)

    def test_the_two_sides_come_out_as_separate_files(self):
        path = self.stereo_file(tone(1.0, amplitude=16000), silence(1.0))
        mine, theirs = meeting.split_channels(path, self.root)
        for side in (mine, theirs):
            with contextlib.closing(wave.open(side, "rb")) as wav:
                self.assertEqual(wav.getnchannels(), 1)
                self.assertEqual(wav.getnframes(), 16000)

    def test_the_left_channel_is_mine(self):
        path = self.stereo_file(tone(1.0, amplitude=16000), silence(1.0))
        mine, theirs = meeting.split_channels(path, self.root)
        self.assertGreater(max(meeting.rms_series(mine)), 0.1)
        self.assertEqual(max(meeting.rms_series(theirs)), 0.0)

    def test_a_recording_longer_than_the_read_block(self):
        path = self.stereo_file(tone(3.0), silence(3.0))
        mine, _ = meeting.split_channels(path, self.root)
        with contextlib.closing(wave.open(mine, "rb")) as wav:
            self.assertEqual(wav.getnframes(), 3 * 16000)

    def test_a_dictation_is_not_a_meeting(self):
        path = make_wav(self.path("mono.wav"), silence(1.0))
        with self.assertRaises(api.ApiError):
            meeting.split_channels(path, self.root)


class RmsSeries(DikteTest):
    def test_silence_reads_as_nothing(self):
        path = make_wav(self.path("quiet.wav"), silence(1.0))
        self.assertEqual(set(meeting.rms_series(path)), {0.0})

    def test_a_block_per_level_frame(self):
        path = make_wav(self.path("clip.wav"), silence(1.0))
        self.assertEqual(len(meeting.rms_series(path)),
                         -(-16000 // meeting.LEVEL_FRAMES))

    def test_a_loud_recording_reads_above_zero(self):
        path = make_wav(self.path("loud.wav"), tone(1.0, amplitude=16000))
        self.assertGreater(max(meeting.rms_series(path)), 0.1)

    def test_the_rate_is_read_off_the_file(self):
        path = make_wav(self.path("clip.wav"), silence(0.1), rate=8000)
        self.assertEqual(meeting.wav_rate(path), 8000)


class MergeTurns(unittest.TestCase):
    def test_one_timeline_out_of_two_channels(self):
        turns = meeting.merge_turns([
            seg(5.0, 6.0, "and you?", "theirs"),
            seg(0.0, 1.0, "hello", "mine"),
        ])
        self.assertEqual([(start, speaker) for start, speaker, _ in turns],
                         [(0.0, "mine"), (5.0, "theirs")])

    def test_one_person_carrying_on_stays_one_turn(self):
        turns = meeting.merge_turns([
            seg(0.0, 1.0, "hello", "mine"),
            seg(1.2, 2.0, "how are you", "mine"),
        ])
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0][2], "hello how are you")

    def test_a_long_pause_starts_a_new_line(self):
        turns = meeting.merge_turns([
            seg(0.0, 1.0, "hello", "mine"),
            seg(20.0, 21.0, "still there?", "mine"),
        ])
        self.assertEqual(len(turns), 2)

    def test_the_gap_is_measured_from_the_end_of_the_last_words(self):
        turns = meeting.merge_turns([
            seg(0.0, 10.0, "a long sentence", "mine"),
            seg(15.0, 16.0, "and another", "mine"),
        ])
        self.assertEqual(len(turns), 1)

    def test_the_speaker_changing_always_starts_a_new_turn(self):
        turns = meeting.merge_turns([
            seg(0.0, 1.0, "hello", "mine"),
            seg(1.1, 2.0, "hi", "theirs"),
        ])
        self.assertEqual(len(turns), 2)

    def test_my_microphone_hearing_them_through_the_speakers_is_dropped(self):
        turns = meeting.merge_turns([
            seg(0.0, 2.0, "we should ship it on Friday", "theirs"),
            seg(0.1, 2.0, "we should ship it on friday", "mine"),
        ])
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0][1], "theirs")

    def test_talking_over_each_other_is_not_an_echo(self):
        turns = meeting.merge_turns([
            seg(0.0, 2.0, "we should ship it on Friday", "theirs"),
            seg(0.1, 2.0, "no, next week is better", "mine"),
        ])
        self.assertEqual(len(turns), 2)

    def test_the_same_sentence_said_later_is_not_an_echo(self):
        turns = meeting.merge_turns([
            seg(0.0, 2.0, "ship it on Friday", "theirs"),
            seg(30.0, 32.0, "ship it on Friday", "mine"),
        ])
        self.assertEqual(len(turns), 2)

    def test_a_side_that_transcribed_to_nothing_is_dropped(self):
        turns = meeting.merge_turns([
            seg(0.0, 1.0, "...", "mine"),
            seg(2.0, 3.0, "hello", "theirs"),
        ])
        self.assertEqual(len(turns), 1)

    def test_nothing_was_said_at_all(self):
        self.assertEqual(meeting.merge_turns([]), [])

    def test_my_echo_of_any_one_of_them_is_dropped(self):
        """With the far side told apart, every voice on it is still the far
        side: the microphone's copy of the second of them is an echo too."""
        turns = meeting.merge_turns([
            seg(0.0, 2.0, "good morning all", "theirs:1"),
            seg(3.0, 5.0, "we should ship it on Friday", "theirs:2"),
            seg(3.1, 5.0, "we should ship it on friday", "mine"),
        ])
        self.assertEqual([speaker for _, speaker, _ in turns], ["theirs:1", "theirs:2"])

    def test_two_of_them_in_a_row_are_two_turns(self):
        turns = meeting.merge_turns([
            seg(0.0, 1.0, "hello", "theirs:1"),
            seg(1.1, 2.0, "hi", "theirs:2"),
        ])
        self.assertEqual(len(turns), 2)


class RenderTurns(unittest.TestCase):
    def test_a_stamp_and_a_name_per_line(self):
        text = meeting.render_turns(
            [(0.0, "mine", "hello"), (65.0, "theirs", " hi ")], "Yusuf", "Ayşe")
        self.assertEqual(text, "[00:00] Yusuf: hello\n[01:05] Ayşe: hi")

    def test_a_voice_told_apart_on_the_far_side_carries_its_number(self):
        text = meeting.render_turns(
            [(0.0, "mine", "hello"), (2.0, "theirs:1", "hi"), (4.0, "theirs:2", "yo")],
            "Ben", "Karşı taraf")
        self.assertEqual(text, "[00:00] Ben: hello\n[00:02] Karşı taraf 1: hi\n"
                               "[00:04] Karşı taraf 2: yo")

    def test_nothing_to_render(self):
        self.assertEqual(meeting.render_turns([], "Me", "Them"), "")


class Document(DikteTest):
    def test_a_heading_becomes_the_title(self):
        self.assertEqual(meeting.split_title("# Kickoff\n\nWe agreed."),
                         ("Kickoff", "We agreed."))

    def test_minutes_that_open_with_prose_have_no_title(self):
        self.assertEqual(meeting.split_title("We agreed to ship."),
                         ("", "We agreed to ship."))

    def test_nothing_written(self):
        self.assertEqual(meeting.split_title(""), ("", ""))
        self.assertEqual(meeting.split_title(None), ("", ""))

    def test_the_document_carries_the_title_the_date_and_the_length(self):
        text = meeting.build_document("Kickoff", "2026-08-01 10:00", 3900,
                                      "We agreed.", "[00:00] Me: hello")
        self.assertTrue(text.startswith("# Kickoff"))
        self.assertIn("2026-08-01 10:00", text)
        self.assertIn("1 h 5 min", text)

    def test_the_transcript_can_be_read_back_out(self):
        transcript = "[00:00] Me: hello\n[00:05] Other side: hi"
        text = meeting.build_document("Kickoff", "now", 60, "We agreed.", transcript)
        self.assertEqual(meeting.read_transcript(text), transcript)

    def test_a_document_with_no_minutes_yet_still_gives_its_transcript_back(self):
        transcript = "[00:00] Me: hello"
        text = meeting.build_document("Kickoff", "now", 60, "", transcript)
        self.assertEqual(meeting.read_transcript(text), transcript)

    def test_a_document_written_by_something_else(self):
        self.assertEqual(meeting.read_transcript("# Notes\n\nJust prose."), "")

    def test_the_marker_is_a_comment_so_it_never_renders(self):
        self.assertTrue(meeting.TRANSCRIPT_MARKER.startswith("<!--"))

    def test_recording_gaps_are_prominent_but_never_part_of_the_transcript(self):
        transcript = "[00:00] Me: hello"
        notice = meeting.recording_notice({"recording_issues": [{
            "channel": "system", "start": 65.0, "end": 70.0,
            "reason": "device changed",
        }]})
        text = meeting.build_document("Kickoff", "now", 120, "Agreed.",
                                      transcript, notice)
        self.assertIn("> **Recording gaps**", text)
        self.assertIn("System audio: 01:05 - 01:10 (device changed)", text)
        self.assertLess(text.index("Recording gaps"), text.index("Agreed."))
        self.assertEqual(meeting.read_transcript(text), transcript)

    def test_an_open_gap_and_terminal_error_are_explained(self):
        notice = meeting.recording_notice({
            "recording_error": "capture stopped",
            "recording_issues": [{"channel": "microphone", "start": 3,
                                  "end": None, "reason": "device lost"}],
        })
        self.assertTrue(notice.startswith("Recording interrupted"))
        self.assertIn("Recording stopped: capture stopped", notice)
        self.assertIn("Microphone: 00:03 - end of recording", notice)

    def test_unrecognised_issue_metadata_still_warns_without_breaking_the_view(self):
        for issues in ({"future": True}, [None], [
                {"channel": [], "start": "bad", "end": float("inf")}]):
            with self.subTest(issues=issues):
                notice = meeting.recording_notice({"recording_issues": issues})
                self.assertIn("Some audio is missing.", notice)
        self.assertEqual(meeting.recording_notice({}), "")

    def test_diagnostics_cannot_be_mistaken_for_the_transcript_marker(self):
        transcript = "[00:00] Me: hello"
        notice = meeting.recording_notice({"recording_error": meeting.TRANSCRIPT_MARKER})
        text = meeting.build_document("Kickoff", "now", 60, "", transcript, notice)
        self.assertEqual(meeting.read_transcript(text), transcript)

    def test_the_length_reads_as_minutes_under_an_hour(self):
        self.assertEqual(meeting.length_label(0), "0 min")
        self.assertEqual(meeting.length_label(3540), "59 min")

    def test_the_length_reads_as_hours_past_one(self):
        self.assertEqual(meeting.length_label(3600), "1 h 0 min")
        self.assertEqual(meeting.length_label(7325), "2 h 2 min")

    def test_the_length_is_translated(self):
        self.write_config({"ui_language": "tr"})
        cfg.Config()
        self.assertIn("dk", meeting.length_label(600))


class Entry(DikteTest):
    def test_the_stem_is_a_sortable_timestamp(self):
        base = meeting.new_base()
        self.addCleanup(meeting.release_base, base)
        self.assertEqual(len(base), 15)
        self.assertEqual(base[8], "-")

    def test_a_fresh_row_reads_its_date_back_out_of_the_stem(self):
        entry = meeting.new_entry("20260801-143000", 125.44)
        self.assertEqual(entry["base"], "20260801-143000")
        self.assertEqual(entry["ts"], "2026-08-01 14:30")
        self.assertEqual(entry["duration"], 125.4)
        self.assertEqual(entry["status"], "recorded")

    def test_a_second_meeting_in_the_same_second_gets_a_new_name(self):
        with mock.patch.object(meeting.time, "strftime", return_value="20260801-143000"):
            first = meeting.new_base()
            second = meeting.new_base()
        self.addCleanup(meeting.release_base, first)
        self.addCleanup(meeting.release_base, second)
        self.assertEqual((first, second),
                         ("20260801-143000", "20260801-143000-001"))
        self.assertTrue(cfg.meeting_claim_path(first).exists())
        self.assertTrue(cfg.meeting_claim_path(second).exists())
        self.assertFalse(cfg.meeting_paths(first)[1].exists())
        self.assertEqual(meeting.new_entry(second, 1)["ts"], "2026-08-01 14:30")

    def test_existing_document_temp_file_and_index_are_never_reused(self):
        stamp = "20260801-143000"
        cfg.make_private_dir(cfg.MEETINGS_DIR)
        cfg.meeting_paths(stamp)[0].write_text("old document")
        cfg.meeting_paths(stamp + "-001")[0].with_suffix(".md.tmp").touch()
        cfg.save_meeting(meeting.new_entry(stamp + "-002", 1))
        with mock.patch.object(meeting.time, "strftime", return_value=stamp):
            base = meeting.new_base()
        self.addCleanup(meeting.release_base, base)
        self.assertEqual(base, stamp + "-003")
        self.assertEqual(cfg.meeting_paths(stamp)[0].read_text(), "old document")

    def test_concurrent_allocations_are_distinct(self):
        names = []
        barrier = threading.Barrier(8)
        def reserve():
            barrier.wait()
            names.append(meeting.new_base())
        with mock.patch.object(meeting.time, "strftime", return_value="20260801-143000"):
            threads = [threading.Thread(target=reserve) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
        self.assertEqual(len(set(names)), 8)
        self.assertEqual(len(names), 8)
        for base in names:
            self.addCleanup(meeting.release_base, base)

    def test_release_discards_only_an_unused_reservation(self):
        base = meeting.new_base()
        wav = cfg.meeting_paths(base)[1]
        meeting.release_base(base)
        self.assertFalse(wav.exists())
        self.assertFalse(cfg.meeting_claim_path(base).exists())
        wav.write_bytes(b"RIFF")
        meeting.release_base(base)
        self.assertEqual(wav.read_bytes(), b"RIFF")

    def test_release_still_closes_claim_if_records_lock_is_inaccessible(self):
        base = meeting.new_base()
        with mock.patch.object(cfg, "_process_files_lock",
                               side_effect=OSError("disk unavailable")):
            meeting.release_base(base)
        self.assertFalse(cfg.meeting_claim_path(base).exists())

    def test_discovery_leaves_a_live_recorders_valid_temp_alone(self):
        base = meeting.new_base()
        self.addCleanup(meeting.release_base, base)
        tmp = cfg.meeting_paths(base)[1].with_suffix(".wav.tmp")
        make_wav(tmp, stereo(speech(1), speech(1)), channels=2)
        self.addCleanup(tmp.unlink, missing_ok=True)
        self.assertEqual(cfg.read_meetings(), [])
        self.assertTrue(tmp.exists())
        self.assertFalse(cfg.meeting_paths(base)[1].exists())
        self.assertTrue(cfg.meeting_claim_busy(base))

    def test_discovery_waits_for_final_recording_metadata_before_offering_audio(self):
        base = meeting.new_base()
        self.addCleanup(meeting.release_base, base)
        wav_path = cfg.meeting_paths(base)[1]
        make_wav(wav_path, stereo(speech(1), speech(1)), channels=2)
        self.assertEqual(cfg.read_meetings(), [])
        entry = meeting.new_entry(base, 1)
        entry["recording_issues"] = [
            {"channel": "microphone", "start": 0.2, "end": 0.5,
             "reason": "device changed"}]
        cfg.save_meeting(entry)
        self.assertEqual(cfg.read_meetings(), [entry])
        meeting.release_base(base)
        self.assertEqual(cfg.read_meetings(), [entry])

    def test_discovery_finds_a_final_recording_after_its_claim_is_released(self):
        base = meeting.new_base()
        self.addCleanup(meeting.release_base, base)
        wav_path = cfg.meeting_paths(base)[1]
        make_wav(wav_path, stereo(speech(1), speech(1)), channels=2)
        self.assertEqual(cfg.read_meetings(), [])
        meeting.release_base(base)
        rows = cfg.read_meetings()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["base"], base)

    def test_discovery_promotes_a_finished_temp_after_recorder_crash(self):
        script = """
import pathlib, sys, wave
import config as cfg
import meeting
cfg.DATA_DIR = pathlib.Path(sys.argv[1])
cfg.MEETINGS_DIR = pathlib.Path(sys.argv[2])
cfg.MEETINGS_FILE = cfg.DATA_DIR / 'meetings.jsonl'
cfg._restrict_windows = lambda path: None
base = meeting.new_base()
tmp = cfg.meeting_paths(base)[1].with_suffix('.wav.tmp')
with wave.open(str(tmp), 'wb') as wav:
    wav.setnchannels(2)
    wav.setsampwidth(2)
    wav.setframerate(16000)
    wav.writeframes(b'\\0' * 64000)
print(base)
"""
        result = subprocess.run(
            [sys.executable, "-c", script, str(cfg.DATA_DIR),
             str(cfg.MEETINGS_DIR)],
            cwd=pathlib.Path(__file__).parents[1], capture_output=True,
            text=True, check=True, timeout=10)
        base = result.stdout.strip()
        final = cfg.meeting_paths(base)[1]
        self.assertFalse(final.exists())
        self.assertTrue(final.with_suffix(".wav.tmp").exists())
        rows = cfg.read_meetings()
        self.assertEqual([row["base"] for row in rows], [base])
        self.assertTrue(final.exists())
        self.assertFalse(final.with_suffix(".wav.tmp").exists())

    def test_failed_final_rename_can_recover_without_restart(self):
        base = meeting.new_base()
        final = cfg.meeting_paths(base)[1]
        tmp = final.with_suffix(".wav.tmp")
        make_wav(tmp, stereo(speech(1), speech(1)), channels=2)
        # The recorder is settled but its rename lost to a transient scanner.
        meeting.release_base(base)
        self.assertFalse(cfg.meeting_claim_busy(base))
        self.assertEqual([row["base"] for row in cfg.read_meetings()], [base])
        self.assertTrue(final.exists())


class StreamingMeetingChunks(DikteTest):
    def test_run_hands_the_thread_a_settings_snapshot(self):
        conf = self.config()
        worker = meeting.MeetingPipeline(conf)
        with mock.patch.object(meeting.threading, "Thread") as thread:
            self.assertTrue(worker.run(meeting.new_entry("test", 1)))
        frozen = thread.call_args.kwargs["args"][1]
        conf["language"] = "en"
        self.assertIsNot(frozen, conf)
        self.assertNotEqual(frozen["language"], conf["language"])

    def test_a_meeting_on_a_server_of_one_s_own_goes_in_shorter_chunks(self):
        """Ten minutes a chunk is more than a tunnel in front of a slow model
        waits for; a meeting on a custom server is cut to its shorter length."""
        source = pathlib.Path(make_wav(self.path("meeting.wav"),
                             stereo(speech(5), speech(5)), channels=2))
        workdir = self.path("work")
        workdir.mkdir()
        worker = meeting.MeetingPipeline(self.config(
            skip_silent=False, transcribe_provider="custom",
            custom_base_url="https://stt.example/v1",
            custom_transcribe_model="Systran/faster-whisper-large-v3"))
        lengths = []

        def transcribe(_target, path, **_kwargs):
            with contextlib.closing(wave.open(path, "rb")) as wav:
                lengths.append(wav.getnframes() / wav.getframerate())
            return [(0.2, 0.4, "hello")]

        with mock.patch.object(ft, "CUSTOM_CHUNK_SECONDS", 2), \
                mock.patch.object(api, "transcribe_segments", side_effect=transcribe):
            worker._transcribe(str(source), str(workdir))
        self.assertGreater(len(lengths), 2)
        self.assertLessEqual(max(lengths), 2)

    def test_a_cue_past_a_chunk_s_end_is_not_in_the_transcript(self):
        """A model wrote a cue after the end of what it was sent. Left in, the
        next chunk gave way to it and lost what it had heard there."""
        def transcript(answer, name):
            source = pathlib.Path(make_wav(self.path(f"{name}.wav"),
                                 stereo(speech(5), speech(5)), channels=2))
            workdir = self.path(name)
            workdir.mkdir()
            worker = meeting.MeetingPipeline(self.config(
                skip_silent=False, transcribe_provider="custom",
                custom_base_url="https://stt.example/v1"))
            with mock.patch.object(ft, "CUSTOM_CHUNK_SECONDS", 2), \
                    mock.patch.object(api, "transcribe_segments", return_value=answer):
                return worker._transcribe(str(source), str(workdir))

        clean = transcript([(0.2, 0.4, "hello")], "clean")
        haunted = transcript([(0.2, 0.4, "hello"), (3.2, 3.6, "ghost")], "haunted")
        self.assertGreater(clean.count("hello"), 2)
        self.assertEqual(haunted.count("hello"), clean.count("hello"))
        # Only the last chunk of each side keeps it: nothing hears that part again.
        self.assertLessEqual(haunted.count("ghost"), 2)

    def test_each_chunk_is_stitched_knowing_where_the_one_before_ended(self):
        """Only a last cue that reached that far can have had a word halved."""
        source = pathlib.Path(make_wav(self.path("meeting.wav"),
                             stereo(speech(5), speech(5)), channels=2))
        workdir = self.path("work")
        workdir.mkdir()
        worker = meeting.MeetingPipeline(self.config(
            skip_silent=False, transcribe_provider="custom",
            custom_base_url="https://stt.example/v1"))
        with mock.patch.object(ft, "CUSTOM_CHUNK_SECONDS", 2), \
                mock.patch.object(ft, "stitch", wraps=ft.stitch) as stitched, \
                mock.patch.object(api, "transcribe_segments",
                                  return_value=[(0.2, 0.4, "hello")]):
            worker._transcribe(str(source), str(workdir))
        side = [(call.args[2], call.kwargs.get("reach"))
                for call in stitched.call_args_list][:4]
        self.assertEqual(side, [(0.0, None), (1.0, 2.0), (2.0, 3.0), (3.0, 4.0)])

    def test_trimmed_times_go_back_knowing_the_quiet_each_piece_kept(self):
        source = pathlib.Path(make_wav(self.path("meeting.wav"),
                             stereo(speech(5), speech(5)), channels=2))
        workdir = self.path("work")
        workdir.mkdir()
        worker = meeting.MeetingPipeline(self.config(meeting_echo_gate=False))
        kept = [ft.Kept(0.0, 0.0, 1.0)]
        with mock.patch.object(worker, "_silent", return_value=False), \
                mock.patch.object(worker, "_trimmed", side_effect=lambda path, *a:
                                  (path, kept)), \
                mock.patch.object(ft, "restore_times", wraps=ft.restore_times) as restore, \
                mock.patch.object(api, "transcribe_segments",
                                  return_value=[(0.2, 0.4, "hello")]):
            worker._transcribe(str(source), str(workdir))
        self.assertTrue(restore.call_args_list)
        for call in restore.call_args_list:
            self.assertEqual(call.kwargs.get("pad"), vad.SPAN_PAD)

    def test_a_meeting_goes_to_the_provider_meetings_are_set_to(self):
        """Dictation on a server at home, meetings on ElevenLabs."""
        source = pathlib.Path(make_wav(self.path("meeting.wav"),
                             stereo(speech(5), speech(5)), channels=2))
        workdir = self.path("work")
        workdir.mkdir()
        worker = meeting.MeetingPipeline(self.config(
            skip_silent=False, transcribe_provider="custom",
            custom_base_url="https://stt.example/v1",
            meeting_transcribe_provider="elevenlabs", elevenlabs_api_key="sk_e"))
        sent = []

        def transcribe(target, _path, **_kwargs):
            sent.append(target.provider)
            return [(0.2, 0.4, "hello")]

        def speakers(target, _path, **_kwargs):
            sent.append(target.provider)
            return [(0.2, 0.4, "hello", "speaker_0")]

        with mock.patch.object(ft, "_to_mp3", side_effect=lambda path, *a, **k: path), \
                mock.patch.object(api, "transcribe_segments", side_effect=transcribe), \
                mock.patch.object(api, "transcribe_speakers", side_effect=speakers):
            worker._transcribe(str(source), str(workdir))
        self.assertTrue(sent)
        self.assertEqual(set(sent), {"elevenlabs"})

    def test_only_one_chunk_per_channel_exists_during_transcription(self):
        source = pathlib.Path(make_wav(self.path("meeting.wav"),
                             stereo(speech(5), speech(5)), channels=2))
        workdir = self.path("work")
        workdir.mkdir()
        worker = meeting.MeetingPipeline(self.config(skip_silent=False))
        heard = []
        peak = [0]
        def transcribe(_target, path, **_kwargs):
            with contextlib.closing(wave.open(path, "rb")) as wav:
                self.assertLessEqual(wav.getnframes(), 2 * wav.getframerate())
            chunk_dir = os.path.dirname(path)
            self.assertLessEqual(len([p for p in os.listdir(chunk_dir)
                                      if p.startswith("chunk-")]), 1)
            peak[0] = max(peak[0], source.stat().st_size + sum(
                item.stat().st_size for item in workdir.rglob("*.wav")))
            heard.append(path)
            return [(0.2, 0.4, "hello")]
        with mock.patch.object(ft, "WAV_CHUNK_SECONDS", 2), \
                mock.patch.object(api, "transcribe_segments", side_effect=transcribe):
            text = worker._transcribe(str(source), str(workdir))
        self.assertEqual(len(heard), 8)
        self.assertIn("hello", text)
        self.assertEqual(list(workdir.rglob("*.wav")), [])
        self.assertLess(peak[0], source.stat().st_size * 2.5)


MINUTES_TR = """## Özet
Bütçe & vade konuşuldu.
İkinci paragraf.

## Kararlar
- **Fiyat** 3,60 TL olacak

## Aksiyonlar
- **Ali**: teklifi gönderir, cuma
- **Atanmamış**: <rapor>

## Açık sorular
- Vade kaç gün?

## Öne çıkan anlar
- [01:00] fiyat konuşuldu"""


class TheMinutesAsAMail(DikteTest):
    """What goes to the people who were there: the summary, the decisions
    and the actions. The transcript and the timestamps stay in Dikte."""

    def document(self, minutes=MINUTES_TR):
        return meeting.build_document("Bütçe toplantısı", "2026-11-05 10:00", 600,
                                      minutes, "[00:00] Ben: merhaba")

    def entry(self, **fields):
        return {**meeting.new_entry("20261105-100000", 600), "status": "done",
                "title": "Bütçe toplantısı", **fields}

    def test_the_invitees_the_subject_and_the_three_sections(self):
        to, subject, html = meeting.mail_draft(
            self.entry(subject="Q4 Bütçe", participants="Ali Veli\nAyşe\n"),
            self.document())
        self.assertEqual(to, ["Ali Veli", "Ayşe"])
        self.assertEqual(subject, "Q4 Bütçe")
        for part in ("<b>Özet</b>", "Bütçe &amp; vade konuşuldu.", "<b>Kararlar</b>",
                     "<li><b>Fiyat</b> 3,60 TL olacak</li>", "<b>Aksiyonlar</b>",
                     "<li><b>Ali</b>: teklifi gönderir, cuma</li>", "&lt;rapor&gt;"):
            self.assertIn(part, html)
        for left_out in ("Vade kaç gün", "[01:00]", "merhaba", "Transkript",
                         "2026-11-05 10:00", "# "):
            self.assertNotIn(left_out, html)

    def test_english_minutes_too(self):
        minutes = ("## Summary\nWe met.\n\n## Decisions\n- Ship it\n\n## Action items\n"
                   "- **Me**: write it\n\n## Notable moments\n- [00:10] start")
        _, subject, html = meeting.mail_draft(self.entry(), self.document(minutes))
        self.assertEqual(subject, "Bütçe toplantısı")
        self.assertIn("<li>Ship it</li>", html)
        self.assertNotIn("[00:10]", html)

    def test_minutes_written_their_own_way_go_whole(self):
        _, _, html = meeting.mail_draft(self.entry(), self.document("Notlar\n- bir\n- iki"))
        self.assertIn("<li>bir</li>", html)
        self.assertIn("Notlar", html)

    def test_minutes_that_begin_with_a_quote_or_italics_keep_that_line(self):
        """Only what build_document writes before the minutes is left out:
        a first line quoted or in italics is the minutes' own, and was lost
        (found in review)."""
        for first in ("> Ali: 'bu çeyrek kapanmaz'", "*Not: ses kısmen eksik.*",
                      "* Bütçe **onaylandı**", "> **Önemli:** bütçe onaylandı"):
            for notice in ("", "Recording gaps\nSome audio is missing.\n"
                               "System audio: 00:30 - 00:35"):
                with self.subTest(first=first, notice=bool(notice)):
                    minutes = f"{first}\nGövde."
                    document = meeting.build_document(
                        "Bütçe", "2026-11-05 10:00", 600, minutes,
                        "[00:00] Ben: x", notice)
                    self.assertEqual(meeting.read_minutes(document), minutes)

    def test_a_meeting_with_no_minutes_has_no_mail(self):
        self.assertIsNone(meeting.mail_draft(self.entry(status="transcribed"),
                                             self.document("")))

    def test_headings_worded_another_way_keep_the_actions(self):
        """The prompts say to write in the transcript's language, so an
        English meeting under a Turkish window has headings neither list
        names; what stays in Dikte is left out, everything else goes."""
        for heading in ("## Actions", "## Action Points", "## Aksiyon maddeleri",
                        "## Aksiyonlar:", "## **Aksiyonlar**", "### Aksiyonlar",
                        "**Aksiyonlar**"):
            with self.subTest(heading=heading):
                minutes = (f"## Özet\nKonuşuldu.\n\n{heading}\n- Ali rapor yazar\n\n"
                           "## Open Questions\n- Vade?\n\n### Öne çıkan anlar\n"
                           "- [00:10] başlangıç")
                _, _, html = meeting.mail_draft(self.entry(), self.document(minutes))
                self.assertIn("Ali rapor yazar", html)
                self.assertIn("Konuşuldu.", html)
                self.assertNotIn("Vade?", html)
                self.assertNotIn("[00:10]", html)

    def test_a_summary_with_no_heading_goes_too(self):
        minutes = "Bütçe konuşuldu.\n\n## Kararlar\n- Fiyat 3,60\n\n## Açık sorular\n- Vade?"
        _, _, html = meeting.mail_draft(self.entry(), self.document(minutes))
        self.assertIn("Bütçe konuşuldu.", html)
        self.assertIn("Fiyat 3,60", html)
        self.assertNotIn("Vade?", html)

    def test_a_line_that_starts_with_a_figure_keeps_it(self):
        """"3. çeyrek" is not a numbered list item, and a figure must not
        drop out of a finance mail."""
        minutes = "## Özet\n3. çeyrekte satışlar %12 arttı.\n2027. yılın bütçesi onaylandı."
        _, _, html = meeting.mail_draft(self.entry(), self.document(minutes))
        self.assertIn("3. çeyrekte satışlar %12 arttı.", html)
        self.assertIn("2027. yılın bütçesi onaylandı.", html)


class WholeChannels(DikteTest):
    """Scribe takes a whole meeting in one request, so each channel goes up
    once, and the far side comes back told apart by voice.

    Every cut is a place a word can be lost and a voice renumbered, which a
    single request has neither of. What it has instead is one request that
    can fail for the whole channel, and that one falls back to the pieces.
    """

    def setUp(self):
        super().setUp()
        self.source = pathlib.Path(make_wav(self.path("meeting.wav"),
                                            stereo(speech(5), speech(5)), channels=2))
        self.workdir = self.path("work")
        self.workdir.mkdir()

    def worker(self, **settings):
        values = dict(skip_silent=False, meeting_transcribe_provider="elevenlabs",
                      elevenlabs_api_key="sk_e")
        values.update(settings)
        return meeting.MeetingPipeline(self.config(**values))

    @staticmethod
    def encode(wav, workdir, name, aborter=None):
        out = os.path.join(workdir, name)
        with open(wav, "rb") as src, open(out, "wb") as dst:
            dst.write(src.read())
        return out

    def side(self, path):
        """Whose channel a file sent is: "mine.wav", "mine/whole.mp3", or a
        chunk in "mine/"."""
        return ("mine" if os.path.relpath(path, self.workdir).startswith("mine")
                else "theirs")

    def run_meeting(self, worker=None, mine=None, theirs=None, chunked=None,
                    participants="", encode=None):
        """The transcript, and the two fakes. `mine` and `theirs` answer the
        whole channels, `chunked` the pieces either side falls back to; an
        exception among them is raised."""
        worker = worker or self.worker()
        mine = [(0.2, 0.4, "merhaba")] if mine is None else mine
        theirs = [(1.0, 1.5, "selam", "speaker_0")] if theirs is None else theirs
        chunked = chunked or {"mine": [(2.0, 2.5, "parça ben")],
                              "theirs": [(3.0, 3.5, "parça onlar")]}
        self.progress = []
        worker.progress.connect(lambda _base, message: self.progress.append(message))

        def answer(reply):
            if isinstance(reply, Exception):
                raise reply
            return reply

        def segments(_target, path, **_kwargs):
            return answer(mine if path.endswith(".mp3") else chunked[self.side(path)])

        def speakers(_target, path, **_kwargs):
            return answer(theirs)

        with mock.patch.object(ft, "_to_mp3", side_effect=encode or self.encode), \
                mock.patch.object(api, "transcribe_segments",
                                  side_effect=segments) as plain, \
                mock.patch.object(api, "transcribe_speakers",
                                  side_effect=speakers) as voices:
            text = worker._transcribe(str(self.source), str(self.workdir), participants)
        return text, plain, voices

    def test_each_channel_goes_up_once_as_mp3(self):
        text, plain, voices = self.run_meeting()
        self.assertEqual(plain.call_count, 1)
        self.assertEqual(voices.call_count, 1)
        self.assertEqual(self.side(plain.call_args.args[1]), "mine")
        self.assertEqual(self.side(voices.call_args.args[1]), "theirs")
        self.assertTrue(plain.call_args.args[1].endswith(".mp3"))
        self.assertTrue(voices.call_args.args[1].endswith(".mp3"))
        self.assertEqual(text, "[00:00] Me: merhaba\n[00:01] Other side: selam")
        self.assertEqual(list(self.workdir.rglob("*.mp3")), [])

    def test_the_far_side_is_numbered_in_the_order_it_is_heard(self):
        text, _, _ = self.run_meeting(theirs=[
            (1.0, 1.5, "selam", "speaker_1"), (2.0, 2.5, "nasılsın", "speaker_0"),
            (3.0, 3.5, "iyiyim", "speaker_1")])
        self.assertEqual(text.splitlines()[1:], [
            "[00:01] Other side 1: selam", "[00:02] Other side 2: nasılsın",
            "[00:03] Other side 1: iyiyim"])

    def test_my_own_channel_is_never_numbered(self):
        worker = self.worker()
        i18n.set_language("tr")
        text, _, _ = self.run_meeting(worker, theirs=[
            (1.0, 1.5, "selam", "speaker_0"), (2.0, 2.5, "nasılsın", "speaker_1")])
        self.assertEqual(text, "[00:00] Ben: merhaba\n[00:01] Karşı taraf 1: selam\n"
                               "[00:02] Karşı taraf 2: nasılsın")

    def test_one_voice_on_the_far_side_keeps_the_plain_name(self):
        text, _, _ = self.run_meeting(theirs=[
            (1.0, 1.5, "selam", "speaker_3"), (2.0, 2.5, "nasılsın", "speaker_3")])
        self.assertIn("Other side: selam", text)
        self.assertNotIn("Other side 1", text)

    def test_my_echo_of_any_far_voice_is_still_dropped(self):
        text, _, _ = self.run_meeting(
            mine=[(2.0, 3.0, "we should ship it on friday")],
            theirs=[(0.5, 1.0, "good morning", "speaker_0"),
                    (2.0, 3.0, "we should ship it on Friday", "speaker_1")])
        self.assertNotIn("Me:", text)
        self.assertIn("Other side 2: we should ship it on Friday", text)

    def test_what_each_side_sent_is_counted(self):
        self.run_meeting()
        self.assertEqual(cfg.usage_seconds(), 10.0)

    def test_the_pieces_a_side_fell_back_to_are_counted_once(self):
        """The whole request that failed was not answered, so not billed."""
        self.run_meeting(theirs=api.ApiError("HTTP 500: boom", 500))
        self.assertEqual(cfg.usage_seconds(), 10.0)

    def test_a_reached_cap_says_where_the_meeting_goes(self):
        worker = self.worker(custom_base_url="https://stt.example/v1",
                             elevenlabs_monthly_cap_minutes=1)
        cfg.add_usage("elevenlabs", 60)
        with mock.patch.object(worker, "_whole", return_value=[]) as whole, \
                mock.patch.object(worker, "_chunked", return_value=[(0.0, 1.0, "x")]):
            self.run_meeting(worker)
        whole.assert_not_called()
        self.assertTrue(any("custom server" in line for line in self.progress))

    def test_the_cap_is_read_once_for_where_and_what_is_said(self):
        """A count that crosses the cap between two reads would send the
        meeting one way and say the other."""
        worker = self.worker(custom_base_url="https://stt.example/v1",
                             elevenlabs_monthly_cap_minutes=1)
        with mock.patch.object(cfg, "usage_seconds", side_effect=[0.0, 600.0, 600.0]):
            self.run_meeting(worker)
        self.assertFalse(any("custom server" in line for line in self.progress))

    def test_an_answer_that_cannot_be_read_is_counted(self):
        """It was answered, so it was billed, though the pieces went too."""
        self.run_meeting(theirs=ValueError("start: n/a"))
        self.assertEqual(cfg.usage_seconds(), 15.0)   # mine, theirs whole, theirs in pieces

    def test_the_invite_s_head_count_does_not_cap_the_voices(self):
        """An invite to a team's list or a room is one name for many
        people; a cap of three would fold six voices into three."""
        _, _, voices = self.run_meeting(participants="Ali Veli\nFinans-Ekibi\nZeynep")
        self.assertFalse(voices.call_args.kwargs.get("num_speakers"))

    def test_an_empty_answer_for_a_side_with_speech_goes_in_pieces(self):
        """Ten minutes said nothing is believable; a whole side said nothing,
        when it was sent because it was heard to have speech, is a failed
        answer. Without that check an empty side is taken at its word."""
        text, _, _ = self.run_meeting(self.worker(skip_silent=True),
                                      theirs=api.EmptyTranscript("no words"))
        self.assertIn("Other side: parça onlar", text)

    def test_an_answer_that_cannot_be_read_goes_in_pieces(self):
        for failure in (ValueError("start: n/a"), KeyError("words"), TypeError("None")):
            with self.subTest(failure=repr(failure)):
                text, _, _ = self.run_meeting(theirs=failure)
                self.assertIn("Other side: parça onlar", text)

    def test_a_side_heard_only_in_part_goes_in_pieces(self):
        """Words for the first minute of a ten-minute side with its quiet cut
        out: the rest was not heard, and the pieces hear it."""
        with mock.patch.object(ft, "wav_seconds", return_value=600.0):
            text, _, _ = self.run_meeting(self.worker(skip_silent=True),
                                          theirs=[(1.0, 60.0, "selam", "speaker_0")])
        self.assertIn("Other side: parça onlar", text)
        self.assertNotIn("selam", text)

    def test_a_side_sent_with_its_quiet_may_stop_early(self):
        """With the quiet left in, a side that listened for the second half
        of the meeting has no words there; sending it again in pieces would
        pay for it twice, and lose the far side's voices."""
        with mock.patch.object(ft, "wav_seconds", return_value=600.0):
            text, _, _ = self.run_meeting(theirs=[(1.0, 60.0, "selam", "speaker_0")])
        self.assertIn("selam", text)
        self.assertNotIn("parça onlar", text)

    def test_a_line_with_no_voice_among_numbered_ones_takes_the_nearest(self):
        """A plain "Other side" between "Other side 1" and "Other side 2"
        reads as a third person who was never there."""
        self.assertEqual(meeting.far_voices([
            (0.0, 1.0, "a", "speaker_0"), (1.0, 2.0, "b", None),
            (5.0, 6.0, "c", "speaker_1"), (6.2, 6.5, "d", None)]),
            ["theirs:1", "theirs:1", "theirs:2", "theirs:2"])
        self.assertEqual(meeting.far_voices([
            (0.0, 1.0, "a", None), (1.0, 2.0, "b", "speaker_1"),
            (2.0, 3.0, "c", "speaker_0")]),
            ["theirs:1", "theirs:1", "theirs:2"])

    def test_my_echo_split_across_two_far_voices_cues_is_dropped(self):
        """The far side is cut into cues of a few seconds, the microphone's
        segment is not: the echo is one sentence against two cues."""
        sentence = ("we have looked at the numbers for the third quarter and the "
                    "margin on the new line is better than we planned for in may")
        words = sentence.split()
        half = len(words) // 2
        theirs = [(0.05, 4.72, " ".join(words[:half]), "theirs"),
                  (4.75, 7.61, " ".join(words[half:]), "theirs")]
        self.assertTrue(meeting._is_echo((0.0, 7.56, sentence, "mine"), theirs))
        self.assertFalse(meeting._is_echo((0.0, 7.56, "something else entirely said "
                                           "by me while they were talking", "mine"),
                                          theirs))

    def test_both_channels_are_told_the_names_and_the_glossary(self):
        """The names last: a Whisper model keeps a long prompt's end and
        Scribe its last hundred terms, so a long glossary must not leave the
        people in the meeting out."""
        worker = self.worker(transcribe_prompt="Paraşüt")
        _, plain, voices = self.run_meeting(worker, participants="Ayşe")
        for call in (plain.call_args, voices.call_args):
            self.assertEqual(call.kwargs["prompt"], "Paraşüt\nAyşe")
            self.assertEqual(call.kwargs["language"], "tr")

    def test_the_wait_grows_with_the_channel(self):
        _, plain, voices = self.run_meeting()
        self.assertEqual(plain.call_args.kwargs["timeout"], ft.whole_timeout(5.0))
        self.assertEqual(voices.call_args.kwargs["timeout"], ft.whole_timeout(5.0))

    def test_a_failed_upload_falls_back_to_the_pieces(self):
        """Review focus 2: a whole channel that times out or fails costs the
        head start, never the meeting."""
        for failure in (api.ApiError("Could not connect: timed out", retryable=True),
                        api.ApiError("HTTP 500: boom", 500),
                        api.ApiError("HTTP 413: too large", 413)):
            with self.subTest(failure=str(failure)):
                text, plain, voices = self.run_meeting(theirs=failure)
                self.assertEqual(voices.call_count, 1)
                fallback = [call.args[1] for call in plain.call_args_list
                            if self.side(call.args[1]) == "theirs"]
                self.assertEqual(len(fallback), 1)
                self.assertTrue(fallback[0].endswith(".wav"))
                self.assertIn("Other side: parça onlar", text)
                self.assertIn("Me: merhaba", text)
                self.assertTrue(any("pieces" in line for line in self.progress))

    def test_my_side_falls_back_on_its_own(self):
        text, plain, voices = self.run_meeting(mine=api.ApiError("HTTP 502", 502))
        self.assertIn("Me: parça ben", text)
        self.assertIn("Other side: selam", text)
        self.assertEqual(voices.call_count, 1)

    def test_a_refused_key_or_no_credit_is_not_tried_again_in_pieces(self):
        """The pieces would be refused the same way, one by one."""
        for status in (401, 402, 403):
            for side in ("mine", "theirs"):
                with self.subTest(status=status, side=side), \
                        self.assertRaises(api.ApiError) as caught:
                    self.run_meeting(**{side: api.ApiError("no", status)})
                self.assertEqual(caught.exception.status, status)

    def test_a_refusal_raises_before_any_piece_is_sent(self):
        sent = []
        worker = self.worker()

        def segments(_target, path, **_kwargs):
            sent.append(path)
            return [(0.2, 0.4, "merhaba")]

        with mock.patch.object(ft, "_to_mp3", side_effect=self.encode), \
                mock.patch.object(api, "transcribe_segments", side_effect=segments), \
                mock.patch.object(api, "transcribe_speakers",
                                  side_effect=api.ApiError("no credit", 402)), \
                self.assertRaises(api.ApiError):
            worker._transcribe(str(self.source), str(self.workdir))
        self.assertEqual([self.side(path) for path in sent], ["mine"])

    def test_a_side_that_said_nothing_is_not_sent_again(self):
        text, plain, voices = self.run_meeting(
            theirs=api.EmptyTranscript("Transcript came back empty."))
        self.assertEqual(plain.call_count, 1)
        self.assertEqual(text, "[00:00] Me: merhaba")

    def test_without_an_encoder_the_channel_goes_in_pieces(self):
        """A WAV channel is five times the MP3, and the whole of it is held
        in memory on its way up: the pieces are what it was built for."""
        for encode in (lambda path, *a, **k: path,
                       mock.Mock(side_effect=FileNotFoundError("ffmpeg"))):
            with self.subTest(encode=encode):
                text, plain, voices = self.run_meeting(encode=encode)
                voices.assert_not_called()
                self.assertEqual(plain.call_count, 2)
                self.assertEqual(text, "[00:02] Me: parça ben\n"
                                       "[00:03] Other side: parça onlar")

    def test_a_channel_too_big_for_one_request_goes_in_pieces(self):
        with mock.patch.dict(api.SPEECH, {"elevenlabs": api.SPEECH["elevenlabs"]
                                          ._replace(upload_limit=10)}):
            _, plain, voices = self.run_meeting()
        voices.assert_not_called()
        self.assertEqual(plain.call_count, 2)

    def test_a_silent_channel_is_not_sent_at_all(self):
        worker = self.worker()
        with mock.patch.object(worker, "_silent",
                               side_effect=lambda path: "theirs" in path):
            text, plain, voices = self.run_meeting(worker)
        voices.assert_not_called()
        self.assertEqual(text, "[00:00] Me: merhaba")

    def test_the_quiet_cut_out_is_put_back_on_the_recording_s_clock(self):
        worker = self.worker(skip_silent=True)
        kept = [ft.Kept(0.0, 60.0, 5.0)]
        with mock.patch.object(worker, "_silent", return_value=False), \
                mock.patch.object(worker, "_trimmed",
                                  side_effect=lambda path, *a: (path, kept)):
            text, _, _ = self.run_meeting(worker, theirs=[
                (1.0, 1.5, "selam", "speaker_0"), (2.0, 2.5, "naber", "speaker_1")])
        self.assertEqual(text, "[01:00] Me: merhaba\n[01:01] Other side 1: selam\n"
                               "[01:02] Other side 2: naber")

    def test_a_server_of_one_s_own_stays_in_pieces(self):
        worker = self.worker(meeting_transcribe_provider="custom",
                             custom_base_url="https://stt.example/v1")
        encode = mock.Mock(side_effect=self.encode)
        _, plain, voices = self.run_meeting(worker, encode=encode)
        encode.assert_not_called()
        voices.assert_not_called()
        self.assertEqual(plain.call_count, 2)


class TrimmingBeforeUpload(DikteTest):
    """What is actually sent for a channel, and on whose clock it comes back.

    Both channels of a meeting run its whole length, and each is quiet for as
    long as the other side is talking. Sending them whole is paying twice the
    meeting however little was said.
    """

    def worker(self, **settings):
        return meeting.MeetingPipeline(self.config(**settings))

    def channel(self, *parts, name="side.wav"):
        return str(make_wav(self.path(name), b"".join(parts)))

    def test_the_quiet_part_is_not_uploaded(self):
        # Two seconds of speech at either end of six seconds of nothing.
        path = self.channel(speech(2.0), silence(6.0), speech(2.0))
        sent, kept = self.worker()._trimmed(path, str(self.root), 1)
        self.assertNotEqual(sent, path, "the whole channel was sent")
        self.assertTrue(kept)
        self.assertLess(ft.wav_seconds(sent), ft.wav_seconds(path) * 0.75)

    def test_what_comes_back_is_on_the_recording_clock(self):
        """The pieces are joined end to end, so the model answers on a clock
        of its own. Left there, every time in the document is wrong."""
        path = self.channel(speech(2.0), silence(6.0), speech(2.0))
        _sent, kept = self.worker()._trimmed(path, str(self.root), 1)
        # The last thing said begins eight seconds in, whatever the trimmed
        # file calls it.
        last = kept[-1]
        self.assertGreater(last.original, 6.0)
        self.assertAlmostEqual(ft.restore_time(last.trimmed, kept),
                               last.original, places=2)

    def test_somebody_talking_without_stopping_loses_almost_nothing(self):
        """The gaps between words are not what this is for. Four half-second
        phrases a tenth of a second apart come back whole - cutting there
        would clip the words and save nothing worth having."""
        path = self.channel(*([tone(0.4), silence(0.1)] * 4))
        sent, kept = self.worker()._trimmed(path, str(self.root), 1)
        self.assertGreater(ft.wav_seconds(sent), ft.wav_seconds(path) * 0.9)
        self.assertEqual(len(kept), 1, "it was cut into pieces")

    def test_turning_it_off_sends_the_channel_as_it_is(self):
        """The same switch that decides whether a silent chunk is skipped:
        one question, not two."""
        path = self.channel(speech(2.0), silence(6.0), speech(2.0))
        sent, kept = self.worker(skip_silent=False)._trimmed(
            path, str(self.root), 1)
        self.assertEqual(sent, path)
        self.assertEqual(kept, [])

    def test_a_channel_of_nothing_is_left_for_the_silence_check(self):
        """Trimming it would make an empty file; saying so is the other
        check's job and it runs first."""
        path = self.channel(silence(4.0))
        sent, kept = self.worker()._trimmed(path, str(self.root), 1)
        self.assertEqual(sent, path)
        self.assertEqual(kept, [])


class EchoGate(DikteTest):
    """The microphone's copy of the far side, kept out of what is paid for.

    A mic hearing the other side through the speakers puts the same speech
    on both channels, and both of them are billed for before the transcript
    drops ours. Holding the echo blocks down to the mic's own floor before
    the silence machinery reads the channel means the audio is never
    uploaded, rather than uploaded and thrown away.
    """

    # A far side that talks, pauses, talks again; the mic at a quarter
    # amplitude is the copy of it a speakerphone leaves in the room.
    FAR = speech(2.0) + silence(6.0) + speech(2.0)

    def echo(self, amplitude=4000):
        return (speech(2.0, amplitude=amplitude) + silence(6.0)
                + speech(2.0, amplitude=amplitude))

    def sides(self, mine, theirs):
        return (make_wav(self.path("mine.wav"), mine),
                make_wav(self.path("theirs.wav"), theirs))

    def gate(self, mine, theirs):
        return meeting.gate_echo(mine, theirs, str(self.path("gated.wav")),
                                 10.0, -55.0)

    def test_a_mic_that_only_heard_the_speakers_is_silenced_by_the_gate(self):
        mine, theirs = self.sides(self.echo(), self.FAR)
        gated = self.gate(mine, theirs)
        self.assertNotEqual(gated, mine, "a new file was never written")
        self.assertEqual(set(meeting.rms_series(gated)), {0.0})

    def test_a_mic_that_heard_nothing_of_the_far_side_is_untouched(self):
        mine, theirs = self.sides(self.FAR, silence(10.0))
        self.assertEqual(self.gate(mine, theirs), mine)
        self.assertFalse(self.path("gated.wav").exists())

    def test_talking_over_the_far_side_survives_the_gate(self):
        mine, theirs = self.sides(self.echo(amplitude=12000), self.FAR)
        levels = meeting.rms_series(mine)
        self.assertEqual(self.gate(mine, theirs), mine)
        self.assertEqual(meeting.rms_series(mine), levels)


class PayingForTheEchoOnce(DikteTest):
    """What the gate does to the bill, end to end.

    The fake transcription is handed the file it would upload; what the
    tests read is how much of each side that file holds.
    """

    def setUp(self):
        super().setUp()
        self.base = "20260801-100000"
        self.doc, self.wav = cfg.meeting_paths(self.base)
        self.wav.parent.mkdir(parents=True, exist_ok=True)
        self.mic = self.echo()
        cfg.save_meeting(meeting.new_entry(self.base, 10.0))

    def echo(self, amplitude=4000):
        return (speech(2.0, amplitude=amplitude) + silence(6.0)
                + speech(2.0, amplitude=amplitude))

    def run_and_measure(self, **settings):
        """([seconds sent, in call order], the transcript that landed)."""
        conf = self.config(openrouter_api_key="sk-or-test",
                           meeting_cleanup=False, **settings)
        sent = []

        def transcribe(target, path, **kwargs):
            sent.append(round(ft.wav_seconds(path), 2))
            return [(0.0, 1.0, "hello")]

        # A run that reaches its end leaves the document behind and throws
        # the audio away, so the next one starts the meeting over.
        if self.doc.exists():
            self.doc.unlink()
        make_wav(self.wav, stereo(self.mic,
                                  speech(2.0) + silence(6.0) + speech(2.0)),
                 channels=2)
        cfg.update_meeting(self.base, status="recorded", error="")
        with mock.patch.object(api, "transcribe_segments",
                               side_effect=transcribe), \
                mock.patch.object(api, "cleanup",
                                  return_value="# Kickoff\n\nOk."):
            meeting.MeetingPipeline(conf)._work(cfg.read_meetings()[0])
        return sent, meeting.read_transcript(
            self.doc.read_text(encoding="utf-8"))

    def test_the_microphones_copy_of_the_far_side_is_never_uploaded(self):
        gated, transcript_on = self.run_and_measure()
        ungated, transcript_off = self.run_and_measure(meeting_echo_gate=False)
        # The mic held only echo: with the gate on it is not sent at all -
        # the silence check, reading the gated channel, skips it outright.
        self.assertEqual(len(gated), 1)
        # The far side is uploaded exactly as it always was.
        self.assertEqual(gated[0], ungated[1])
        # And with the gate off, that echo is what today pays for twice.
        self.assertEqual(len(ungated), 2)
        self.assertGreater(ungated[0], 1.0)
        # Either way the transcript keeps one copy of the words: _is_echo
        # still drops whatever echo slips through, as it did before.
        self.assertEqual(transcript_on, transcript_off)

    def test_somebody_talking_over_the_far_side_is_still_uploaded(self):
        self.mic = self.echo(amplitude=12000)
        gated = self.run_and_measure()
        ungated = self.run_and_measure(meeting_echo_gate=False)
        self.assertEqual(len(gated[0]), 2)
        self.assertEqual(gated[0], ungated[0])

    def test_the_gate_off_is_today(self):
        """Flipped off in the config, nothing about the run changes: both
        sides are uploaded, the echo included."""
        sent, _transcript = self.run_and_measure(meeting_echo_gate=False)
        self.assertEqual(len(sent), 2)
        self.assertGreater(sent[0], 1.0)
        self.assertGreater(sent[1], 1.0)


class TheTimesTheGateLeavesAlone(DikteTest):
    """The gate's other promise: holding the echo down moves nothing else.

    The samples are scaled, never shifted, so the speech that survives
    has to reach the document on the recording's own clock, at the same
    seconds an ungated run writes. A transcription that says "hello"
    whatever it is handed cannot tell a moved time from a kept one; the
    fake here reads its times off the audio it actually receives.
    """

    # The echo comes first, so anything that deleted it rather than
    # scaling it would drag everything after it early. Then the far side
    # talking alone, which keeps the microphone's two stretches apart in
    # the turns, and last the local speech the gate has no opinion
    # about. The eighth of a second of lead keeps every boundary off a
    # whole second, where a rendered stamp could not tell a small shift
    # from none at all.
    MIC = (silence(0.125) + speech(2.0, amplitude=4000) + silence(2.0)
           + speech(2.0) + silence(2.0))
    FAR = silence(0.125) + speech(2.0) + speech(2.0) + silence(4.0)

    def setUp(self):
        super().setUp()
        self.base = "20260801-100000"
        self.doc, self.wav = cfg.meeting_paths(self.base)
        self.wav.parent.mkdir(parents=True, exist_ok=True)
        cfg.save_meeting(meeting.new_entry(self.base, 8.125))

    def spans_of(self, path):
        return vad.voiced_spans(meeting.rms_series(path),
                                meeting.LEVEL_FRAMES / meeting.wav_rate(path),
                                10.0, -55.0)

    def test_the_survivor_stays_where_the_recording_put_it(self):
        """The gate, the spans, and the mapping trim_silence hands back.

        On the gated channel the echo's span is gone and the survivor's
        is the same pair of seconds to the bit; the piece a run sends is
        the same samples, sitting later in the file only because the echo
        is no longer in front of it - and a telling that begins with the
        piece comes back on the recording's clock identically.
        """
        mine = make_wav(self.path("mine.wav"), self.MIC)
        theirs = make_wav(self.path("theirs.wav"), self.FAR)
        gated = meeting.gate_echo(mine, theirs, str(self.path("gated.wav")),
                                  10.0, -55.0)
        gated_spans, whole_spans = self.spans_of(gated), self.spans_of(mine)
        self.assertEqual(len(gated_spans), 1)
        self.assertEqual(len(whole_spans), 2)
        self.assertEqual(gated_spans[0], whole_spans[1])

        kept_gated = ft.trim_silence(gated, str(self.path("sent-on.wav")),
                                     gated_spans)
        kept_whole = ft.trim_silence(mine, str(self.path("sent-off.wav")),
                                     whole_spans)
        self.assertEqual(kept_whole[1].original, kept_gated[0].original)
        self.assertEqual(kept_whole[1].seconds, kept_gated[0].seconds)
        self.assertGreater(kept_whole[1].trimmed, kept_gated[0].trimmed)

        def samples(name):
            out = array.array("h")
            with contextlib.closing(wave.open(str(self.path(name)), "rb")) as wav:
                out.frombytes(wav.readframes(wav.getnframes()))
            return out

        rate = meeting.wav_rate(mine)
        after_echo = int(kept_whole[1].trimmed * rate)
        self.assertEqual(samples("sent-on.wav"),
                         samples("sent-off.wav")[after_echo:])

        placed_gated = ft.restore_times(
            [(kept_gated[0].trimmed, kept_gated[0].trimmed + 0.5, "words")],
            kept_gated)
        placed_whole = ft.restore_times(
            [(kept_whole[1].trimmed, kept_whole[1].trimmed + 0.5, "words")],
            kept_whole)
        self.assertEqual(placed_gated, placed_whole)
        self.assertEqual(placed_gated[0][0], gated_spans[0][0])

    def run_the_meeting(self, **settings):
        """The whole meeting over the one recording, the gate as given."""
        conf = self.config(openrouter_api_key="sk-or-test",
                           meeting_self_name="Me", meeting_other_name="Them",
                           meeting_cleanup=False, **settings)
        if self.doc.exists():
            self.doc.unlink()
        make_wav(self.wav, stereo(self.MIC, self.FAR), channels=2)
        cfg.update_meeting(self.base, status="recorded", error="")

        def transcribe(target, path, **kwargs):
            return heard_segments(path)

        with mock.patch.object(api, "transcribe_segments",
                               side_effect=transcribe), \
                mock.patch.object(api, "cleanup",
                                  return_value="# Kickoff\n\nOk."):
            meeting.MeetingPipeline(conf)._work(cfg.read_meetings()[0])
        return meeting.read_transcript(self.doc.read_text(encoding="utf-8"))

    def test_the_document_stamps_the_survivor_where_it_always_was(self):
        """End to end, gate on and gate off over the same recording.

        The transcription is derived from the audio each run sends, so
        the documents can differ - and where they must not is the words
        the gate leaves alone: the same line, stamp and all. The echo's
        quiet copy is the difference, in the ungated document only.
        """
        gated = self.run_the_meeting().splitlines()
        ungated = self.run_the_meeting(meeting_echo_gate=False).splitlines()
        self.assertIn("[00:01] Me: faint", ungated)
        self.assertNotIn("faint", gated)
        survivor_gated = [line for line in gated if line.startswith("[00:05]")]
        survivor_ungated = [line for line in ungated
                            if line.startswith("[00:05]")]
        self.assertEqual(len(survivor_gated), 1)
        self.assertEqual(len(survivor_ungated), 1)
        self.assertEqual(survivor_gated, survivor_ungated)
        self.assertEqual(survivor_gated[0], "[00:05] Me: loud")


class Pipeline(DikteTest):
    """The chain, with the transcription and the two cleanup calls faked."""

    def setUp(self):
        super().setUp()
        self.conf = self.config(openrouter_api_key="sk-or-test")
        self.base = "20260801-100000"
        self.doc, self.wav = cfg.meeting_paths(self.base)
        self.wav.parent.mkdir(parents=True, exist_ok=True)
        make_wav(self.wav, stereo(speech(2.0), speech(2.0, freq=220.0)), channels=2)
        cfg.save_meeting(meeting.new_entry(self.base, 1.0))

    def run_pipeline(self, entry=None, segments=None, minutes="# Kickoff\n\nAgreed.",
                     cleanup_fails=False):
        worker = meeting.MeetingPipeline(self.conf)
        done, failures, self.progress = [], [], []
        worker.finished.connect(lambda *args: done.append(args))
        worker.failed.connect(lambda *args: failures.append(args))
        worker.progress.connect(
            lambda _base, message: self.progress.append(message))

        def cleanup(text, *args, **kwargs):
            if cleanup_fails:
                raise api.ApiError("OpenRouter is rate limiting you")
            return minutes

        with mock.patch.object(api, "transcribe_segments",
                               return_value=segments or [(0.0, 1.0, "hello")]), \
                mock.patch.object(api, "cleanup", side_effect=cleanup):
            # Run in this thread: the signals would otherwise be queued and
            # never delivered without an event loop.
            worker._work(entry or cfg.read_meetings()[0])
        return done, failures

    def test_a_failure_nobody_foresaw_still_ends_the_run(self):
        """A zero-byte recording raises EOFError out of wave, a transcript
        in the wrong encoding raises UnicodeDecodeError, and neither was
        caught: the thread died in silence, no `failed` was emitted, the
        state stayed at working, and `dikte meeting --wait` waited for good."""
        worker = meeting.MeetingPipeline(self.conf)
        failures = []
        worker.failed.connect(lambda *args: failures.append(args))
        with mock.patch.object(api, "transcribe_segments",
                               side_effect=EOFError("no RIFF header")):
            worker._work(cfg.read_meetings()[0])
        self.assertEqual(len(failures), 1)
        self.assertIn("no RIFF header", failures[0][1])
        self.assertEqual(cfg.read_meetings()[0]["status"], "failed")

    def test_a_failure_is_still_told_when_the_list_cannot_be_written(self):
        """The failure handler's first act was to write the failure into
        the meeting list, and a disk that refused once refuses again: the
        handler itself raised, `failed` was never emitted, and the state
        stayed at working with nothing to end the wait on it."""
        worker = meeting.MeetingPipeline(self.conf)
        failures = []
        worker.failed.connect(lambda *args: failures.append(args))
        with mock.patch.object(api, "transcribe_segments",
                               side_effect=EOFError("no RIFF header")), \
                mock.patch.object(cfg, "update_meeting",
                                  side_effect=OSError("disk full")):
            worker._work(cfg.read_meetings()[0])
        self.assertEqual(len(failures), 1)
        self.assertIn("no RIFF header", failures[0][1])

    def test_a_stop_is_still_told_when_the_list_cannot_be_written(self):
        worker = meeting.MeetingPipeline(self.conf)
        progress = []
        worker.progress.connect(lambda _base, message: progress.append(message))
        worker.stop()
        with mock.patch.object(api, "transcribe_segments",
                               return_value=[(0.0, 1.0, "hello")]), \
                mock.patch.object(cfg, "update_meeting",
                                  side_effect=OSError("disk full")):
            worker._work(cfg.read_meetings()[0])
        self.assertIn("Stopped.", progress)

    def test_a_side_with_sound_but_no_words_is_a_side_that_said_nothing(self):
        """Smoke test, 2026-10-26: a device's tones and Teams' chimes on the
        system channel were loud enough to be sent, the model heard no words
        in them, and its empty answer failed the whole meeting although the
        microphone side had a minute of speech."""
        answers = iter([[(0.0, 1.0, "hello")],
                        api.EmptyTranscript("Transcript came back empty.")])
        heard = []

        def transcribe(*args, **kwargs):
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer

        def cleanup(text, *args, **kwargs):
            heard.append(text)
            return "# Kickoff\n\nAgreed."

        worker = meeting.MeetingPipeline(self.conf)
        done, failures = [], []
        worker.finished.connect(lambda *args: done.append(args))
        worker.failed.connect(lambda *args: failures.append(args))
        with mock.patch.object(api, "transcribe_segments", side_effect=transcribe), \
                mock.patch.object(api, "cleanup", side_effect=cleanup):
            worker._work(cfg.read_meetings()[0])
        self.assertEqual(failures, [])
        self.assertEqual(done[0], (self.base, "Kickoff"))
        self.assertIn("hello", heard[0])

    def test_no_words_on_either_side_is_still_a_failure(self):
        worker = meeting.MeetingPipeline(self.conf)
        failures = []
        worker.failed.connect(lambda *args: failures.append(args))
        with mock.patch.object(api, "transcribe_segments",
                               side_effect=api.EmptyTranscript("empty")):
            worker._work(cfg.read_meetings()[0])
        self.assertEqual(len(failures), 1)
        self.assertIn("Neither side of the recording had any speech in it.",
                      failures[0][1])

    def test_a_recording_becomes_a_document(self):
        done, failures = self.run_pipeline()
        self.assertEqual(failures, [])
        self.assertEqual(done[0], (self.base, "Kickoff"))
        self.assertIn("Agreed.", self.doc.read_text(encoding="utf-8"))

    def test_a_stand_in_model_says_so_once_through_the_whole_run(self):
        """A meeting needs the times, and where a provider keeps them to one
        model that model hears every chunk whatever the setting says. A swap
        the user pays for and can feel in the result is said once per run,
        alongside the transcribing lines, not once per chunk."""
        self.conf["transcribe_provider"] = "openrouter"
        self.run_pipeline()
        said = [line for line in self.progress if "whisper-1" in line]
        self.assertEqual(len(said), 1)
        self.assertIn("openai/gpt-4o-transcribe", said[0])
        self.assertLess(self.progress.index(said[0]),
                        self.progress.index("Writing the minutes…"))

    def test_a_provider_whose_models_all_give_times_says_nothing(self):
        """Groq transcribes with whispers only, so the chosen model is the one
        that listens and there is nothing to warn about."""
        self.conf["transcribe_provider"] = "groq"
        self.run_pipeline()
        self.assertFalse([line for line in self.progress
                          if "whisper-large-v3-turbo" in line])

    def test_the_row_ends_up_done_with_its_title(self):
        self.run_pipeline()
        row = cfg.read_meetings()[0]
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["title"], "Kickoff")

    def test_the_audio_goes_once_the_minutes_are_written(self):
        self.run_pipeline()
        self.assertFalse(self.wav.exists())

    def test_the_audio_is_kept_when_the_setting_says_so(self):
        self.conf["meeting_keep_audio"] = True
        self.run_pipeline()
        self.assertTrue(self.wav.exists())

    def test_a_successful_write_up_keeps_audio_with_recording_gaps(self):
        issues = [{"channel": "system", "start": 0.5, "end": 1.0,
                   "reason": "device changed"}]
        cfg.update_meeting(self.base, recording_issues=issues)
        self.conf["meeting_keep_audio"] = False
        done, failures = self.run_pipeline()
        self.assertEqual(failures, [])
        self.assertTrue(done)
        self.assertTrue(self.wav.exists())
        row = cfg.read_meetings()[0]
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["recording_issues"], issues)
        self.assertIn("Recording gaps", self.doc.read_text(encoding="utf-8"))

    def test_a_successful_write_up_keeps_an_interrupted_recording(self):
        cfg.update_meeting(self.base, recording_error="No capture devices remain")
        self.conf["meeting_keep_audio"] = False
        self.run_pipeline()
        self.assertTrue(self.wav.exists())
        row = cfg.read_meetings()[0]
        self.assertEqual(row["recording_error"], "No capture devices remain")
        self.assertIn("Recording interrupted", self.doc.read_text(encoding="utf-8"))

    def test_retry_preserves_recording_warning_without_sending_it_to_the_model(self):
        self.conf["meeting_cleanup"] = False
        cfg.update_meeting(self.base, recording_error="capture failed")
        self.run_pipeline(cleanup_fails=True)
        stored = meeting.read_transcript(self.doc.read_text(encoding="utf-8"))
        self.assertNotIn("capture failed", stored)
        with mock.patch.object(api, "transcribe_segments") as transcribe, \
                mock.patch.object(api, "cleanup", return_value="# Kickoff\n\nAgreed.") as minutes:
            meeting.MeetingPipeline(self.conf)._work(cfg.read_meetings()[0])
        transcribe.assert_not_called()
        self.assertEqual(minutes.call_args.args[0], stored)
        self.assertEqual(cfg.read_meetings()[0]["status"], "done")
        self.assertTrue(self.wav.exists())
        text = self.doc.read_text(encoding="utf-8")
        self.assertIn("Recording stopped: capture failed", text)
        self.assertEqual(meeting.read_transcript(text), stored)

    def test_a_failed_run_keeps_the_audio_whatever_the_setting_says(self):
        """It is the only copy of the meeting, and a retry starts from it."""
        _, failures = self.run_pipeline(cleanup_fails=True)
        self.assertTrue(self.wav.exists())
        self.assertEqual(failures[0][0], self.base)
        self.assertEqual(cfg.read_meetings()[0]["status"], "failed")

    def test_a_retry_does_not_transcribe_the_hour_again(self):
        self.conf["meeting_cleanup"] = False
        self.run_pipeline(cleanup_fails=True)
        entry = cfg.read_meetings()[0]
        self.assertEqual(entry["status"], "failed")

        with mock.patch.object(api, "transcribe_segments") as transcribe, \
                mock.patch.object(api, "cleanup", return_value="# Kickoff\n\nAgreed."):
            worker = meeting.MeetingPipeline(self.conf)
            worker._work(dict(entry, status="transcribed"))
        transcribe.assert_not_called()
        self.assertEqual(cfg.read_meetings()[0]["status"], "done")

    def test_a_failed_row_reuses_the_transcript_on_disk(self):
        """A write-up that failed leaves the row failed, and the transcript
        it paid for on the disk. The document says the transcript exists;
        the row's status only says how the last attempt ended."""
        self.conf["meeting_cleanup"] = False
        self.run_pipeline(cleanup_fails=True)
        entry = cfg.read_meetings()[0]
        self.assertEqual(entry["status"], "failed")
        stored = meeting.read_transcript(self.doc.read_text(encoding="utf-8"))
        self.assertTrue(stored)

        with mock.patch.object(api, "transcribe_segments") as transcribe, \
                mock.patch.object(api, "cleanup",
                                  return_value="# Kickoff\n\nAgreed.") as minutes:
            worker = meeting.MeetingPipeline(self.conf)
            worker._work(entry)
        transcribe.assert_not_called()
        self.assertEqual(minutes.call_args[0][0], stored)
        self.assertEqual(cfg.read_meetings()[0]["status"], "done")

    def test_a_failed_row_with_no_document_starts_from_the_audio(self):
        """The document is what says a transcript was paid for, and it can
        be gone anyway - deleted by hand, or the disk refused it. Then the
        audio is the only way forward."""
        _, failures = self.run_pipeline(cleanup_fails=True)
        self.assertEqual(cfg.read_meetings()[0]["status"], "failed")
        self.doc.unlink()

        with mock.patch.object(api, "transcribe_segments",
                               return_value=[(0.0, 1.0, "hello")]) as transcribe, \
                mock.patch.object(api, "cleanup",
                                  return_value="# Kickoff\n\nAgreed."):
            worker = meeting.MeetingPipeline(self.conf)
            worker._work(cfg.read_meetings()[0])
        transcribe.assert_called()
        self.assertEqual(cfg.read_meetings()[0]["status"], "done")

    def test_a_cleanup_failure_still_leaves_the_transcript_on_disk(self):
        """The live pain this chain answers: the cleanup 503'd after the
        transcription was billed for, the document was never written, and
        every retry paid for the audio a second time. The transcript now
        reaches the disk before the cleanup that could fail after it."""
        _, failures = self.run_pipeline(cleanup_fails=True)
        self.assertTrue(self.doc.exists(), "nothing was written before the cleanup")
        self.assertEqual(cfg.read_meetings()[0]["status"], "failed")
        stored = meeting.read_transcript(self.doc.read_text(encoding="utf-8"))
        self.assertEqual(stored, "[00:00] Other side: hello")

        # The retry skips the transcription and the cleanup both - they live
        # behind the same stored transcript - and goes straight to the
        # minutes of the raw one.
        with mock.patch.object(api, "transcribe_segments") as transcribe, \
                mock.patch.object(api, "cleanup",
                                  return_value="# Kickoff\n\nAgreed.") as minutes:
            meeting.MeetingPipeline(self.conf)._work(cfg.read_meetings()[0])
        transcribe.assert_not_called()
        self.assertEqual(minutes.call_args[0][0], stored)
        self.assertEqual(cfg.read_meetings()[0]["status"], "done")

    def test_a_cleaned_block_that_changed_a_figure_stays_as_heard(self):
        transcript = "[00:01] Ben: fiyat 3,60 TL\n[00:05] Karşı taraf: tamam"
        with mock.patch.object(cleanup, "run",
                               return_value="[00:01] Ben: Fiyat 3,75 TL.\n"
                                            "[00:05] Karşı taraf: Tamam."), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(meeting.MeetingPipeline(self.conf)._cleanup(transcript),
                             transcript)

    def test_a_cleaned_block_that_kept_its_figures_is_used(self):
        cleaned = "[00:01] Ben: Fiyat 3,60 TL.\n[00:05] Karşı taraf: Tamam."
        with mock.patch.object(cleanup, "run", return_value=cleaned):
            self.assertEqual(meeting.MeetingPipeline(self.conf)._cleanup(
                "[00:01] Ben: fiyat 3,60 TL\n[00:05] Karşı taraf: tamam"), cleaned)

    def test_the_document_holds_the_cleaned_transcript_once_cleanup_ran(self):
        """A document holding cleaned text says the cleanup was paid for
        too, not only the transcription: the minutes of a later retry start
        from the tidied version, not the raw one."""
        seen = {}

        def fake(text, key, model, prompt, **kwargs):
            if model == self.conf["meeting_model"]:
                seen["when the minutes began"] = meeting.read_transcript(
                    self.doc.read_text(encoding="utf-8"))
                return "# Kickoff\n\nAgreed."
            return "The meeting, tidied into prose."

        with mock.patch.object(api, "transcribe_segments",
                               return_value=[(0.0, 1.0, "hello")]), \
                mock.patch.object(api, "cleanup", side_effect=fake):
            meeting.MeetingPipeline(self.conf)._work(cfg.read_meetings()[0])
        self.assertEqual(seen["when the minutes began"],
                         "The meeting, tidied into prose.")
        self.assertEqual(
            meeting.read_transcript(self.doc.read_text(encoding="utf-8")),
            "The meeting, tidied into prose.")

    def test_a_row_that_was_never_written_up_starts_from_the_audio(self):
        self.assertEqual(cfg.read_meetings()[0]["status"], "recorded")
        with mock.patch.object(api, "transcribe_segments",
                               return_value=[(0.0, 1.0, "hello")]) as transcribe, \
                mock.patch.object(api, "cleanup",
                                  return_value="# Kickoff\n\nAgreed."):
            worker = meeting.MeetingPipeline(self.conf)
            worker._work(cfg.read_meetings()[0])
        transcribe.assert_called()
        self.assertEqual(cfg.read_meetings()[0]["status"], "done")

    def test_a_recording_that_is_gone(self):
        self.wav.unlink()
        _, failures = self.run_pipeline()
        self.assertIn("gone", failures[0][1])

    def test_a_meeting_where_nobody_said_anything(self):
        with mock.patch.object(meeting.MeetingPipeline, "_silent",
                               return_value=True):
            _, failures = self.run_pipeline()
        self.assertIn("speech", failures[0][1])

    def test_the_transcript_is_attributed_by_channel(self):
        self.conf["meeting_self_name"] = "Yusuf"
        self.conf["meeting_other_name"] = "Ayşe"
        self.conf["meeting_cleanup"] = False
        sides = iter([[(0.0, 1.0, "shall we ship it")],
                      [(2.0, 3.0, "next week is better")]])
        with mock.patch.object(api, "transcribe_segments",
                               side_effect=lambda *a, **k: next(sides)), \
                mock.patch.object(api, "cleanup", return_value="# Kickoff\n\nAgreed."):
            meeting.MeetingPipeline(self.conf)._work(cfg.read_meetings()[0])
        transcript = meeting.read_transcript(self.doc.read_text(encoding="utf-8"))
        self.assertEqual(transcript.splitlines(),
                         ["[00:00] Yusuf: shall we ship it",
                          "[00:02] Ayşe: next week is better"])

    def test_minutes_with_no_heading_fall_back_to_a_title(self):
        self.run_pipeline(minutes="We agreed to ship.")
        self.assertEqual(cfg.read_meetings()[0]["title"], "Meeting")

    def test_the_calendar_subject_outranks_the_models_heading(self):
        entry = dict(cfg.read_meetings()[0], subject="Bütçe toplantısı")
        done, failures = self.run_pipeline(
            entry=entry, minutes="# Model başlığı\n\nAgreed.")
        self.assertEqual(failures, [])
        self.assertEqual(done[0], (self.base, "Bütçe toplantısı"))
        text = self.doc.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Bütçe toplantısı\n"))
        self.assertEqual(cfg.read_meetings()[0]["title"], "Bütçe toplantısı")

    def test_without_a_subject_the_models_heading_stays(self):
        done, _ = self.run_pipeline(minutes="# Model başlığı\n\nAgreed.")
        self.assertEqual(done[0], (self.base, "Model başlığı"))
        self.assertTrue(self.doc.read_text(encoding="utf-8")
                        .startswith("# Model başlığı\n"))

    def test_the_rows_participants_reach_the_transcription_and_the_minutes(self):
        self.conf["meeting_participants"] = "Zeynep Arslan"
        entry = dict(cfg.read_meetings()[0],
                     participants="Ayşe Yılmaz\nMehmet Kaya")
        worker = meeting.MeetingPipeline(self.conf)
        with mock.patch.object(api, "transcribe_segments",
                               return_value=[(0.0, 1.0, "hello")]) as transcribe, \
                mock.patch.object(api, "cleanup",
                                  return_value="# Kickoff\n\nAgreed.") as clean:
            worker._work(entry)
        hints = [call.kwargs["prompt"] for call in transcribe.call_args_list]
        self.assertTrue(hints)
        # The last cleanup call is the minutes; the one before it is the
        # transcript's own cleanup, which names nobody.
        minutes_prompt = clean.call_args_list[-1].args[3]
        for text in hints + [minutes_prompt]:
            for name in ("Ayşe Yılmaz", "Mehmet Kaya", "Zeynep Arslan"):
                self.assertIn(name, text)

    def test_an_unknown_mute_state_is_noted_in_the_document(self):
        entry = dict(cfg.read_meetings()[0], mute_unknown=True)
        self.run_pipeline(entry=entry)
        text = self.doc.read_text(encoding="utf-8")
        self.assertIn("> **", text)
        self.assertIn("Teams mute state could not be read. "
                      "The microphone channel includes the moments you were muted.",
                      text)

    def test_the_mute_note_stays_beside_a_recording_gap(self):
        issues = [{"channel": "system", "start": 0.5, "end": 1.0,
                   "reason": "device changed"}]
        entry = dict(cfg.read_meetings()[0], mute_unknown=True,
                     recording_issues=issues)
        self.run_pipeline(entry=entry)
        text = self.doc.read_text(encoding="utf-8")
        self.assertIn("System audio: 00:00 - 00:01 (device changed)", text)
        self.assertIn("Teams mute state could not be read.", text)

    def write_document(self):
        """The lowest level of the chain: the .md landing on disk."""
        meeting.MeetingPipeline(self.config())._write(
            self.doc, "# Kickoff\n\nAgreed.", "[00:00] Me: hello",
            cfg.read_meetings()[0])

    @linux_only
    def test_the_document_is_readable_by_nobody_else(self):
        """It is the meeting: the minutes and the whole transcript."""
        self.write_document()
        self.assertEqual(self.doc.stat().st_mode & 0o777, 0o600)

    @windows_only
    def test_the_document_is_readable_by_nobody_else_on_windows(self):
        self.enterContext(restricting_for_real())
        self.write_document()
        entries = acl_entries(self.doc)
        self.assertTrue(entries)
        self.assertEqual([e for e in entries if "(I)" in e], [],
                         "an inherited entry can reach past this account")
        self.assertTrue([e for e in entries
                         if getpass.getuser().lower() in e.lower()],
                        "the account that owns the minutes cannot read them")

    @linux_only
    def test_the_meetings_directory_is_kept_to_the_account(self):
        self.write_document()
        self.assertEqual(cfg.MEETINGS_DIR.stat().st_mode & 0o777, 0o700)

    def test_a_second_run_while_one_is_going_is_refused(self):
        worker = meeting.MeetingPipeline(self.conf)
        worker._thread = mock.Mock(is_alive=lambda: True)
        self.assertFalse(worker.run({"base": self.base}))


class MinutesByTheCleanupProvider(DikteTest):
    """Who writes the minutes.

    It used to be OpenRouter's job whatever cleaned the transcript up, so a
    setup with no key anywhere - the whole point of cleaning up somewhere
    else - was told at the end of an hour that it could not have a meeting.
    The write-up follows the cleanup setting now: on OpenRouter it keeps its
    own bigger meeting model, and anywhere else the one who cleaned the
    transcript up writes it, on the model that choice already made.
    """

    def setUp(self):
        super().setUp()
        # The transcript cleanup goes through cleanup.run as well; off, so
        # the one call the fakes see is the minutes.
        self.conf = self.config(openrouter_api_key="sk-or-test",
                                meeting_cleanup=False)
        self.base = "20260801-100000"
        self.doc, self.wav = cfg.meeting_paths(self.base)
        self.wav.parent.mkdir(parents=True, exist_ok=True)
        make_wav(self.wav, stereo(speech(2.0), speech(2.0, freq=220.0)),
                 channels=2)
        cfg.save_meeting(meeting.new_entry(self.base, 1.0))

    def run_to_the_minutes(self, minutes="# Kickoff\n\nAgreed."):
        """_work through its one minutes call, with both routes faked."""
        worker = meeting.MeetingPipeline(self.conf)
        with mock.patch.object(api, "transcribe_segments",
                               return_value=[(0.0, 1.0, "hello")]), \
                mock.patch.object(api, "cleanup",
                                  return_value=minutes) as hosted, \
                mock.patch.object(cleanup, "run",
                                  return_value=minutes) as chosen:
            worker._work(cfg.read_meetings()[0])
        return worker, hosted, chosen

    def test_openrouter_writes_the_minutes_on_the_meeting_model(self):
        self.conf["cleanup_provider"] = "openrouter"
        self.conf["meeting_model"] = "some/meeting-model"
        worker, hosted, chosen = self.run_to_the_minutes()
        chosen.assert_not_called()
        hosted.assert_called_once()
        args, kwargs = hosted.call_args
        self.assertIn("hello", args[0])
        self.assertEqual(args[1:], ("sk-or-test", "some/meeting-model",
                                    self.conf.meeting_prompt()))
        self.assertEqual(kwargs["reasoning"], self.conf["meeting_reasoning"])
        self.assertEqual(kwargs["base_url"], self.conf["openrouter_base_url"])
        self.assertEqual(kwargs["timeout"], 600)
        self.assertIs(kwargs["aborter"], worker._abort)
        # The row names the meeting model that really did the job.
        self.assertEqual(cfg.read_meetings()[0]["model"], "some/meeting-model")

    def test_whoever_else_cleans_up_writes_the_minutes_as_well(self):
        for name in ("local", "claude", "codex"):
            with self.subTest(provider=name):
                self.conf["cleanup_provider"] = name
                worker, hosted, chosen = self.run_to_the_minutes()
                hosted.assert_not_called()
                chosen.assert_called_once()
                args, kwargs = chosen.call_args
                self.assertIn("hello", args[0])
                self.assertIsNot(args[1], self.conf)
                self.assertEqual(args[1].data, self.conf.data)
                self.assertEqual(args[2], self.conf.meeting_prompt())
                self.assertEqual(kwargs["timeout"], 600)
                self.assertIs(kwargs["aborter"], worker._abort)
                # The answer landed: the row is done and carries its title.
                row = cfg.read_meetings()[0]
                self.assertEqual((row["status"], row["title"]),
                                 ("done", "Kickoff"))

    def test_the_transcript_cleanup_can_be_stopped_like_the_rest(self):
        """The transcription and the minutes took the aborter; the cleanup
        between them did not, so Stop waited out up to ten minutes of a
        block before it was heard."""
        self.conf["meeting_cleanup"] = True
        self.conf["cleanup_provider"] = "claude"
        worker, _hosted, chosen = self.run_to_the_minutes()
        self.assertEqual(chosen.call_count, 2)     # the cleanup, then the minutes
        for call in chosen.call_args_list:
            self.assertIs(call.kwargs.get("aborter"), worker._abort)

    def test_google_writes_the_minutes_rather_than_borrowing_openrouter(self):
        """One key, two uses: the write-up follows the cleanup provider onto
        the Gemini path, not out to OpenRouter's meeting model."""
        self.conf["cleanup_provider"] = "google"
        self.conf["cleanup_google_model"] = "gemini-3.5-flash"
        _worker, hosted, chosen = self.run_to_the_minutes()
        hosted.assert_not_called()
        chosen.assert_called_once()

    def test_zai_writes_the_minutes_rather_than_borrowing_openrouter(self):
        """The same, on the coding plan's endpoint: whoever cleans up
        writes, and OpenRouter's meeting model is not borrowed on the way
        past."""
        self.conf["cleanup_provider"] = "zai"
        self.conf["cleanup_zai_model"] = "glm-4.6"
        _worker, hosted, chosen = self.run_to_the_minutes()
        hosted.assert_not_called()
        chosen.assert_called_once()

    def test_the_row_names_the_model_that_wrote_the_minutes(self):
        """The index row recorded meeting_model whoever wrote the minutes,
        so a write-up by Z.ai's cleaner claimed an OpenRouter model that
        never touched it."""
        self.conf["cleanup_provider"] = "zai"
        self.conf["cleanup_zai_model"] = "glm-4.6"
        self.conf["meeting_model"] = "some/meeting-model"
        self.run_to_the_minutes()
        self.assertEqual(cfg.read_meetings()[0]["model"], "glm-4.6")


class StoppingTheMinutes(DikteTest):
    """A run called off while the model is writing the minutes.

    The Stop has to reach into the request itself: an hour of transcript is
    minutes of a model thinking, and a flag read between calls is a Stop that
    does nothing until the work it was meant to stop is already done. The
    CLI providers are the one place it cannot reach in, and there the answer
    is checked at the door instead.
    """

    def setUp(self):
        super().setUp()
        # The transcript cleanup is another api.cleanup call; off, so the one
        # the fake sees is the minutes.
        self.conf = self.config(openrouter_api_key="sk-or-test",
                                meeting_cleanup=False)
        self.base = "20260801-100000"
        self.doc, self.wav = cfg.meeting_paths(self.base)
        self.wav.parent.mkdir(parents=True, exist_ok=True)
        make_wav(self.wav, stereo(speech(2.0), speech(2.0, freq=220.0)),
                 channels=2)
        cfg.save_meeting(meeting.new_entry(self.base, 1.0))

    def run_stopped_mid_minutes(self):
        """_work with stop() landing while the minutes call is in flight."""
        worker = meeting.MeetingPipeline(self.conf)
        done, failures, seen = [], [], {}

        def cleanup(text, *args, **kwargs):
            seen["aborter"] = kwargs.get("aborter")
            seen["fresh"] = (seen["aborter"].aborted
                             if seen["aborter"] is not None else None)
            worker.stop()
            if seen["aborter"] is not None:
                # What a cut-off request does: it never comes back.
                seen["aborter"].check()
            return "# Kickoff\n\nAgreed."

        worker.finished.connect(lambda *args: done.append(args))
        worker.failed.connect(lambda *args: failures.append(args))
        with mock.patch.object(api, "transcribe_segments",
                               return_value=[(0.0, 1.0, "hello")]), \
                mock.patch.object(api, "cleanup", side_effect=cleanup):
            worker._work(cfg.read_meetings()[0])
        return done, failures, seen

    def test_the_minutes_call_holds_an_aborter_the_stop_reaches(self):
        _done, _failures, seen = self.run_stopped_mid_minutes()
        self.assertIsNotNone(seen["aborter"])
        self.assertFalse(seen["fresh"], "it arrived already spent")
        self.assertTrue(seen["aborter"].aborted)

    def test_a_stop_during_the_minutes_is_stopped_not_failed(self):
        done, failures, _seen = self.run_stopped_mid_minutes()
        row = cfg.read_meetings()[0]
        self.assertEqual(row["status"], "transcribed")
        self.assertEqual(row["error"], "Stopped.")
        self.assertEqual((done, failures), ([], []))
        # The audio is the only copy of the meeting; a retry starts from the
        # transcript, and a re-record starts from here.
        self.assertTrue(self.wav.exists())

    def test_the_answer_a_cli_runs_on_to_give_is_not_believed(self):
        """A CLI provider cannot be cut off where a request can: the
        subprocess runs to its end and hands its answer back after the stop
        landed. The answer is checked at the door, so it commits nothing -
        not the document, not the row, and no finished to unset a state that
        was settled when the stop was obeyed."""
        self.conf["cleanup_provider"] = "claude"
        worker = meeting.MeetingPipeline(self.conf)
        done, failures = [], []
        worker.finished.connect(lambda *args: done.append(args))
        worker.failed.connect(lambda *args: failures.append(args))

        def chosen(text, *args, **kwargs):
            worker.stop()      # the user gave up while it still ran
            return "# Kickoff\n\nAgreed."

        with mock.patch.object(api, "transcribe_segments",
                               return_value=[(0.0, 1.0, "hello")]), \
                mock.patch.object(cleanup, "run", side_effect=chosen):
            worker._work(cfg.read_meetings()[0])
        row = cfg.read_meetings()[0]
        self.assertEqual(row["status"], "transcribed")
        self.assertEqual(row["error"], "Stopped.")
        self.assertEqual((row["title"], row["model"]), ("", ""))
        self.assertEqual((done, failures), ([], []))
        self.assertNotIn("Agreed.", self.doc.read_text(encoding="utf-8"))
        self.assertTrue(self.wav.exists())


if __name__ == "__main__":
    unittest.main()
