"""Raw PCM capture with a live level meter.

Dictation records one source through pw-record. A meeting records two of them at
once, the microphone and what comes out of the speakers, and for that it goes
through ffmpeg instead: one process reading both devices and merging them into
the two channels of a single stream, which is the only way the two stay aligned
with each other over an hour.
"""

import array
import collections
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import wave

from PyQt6.QtCore import QObject, pyqtSignal

import config as cfg
import spawn
from i18n import t

RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2  # s16
CHUNK_FRAMES = 1024
CHUNK_BYTES = CHUNK_FRAMES * SAMPLE_WIDTH * CHANNELS
CHUNK_LATENCY_MS = round(CHUNK_FRAMES / RATE * 1000)
MIN_FRAMES = int(RATE * 0.25)
# Exact zeroes are stronger evidence than a quiet room: a live microphone has
# a noise floor, while a muted or stalled channel commonly hands over zeroes.
# The warning is deliberately non-blocking; the far side of the meeting is
# still valuable, and nobody should have to speak at the instant recording
# starts merely to prove that a device exists.
QUIET_MIC_SECONDS = 10
QUIET_MIC_SHARE = 0.5


def _interrupt_linux(proc):
    """SIGINT is how a recorder is asked to stop and hand over what it has."""
    proc.send_signal(signal.SIGINT)


def _interrupt_windows(proc):
    """There is no SIGINT to send here.

    Popen.send_signal raises ValueError for it, which is not among the
    exceptions the caller survives, and a console event needs a console a tray
    process does not have. What terminating loses is the one avio block still
    inside ffmpeg; everything already in the pipe is still read out of it after
    the process is gone.
    """
    proc.terminate()


def _interrupt(proc):
    return (_interrupt_windows(proc) if sys.platform == "win32"
            else _interrupt_linux(proc))


class Recorder(QObject):
    """Runs the available sound-server recorder and reads raw PCM from stdout."""

    level = pyqtSignal(float)              # 0.0 - 1.0, for the waveform
    stopped = pyqtSignal(str, float, object)  # wav path, duration (s), per-chunk RMS
    failed = pyqtSignal(str)
    died = pyqtSignal()                    # the capture ended on its own, audio in hand

    def __init__(self, parent=None):
        super().__init__(parent)
        self._paused = False
        # Told of every chunk the recording keeps, on the pump's own thread:
        # the live transcriber, when one is listening. None otherwise.
        self.chunk_sink = None
        self._proc = None
        self._thread = None
        self._finisher = None
        # The WAV the last stop wrote, until somebody takes it: see
        # take_landed.
        self._landed = None
        self._log = None
        self._buffer = bytearray()
        self._rms = []
        self._cancelled = False
        self._stopping = False
        self._lock = threading.Lock()

    def _read_log(self):
        """What the recorder said about itself, or "" when it said nothing."""
        if self._log is None:
            return ""
        try:
            self._log.seek(0)
            return self._log.read().decode("utf-8", "replace").strip()
        except (OSError, ValueError):
            return ""

    def _drop_log(self):
        log, self._log = self._log, None
        if log is not None:
            try:
                log.close()
            except OSError:
                pass

    @property
    def active(self):
        return self._thread is not None and self._thread.is_alive()

    @property
    def paused(self):
        return self._paused

    def pause(self, value=True):
        """Stop taking sound in without letting go of the microphone.

        The capture program keeps running and keeps handing blocks over;
        they are dropped as they arrive rather than kept. Stopping it
        instead would mean asking the sound server for the device again on
        the way back, and that is the one moment another application can
        take it: a recording would be lost to the phone call it was held
        for. What was said while it was held is gone, which is the point.
        The two halves meet as one splice, with none of the room between.
        """
        self._paused = bool(value)

    def start(self, target="", max_seconds=300):
        """Start capturing. True when it began; False when it was refused,
        which `failed` says the reason of when there is one to say."""
        if self.active:
            return False
        self._paused = False
        if self._finisher is not None and self._finisher.is_alive():
            # The recording before this one is still being finished, and the
            # finisher has yet to take what the buffer holds: a capture
            # started now would have its copy walk off with the new one's
            # opening. It stays refused until the stop is done with, which
            # is how it always was - a stop that waited used to make this
            # unreachable by blocking the caller until it was.
            return False
        cmd = recording_command(target)
        if not cmd:
            if sys.platform == "win32" and not target and shutil.which("ffmpeg"):
                # ffmpeg is there and no device was asked for by name: what
                # is missing is a microphone to record from, not the
                # program that would have recorded it.
                self.failed.emit(t("No microphone was found. Connect one "
                                   "and try again."))
            else:
                self.failed.emit(t("No audio recorder found. Install ffmpeg.")
                                 if sys.platform == "win32" else
                                 t("No audio recorder found. Install "
                                   "pulseaudio-utils or pipewire-audio."))
            return False

        try:
            # A file rather than a pipe, for the reason the meeting recorder
            # gives: the capturing program talks about itself for as long as
            # it runs, only its stdout is read while it does, and a pipe
            # nobody drains fills up and blocks whoever is writing to it. That
            # would stop the recording partway through, with the explanation
            # sitting unread in the pipe that caused it.
            self._log = tempfile.TemporaryFile()
            self._proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=self._log, bufsize=0,
                creationflags=spawn.NO_WINDOW,
            )
        except OSError as exc:
            self._drop_log()
            self.failed.emit(t("Could not start recording: {error}", error=exc))
            return False

        self._buffer = bytearray()
        self._rms = []
        self._cancelled = False
        self._stopping = False
        self._max_bytes = int(max_seconds * RATE * SAMPLE_WIDTH * CHANNELS)
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()
        return True

    def _pump(self):
        proc = self._proc
        stdout = proc.stdout
        try:
            while True:
                chunk = stdout.read(CHUNK_BYTES)
                if not chunk:
                    break
                if self._paused:
                    # Read and thrown away rather than left in the pipe: a
                    # pipe nobody empties fills up, and the capture program
                    # blocks on a full one instead of waiting for the resume.
                    # Nothing is said about it either: the ribbon holds still.
                    continue
                peak, rms = chunk_levels(chunk)
                with self._lock:
                    self._buffer.extend(chunk)
                    self._rms.append(rms)
                    too_long = len(self._buffer) >= self._max_bytes
                sink = self.chunk_sink
                if sink is not None:
                    sink(chunk)
                self.level.emit(peak)
                if too_long:
                    self._terminate()
                    break
        except (OSError, ValueError):
            pass
        with self._lock:
            captured = bool(self._buffer)
        if self._stopping or self._cancelled:
            return
        if captured:
            # The capture ended on its own with something in hand: the
            # microphone went away, or the recorder quit. Nothing more will
            # arrive from it, and the recording is worth what it holds, so
            # the one who started it is told - a stop from the caller writes
            # the buffer out and the words are kept - rather than the run
            # standing there, indicator alight, until the user notices the
            # waveform has gone still.
            self.died.emit()
            return
        detail = self._read_log()
        self.failed.emit(t(
            "Audio recorder stopped before receiving sound: {error}",
            error=detail or f"exit code {proc.returncode}",
        ))

    def _terminate(self):
        self._stopping = True
        proc = self._proc
        if proc and proc.poll() is None:
            try:
                _interrupt(proc)
                proc.wait(timeout=1.5)
            except (subprocess.TimeoutExpired, OSError):
                # A kill alone ends the recorder but leaves it unreaped - a
                # zombie - until this process exits; a short wait collects it.
                try:
                    proc.kill()
                    proc.wait(timeout=1.5)
                except (subprocess.TimeoutExpired, OSError):
                    pass

    def cancel(self):
        self._cancelled = True
        self._terminate()
        if self._thread:
            self._thread.join(timeout=2)
        self._thread = None
        self._proc = None
        self._drop_log()
        with self._lock:
            self._buffer = bytearray()

    def stop(self):
        """End the recording and write the WAV file.

        The asking is all that happens on the thread this is called from,
        which is the one the interface is drawn on: the waiting for the
        recorder to be collected, the joining of the pump, the copy of the
        buffer and the write of the WAV are what a stop used to freeze that
        thread for - for as long as ffmpeg took to leave - so they run on a
        short-lived finisher thread instead, and `stopped` is emitted from
        there once the file is on disk, queued to this object's thread
        exactly as the pump's `level` and `failed` already are.
        """
        if not self._proc:
            return
        self._stopping = True
        proc, self._proc = self._proc, None
        pump, self._thread = self._thread, None
        log, self._log = self._log, None
        if proc.poll() is None:
            try:
                _interrupt(proc)
            except OSError:
                pass
        self._finisher = threading.Thread(
            target=self._finish, args=(proc, pump, log), daemon=True)
        self._finisher.start()

    def wait_finished(self, timeout=5):
        """Wait out whatever a stop left finishing, bounded.

        Quit is the one caller that cannot hear the `stopped` a finisher
        queues: the event loop it would arrive through is on its way out,
        and the WAV the finisher is still writing is the recording. What
        quit waits for instead is the file landing, and that needs the
        finisher done; anything past `timeout` is abandoned as it always
        was, rather than hanging the exit on it.
        """
        finisher = self._finisher
        if finisher is not None:
            finisher.join(timeout=timeout)

    def take_landed(self):
        """The WAV the last stop wrote, once, when its announcement has not
        been taken. Quit is the caller: `stopped` is queued to a loop on its
        way out, and nobody would otherwise take the file off this
        recorder's hands. Whoever hears `stopped` takes it too, so a
        recording heard is not also kept."""
        path, self._landed = self._landed, None
        return path

    def _finish(self, proc, pump, log):
        """The rest of a stop: collect the recorder, take what it captured,
        write the WAV, and say where it is."""
        try:
            proc.wait(timeout=1.5)
        except (subprocess.TimeoutExpired, OSError):
            # A kill alone ends the recorder but leaves it unreaped - a
            # zombie - until this process exits; a short wait collects it.
            try:
                proc.kill()
                proc.wait(timeout=1.5)
            except (subprocess.TimeoutExpired, OSError):
                pass
        if pump:
            pump.join(timeout=2)
        if log is not None:
            try:
                log.close()
            except OSError:
                pass

        with self._lock:
            pcm = bytes(self._buffer)
            rms = list(self._rms)
            self._buffer = bytearray()

        if self._cancelled:
            return

        try:
            frames = len(pcm) // (SAMPLE_WIDTH * CHANNELS)
            if frames < MIN_FRAMES:  # a stray keypress, not speech
                self.failed.emit(t("Recording too short, speak for at least 0.3 s"))
                return

            path = write_wav(pcm)
            self._landed = path
            self.stopped.emit(path, frames / RATE, rms)
        except Exception as exc:      # noqa: BLE001 - said out loud, not swallowed
            # This runs on a daemon thread nobody catches for, so what it
            # raises used to kill it between the buffer copy and the
            # announcement: neither `stopped` nor `failed` was ever emitted
            # and the app stayed BUSY for good, a start needing IDLE and a
            # cancel needing a recording. The failure is said instead,
            # through the one door that returns the machine to IDLE.
            self.failed.emit(t("Could not save the recording: {error}", error=exc))


def write_wav(pcm, rate=RATE, channels=CHANNELS, width=SAMPLE_WIDTH):
    fd, path = tempfile.mkstemp(prefix="dikte-", suffix=".wav")
    with open(fd, "wb") as raw, wave.open(raw, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(width)
        wav.setframerate(rate)
        wav.writeframes(pcm)
    return path


# What parec is asked for on the other platform, in the options ffmpeg has for
# it: hand each block over as it is ready, and make a block the unit the level
# meter reads. Left alone it buffers, which the waveform shows as a still bar
# that jumps, and which can cost the tail of a recording on the way out.
_FFMPEG_HEAD = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error"]
_FFMPEG_TAIL = ["-ac", str(CHANNELS), "-ar", str(RATE), "-f", "s16le",
                "-flush_packets", "1", "-blocksize", str(CHUNK_BYTES), "-"]

# How much the DirectShow device is allowed to gather before handing any of it
# over, in milliseconds. Its own default is around half a second, which arrives
# as a waveform that stands still and then jumps eight chunks at once.
DSHOW_BUFFER_MS = 50


def _recording_command_windows(target=""):
    """ffmpeg is what reads a microphone from a command line here, and it has
    two capture devices to do it through.

    OpenAL opens one in about a third of the time DirectShow takes, hands the
    samples over in pieces a third the size, and knows what the default device
    is, which DirectShow does not. On a key press all three matter: the first
    is the start of the sentence, and the third is a second of enumerating
    devices that a recording would otherwise wait behind.

    Not every ffmpeg is built with it, so DirectShow stays as the fallback,
    the same way pw-record stands behind parec on the other platform.
    """
    if not shutil.which("ffmpeg"):
        return []
    if _has_openal():
        # An empty name is the default device, which is what no target means.
        return [*_FFMPEG_HEAD, "-f", "openal", "-i", target, *_FFMPEG_TAIL]
    if not target:
        found = _list_sources_dshow()
        if not found:
            return []
        target = found[0][0]
    return [*_FFMPEG_HEAD, "-audio_buffer_size", str(DSHOW_BUFFER_MS),
            "-f", "dshow", "-i", f"audio={target}", *_FFMPEG_TAIL]


def _recording_command_linux(target=""):
    """Return a raw-s16 capture command for the sound server on this desktop.

    parec works with both PulseAudio and PipeWire's PulseAudio compatibility
    service, and its source names are the same ones shown by list_sources().
    Keep pw-record as the fallback for minimal native-PipeWire installations.
    """
    if shutil.which("parec"):
        cmd = [
            "parec", "--record", "--raw", f"--rate={RATE}",
            f"--channels={CHANNELS}", "--format=s16le",
            # Left alone, parec holds about two seconds before handing anything
            # over, and then hands over all of it at once: the level meter sits
            # still and jumps, and the tail of a recording can be lost on the
            # way out. A chunk of the meter is the unit the rest of this file
            # is measured in, so ask for that.
            f"--latency-msec={CHUNK_LATENCY_MS}",
        ]
        if target:
            cmd.append(f"--device={target}")
        return cmd
    if shutil.which("pw-record"):
        cmd = [
            "pw-record", "--raw", f"--rate={RATE}",
            f"--channels={CHANNELS}", "--format=s16",
        ]
        if target:
            cmd.append(f"--target={target}")
        cmd.append("-")
        return cmd
    return []


def recording_command(target=""):
    """The raw-s16 capture command for this platform's sound system."""
    return (_recording_command_windows(target) if sys.platform == "win32"
            else _recording_command_linux(target))


# How far the two streams are allowed to come apart before the longer one is
# trimmed. They are clocked by separate hardware, so over an hour one of them
# ends up with frames the other will never have a partner for. A tenth of a
# second is under a syllable, and letting the pile grow instead would put the
# two halves of the meeting minutes apart by the end of it.
MAX_DRIFT_FRAMES = RATE // 10
CAPTURE_RETRY_SECONDS = 0.5
CAPTURE_RECOVERY_SECONDS = 12.0
CAPTURE_MAX_ATTEMPTS = 8
CAPTURE_STALL_SECONDS = 2.0
# Drivers can take several seconds to open both endpoints on a cold start.
# The short stall limit applies only after the first successful read.
CAPTURE_STARTUP_SECONDS = 8.0
CAPTURE_DEVICE_CHECK_SECONDS = 1.0


class _LoopbackCapture:
    """The microphone and the speaker output, shaped like a process.

    The meeting recorder drives one ffmpeg reading both devices, and reads
    interleaved stereo out of its stdout. Windows has no ffmpeg input that
    carries what the speakers are playing, but it does have WASAPI loopback,
    which is two streams rather than one. Wearing the shape of the process
    keeps everything the recorder does with what comes out of it, the WAV, the
    level meter, the duration cap, exactly as it already is.

    Two streams also means two clocks. What is written is one frame of each per
    frame of the file, and whichever runs ahead is trimmed back rather than
    left to build a pile that never finds a partner.
    """

    def __init__(self, mic_stream, system_stream, *, factories=None,
                 device_checks=None, chosen=(False, False)):
        self._buffers = [bytearray(), bytearray()]
        self._out = bytearray()
        self._lock = threading.Lock()
        self._arrived = threading.Condition(self._lock)
        self._stop = threading.Event()
        self._done = threading.Event()
        self.returncode = None
        self.error = ""
        self.stderr = None
        self.stdout = _CaptureReader(self)
        self._factories = factories
        self._device_checks = device_checks or (None, None)
        # Per channel: whether its device was picked by the user, so that a
        # changed check means that device left or came back rather than that
        # Windows' default moved.
        self._chosen = chosen
        self._started = time.monotonic()
        self._last_data = [self._started, self._started]
        self._last_return = [self._started, self._started]
        self._received = [False, False]
        self._issues = []
        self._open_issues = [None, None]
        self._status_events = collections.deque()
        self.status_callback = None
        self._clock_frames = 0
        self._segments = [collections.deque(), collections.deque()]
        self._next_frames = [None, None]
        self._last_clock = self._started
        # One thread each, and not for tidiness. Asking a stream for what it
        # has waits until it has some, and a turn spent waiting on one of them
        # is a turn the other spends overflowing: read in one thread the two
        # together hand over less than half of real time, and the driver
        # reports the gaps as a discontinuity.
        self._threads = [
            threading.Thread(target=self._drain, args=(index, stream), daemon=True)
            for index, stream in enumerate((mic_stream, system_stream))
        ]
        for thread in self._threads:
            thread.start()
        if factories is not None:
            self._clock_thread = threading.Thread(target=self._clock,
                                                  daemon=True)
            self._threads.append(self._clock_thread)
            self._clock_thread.start()

    @property
    def capture_issues(self):
        with self._lock:
            return [dict(issue) for issue in self._issues]

    def _status(self, state, message):
        self._status_events.append((state, message))
        self._arrived.notify_all()

    def _dispatch_status(self):
        with self._lock:
            events = list(self._status_events)
            self._status_events.clear()
        if self.status_callback is not None:
            for state, message in events:
                self.status_callback(state, message)

    def _begin_issue(self, index, reason, since=None, observed=None):
        now = time.monotonic()
        with self._arrived:
            if self._stop.is_set() or self._open_issues[index] is not None:
                return
            if observed is not None:
                source, value = observed
                if (self._last_data if source == "data" else self._last_return)[index] != value:
                    return
            issue = {"channel": "microphone" if index == 0 else "system",
                     "start": max(0.0, (now if since is None else since)
                                  - self._started),
                     "end": None, "reason": reason}
            self._issues.append(issue)
            self._open_issues[index] = issue
            self._next_frames[index] = None
            self._status("recovering", t(
                "{channel} disconnected. Reconnecting; available audio "
                "is still being saved. ({error})",
                channel=t("Microphone") if index == 0 else t("Speaker output"),
                error=reason))
        print(f"Meeting capture: {issue['channel']}: {reason}", file=sys.stderr)

    def _recovered(self, index):
        with self._arrived:
            issue = self._open_issues[index]
            if issue is None or self._stop.is_set():
                return
            issue["end"] = max(issue["start"], time.monotonic() - self._started)
            self._open_issues[index] = None
            if not any(self._open_issues):
                self._status("recording", t(
                    "Audio devices reconnected. Recording continues; the "
                    "interruption is marked in the meeting."))

    def _fail(self, index, reason, issue=None):
        with self._arrived:
            if self._stop.is_set() or (issue is not None and self._open_issues[index] is not issue):
                return
            self.error = t("{channel} could not reconnect: {error}",
                           channel=t("Microphone") if index == 0 else t("Speaker output"),
                           error=reason)
            self.returncode = 1
            self._status("failed", self.error)
            self._stop.set()
        print(f"Meeting capture failed: {self.error}", file=sys.stderr)

    def _clock(self):
        """Keep both channels on wall time while either endpoint is recovering."""
        try:
            while not self._stop.wait(0.02):
                now = time.monotonic()
                if now - self._last_clock > CAPTURE_RECOVERY_SECONDS:
                    # Resuming after sleep must not allocate the entire missing
                    # hour in RAM. End at the last known capture time instead.
                    self._begin_issue(0, t("The audio device stopped responding."),
                                      since=self._last_clock)
                    self._fail(0, t("The audio device stopped responding."))
                    break
                self._last_clock = now
                with self._lock:
                    last_mic = self._last_data[0]
                    last_return = list(self._last_return)
                    received = list(self._received)
                    issues = list(self._open_issues)
                mic_timeout = (CAPTURE_STALL_SECONDS if received[0]
                               else CAPTURE_STARTUP_SECONDS)
                if now - last_mic >= mic_timeout:
                    self._begin_issue(0, t("The microphone stopped delivering audio."),
                                      since=last_mic, observed=("data", last_mic))
                for index in (0, 1):
                    timeout = (CAPTURE_STALL_SECONDS if received[index]
                               else CAPTURE_STARTUP_SECONDS)
                    if now - last_return[index] >= timeout:
                        self._begin_issue(index, t("The audio device stopped responding."),
                                          since=last_return[index],
                                          observed=("return", last_return[index]))
                    issue = issues[index]
                    if issue is not None and now - self._started - issue["start"] >= CAPTURE_RECOVERY_SECONDS:
                        self._fail(index, issue["reason"], issue=issue)
                self._mix_clock(now, final=False)
        except Exception as exc:  # noqa: BLE001 - a mixer failure must wake its reader
            self._fail(0, str(exc) or type(exc).__name__)
        finally:
            try:
                self._mix_clock(min(time.monotonic(), self._last_clock + 0.05),
                                final=True)
            finally:
                with self._arrived:
                    end = self._clock_frames / RATE
                    for issue in self._open_issues:
                        if issue is not None:
                            issue["start"] = min(issue["start"], end)
                            issue["end"] = end
                    self._done.set()
                    self._arrived.notify_all()

    def _mix_clock(self, now, final):
        # A short common buffer absorbs scheduler jitter. Missing samples are
        # silence on that channel only; they never shorten the meeting.
        due = max(0, int((now - self._started) * RATE)
                  - (0 if final else MAX_DRIFT_FRAMES))
        if not final:
            due -= due % CHUNK_FRAMES
        with self._arrived:
            while self._clock_frames < due:
                frames = min(CHUNK_FRAMES, due - self._clock_frames)
                end = self._clock_frames + frames
                channels = []
                for segments in self._segments:
                    data = bytearray(frames * SAMPLE_WIDTH)
                    while segments:
                        start, block = segments[0]
                        block_end = start + len(block) // SAMPLE_WIDTH
                        if start >= end:
                            break
                        first = max(start, self._clock_frames)
                        last = min(end, block_end)
                        if last > first:
                            data[(first - self._clock_frames) * SAMPLE_WIDTH:
                                 (last - self._clock_frames) * SAMPLE_WIDTH] = block[
                                     (first - start) * SAMPLE_WIDTH:
                                     (last - start) * SAMPLE_WIDTH]
                        if block_end <= end:
                            segments.popleft()
                        else:
                            break
                    channels.append(data)
                self._out += _interleave(*channels)
                self._clock_frames = end
            self._arrived.notify_all()

    def backlog_frames(self):
        with self._lock:
            if self._factories is not None:
                return max(sum(len(block) // SAMPLE_WIDTH for _, block in parts)
                           for parts in self._segments)
            return max(len(b) for b in self._buffers) // SAMPLE_WIDTH

    def _drain(self, index, stream):
        if self._factories is not None:
            self._drain_recovering(index)
            return
        try:
            with stream:
                while not self._stop.is_set():
                    block = stream.record(numframes=None)
                    if len(block):
                        with self._lock:
                            self._buffers[index] += _to_s16(block)
                            if index == 1:
                                self._trim_backlog()
                    else:
                        # Nothing to be had. Sleeping keeps this off a core it
                        # would otherwise spin on for the length of a meeting.
                        time.sleep(0.005)
                    # The microphone is the clock, so it is what moves paired
                    # frames out; the speaker side only fills its own buffer.
                    if index == 0:
                        self._pair_up()
        except Exception as exc:  # noqa: BLE001 - backends raise their own types
            # Either half disappearing invalidates the stereo contract. In
            # particular, silently losing loopback used to leave an apparently
            # healthy WAV whose remote channel was zero from that moment on.
            with self._arrived:
                self.error = str(exc)
                self.returncode = 1
                self._stop.set()
                self._done.set()
                self._arrived.notify_all()
        finally:
            if index == 0:
                # Without the microphone there is no clock and no recording.
                self._done.set()
                with self._arrived:
                    self._arrived.notify_all()

    def _device_changed(self, index):
        """Name a gap by what happened to the device, not by the code it died of.

        A stand-in or a return is routine, and what the stream failed with
        (a bare 'Error 0x100000001' from Stop) says nothing to whoever reads
        the minutes.
        """
        with self._arrived:
            issue = self._open_issues[index]
            if issue is not None:
                issue["reason"] = (
                    t("The chosen audio device left or came back.")
                    if self._chosen[index] else t("The default audio device changed."))

    def _drain_recovering(self, index):
        attempts = 0
        opened = None
        while not self._stop.is_set():
            try:
                try:
                    stream, device_id = self._factories[index]()
                except IndexError as exc:
                    # What soundcard raises for an id it finds no device
                    # with, in its own English and with the endpoint's id.
                    raise OSError(t("the device is no longer connected")) from exc
                if opened is not None and device_id != opened:
                    self._device_changed(index)
                opened = device_id
                if self._stop.is_set():
                    # Enter/exit on the owning thread also releases a recorder
                    # created just as Stop was pressed.
                    with stream:
                        pass
                    return
                with stream:
                    last_check = time.monotonic()
                    while not self._stop.is_set():
                        block = stream.record(numframes=None)
                        now = time.monotonic()
                        with self._lock:
                            if not self._received[index]:
                                self._received[index] = True
                                self._last_data[index] = now
                            self._last_return[index] = now
                        if self._stop.is_set():
                            return
                        check = self._device_checks[index]
                        if check is not None and now - last_check >= CAPTURE_DEVICE_CHECK_SECONDS:
                            last_check = now
                            if check() != device_id:
                                if self._chosen[index]:
                                    raise OSError(t("The chosen audio device left "
                                                    "or came back."))
                                raise OSError(t("The default audio device changed."))
                        if len(block):
                            data = _to_s16(block)
                            with self._lock:
                                if self._stop.is_set():
                                    return
                                self._last_data[index] = now
                                frames = len(data) // SAMPLE_WIDTH
                                start = self._next_frames[index]
                                if start is None or start < self._clock_frames:
                                    start = int((now - self._started) * RATE) - frames
                                if start < self._clock_frames:
                                    skipped = min(frames, self._clock_frames - start)
                                    data = data[skipped * SAMPLE_WIDTH:]
                                    frames -= skipped
                                    start += skipped
                                if data:
                                    self._segments[index].append((start, data))
                                self._next_frames[index] = start + frames
                                # At most a few hardware blocks may lead the
                                # clock. Drop excess drift, keeping frame positions.
                                limit = self._clock_frames + MAX_DRIFT_FRAMES + CHUNK_FRAMES * 2
                                while (self._segments[index]
                                       and self._segments[index][-1][0] > limit):
                                    self._segments[index].pop()
                                    if self._segments[index]:
                                        tail_start, tail = self._segments[index][-1]
                                        self._next_frames[index] = tail_start + len(tail) // SAMPLE_WIDTH
                                    else:
                                        self._next_frames[index] = None
                            attempts = 0
                            self._recovered(index)
                        elif index == 0 and now - self._last_data[0] >= CAPTURE_STALL_SECONDS:
                            raise OSError(t("The microphone stopped delivering audio."))
                        else:
                            if index == 1:
                                # An idle loopback legitimately returns no
                                # packets; a successful read proves it is open.
                                self._recovered(index)
                                attempts = 0
                            self._stop.wait(0.005)
            except Exception as exc:  # noqa: BLE001 - WASAPI/COM errors vary
                if self._stop.is_set():
                    return
                reason = str(exc) or type(exc).__name__
                self._begin_issue(index, reason)
                attempts += 1
                if attempts >= CAPTURE_MAX_ATTEMPTS:
                    self._fail(index, reason)
                    return
                if self._stop.wait(CAPTURE_RETRY_SECONDS):
                    return

    def _pair_up(self):
        """Move what the microphone has into the interleaved output.

        The microphone is the clock, and not by preference. A loopback stream
        hands over nothing at all while nothing is being played rather than
        handing over silence, so waiting for the two to have the same number
        of frames would stop the recording for every quiet stretch of the
        meeting, which is most of one somebody is talking through. An hour of
        meeting is an hour of microphone; what the speakers did through it
        cannot make the file shorter.
        """
        with self._arrived:
            paired = min(len(b) for b in self._buffers)
            # How far the microphone is allowed to get in front before what it
            # is waiting for is called silence. Some lead is only the two
            # threads taking their turns, and pairing that with silence would
            # throw away speaker frames that were about to arrive. Past the
            # allowance nothing is coming, and the recording goes on without
            # it rather than stopping to wait.
            lead = len(self._buffers[0]) - paired
            allowed = MAX_DRIFT_FRAMES * SAMPLE_WIDTH
            width = paired + max(0, lead - allowed)
            if width:
                mine = bytes(self._buffers[0][:width])
                theirs = bytes(self._buffers[1][:width])
                del self._buffers[0][:width]
                del self._buffers[1][:len(theirs)]
                theirs += b"\0" * (width - len(theirs))
                self._out += _interleave(mine, theirs)
            self._trim_backlog()
            self._arrived.notify_all()

    def _trim_backlog(self):
        """Bound what the speaker side is holding. Call with the lock.

        The two are clocked separately, so over an hour the speaker side ends
        up with frames the microphone will never have a partner for. Past the
        allowance that is drift rather than timing, and the oldest of it goes.
        """
        extra = len(self._buffers[1]) - MAX_DRIFT_FRAMES * SAMPLE_WIDTH
        if extra > 0:
            del self._buffers[1][:extra]

    def _read(self, count):
        """`count` bytes, or fewer once the capture is over."""
        while True:
            self._dispatch_status()
            with self._arrived:
                if len(self._out) >= count or self._done.is_set():
                    data = bytes(self._out[:count])
                    del self._out[:count]
                    break
                self._arrived.wait(timeout=0.1)
        self._dispatch_status()
        return data

    # --- the questions a process is asked ---------------------------------

    def poll(self):
        return self.returncode

    def terminate(self):
        self._stop.set()
        with self._arrived:
            self._arrived.notify_all()
        self._done.wait(timeout=2)
        if self.returncode is None:
            self.returncode = 0

    kill = terminate

    def wait(self, timeout=None):
        self._stop.set()
        deadline = time.monotonic() + (2 if timeout is None else timeout)
        self._done.wait(timeout=max(0, deadline - time.monotonic()))
        for thread in self._threads:
            thread.join(timeout=max(0, deadline - time.monotonic()))
        self.returncode = 0 if self.returncode is None else self.returncode
        return self.returncode


class _CaptureReader:
    """The stdout of the thing above, as much of one as the recorder reads."""

    def __init__(self, capture):
        self._capture = capture

    def read(self, count):
        return self._capture._read(count)


def _soundcard():
    """The library that reaches WASAPI, or None when it is not installed.

    Imported where it is used rather than at the top: it is the one thing
    Dikte needs beyond PyQt6, it is only needed for a meeting, and dictation
    on a machine without it should start rather than fail to.
    """
    try:
        import soundcard
    except (ImportError, OSError):
        return None
    return soundcard


def _wasapi_name(target):
    """A microphone the settings window stored, as WASAPI knows it.

    Those boxes are filled from list_sources, which names a device the way
    the recorder that captures dictation does: OpenAL puts "OpenAL Soft on"
    in front of it, and DirectShow uses a moniker that is not a name at all.
    soundcard has heard of neither and says so, so a choice made there ended
    a meeting rather than starting one.

    What the two lists share is the label, which is the name Windows gives
    the device and the one soundcard matches on. A target that is not in the
    list is handed over untouched: the speaker box is already filled from
    soundcard itself, and what it holds needs no translating.
    """
    for value, label in list_sources():
        if value == target:
            return label or target
    return target


def _numpy():
    """The library the WASAPI blocks are converted with, or None.

    Asked for here rather than where it is used, for the same reason as
    soundcard and one more: what uses it runs on a thread that ends quietly
    when a device goes away, and an ImportError arriving there looked exactly
    like that. The meeting came back empty and said nothing.
    """
    try:
        import numpy
    except (ImportError, OSError):
        return None
    return numpy


def _meeting_libraries():
    """soundcard and numpy, or an OSError naming the one that is missing.

    Asked for here rather than at the top of the file for the reasons their
    own functions give: only a meeting needs them, and a dictation on a
    machine without them should start rather than fail to.
    """
    card = _soundcard()
    if card is None:
        raise OSError(t("Recording a meeting needs the soundcard library. "
                        "Install it with: pip install soundcard"))
    if _numpy() is None:
        raise OSError(t("Recording a meeting needs the numpy library. "
                        "Install it with: pip install numpy"))
    return card


def prewarm_meeting():
    """Pay the lazy Windows audio imports before a meeting button needs them."""
    if sys.platform != "win32":
        return
    try:
        _meeting_libraries()
    except OSError:
        # The real start owns the user-facing error. Prewarming is only latency.
        pass


def _open_capture_windows(mic_target, system_target):
    """The two streams a meeting is recorded from, wrapped as one process."""
    card = _meeting_libraries()

    def identity(device):
        device_id = getattr(device, "id", None)
        return device_id if isinstance(device_id, str) and device_id else device.name

    def unplugged(lookup, listing):
        """lookup(), or the words for it when the machine lists no device at all.

        With nothing of the kind left, soundcard's default lookup raises a bare
        COM code ('Error 0x80070490'), not the IndexError a lookup by id does.
        """
        try:
            return lookup()
        except Exception as exc:  # noqa: BLE001 - the library raises its own
            try:
                none_listed = not listing()
            except Exception:     # noqa: BLE001
                none_listed = False
            if none_listed:
                raise OSError(t("the device is no longer connected")) from exc
            raise

    def default_microphone():
        return unplugged(card.default_microphone, card.all_microphones)

    def default_output(start=False):
        speaker = (card.default_speaker() if start else
                   unplugged(card.default_speaker, card.all_speakers))
        if speaker is None:
            raise OSError(t("Could not work out which speaker output to record. "
                            "Pick one in Settings → Meeting."))
        return identity(speaker)

    try:
        loopback = card.get_microphone(system_target or default_output(start=True),
                                      include_loopback=True)
        microphone = (card.get_microphone(_wasapi_name(mic_target))
                      if mic_target else card.default_microphone())
        mic_id, system_id = identity(microphone), identity(loopback)
    except Exception as exc:      # noqa: BLE001 - the library raises its own
        raise OSError(str(exc)) from exc

    def preferred(chosen, default):
        """The device that was chosen while it is there, Windows' default while not."""
        try:
            return chosen()
        except Exception:         # noqa: BLE001 - the library raises its own
            return default()

    def listed(device_id, devices):
        """Whether the machine lists the device. Ids only: a lookup by id reads
        the name of every endpoint, and this runs every second."""
        return any(getattr(device, "id", None) == device_id for device in devices())

    def microphone_now():
        return preferred(lambda: card.get_microphone(mic_id), default_microphone)

    def system_now():
        return preferred(
            lambda: card.get_microphone(system_id, include_loopback=True),
            lambda: card.get_microphone(default_output(), include_loopback=True))

    def microphone_check():
        if listed(mic_id, card.all_microphones):
            return mic_id
        return identity(default_microphone())

    def system_check():
        if listed(system_id, lambda: card.all_microphones(include_loopback=True)):
            return system_id
        return default_output()

    def open_microphone():
        device = microphone_now() if mic_target else default_microphone()
        return device.recorder(samplerate=RATE, channels=1,
                               blocksize=CHUNK_FRAMES), identity(device)

    def open_system():
        device = (system_now() if system_target else
                  card.get_microphone(default_output(), include_loopback=True))
        return device.recorder(samplerate=RATE, channels=1,
                               blocksize=CHUNK_FRAMES), identity(device)

    # Once the recording runs, a chosen device is a preference, not a
    # requirement: the channel reopens on the default when the chosen one
    # goes, and back on it when it returns, as it does for a default that
    # changes. At the start it is a requirement: a missing one is reported,
    # not guessed at (the lookups above).
    return _LoopbackCapture(
        None, None, factories=(open_microphone, open_system),
        chosen=(bool(mic_target), bool(system_target)),
        device_checks=((microphone_check) if mic_target
                       else (lambda: identity(default_microphone())),
                       system_check if system_target else default_output))


def _to_s16(block):
    """A float32 frames-by-one array from WASAPI, as little-endian s16 bytes."""
    numpy = _numpy()
    flat = numpy.asarray(block).reshape(-1)
    clipped = numpy.clip(flat, -1.0, 1.0)
    return (clipped * 32767.0).astype("<i2").tobytes()


def _interleave(mine, theirs):
    """Two mono s16 runs of the same length into one stereo one."""
    out = bytearray(len(mine) * 2)
    out[0::4] = mine[0::2]
    out[1::4] = mine[1::2]
    out[2::4] = theirs[0::2]
    out[3::4] = theirs[1::2]
    return bytes(out)


# Where a microphone stops being quiet and starts being missing. Drawn from
# the recording that wanted this check: healthy speech peaks at -3..-12 dBFS
# and its RMS sits well clear of -40, while the channel the operating system
# had muted showed transients near -11 but an RMS of -55, the samples between
# them being digital zeros. Over the better part of a second, an RMS below
# -50 dBFS is zeros with the odd click in them, not a person staying quiet -
# a whisper is louder than that - and an hour of it cannot be written up.
DEAD_RMS_DBFS = -50.0

# The other half of the same check, because an RMS is an average: one
# full-scale click in a grab of zeros carries enough energy for -41 dBFS of
# it, over the bar above, while the channel that carried it was mostly
# exact zeros with nothing but those clicks in between. A voice - any
# voice, a whisper included - has thousands of samples in a row above a
# quiet level, so the probe also asks what share of the grab that is. The
# level is 16 counts (about -66 dBFS): above the one- and two-count dither
# a muted device still hands over, far below any speech. The share is 2%:
# the clicks in the channel that wanted this were a fraction of a percent
# of it, and speech that is half pauses still had half the grab above the
# level.
PROBE_LIVE_SAMPLE = 16
PROBE_MIN_LIVE_FRACTION = 0.02

# How long past the asked-for seconds a probe keeps waiting for samples
# before giving up, so that a device slow to hand anything over cannot hold
# a meeting start hostage.
PROBE_SLACK = 0.5

MicProbe = collections.namedtuple("MicProbe", "peak_dbfs rms_dbfs ok")


def mic_probe(target="", seconds=0.8):
    """A short grab of the meeting microphone, read and then thrown away.

    A meeting that records into a microphone the operating system has muted
    finds that out with its minutes, an hour later; this is the fraction of
    a second that says so beforehand. The microphone is opened the way the
    meeting itself opens it, read for `seconds`, and closed again, with
    nothing reaching a file. What cannot be measured raises the OSError a
    failed meeting start would, and the caller treats that as no answer
    rather than as a dead microphone.
    """
    grab = _probe_windows if sys.platform == "win32" else _probe_linux
    return _probe_stats(grab(target, seconds))


def _dbfs(level):
    """A 0..1 level as dBFS, with the floor a digital zero reads as."""
    return 20.0 * math.log10(level) if level > 0 else -100.0


def _probe_stats(pcm):
    """(peak, rms, alive?) in dBFS from a run of s16 samples."""
    peak, rms = chunk_levels(pcm)
    rms_dbfs = _dbfs(rms)
    ok = (rms_dbfs >= DEAD_RMS_DBFS
          and _live_share(pcm) >= PROBE_MIN_LIVE_FRACTION)
    return MicProbe(_dbfs(peak), rms_dbfs, ok)


def _live_share(pcm):
    """The share of samples above the quiet level a voice cannot stay under."""
    samples = array.array("h")
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return 0.0
    samples.frombytes(pcm[:usable])
    above = sum(1 for s in samples if abs(s) >= PROBE_LIVE_SAMPLE)
    return above / len(samples)


def _probe_grab(record, seconds):
    """s16 bytes from a recorder's record() until `seconds` is had.

    The deadline rather than the count is the promise: a probe runs on the
    way to starting a meeting, and a device slow to hand anything over
    cannot be allowed to hold that start up for longer than the slack.
    """
    wanted = int(seconds * RATE) * SAMPLE_WIDTH
    out = bytearray()
    deadline = time.monotonic() + seconds + PROBE_SLACK
    while len(out) < wanted and time.monotonic() < deadline:
        block = record(numframes=None)
        if len(block):
            out += _to_s16(block)
        else:
            # Nothing to be had; the same short sleep the meeting's drain
            # takes, to keep the wait off the core it would spin on.
            time.sleep(0.005)
    return bytes(out)


def _probe_windows(target, seconds):
    """The meeting microphone through WASAPI, read the way a meeting reads
    it, so that whatever the probe hears is what the hour would have."""
    card = _meeting_libraries()
    try:
        microphone = (card.get_microphone(_wasapi_name(target))
                      if target else card.default_microphone())
        # Opened and closed within one `with`, so the device is free again
        # before the meeting opens it for the real hour.
        with microphone.recorder(samplerate=RATE, channels=1,
                                 blocksize=CHUNK_FRAMES) as stream:
            pcm = _probe_grab(stream.record, seconds)
    except OSError:
        raise
    except Exception as exc:      # noqa: BLE001 - the library raises its own
        raise OSError(str(exc)) from exc
    if not pcm:
        # No samples is no verdict: a probe that could not listen says
        # nothing about whether the meeting can.
        raise OSError("the microphone handed over no samples to measure")
    return pcm


def _probe_linux(target, seconds):
    """The meeting microphone through the pulse input a meeting records
    with, capped at `seconds` of output so the probe ends itself."""
    if not shutil.which("ffmpeg"):
        raise OSError(t("ffmpeg not found. Install it to record a meeting."))
    cmd = [
        "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
        "-f", "pulse", "-thread_queue_size", "4096",
        "-i", target or "default",
        "-t", str(seconds),
        "-f", "s16le", "-ar", str(RATE), "-ac", str(CHANNELS), "-",
    ]
    try:
        done = subprocess.run(
            cmd, capture_output=True, timeout=seconds + PROBE_SLACK,
            creationflags=spawn.NO_WINDOW)
    except (subprocess.SubprocessError, OSError) as exc:
        raise OSError(str(exc)) from exc
    if not done.stdout:
        # ffmpeg says why it captured nothing, and the last line is the
        # reason, the way the meeting's own failures are reported.
        lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise OSError(lines[-1] if lines else f"ffmpeg → {done.returncode}")
    return done.stdout


class MeetingRecorder(QObject):
    """Microphone and speaker output into one stereo file: left is you, right is
    everyone else.

    Who said what then needs no guessing at all, because the two voices never
    shared a channel to begin with. The recording is written to disk as it
    arrives rather than held in memory, so length is not a problem and a crash
    costs the tail of the meeting instead of all of it.
    """

    levels = pyqtSignal(float, float)      # mine, theirs
    stopped = pyqtSignal(str, float)       # wav path, duration (s)
    died = pyqtSignal()                    # ffmpeg quit on its own
    warned = pyqtSignal(str)               # recording continues; check the mic
    failed = pyqtSignal(str)
    settled = pyqtSignal(str)              # the reserved final path may be released
    capture_status = pyqtSignal(str, str)  # recovering, recording, or failed

    def __init__(self, parent=None):
        super().__init__(parent)
        self._proc = None
        self._thread = None
        self._wav = None
        self._log = None
        self._path = ""
        self._tmp = ""
        self._frames = 0
        self._mic_zero_frames = 0
        self._mic_window = collections.deque()
        self._mic_window_frames = 0
        self._mic_warning_sent = False
        self._mic_muted = False
        self._cancelled = False
        self._stopping = False
        self._lock = threading.Lock()
        self._finisher = None
        self._landed = None
        self.capture_issues = []
        self.failure_reason = ""

    @property
    def active(self):
        return ((self._thread is not None and self._thread.is_alive())
                or (self._finisher is not None and self._finisher.is_alive()))

    def start(self, path, mic_target="", system_target="", max_seconds=14400):
        if self._proc is not None or self.active:
            return False
        self.capture_issues = []
        self.failure_reason = ""
        # Said here rather than left to the missing device below, which reads
        # as a setting somebody forgot to fill in. There is no device to pick:
        # what a meeting needs is the sound going to the speakers, and nothing
        # on this platform hands that to a recorder without a driver being
        # installed for it. Dictation does not go through here.
        if sys.platform != "win32":
            if not shutil.which("ffmpeg"):
                self.failed.emit(t("ffmpeg not found. Install it to record a meeting."))
                return False
            if not system_target:
                system_target = default_monitor()
            if not system_target:
                self.failed.emit(t("Could not work out which speaker output to "
                                   "record. Pick one in Settings → Meeting."))
                return False

        merge = (
            "[0:a]aresample={rate}:async=1,aformat=sample_fmts=s16:channel_layouts=mono[m];"
            "[1:a]aresample={rate}:async=1,aformat=sample_fmts=s16:channel_layouts=mono[s];"
            "[m][s]amerge=inputs=2[out]"
        ).format(rate=RATE)
        cmd = [
            "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
            "-f", "pulse", "-thread_queue_size", "4096", "-i", mic_target or "default",
            "-f", "pulse", "-thread_queue_size", "4096", "-i", system_target,
            "-filter_complex", merge, "-map", "[out]",
            "-f", "s16le", "-ar", str(RATE), "-",
        ]

        try:
            cfg.make_private_dir(os.path.dirname(path))
            # Written under a temporary name and moved onto the real one only
            # once it has been closed: the length in a WAV header is final
            # when close() writes it, so a crash used to leave behind a file
            # that claimed one it never had.
            self._tmp = path + ".tmp"
            self._wav = wave.open(self._tmp, "wb")
            # The whole meeting is about to be in this file, so it is kept to
            # the account like everything else in the data directory -
            # restricted while the only thing in it is still a header, which
            # on Windows costs one icacls per meeting rather than per file.
            cfg.restrict_to_owner(self._tmp)
            self._wav.setnchannels(2)
            self._wav.setsampwidth(SAMPLE_WIDTH)
            self._wav.setframerate(RATE)
            # ffmpeg keeps talking to stderr for as long as it runs; a pipe
            # nobody drains would eventually block it, so it writes to a file.
            self._log = tempfile.TemporaryFile()
            # Two WASAPI streams wearing the shape of the one process, so that
            # everything below this line is the same on both platforms.
            self._proc = (
                _open_capture_windows(mic_target, system_target)
                if sys.platform == "win32" else
                subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                 stderr=self._log, bufsize=0,
                                 creationflags=spawn.NO_WINDOW))
        except (OSError, wave.Error) as exc:
            self._close_file()
            self._drop_log()
            try:
                os.unlink(self._tmp)   # an empty header nobody will ever read
            except OSError:
                pass
            self.failed.emit(t("Could not start recording: {error}", error=exc))
            return False

        self._path = path
        self._frames = 0
        self._mic_zero_frames = 0
        self._mic_window.clear()
        self._mic_window_frames = 0
        self._mic_warning_sent = False
        self._mic_muted = False
        self._cancelled = False
        self._stopping = False
        self._landed = None
        self._max_frames = int(max_seconds * RATE)
        if isinstance(self._proc, _LoopbackCapture):
            self._proc.status_callback = self._capture_status
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()
        return True

    def set_mic_muted(self, muted):
        """Teams keeps the microphone open when somebody mutes, so the left
        channel is written as silence here for as long as they are."""
        with self._lock:
            self._mic_muted = bool(muted)

    def _capture_status(self, state, message):
        if self._stopping or self._cancelled:
            return
        self._remember_capture()
        if state == "failed":
            self.failure_reason = message
        self.capture_status.emit(state, message)

    def _remember_capture(self):
        proc = self._proc
        if isinstance(proc, _LoopbackCapture):
            self.capture_issues = proc.capture_issues
            if proc.error:
                self.failure_reason = proc.error

    def _pump(self):
        stdout = self._proc.stdout
        block = CHUNK_FRAMES * SAMPLE_WIDTH * 2
        try:
            while True:
                chunk = stdout.read(block)
                if not chunk:
                    break
                with self._lock:
                    muted = self._mic_muted
                if muted:
                    chunk = _silence_left(chunk)
                mine, theirs = stereo_levels(chunk)
                mic_zero_frames = _left_zero_samples(chunk)
                with self._lock:
                    if self._wav is None:
                        break
                    self._wav.writeframes(chunk)
                    frames = len(chunk) // (SAMPLE_WIDTH * 2)
                    self._frames += frames
                    # A muted block says nothing about the microphone, so the
                    # quiet-microphone window does not see it.
                    if not muted:
                        self._mic_window.append((frames, mic_zero_frames))
                        self._mic_window_frames += frames
                        self._mic_zero_frames += mic_zero_frames
                    window = RATE * QUIET_MIC_SECONDS
                    while (self._mic_window
                           and self._mic_window_frames - self._mic_window[0][0] >= window):
                        old_frames, old_zeroes = self._mic_window.popleft()
                        self._mic_window_frames -= old_frames
                        self._mic_zero_frames -= old_zeroes
                    too_long = self._frames >= self._max_frames
                    zero_share = self._mic_zero_frames / max(1, self._mic_window_frames)
                    if (self._mic_window_frames >= window and zero_share < 0.1):
                        self._mic_warning_sent = False
                    warn = (not self._mic_warning_sent
                            and self._mic_window_frames >= window
                            and zero_share > QUIET_MIC_SHARE)
                    if warn:
                        self._mic_warning_sent = True
                self.levels.emit(mine, theirs)
                if warn:
                    self.warned.emit(t(
                        "The meeting microphone has delivered almost no signal "
                        "for {seconds} seconds. The meeting is still being "
                        "recorded, including the other side. Check mute and "
                        "Settings → Meeting.", seconds=QUIET_MIC_SECONDS))
                if too_long:
                    self._terminate()
                    break
        except (OSError, ValueError, wave.Error) as exc:
            self.failure_reason = str(exc) or type(exc).__name__
            print(f"Meeting capture failed: {self.failure_reason}", file=sys.stderr)
            if not self._stopping:
                self.capture_status.emit("failed", self.failure_reason)
        # Nobody asked it to end: the sound device went away, or ffmpeg fell
        # over. An hour into a meeting that has to be said out loud rather than
        # discovered afterwards.
        if not self._stopping:
            self._remember_capture()
            self.died.emit()

    def _terminate(self):
        self._stopping = True
        proc = self._proc
        if proc and proc.poll() is None:
            try:
                _interrupt(proc)
                proc.wait(timeout=2)
            except (subprocess.TimeoutExpired, OSError):
                # A kill alone ends the recorder but leaves it unreaped - a
                # zombie - until this process exits; a short wait collects it.
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except (subprocess.TimeoutExpired, OSError):
                    pass

    def _close_file(self):
        with self._lock:
            wav, self._wav = self._wav, None
        if wav is not None:
            try:
                wav.close()
            except (OSError, wave.Error):
                pass

    def _error_tail(self):
        if self.failure_reason:
            return self.failure_reason
        if self._log is None:
            return ""
        try:
            self._log.seek(0)
            text = self._log.read().decode("utf-8", "replace").strip()
        except OSError:
            return ""
        lines = [line for line in text.splitlines() if line.strip()]
        return lines[-1] if lines else ""

    def _finish_process(self):
        self._terminate()
        if self._thread:
            self._thread.join(timeout=3)
        self._thread = None
        self._remember_capture()
        code = self._proc.poll() if self._proc else 0
        self._proc = None
        self._close_file()
        return code

    def cancel(self):
        self._cancelled = True
        self._begin_finish()

    def stop(self):
        self._begin_finish()

    def _begin_finish(self):
        if not self._proc or (self._finisher is not None
                              and self._finisher.is_alive()):
            return
        # Only this assignment runs on the Qt thread. Process waits, pump
        # joins and WAV finalization happen off it.
        self._stopping = True
        self._finisher = threading.Thread(target=self._finish_and_notify,
                                          daemon=True)
        self._finisher.start()

    def _finish_and_notify(self):
        try:
            self._finish()
        finally:
            self.settled.emit(self._path)

    def wait_finished(self, timeout=8):
        """Bounded quit-time wait for the audio file to close and take its name."""
        finisher = self._finisher
        if finisher is not None:
            finisher.join(timeout=timeout)
        return finisher is None or not finisher.is_alive()

    def take_landed(self):
        landed, self._landed = self._landed, None
        return landed

    def _finish(self):
        # The count is read after the join: the pump thread is still appending
        # the last blocks up to the moment it ends.
        code = self._finish_process()
        frames = self._frames
        if self._cancelled:
            self._drop_log()
            try:
                os.unlink(self._tmp)
            except OSError:
                pass
            return

        # SIGINT is how the recording ends, and ffmpeg reports being interrupted
        # as a failure; only complain when nothing was captured either.
        if frames < MIN_FRAMES:
            tail = self._error_tail()
            self._drop_log()
            try:
                os.unlink(self._tmp)
            except OSError:
                pass
            self.failed.emit(
                t("Nothing was recorded: {error}", error=tail or f"ffmpeg → {code}")
                if tail or code else t("Recording too short, speak for at least 0.3 s")
            )
            return
        self._drop_log()
        # _finish_process above is what closed the file, which is what wrote
        # the true length into its header: only now is it a recording rather
        # than a claim about one, so only now does it take the real name.
        try:
            os.replace(self._tmp, self._path)
        except OSError as exc:
            # The whole meeting is in the temporary file and nothing else
            # holds a copy: said with its path, so the hour can be picked up
            # by hand, and said as a failure, so the application stops
            # waiting for a recording that is not coming.
            self.failed.emit(t("Could not keep the recording: {error}. "
                               "The audio is at {path}",
                               error=exc, path=self._tmp))
            return
        self._landed = (self._path, frames / RATE)
        self.stopped.emit(self._path, frames / RATE)

    def _drop_log(self):
        if self._log is not None:
            try:
                self._log.close()
            except OSError:
                pass
            self._log = None


def chunk_levels(chunk):
    """(peak, rms) in 0..1. Peak drives the waveform, RMS drives the silence check."""
    samples = array.array("h")
    usable = len(chunk) - (len(chunk) % 2)
    if usable <= 0:
        return 0.0, 0.0
    samples.frombytes(chunk[:usable])
    peak = max(abs(min(samples)), abs(max(samples))) / 32768.0
    rms = math.sqrt(sum(s * s for s in samples) / len(samples)) / 32768.0
    return min(1.0, peak), min(1.0, rms)


def stereo_levels(chunk):
    """(left peak, right peak) in 0..1 from interleaved stereo s16."""
    samples = array.array("h")
    usable = len(chunk) - (len(chunk) % 4)
    if usable <= 0:
        return 0.0, 0.0
    samples.frombytes(chunk[:usable])
    left, right = samples[0::2], samples[1::2]
    return _peak(left), _peak(right)


def _silence_left(chunk):
    """The same interleaved stereo s16 with the left samples zeroed."""
    samples = array.array("h")
    usable = len(chunk) - (len(chunk) % 4)
    if usable <= 0:
        return chunk
    samples.frombytes(chunk[:usable])
    samples[0::2] = array.array("h", bytes(usable // 2))
    return samples.tobytes() + chunk[usable:]


def _left_zero_samples(chunk):
    """Exact zero samples in the meeting microphone's left channel."""
    samples = array.array("h")
    usable = len(chunk) - (len(chunk) % 4)
    if usable <= 0:
        return 0
    samples.frombytes(chunk[:usable])
    return sum(sample == 0 for sample in samples[0::2])


def _peak(samples):
    if not samples:
        return 0.0
    return min(1.0, max(abs(min(samples)), abs(max(samples))) / 32768.0)


# ffmpeg takes about a second to answer, and a dictation that waits for it
# before recording starts is a dictation with its first word cut off. The
# settings window asks with refresh=True, which is where a headset plugged in
# since the application started gets noticed.
_dshow_sources = None
_openal_sources = None
_openal_present = None

# ffmpeg names a device, then names it again the way that cannot repeat.
_DSHOW_DEVICE = re.compile(r'"([^"]+)" \((audio|video)\)')
_DSHOW_ALTERNATIVE = re.compile(r'Alternative name "([^"]+)"')
# Every line ffmpeg prints carries a bracketed prefix; a device is one of the
# indented ones under the heading.
_LISTED = re.compile(r"^\[[^\]]*\]\s{2,}(\S.*?)\s*$")
OPENAL_PREFIX = "OpenAL Soft on "


def _ffmpeg_listing(*device):
    """What ffmpeg prints when asked what capture devices it can see.

    There is no command that lists them and succeeds: it prints the list while
    failing to open one that does not exist, so the list arrives on stderr and
    the exit code says the run went wrong. The names come out as UTF-8 whatever
    the machine's code page is, and decoding them with the code page instead
    hands the settings window mojibake.
    """
    if not shutil.which("ffmpeg"):
        return ""
    try:
        return subprocess.run(
            ["ffmpeg", "-hide_banner", "-list_devices", "true",
             *device, "-i", "dummy"],
            capture_output=True, timeout=20, creationflags=spawn.NO_WINDOW,
            encoding="utf-8", errors="replace",
        ).stderr
    except (subprocess.SubprocessError, OSError):
        return ""


def _has_openal(refresh=False):
    """Whether this ffmpeg was built with the OpenAL capture device."""
    global _openal_present
    if _openal_present is None or refresh:
        _openal_present = bool(_list_sources_openal(refresh=refresh))
    return _openal_present


def _list_sources_openal(refresh=False):
    """[(name, description)] for every OpenAL capture device.

    The name is what a recording is started against and carries the prefix
    every one of them shares; the label is what is worth showing without it.
    """
    global _openal_sources
    if _openal_sources is not None and not refresh:
        return _openal_sources
    found = []
    for line in _ffmpeg_listing("-f", "openal").splitlines():
        listed = _LISTED.match(line)
        if listed and not listed.group(1).endswith(":"):
            name = listed.group(1)
            found.append((name, name[len(OPENAL_PREFIX):]
                          if name.startswith(OPENAL_PREFIX) else name))
    _openal_sources = found
    return found


def _list_sources_dshow(refresh=False):
    """[(name, description)] for every DirectShow capture device that is audio.

    The friendly name is what the settings window shows, and the alternative
    name is what a recording is started against, because two identical headsets
    share the first and not the second.
    """
    global _dshow_sources
    if _dshow_sources is not None and not refresh:
        return _dshow_sources
    found, pending = [], None
    for line in _ffmpeg_listing("-f", "dshow").splitlines():
        device = _DSHOW_DEVICE.search(line)
        if device:
            pending = device.group(1) if device.group(2) == "audio" else None
            continue
        alternative = _DSHOW_ALTERNATIVE.search(line)
        if alternative and pending is not None:
            found.append((alternative.group(1), pending))
            pending = None
    _dshow_sources = found
    return found


def _list_sources_windows(refresh=False):
    """The microphones, through whichever capture device is being recorded
    with, so that a name picked here is a name that can be opened there."""
    return (_list_sources_openal(refresh) if _has_openal(refresh)
            else _list_sources_dshow(refresh))


def _sources():
    if not shutil.which("pactl"):
        return []
    try:
        out = subprocess.run(
            ["pactl", "-f", "json", "list", "sources"],
            capture_output=True, text=True, timeout=5, check=True,
            creationflags=spawn.NO_WINDOW,
        ).stdout
        return json.loads(out)
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError):
        return []


def _list_sources_linux():
    return [
        (src.get("name", ""), src.get("description") or src.get("name", ""))
        for src in _sources()
        if not src.get("name", "").endswith(".monitor")
    ]


def list_sources():
    """[(name, description)] for every real input source."""
    return (_list_sources_windows() if sys.platform == "win32"
            else _list_sources_linux())


def list_monitors():
    """[(name, description)] for the monitor of every output.

    Recording a monitor is recording whatever is being played, which in a
    meeting is the other participants and nothing of your own microphone.

    On Windows every output is one. WASAPI hands over what is being played to
    a device without any driver being installed for it, and the loopback of a
    speaker is that. ffmpeg has no input here that carries it, which is a fact
    about ffmpeg rather than about the platform.
    """
    if sys.platform == "win32":
        card = _soundcard()
        if card is None:
            return []
        try:
            return [(speaker.name, speaker.name) for speaker in card.all_speakers()]
        except Exception:      # noqa: BLE001 - the library raises its own
            return []
    return [
        (src.get("name", ""), src.get("description") or src.get("name", ""))
        for src in _sources()
        if src.get("name", "").endswith(".monitor")
    ]


def default_monitor():
    """The monitor of the output sound is currently going to, or ''."""
    if sys.platform == "win32":
        card = _soundcard()
        if card is None:
            return ""
        try:
            return card.default_speaker().name
        except Exception:      # noqa: BLE001 - the library raises its own
            return ""
    if not shutil.which("pactl"):
        return ""
    try:
        sink = subprocess.run(
            ["pactl", "get-default-sink"],
            capture_output=True, text=True, timeout=5, check=True,
            creationflags=spawn.NO_WINDOW,
        ).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return ""
    if not sink:
        return ""
    monitor = f"{sink}.monitor"
    names = {name for name, _ in list_monitors()}
    return monitor if not names or monitor in names else ""
