"""File transcription features, exercised without a provider or real audio device."""

import os
import threading
import unittest
from unittest import mock

import api
import cleanup
import filetranscribe as ft
from tests.support import DikteTest, make_wav, tone, silence


class LinkSpeakers(unittest.TestCase):
    def test_the_first_chunk_is_numbered_in_the_order_voices_are_heard(self):
        out = ft.link_speakers([], [(0, 1, "a", "B"), (1, 2, "b", "A"), (2, 3, "c", "B")])
        self.assertEqual([who for *_, who in out], [0, 1, 0])

    def test_labels_swapped_between_chunks_are_put_back(self):
        before = [(0, 10, "x", 0), (10, 20, "y", 1)]
        incoming = [(5, 10, "x", "1"), (10, 20, "y", "0"), (20, 30, "z", "1")]
        out = ft.link_speakers(before, incoming)
        self.assertEqual([who for *_, who in out], [0, 1, 0])

    def test_a_voice_silent_in_the_overlap_is_matched_by_elimination(self):
        before = [(0, 10, "x", 0), (10, 20, "y", 1)]
        incoming = [(15, 20, "y", "0"), (25, 30, "z", "1")]
        out = ft.link_speakers(before, incoming)
        self.assertEqual([who for *_, who in out], [1, 0])

    def test_a_voice_back_after_a_chunk_away_keeps_its_number(self):
        # The chunk before held only voice 1; voice 0 sat it out and is back.
        before = [(480, 540, "b", 1)]
        incoming = [(480, 540, "b", "x"), (600, 700, "a", "y")]
        out = ft.link_speakers(before, incoming, voices=2)
        self.assertEqual([who for *_, who in out], [1, 0])

    def test_a_newcomer_is_never_given_a_number_already_in_use(self):
        before = [(0, 10, "x", 2)]
        incoming = [(5, 10, "x", "a"), (12, 14, "new", "b"), (15, 16, "newer", "c")]
        out = ft.link_speakers(before, incoming, voices=3)
        self.assertEqual([who for *_, who in out], [2, 3, 4])

    def test_a_third_voice_gets_a_number_of_its_own(self):
        before = [(0, 10, "x", 0)]
        incoming = [(5, 10, "x", "0"), (12, 14, "new", "1")]
        out = ft.link_speakers(before, incoming)
        self.assertEqual([who for *_, who in out], [0, 1])


class AWholeFileThatFails(DikteTest):
    """Review focus 2 on the file path: one request that fails costs the
    head start, never the file - and is not sent whole again and again."""

    def setUp(self):
        super().setUp()
        self.source = make_wav(self.path("input.wav"), tone(20.0))
        self.conf = self.config(meeting_transcribe_provider="elevenlabs",
                                elevenlabs_api_key="sk_e")

    def run_file(self, failure):
        """`failure` is what the whole file's request raises, or its answer."""
        worker = ft.FileTranscriber(self.conf)
        done, failed, sent = [], [], []
        self.encoded = []
        worker.finished.connect(lambda *args: done.append(args))
        worker.failed.connect(failed.append)

        def encode(path, workdir, name, aborter=None):
            self.encoded.append(name)
            out = os.path.join(workdir, name)
            with open(path, "rb") as src, open(out, "wb") as dst:
                dst.write(src.read())
            return out

        def speakers(_target, path, **_kwargs):
            sent.append(os.path.basename(path))
            if os.path.basename(path) == "audio.mp3":
                if isinstance(failure, Exception):
                    raise failure
                return failure
            return [(0.0, 1.0, "parça", "A")]

        with mock.patch.object(ft, "_to_wav", side_effect=lambda *a, **k: self.source), \
                mock.patch.object(ft, "_to_mp3", side_effect=encode), \
                mock.patch.object(ft, "DIARIZE_CHUNK_SECONDS", 8), \
                mock.patch.object(ft, "DIARIZE_OVERLAP_SECONDS", 2), \
                mock.patch.object(ft, "RETRY_WAIT", 0), \
                mock.patch.object(ft.shutil, "which", return_value="/usr/bin/ffmpeg"), \
                mock.patch.object(api, "transcribe_speakers", side_effect=speakers):
            worker._work(self.source, True, False, speakers=True)
        return done, failed, sent

    def test_it_goes_in_pieces_after_one_try(self):
        for failure in (api.ApiError("Could not connect: timed out", retryable=True),
                        api.ApiError("HTTP 503: busy", 503, retryable=True),
                        ValueError("start: n/a")):
            with self.subTest(failure=repr(failure)):
                done, failed, sent = self.run_file(failure)
                self.assertEqual(failed, [])
                self.assertEqual(sent.count("audio.mp3"), 1)
                self.assertGreater(len(sent), 1)
                self.assertIn("parça", done[0][0])

    def test_only_the_pieces_answered_are_counted(self):
        import config as cfg
        done, _, sent = self.run_file(api.ApiError("timed out", retryable=True))
        self.assertTrue(done)
        self.assertGreater(cfg.usage_seconds(), 20.0)   # the pieces overlap
        self.assertLess(cfg.usage_seconds(), 40.0)

    def test_a_refused_key_still_stops_it(self):
        done, failed, sent = self.run_file(api.ApiError("HTTP 401: bad key", 401))
        self.assertEqual(sent, ["audio.mp3"])
        self.assertEqual(done, [])
        self.assertIn("bad key", failed[0])

    def test_the_pieces_are_cut_without_encoding_the_file_again(self):
        """An hour of audio is a minute of the encoder, spent once."""
        self.run_file(api.ApiError("timed out", retryable=True))
        self.assertEqual(self.encoded.count("audio.mp3"), 1)

    def test_an_empty_answer_for_the_whole_file_is_the_answer(self):
        """Nothing heard in the whole file is not a reason to pay for it
        again in pieces, only to be told the same."""
        import config as cfg
        done, failed, sent = self.run_file(api.EmptyTranscript("Transcript came back empty."))
        self.assertEqual(sent, ["audio.mp3"])
        self.assertIn("came back empty", failed[0])
        self.assertEqual(cfg.usage_seconds(), 20.0)

    def test_an_answer_that_cannot_be_read_is_counted(self):
        import config as cfg
        self.run_file(ValueError("start: n/a"))
        self.assertGreaterEqual(cfg.usage_seconds(), 40.0)   # the whole, then the pieces

    def test_words_for_only_the_start_of_a_long_file_go_in_pieces(self):
        self.source = make_wav(self.path("long.wav"), tone(150.0))
        done, failed, sent = self.run_file([(0.0, 5.0, "baş", "A")])
        self.assertEqual(failed, [])
        self.assertGreater(len(sent), 1)
        self.assertIn("parça", done[0][0])

    def test_a_long_file_that_goes_quiet_keeps_its_one_answer(self):
        self.source = make_wav(self.path("quiet.wav"), tone(10.0) + silence(140.0))
        done, failed, sent = self.run_file([(0.0, 9.0, "baş", "A")])
        self.assertEqual(sent, ["audio.mp3"])
        self.assertIn("baş", done[0][0])


class Speakers(DikteTest):
    def setUp(self):
        super().setUp()
        # As long as the cues the fake model hands back: one past the end of
        # what it was sent is one no model could have heard.
        self.source = make_wav(self.path("input.wav"), tone(20.0))
        self.conf = self.config(openrouter_api_key="sk-or-test",
                                transcribe_provider="openrouter",
                                openrouter_file_model="microsoft/mai-transcribe-2")

    def run_chain(self, timestamps, heard):
        worker = ft.FileTranscriber(self.conf)
        done = []
        worker.finished.connect(lambda *args: done.append(args))
        with mock.patch.object(ft, "_to_wav", side_effect=lambda *a, **k: self.source), \
                mock.patch.object(ft, "_to_mp3", side_effect=lambda path, *a, **k: path), \
                mock.patch.object(ft.shutil, "which", return_value="/usr/bin/ffmpeg"), \
                mock.patch.object(api, "transcribe_speakers", return_value=heard) as call, \
                mock.patch.object(api, "transcribe_segments",
                                  return_value=[(0.0, 1.0, "plain")]):
            worker._work(self.source, timestamps, False, speakers=True)
        return done, call

    def test_every_timestamped_line_and_cue_says_who_spoke(self):
        done, _ = self.run_chain(True, [(0.0, 1.0, "hi", "A"), (2.0, 3.0, "yo", "B")])
        text, cues = done[0]
        self.assertEqual(text, "[00:00] Speaker 1: hi\n[00:02] Speaker 2: yo")
        self.assertEqual(cues[1], (2.0, 3.0, "Speaker 2: yo"))

    def test_without_timestamps_a_voice_is_one_line_until_it_changes(self):
        done, _ = self.run_chain(False, [(0.0, 1.0, "hi", "A"), (1.0, 2.0, "there", "A"),
                                         (2.0, 3.0, "yo", "B")])
        self.assertEqual(done[0][0], "Speaker 1: hi there\nSpeaker 2: yo")
        self.assertEqual(done[0][1], [])

    def test_a_long_turn_goes_on_in_new_named_lines(self):
        line = "word " * 200
        done, _ = self.run_chain(False, [(float(i), i + 1.0, line, "A") for i in range(20)])
        lines = done[0][0].split("\n")
        self.assertGreater(len(lines), 1)
        self.assertTrue(all(x.startswith("Speaker 1: ") for x in lines))
        self.assertTrue(all(len(x) < ft.CLEANUP_CHUNK_CHARS for x in lines))

    def test_cleanup_is_not_handed_the_meetings_names(self):
        self.conf["meeting_self_name"] = "Zeynep"
        prompt = self.conf.cleanup_prompt(with_timestamps=True, with_speakers=True,
                                          subtitles=True, participants=False)
        self.assertNotIn("Zeynep", prompt)
        self.assertIn("Zeynep", self.conf.cleanup_prompt(with_speakers=True))

    def test_a_model_that_cannot_label_speakers_runs_without_them(self):
        self.conf["openrouter_file_model"] = ""
        done, call = self.run_chain(True, [])
        call.assert_not_called()
        self.assertEqual(done[0][0], "[00:00] plain")

    def test_scribe_labels_the_speakers_of_a_file_itself(self):
        for key, value in (("transcribe_provider", "elevenlabs"),
                           ("elevenlabs_api_key", "sk_e"),
                           ("transcribe_prompt", "Paraşüt")):
            self.conf[key] = value
        done, call = self.run_chain(True, [(0.0, 1.0, "hi", "speaker_1"),
                                           (2.0, 3.0, "yo", "speaker_0")])
        self.assertEqual(done[0][0], "[00:00] Speaker 1: hi\n[00:02] Speaker 2: yo")
        self.assertEqual(call.call_count, 1)
        self.assertEqual(call.call_args.kwargs["prompt"], "Paraşüt")
        self.assertEqual(call.call_args.kwargs["timeout"], ft.whole_timeout(20.0))


class FileRecovery(DikteTest):
    def setUp(self):
        super().setUp()
        self.source = make_wav(self.path("input.wav"), tone(1))
        self.conf = self.config(transcribe_provider="openrouter",
                                openrouter_api_key="test-key")

    def run_file(self, answers, *, chunks=1, timestamps=False, clean=False,
                 clean_call=None, speakers=False):
        worker = ft.FileTranscriber(self.conf)
        done, errors, states = [], [], []
        worker.finished.connect(lambda *args: done.append((*args, worker.error)))
        worker.failed.connect(errors.append)
        worker.progress.connect(states.append)
        method = ("transcribe_speakers" if speakers else
                  "transcribe_segments" if timestamps else "transcribe")
        with mock.patch.object(ft.shutil, "which", return_value="ffmpeg"), \
                mock.patch.object(ft, "_to_wav", return_value=self.source), \
                mock.patch.object(worker, "_chunks", return_value=[
                    (self.source, 10.0 * i, 10.0) for i in range(chunks)]), \
                mock.patch.object(worker, "_wait") as waits, \
                mock.patch.object(api, method, side_effect=answers) as call, \
                mock.patch.object(cleanup, "run", side_effect=clean_call or ["clean"]):
            worker._work(self.source, timestamps, clean, speakers=speakers)
        return worker, done, errors, states, call, waits

    def test_gateway_retry_keeps_the_same_chunk_and_then_continues(self):
        worker, done, errors, _, call, waits = self.run_file(
            [api.ApiError("busy", 503), "first", "second"], chunks=2)
        self.assertEqual(done[0][0], "first second")
        self.assertEqual(worker.error, "")
        self.assertEqual(errors, [])
        self.assertEqual(call.call_count, 3)
        self.assertEqual(call.call_args_list[0].args, call.call_args_list[1].args)
        self.assertEqual(call.call_args.kwargs["timeout"], ft.HOSTED_TIMEOUT)
        waits.assert_called_once_with(ft.RETRY_WAIT)

    def test_permanent_failure_keeps_text_and_reports_error_before_finished(self):
        worker, done, errors, _, call, waits = self.run_file(
            ["first", api.ApiError("bad key", 401)], chunks=2)
        self.assertEqual(done[0][0], "first")
        self.assertIn("bad key", done[0][2])
        self.assertEqual(worker.error, errors[0])
        self.assertEqual(call.call_count, 2)
        waits.assert_not_called()

    def test_cleanup_failure_returns_the_complete_raw_transcript(self):
        _, done, errors, _, _, _ = self.run_file(
            [[(0.2, 0.9, "raw words")]], timestamps=True, clean=True,
            clean_call=[api.ApiError("no credit", 402)])
        self.assertEqual(done[0][0], "[00:00] raw words")
        self.assertEqual(done[0][1], [(0.2, 0.9, "raw words")])
        self.assertIn("no credit", errors[0])

    def test_exhausted_gateway_retries_keep_prior_timestamped_cues(self):
        answers = [[(0.25, 1.25, "first")]] + [api.ApiError("busy", 502)] * ft.RETRIES
        _, done, errors, _, call, waits = self.run_file(
            answers, chunks=2, timestamps=True)
        self.assertEqual(done[0][1], [(0.25, 1.25, "first")])
        self.assertEqual(call.call_count, 1 + ft.RETRIES)
        self.assertEqual(waits.call_count, ft.RETRIES - 1)
        self.assertIn("busy", errors[0])

    def test_connection_timeout_gets_fewer_tries_and_empty_result_is_not_published(self):
        _, done, errors, _, call, _ = self.run_file(
            [api.ApiError("timeout", retryable=True)] * ft.SLOW_RETRIES)
        self.assertEqual(call.call_count, ft.SLOW_RETRIES)
        self.assertLess(ft.SLOW_RETRIES, ft.RETRIES)
        self.assertEqual(done, [])
        self.assertEqual(errors, ["timeout"])

    def test_stop_during_retry_does_not_publish_partial_as_a_success(self):
        worker = ft.FileTranscriber(self.conf)
        def wait(seconds):
            worker.stop()
            worker._check()
        with mock.patch.object(worker, "_wait", side_effect=wait), \
                self.assertRaises(api.Aborted):
            worker._attempt(mock.Mock(side_effect=api.ApiError("busy", 429)), "transcribe")

    def test_wait_finishes_scratch_cleanup_after_the_terminal_signal(self):
        worker = ft.FileTranscriber(self.conf)
        released = threading.Event()
        worker._thread = threading.Thread(target=released.set)
        worker._thread.start()
        worker.wait(1)
        self.assertTrue(released.is_set())
        self.assertFalse(worker.busy)

    def test_speaker_cleanup_and_partial_output_preserve_labels(self):
        self.conf["openrouter_file_model"] = "microsoft/mai-transcribe-2"
        _, done, errors, _, _, _ = self.run_file(
            [[(0.0, 1.0, "hello", "A")], api.ApiError("bad", 400)],
            chunks=2, speakers=True, timestamps=True)
        self.assertEqual(done[0][0], "[00:00] Speaker 1: hello")
        self.assertEqual(done[0][1], [(0.0, 1.0, "Speaker 1: hello")])
        self.assertTrue(errors)


class ChunkAndSubtitleLimits(DikteTest):
    def test_a_compressed_hour_is_limited_by_time_even_below_upload_limit(self):
        path = self.path("small.mp3")
        path.write_bytes(b"small")
        self.assertEqual(ft.chunk_seconds(path, 3600, "openrouter"), 900)

    def target(self, base="https://stt.example/v1",
               model="Systran/faster-whisper-large-v3", provider="custom"):
        return self.config(transcribe_provider=provider, custom_base_url=base,
                           custom_transcribe_model=model,
                           openrouter_api_key="k").transcribe_target()

    def test_every_model_behind_a_tunnel_gets_chunks_it_can_answer_in_time(self):
        """Cloudflare gives up on an answer after 100 seconds. Four minutes
        is answered in about a minute by large-v3 and in seconds by turbo,
        which a quarter of an hour would leave a cold start or a request
        queued ahead of it short of."""
        for model in ("Systran/faster-whisper-large-v3",
                      "deepdml/faster-whisper-large-v3-turbo-ct2",
                      "distil-whisper/distil-large-v3"):
            with self.subTest(model=model):
                self.assertEqual(ft.longest_chunk(self.target(model=model), 900), 240)
                self.assertEqual(ft.longest_chunk(self.target(model=model), 120), 120)

    def test_a_server_of_one_s_own_on_this_machine_is_cut_short_too(self):
        """A tunnel's near end listens on this machine as well, and gives up
        after 100 seconds whatever the address says."""
        for base in ("http://127.0.0.1:8000/v1", "http://[::1]:8000/v1",
                     "http://localhost:8000/v1"):
            with self.subTest(base=base):
                self.assertEqual(ft.longest_chunk(self.target(base=base), 900), 240)

    def test_the_hosted_providers_keep_the_full_length(self):
        """Every cut is a place a word can be lost."""
        self.assertEqual(ft.longest_chunk(self.target(provider="openrouter"), 900), 900)

    def test_speaker_chunks_are_five_minutes_with_one_minute_overlap(self):
        path = make_wav(self.path("input.wav"), silence(1))
        worker = ft.FileTranscriber(self.config())
        target = api.Target("openrouter", "OpenRouter", "key", api.OPENROUTER_URL,
                            "openai/gpt-4o-transcribe")
        with mock.patch.object(ft, "_to_mp3", side_effect=lambda p, *a: p), \
                mock.patch.object(ft, "wav_seconds", return_value=1200), \
                mock.patch.object(ft, "split_wav", return_value=[(path, 0.0)]) as cut:
            worker._chunks(path, self.root, target, False, speakers=True)
        cut.assert_called_once_with(path, self.root, 300, 60)

    def test_a_file_scribe_can_take_whole_goes_up_whole_with_speakers(self):
        """One request numbers the voices once: no chunk can call the same
        person by two numbers, and no cut can lose a word."""
        path = make_wav(self.path("input.wav"), silence(1))
        worker = ft.FileTranscriber(self.config())
        target = api.Target("elevenlabs", "ElevenLabs", "key", api.ELEVENLABS_URL,
                            "scribe_v2")
        encoded = self.path("audio.mp3")
        for timestamps in (False, True):
            with self.subTest(timestamps=timestamps), \
                    mock.patch.object(ft, "_to_mp3", return_value=encoded), \
                    mock.patch.object(ft.os.path, "getsize", return_value=1000), \
                    mock.patch.object(ft, "wav_seconds", return_value=2 * 3600), \
                    mock.patch.object(ft, "split_wav") as cut:
                chunks = worker._chunks(path, self.root, target, timestamps,
                                        speakers=True)
            cut.assert_not_called()
            self.assertEqual(chunks, [(encoded, 0.0, 2 * 3600)])

    def test_without_an_encoder_a_file_is_not_sent_whole(self):
        """The WAV is five times the MP3 and the whole body is held in memory
        on its way up: three hours of it would be a gigabyte."""
        path = make_wav(self.path("input.wav"), silence(1))
        worker = ft.FileTranscriber(self.config())
        target = api.Target("elevenlabs", "ElevenLabs", "key", api.ELEVENLABS_URL,
                            "scribe_v2")
        with mock.patch.object(ft, "_to_mp3", side_effect=lambda p, *a: p), \
                mock.patch.object(ft, "wav_seconds", return_value=3 * 3600), \
                mock.patch.object(ft, "split_wav", return_value=[(path, 0.0)]) as cut:
            worker._chunks(path, self.root, target, True, speakers=True)
        cut.assert_called_once_with(path, self.root, ft.DIARIZE_CHUNK_SECONDS,
                                    ft.DIARIZE_OVERLAP_SECONDS)

    def test_without_speakers_scribe_keeps_the_usual_chunks(self):
        path = make_wav(self.path("input.wav"), silence(1))
        worker = ft.FileTranscriber(self.config())
        target = api.Target("elevenlabs", "ElevenLabs", "key", api.ELEVENLABS_URL,
                            "scribe_v2")
        with mock.patch.object(ft, "_to_mp3", side_effect=lambda p, *a: p), \
                mock.patch.object(ft, "wav_seconds", return_value=1200), \
                mock.patch.object(ft, "split_wav", return_value=[(path, 0.0)]) as cut:
            worker._chunks(path, self.root, target, True)
        cut.assert_called_once_with(path, self.root, ft.MAX_CHUNK_SECONDS,
                                    ft.OVERLAP_SECONDS)

    def test_the_wait_for_one_request_grows_with_what_it_carries(self):
        self.assertEqual(ft.whole_timeout(60), ft.HOSTED_TIMEOUT)
        self.assertEqual(ft.whole_timeout(ft.DIARIZE_CHUNK_SECONDS), ft.HOSTED_TIMEOUT)
        self.assertGreater(ft.whole_timeout(3 * 3600), ft.HOSTED_TIMEOUT)
        self.assertGreater(ft.whole_timeout(3 * 3600), ft.whole_timeout(3600))

    def test_two_voices_in_one_second_keep_their_individual_srt_times(self):
        text = "[00:00] Speaker 1: Yes.\n[00:00] Speaker 2: Right."
        result = ft.to_srt(text, [(0.0, 0.2, "Yes."), (0.5, 0.9, "Right.")])
        self.assertIn("00:00:00,000 --> 00:00:00,200", result)
        self.assertIn("00:00:00,500 --> 00:00:00,900", result)


class FileTabOptions(DikteTest):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make_tab(self, **settings):
        from settings_file import FileTab
        conf = self.config(**settings)
        tab = FileTab(conf)
        tab.load()
        self.addCleanup(tab.close)
        return tab, conf

    def test_only_supported_models_offer_the_speaker_switch(self):
        tab, conf = self.make_tab(transcribe_provider="openrouter",
                                 openrouter_file_model="microsoft/mai-transcribe-2",
                                 file_speakers=True)
        self.assertFalse(tab.file_speakers.isHidden())
        self.assertTrue(tab.entered()["file_speakers"])
        conf["transcribe_provider"] = "groq"
        tab.load()
        self.assertTrue(tab.file_speakers.isHidden())
        # Scribe tells the voices apart itself.
        conf["transcribe_provider"] = "elevenlabs"
        tab.load()
        self.assertFalse(tab.file_speakers.isHidden())

    def test_a_save_elsewhere_shows_the_speaker_switch_without_a_reload(self):
        """The home window keeps its file tab, and its chosen file, across a
        Save: the switch has to follow the provider without a load()."""
        tab, conf = self.make_tab(transcribe_provider="groq")
        tab.file_path = "recording.wav"
        self.assertTrue(tab.file_speakers.isHidden())
        conf["meeting_transcribe_provider"] = "openrouter"
        conf["openrouter_file_model"] = "microsoft/mai-transcribe-2"
        conf["file_speakers"] = True
        tab.sync()
        self.assertFalse(tab.file_speakers.isHidden())
        self.assertTrue(tab.file_speakers.isChecked())
        self.assertEqual(tab.file_path, "recording.wav")

    def test_the_sync_is_not_taken_for_the_user_ticking_a_box(self):
        tab, conf = self.make_tab()
        conf["file_cleanup"] = not conf["file_cleanup"]
        heard = []
        tab.file_cleanup.toggled.connect(heard.append)
        tab.sync()
        self.assertEqual(tab.file_cleanup.isChecked(), conf["file_cleanup"])
        self.assertEqual(heard, [])

    def test_the_speaker_switch_follows_the_provider_files_go_to(self):
        tab, _ = self.make_tab(transcribe_provider="elevenlabs",
                               meeting_transcribe_provider="openrouter",
                               openrouter_file_model="microsoft/mai-transcribe-2")
        self.assertFalse(tab.file_speakers.isHidden())

    def test_the_run_receives_the_speaker_choice(self):
        tab, _ = self.make_tab(transcribe_provider="openai",
                               transcribe_model="gpt-4o-transcribe-diarize",
                               file_speakers=True, file_timestamps=True,
                               file_cleanup=False)
        tab.file_path = "recording.wav"
        with mock.patch.object(tab.transcriber, "start") as start:
            tab._run()
        start.assert_called_once_with("recording.wav", True, False, True)

    def test_partial_result_survives_the_failure_message(self):
        tab, _ = self.make_tab()
        tab._on_finished("[00:00] first", [(0.0, 1.0, "first")])
        tab._on_failed("the next chunk failed")
        self.assertEqual(tab.file_output.toPlainText(), "[00:00] first")
        self.assertTrue(tab.file_save_srt.isEnabled())
        self.assertIn("next chunk", tab.file_status.text())
