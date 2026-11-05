"""The dictation chain end to end, with every outside call faked.

This is the one test that says what a dictation actually does: what gets sent,
what gets pasted, what is written to the history, and what happens to the audio
afterwards. A pull request that reorders any of it shows up here.
"""

import contextlib
import getpass
import io
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from PyQt6.QtCore import Qt

import api
import assistant
import config as cfg
import paste
import paths
import selection
import worker
from tests.support import (
    DikteTest,
    linux_only,
    make_wav,
    restricting_for_real,
    speech,
    windows_only,
)
from tests.test_config import acl_entries


class Chain(DikteTest):
    def setUp(self):
        super().setUp()
        self.conf = self.config(openai_api_key="sk-test",
                                openrouter_api_key="sk-or-test")
        self.wav = make_wav(self.path("clip.wav"), speech(2.0))
        # The levels a real recording of that length would have handed over.
        self.rms = [0.0005] * 40 + [0.2] * 20

    def run_chain(self, ask=False, paste_override=None, duration=2.0,
                  transcript="uh, book it for Thursday",
                  cleaned="Book it for Thursday.",
                  cleanup_error=None, answer=("Booked.", ""), rms=None,
                  clipboard=b"what was there before", stolen=None,
                  profile=None, text=None, assist=None):
        """`stolen` is text another application puts on the clipboard while
        the paste key is going in: the restore must not write over it."""
        pipeline = worker.Pipeline(self.conf)
        done, failures, stages, cancels = [], [], [], []
        pipeline.finished.connect(lambda *args: done.append(args))
        pipeline.failed.connect(failures.append)
        pipeline.stage.connect(stages.append)
        pipeline.cancelled.connect(lambda: cancels.append(True))
        assisted = []
        if assist is not None:
            pipeline.assisted.connect(lambda *args: assisted.append(args))

        cleanup = (mock.Mock(side_effect=cleanup_error) if cleanup_error
                   else mock.Mock(return_value=cleaned))
        # The clipboard as the chain sees it: what was there before, then
        # whatever copy puts there, and `stolen` from the press on.
        board = [clipboard]
        calls = {}
        # The chain reports its own failures on stderr, which a test run has no
        # use for.
        with contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(api, "transcribe", return_value=transcript) as tr, \
                mock.patch.object(api, "cleanup", cleanup), \
                mock.patch.object(assistant, "ask", return_value=answer) as ask_call, \
                mock.patch.object(paste, "copy",
                                  side_effect=lambda text:
                                      board.append(text.encode("utf-8"))) as copy, \
                mock.patch.object(paste, "copy_bytes") as copy_bytes, \
                mock.patch.object(paste, "press",
                                  side_effect=lambda *a, **kw:
                                      board.append(stolen) if stolen is not None
                                      else None) as press, \
                mock.patch.object(paste, "read_clipboard",
                                  side_effect=lambda: board[-1]) as read, \
                mock.patch.object(worker.time, "sleep", lambda seconds: None):
            calls = {"transcribe": tr, "cleanup": cleanup, "ask": ask_call,
                     "copy": copy, "copy_bytes": copy_bytes, "press": press,
                     "read": read}
            options = {} if assist is None else {"assist": assist}
            pipeline._work(self.wav, duration,
                           self.rms if rms is None else rms, ask, paste_override,
                           profile, text, **options)
        return {"done": done, "failures": failures, "stages": stages,
                "cancelled": cancels, "assisted": assisted, **calls}

    # ---- the ordinary run -------------------------------------------------

    def test_the_history_is_trimmed_after_the_paste_not_before(self):
        """A trim rewrites the history file and locks it down anew - a
        fraction of a second on Windows - and once the history is full it
        is paid on every dictation. Before the paste, it was a wait between
        the stop and the words appearing."""
        self.conf["cleanup_enabled"] = False
        order = []
        pipeline = worker.Pipeline(self.conf)
        with contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(api, "transcribe", return_value="book it"), \
                mock.patch.object(paste, "copy"), \
                mock.patch.object(paste, "copy_bytes"), \
                mock.patch.object(paste, "read_clipboard", return_value=None), \
                mock.patch.object(paste, "press",
                                  side_effect=lambda *a, **k: order.append("paste")), \
                mock.patch.object(cfg, "trim_history",
                                  side_effect=lambda *a, **k: order.append("trim")), \
                mock.patch.object(worker.time, "sleep", lambda seconds: None):
            pipeline._work(self.wav, 2.0, self.rms, False)
        self.assertEqual(order, ["paste", "trim"])

    def test_a_trim_that_raises_neither_stops_the_run_nor_the_queue(self):
        """The trim runs after the paste, in the run's last step; whatever it
        raises is said and the run still ends as it should - its recording
        dealt with, the next run started."""
        self.conf["cleanup_enabled"] = False
        pipeline = worker.Pipeline(self.conf)
        done = []
        pipeline.finished.connect(lambda *args: done.append(args))
        second = make_wav(self.path("second.wav"), speech(2.0))
        with contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(api, "transcribe", return_value="book it"), \
                mock.patch.object(paste, "copy"), \
                mock.patch.object(paste, "copy_bytes"), \
                mock.patch.object(paste, "read_clipboard", return_value=None), \
                mock.patch.object(paste, "press"), \
                mock.patch.object(cfg, "trim_history",
                                  side_effect=UnicodeDecodeError("utf-8", b"\xc5", 0, 1, "bad")), \
                mock.patch.object(worker.time, "sleep", lambda seconds: None):
            pipeline.run(self.wav, 2.0, self.rms)
            pipeline._thread.join(timeout=5)
            pipeline.run(second, 2.0, self.rms)
            pipeline._thread.join(timeout=5)
        self.assertFalse(pipeline._draining)
        self.assertFalse(pathlib.Path(self.wav).exists(), "the recording was left behind")
        self.assertFalse(pathlib.Path(second).exists())

    def test_a_command_called_off_before_its_turn_is_not_sent(self):
        """Called off while it waited behind the last one's tail: its turn
        comes with its flag already up, and nothing of it - not the
        transcription, not the command - goes anywhere."""
        pipeline = worker.Pipeline(self.conf)
        cancels = []
        pipeline.cancelled.connect(lambda: cancels.append(True))
        pipeline._stop.set()
        with contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(api, "transcribe", return_value="email finance") as heard, \
                mock.patch.object(assistant, "ask", return_value=("Sent.", "")) as asked:
            pipeline._work(self.wav, 2.0, self.rms, True)
        heard.assert_not_called()
        asked.assert_not_called()
        self.assertEqual(cancels, [True])

    def test_a_run_whose_words_are_in_the_history_is_not_handed_back(self):
        """Once the text is in the history the recording is no longer the
        only copy of it: a quit in the middle of the paste has nothing of
        this run to keep."""
        self.conf["cleanup_enabled"] = False
        pipeline = worker.Pipeline(self.conf)
        pressing, go_on = threading.Event(), threading.Event()
        handed_back, closed = [], threading.Event()

        def press(*args, **kwargs):
            pressing.set()
            go_on.wait(5)

        def close():
            handed_back.extend(pipeline.unfinished())
            closed.set()

        with contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(api, "transcribe", return_value="book it"), \
                mock.patch.object(paste, "copy"), \
                mock.patch.object(paste, "copy_bytes"), \
                mock.patch.object(paste, "read_clipboard", return_value=None), \
                mock.patch.object(paste, "press", side_effect=press), \
                mock.patch.object(worker.time, "sleep", lambda seconds: None):
            pipeline.run(self.wav, 2.0, self.rms)
            self.assertTrue(pressing.wait(5))
            closing = threading.Thread(target=close)
            closing.start()
            self.assertFalse(closed.wait(0.1), "quit passed an in-flight paste")
            go_on.set()
            closing.join(timeout=5)
            pipeline._thread.join(timeout=5)
        self.assertEqual(handed_back, [])

    def test_quitting_after_history_stops_clipboard_and_paste(self):
        """A late result must not type into the app focused after restart."""
        self.conf["cleanup_enabled"] = False
        pipeline = worker.Pipeline(self.conf)
        written, go_on = threading.Event(), threading.Event()
        real_append = cfg.append_history

        def append_then_wait(entry):
            real_append(entry)
            written.set()
            go_on.wait(5)

        with contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(api, "transcribe", return_value="book it"), \
                mock.patch.object(cfg, "append_history", side_effect=append_then_wait), \
                mock.patch.object(paste, "copy") as copy, \
                mock.patch.object(paste, "read_clipboard", return_value=None), \
                mock.patch.object(paste, "press") as press, \
                mock.patch.object(worker.time, "sleep", lambda seconds: None):
            pipeline.run(self.wav, 2.0, self.rms)
            self.assertTrue(written.wait(5))
            pipeline.unfinished()
            go_on.set()
            pipeline._thread.join(timeout=5)

        copy.assert_not_called()
        press.assert_not_called()

    def test_a_dictation_is_transcribed_cleaned_copied_and_pasted(self):
        run = self.run_chain()
        self.assertEqual(run["failures"], [])
        self.assertEqual(run["done"][0],
                         ("uh, book it for Thursday", "Book it for Thursday.", ""))
        run["copy"].assert_called_once_with("Book it for Thursday.")
        run["press"].assert_called_once_with(self.conf["paste_shortcut"])

    def test_the_stages_are_named_as_they_happen(self):
        run = self.run_chain()
        self.assertEqual(run["stages"][:2], ["Transcribing…", "Cleaning up…"])

    def test_cleanup_switched_off_pastes_what_was_heard(self):
        self.conf["cleanup_enabled"] = False
        run = self.run_chain()
        run["cleanup"].assert_not_called()
        run["copy"].assert_called_once_with("uh, book it for Thursday")

    def test_auto_paste_switched_off_only_copies(self):
        self.conf["auto_paste"] = False
        run = self.run_chain()
        run["copy"].assert_called_once()
        run["press"].assert_not_called()

    def test_a_run_asked_for_from_a_terminal_pastes_nowhere(self):
        """The text comes back down the socket; the focused window is nobody's."""
        run = self.run_chain(paste_override=False)
        run["press"].assert_not_called()
        run["copy"].assert_called_once()

    def test_the_clipboard_is_put_back_afterwards(self):
        self.conf["restore_clipboard"] = True
        run = self.run_chain()
        run["copy_bytes"].assert_called_once_with(b"what was there before")

    def test_nothing_goes_back_when_the_clipboard_was_taken_over(self):
        """Another application took ownership while the paste key was going
        in; a blind restore would write over its copy, not ours."""
        self.conf["restore_clipboard"] = True
        run = self.run_chain(stolen=b"copied from elsewhere")
        run["copy_bytes"].assert_not_called()

    def test_nothing_is_put_back_when_the_setting_is_off(self):
        self.conf["restore_clipboard"] = False
        run = self.run_chain()
        run["copy_bytes"].assert_not_called()

    def test_the_transcription_is_told_the_language_and_the_glossary(self):
        self.conf["language"] = "tr"
        self.conf["transcribe_prompt"] = "Paraşüt"
        run = self.run_chain()
        self.assertEqual(run["transcribe"].call_args.kwargs["language"], "tr")
        self.assertEqual(run["transcribe"].call_args.kwargs["prompt"], "Paraşüt")

    # ---- a transcript that arrived while the words were spoken --------------

    def test_a_transcript_that_already_arrived_skips_the_transcription(self):
        run = self.run_chain(text="uh, book it for Thursday")
        self.assertFalse(run["transcribe"].called)
        self.assertEqual(run["done"][0],
                         ("uh, book it for Thursday", "Book it for Thursday.", ""))
        self.assertNotIn("Transcribing…", run["stages"])
        self.assertEqual(cfg.read_history(10)[-1]["model"], "scribe_v2_realtime")

    def test_an_empty_live_transcript_falls_back_to_the_recording(self):
        run = self.run_chain(text="")
        self.assertTrue(run["transcribe"].called)

    # ---- the application's profile -----------------------------------------

    def test_a_profile_s_language_is_what_the_transcription_is_told(self):
        self.conf["language"] = "tr"
        run = self.run_chain(profile={"match": "code", "language": "en"})
        self.assertEqual(run["transcribe"].call_args.kwargs["language"], "en")

    def test_a_profile_s_rules_are_added_to_the_cleanup_instruction(self):
        """Added, not put in place of: the general rules still hold, the
        application's come after them."""
        with mock.patch.object(worker.cleanup, "run",
                               return_value="Cleaned.") as cleaned:
            self.run_chain(profile={"match": "teams", "rules": "Keep it informal."})
        instruction = cleaned.call_args.args[2]
        self.assertTrue(instruction.startswith(self.conf.cleanup_prompt()))
        self.assertTrue(instruction.endswith("Keep it informal."))

    def test_a_profile_s_paste_key_that_would_press_nothing_is_not_used(self):
        run = self.run_chain(profile={"match": "wt", "paste_shortcut": "nonsense"})
        run["press"].assert_called_once_with(self.conf["paste_shortcut"])
        self.assertEqual(run["failures"], [])

    def test_a_live_transcript_is_not_second_guessed_by_the_silence_check(self):
        """The socket heard words; the local level meter's opinion of the
        room is the weaker evidence."""
        run = self.run_chain(text="book it", rms=[0.0005] * 60)
        self.assertEqual(run["failures"], [])
        self.assertEqual(run["done"][0][0], "book it")

    def test_a_kept_recording_never_writes_over_the_last_one(self):
        """Two dictations can fail in the same second now that they queue."""
        pipeline = worker.Pipeline(self.conf)
        first = make_wav(self.path("one.wav"), speech(0.5))
        second = make_wav(self.path("two.wav"), speech(0.5))
        with mock.patch.object(worker.time, "strftime", return_value="20260908-101010"):
            kept = [pipeline._keep(first), pipeline._keep(second)]
        self.assertNotEqual(kept[0], kept[1])
        self.assertTrue(all(os.path.exists(path) for path in kept))

    def test_another_process_cannot_sweep_a_live_claim(self):
        recordings = cfg.RECORDINGS_DIR
        recordings.mkdir(parents=True, exist_ok=True)
        first, second = self.path("first.wav"), self.path("second.wav")
        first.write_bytes(b"RIFF first recording")
        second.write_bytes(b"RIFF second recording")
        gate, release = self.path("claimed"), self.path("release")
        script = r'''
import pathlib, sys, time
import config as cfg
import worker
cfg.RECORDINGS_DIR = pathlib.Path(sys.argv[1])
worker.time.strftime = lambda *_: "20260908-101010"
source, gate, release = map(pathlib.Path, sys.argv[2:5])
if sys.argv[5] == "pause":
    real_move = worker.shutil.move
    def move(src, dst):
        gate.write_text("ready")
        deadline = time.monotonic() + 10
        while not release.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        return real_move(src, dst)
    worker.shutil.move = move
print(worker.Pipeline(None)._keep(str(source)), flush=True)
'''
        command = [sys.executable, "-c", script, str(recordings)]
        a = subprocess.Popen(command + [str(first), str(gate), str(release),
                                        "pause"], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        b = None
        try:
            deadline = time.monotonic() + 5
            while not gate.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(gate.exists(), "first process never claimed its name")
            b = subprocess.Popen(command + [str(second), str(gate),
                                            str(release), "plain"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True)
            time.sleep(0.2)
            blocked = b.poll() is None
        finally:
            release.touch()
        out_a, err_a = a.communicate(timeout=10)
        out_b, err_b = b.communicate(timeout=10)
        self.assertEqual(a.returncode, 0, err_a)
        self.assertEqual(b.returncode, 0, err_b)
        self.assertTrue(blocked, "second process swept a live empty claim")
        destinations = [pathlib.Path(out_a.strip()), pathlib.Path(out_b.strip())]
        self.assertEqual(len(set(destinations)), 2)
        self.assertEqual({path.read_bytes() for path in destinations},
                         {b"RIFF first recording", b"RIFF second recording"})

    def test_a_recording_that_could_not_be_moved_stays_where_it_is(self):
        """The recovery itself can fail: the disk full, the folder refused.
        Deleting the only copy of what was said in the general cleanup took
        the last of it; it stays where it lies and the failure names it."""
        pipeline = worker.Pipeline(self.conf)
        failures = []
        pipeline.failed.connect(failures.append)
        with mock.patch.object(api, "transcribe",
                               side_effect=api.ApiError("offline")), \
                mock.patch.object(cfg, "make_private_dir",
                                  side_effect=PermissionError("denied")):
            pipeline._work(self.wav, 2.0, self.rms, False, None)
        left = pathlib.Path(self.wav).with_name("dikte-kept-clip.wav")
        self.assertTrue(left.exists())
        self.assertIn(str(left), failures[0])

    def test_the_recording_left_behind_is_not_the_sweep_s_to_take(self):
        """What a failure left behind is the only copy of what was said,
        and the user was told where it lies; the startup sweep must never
        take it, however old it sits."""
        pipeline = worker.Pipeline(self.conf)
        failures = []
        pipeline.failed.connect(failures.append)
        with mock.patch.object(api, "transcribe",
                               side_effect=api.ApiError("offline")), \
                mock.patch.object(cfg, "make_private_dir",
                                  side_effect=PermissionError("denied")):
            pipeline._work(self.wav, 2.0, self.rms, False, None)
        left = pathlib.Path(self.wav).with_name("dikte-kept-clip.wav")
        old = time.time() - 3 * 24 * 3600
        os.utime(left, (old, old))
        paths.sweep_temp(older_than=24 * 3600,
                         root=pathlib.Path(self.wav).parent)
        self.assertTrue(left.exists())

    def test_a_last_copy_the_rename_could_not_take_is_spared_anyway(self):
        """The protective rename can fail - a scanner holding the file
        open, a directory gone strange - and the recording is then
        advertised at its scratch name. The path is recorded in the
        recovery ledger, and the sweep spares what the ledger holds:
        what was named to the user is not the sweep's to take, whatever
        its name."""
        pipeline = worker.Pipeline(self.conf)
        failures = []
        pipeline.failed.connect(failures.append)
        real_replace = os.replace

        def refusing(source, destination):
            if pathlib.Path(source) == pathlib.Path(self.wav):
                raise PermissionError("held open by a reader")
            return real_replace(source, destination)

        with mock.patch.object(api, "transcribe",
                               side_effect=api.ApiError("offline")), \
                mock.patch.object(cfg, "make_private_dir",
                                  side_effect=PermissionError("denied")), \
                mock.patch.object(worker.os, "replace", side_effect=refusing):
            pipeline._work(self.wav, 2.0, self.rms, False, None)
        self.assertTrue(pathlib.Path(self.wav).exists())
        self.assertIn(str(self.wav), failures[0])
        self.assertIn(str(pathlib.Path(self.wav).resolve()),
                      cfg.read_recoveries())
        old = time.time() - 3 * 24 * 3600
        os.utime(self.wav, (old, old))
        paths.sweep_temp(older_than=24 * 3600,
                         root=pathlib.Path(self.wav).parent)
        self.assertTrue(pathlib.Path(self.wav).exists())

    def test_a_recording_kept_on_quit_is_spared_the_same_way(self):
        """The quit path's keep: when the move fails, the recording is
        renamed under the kept- name and recorded, and the path the quit
        note names survives the next start."""
        pipeline = worker.Pipeline(self.conf)
        with mock.patch.object(cfg, "make_private_dir",
                               side_effect=PermissionError("denied")):
            kept = pipeline.keep_recording(str(self.wav))
        left = pathlib.Path(self.wav).with_name("dikte-kept-clip.wav")
        self.assertEqual(pathlib.Path(kept), left)
        self.assertTrue(left.exists())
        self.assertIn(str(left.resolve()), cfg.read_recoveries())
        old = time.time() - 3 * 24 * 3600
        os.utime(left, (old, old))
        paths.sweep_temp(older_than=24 * 3600,
                         root=pathlib.Path(self.wav).parent)
        self.assertTrue(left.exists())

    def test_keep_audio_that_cannot_move_leaves_the_recording(self):
        """The same deletion on the keeping path: kept means kept, not
        deleted when the keeping did not work."""
        self.conf["keep_audio"] = True
        pipeline = worker.Pipeline(self.conf)
        with mock.patch.object(api, "transcribe", return_value="hello"), \
                mock.patch.object(api, "cleanup", return_value="Hello."), \
                mock.patch.object(paste, "read_clipboard", return_value=None), \
                mock.patch.object(cfg, "make_private_dir",
                                  side_effect=PermissionError("denied")):
            pipeline._work(self.wav, 2.0, self.rms, False, None)
        left = pathlib.Path(self.wav).with_name("dikte-kept-clip.wav")
        self.assertTrue(left.exists())

    def test_a_claim_left_by_a_crash_is_swept_before_the_next_name(self):
        """Power lost between claiming a name and moving the recording
        leaves an empty claim among the kept ones; an empty WAV is never a
        recording, and left standing it pushes every later one a name
        further out."""
        cfg.make_private_dir(cfg.RECORDINGS_DIR)
        residue = cfg.RECORDINGS_DIR / "20260101-000000.wav"
        residue.touch()
        pipeline = worker.Pipeline(self.conf)
        with mock.patch.object(worker.time, "strftime",
                               return_value="20260101-000000"):
            kept = pipeline.keep_recording(str(self.wav))
        self.assertEqual(pathlib.Path(kept).name, "20260101-000000.wav")
        # The claim is gone and the name holds the real recording, alone.
        self.assertGreater(residue.stat().st_size, 0)
        self.assertEqual(list(cfg.RECORDINGS_DIR.glob("*.wav")),
                         [pathlib.Path(kept)])

    def test_the_sweep_leaves_a_claim_that_is_still_being_filled(self):
        """One keeper has claimed a name and is moving its recording into
        it; the next keeper's sweep took the half-second-old claim for a
        crashed one's leftover, deleted it, and used the name - the same
        one-recording loss the claim was built to prevent."""
        first = make_wav(self.path("one.wav"), speech(0.5))
        second = make_wav(self.path("two.wav"), speech(0.5))
        originals = [pathlib.Path(first).read_bytes(),
                     pathlib.Path(second).read_bytes()]
        gate = threading.Barrier(2, timeout=3)
        real_move = worker.shutil.move

        def scheduled_move(source, destination):
            try:
                gate.wait()
            except threading.BrokenBarrierError:
                pass
            return real_move(source, destination)

        kept, errors = [], []

        def keep(path):
            try:
                kept.append(worker.Pipeline(self.conf).keep_recording(path))
            except BaseException as exc:   # noqa: BLE001 - reported, not raised
                errors.append(exc)

        with mock.patch.object(worker.shutil, "move", side_effect=scheduled_move), \
                mock.patch.object(worker.time, "strftime",
                                  return_value="20260908-121212"):
            threads = [threading.Thread(target=keep, args=(str(path),))
                       for path in (first, second)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=8)
        self.assertEqual(errors, [])
        self.assertNotEqual(kept[0], kept[1])
        preserved = {pathlib.Path(path).read_bytes() for path in kept}
        self.assertEqual(preserved, set(originals))

    def test_a_failed_claim_cannot_drop_another_keeper_s_protection(self):
        """A second keeper that bumps into a taken name used to drop that
        name's protection on its way past; the first keeper's half-filled
        claim was then swept and the name reused, its recording written
        over. Three recordings, two pipelines, one held move."""
        sources = [make_wav(self.path(f"{name}.wav"), speech(0.5))
                   for name in ("one", "two", "three")]
        originals = {pathlib.Path(path).read_bytes() for path in sources}
        first_moving = threading.Event()
        first_may_finish = threading.Event()
        real_move = worker.shutil.move

        def scheduled_move(source, destination):
            if str(source) == str(sources[0]):
                first_moving.set()
                first_may_finish.wait(5)
            return real_move(source, destination)

        kept, errors = [], []

        def keep(index):
            try:
                kept.append(worker.Pipeline(self.conf).keep_recording(
                    str(sources[index])))
            except BaseException as exc:   # noqa: BLE001 - reported, not raised
                errors.append(exc)

        with mock.patch.object(worker.shutil, "move", side_effect=scheduled_move), \
                mock.patch.object(worker.time, "strftime",
                                  return_value="20260909-121212"):
            first = threading.Thread(target=keep, args=(0,))
            first.start()
            self.assertTrue(first_moving.wait(3))    # claimed, being filled
            second = threading.Thread(target=keep, args=(1,))
            second.start()
            second.join(timeout=5)                   # bumped to -2, done
            third = threading.Thread(target=keep, args=(2,))
            third.start()
            third.join(timeout=5)                    # must not take the name
            first_may_finish.set()
            first.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertEqual(len(kept), 3)
        self.assertEqual(len({pathlib.Path(path).name for path in kept}), 3,
                         [pathlib.Path(path).name for path in kept])
        preserved = {pathlib.Path(path).read_bytes() for path in kept}
        self.assertEqual(preserved, originals)

    def test_a_recording_kept_but_not_locked_down_is_still_reported(self):
        """The move is the part that keeps it; the lock on it is hygiene.
        Reported as nowhere when the lock refused, the recording was kept
        and the failure said no path at all."""
        pipeline = worker.Pipeline(self.conf)
        with mock.patch.object(cfg, "restrict_to_owner",
                               side_effect=OSError("acl refused")):
            kept = pipeline.keep_recording(str(self.wav))
        self.assertTrue(kept)
        self.assertTrue(pathlib.Path(kept).exists())

    def test_two_pipelines_keep_their_recordings_apart_in_the_same_second(self):
        """The dictation's and the agent's pipeline can each keep a recording
        in the same second; the name-pick and the move are one step shared
        between them, or two picks that each saw the other's file not there
        yet write one over the other."""
        first = make_wav(self.path("one.wav"), speech(0.5))
        second = make_wav(self.path("two.wav"), speech(0.5))
        gate = threading.Barrier(2, timeout=3)
        real_move = worker.shutil.move

        def scheduled_move(source, destination):
            try:
                gate.wait()
            except threading.BrokenBarrierError:
                pass   # the shared step already put one of us after the other
            return real_move(source, destination)

        kept, errors = [], []

        def keep(path):
            try:
                kept.append(worker.Pipeline(self.conf).keep_recording(path))
            except BaseException as exc:   # noqa: BLE001 - reported, not raised
                errors.append(exc)

        with mock.patch.object(worker.shutil, "move", side_effect=scheduled_move), \
                mock.patch.object(worker.time, "strftime",
                                  return_value="20260908-101010"):
            threads = [threading.Thread(target=keep, args=(str(path),))
                       for path in (first, second)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=8)
        self.assertEqual(errors, [])
        self.assertNotEqual(kept[0], kept[1])
        self.assertTrue(all(os.path.exists(path) for path in kept))

    def test_a_profile_s_paste_key_is_the_one_pressed(self):
        run = self.run_chain(profile={"match": "wt", "paste_shortcut": "ctrl+shift+v"})
        run["press"].assert_called_once_with("ctrl+shift+v")

    def test_a_profile_with_nothing_filled_in_changes_nothing(self):
        self.conf["language"] = "tr"
        with mock.patch.object(worker.cleanup, "run",
                               return_value="Cleaned.") as cleaned:
            run = self.run_chain(profile={"match": "code", "language": "",
                                          "rules": " ", "paste_shortcut": ""})
        self.assertEqual(run["transcribe"].call_args.kwargs["language"], "tr")
        self.assertEqual(cleaned.call_args.args[2], self.conf.cleanup_prompt())
        run["press"].assert_called_once_with(self.conf["paste_shortcut"])

    # ---- silence and stock phrases ----------------------------------------

    def test_room_tone_costs_no_api_call(self):
        run = self.run_chain(rms=[0.00001] * 60)
        run["transcribe"].assert_not_called()
        self.assertIn("No speech", run["failures"][0])

    def test_the_silence_check_can_be_switched_off(self):
        self.conf["skip_silent"] = False
        run = self.run_chain(rms=[0.00001] * 60)
        run["transcribe"].assert_called_once()

    def test_a_stock_phrase_from_a_short_clip_is_thrown_away(self):
        run = self.run_chain(duration=2.0, transcript="Altyazı M.K.")
        self.assertIn("stock phrase", run["failures"][0])
        run["copy"].assert_not_called()

    def test_the_hallucination_filter_can_be_switched_off(self):
        self.conf["filter_hallucinations"] = False
        run = self.run_chain(duration=2.0, transcript="Altyazı M.K.")
        run["copy"].assert_called_once()

    # ---- when something goes wrong ----------------------------------------

    def test_a_failed_cleanup_still_pastes_the_transcript(self):
        run = self.run_chain(cleanup_error=api.ApiError("rate limited"))
        _raw, text, warning = run["done"][0]
        self.assertEqual(text, "uh, book it for Thursday")
        self.assertIn("rate limited", warning)
        run["copy"].assert_called_once_with("uh, book it for Thursday")

    def test_a_failed_cleanup_is_never_silent(self):
        """A rejected key would otherwise look like dictation that works."""
        run = self.run_chain(cleanup_error=api.ApiError("bad key"))
        self.assertTrue(run["done"][0][2])
        self.assertEqual(cfg.read_history()[0]["cleanup_error"], "bad key")

    def test_a_cleanup_that_changed_a_figure_pastes_what_was_heard(self):
        """A changed amount reads well and is wrong, and nothing else would
        notice it in a finance email."""
        run = self.run_chain(transcript="fiyat 3,60 TL olacak",
                             cleaned="Fiyat 3,75 TL olacak.")
        _raw, text, warning = run["done"][0]
        self.assertEqual(text, "fiyat 3,60 TL olacak")
        self.assertIn("3,75", warning)
        run["copy"].assert_called_once_with("fiyat 3,60 TL olacak")
        self.assertIn("3,75", cfg.read_history()[0]["cleanup_error"])

    def test_a_cleanup_that_wrote_said_figures_in_digits_is_kept(self):
        run = self.run_chain(transcript="yüzde on iki buçuk", cleaned="%12,5")
        _raw, text, warning = run["done"][0]
        self.assertEqual((text, warning), ("%12,5", ""))

    def test_a_dictation_elevenlabs_heard_is_counted(self):
        self.conf["transcribe_provider"] = "elevenlabs"
        self.conf["elevenlabs_api_key"] = "sk_e"
        self.run_chain(duration=12.5)
        self.assertEqual(cfg.usage_seconds(), 12.5)

    def test_a_dictation_heard_live_is_counted_by_the_socket_not_here(self):
        """The socket counts the sound it carried, so a session that failed
        is paid for too; counted here as well, it would count twice."""
        self.run_chain(duration=8.0, text="heard while spoken")
        self.assertEqual(cfg.usage_seconds(), 0)

    def test_a_dictation_answered_with_nothing_is_counted(self):
        """An empty answer is an answer, and billed."""
        self.conf["transcribe_provider"] = "elevenlabs"
        self.conf["elevenlabs_api_key"] = "sk_e"
        pipeline = worker.Pipeline(self.conf)
        with contextlib.redirect_stderr(io.StringIO()), mock.patch.object(
                api, "transcribe", side_effect=api.EmptyTranscript("empty")):
            pipeline._work(self.wav, 6.0, self.rms, False, None)
        self.assertEqual(cfg.usage_seconds(), 6.0)

    def test_a_figure_warning_is_known_in_either_language(self):
        """The language can change between a run and the reading of its
        warning."""
        english = worker.figure_warning(["3,75"])
        with mock.patch.object(worker.i18n, "_lang", "tr"):
            turkish = worker.figure_warning(["3,75"])
            self.assertTrue(worker.is_figure_warning(english))
        self.assertNotEqual(english, turkish)
        self.assertTrue(worker.is_figure_warning(turkish))
        self.assertFalse(worker.is_figure_warning("rate limited"))

    def test_other_providers_and_failures_are_not_counted(self):
        self.run_chain(duration=12.5)
        self.conf["transcribe_provider"] = "elevenlabs"
        self.conf["elevenlabs_api_key"] = "sk_e"
        pipeline = worker.Pipeline(self.conf)
        with mock.patch.object(api, "transcribe", side_effect=api.ApiError("no credit")):
            pipeline._work(self.wav, 2.0, self.rms, False, None)
        self.assertEqual(cfg.usage_seconds(), 0)

    def test_the_figures_are_checked_against_what_was_said(self):
        """The local pass turns "virgül" into a comma before the cleanup sees
        the text; the figures are read from the words as they were said."""
        self.conf["spoken_punctuation"] = True
        run = self.run_chain(transcript="birim fiyat üç virgül altmış lira",
                             cleaned="Birim fiyat 3,60 TL.")
        _raw, text, warning = run["done"][0]
        self.assertEqual((text, warning), ("Birim fiyat 3,60 TL.", ""))

    def test_the_changed_figures_are_named_apart(self):
        """A decimal comma inside the list would read as one more figure."""
        run = self.run_chain(transcript="fiyat 3,60 TL olacak",
                             cleaned="Fiyat 3,75 TL olacak.")
        self.assertIn("3,75 · 3,60", run["done"][0][2])

    def test_a_failed_transcription_ends_the_run(self):
        pipeline = worker.Pipeline(self.conf)
        failures = []
        pipeline.failed.connect(failures.append)
        with mock.patch.object(api, "transcribe",
                               side_effect=api.ApiError("no credit")), \
                mock.patch.object(paste, "copy") as copy:
            pipeline._work(self.wav, 2.0, self.rms, False, None)
        self.assertIn("no credit", failures[0])
        copy.assert_not_called()

    def test_a_clipboard_that_will_not_take_it(self):
        pipeline = worker.Pipeline(self.conf)
        failures = []
        pipeline.failed.connect(failures.append)
        with mock.patch.object(api, "transcribe", return_value="hello"), \
                mock.patch.object(api, "cleanup", return_value="Hello."), \
                mock.patch.object(paste, "read_clipboard", return_value=None), \
                mock.patch.object(paste, "copy",
                                  side_effect=paste.PasteError("no wl-copy")):
            pipeline._work(self.wav, 2.0, self.rms, False, None)
        self.assertIn("wl-copy", failures[0])

    def test_a_paste_that_fails_has_already_put_the_text_in_the_history(self):
        """The history was written after the paste, so a clipboard that
        would not take the text lost it: not on the clipboard, not in the
        history, and the audio thrown away underneath. The text is in the
        history before the clipboard is touched, and the History tab can
        copy it from there."""
        pipeline = worker.Pipeline(self.conf)
        failures = []
        pipeline.failed.connect(failures.append)
        with mock.patch.object(api, "transcribe", return_value="hello"), \
                mock.patch.object(api, "cleanup", return_value="Hello."), \
                mock.patch.object(paste, "read_clipboard", return_value=None), \
                mock.patch.object(paste, "copy",
                                  side_effect=paste.PasteError("no wl-copy")):
            pipeline._work(self.wav, 2.0, self.rms, False, None)
        self.assertIn("wl-copy", failures[0])
        self.assertEqual(cfg.read_history()[0]["text"], "Hello.")
        # The text is safe, so the audio is not: nothing to keep it for.
        self.assertFalse(cfg.RECORDINGS_DIR.exists())

    def test_a_failed_transcription_keeps_the_recording_whatever_the_setting_says(self):
        """It is the only copy of what was said, and the File tab can try
        again from it. The failure names where it went."""
        pipeline = worker.Pipeline(self.conf)
        failures = []
        pipeline.failed.connect(failures.append)
        with mock.patch.object(api, "transcribe",
                               side_effect=api.ApiError("no credit")):
            pipeline._work(self.wav, 2.0, self.rms, False, None)
        self.assertFalse(os.path.exists(self.wav))
        kept = list(cfg.RECORDINGS_DIR.iterdir())
        self.assertEqual(len(kept), 1)
        self.assertIn("no credit", failures[0])
        self.assertIn(str(kept[0]), failures[0])

    def test_a_run_nobody_wanted_keeps_nothing(self):
        """Silence and a stock phrase are not failures worth an audio file."""
        self.run_chain(rms=[0.00001] * 60)
        self.assertFalse(cfg.RECORDINGS_DIR.exists())

    def test_an_unexpected_error_is_reported_rather_than_swallowed(self):
        pipeline = worker.Pipeline(self.conf)
        failures = []
        pipeline.failed.connect(failures.append)
        with mock.patch.object(api, "transcribe", side_effect=ValueError("oh dear")), \
                mock.patch("traceback.print_exc"):
            pipeline._work(self.wav, 2.0, self.rms, False, None)
        self.assertIn("oh dear", failures[0])

    # ---- handing it to an agent -------------------------------------------

    def test_a_command_goes_to_the_agent_and_the_answer_comes_back(self):
        run = self.run_chain(ask=True)
        run["ask"].assert_called_once()
        self.assertEqual(run["ask"].call_args.args[0], "uh, book it for Thursday")
        run["copy"].assert_called_once_with("Booked.")

    def test_a_command_is_not_cleaned_up_first_by_default(self):
        """The agent reads through the filler words without help."""
        run = self.run_chain(ask=True)
        run["cleanup"].assert_not_called()

    def test_a_command_can_be_cleaned_up_if_you_want(self):
        self.conf["assistant_cleanup"] = True
        run = self.run_chain(ask=True)
        run["cleanup"].assert_called_once()
        self.assertEqual(run["ask"].call_args.args[0], "Book it for Thursday.")

    def test_a_denied_tool_arrives_beside_the_answer(self):
        run = self.run_chain(ask=True, answer=("Booked.", "It could not use: Bash"))
        self.assertIn("Bash", run["done"][0][2])

    def test_the_agent_has_its_own_paste_setting(self):
        self.conf["assistant_paste"] = False
        run = self.run_chain(ask=True)
        run["press"].assert_not_called()

    def test_a_command_that_was_cancelled(self):
        pipeline = worker.Pipeline(self.conf)
        cancels = []
        pipeline.cancelled.connect(lambda: cancels.append(True))
        with mock.patch.object(api, "transcribe", return_value="hello"), \
                mock.patch.object(assistant, "ask", side_effect=assistant.Cancelled):
            pipeline._work(self.wav, 2.0, self.rms, True, None)
        self.assertEqual(cancels, [True])

    def test_an_agent_that_is_not_installed(self):
        pipeline = worker.Pipeline(self.conf)
        failures = []
        pipeline.failed.connect(failures.append)
        with mock.patch.object(api, "transcribe", return_value="hello"), \
                mock.patch.object(assistant, "ask",
                                  side_effect=assistant.AssistantError("no claude")):
            pipeline._work(self.wav, 2.0, self.rms, True, None)
        self.assertIn("no claude", failures[0])

    # ---- the words for the marks -------------------------------------------

    def test_a_spoken_mark_is_swapped_before_the_cleanup_model_sees_it(self):
        run = self.run_chain(transcript="randevu yarın nokta",
                             cleaned="Randevu yarın.")
        run["cleanup"].assert_called_once()
        self.assertEqual(run["cleanup"].call_args.args[0], "randevu yarın.")
        run["copy"].assert_called_once_with("Randevu yarın.")

    def test_the_history_keeps_the_raw_and_carries_the_swapped_text(self):
        self.run_chain(transcript="randevu yarın nokta", cleaned="Randevu yarın.")
        row = cfg.read_history()[0]
        self.assertEqual(row["raw"], "randevu yarın nokta")
        self.assertEqual(row["text"], "Randevu yarın.")

    def test_a_spoken_mark_is_swapped_even_when_cleanup_is_off(self):
        self.conf["cleanup_enabled"] = False
        run = self.run_chain(transcript="randevu yarın nokta")
        run["cleanup"].assert_not_called()
        run["copy"].assert_called_once_with("randevu yarın.")
        self.assertEqual(run["done"][0],
                         ("randevu yarın nokta", "randevu yarın.", ""))

    def test_the_local_pass_survives_a_cleanup_that_failed(self):
        run = self.run_chain(transcript="randevu yarın nokta",
                             cleanup_error=api.ApiError("rate limited"))
        _raw, text, warning = run["done"][0]
        self.assertEqual(text, "randevu yarın.")
        self.assertIn("rate limited", warning)

    def test_the_spoken_words_can_be_switched_off(self):
        """Off, the transcript is byte for byte what it always was."""
        self.conf["spoken_punctuation"] = False
        run = self.run_chain(transcript="randevu yarın nokta",
                             cleaned="Randevu yarın.")
        self.assertEqual(run["cleanup"].call_args.args[0],
                         "randevu yarın nokta")
        self.conf["cleanup_enabled"] = False
        run = self.run_chain(transcript="randevu yarın nokta")
        run["copy"].assert_called_once_with("randevu yarın nokta")
        self.assertEqual(run["done"][0],
                         ("randevu yarın nokta", "randevu yarın nokta", ""))

    def test_extra_spoken_words_come_from_the_config(self):
        self.conf["spoken_punctuation_extra"] = "bitti=."
        run = self.run_chain(transcript="tamam bitti", cleaned="Tamam.")
        self.assertEqual(run["cleanup"].call_args.args[0], "tamam.")

    def test_the_spoken_words_follow_the_speech_language(self):
        """Which words are swapped is decided by the speech language the
        dictation is transcribed as, not by the interface language."""
        self.conf["language"] = "en"
        self.conf["cleanup_enabled"] = False
        run = self.run_chain(transcript="randevu yarın nokta")
        run["copy"].assert_called_once_with("randevu yarın nokta")
        self.conf["language"] = "auto"      # not a listed language: both sets
        self.conf["cleanup_enabled"] = True
        run = self.run_chain(transcript="randevu yarın nokta",
                             cleaned="Randevu yarın.")
        self.assertEqual(run["cleanup"].call_args.args[0], "randevu yarın.")

    def test_a_command_to_the_agent_keeps_its_spoken_words(self):
        run = self.run_chain(ask=True, transcript="hello nokta")
        run["ask"].assert_called_once()
        self.assertEqual(run["ask"].call_args.args[0], "hello nokta")

    # ---- what is left behind ----------------------------------------------

    def test_the_run_is_written_to_the_history(self):
        self.run_chain()
        row = cfg.read_history()[0]
        self.assertEqual(row["raw"], "uh, book it for Thursday")
        self.assertEqual(row["text"], "Book it for Thursday.")
        self.assertEqual(row["duration"], 2.0)
        self.assertEqual(row["model"], self.conf.transcribe_target().model)
        self.assertEqual(row["mode"], "")

    def test_a_command_is_recorded_as_one(self):
        self.run_chain(ask=True)
        row = cfg.read_history()[0]
        self.assertEqual(row["mode"], "ask")
        self.assertEqual(row["question"], "uh, book it for Thursday")
        self.assertEqual(row["text"], "Booked.")

    def test_the_history_is_kept_to_its_limit(self):
        self.conf["history_limit"] = 2
        for _ in range(4):
            self.wav = make_wav(self.path("clip.wav"), speech(2.0))
            self.run_chain()
        self.assertEqual(len(cfg.read_history()), 2)

    def test_the_recording_is_deleted_when_it_is_done_with(self):
        self.run_chain()
        self.assertFalse(os.path.exists(self.wav))

    def test_the_recording_is_kept_when_the_setting_says_so(self):
        self.conf["keep_audio"] = True
        self.run_chain()
        self.assertFalse(os.path.exists(self.wav))
        self.assertEqual(len(list(cfg.RECORDINGS_DIR.iterdir())), 1)

    def test_the_recording_goes_even_when_the_run_failed(self):
        self.run_chain(rms=[0.00001] * 60)
        self.assertFalse(os.path.exists(self.wav))

    def kept_recording(self):
        """A run that keeps its audio, and the file it landed in."""
        self.conf["keep_audio"] = True
        self.run_chain()
        return next(cfg.RECORDINGS_DIR.iterdir())

    @linux_only
    def test_a_kept_recording_is_readable_by_nobody_else(self):
        """A whole conversation's worth of audio, on a machine other people
        can log into."""
        self.assertEqual(self.kept_recording().stat().st_mode & 0o777, 0o600)

    @windows_only
    def test_a_kept_recording_is_readable_by_nobody_else_on_windows(self):
        self.enterContext(restricting_for_real())
        kept = self.kept_recording()
        entries = acl_entries(kept)
        self.assertTrue(entries)
        self.assertEqual([e for e in entries if "(I)" in e], [],
                         "an inherited entry can reach past this account")
        self.assertTrue([e for e in entries
                         if getpass.getuser().lower() in e.lower()],
                        "the account that owns the recording cannot read it")

    @linux_only
    def test_the_recordings_directory_is_kept_to_the_account(self):
        self.kept_recording()
        self.assertEqual(cfg.RECORDINGS_DIR.stat().st_mode & 0o777, 0o700)


class Queue(DikteTest):
    """A run started while one is going waits its turn rather than being
    dropped, on the one thread, in the order it was spoken."""

    def test_runs_are_worked_in_order_on_one_thread(self):
        pipeline = worker.Pipeline(self.config())
        worked, threads = [], set()
        started = threading.Event()

        def work(wav_path, *args, **kwargs):
            threads.add(threading.get_ident())
            started.wait(5)
            worked.append(wav_path)

        with mock.patch.object(pipeline, "_work", side_effect=work):
            pipeline.run("first.wav", 1.0)
            pipeline.run("second.wav", 1.0)
            started.set()
            pipeline._thread.join(timeout=5)
        self.assertEqual(worked, ["first.wav", "second.wav"])
        self.assertEqual(len(threads), 1)
        self.assertFalse(pipeline.busy)

    def test_queued_job_keeps_submission_settings_and_profile(self):
        conf = self.config(language="tr", profiles=[{"rules": "first"}])
        pipeline = worker.Pipeline(conf)
        gate, entered = threading.Event(), threading.Event()
        seen = []
        profile = {"rules": "original"}

        def work(path, *args):
            if path == "first.wav":
                entered.set()
                gate.wait(5)
            snapshot = args[-1]
            seen.append((path, snapshot["language"],
                         snapshot["profiles"][0]["rules"], args[-3]["rules"]))

        with mock.patch.object(pipeline, "_work", side_effect=work):
            pipeline.run("first.wav", 1.0, profile=profile)
            self.assertTrue(entered.wait(5))
            pipeline.run("second.wav", 1.0, profile=profile)
            conf["language"] = "en"
            conf["profiles"][0]["rules"] = "changed"
            profile["rules"] = "changed"
            gate.set()
            pipeline._thread.join(timeout=5)
        self.assertEqual(seen, [("first.wav", "tr", "first", "original"),
                                ("second.wav", "tr", "first", "original")])

    def test_queued_local_job_targets_its_original_server_settings(self):
        conf = self.config(transcribe_provider="local", local_model="model-A",
                           local_threads=2, local_gpu=False,
                           skip_silent=False, cleanup_enabled=False,
                           auto_paste=False, restore_clipboard=False)
        pipeline = worker.Pipeline(conf)
        gate, entered = threading.Event(), threading.Event()
        original_work = pipeline._work
        targets = []
        wav = make_wav(self.path("local.wav"), speech(2.0))

        def work(path, *args):
            if path == "first.wav":
                entered.set()
                gate.wait(5)
                return
            return original_work(path, *args)

        def transcribe(target, *_args, **_kwargs):
            targets.append(target)
            return "spoken words"

        with mock.patch.object(pipeline, "_work", side_effect=work), \
                mock.patch.object(api, "transcribe", side_effect=transcribe), \
                mock.patch.object(cfg, "append_history"), \
                mock.patch.object(paste, "copy"), \
                mock.patch.object(worker, "_sweep_empty_claims"):
            pipeline.run("first.wav", 1.0)
            self.assertTrue(entered.wait(5))
            pipeline.run(wav, 2.0)
            conf["local_model"] = "model-B"
            conf["local_threads"] = 8
            conf.apply_local()  # Settings changed while the second job waited.
            gate.set()
            pipeline._thread.join(timeout=5)
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0].local_settings["model"], "model-A")
        self.assertEqual(targets[0].local_settings["threads"], 2)

    def test_a_run_arriving_as_the_last_ends_is_not_left_behind(self):
        pipeline = worker.Pipeline(self.config())
        worked = []
        with mock.patch.object(pipeline, "_work",
                               side_effect=lambda path, *a, **k: worked.append(path)):
            pipeline.run("first.wav", 1.0)
            pipeline._thread.join(timeout=5)
            pipeline.run("second.wav", 1.0)
            pipeline._thread.join(timeout=5)
        self.assertEqual(worked, ["first.wav", "second.wav"])


    def test_what_is_left_unfinished_is_handed_back_and_not_started(self):
        """A quit takes the recordings the pipeline will not finish now: the
        one being worked on and every one waiting its turn, out of the
        queue, so none is started after they have been kept."""
        pipeline = worker.Pipeline(self.config())
        gate, started, worked = threading.Event(), threading.Event(), []

        def work(wav_path, *args, **kwargs):
            worked.append(wav_path)
            started.set()
            gate.wait(5)

        one, two = str(self.path("one.wav")), str(self.path("two.wav"))
        for path in (one, two):
            pathlib.Path(path).write_bytes(b"RIFF")
        with mock.patch.object(pipeline, "_work", side_effect=work):
            pipeline.run(one, 1.0)
            self.assertTrue(started.wait(5))
            pipeline.run(two, 1.0)
            self.assertEqual(pipeline.unfinished(), [one, two])
            gate.set()
            pipeline._thread.join(timeout=5)
        self.assertEqual(worked, [one])

    def test_a_recording_already_moved_is_not_handed_back(self):
        """A run that failed has already kept its recording among the kept
        ones: the quit would name a path that is no longer there, and
        record it against the sweep."""
        pipeline = worker.Pipeline(self.config())
        gate, started = threading.Event(), threading.Event()
        gone = str(self.path("moved-by-its-failure.wav"))

        def work(wav_path, *args, **kwargs):
            started.set()
            gate.wait(5)

        with mock.patch.object(pipeline, "_work", side_effect=work):
            pipeline.run(gone, 1.0)
            self.assertTrue(started.wait(5))
            self.assertEqual(pipeline.unfinished(), [])
            gate.set()
            pipeline._thread.join(timeout=5)

    def test_a_job_that_raises_does_not_stop_the_queue_behind_it(self):
        """A job the pipeline could not finish is that job's failure: the
        thread that raised used to die with the queue marked busy, and every
        dictation after it waited for good without a word."""
        pipeline = worker.Pipeline(self.config())
        worked = []

        def work(wav_path, *args, **kwargs):
            worked.append(wav_path)
            if wav_path == "one.wav":
                raise ValueError("a byte the history could not decode")

        with mock.patch.object(pipeline, "_work", side_effect=work), \
                contextlib.redirect_stderr(io.StringIO()):
            pipeline.run("one.wav", 1.0)
            pipeline._thread.join(timeout=5)
            pipeline.run("two.wav", 1.0)
            pipeline._thread.join(timeout=5)
        self.assertEqual(worked, ["one.wav", "two.wav"])
        self.assertFalse(pipeline._draining)

    def test_a_job_that_raises_is_answered_as_a_failure(self):
        """Unanswered, the run left the machine busy, and the next run's
        text went to the waiter of the one that raised: every job the
        queue takes ends in finished, failed or cancelled."""
        pipeline = worker.Pipeline(self.config())
        failures = []
        # Heard on the worker's thread itself: the test runs no event loop
        # for a queued signal to arrive through.
        pipeline.failed.connect(failures.append, Qt.ConnectionType.DirectConnection)
        with mock.patch.object(pipeline, "_work",
                               side_effect=TypeError("a setting of the wrong type")), \
                contextlib.redirect_stderr(io.StringIO()):
            pipeline.run("one.wav", 1.0)
            pipeline._thread.join(timeout=5)
        self.assertEqual(len(failures), 1)
        self.assertIn("a setting of the wrong type", failures[0])

    def test_a_cancel_does_not_reach_the_command_after_it(self):
        """The cancelled command's own thread can still be at its tail - its
        recording being kept, a slow lock-down - when the next command is
        delivered: that one runs under a flag of its own, not the last
        one's."""
        pipeline = worker.Pipeline(self.config())
        gate, started, seen = threading.Event(), threading.Event(), []

        def work(wav_path, *args, **kwargs):
            if wav_path == "one.wav":
                started.set()
                gate.wait(5)
            seen.append((wav_path, pipeline._stop.is_set()))

        with mock.patch.object(pipeline, "_work", side_effect=work):
            pipeline.run("one.wav", 1.0, ask=True)
            self.assertTrue(started.wait(5))
            pipeline.cancel()
            pipeline.run("two.wav", 1.0, ask=True)
            gate.set()
            pipeline._thread.join(timeout=5)
        self.assertEqual(seen, [("one.wav", True), ("two.wav", False)])


class Busy(DikteTest):
    def test_a_second_run_while_one_is_going_waits_its_turn(self):
        pipeline = worker.Pipeline(self.config())
        pipeline._draining = True
        pipeline._thread = mock.Mock(is_alive=lambda: True)
        self.assertTrue(pipeline.busy)
        with mock.patch.object(worker.threading, "Thread") as thread:
            pipeline.run("/tmp/next.wav", 1.0)
        thread.assert_not_called()
        self.assertEqual([job[0] for job in pipeline._jobs], ["/tmp/next.wav"])

    def test_the_chunk_length_matches_the_level_meter(self):
        """The silence thresholds are read in seconds, so the two must agree."""
        self.assertAlmostEqual(worker.CHUNK_SECONDS, 1024 / 16000)


class TransientRetries(DikteTest):
    def setUp(self):
        super().setUp()
        self.pipeline = worker.Pipeline(self.config(
            openai_api_key="synthetic", skip_silent=False,
            cleanup_enabled=False, auto_paste=False, restore_clipboard=False))

    def test_a_rate_limit_is_retried_and_the_stage_is_restored(self):
        stages = []
        self.pipeline.stage.connect(stages.append)
        call = mock.Mock(side_effect=[api.ApiError("busy", 429), "heard"])
        with mock.patch.object(self.pipeline._stop, "wait", return_value=False) as wait:
            answer = self.pipeline._transcribe(call, "Transcribing…")
        self.assertEqual(answer, "heard")
        self.assertEqual(call.call_count, 2)
        wait.assert_called_once_with(10)
        self.assertIn("Retrying in 10 s", stages[0])
        self.assertEqual(stages[-1], "Transcribing…")

    def test_the_ladder_stops_after_five_attempts(self):
        call = mock.Mock(side_effect=api.ApiError("busy", 503))
        with mock.patch.object(self.pipeline._stop, "wait", return_value=False) as wait:
            with self.assertRaises(api.ApiError):
                self.pipeline._transcribe(call, "transcribing")
        self.assertEqual(call.call_count, 5)
        self.assertEqual(wait.call_args_list,
                         [mock.call(10), mock.call(30), mock.call(60), mock.call(120)])

    def test_a_rejected_key_is_not_retried(self):
        call = mock.Mock(side_effect=api.ApiError("bad key", 401))
        with mock.patch.object(self.pipeline._stop, "wait") as wait:
            with self.assertRaises(api.ApiError):
                self.pipeline._transcribe(call, "transcribing")
        call.assert_called_once()
        wait.assert_not_called()

    def test_a_stop_interrupts_the_wait_without_another_request(self):
        failure = api.ApiError("busy", 429)
        call = mock.Mock(side_effect=failure)
        self.pipeline._stop.set()
        with self.assertRaises(api.ApiError) as caught:
            self.pipeline._transcribe(call, "transcribing")
        self.assertIs(caught.exception, failure)
        call.assert_called_once()

    def test_a_dropped_connection_is_retried_but_parse_errors_are_not(self):
        for error, attempts in ((api.ApiError("connection lost", retryable=True), 2),
                                (api.ApiError("bad JSON"), 1)):
            with self.subTest(error=str(error)):
                call = mock.Mock(side_effect=[error, "heard"])
                with mock.patch.object(self.pipeline._stop, "wait", return_value=False):
                    if attempts == 2:
                        self.assertEqual(self.pipeline._transcribe(call, "working"), "heard")
                    else:
                        with self.assertRaises(api.ApiError):
                            self.pipeline._transcribe(call, "working")
                self.assertEqual(call.call_count, attempts)

    def test_transient_retry_writes_one_success_and_keeps_its_snapshot(self):
        wav = make_wav(self.path("clip.wav"), speech(2.0))
        self.pipeline.conf["language"] = "tr"
        snapshot = self.pipeline.conf.snapshot()
        self.pipeline.conf["language"] = "en"
        call = mock.Mock(side_effect=[api.ApiError("busy", 429), "spoken words"])
        with mock.patch.object(api, "transcribe", call), \
                mock.patch.object(self.pipeline._stop, "wait", return_value=False), \
                mock.patch.object(paste, "copy"), \
                mock.patch.object(paste, "press") as press:
            self.pipeline._work(wav, 2.0, (), False, conf=snapshot)
        self.assertEqual(len(cfg.read_history()), 1)
        self.assertEqual(cfg.read_history()[0]["text"], "spoken words")
        self.assertEqual([call.kwargs["language"] for call in call.call_args_list],
                         ["tr", "tr"])
        press.assert_not_called()

    def test_stopping_a_dictation_wait_keeps_audio_and_a_retryable_history_row(self):
        wav = make_wav(self.path("stopped.wav"), speech(2.0))
        failures = []
        self.pipeline.failed.connect(failures.append)
        call = mock.Mock(side_effect=api.ApiError("busy", 429))
        with contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(api, "transcribe", call), \
                mock.patch.object(self.pipeline._stop, "wait", return_value=True), \
                mock.patch.object(paste, "copy") as copied:
            self.pipeline._work(wav, 2.0, (), False)
        row, = cfg.read_history()
        self.assertTrue(row["failed"])
        self.assertTrue(worker.is_kept_recording(row["audio"]))
        self.assertEqual(row["error"], "busy")
        self.assertEqual(len(failures), 1)
        call.assert_called_once()
        copied.assert_not_called()

    def test_stop_during_a_successful_request_prevents_late_clipboard_effects(self):
        wav = make_wav(self.path("in-flight.wav"), speech(2.0))

        def transcribe(*args, **kwargs):
            self.pipeline.cancel()
            return "words returned after Stop"

        with contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(api, "transcribe", side_effect=transcribe), \
                mock.patch.object(paste, "copy") as copied, \
                mock.patch.object(paste, "press") as pressed:
            self.pipeline._work(wav, 2.0, (), False)
        row, = cfg.read_history()
        self.assertTrue(row["failed"])
        self.assertTrue(worker.is_kept_recording(row["audio"]))
        copied.assert_not_called()
        pressed.assert_not_called()

    def test_stop_after_history_keeps_text_and_cancels_clipboard_effects(self):
        wav = make_wav(self.path("saved.wav"), speech(2.0))
        append = cfg.append_history
        cancelled = []
        self.pipeline.cancelled.connect(lambda: cancelled.append(True))

        def save_then_stop(row):
            append(row)
            self.pipeline.cancel()

        with mock.patch.object(api, "transcribe", return_value="safe words"), \
                mock.patch.object(cfg, "append_history", side_effect=save_then_stop), \
                mock.patch.object(paste, "copy") as copied, \
                mock.patch.object(paste, "press") as pressed:
            self.pipeline._work(wav, 2.0, (), False)
        row, = cfg.read_history()
        self.assertEqual(row["text"], "safe words")
        self.assertFalse(row.get("failed"))
        self.assertEqual(cancelled, [True])
        copied.assert_not_called()
        pressed.assert_not_called()


class FakeGrab:
    reads = True
    done = True

    def __init__(self, read):
        self.read = read

    def result(self, timeout=None):
        return self.read


class AssistRuns(Chain):
    """A question about the selected text: the selection goes along fenced,
    with no tools and no conversation, and what comes back goes to the
    window, never to the clipboard."""

    def run_assist(self, read, answer):
        return self.run_chain(ask=True, transcript="make it polite",
                              answer=(answer, ""), assist=FakeGrab(read))

    def test_a_selection_goes_to_the_agent_fenced_with_no_tools_and_no_session(self):
        run = self.run_assist(selection.Selection("merhaba", selection.READ),
                              "[[replace]]\nHello")
        prompt = run["ask"].call_args.args[0]
        kwargs = run["ask"].call_args.kwargs
        self.assertIn("<<<SELECTION", prompt)
        self.assertIn("merhaba", prompt)
        self.assertIn("make it polite", prompt)
        self.assertEqual(kwargs["tool_free"], True)
        self.assertEqual(kwargs["keep_session"], False)
        self.assertEqual(kwargs["spoken"], False)
        self.assertEqual(kwargs["system"], selection.SYSTEM_PROMPT)
        self.assertEqual(run["assisted"],
                         [("make it polite", selection.EDIT, "Hello", "merhaba", "")])

    def test_nothing_selected_is_asked_with_the_agent_s_tools_but_no_session(self):
        run = self.run_assist(selection.Selection("", selection.NOTHING), "It is 3 pm.")
        kwargs = run["ask"].call_args.kwargs
        self.assertEqual(kwargs["tool_free"], False)
        self.assertEqual(kwargs["keep_session"], False)
        self.assertNotIn("<<<SELECTION", run["ask"].call_args.args[0])
        self.assertEqual(run["assisted"][0][1:4],
                         (selection.ANSWER, "It is 3 pm.", ""))

    def test_an_agent_that_reads_no_selection_is_asked_a_plain_question(self):
        self.conf["assistant_provider"] = "codex"
        run = self.run_assist(selection.Selection("", selection.NOT_READ), "Done.")
        self.assertEqual(run["ask"].call_args.kwargs["tool_free"], False)

    def test_a_question_without_a_selection_keeps_the_instruction_from_settings(self):
        """It runs with the agent's tools, so it runs under the guidance the
        user wrote for them; the selection's own instruction is for a run
        that carries one."""
        for read in (selection.Selection("", selection.NOTHING),
                     selection.Selection("", selection.NOT_READ)):
            with self.subTest(status=read.status):
                run = self.run_assist(read, "Done.")
                self.assertIsNone(run["ask"].call_args.kwargs["system"])

    def test_the_clipboard_is_never_touched_by_a_selection_run(self):
        run = self.run_assist(selection.Selection("merhaba", selection.READ),
                              "[[replace]]\nHello")
        run["copy"].assert_not_called()
        run["press"].assert_not_called()
        run["read"].assert_not_called()
        self.assertEqual(run["done"], [])

    def test_the_history_keeps_the_instruction_and_the_result_but_not_the_selection(self):
        self.run_assist(selection.Selection("gizli mail metni", selection.READ),
                        "[[replace]]\nHello")
        row = cfg.read_history()[-1]
        self.assertTrue(row["assist"])
        self.assertEqual(row["mode"], "ask")
        self.assertEqual(row["question"], "make it polite")
        self.assertEqual(row["text"], "Hello")
        self.assertNotIn("gizli mail metni", json.dumps(row, ensure_ascii=False))

    def test_an_ordinary_command_still_pastes_its_answer(self):
        run = self.run_chain(ask=True)
        run["copy"].assert_called_once_with("Booked.")
        self.assertNotIn("assist", cfg.read_history()[-1])
        self.assertNotIn("tool_free", run["ask"].call_args.kwargs)

    def test_a_queued_selection_question_carries_its_grab_to_the_run(self):
        pipeline = worker.Pipeline(self.conf)
        seen = []
        grab = FakeGrab(selection.Selection("merhaba", selection.READ))
        with mock.patch.object(pipeline, "_work",
                               side_effect=lambda *a, **k: seen.append(k.get("assist"))):
            pipeline.run(self.wav, 2.0, self.rms, ask=True, assist=grab)
            pipeline._thread.join(2)
        self.assertEqual(seen, [grab])


class PasteKey(DikteTest):
    def test_the_profile_s_paste_key_wins_and_a_bad_one_falls_back(self):
        conf = self.config(paste_shortcut="ctrl+v")
        self.assertEqual(worker.paste_key({"paste_shortcut": "shift+insert"}, conf),
                         "shift+insert")
        self.assertEqual(worker.paste_key({"paste_shortcut": "ctrl"}, conf), "ctrl+v")
        self.assertEqual(worker.paste_key({"paste_shortcut": ""}, conf), "ctrl+v")
        self.assertEqual(worker.paste_key(None, conf), "ctrl+v")


if __name__ == "__main__":
    unittest.main()
