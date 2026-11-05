"""Transcribing as the words are spoken, over ElevenLabs' realtime socket.

The recording goes out chunk by chunk as it is captured, and the transcript
comes back the same way: a partial line that changes as the sentence goes
on, and a committed one whenever the server settles a sentence, at a pause
of its own hearing or when the recording ends and the last of it is asked
for. The server holds the context; nothing is cut into windows and stitched
back on this side.

Nothing depends on it going well. The recording is kept as it always was,
and every way the socket can let a run down, a refused connection, a
dropped one, an error from the server, a last sentence that never settles,
ends in `failed`, on which the caller transcribes the recording the usual
way. What is lost is the head start, never the dictation.
"""

import base64
import json
import sys
import threading
from urllib.parse import urlencode

import api
import config as cfg
import hub
from PyQt6.QtCore import QObject, QTimer, QUrl, pyqtSignal
from PyQt6.QtNetwork import QNetworkRequest
from PyQt6.QtWebSockets import QWebSocket, QWebSocketProtocol

from i18n import t

MODEL = "scribe_v2_realtime"
RATE = 16000
# Every way the server says no, as it names them. Anything else it sends
# that is not a transcript is left alone: a warning, a kind added since.
FAILURES = frozenset((
    "error", "auth_error", "input_error", "transcriber_error", "quota_exceeded",
    "commit_throttled", "unaccepted_terms", "rate_limited", "queue_overflow",
    "resource_exhausted", "session_time_limit_exceeded", "invalid_request",
    "chunk_size_exceeded",
))
# The answer to a commit that heard no speech: nothing more to add.
EMPTY_COMMIT = "insufficient_audio_activity"
# The commit rides on a chunk of audio. With the recording over there is
# none left to ride on, so it goes on this much silence: ten milliseconds.
SILENCE = bytes(RATE * 2 // 100)
# The socket's own limits on the terms it listens for, tighter than the
# batch endpoint's.
KEYTERM_LIMIT = 50
KEYTERM_CHARS = 20


def keyterms(prompt):
    """The glossary as the terms the socket takes."""
    return api.keyterms(prompt, limit=KEYTERM_LIMIT, chars=KEYTERM_CHARS)


def realtime_url(base_url):
    """The socket endpoint beside the provider's HTTP base URL."""
    base = base_url.strip().rstrip("/")
    for http, ws in (("https://", "wss://"), ("http://", "ws://")):
        if base.startswith(http):
            base = ws + base[len(http):]
            break
    return base + "/speech-to-text/realtime"


class LiveTranscriber(QObject):
    """One socket, one recording at a time.

    start() opens it, feed() sends what the recorder captured (from any
    thread), finish() asks for the last sentence and answers with `done`,
    cancel() drops the lot. `partial` carries what has been heard so far,
    committed sentences and the one still changing, for the corner.
    """

    partial = pyqtSignal(str)
    done = pyqtSignal(str)
    failed = pyqtSignal(str)
    # The recorder's chunks, crossing from the pump's thread to this one,
    # which is the only one the socket may be spoken to from.
    _fed = pyqtSignal(bytes)

    # How long the answer to the commit is waited for before the run is
    # given up on and the recording transcribed instead. Never shorter, and
    # never taken as settled by silence: words said since the last settled
    # sentence have no partial of their own yet when the stop comes, and a
    # transcript without its last sentence is worse than a slow one.
    finish_ms = 5000

    def __init__(self, parent=None):
        super().__init__(parent)
        self.busy = False
        self._socket = None
        self._open = False
        self._queue = []
        self._committed = []
        self._pending = ""
        self._finishing = False
        self._streamed = 0     # bytes of sound sent this session
        self._fed.connect(self._send)
        self._deadline = QTimer(self)
        self._deadline.setSingleShot(True)
        self._deadline.timeout.connect(self._give_up)

    def start(self, api_key, language, base_url, prompt=""):
        """`prompt` is the glossary, sent as the terms to listen for; ""
        when the setting for them is off."""
        self.cancel()
        if hub.plaintext_off_machine(base_url):
            # http or ws, to anywhere but this machine: the key would ride
            # the opening request unencrypted. Said as a failure rather
            # than an error - the recording is kept, and the ordinary
            # transcribe holds the same policy in hub and refuses the same
            # address, so this is not fallen back around.
            self._fail(t("Live transcription needs an https address: over "
                         "http the API key would travel unencrypted."))
            return
        # Manual: one commit, at the stop, and one answer to wait for. The
        # server's own pauses would settle sentences as it went and leave
        # this side guessing whether the last words were settled or still
        # on their way.
        query = {"model_id": MODEL, "audio_format": "pcm_16000",
                 "commit_strategy": "manual"}
        if language and language != "auto":
            query["language_code"] = language
        terms = keyterms(prompt)
        if terms:
            # The parameter once per term, as the socket's reference shows.
            query["keyterms"] = terms
        request = QNetworkRequest(QUrl(realtime_url(base_url) + "?"
                                       + urlencode(query, doseq=True)))
        request.setRawHeader(b"xi-api-key", api_key.encode("utf-8"))
        socket = QWebSocket("", QWebSocketProtocol.Version.VersionLatest, self)
        # Bound methods rather than lambdas: a lambda holding a socket that
        # deleteLater() has since taken went down with the process when a
        # late signal reached it. Each slot asks Qt which socket is speaking,
        # and a socket let go of a moment ago is not this one.
        socket.connected.connect(self._on_connected)
        socket.textMessageReceived.connect(self._on_message)
        socket.disconnected.connect(self._on_disconnected)
        socket.errorOccurred.connect(self._on_error)
        self._socket = socket
        self._open = False
        self._queue = []
        self._committed = []
        self._pending = ""
        self._finishing = False
        self.busy = True
        socket.open(request)

    def feed(self, chunk):
        """A chunk of PCM from the recorder, on whatever thread it arrives."""
        self._fed.emit(bytes(chunk))

    def finish(self):
        """The recording is over: settle the last sentence, then `done`."""
        if not self.busy:
            # Nothing was started, or it failed already: the caller has the
            # recording and is told to use it.
            self.failed.emit(t("The live transcription was not running."))
            return
        self._finishing = True
        self._deadline.start(self.finish_ms)
        if self._open:
            self._commit()

    def cancel(self):
        self._close()

    # ---- the socket ---------------------------------------------------------

    def _send(self, chunk, commit=False):
        if not self.busy:
            return
        if not self._open:
            self._queue.append(chunk)
            return
        self._socket.sendTextMessage(json.dumps({
            "message_type": "input_audio_chunk",
            "audio_base_64": base64.b64encode(chunk).decode("ascii"),
            "sample_rate": RATE,
            "commit": commit,
        }))
        self._streamed += len(chunk)

    def _commit(self):
        self._send(SILENCE, commit=True)

    def _on_connected(self):
        if not self.busy or self.sender() is not self._socket:
            return
        self._open = True
        queued, self._queue = self._queue, []
        for chunk in queued:
            self._send(chunk)
        if self._finishing:
            self._commit()

    def _on_message(self, text):
        if not self.busy or self.sender() is not self._socket:
            return
        try:
            message = json.loads(text)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        kind = str(message.get("message_type") or "")
        if kind == "partial_transcript":
            self._pending = " ".join(str(message.get("text") or "").split())
            self.partial.emit(self._heard())
        elif kind == "committed_transcript":
            sentence = " ".join(str(message.get("text") or "").split())
            if sentence:
                self._committed.append(sentence)
            self._pending = ""
            self.partial.emit(self._heard())
            if self._finishing:
                self._finished()
        elif kind == EMPTY_COMMIT:
            if self._finishing:
                self._finished()
        elif kind in FAILURES:
            self._fail(str(message.get("error") or message.get("message") or kind))

    def _on_disconnected(self):
        if not self.busy or self.sender() is not self._socket:
            return
        if self._open:
            self._fail(t("The live transcription connection dropped."))
        else:
            # Refused, or never answered: Windows tries a closed port for a
            # few seconds before saying so, and says it here rather than as
            # an error.
            self._fail(t("The live transcription could not connect: {error}",
                         error=self._socket.errorString() if self._socket else ""))

    def _on_error(self, _code):
        socket = self.sender()
        if self.busy and socket is self._socket:
            self._fail(t("Live transcription: {error}", error=socket.errorString()))

    # ---- the answer ---------------------------------------------------------

    def _heard(self):
        return " ".join(x for x in self._committed + [self._pending] if x)

    def _give_up(self):
        if self._finishing:
            self._fail(t("The last sentence did not settle within {seconds} seconds.",
                         seconds=self.finish_ms // 1000))

    def _finished(self):
        text = " ".join(self._committed)
        self._close()
        self.done.emit(text)

    def _fail(self, message):
        self._close()
        self.failed.emit(message)

    def _close(self):
        self.busy = False
        self._finishing = False
        self._deadline.stop()
        socket, self._socket = self._socket, None
        self._open = False
        self._queue = []
        if socket is not None:
            # Nothing more from it, whatever its closing still has to say.
            for signal in (socket.connected, socket.textMessageReceived,
                           socket.disconnected, socket.errorOccurred):
                try:
                    signal.disconnect()
                except TypeError:
                    pass
            socket.close()
            socket.deleteLater()
        if self._streamed:
            # ElevenLabs bills the sound the socket carried, whether the
            # session settled or failed and the recording went the usual
            # way. Counted off this thread: the count waits on a file lock.
            # Last, and never in the way: the run waiting on this session
            # matters more than its count.
            seconds, self._streamed = self._streamed / (RATE * 2), 0
            try:
                threading.Thread(target=cfg.add_usage, args=("elevenlabs", seconds),
                                 daemon=True).start()
            except RuntimeError as exc:
                print(f"Dikte: the live seconds were not counted: {exc}",
                      file=sys.stderr)
