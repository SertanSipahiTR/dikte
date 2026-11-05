"""The dictation chain: transcribe → clean up → clipboard → paste.

The same chain also carries the other thing a dictation can be. Asked to, it
hands the transcript to Claude Code instead of pasting it, and pastes back
whatever came of it: an answer to a question, or a sentence saying what was
done.
"""

import collections
import contextlib
import copy
import os
import pathlib
import shutil
import sys
import threading
import time
import traceback

from PyQt6.QtCore import QObject, pyqtSignal

import api
import assistant
import audio
import cleanup
import config as cfg
import i18n
import paste
import selection
import stream
import vad
from i18n import t

CHUNK_SECONDS = audio.CHUNK_FRAMES / audio.RATE
RETRY_WAITS = (10, 30, 60, 120)


def _recording_key(path):
    return os.path.normcase(os.path.realpath(path))


def is_kept_recording(path):
    """Only an existing WAV directly inside our recordings may be retried.

    History is editable data: a forged path must not upload or delete another
    file. Resolving both paths also refuses links escaping the directory.
    """
    if not isinstance(path, (str, os.PathLike)) or not str(path).lower().endswith(".wav"):
        return False
    try:
        real = _recording_key(path)
        return (os.path.dirname(real) == _recording_key(cfg.RECORDINGS_DIR)
                and os.path.isfile(real))
    except (OSError, ValueError, TypeError):
        return False

# A dictation and a command to the agent run side by side and can finish at the
# same moment. Pasting is not one step but three that must not interleave: read
# what is on the clipboard, put ours there, press the key. Two runs doing that
# at once would paste one answer and restore the other's clipboard over it.
# The selection assistant reads and puts back through the same lock.
_paste_lock = paste.effects_lock

# Claims the name of a kept recording, shared by both pipelines: the
# dictation's and the agent's can each keep one in the same second, and the
# claim - exclusive creation of the name - is what keeps the two apart.
_keep_lock = threading.Lock()


# Names claimed but not yet filled. A claim stands from before its file
# exists until its recording has been moved into it, so that a sweep can
# tell a leftover apart from a keeper still at work.
_active_claims = set()

# All keepers in this process share one OS lock while any of them has a live
# placeholder. A second process cannot sweep it as a crashed claim and reuse
# its name before the move finishes. Local keepers still move concurrently.
_claim_users = 0
_claim_file = None


def _lock_claims_file():
    lock = open(cfg.RECORDINGS_DIR.parent / ".dikte-keep.lock", "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            lock.seek(0, os.SEEK_END)
            if lock.tell() == 0:
                lock.write(b"\0")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
    except BaseException:
        lock.close()
        raise
    return lock


def _unlock_claims_file(lock):
    try:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    except OSError as exc:
        # Closing also releases an OS lock. A failed explicit unlock must not
        # turn a recording already moved safely into an unreported failure.
        print(f"dikte: could not release kept-recording lock: {exc}",
              file=sys.stderr)
    finally:
        try:
            lock.close()
        except OSError as exc:
            print(f"dikte: could not close kept-recording lock: {exc}",
                  file=sys.stderr)


@contextlib.contextmanager
def _claim_session():
    global _claim_users, _claim_file
    with _keep_lock:
        if _claim_users == 0:
            _claim_file = _lock_claims_file()
        _claim_users += 1
    try:
        yield
    finally:
        with _keep_lock:
            _claim_users -= 1
            if _claim_users == 0:
                lock, _claim_file = _claim_file, None
                _unlock_claims_file(lock)

# What a recording that could not be moved anywhere is renamed under, so the
# startup sweep of the temp directory - which takes dikte-* by age - can tell
# the only copy of what was said from the leftover of a crash. See
# paths.sweep_temp, which lets this name stand however old it is.
KEPT_PREFIX = "dikte-kept-"


def _protect_last_copy(wav_path):
    """Rename a recording left in the temp directory because nowhere better
    would take it, under the name the sweep never touches. Its new path, or
    the one it came with when even this much failed."""
    path = pathlib.Path(wav_path)
    name = path.name
    if name.startswith("dikte-"):
        name = name[len("dikte-"):]
    kept = path.with_name(KEPT_PREFIX + name)
    try:
        os.replace(path, kept)
    except OSError:
        return str(path)
    return str(kept)


def _sweep_empty_claims():
    """Remove the empty claims of runs that never finished moving.

    Power lost between claiming a name and moving the recording into it
    leaves an empty file where the kept ones are. An empty WAV is never a
    recording - the header alone is more than nothing - and left standing
    it pushes every later kept recording one name further out. A claim
    still being filled is not a leftover. Callers hold the cross-process
    claim lock throughout the sweep and subsequent move, so no live keeper
    in another process can be mistaken for a crash.
    """
    try:
        for kept in cfg.RECORDINGS_DIR.glob("*.wav"):
            if kept in _active_claims:
                continue   # a keeper is filling it right now
            parts = kept.stem.split("-")
            if len(parts) not in (2, 3) or not all(part.isdigit() for part in parts) \
                    or len(parts[0]) != 8 or len(parts[1]) != 6:
                continue
            if kept.stat().st_size == 0:
                try:
                    kept.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def paste_key(profile, conf):
    """The key that pastes into the application a profile was chosen for: its
    own when it names one that presses something, the general one otherwise."""
    profile = profile if isinstance(profile, dict) else {}
    shortcut = str(profile.get("paste_shortcut") or "").strip()
    if shortcut and not paste.valid_shortcut(shortcut):
        # A key that would press nothing, or press Ctrl and call it a
        # paste: the general one, and a line about it.
        print(f"dikte: the profile's paste key {shortcut!r} presses "
              f"nothing; using the general one", file=sys.stderr)
        shortcut = ""
    return shortcut or conf["paste_shortcut"]


def figure_warning(moved):
    """What a dictation whose cleanup changed a figure says: the cleanup ran,
    and the text is the one heard, so this is no failed cleanup."""
    return t(FIGURE_WARNING, figures=" · ".join(moved[:3]))


FIGURE_WARNING = ("The cleanup changed a figure ({figures}), "
                  "so the text is kept as it was heard.")


def is_figure_warning(warning):
    """Whether `warning` is figure_warning()'s, in either language: the
    language can change between a run and the reading of its warning."""
    return any(warning.startswith(template.split("{figures}")[0])
               for template in (FIGURE_WARNING, i18n.TR[FIGURE_WARNING]))


class Pipeline(QObject):
    stage = pyqtSignal(str)          # human-readable progress line
    finished = pyqtSignal(str, str, str)  # raw transcript, final text, warning
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()
    # A history retry has no CLI waiter. Its terminal signals must never consume
    # the response belonging to an ordinary dictation queued beside it.
    retry_stage = pyqtSignal(str)
    retry_finished = pyqtSignal(str, str, str)
    retry_failed = pyqtSignal(str)
    retry_cancelled = pyqtSignal()
    # A question about the selected text: the instruction, EDIT or ANSWER,
    # the text to show, the selection it was about, and a warning. Shown in
    # a window of its own and never put on the clipboard, so it does not go
    # through `finished`, whose listener pastes.
    assisted = pyqtSignal(str, str, str, str, str)

    def __init__(self, conf, parent=None):
        super().__init__(parent)
        self.conf = conf
        self._thread = None
        # The running job's own flag - every job gets one as it is
        # delivered, so the cancel of one command cannot reach the next -
        # and the flag of the job delivered last, which is what a cancel is
        # for whether or not its turn has come.
        self._stop = threading.Event()
        self._latest_stop = self._stop
        # The recording being worked on, until its words are in the history.
        self._current = None
        # Recordings waiting their turn, and whether a thread is working them
        # off. The flag rather than the thread's own liveness, because a
        # thread stays alive for a moment after deciding it is done, and a
        # job arriving in that moment would be left in the queue with nobody
        # coming back.
        self._jobs = collections.deque()
        self._draining = False
        self._jobs_lock = threading.Lock()
        self._retrying = set()
        # Clipboard and keyboard effects are one small critical section. A
        # quit takes the same lock to close the gate, so restart cannot race a
        # late transcription and receive its copy or paste in the new focus.
        self._effects_lock = threading.Lock()
        self._quitting = threading.Event()

    @property
    def busy(self):
        return self._thread is not None and self._thread.is_alive()

    def run(self, wav_path, duration, rms_values=(), ask=False, paste=None,
            profile=None, text=None, retry=None, assist=None):
        """`paste` overrides the setting for this one run, which is what a
        dictation asked for from a terminal wants: the text comes back down the
        socket, and pasting it into whatever had focus is nobody's intention.

        A run started while one is going waits its turn rather than being
        dropped: the next dictation can be spoken while the last one is
        still being cleaned up, and each one is finished, pasted and
        reported in the order it was spoken.

        `retry` identifies a failed history row. Accepted retries return True,
        copy without pasting, and report through retry-only signals. An unsafe
        recording or a duplicate queued/running retry returns False.

        `assist` is the read of the selection a question about it carries
        (selection.Grab or NoGrab), with `ask`; a retry carries none.
        """
        if retry is not None:
            if not isinstance(retry, dict) or not retry.get("failed") \
                    or not is_kept_recording(wav_path) \
                    or not is_kept_recording(retry.get("audio")) \
                    or _recording_key(wav_path) != _recording_key(retry.get("audio", "")):
                return False
            wav_path = os.path.realpath(wav_path)
            retry = copy.deepcopy(retry)
            ask, paste, text, assist = False, False, None, None
        stop = threading.Event()
        # Capture settings before queuing: a later Settings edit must not
        # change the provider, prompt, or history metadata of this recording.
        conf = self.conf.snapshot()
        profile = copy.deepcopy(profile)
        with self._jobs_lock:
            if self._quitting.is_set():
                return False
            if retry is not None:
                key = _recording_key(wav_path)
                if key in self._retrying:
                    return False
                self._retrying.add(key)
            # The cancel flag and retry metadata belong to this queued job.
            # The read of the selection rides along as it is, not copied: it
            # is a thread that may still be finishing.
            self._jobs.append((wav_path, duration, list(rms_values), ask, paste,
                               profile, text, conf, assist if ask else None,
                               stop, retry))
            self._latest_stop = stop
            if self._draining:
                return True if retry is not None else None
            self._draining = True
        self._thread = threading.Thread(target=self._drain, daemon=True)
        self._thread.start()
        return True if retry is not None else None

    def _drain(self):
        while True:
            with self._jobs_lock:
                if not self._jobs:
                    self._draining = False
                    return
                *job, assist, self._stop, retry = self._jobs.popleft()
                self._current = job[0] if retry is None else None
            try:
                if retry is None and assist is not None:
                    self._work(*job, assist=assist)
                elif retry is None:
                    self._work(*job)
                else:
                    self._work(*job, retry=retry)
            except Exception as exc:    # noqa: BLE001 - one job's failure, not the queue's
                # The thread going down with a job left the queue marked busy,
                # and every run after it waited for good without a word. The
                # job is answered like any failed run - unanswered, it kept
                # the machine busy and handed the next run's text to its
                # waiter - and its recording kept, being the only copy.
                traceback.print_exc()
                message = t("Unexpected error: {error}", error=exc)
                try:
                    message = self._failure(message, job[0], False, job[1],
                                            job[3], job[-1], retry)
                except Exception:    # noqa: BLE001
                    traceback.print_exc()
                (self.failed if retry is None else self.retry_failed).emit(message)
            finally:
                self._current = None
                if retry is not None:
                    with self._jobs_lock:
                        self._retrying.discard(_recording_key(job[0]))

    def cancel(self):
        """Give up on a job already under way.

        The assistant call and the waits between transcription attempts honour
        this. An in-flight transcription still finishes its current request.

        The job under way and the one delivered last, which are one and the
        same unless the last was delivered while the one before it was
        still finishing: the command a user sees working is the one called
        off.
        """
        with self._jobs_lock:
            self._stop.set()
            self._latest_stop.set()

    def unfinished(self):
        """The recordings this pipeline holds and will not finish now that
        the application is going: the one being worked on, until its words
        reached the history, and every one waiting its turn - taken out of
        the queue, so none of them is started after it has been kept."""
        # Close this while holding the same gate the effects use. If an effect
        # already owns it, that effect finishes before shutdown continues; if
        # shutdown wins, every later result sees the flag and stops at history.
        with self._effects_lock:
            self._quitting.set()
        with self._jobs_lock:
            # A command already inside the assistant can honour this while the
            # application is on its way out. Set both because the latest job
            # may still be waiting behind the current one.
            self._stop.set()
            self._latest_stop.set()
            waiting = [job[0] for job in self._jobs if job[-1] is None]
            for job in self._jobs:
                if job[-1] is not None:
                    self._retrying.discard(_recording_key(job[0]))
            self._jobs.clear()
            current = self._current
        # A run that failed has already kept its recording among the kept
        # ones: its path is not there to be kept, or named, again.
        return [path for path in ([current] if current else []) + waiting
                if os.path.exists(path)]

    def _work(self, wav_path, duration, rms_values, ask, paste_override=None,
              profile=None, text=None, conf=None, retry=None, assist=None):
        """`text` is a transcript that arrived while the words were spoken,
        which skips the transcription; empty or None, the recording is
        transcribed here as usual."""
        conf = conf if conf is not None else self.conf
        stage = (self.stage if retry is None else self.retry_stage).emit
        failed = (self.failed if retry is None else self.retry_failed).emit
        finished = (self.finished if retry is None else self.retry_finished).emit
        cancelled = (self.cancelled if retry is None else self.retry_cancelled).emit
        if retry is not None:
            if not is_kept_recording(wav_path):
                failed(t("The recording is no longer there: {path}", path=wav_path))
                return
            ask, paste_override, text, assist = False, False, None, None
        if not ask:
            assist = None
        # The application's own choices, where its profile makes any: the
        # language it is spoken in, rules of its own after the general ones,
        # and the key that pastes there. An empty field is the general setting.
        profile = profile if isinstance(profile, dict) else {}
        language = (str(profile.get("language") or "").strip().lower()
                    or conf["language"])
        rules = str(profile.get("rules") or "").strip()
        paste_shortcut = paste_key(profile, conf)
        live = (text or "").strip()
        started = time.monotonic()
        raw = ""
        # Whether the text reached the history. Until it has, the recording
        # is the only copy of what was said, and a failure keeps it.
        recorded = False

        # Room tone only: don't spend an API call, and don't invite a
        # hallucinated sentence back. Not over a transcript that arrived
        # while the words were spoken: the socket heard words, and the
        # level meter's opinion of the room is the weaker evidence.
        if conf["skip_silent"] and not live and retry is None:
            stats = vad.analyse(rms_values, CHUNK_SECONDS, conf["speech_margin_db"])
            if vad.is_silent(stats, conf["silence_db"], conf["speech_margin_db"],
                             conf["min_voiced_seconds"]):
                self._discard(wav_path, conf)
                failed(
                    t("No speech detected ({level} dB)", level=round(stats["speech_db"]))
                )
                return

        try:
            if self._stop.is_set():
                # Called off while it waited its turn: nothing of it - the
                # transcription, the command - goes anywhere.
                if ask or retry is not None:
                    raise assistant.Cancelled()
                raise api.ApiError(t("Stopped."))
            if live:
                # Heard over ElevenLabs' socket, which counts what it carried.
                raw, model = live, stream.MODEL
            else:
                transcribing = t("Transcribing…")
                stage(transcribing)
                target = conf.transcribe_target()
                try:
                    raw = self._transcribe(
                        lambda: api.transcribe(target, wav_path, language=language,
                                               prompt=conf["transcribe_prompt"]),
                        transcribing, stage,
                    )
                except api.EmptyTranscript:
                    cfg.add_usage(target.provider, duration)   # answered, and billed
                    raise
                model = target.model
                cfg.add_usage(target.provider, duration)

            if not ask and self._stop.is_set():
                if retry is not None:
                    raise assistant.Cancelled()
                raise api.ApiError(t("Stopped."))

            if conf["filter_hallucinations"] and vad.looks_like_hallucination(raw, duration):
                if retry is not None:
                    failed(self._failure(
                        t("Discarded a stock phrase: “{text}”", text=raw[:60]),
                        wav_path, False, duration, ask, conf, retry))
                    return
                self._discard(wav_path, conf)
                failed(t("Discarded a stock phrase: “{text}”", text=raw[:60]))
                return

            text = raw
            warning = ""
            # The words for the marks are swapped for the marks themselves
            # here, on this machine, before anybody else reads the
            # transcript: no call, no bill, and the cleanup model never sees
            # "nokta" as a word worth keeping. A command to the agent is
            # left out of it - that is spoken to a model, which reads
            # through "comma" without help.
            if not ask and conf["spoken_punctuation"]:
                text = cleanup.spoken_punctuation(
                    text, conf["spoken_punctuation_extra"],
                    language=language)
            # Claude reads through “eee” and “hani” without help, so a dictation
            # on its way there is normally sent as it was heard, one API call and
            # a second or two lighter.
            if (conf["assistant_cleanup"] if ask else conf["cleanup_enabled"]):
                stage(t("Cleaning up…"))
                instruction = conf.cleanup_prompt()
                if rules:
                    instruction += "\n\n" + rules
                try:
                    text, moved = cleanup.checked(text, conf, instruction,
                                                  heard=raw)
                    if moved:
                        warning = figure_warning(moved)
                        print(f"dikte: the cleanup changed {len(moved)} "
                              "figure(s); kept the transcript", file=sys.stderr)
                except api.ApiError as exc:
                    # Keep the transcript - the local pass has already been
                    # applied to it - but never let the failure pass unseen:
                    # a rejected key would otherwise look like working
                    # dictation.
                    warning = str(exc)
                    print(f"dikte: cleanup failed: {exc}", file=sys.stderr)

            question = ""
            kind = selected = ""
            if ask:
                question = text
                stage(t("Asking {name}…", name=i18n.name(
                    assistant.display_name(conf), "dative")))
                if assist is None:
                    text, denied = assistant.ask(
                        question, conf,
                        on_stage=stage,
                        should_stop=self._stop.is_set,
                        spoken=True,
                    )
                else:
                    # The selection is fenced by the prompt itself, and the
                    # instruction after it is what says what to do, so the
                    # whole is not fenced again as speech. No tools when
                    # anything was selected, and no conversation either way.
                    selected = assist.result().text
                    reply, denied = assistant.ask(
                        selection.build_prompt(
                            question, selected,
                            tools=assistant.provider(conf) != "openrouter"),
                        conf,
                        on_stage=stage,
                        should_stop=self._stop.is_set,
                        spoken=False,
                        keep_session=False,
                        tool_free=bool(selected),
                        system=selection.SYSTEM_PROMPT if selected else None,
                    )
                    kind, text = selection.parse_reply(reply, selected)
                warning = "\n".join(x for x in (warning, denied) if x)

            if not ask and self._stop.is_set():
                if retry is not None:
                    raise assistant.Cancelled()
                raise api.ApiError(t("Stopped."))

            wants_paste = (conf["assistant_paste"] if ask else conf["auto_paste"])
            if paste_override is not None:
                wants_paste = paste_override

            # Into the history before the clipboard is touched: a clipboard
            # that would not take the text, or a paste key that could not go
            # in, used to lose it - not on the clipboard, not in the history,
            # and the audio thrown away underneath. The History tab can copy
            # it from here.
            record = {
                "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                "duration": round(duration, 1),
                "elapsed": round(time.monotonic() - started, 1),
                "model": model,
                # Which setting decides depends on which of the two ran: a
                # command for the agent is cleaned up on its own switch, so
                # reading the dictation one here named a model that never ran
                # and left blank one that did.
                "cleanup_model": cleanup.model(conf) if conf[
                    "assistant_cleanup" if ask else "cleanup_enabled"] else "",
                "cleanup_error": warning,
                "mode": "ask" if ask else "",
                "question": question,
                "assistant_model": conf["assistant_model"] if ask else "",
                "raw": raw,
                "text": text,
            }
            if assist is not None:
                # The instruction and what came of it, like any command; the
                # selection itself stays where it was, in its document.
                record["assist"] = True
            if retry is not None:
                record["ts"] = retry.get("ts") or record["ts"]
            if retry is None:
                cfg.append_history(record)
                recorded = True
            else:
                # A row deleted during the request stays deleted. The result
                # still reaches the clipboard and retry_finished below.
                recorded = cfg.replace_history(retry, record) is not None
            # The words are in the history: the recording is no longer the
            # only copy of them, and a quit has nothing of this run to keep.
            self._current = None

            if assist is not None:
                # To the window, which pastes nothing until Apply: the
                # clipboard is left exactly as it was.
                if not self._quitting.is_set():
                    self.assisted.emit(question, kind, text, selected, warning)
                return

            with self._effects_lock:
                if self._quitting.is_set():
                    return
                if not ask and self._stop.is_set():
                    # The transcript is already safe in history. A stop that
                    # arrived while it was written must still prevent paste.
                    cancelled()
                    return
                with _paste_lock:
                    # Another pipeline may have held this lock while Stop
                    # arrived. Check at the point effects can actually begin.
                    if not ask and self._stop.is_set():
                        cancelled()
                        return
                    previous = (paste.read_clipboard()
                                if conf["restore_clipboard"] and wants_paste else None)
                    paste.copy(text)
                    # A deleted retry row cannot hold the result. Only now is
                    # another copy safe; Stop or a clipboard failure before
                    # this point must leave the recording available.
                    recorded = True

                    if wants_paste:
                        stage(t("Pasting…"))
                        paste.press(paste_shortcut)
                        # Only when the clipboard still holds what we copied:
                        # paste.restore looks before it puts anything back.
                        paste.restore(previous, text)

            finished(raw, text, warning)

        except assistant.Cancelled:
            cancelled()
        except (api.ApiError, paste.PasteError, assistant.AssistantError) as exc:
            print(f"dikte: {exc}", file=sys.stderr)
            if retry is not None and not recorded and self._stop.is_set():
                # Cancelling a retry leaves the already saved failure alone.
                # A new dictation instead records its failure below, so Stop
                # cannot discard words that have no history entry yet.
                cancelled()
            else:
                failed(self._failure(str(exc), wav_path, recorded, duration,
                                     ask, conf, retry))
        except Exception as exc:  # never fail silently
            traceback.print_exc()
            failed(self._failure(
                t("Unexpected error: {error}", error=exc), wav_path, recorded,
                duration, ask, conf, retry))
        finally:
            if recorded:
                # After the paste rather than before it: a trim rewrites the
                # history and locks it down anew, a fraction of a second on
                # Windows paid on every dictation once the history is full.
                self._trim(conf["history_limit"])
            if retry is None or recorded:
                self._discard(wav_path, conf)

    def _transcribe(self, call, stage, on_stage=None):
        """Retry only transient failures, keeping the job's settings and stop."""
        on_stage = on_stage or self.stage.emit
        waits = RETRY_WAITS + (None,)
        for attempt, wait in enumerate(waits):
            try:
                return call()
            except api.ApiError as exc:
                if wait is None or not exc.retryable:
                    raise
                on_stage(t("{error} Retrying in {seconds} s ({attempt}/{total})…",
                           error=exc, seconds=wait, attempt=attempt + 2,
                           total=len(waits)))
                if self._stop.wait(wait):
                    raise
                on_stage(stage)

    def _trim(self, limit):
        # Whatever it raises is said and left here: this runs in the run's
        # last step, where raising skipped the recording's cleanup and took
        # the queue down with it.
        try:
            cfg.trim_history(limit)
        except Exception as exc:    # noqa: BLE001
            print(f"dikte: could not trim the history: {exc}", file=sys.stderr)

    def _failure(self, message, wav_path, recorded, duration=0, ask=False,
                 conf=None, retry=None):
        """The failure, and where the recording went when it is the only
        copy of what was said: kept whatever the setting says, with a failed
        history row when it is a dictation. Stranded temporary recordings are
        still named for manual recovery even though History cannot retry them.
        """
        if recorded:
            return message
        kept = str(wav_path) if is_kept_recording(wav_path) else self._keep(wav_path)
        if kept:
            if not ask:
                self._record_failure(message, kept, duration, conf, retry)
            return message + "\n" + t("The recording is kept: {path}", path=kept)
        if os.path.exists(wav_path):
            # Nowhere it could be moved to: it stays where it lies, named,
            # rather than deleted by the general cleanup once this returns -
            # and under the kept- name, which the startup sweep of the temp
            # directory never takes, because this is the only copy of what
            # was said and the user was told where it is. The rename can
            # fail - a scanner holding the file - and then the path is
            # recorded against the sweep instead: what was advertised is
            # not the sweep's to take, whatever its name.
            protected = _protect_last_copy(wav_path)
            self._unmovable = protected
            cfg.add_recovery(protected)
            if not ask:
                self._record_failure(message, protected, duration, conf, retry)
            return message + "\n" + t("The recording is at {path}", path=protected)
        return message

    def _record_failure(self, message, audio_path, duration, conf=None, retry=None):
        conf = conf if conf is not None else self.conf
        try:
            target = conf.transcribe_target()
            model = target.model or target.provider
        except Exception:  # a broken setting may be why the run failed
            model = ""
        record = {"ts": (retry or {}).get("ts") or time.strftime("%Y-%m-%d %H:%M:%S"),
                  "duration": round(duration, 1), "model": model, "mode": "",
                  "failed": True, "error": message.splitlines()[0] if message else "",
                  "audio": audio_path, "raw": "", "text": ""}
        try:
            if retry is None:
                cfg.append_history(record)
            else:
                cfg.replace_history(retry, record)
            self._trim(conf["history_limit"])
        except Exception as exc:  # recording retention must survive history failure
            print(f"dikte: could not record the failure: {exc}", file=sys.stderr)

    def _keep(self, wav_path):
        """Move the recording in with the kept ones: its new path, or "" when
        it could not be moved anywhere, in which case it is left where it
        lies, being the only copy of what was said."""
        try:
            cfg.make_private_dir(cfg.RECORDINGS_DIR)
            with _claim_session():
                return self._keep_locked(wav_path)
        except OSError:
            return ""

    def _keep_locked(self, wav_path):
        """Claim and fill one name while other processes cannot sweep it."""
        try:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            with _keep_lock:
                _sweep_empty_claims()
                number = 1
                while True:
                    kept = cfg.RECORDINGS_DIR / (f"{stamp}.wav" if number == 1
                                                 else f"{stamp}-{number}.wav")
                    # The claim is what makes the name ours. Two runs can
                    # end in the same second now that dictations queue and
                    # the agent keeps its own, and a move writes over what
                    # is there: two picks that each saw the other's file
                    # not there yet wrote one recording over the other.
                    # A name already claimed is taken whether its file is
                    # there yet or not, and only its own keeper can drop
                    # the claim: a keeper that bumped into it and moved on
                    # used to drop it on the way past, and the sweep then
                    # took the first keeper's half-filled claim.
                    if kept in _active_claims:
                        number += 1
                        continue
                    _active_claims.add(kept)
                    try:
                        open(kept, "xb").close()
                        break
                    except FileExistsError:
                        # Nothing living holds this name, so the file is a
                        # leftover of a crash: let go of ours, and the sweep
                        # of the next keeper removes it.
                        _active_claims.discard(kept)
                        number += 1
            # Moved with the lock released: the name is already ours, and
            # the copy - a model of a second, on a disk that answers late -
            # is nobody's to make the other keepers wait for.
            try:
                shutil.move(wav_path, kept)
            except OSError:
                try:
                    kept.unlink()
                except OSError:
                    pass
                raise
            finally:
                with _keep_lock:
                    _active_claims.discard(kept)
            # Moved: the path is the answer from here, whatever happens to
            # the lock on it. Kept means kept, and a lock that refuses is
            # said rather than allowed to unreport the recording.
            try:
                # The recording is a conversation somebody had; kept means
                # kept for the account, not for the whole machine.
                cfg.restrict_to_owner(kept)
            except OSError as exc:
                print(f"dikte: could not lock the kept recording down: {exc}",
                      file=sys.stderr)
            return str(kept)
        except OSError:
            return ""

    def keep_recording(self, wav_path):
        """Keep a recording whose run will not happen: its new path among
        the kept ones, or - when nowhere better would take it - the kept-
        name under its old roof, recorded against the sweep either way, so
        that the path the quit note names survives the next start."""
        kept = self._keep(wav_path)
        if kept:
            return kept
        protected = _protect_last_copy(wav_path)
        cfg.add_recovery(protected)
        return protected

    def discard_recording(self, wav_path):
        """Apply the keep-or-delete policy to a recording whose run was
        called off before it began: kept under the setting, deleted
        without it - and never left in the temp directory untracked."""
        self._discard(wav_path)

    def _discard(self, wav_path, conf=None):
        if not os.path.exists(wav_path):
            return
        if wav_path == getattr(self, "_unmovable", None):
            # A failure already said where it is; nowhere it could be moved
            # to is no reason to delete the only copy of it.
            return
        if (conf if conf is not None else self.conf)["keep_audio"]:
            if is_kept_recording(wav_path):
                return
            if self._keep(wav_path):
                return
            # Left behind as the only copy of it: renamed under the kept-
            # name and recorded, so no sweep of the temp directory takes it.
            protected = _protect_last_copy(wav_path)
            cfg.add_recovery(protected)
            print(f"dikte: could not move the recording anywhere; it is left "
                  f"at {protected}", file=sys.stderr)
            return
        try:
            os.unlink(wav_path)
        except OSError as exc:
            # A temp file held by something is left behind rather than
            # taken as a failure of the dictation it was.
            print(f"dikte: could not delete the temporary recording "
                  f"({exc})", file=sys.stderr)
