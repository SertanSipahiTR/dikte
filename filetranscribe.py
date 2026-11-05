"""Transcribe an existing audio/video file with the same models.

ffmpeg converts whatever comes in to 16 kHz mono WAV, and for a hosted API to
mp3 on top of that. Hosted chunks respect both the provider's upload limit and
a fifteen minute duration ceiling, so a compressed recording cannot keep a
gateway waiting for an hour. Speaker-labelled chunks are shorter still.

That is worth the encoder, because a cut is not free. Whisper hears in thirty
second windows and decides for itself where one cue ends and the next begins; a
chunk that starts in the middle of a sentence can come back as one cue per
window, twenty seconds of text at a time, for the whole rest of the chunk. So
the file is cut as rarely as the limit allows, what is cut overlaps, and
stitch() drops the half that was heard twice.
"""

import collections
import contextlib
import difflib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import wave

from PyQt6.QtCore import QObject, pyqtSignal

import api
import cleanup
import config as cfg
import spawn
import vad
from i18n import t

UPLOAD_LIMIT = api.MULTIPART_UPLOAD_LIMIT  # what a provider takes lives in api
MAX_CHUNK_SECONDS = 900     # keep hosted requests within a gateway's lifetime
# A server of one's own is often reached through a tunnel, and Cloudflare's
# gives up on an answer after 100 seconds. Four minutes of speech is about a
# minute's wait for large-v3 on a small GPU, a cold model's loading
# included, and seconds for turbo; a quarter of an hour of turbo, about a
# minute alone, is left short by a cold start or a request queued ahead.
CUSTOM_CHUNK_SECONDS = 240
MP3_BITRATE = "48k"          # mono speech at 16 kHz: whisper hears nothing less
OVERLAP_SECONDS = 30         # a whisper window: how far back a chunk starts
SEAM_SLACK_SECONDS = 1.0     # how far apart two chunks put the start of one cue
RETOLD_WORDS = 2             # words alike at a seam before they count as said twice
RETOLD_ANCHOR = 3            # opening words of a retelling looked for where they differ
RETOLD_LIKENESS = 0.6        # how alike the rest has to read to be the same telling
RETOLD_AFTER = 6             # words after those that have to read alike as well
RETOLD_TRIES = 8             # places tried at most, latest first
MIDWAY_SECONDS = 0.1         # a first cue this near its chunk's start began before it
WAV_CHUNK_SECONDS = 600      # 19 MB, for the caller that uploads the WAV itself
CLEANUP_CHUNK_CHARS = 12000  # keep each cleanup call comfortably small
HOSTED_TIMEOUT = 600
# What one request carrying a whole meeting or file is waited for: half its
# length, and never less than any other request. Scribe answers in well under
# that; a wait cut short is the whole of it paid for again in pieces.
WHOLE_WAIT_PER_SECOND = 0.5
RETRIES = 7
SLOW_RETRIES = 3
QUICK_REFUSALS = frozenset({429, 502, 503})
RETRY_WAIT = 5
DIARIZE_CHUNK_SECONDS = 300
DIARIZE_OVERLAP_SECONDS = 60
TURN_CHARS = CLEANUP_CHUNK_CHARS // 4
RATE = 16000
MIN_SUBTITLE_SECONDS = 1.5   # how long a cue with no end time of its own stays up

# The [mm:ss] or [h:mm:ss] prefix a timestamped line starts with.
STAMP_RE = re.compile(r"^\[(?:(\d+):)?(\d{1,2}):(\d{2})\]\s*")


# What a stopped run comes back with, wherever it was stopped: the request that
# was cut off raises it from api, and the steps in between raise it themselves.
Cancelled = api.Aborted


class FileTranscriber(QObject):
    progress = pyqtSignal(str)
    finished = pyqtSignal(str, list)   # text, [(start, end, text)] when timestamped
    failed = pyqtSignal(str)

    def __init__(self, conf, parent=None):
        super().__init__(parent)
        self.conf = conf
        self._thread = None
        self._abort = api.Aborter()
        self.error = ""

    @property
    def busy(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self, path, timestamps, do_cleanup, speakers=False):
        if self.busy:
            return
        self._abort = api.Aborter()      # the last one is spent
        self.error = ""
        self._thread = threading.Thread(
            target=self._work,
            args=(path, timestamps, do_cleanup, self.conf.snapshot(), speakers),
            daemon=True
        )
        self._thread.start()

    def stop(self):
        """Cut the run off where it stands, rather than at the next step."""
        self._abort.abort()
        # The aborter owns this job's socket. Stopping a shared local server
        # here would also interrupt a simultaneous dictation or cleanup job.

    def _check(self):
        self._abort.check()

    def wait(self, timeout=None):
        """Wait for scratch cleanup after the terminal signal has been sent."""
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)

    def _wait(self, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self._check()
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        self._check()

    def _attempt(self, call, stage):
        attempt = 0
        while True:
            attempt += 1
            self._check()
            try:
                return call()
            except api.ApiError as exc:
                total = RETRIES if exc.status in QUICK_REFUSALS else SLOW_RETRIES
                if not exc.retryable or attempt >= total:
                    raise
                self.progress.emit(t(
                    "{error} Trying again ({attempt}/{total})…",
                    error=exc, attempt=attempt + 1, total=total))
                self._wait(RETRY_WAIT * 2 ** (attempt - 1))
                self.progress.emit(stage)

    def _work(self, path, timestamps, do_cleanup, conf=None, speakers=False):
        conf = conf or self.conf.snapshot()
        self.error = ""
        workdir = None
        chunks = None
        pieces, segments = [], []
        try:
            if not shutil.which("ffmpeg"):
                raise api.ApiError(t("ffmpeg not found. Install it to transcribe files."))

            workdir = tempfile.mkdtemp(prefix="dikte-file-")
            self.progress.emit(t("Converting audio…"))
            wav_path = _to_wav(path, workdir, self._abort)
            self._check()

            target = conf.meeting_target()
            if target.provider == "custom" and conf.meeting_provider() == "elevenlabs":
                # Read off the target, not the count again.
                self.progress.emit(t("This month's ElevenLabs cap is reached, so "
                                     "this goes to the custom server instead."))
            speakers = speakers and bool(api.diarize_model(target))
            # The same note the meeting pipeline says over its chunks: a run
            # that takes the times is heard by another model on two of the
            # providers, and progress is where this says so - the command line
            # turns it into a stderr line, the window into a status message.
            if timestamps and not speakers:
                standing_in = api.timestamp_model_note(target)
                if standing_in:
                    self.progress.emit(standing_in)
            if target.provider == "local":
                count = wav_chunk_count(wav_path, WAV_CHUNK_SECONDS,
                                        OVERLAP_SECONDS if timestamps else 0)
                chunks = _with_lengths(iter_wav_chunks(
                    wav_path, workdir, WAV_CHUNK_SECONDS,
                    OVERLAP_SECONDS if timestamps else 0, self._abort))
            else:
                chunks = self._chunks(wav_path, workdir, target, timestamps, speakers)
                count = len(chunks)
            heard_whole = None
            if (speakers and count == 1 and api.whole(target)
                    and chunks[0][2] > DIARIZE_CHUNK_SECONDS):
                heard_whole = self._whole(target, chunks[0], conf, wav_path)
                if heard_whole is None:
                    chunks = self._chunks(wav_path, workdir, target, timestamps,
                                          speakers, in_one=False, encoded=chunks[0][0])
                    count = len(chunks)
            if count > 1:
                self.progress.emit(t("Splitting into {count} chunks…", count=count))

            heard_before = []
            voices = 0
            reach = None
            for index, (chunk_path, offset, length) in enumerate(chunks, start=1):
                self._check()
                stage = (t("Transcribing chunk {index}/{count}…",
                           index=index, count=count)
                         if count > 1 else t("Transcribing…"))
                self.progress.emit(stage)
                wait = whole_timeout(length)
                sent_seconds = length
                # No chunk after the last to hear what it put late again.
                length = length if index < count else float("inf")
                try:
                    if speakers:
                        heard = heard_whole
                        if heard is None:
                            heard = self._attempt(lambda: api.transcribe_speakers(
                                target, chunk_path, language=conf["language"],
                                prompt=conf["transcribe_prompt"], timeout=wait,
                                aborter=self._abort), stage)
                            cfg.add_usage(target.provider, sent_seconds)
                        plain = untimed(heard)
                        heard = link_speakers(heard_before, [
                            (start + offset, end + offset, line, who)
                            for start, end, line, who in within(heard, length)
                        ], voices)
                        heard_before = heard
                        voices = max([voices] + [who + 1 for *_, who in heard])
                        segments = stitch(segments, heard, offset, untimed=plain,
                                          reach=reach)
                    elif timestamps:
                        heard = self._attempt(lambda: api.transcribe_segments(
                            target, chunk_path, language=conf["language"],
                            prompt=conf["transcribe_prompt"], timeout=HOSTED_TIMEOUT,
                            aborter=self._abort), stage)
                        cfg.add_usage(target.provider, sent_seconds)
                        segments = stitch(segments, [
                            (start + offset, end + offset, line)
                            for start, end, line in within(heard, length)
                        ], offset, untimed=untimed(heard), reach=reach)
                    else:
                        pieces.append(self._attempt(lambda: api.transcribe(
                            target,
                            chunk_path,
                            language=conf["language"],
                            prompt=conf["transcribe_prompt"],
                            timeout=HOSTED_TIMEOUT,
                            aborter=self._abort,
                        ), stage))
                        cfg.add_usage(target.provider, sent_seconds)
                finally:
                    if target.provider == "local" and chunk_path != wav_path:
                        os.unlink(chunk_path)
                reach = offset + length

            text, cues = _result(pieces, segments, timestamps, speakers)

            if do_cleanup and text:
                self._check()
                self.progress.emit(t("Cleaning up…"))
                text = self._cleanup(text, timestamps, conf, speakers)

            self._check()
            self.finished.emit(text, cues)

        except Cancelled:
            self.progress.emit(t("Stopped."))
        except (api.ApiError, OSError, subprocess.SubprocessError, wave.Error) as exc:
            self._failed(str(exc), pieces, segments, timestamps, speakers)
        except Exception as exc:  # noqa: BLE001 - every kind, on purpose
            # A reply in a shape nobody foresaw raised out of the reader, and
            # a thread dying of one nobody listed said nothing: the window's
            # buttons stayed disabled and `dikte transcribe` waited for good.
            traceback.print_exc()
            self._failed(t("Unexpected error: {error}", error=exc),
                         pieces, segments, timestamps, speakers)
        finally:
            if hasattr(chunks, "close"):
                chunks.close()
            if workdir:
                shutil.rmtree(workdir, ignore_errors=True)

    def _failed(self, message, pieces, segments, timestamps, speakers):
        partial, cues = _result(pieces, segments, timestamps, speakers)
        self.error = (t("{error} The transcript up to there is below.", error=message)
                      if partial else message)
        if partial:
            self.finished.emit(partial, cues)
        self.failed.emit(self.error)

    def _whole(self, target, chunk, conf, wav_path):
        """The voices of a file sent in one request, or None when it has to
        go in pieces after all.

        Tried once: a whole file is the longest wait there is, and is paid
        for again each time it is sent, so a failure goes to the pieces
        rather than round again. A refused key, an empty account or an
        answer with nothing in it stops the file, which the pieces would
        only be told again one by one. Words that stop before half of the
        speech in `wav_path` go to the pieces too.
        """
        path, _, length = chunk
        self._check()
        self.progress.emit(t("Transcribing…"))
        try:
            heard = api.transcribe_speakers(
                target, path, language=conf["language"],
                prompt=conf["transcribe_prompt"], timeout=whole_timeout(length),
                aborter=self._abort)
        except api.EmptyTranscript:
            # Nothing heard in all of it: the pieces would only be told the
            # same, one by one, each paid for.
            cfg.add_usage(target.provider, length)
            raise
        except (api.ApiError, ValueError, TypeError, KeyError) as exc:
            if isinstance(exc, api.ApiError) and exc.status in (401, 402, 403):
                raise
            if not isinstance(exc, api.ApiError):
                cfg.add_usage(target.provider, length)   # answered, if unreadably
            self.progress.emit(t("Transcribing in one piece did not work "
                                 "({error}); trying again in pieces…", error=exc))
            return None
        cfg.add_usage(target.provider, length)
        import meeting   # its level reader; it imports this module, not at load
        heard_until = max((cue[1] for cue in heard), default=0.0)
        if (length > meeting.PART_SECONDS
                and heard_until < speech_end(wav_path, conf) / 2):
            self.progress.emit(t("Transcribing in one piece did not work "
                                 "({error}); trying again in pieces…",
                                 error=t("words came back for only part of it")))
            return None
        return heard

    def _chunks(self, wav_path, workdir, target, timestamps, speakers=False,
                in_one=True, encoded=None):
        """[(the file to send, its offset, its length in seconds)], one entry
        where it can be.

        A server on this machine is handed the WAV as it is: nothing is being
        uploaded, so the encoder would cost quality and buy nothing. `in_one`
        False is the pieces a file that failed in one request goes in, and
        `encoded` the whole of it encoded already.
        """
        if target.provider == "local":
            return [(piece, offset, wav_seconds(piece)) for piece, offset in
                    split_wav(wav_path, workdir, WAV_CHUNK_SECONDS,
                              OVERLAP_SECONDS if timestamps else 0)]

        whole = encoded or _to_mp3(wav_path, workdir, "audio.mp3", self._abort)
        duration = wav_seconds(wav_path)
        # Speakers on a provider that takes the whole file: one request
        # numbers the voices once, where chunks each number them afresh and
        # link_speakers has to guess who is who across every cut.
        # Not without an encoder: the WAV is five times the size, and the
        # whole body is held in memory on its way up.
        if (in_one and speakers and api.whole(target) and whole != wav_path
                and os.path.getsize(whole) <= api.upload_limit(target.provider)):
            return [(whole, 0.0, duration)]
        seconds = chunk_seconds(whole, duration, target.provider)
        limit = longest_chunk(target, MAX_CHUNK_SECONDS)
        if limit < (seconds or duration):
            seconds = limit
        if speakers:
            seconds = min(seconds or duration, DIARIZE_CHUNK_SECONDS)
            if seconds >= duration:
                seconds = 0.0
        if not seconds:
            return [(whole, 0.0, duration)]

        # Only a timestamped run can tell what it has already heard, so only it
        # can afford the overlap that keeps a cue off the cut.
        self._check()
        overlap = (DIARIZE_OVERLAP_SECONDS if speakers
                   else OVERLAP_SECONDS if timestamps else 0)
        pieces = split_wav(wav_path, workdir, seconds, overlap)
        return [(_to_mp3(piece, workdir, f"chunk-{index:03d}.mp3", self._abort), offset,
                 wav_seconds(piece))
                for index, (piece, offset) in enumerate(pieces)]

    def _cleanup(self, text, timestamps, conf=None, speakers=False):
        conf = conf or self.conf
        prompt = conf.cleanup_prompt(with_timestamps=timestamps, with_speakers=speakers,
                                     subtitles=True, participants=False)
        by_line = timestamps or speakers
        out = []
        stage = t("Cleaning up…")
        for block in split_text(text, by_line):
            self._check()
            cleaned, moved = self._attempt(
                lambda: cleanup.checked(block, conf, prompt, aborter=self._abort), stage)
            if moved:
                print(f"dikte: the cleanup changed {len(moved)} figure(s); "
                      "kept the block as heard", file=sys.stderr)
            out.append(cleaned)
        return ("\n" if by_line else "\n\n").join(out)


def link_speakers(before, incoming, voices=0):
    """`incoming` with its speaker labels swapped for the ones `before` uses.

    A diarizing model numbers the voices afresh in every request, so one chunk's
    "0" can be the next one's "1". The chunks overlap, and in the overlap both
    of them heard the same people say the same things at the same moments: the
    labels that keep talking over each other there are the same person. Each is
    paired off with the one it shares the most time with. A voice that is silent
    in the overlap is matched by elimination when exactly one known voice is left
    over, and is taken for somebody new otherwise.

    `voices` is how many have been numbered so far in the whole run, not only in
    the chunk before: someone who sat out that chunk is still a known voice, and
    a newcomer must not be handed their number. The labels that come out are
    numbers from 0, in the order the voices were first heard.
    """
    known = list(range(max([voices] + [who + 1 for *_, who in before])))
    shared = {}
    for start, end, _, who in incoming:
        for other_start, other_end, _, other in before:
            overlap = min(end, other_end) - max(start, other_start)
            if overlap > 0:
                shared[(who, other)] = shared.get((who, other), 0.0) + overlap
    mapping, taken = {}, set()
    for (who, other), _ in sorted(shared.items(), key=lambda item: -item[1]):
        if who not in mapping and other not in taken:
            mapping[who] = other
            taken.add(other)
    fresh = len(known)
    for *_, who in incoming:
        if who in mapping:
            continue
        left = [other for other in known if other not in taken]
        if len(left) == 1:
            mapping[who] = left[0]
        else:
            mapping[who] = fresh
            fresh += 1
        taken.add(mapping[who])
    return [(start, end, text, mapping[who]) for start, end, text, who in incoming]


def speaker_name(number):
    return t("Speaker {number}", number=number + 1)


def _result(pieces, segments, timestamps, speakers):
    """(text, cues) for the window: the transcript, and what an SRT is timed by.

    With speakers, every cue carries the name in front of its text, so the SRT
    and the timestamped lines both say who is talking. Without timestamps the
    cues are joined into turns instead, one line for each time the voice changes.
    """
    if not speakers:
        return _joined(pieces, segments, timestamps), (segments if timestamps else [])
    named = [(start, end, f"{speaker_name(who)}: {line}")
             for start, end, line, who in segments]
    if timestamps:
        return _joined([], named, True), named
    turns = []
    for _, _, line, who in segments:
        # An hour of one voice would otherwise be one line, which cleanup takes
        # whole whatever its size, since a block is never cut inside a line.
        if (turns and turns[-1][0] == who
                and sum(len(x) + 1 for x in turns[-1][1]) < TURN_CHARS):
            turns[-1][1].append(line)
        else:
            turns.append((who, [line]))
    return "\n".join(f"{speaker_name(who)}: {' '.join(lines)}"
                     for who, lines in turns), []


def _joined(pieces, segments, timestamps):
    """The transcript as one string, out of whichever of the two is holding it."""
    if timestamps:
        pieces = [f"[{format_timestamp(start)}] {line}" for start, _, line in segments]
    return "\n".join(pieces) if timestamps else " ".join(pieces)


def speech_end(wav_path, conf):
    """Where the last speech in a WAV ends, in seconds; 0 when none is
    found. A recording left running after the talk has its end in quiet."""
    import meeting   # its level reader; it imports this module, not at load
    spans = vad.voiced_spans(meeting.rms_series(wav_path),
                             meeting.LEVEL_FRAMES / meeting.wav_rate(wav_path),
                             conf["speech_margin_db"], conf["silence_db"])
    return spans[-1][1] if spans else 0.0


def format_timestamp(seconds):
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def srt_timestamp(seconds):
    millis = int(round(max(seconds, 0.0) * 1000))
    hours, rest = divmod(millis, 3600000)
    minutes, rest = divmod(rest, 60000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def to_srt(text, segments):
    """Turn the timestamped transcript into SRT cues.

    The text is the authority on wording, so cleanup edits survive; the segments
    are the authority on timing. They meet at the [mm:ss] prefix, which cleanup
    is told to leave alone: a line's whole-second stamp finds the segment it came
    from, and with it the fractional start and the end time whisper reported. A
    line whose stamp finds nothing runs until the next line starts.
    """
    cues = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        match = STAMP_RE.match(line)
        body = line[match.end():].strip() if match else line
        if not match:
            if cues and body:      # a wrapped line belongs to the cue above it
                cues[-1][2] += " " + body
            continue
        if not body:
            continue
        hours, minutes, secs = (int(g or 0) for g in match.groups())
        cues.append([hours * 3600 + minutes * 60 + secs, None, body])

    timing = {}
    for start, end, _ in segments:
        timing.setdefault(int(start), []).append((start, end))
    for cue in cues:
        found = timing.get(cue[0])
        if found:
            cue[0], cue[1] = found.pop(0) if len(found) > 1 else found[0]
        else:
            cue[0], cue[1] = float(cue[0]), 0.0
    for index, cue in enumerate(cues):
        following = cues[index + 1][0] if index + 1 < len(cues) else 0.0
        if following > cue[0]:
            cue[1] = min(cue[1], following) if cue[1] > cue[0] else following
        elif cue[1] <= cue[0]:
            cue[1] = cue[0] + MIN_SUBTITLE_SECONDS

    blocks = [
        f"{number}\n{srt_timestamp(start)} --> {srt_timestamp(end)}\n{body}"
        for number, (start, end, body) in enumerate(cues, start=1)
    ]
    return "\n\n".join(blocks) + "\n" if blocks else ""


def _reap(proc):
    """Leave nothing running behind a conversion that did not finish."""
    if proc.poll() is None:
        proc.kill()
        proc.wait()


def _to_wav(path, workdir, aborter=None):
    out = os.path.join(workdir, "audio.wav")
    return _ffmpeg(["-i", path, "-vn", "-ac", "1", "-ar", str(RATE),
                    "-c:a", "pcm_s16le", out], out, aborter)


def _to_mp3(wav_path, workdir, name, aborter=None):
    """The same audio at a fifth of the size.

    Which is the whole of it: uncompressed, an hour of speech is four uploads
    and so three cuts, and every cut is a chance of the model losing the thread
    of where its cues should end. Encoded it is one upload and no cuts. The
    bitrate is far above what a 16 kHz mono voice has left to lose.
    """
    out = os.path.join(workdir, name)
    try:
        return _ffmpeg(["-i", wav_path, "-c:a", "libmp3lame", "-b:a", MP3_BITRATE, out],
                       out, aborter)
    except api.ApiError:
        # An ffmpeg built without the encoder, which is rare and not worth
        # failing over: the WAV transcribes just as well, it only has to be cut
        # up more often to fit in a request.
        return wav_path


def _ffmpeg(args, out, aborter=None):
    proc = subprocess.Popen(
        ["ffmpeg", "-nostdin", "-y", *args],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", creationflags=spawn.NO_WINDOW,
    )
    # A two hour film is a minute of ffmpeg, which is a minute of a Stop button
    # doing nothing unless the abort reaches the process itself.
    with contextlib.ExitStack() as stack:
        stack.callback(_reap, proc)
        if aborter is not None:
            stack.enter_context(aborter.holding(proc.kill))
        _stdout, stderr = proc.communicate()
    if aborter is not None:
        aborter.check()
    if proc.returncode != 0 or not os.path.exists(out):
        tail = (stderr or "").strip().splitlines()
        raise api.ApiError(t("Could not read the file: {error}",
                             error=tail[-1] if tail else proc.returncode))
    return out


def wav_seconds(wav_path):
    with contextlib.closing(wave.open(wav_path, "rb")) as src:
        return src.getnframes() / (src.getframerate() or RATE)


def chunk_seconds(path, duration, provider=""):
    """How many seconds of this audio fit in one request, or 0 when all of it does.

    Measured rather than worked out: what an encoder makes of an hour of speech
    depends on the speech, and the file on disk is the only honest answer. How
    much fits depends on who is being sent it, because one of them takes the
    audio as text.
    """
    # No provider named means the limit the multipart ones share.
    limit = api.upload_limit(provider) if provider else api.MULTIPART_UPLOAD_LIMIT
    if duration <= 0:
        return 0.0
    size = os.path.getsize(path)
    fits = duration * limit / size * 0.95 if size > limit else duration
    seconds = max(60.0, min(fits, MAX_CHUNK_SECONDS))
    return 0.0 if seconds >= duration else seconds


def whole_timeout(seconds):
    """How long a request carrying `seconds` of audio is waited for."""
    return max(HOSTED_TIMEOUT, seconds * WHOLE_WAIT_PER_SECOND)


def longest_chunk(target, ceiling):
    """The most seconds of audio one request to `target` may carry, at most
    `ceiling`.

    Shorter for a server of one's own, whichever its model and wherever its
    address points: a tunnel may stand in between, and a tunnel's near end
    can listen on this machine too. Everywhere else the long chunk stays,
    since every cut is a place a word can be lost.
    """
    if target.provider == "custom":
        return min(ceiling, CUSTOM_CHUNK_SECONDS)
    return ceiling


# What trim_silence hands back: one entry per piece it kept, saying where the
# piece begins in the trimmed file and where it began in the recording.
Kept = collections.namedtuple("Kept", "trimmed original seconds")


def trim_silence(wav_path, out_path, spans):
    """Write only `spans` of `wav_path` to `out_path`; say what was kept.

    A meeting is two channels of the same length, each quiet for as long as
    the other side is talking, so an hour of it is two hours to be charged
    for however little was said. Cutting the quiet out before anything is
    uploaded is what that costs instead of what it lasted.

    The pieces are joined end to end, so what comes back is on a clock of its
    own. restore_times is what puts it back on the recording's.
    """
    if not spans:
        return []
    with contextlib.closing(wave.open(wav_path, "rb")) as src:
        rate = src.getframerate()
        width = src.getsampwidth()
        channels = src.getnchannels()
        total = src.getnframes()
        kept, at = [], 0.0
        with contextlib.closing(wave.open(out_path, "wb")) as out:
            out.setnchannels(channels)
            out.setsampwidth(width)
            out.setframerate(rate)
            for start, end in spans:
                first = max(0, int(start * rate))
                last = min(total, int(end * rate))
                if last <= first:
                    continue
                src.setpos(first)
                out.writeframes(src.readframes(last - first))
                seconds = (last - first) / rate
                kept.append(Kept(at, first / rate, seconds))
                at += seconds
    return kept


def restore_time(when, kept):
    """A time in the trimmed audio, as a time in what was recorded."""
    if not kept:
        return when
    for piece in kept:
        if when < piece.trimmed + piece.seconds:
            # Before the first piece cannot happen, but a time inside one is
            # that far into the stretch it was cut from.
            return piece.original + max(0.0, when - piece.trimmed)
    # Past everything that was kept: a model may answer a hair beyond what it
    # was given, and that must not throw the rest of the document off.
    last = kept[-1]
    return last.original + last.seconds


def restore_times(segments, kept, pad=0.0):
    """[(start, end, text)] moved back onto the recording's own clock.

    `pad` is the quiet each piece was kept with on either side of its
    speech. A start a model puts in the quiet a piece ends on is the next
    piece's speech heard a moment early, and an end in the quiet a piece
    begins with is the last one's heard a moment late: moved as they are,
    either crossed the whole pause that was cut out between them.
    """
    out = []
    for start, end, text in segments:
        start = _restore_start(start, kept, pad)
        out.append((start, max(start, _restore_end(end, kept, pad)), text))
    return out


def _restore_start(when, kept, pad):
    for piece, following in zip(kept, kept[1:]):
        joint = piece.trimmed + piece.seconds
        if joint - pad <= when < joint:
            return following.original
    return restore_time(when, kept)


def _restore_end(when, kept, pad):
    for before, piece in zip(kept, kept[1:]):
        if piece.trimmed < when <= piece.trimmed + pad:
            return before.original + before.seconds
    return restore_time(when, kept)


def _with_lengths(chunks):
    """(path, offset, length in seconds) for each WAV chunk `chunks` yields."""
    with contextlib.closing(chunks):
        for path, offset in chunks:
            yield path, offset, wav_seconds(path)


def split_wav(wav_path, workdir, seconds=WAV_CHUNK_SECONDS, overlap=OVERLAP_SECONDS):
    """[(chunk path, offset in seconds)], a single entry for short files.

    Every chunk but the first starts `overlap` seconds inside the one before it,
    so the sentence the cut fell in the middle of is heard whole by one of them.
    stitch() is what drops the telling that was cut short.
    """
    return list(iter_wav_chunks(wav_path, workdir, seconds, overlap))


def wav_chunk_count(wav_path, seconds=WAV_CHUNK_SECONDS,
                    overlap=OVERLAP_SECONDS):
    """Number of pieces before writing any, for progress on a lazy run."""
    with contextlib.closing(wave.open(wav_path, "rb")) as src:
        total = src.getnframes()
        per_chunk = int(seconds * src.getframerate())
        if per_chunk <= 0 or total <= per_chunk:
            return 1
        step = per_chunk - int(max(0.0, min(overlap, seconds / 2))
                               * src.getframerate())
        return 1 + max(0, (total - per_chunk + step - 1) // step)


def iter_wav_chunks(wav_path, workdir, seconds=WAV_CHUNK_SECONDS,
                    overlap=OVERLAP_SECONDS, aborter=None):
    """Write and yield one bounded WAV chunk at a time.

    The caller may unlink each yielded chunk after transcription, so a long
    recording never leaves a second full copy of itself in the work directory.
    """
    with contextlib.closing(wave.open(wav_path, "rb")) as src:
        rate = src.getframerate()
        total = src.getnframes()
        per_chunk = int(seconds * rate)
        if per_chunk <= 0 or total <= per_chunk:
            yield wav_path, 0.0
            return

        # Half a chunk is the most an overlap can be and still be an overlap.
        step = per_chunk - int(max(0.0, min(overlap, seconds / 2)) * rate)
        position = 0
        index = 0
        while position < total:
            # What is left is shorter than the overlap, so the chunk before this
            # one already holds all of it.
            if index and total - position <= per_chunk - step:
                break
            src.setpos(position)
            path = os.path.join(workdir, f"chunk-{index:03d}.wav")
            with contextlib.closing(wave.open(path, "wb")) as dst:
                dst.setnchannels(src.getnchannels())
                dst.setsampwidth(src.getsampwidth())
                dst.setframerate(rate)
                remaining = min(per_chunk, total - position)
                while remaining:
                    if aborter is not None:
                        aborter.check()
                    frames = src.readframes(min(remaining, rate))
                    if not frames:
                        break
                    dst.writeframes(frames)
                    remaining -= len(frames) // (src.getsampwidth()
                                                * src.getnchannels())
            yield path, position / rate
            index += 1
            position += step


def untimed(answer):
    """Whether a chunk's answer is its text alone, without times.

    api.transcribe_segments hands that back as one cue of no length at the
    chunk's start; one word with a start and no length anywhere else is a
    time like any other, and is lined up like one.
    """
    return len(answer) == 1 and answer[0][0] == answer[0][1] == 0.0


def within(cues, seconds):
    """A chunk's cues, kept to what a chunk `seconds` long can have heard.

    A model may write a cue past the end of what it was sent: half a minute
    past it, measured on a home server's turbo. Left in, it stood for the
    chunk's last cue at the next seam, and the next chunk gave way to it
    there and lost what it had heard. One begun within a second of the end
    is the last word put a moment late, and stays, at the end. The callers
    leave the last chunk alone: nothing after it hears that part again.
    """
    return [(min(start, seconds), min(end, seconds), *rest)
            for start, end, *rest in cues if start < seconds + SEAM_SLACK_SECONDS]


def _plain(word):
    return re.sub(r"\W+", "", word.casefold())


def _untold(text, kept, rest, halved=True):
    """`text` without the words at its end that `kept` begins by telling.

    `rest` is the cue's speaker where there is one: another voice's words
    are not this cue's to give up. Fewer than RETOLD_WORDS alike word for
    word is taken for chance and left alone.

    Two tellings seldom agree word for word, though: the cut may halve this
    cue's last word (`halved`: it is the cut one), the new chunk may start
    in the middle of its first one, and either may hear a word otherwise.
    So where they do not, the end of this cue is taken off from the latest
    place where RETOLD_ANCHOR of the new telling's opening words begin - if
    what follows from there reads like the new telling, rather than like
    three words that happen to be said twice. The RETOLD_AFTER words right
    after them have to as well, a halved last word left out: one of the
    three heard otherwise at the cut left only an earlier saying of them,
    and the rest, mostly the retold part, read alike enough to lose all
    said between. A cue that loops a few words has a place for every loop,
    and RETOLD_TRIES of them are as far as it is worth looking.
    """
    words = text.split()
    spoken = [(index, plain) for index, plain in enumerate(map(_plain, words))
              if plain]
    plains = [plain for _, plain in spoken]
    told = [plain for _, _, line, *who in kept if who == rest
            for plain in map(_plain, line.split()) if plain]
    told = told[:len(plains) + RETOLD_ANCHOR]

    def cut(at):
        return " ".join(words[:spoken[at][0]])

    for count in range(min(len(plains), len(told)), RETOLD_WORDS - 1, -1):
        # Word for word, or but for a halved last word.
        if plains[-count:] == told[:count] or (
                halved and count > RETOLD_WORDS
                and plains[-count:-1] == told[:count - 1]):
            return cut(len(plains) - count)
    # Latest first by where the new telling would begin in this cue; for
    # one beginning, the earliest of its words found, so as little as can
    # be is said twice.
    found = sorted(((at, lead) for lead in range(RETOLD_ANCHOR)
                    for at in range(len(plains) - RETOLD_ANCHOR + 1)
                    if len(told) >= lead + RETOLD_ANCHOR
                    and plains[at:at + RETOLD_ANCHOR] == told[lead:lead + RETOLD_ANCHOR]),
                   key=lambda place: (place[0] - place[1], -place[1]), reverse=True)

    def alike(mine, theirs):
        return difflib.SequenceMatcher(None, mine, theirs,
                                       autojunk=False).ratio() >= RETOLD_LIKENESS

    for at, lead in found[:RETOLD_TRIES]:
        tail = plains[at:]
        after = tail[RETOLD_ANCHOR:RETOLD_ANCHOR + RETOLD_AFTER]
        if halved and len(tail) <= RETOLD_ANCHOR + RETOLD_AFTER:
            after = after[:-1]
        told_after = told[lead + RETOLD_ANCHOR:lead + RETOLD_ANCHOR + len(after)]
        if (not after or alike(after, told_after)) \
                and alike(tail, told[lead:lead + len(tail)]):
            return cut(at)
    return text


def stitch(collected, incoming, offset, untimed=False, reach=None):
    """Add a chunk's segments to the ones before it, minus what was heard twice.

    `incoming` is moved to the recording's time already, and `offset` is
    where its chunk starts. The chunks overlap, so the sentence the cut
    landed in is in both of them: cut short as the last cue of the chunk
    before, and whole somewhere in this one. This chunk's telling stands
    from the first of its cues that reaches past where that last cue
    begins (the seam); its cues before that are dropped, and the cues still
    run forwards.

    A cue of the chunk before that reaches past the seam gives way only
    where this chunk is sure to have it: it began within a second of the
    seam, which is the same telling put a moment apart, and none of this
    chunk's dropped cues reaches into it; or it is the cut last cue and
    this chunk kept every cue it had from there on. One begun before this
    chunk stays whatever else, and so does one begun within a second after
    its start when this chunk began in the middle of somebody speaking: a
    start reported a moment late may be a word it began too late to hear.
    Any other
    such cue stays, cut off at the seam. Two chunks put the same pause
    tenths of a second apart, a server that answers in thirty-second
    blocks puts the seam in the middle of one, and one side of a meeting
    may speak and go quiet; giving way by where a cue ends lost whole
    sentences there. The part of a cue that stays past the seam is told
    again by this chunk, and the words at its end this chunk begins with
    are taken off it, so they are said once.

    `untimed` is an answer of text alone (see untimed()): nothing to line
    it up by, and dropping it lost the whole chunk. `reach` is where the
    chunk before ended: its last cue can have had a word halved by the cut
    only if it ran on to there (None: take it that it did).
    """
    if not collected:
        return list(incoming)
    if untimed and incoming:
        # It goes after what came before, the times kept from running
        # backwards.
        after = collected[-1][1]
        start, end, *rest = incoming[0]
        return collected + [(max(start, after), max(end, after), *rest)]
    *earlier, last = collected
    first = next((index for index, segment in enumerate(incoming)
                  if segment[1] > last[0]), None)
    if first is None:
        return collected
    # From the first on, whatever its neighbours: two voices at once put a
    # short cue inside a long one, and it was in neither chunk's share.
    kept = incoming[first:]
    seam = kept[0][0]
    # How far this chunk's dropped cues reach: a cue of the chunk before
    # that they reach into may have its only kept telling there.
    told = max((segment[1] for segment in incoming[:first]), default=None)

    # Its first cue at its very start: this chunk began in the middle of
    # somebody speaking, and may have missed the first word of it.
    midway = incoming[0][0] < offset + MIDWAY_SECONDS

    def stays(start, end, cut):
        if end <= seam or start < offset:
            return True
        if midway and start < offset + SEAM_SLACK_SECONDS:
            return True
        if start >= seam - SEAM_SLACK_SECONDS:
            return told is not None and told > start
        # Begun well ahead of the seam. Of the cut cue, this chunk's telling
        # is whole only when it dropped none of its own cues for it.
        return not cut or first > 0

    head = []
    for (start, end, text, *rest), cut in ([(cue, False) for cue in earlier]
                                           + [(last, True)]):
        if not stays(start, end, cut):
            continue
        if end > seam:
            halved = cut and (reach is None or end >= reach - SEAM_SLACK_SECONDS)
            untold = _untold(text, kept, rest, halved=halved)
            # Told again, but by a second saying of it, where this chunk's
            # own telling of this cue is among the cues it dropped (one
            # begun with it): no fewer words stay than that telling has.
            twin = max((len(other[2].split()) for other in incoming[:first]
                        if abs(other[0] - start) < SEAM_SLACK_SECONDS), default=0)
            if len(untold.split()) >= twin:
                text = untold
            if not text:
                continue
        # A start past the seam stays at it, so the cues still run forwards.
        head.append((min(start, seam), min(end, seam), text, *rest))
    return head + kept


def split_text(text, timestamps):
    """Break long text into cleanup-sized blocks, never mid-line."""
    if len(text) <= CLEANUP_CHUNK_CHARS:
        return [text]
    separator = "\n" if timestamps else " "
    blocks, current = [], ""
    for part in text.split(separator):
        candidate = f"{current}{separator}{part}" if current else part
        if len(candidate) > CLEANUP_CHUNK_CHARS and current:
            blocks.append(current)
            current = part
        else:
            current = candidate
    if current:
        blocks.append(current)
    return blocks
