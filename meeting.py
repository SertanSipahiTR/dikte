"""From a two-channel meeting recording to a set of minutes.

The recording arrives with your microphone on the left channel and everything
the other participants said on the right, so attribution is settled before any
model sees the audio: each channel is transcribed on its own, and the two are
then interleaved on one timeline. What a model is asked for is only what models
are good at, turning the words into readable prose and then into minutes.

Every stage the run reaches is written to disk, so a failure in the last one
does not cost the transcription of an hour of audio.
"""

import array
import contextlib
import difflib
import html
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import wave

from PyQt6.QtCore import QObject, pyqtSignal

import api
import cleanup
import config as cfg
import filetranscribe
import vad
from filetranscribe import Cancelled, format_timestamp
from i18n import t

# Where the document stops being prose and starts being the transcript. It is a
# comment, so it never shows up in a rendered document, and it is what a retry
# reads the transcript back out of.
TRANSCRIPT_MARKER = "<!-- dikte:transcript -->"

# A microphone that hears the other side through the speakers puts the same
# sentence on both channels. Ours is the copy to drop, and it is a copy when it
# lands on top of theirs in time and says nearly the same thing.
ECHO_OVERLAP = 0.5
ECHO_SIMILARITY = 0.72

# A side sent in one request longer than this whose words stop before half
# of it came back in part, and goes in pieces instead.
PART_SECONDS = 120

# A pause this long inside one person's turn starts a new line instead.
TURN_GAP = 8.0

# How much of a channel is read at a time when levels are measured, matched to
# the block the dictation level meter uses so the silence thresholds mean the
# same thing here.
LEVEL_FRAMES = 1024

# Hold each reservation's OS file lock for the whole recording. If the process
# dies the lock goes away; discovery can then rescue a finished .wav.tmp.
_CLAIMS = {}


class MeetingPipeline(QObject):
    """Transcribe, clean up and summarise a recorded meeting."""

    progress = pyqtSignal(str, str)     # base, message
    finished = pyqtSignal(str, str)     # base, title
    failed = pyqtSignal(str, str)       # base, error

    def __init__(self, conf, parent=None):
        super().__init__(parent)
        self.conf = conf
        self._thread = None
        self._stop = threading.Event()
        self._abort = api.Aborter()
        self._base = ""
        self._job_state = threading.local()

    @property
    def _conf(self):
        return getattr(self._job_state, "conf", self.conf)

    @property
    def busy(self):
        return self._thread is not None and self._thread.is_alive()

    @property
    def running_base(self):
        return self._base if self.busy else ""

    def run(self, entry):
        """Take a meeting row onwards from wherever it stopped."""
        if self.busy:
            return False
        self._stop.clear()
        self._abort = api.Aborter()      # the last one is spent
        self._base = entry.get("base", "")
        self._thread = threading.Thread(target=self._work,
                                        args=(dict(entry), self.conf.snapshot()),
                                        daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._stop.set()
        # The minutes are minutes of one request the thread is blocked inside;
        # the event is only read once that request has already been answered.
        self._abort.abort()

    def wait(self, timeout=None):
        """Wait for terminal cleanup before a command-line process exits."""
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        return not self.busy

    def _check(self):
        if self._stop.is_set():
            raise Cancelled

    def _say(self, message):
        self.progress.emit(self._base, message)

    # ---- the chain -------------------------------------------------------

    def _work(self, entry, conf=None):
        self._job_state.conf = conf or self.conf.snapshot()
        base = entry["base"]
        doc_path, wav_path = cfg.meeting_paths(base)
        workdir = None
        try:
            transcript = self._stored_transcript(doc_path)
            if not transcript:
                if not wav_path.exists():
                    raise api.ApiError(t("The recording is gone: {path}", path=wav_path))
                workdir = tempfile.mkdtemp(prefix="dikte-meeting-")
                transcript = self._transcribe(str(wav_path), workdir,
                                              entry.get("participants", ""))
                # On disk before the cleanup that could fail after it: the
                # transcription is the part that was billed for, so a cleanup
                # that dies leaves the raw transcript behind and a retry
                # starts from the document instead of the audio.
                self._write(doc_path, "", transcript, entry)
                cfg.update_meeting(base, status="transcribed", error="")
                if self._conf["meeting_cleanup"]:
                    self._check()
                    self._say(t("Cleaning up…"))
                    transcript = self._cleanup(transcript)
                    # The cleaned text replaces the raw one: a document
                    # holding it says the cleanup was paid for too.
                    self._write(doc_path, "", transcript, entry)

            self._check()
            self._say(t("Writing the minutes…"))
            minutes = self._minutes(transcript, entry.get("participants", ""))
            # The CLI providers cannot be interrupted, so the answer is
            # checked at the door: a stop that waited the subprocess out
            # still commits no minutes.
            self._check()
            title = self._write(doc_path, minutes, transcript, entry)
            # The row names the model that really wrote them: OpenRouter's
            # meeting model when the cleanup runs there, and anywhere else
            # the model that cleanup choice already made - the same one
            # _minutes dispatched to.
            writer = (self._conf["meeting_model"]
                      if cleanup.provider(self._conf) == "openrouter"
                      else cleanup.model(self._conf))
            cfg.update_meeting(base, status="done", error="", title=title,
                               model=writer)
            self._discard_audio(wav_path, entry)
            self.finished.emit(base, title)

        except Cancelled:
            self._note(base, error=t("Stopped."))
            self._say(t("Stopped."))
        except Exception as exc:  # noqa: BLE001 - every kind, on purpose
            # The audio stays put no matter what the keep setting says: it is the
            # only copy of the meeting, and the run can be tried again from it.
            # Every kind of failure, not a list: a zero-byte recording raises
            # EOFError out of wave, and a thread dying of one nobody listed
            # left the state at working, with nothing to end the wait on it.
            self._note(base, status="failed", error=str(exc))
            self.failed.emit(base, str(exc))
        finally:
            del self._job_state.conf
            if workdir:
                shutil.rmtree(workdir, ignore_errors=True)

    def _note(self, base, **changes):
        """The row's new state, as far as the disk lets it be written.

        Said on stderr and no further when it cannot: the run is ending on
        a failure or a stop, and a disk that refused once refuses the note
        of it too. The failure was raised out of its own handler that way,
        and the application waited on a run that had already ended.
        """
        try:
            cfg.update_meeting(base, **changes)
        except OSError as exc:
            print(f"dikte: could not update the meeting list: {exc}", file=sys.stderr)

    def _minutes(self, transcript, participants=""):
        """The write-up, by whoever is set to clean the transcript up.

        OpenRouter keeps a meeting model of its own there: summarising an
        hour is not the job of the small model that may be doing the
        cleaning. Anywhere else the one who cleaned the transcript up writes
        the minutes too, on the model that setting already chose - the same
        one-call bargain the cleanup itself runs on.
        """
        if cleanup.provider(self._conf) == "openrouter":
            return api.cleanup(
                transcript,
                self._conf.openrouter_key(),
                self._conf["meeting_model"],
                self._conf.meeting_prompt(participants),
                reasoning=self._conf["meeting_reasoning"],
                base_url=self._conf["openrouter_base_url"],
                timeout=600,
                aborter=self._abort,
            )
        return cleanup.run(transcript, self._conf,
                           self._conf.meeting_prompt(participants),
                           timeout=600, aborter=self._abort)

    def _stored_transcript(self, doc_path):
        """The transcript an earlier run already paid for, or ''.

        The document is what says a transcript was paid for, not the row's
        status: a run that failed writing the minutes leaves the row failed
        and the transcript on the disk all the same.
        """
        try:
            return read_transcript(doc_path.read_text(encoding="utf-8"))
        except OSError:
            return ""

    def _transcribe(self, wav_path, workdir, participants=""):
        conf = self._conf
        mine, theirs = split_channels(wav_path, workdir, self._abort)
        # The microphone's copy of the far side through the speakers is
        # dropped from the transcript anyway; this is what stops it being
        # paid for. The echo blocks are held down before the silence
        # machinery reads the channel, so what is uploaded omits them
        # without a single time moving. Only while that machinery runs -
        # with it off the channel is sent whole and _is_echo does the
        # dropping, as it always did.
        if conf["skip_silent"] and conf["meeting_echo_gate"]:
            mine = gate_echo(mine, theirs,
                             os.path.join(workdir, "mine-gated.wav"),
                             conf["speech_margin_db"], conf["silence_db"])
            if mine.endswith("mine-gated.wav"):
                os.unlink(os.path.join(workdir, "mine.wav"))
        target = conf.meeting_target()
        language = conf["meeting_language"] or conf["language"]
        hint = conf.meeting_hint(participants)
        # Said once, not per chunk: the times a meeting needs are kept to one
        # model on two of the providers, and a model standing in for the one
        # chosen is a change the user is shown rather than left to feel.
        standing_in = api.timestamp_model_note(target)
        if standing_in:
            self._say(standing_in)
        if target.provider == "custom" and conf.meeting_provider() == "elevenlabs":
            # Read off the target, not the count again: a count that crossed
            # the cap in between would send it one way and say the other.
            self._say(t("This month's ElevenLabs cap is reached, so this goes "
                        "to the custom server instead."))

        segments = []
        for path, speaker in ((mine, "mine"), (theirs, "theirs")):
            side = t("you") if speaker == "mine" else t("the others")
            # A directory each: the chunk files are named by their index, and
            # the second channel would otherwise write over the first one's.
            chunk_dir = os.path.join(workdir, speaker)
            os.makedirs(chunk_dir, exist_ok=True)
            heard = None
            if api.whole(target):
                heard = self._whole(path, chunk_dir, speaker, side, target,
                                    language, hint)
            if heard is None:
                heard = [(start, end, text, speaker) for start, end, text in
                         self._chunked(path, chunk_dir, side, target, language, hint)]
            segments.extend(heard)
            os.unlink(path)
        if not segments:
            raise api.ApiError(t("Neither side of the recording had any speech in it."))

        names = conf.speaker_names()
        return render_turns(merge_turns(segments), *names)

    def _whole(self, path, chunk_dir, speaker, side, target, language, hint):
        """[(start, end, text, speaker)] for a channel sent in one request,
        or None when it has to go in pieces after all.

        Quiet cut out as in the pieces, then MP3: a WAV channel is five times
        the size, and the whole body is held in memory on its way up, so
        without an encoder the pieces are the better way. The far side comes
        back with its voices told apart. A request that fails costs the head
        start and not the meeting: the pieces are sent instead, unless the
        key was refused or the credit has run out, which the pieces would
        only be told again one by one. So does an answer that cannot be
        read, one with no words for a side that had speech enough to be
        sent (when the silence check heard it had), and one whose words stop
        before half of what was sent with its quiet cut out.

        The far side is not told how many voices to expect: an invite's
        names count a team's list or a room as one, and a cap below the
        voices there were folds them into each other.
        """
        self._check()
        self._say(t("Transcribing {side}…", side=side))
        if self._silent(path):
            return []
        sent, kept = self._trimmed(path, chunk_dir, 0)
        encoded = sent
        try:
            try:
                encoded = filetranscribe._to_mp3(sent, chunk_dir, "whole.mp3",
                                                 self._abort)
            except OSError:
                pass     # no ffmpeg at all
            if (encoded == sent or os.path.getsize(encoded)
                    > api.upload_limit(target.provider)):
                return None
            length = filetranscribe.wav_seconds(sent)
            wait = filetranscribe.whole_timeout(length)
            diarize = speaker == "theirs" and bool(api.diarize_model(target))
            try:
                if diarize:
                    answer = api.transcribe_speakers(
                        target, encoded, language=language, prompt=hint,
                        timeout=wait, aborter=self._abort)
                else:
                    answer = api.transcribe_segments(
                        target, encoded, language=language, prompt=hint,
                        timeout=wait, aborter=self._abort)
                # Answered is billed, whether or not the answer is used.
                cfg.add_usage(target.provider, length)
                heard_until = max((cue[1] for cue in answer), default=0.0)
                # Only where the quiet was cut out: with it left in, a side
                # that listened through the second half has no words there.
                if (self._conf["skip_silent"] and length > PART_SECONDS
                        and heard_until < length / 2):
                    raise api.ApiError(t("words came back for only part of it"))
            except api.EmptyTranscript as exc:
                cfg.add_usage(target.provider, length)
                if not self._conf["skip_silent"]:
                    return []
                self._say(t("Transcribing {side} in one piece did not work "
                            "({error}); trying again in pieces…",
                            side=side, error=exc))
                return None
            except (api.ApiError, ValueError, TypeError, KeyError) as exc:
                if isinstance(exc, api.ApiError) and exc.status in (401, 402, 403):
                    raise
                if not isinstance(exc, api.ApiError):
                    cfg.add_usage(target.provider, length)   # answered, if unreadably
                self._say(t("Transcribing {side} in one piece did not work "
                            "({error}); trying again in pieces…",
                            side=side, error=exc))
                return None
        finally:
            for made in {sent, encoded} - {path}:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(made)
        restored = filetranscribe.restore_times(
            [cue[:3] for cue in answer], kept, pad=vad.SPAN_PAD)
        labels = far_voices(answer) if diarize else [speaker] * len(answer)
        return [(*cue, label) for cue, label in zip(restored, labels)]

    def _chunked(self, path, chunk_dir, side, target, language, hint):
        """[(start, end, text)] for a channel sent in pieces of ten minutes,
        stitched back where they overlap."""
        seconds = filetranscribe.longest_chunk(
            target, filetranscribe.WAV_CHUNK_SECONDS)
        count = filetranscribe.wav_chunk_count(path, seconds)
        chunks = filetranscribe.iter_wav_chunks(
            path, chunk_dir, seconds, aborter=self._abort)
        heard = []
        reach = None
        for index, (chunk_path, offset) in enumerate(chunks, start=1):
            self._check()
            self._say(t("Transcribing {side}: {index}/{count}…",
                        side=side, index=index, count=count))
            # Nobody spoke on this side for these ten minutes: an API call
            # would cost money to be told so, and can invent a sentence.
            sent = chunk_path
            try:
                if self._silent(chunk_path):
                    continue
                # Restore trimmed times before adding this chunk's offset.
                sent, kept = self._trimmed(chunk_path, chunk_dir, index)
                # A chime or a device's tone is loud enough to be sent and
                # has no words in it: this side said nothing here, which
                # is not a failure while the other side spoke.
                try:
                    answer = api.transcribe_segments(
                        target, sent, language=language, prompt=hint,
                        aborter=self._abort)
                except api.EmptyTranscript:
                    cfg.add_usage(target.provider, filetranscribe.wav_seconds(sent))
                    continue
                cfg.add_usage(target.provider, filetranscribe.wav_seconds(sent))
                # No chunk after the last to hear what it put late again.
                length = (filetranscribe.wav_seconds(chunk_path) if index < count
                          else float("inf"))
                heard_here = filetranscribe.within(
                    filetranscribe.restore_times(answer, kept, pad=vad.SPAN_PAD),
                    length)
                heard = filetranscribe.stitch(heard, [
                    (start + offset, end + offset, text)
                    for start, end, text in heard_here
                ], offset, untimed=filetranscribe.untimed(answer), reach=reach)
                reach = offset + length
            finally:
                if sent != chunk_path:
                    os.unlink(sent)
                if chunk_path != path:
                    os.unlink(chunk_path)
        return heard

    def _silent(self, path):
        if not self._conf["skip_silent"]:
            return False
        conf = self._conf
        stats = vad.analyse(rms_series(path), LEVEL_FRAMES / wav_rate(path),
                            conf["speech_margin_db"])
        return vad.is_silent(stats, conf["silence_db"], conf["speech_margin_db"],
                             conf["min_voiced_seconds"])

    def _trimmed(self, chunk_path, workdir, index):
        """(what to send, where its pieces came from) for one chunk.

        Both channels of a meeting run its whole length and each is quiet for
        as long as the other side is talking, so sending them whole is paying
        twice the meeting however little was said. Cutting the quiet out first
        pays for the speech instead. Joining pieces end to end is what every
        voice-activity filter in front of a whisper does; what it costs is
        that the answer comes back on a clock of its own, which is what the
        pieces are for.

        The channel itself when there is nothing to gain by cutting, or when
        the switch is off. A channel of pure silence is left alone too: the
        check above this one is what says so, and it runs first.
        """
        if not self._conf["skip_silent"]:
            return chunk_path, []
        conf = self._conf
        spans = vad.voiced_spans(rms_series(chunk_path),
                                 LEVEL_FRAMES / wav_rate(chunk_path),
                                 conf["speech_margin_db"], conf["silence_db"])
        if not spans:
            return chunk_path, []
        out = os.path.join(workdir, f"voiced-{index}.wav")
        kept = filetranscribe.trim_silence(chunk_path, out, spans)
        return (out, kept) if kept else (chunk_path, [])

    def _cleanup(self, transcript):
        conf = self._conf
        prompt = conf.cleanup_prompt(with_timestamps=True, with_speakers=True)
        out = []
        blocks = filetranscribe.split_text(transcript, True)
        for index, block in enumerate(blocks, start=1):
            self._check()
            if len(blocks) > 1:
                self._say(t("Cleaning up {index}/{count}…",
                            index=index, count=len(blocks)))
            cleaned, moved = cleanup.checked(block, conf, prompt, timeout=600,
                                             aborter=self._abort)
            if moved:
                print(f"dikte: the cleanup changed {len(moved)} figure(s) in "
                      f"block {index}; kept it as heard", file=sys.stderr)
            out.append(cleaned)
        return "\n".join(out)

    def _write(self, doc_path, minutes, transcript, entry):
        """Write the document, and hand back the title it ended up with."""
        title, body = split_title(minutes)
        # The calendar's subject is the name the meeting went by, so it
        # outranks whatever the model made of the conversation.
        title = (entry.get("subject") or title or entry.get("title")
                 or t("Meeting"))
        text = build_document(
            title, entry.get("ts", ""), entry.get("duration", 0.0), body, transcript,
            recording_notice(entry),
        )
        cfg.make_private_dir(doc_path.parent)
        tmp = doc_path.with_suffix(".md.tmp")
        # Restricted while it is still empty, like every other file the
        # meeting ends up in: the document is the minutes and the whole
        # transcript, which is more of the conversation than either channel
        # of the recording holds on its own.
        tmp.touch()
        cfg.restrict_to_owner(tmp)
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(doc_path)
        return title

    def _discard_audio(self, wav_path, entry=None):
        if self._conf["meeting_keep_audio"] or recording_label(entry or {}):
            return
        try:
            wav_path.unlink(missing_ok=True)
        except OSError:
            pass


# --- audio ----------------------------------------------------------------

def split_channels(path, workdir, aborter=None):
    """Pull the stereo recording apart into (mine, theirs) mono files."""
    with contextlib.closing(wave.open(path, "rb")) as src:
        if src.getnchannels() != 2 or src.getsampwidth() != 2:
            raise api.ApiError(t("This recording is not a two-channel meeting."))
        rate = src.getframerate()
        mine = os.path.join(workdir, "mine.wav")
        theirs = os.path.join(workdir, "theirs.wav")
        with contextlib.closing(wave.open(mine, "wb")) as left, \
                contextlib.closing(wave.open(theirs, "wb")) as right:
            for out in (left, right):
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(rate)
            while True:
                if aborter is not None:
                    aborter.check()
                frames = src.readframes(rate)  # a second at a time
                if not frames:
                    break
                samples = array.array("h")
                samples.frombytes(frames)
                left.writeframes(samples[0::2].tobytes())
                right.writeframes(samples[1::2].tobytes())
    return mine, theirs


def rms_series(path):
    """Per-block RMS in 0..1, the input vad.analyse expects."""
    out = []
    with contextlib.closing(wave.open(path, "rb")) as wav:
        while True:
            frames = wav.readframes(LEVEL_FRAMES)
            if not frames:
                break
            samples = array.array("h")
            samples.frombytes(frames[:len(frames) - (len(frames) % 2)])
            if not samples:
                continue
            total = sum(s * s for s in samples) / len(samples)
            out.append(min(1.0, (total ** 0.5) / 32768.0))
    return out


def gate_echo(mine_path, theirs_path, out_path, margin_db, silence_db):
    """The mic channel with its echo of the far side held down to its floor.

    echo_gated makes the decision on the two channels' shared level grid -
    both are one recording cut in half, so the blocks line up exactly. This
    puts it into the file the rest of the chain reads: the silence check
    then skips a side that was nothing but echo, and the trimming omits the
    echo regions from what is uploaded. The samples are scaled, never
    moved, so every time the chain reports stays the recording's own and
    the kept mapping trim_silence hands back needs no adjusting.

    The channel as it is when nothing in it is echo, so an ordinary meeting
    pays for no extra pass over its audio.
    """
    levels = rms_series(mine_path)
    masked = vad.echo_gated(levels, rms_series(theirs_path),
                            margin_db, silence_db)
    if masked == levels:
        return mine_path
    with contextlib.closing(wave.open(mine_path, "rb")) as src, \
            contextlib.closing(wave.open(out_path, "wb")) as out:
        out.setnchannels(src.getnchannels())
        out.setsampwidth(src.getsampwidth())
        out.setframerate(src.getframerate())
        for index, target in enumerate(masked):
            frames = src.readframes(LEVEL_FRAMES)
            if not frames:
                break
            samples = array.array("h")
            samples.frombytes(frames)
            # Down and only down: a block the gate left alone is written as
            # it stands, a masked one lands on the mic's own floor.
            scale = (target / levels[index]
                     if target < levels[index] and levels[index] else 1.0)
            if scale < 1.0:
                samples = array.array(
                    "h", (int(value * scale) for value in samples))
            out.writeframes(samples.tobytes())
    return out_path


def wav_rate(path):
    with contextlib.closing(wave.open(path, "rb")) as wav:
        return wav.getframerate()


# --- the timeline ----------------------------------------------------------

def far_voices(cues):
    """The speaker each of a diarized far side's [(start, end, text, voice)]
    is written as: "theirs" while it is one voice, and "theirs:N" once it is
    more, numbered from 1 in the order the voices are first heard. A cue the
    model gave no voice takes the voice of the nearest cue that has one: a
    plain "theirs" among numbered ones would read as somebody else."""
    first = {}
    for _, _, _, voice in sorted(cues, key=lambda cue: cue[0]):
        if voice is not None and voice not in first:
            first[voice] = len(first) + 1
    if len(first) < 2:
        return ["theirs"] * len(cues)
    numbered = [(cue[0], first[cue[3]]) for cue in cues if cue[3] in first]
    return [f"theirs:{first[voice]}" if voice in first else
            f"theirs:{min(numbered, key=lambda pair: abs(pair[0] - start))[1]}"
            for start, _, _, voice in cues]


def merge_turns(segments, gap=TURN_GAP):
    """[(start, speaker, text)] on one timeline, echo dropped, turns joined.

    `speaker` is "mine", or the far side as "theirs" or one of its voices
    ("theirs:2"); the microphone's copy of any of them is an echo.
    """
    ordered = sorted(segments, key=lambda seg: (seg[0], seg[1]))
    theirs = [seg for seg in ordered if seg[3] != "mine"]
    kept = [seg for seg in ordered if seg[3] == "mine" and not _is_echo(seg, theirs)]
    kept.extend(theirs)
    kept.sort(key=lambda seg: seg[0])

    turns = []
    for start, end, text, speaker in kept:
        if turns and turns[-1][1] == speaker and start - turns[-1][3] <= gap:
            turns[-1][2] += " " + text
            turns[-1][3] = max(turns[-1][3], end)
            continue
        turns.append([start, speaker, text, end])
    return [(start, speaker, text) for start, speaker, text, _ in turns]


def _is_echo(segment, theirs):
    """Did the microphone just pick up the other side through the speakers?

    Against each of their lines, and against all of theirs it overlaps read
    as one: the far side told apart by voice comes in cues of a few
    seconds, where the microphone's segment can hold the whole sentence.
    """
    start, end, text, _ = segment
    span = max(end - start, 0.01)
    mine = _normalise(text)
    if not mine:
        return True
    near = []
    for their_start, their_end, their_text, _ in theirs:
        if their_start > end:
            break
        overlap = min(end, their_end) - max(start, their_start)
        if overlap > 0:
            near.append((overlap, their_text))
        if overlap / span < ECHO_OVERLAP:
            continue
        ratio = difflib.SequenceMatcher(None, mine, _normalise(their_text)).ratio()
        if ratio >= ECHO_SIMILARITY:
            return True
    if len(near) > 1 and sum(overlap for overlap, _ in near) / span >= ECHO_OVERLAP:
        joined = _normalise(" ".join(their_text for _, their_text in near))
        return difflib.SequenceMatcher(None, mine, joined).ratio() >= ECHO_SIMILARITY
    return False


def _normalise(text):
    return re.sub(r"[^\w\s]", "", text.strip().lower())


def render_turns(turns, mine_label, theirs_label):
    """One "[mm:ss] Name: text" line a turn; a voice told apart on the far
    side is the far side's name and its number ("Karşı taraf 2")."""
    labels = {"mine": mine_label, "theirs": theirs_label}

    def label(speaker):
        side, _, number = speaker.partition(":")
        return f"{labels[side]} {number}" if number else labels[side]

    return "\n".join(
        f"[{format_timestamp(start)}] {label(speaker)}: {text.strip()}"
        for start, speaker, text in turns
    )


# --- the document ----------------------------------------------------------

def split_title(minutes):
    """('Title', 'rest of it') from a document whose first line is a heading."""
    text = (minutes or "").strip()
    if not text:
        return "", ""
    head, _, rest = text.partition("\n")
    if head.startswith("#"):
        return head.lstrip("#").strip(), rest.strip()
    return "", text


def recording_label(entry):
    """Capture quality is independent of whether the minutes were written."""
    if entry.get("recording_error"):
        return t("Recording interrupted")
    if entry.get("recording_issues"):
        return t("Recording gaps")
    return ""


def recording_notice(entry):
    label = recording_label(entry)
    mute = t("Teams mute state could not be read. "
             "The microphone channel includes the moments you were muted.")
    if not label:
        return mute if entry.get("mute_unknown") else ""
    lines = [label, t("Some audio is missing. The transcript and minutes cover only the captured audio.")]
    error = entry.get("recording_error")
    if error:
        lines.append(t("Recording stopped: {error}",
                       error=" ".join(str(error).split())))
    issues = entry.get("recording_issues")
    if isinstance(issues, list):
        channels = {"microphone": t("Microphone"), "system": t("System audio")}
        for issue in issues[:5]:
            if not isinstance(issue, dict):
                continue
            start = _recording_time(issue.get("start"), t("unknown time"))
            end = _recording_time(issue.get("end"), t("end of recording"))
            channel = channels.get(str(issue.get("channel")), t("Audio"))
            detail = f"{channel}: {start} - {end}"
            reason = " ".join(str(issue.get("reason") or "").split())
            if reason:
                detail += f" ({reason})"
            lines.append(detail)
        if len(issues) > 5:
            lines.append(t("{count} more recording gaps.", count=len(issues) - 5))
    if entry.get("mute_unknown"):
        lines.append(mute)
    return "\n".join(lines)


def _recording_time(value, fallback):
    if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return fallback
    return format_timestamp(value)


def build_document(title, when, duration, minutes, transcript, notice=""):
    minutes = (minutes or "").strip()
    parts = [f"# {title}", "", f"*{when} · {length_label(duration)}*", ""]
    if notice:
        # Device diagnostics are text, including any markup or transcript marker.
        lines = html.escape(notice, quote=False).splitlines()
        parts += [f"> **{lines[0]}**"]
        parts += [f"> {line}" for line in lines[1:]]
        parts += [""]
    if minutes:
        parts += [minutes, "", "---", ""]
    parts += [TRANSCRIPT_MARKER, f"## {t('Transcript')}", "", transcript.strip(), ""]
    return "\n".join(parts)


def read_transcript(document):
    """The transcript back out of a document written by build_document."""
    _, marker, rest = document.partition(TRANSCRIPT_MARKER)
    if not marker:
        return ""
    lines = rest.strip().splitlines()
    if lines and lines[0].startswith("#"):
        lines = lines[1:]
    return "\n".join(lines).strip()


# The sections of the minutes that stay in Dikte with the transcript, out of
# a mail to the people who were there: the open questions and the timestamped
# moments. Told by a word of the heading, since the minutes are written in
# the transcript's language whatever the window's is, and a model words a
# heading more ways than one.
LEFT_OUT_STEMS = ("question", "moment")
LEFT_OUT_WORDS = frozenset({"soru", "sorular", "anlar", "anları"})
_HEADING = re.compile(r"(#{1,6})\s+(.*)|\*\*([^*]+)\*\*:?")
MAIL_STYLE = "font-family:Calibri,Arial,sans-serif;font-size:11pt"


def read_minutes(document):
    """The minutes out of a document written by build_document: no title,
    no date line, no recording notice, no transcript.

    The three are told by where build_document puts them, one after the
    other ahead of the minutes, not by their look alone: minutes that begin
    with a quote or a line in italics keep it.
    """
    head, _, _ = document.partition(TRANSCRIPT_MARKER)

    def past(lines, count):
        # Past the first `count` lines and the blank ones after them.
        lines = lines[count:]
        while lines and not lines[0].strip():
            lines = lines[1:]
        return lines

    lines = head.strip().splitlines()
    if lines and lines[0].startswith("# "):
        lines = past(lines, 1)
    if (lines and lines[0].startswith("*") and lines[0].endswith("*")
            and not lines[0].startswith("**")):
        lines = past(lines, 1)
    # A notice opens with its first line in bold, the whole of it; the rest
    # of it is quoted. A quote that only begins in bold is the minutes' own.
    if lines and lines[0].startswith("> **") and lines[0].endswith("**") \
            and lines[0].count("**") == 2:
        while lines and lines[0].startswith(">"):
            lines = lines[1:]
    while lines and lines[-1].strip() in ("", "---"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


def mail_draft(entry, document):
    """(to, subject, html) for a mail of a meeting's minutes, or None while
    it has none: the invitees, the calendar's subject, and the minutes but
    for the open questions and the timestamped moments."""
    minutes = read_minutes(document) if entry.get("status") == "done" else ""
    if not minutes:
        return None
    kept, skipping = [], None
    for line in minutes.splitlines():
        found = _HEADING.fullmatch(line.strip())
        # A bold line is the lowest heading: it ends no section a # began.
        level = len(found.group(1)) if found and found.group(1) else 7
        if found and (skipping is None or level <= skipping):
            words = re.sub(r"[*:#\d.)]+", " ", found.group(2) or found.group(3))
            words = words.casefold().split()
            left_out = any(word.startswith(LEFT_OUT_STEMS) or word in LEFT_OUT_WORDS
                           for word in words)
            skipping = level if left_out else None
        if skipping is None:
            kept.append(line)
    body = "\n".join(kept).strip()
    to = [name.strip() for name in (entry.get("participants") or "").splitlines()
          if name.strip()]
    subject = (entry.get("subject") or entry.get("title")
               or split_title(document)[0] or t("Meeting"))
    return to, subject, f'<div style="{MAIL_STYLE}">{_mail_html(body)}</div>'


def _mail_html(markdown):
    """The few marks the minutes are written in, as the HTML a mail shows:
    headings, bullets and bold. A numbered line keeps its number, which may
    be a figure ("3. çeyrekte", "2027. yılın")."""
    out, items = [], []

    def inline(text):
        return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(text, quote=False))

    def flush():
        if items:
            out.append("<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>")
            items.clear()

    for line in markdown.splitlines():
        line = line.strip()
        bullet = re.match(r"[-*•]\s+", line)
        if bullet:
            items.append(inline(line[bullet.end():]))
            continue
        flush()
        if line.startswith("#"):
            out.append(f"<p><b>{inline(line.lstrip('#').strip())}</b></p>")
        elif line:
            out.append(f"<p>{inline(line)}</p>")
    flush()
    return "".join(out)


def length_label(seconds):
    minutes = int(seconds) // 60
    if minutes < 60:
        return t("{minutes} min", minutes=minutes)
    return t("{hours} h {minutes} min", hours=minutes // 60, minutes=minutes % 60)


@cfg._locked
def new_base():
    """Reserve a sortable stem without replacing another meeting's files."""
    cfg.make_private_dir(cfg.MEETINGS_DIR)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    # Discovery in read_meetings() may promote a .wav.tmp. Allocation only
    # needs the persisted rows; touching a live recorder's temp is unsafe.
    indexed = {row.get("base") for row in cfg._read_meeting_rows()}
    for number in range(10000):
        base = stamp if number == 0 else f"{stamp}-{number:03d}"
        doc, wav = cfg.meeting_paths(base)
        if (base in indexed or doc.exists() or
                doc.with_suffix(".md.tmp").exists() or
                wav.exists() or wav.with_suffix(".wav.tmp").exists()):
            continue
        claim = cfg.meeting_claim_path(base)
        try:
            fd = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        except FileExistsError:
            continue
        fh = os.fdopen(fd, "r+b")
        try:
            fh.write(b"\0")
            fh.flush()
            cfg.restrict_to_owner(claim)
            cfg.lock_meeting_claim(fh)
        except BaseException:
            fh.close()
            claim.unlink(missing_ok=True)
            raise
        _CLAIMS[claim] = fh
        return base
    raise OSError("Could not reserve a meeting name")


def release_base(base):
    """Release this process's reservation after its recorder has settled."""
    if not cfg._base_is_a_name(base):
        return
    claim = cfg.meeting_claim_path(base)
    # This is process-local cleanup after the recorder has closed. Taking the
    # cross-process records lock could fail on a full/inaccessible data disk
    # before we close our own handle, and a Qt settled slot must remain safe.
    with cfg._FILES_LOCK:
        fh = _CLAIMS.pop(claim, None)
    if fh is None:
        return  # another process owns it, or its process crashed
    with contextlib.suppress(OSError):
        cfg.unlock_meeting_claim(fh)
    with contextlib.suppress(OSError):
        fh.close()
    with contextlib.suppress(OSError):
        claim.unlink(missing_ok=True)


def new_entry(base, duration):
    """The index row for a meeting that has just been recorded."""
    return {
        "base": base,
        "ts": f"{base[:4]}-{base[4:6]}-{base[6:8]} {base[9:11]}:{base[11:13]}",
        "title": "",
        "duration": round(duration, 1),
        "status": "recorded",
        "error": "",
        "model": "",
    }
