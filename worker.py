"""The dictation chain: transcribe → clean up → clipboard → paste.

The same chain also carries the other thing a dictation can be. Asked to, it
hands the transcript to Claude Code instead of pasting it, and pastes back
whatever came of it: an answer to a question, or a sentence saying what was
done.
"""

import collections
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
import stream
import vad
from i18n import t

CHUNK_SECONDS = audio.CHUNK_FRAMES / audio.RATE

# A dictation and a command to the agent run side by side and can finish at the
# same moment. Pasting is not one step but three that must not interleave: read
# what is on the clipboard, put ours there, press the key. Two runs doing that
# at once would paste one answer and restore the other's clipboard over it.
_paste_lock = threading.Lock()

# Claims the name of a kept recording, shared by both pipelines: the
# dictation's and the agent's can each keep one in the same second, and the
# claim - exclusive creation of the name - is what keeps the two apart.
_keep_lock = threading.Lock()


# Names claimed but not yet filled. A claim stands from before its file
# exists until its recording has been moved into it, so that a sweep can
# tell a leftover apart from a keeper still at work.
_active_claims = set()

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
    still being filled is not a leftover, and is left alone.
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


class Pipeline(QObject):
    stage = pyqtSignal(str)          # human-readable progress line
    finished = pyqtSignal(str, str, str)  # raw transcript, final text, warning
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()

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
        # Clipboard and keyboard effects are one small critical section. A
        # quit takes the same lock to close the gate, so restart cannot race a
        # late transcription and receive its copy or paste in the new focus.
        self._effects_lock = threading.Lock()
        self._quitting = threading.Event()

    @property
    def busy(self):
        return self._thread is not None and self._thread.is_alive()

    def run(self, wav_path, duration, rms_values=(), ask=False, paste=None,
            profile=None, text=None):
        """`paste` overrides the setting for this one run, which is what a
        dictation asked for from a terminal wants: the text comes back down the
        socket, and pasting it into whatever had focus is nobody's intention.

        A run started while one is going waits its turn rather than being
        dropped: the next dictation can be spoken while the last one is
        still being cleaned up, and each one is finished, pasted and
        reported in the order it was spoken."""
        stop = threading.Event()
        with self._jobs_lock:
            # Its own cancel flag rides at the end of the job.
            self._jobs.append((wav_path, duration, list(rms_values), ask, paste,
                               profile, text, stop))
            self._latest_stop = stop
            if self._draining:
                return
            self._draining = True
        self._thread = threading.Thread(target=self._drain, daemon=True)
        self._thread.start()

    def _drain(self):
        while True:
            with self._jobs_lock:
                if not self._jobs:
                    self._draining = False
                    return
                *job, self._stop = self._jobs.popleft()
                self._current = job[0]
            try:
                self._work(*job)
            except Exception as exc:    # noqa: BLE001 - one job's failure, not the queue's
                # The thread going down with a job left the queue marked busy,
                # and every run after it waited for good without a word. The
                # job is answered like any failed run - unanswered, it kept
                # the machine busy and handed the next run's text to its
                # waiter - and its recording kept, being the only copy.
                traceback.print_exc()
                message = t("Unexpected error: {error}", error=exc)
                try:
                    message = self._failure(message, job[0], False)
                except Exception:    # noqa: BLE001
                    traceback.print_exc()
                self.failed.emit(message)
            finally:
                self._current = None

    def cancel(self):
        """Give up on a job already under way.

        Only the Claude call can honour this, and it is the only one long enough
        to be worth interrupting: a transcription is over in seconds, a command
        that went looking through the web is not.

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
            waiting = [job[0] for job in self._jobs]
            self._jobs.clear()
            current = self._current
        # A run that failed has already kept its recording among the kept
        # ones: its path is not there to be kept, or named, again.
        return [path for path in ([current] if current else []) + waiting
                if os.path.exists(path)]

    def _work(self, wav_path, duration, rms_values, ask, paste_override=None,
              profile=None, text=None):
        """`text` is a transcript that arrived while the words were spoken,
        which skips the transcription; empty or None, the recording is
        transcribed here as usual."""
        conf = self.conf
        # The application's own choices, where its profile makes any: the
        # language it is spoken in, rules of its own after the general ones,
        # and the key that pastes there. An empty field is the general setting.
        profile = profile if isinstance(profile, dict) else {}
        language = (str(profile.get("language") or "").strip().lower()
                    or conf["language"])
        rules = str(profile.get("rules") or "").strip()
        paste_shortcut = str(profile.get("paste_shortcut") or "").strip()
        if paste_shortcut and not paste.valid_shortcut(paste_shortcut):
            # A key that would press nothing, or press Ctrl and call it a
            # paste: the general one, and a line about it.
            print(f"dikte: the profile's paste key {paste_shortcut!r} presses "
                  f"nothing; using the general one", file=sys.stderr)
            paste_shortcut = ""
        paste_shortcut = paste_shortcut or conf["paste_shortcut"]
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
        if conf["skip_silent"] and not live:
            stats = vad.analyse(rms_values, CHUNK_SECONDS, conf["speech_margin_db"])
            if vad.is_silent(stats, conf["silence_db"], conf["speech_margin_db"],
                             conf["min_voiced_seconds"]):
                self._discard(wav_path)
                self.failed.emit(
                    t("No speech detected ({level} dB)", level=round(stats["speech_db"]))
                )
                return

        try:
            if ask and self._stop.is_set():
                # Called off while it waited its turn: nothing of it - the
                # transcription, the command - goes anywhere.
                raise assistant.Cancelled()
            if live:
                raw, model = live, stream.MODEL
            else:
                self.stage.emit(t("Transcribing…"))
                target = conf.transcribe_target()
                raw = api.transcribe(
                    target,
                    wav_path,
                    language=language,
                    prompt=conf["transcribe_prompt"],
                )
                model = target.model

            if conf["filter_hallucinations"] and vad.looks_like_hallucination(raw, duration):
                self._discard(wav_path)
                self.failed.emit(t("Discarded a stock phrase: “{text}”", text=raw[:60]))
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
                self.stage.emit(t("Cleaning up…"))
                instruction = conf.cleanup_prompt()
                if rules:
                    instruction += "\n\n" + rules
                try:
                    text = cleanup.run(text, conf, instruction)
                except api.ApiError as exc:
                    # Keep the transcript - the local pass has already been
                    # applied to it - but never let the failure pass unseen:
                    # a rejected key would otherwise look like working
                    # dictation.
                    warning = str(exc)
                    print(f"dikte: cleanup failed: {exc}", file=sys.stderr)

            question = ""
            if ask:
                question = text
                self.stage.emit(t("Asking {name}…", name=i18n.name(
                    assistant.display_name(conf), "dative")))
                text, denied = assistant.ask(
                    question, conf,
                    on_stage=self.stage.emit,
                    should_stop=self._stop.is_set,
                    spoken=True,
                )
                warning = "\n".join(x for x in (warning, denied) if x)

            wants_paste = (conf["assistant_paste"] if ask else conf["auto_paste"])
            if paste_override is not None:
                wants_paste = paste_override

            # Into the history before the clipboard is touched: a clipboard
            # that would not take the text, or a paste key that could not go
            # in, used to lose it - not on the clipboard, not in the history,
            # and the audio thrown away underneath. The History tab can copy
            # it from here.
            cfg.append_history({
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
            })
            recorded = True
            # The words are in the history: the recording is no longer the
            # only copy of them, and a quit has nothing of this run to keep.
            self._current = None

            with self._effects_lock:
                if self._quitting.is_set():
                    return
                with _paste_lock:
                    previous = (paste.read_clipboard()
                                if conf["restore_clipboard"] else None)
                    paste.copy(text)

                    if wants_paste:
                        self.stage.emit(t("Pasting…"))
                        paste.press(paste_shortcut)
                        # Only when the clipboard still holds what we copied:
                        # paste.restore looks before it puts anything back.
                        paste.restore(previous, text)

            self.finished.emit(raw, text, warning)

        except assistant.Cancelled:
            self.cancelled.emit()
        except (api.ApiError, paste.PasteError, assistant.AssistantError) as exc:
            print(f"dikte: {exc}", file=sys.stderr)
            self.failed.emit(self._failure(str(exc), wav_path, recorded))
        except Exception as exc:  # never fail silently
            traceback.print_exc()
            self.failed.emit(self._failure(
                t("Unexpected error: {error}", error=exc), wav_path, recorded))
        finally:
            if recorded:
                # After the paste rather than before it: a trim rewrites the
                # history and locks it down anew, a fraction of a second on
                # Windows paid on every dictation once the history is full.
                self._trim()
            self._discard(wav_path)

    def _trim(self):
        # Whatever it raises is said and left here: this runs in the run's
        # last step, where raising skipped the recording's cleanup and took
        # the queue down with it.
        try:
            cfg.trim_history(self.conf["history_limit"])
        except Exception as exc:    # noqa: BLE001
            print(f"dikte: could not trim the history: {exc}", file=sys.stderr)

    def _failure(self, message, wav_path, recorded):
        """The failure, and where the recording went when it is the only
        copy of what was said: kept whatever the setting says, since the
        File tab can try again from it, and named so it can be found."""
        if recorded:
            return message
        kept = self._keep(wav_path)
        if kept:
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
            return message + "\n" + t("The recording is at {path}", path=protected)
        return message

    def _keep(self, wav_path):
        """Move the recording in with the kept ones: its new path, or "" when
        it could not be moved anywhere, in which case it is left where it
        lies, being the only copy of what was said."""
        try:
            cfg.make_private_dir(cfg.RECORDINGS_DIR)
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

    def _discard(self, wav_path):
        if not os.path.exists(wav_path):
            return
        if wav_path == getattr(self, "_unmovable", None):
            # A failure already said where it is; nowhere it could be moved
            # to is no reason to delete the only copy of it.
            return
        if self.conf["keep_audio"]:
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
