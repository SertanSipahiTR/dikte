"""OpenAI, Groq, OpenRouter and this machine, stdlib only.

Transcription runs on any of the four: Groq and OpenRouter both mirror OpenAI's
/audio/transcriptions endpoint field for field, and ggml.py starts whisper.cpp
on that same path, so one multipart request serves all of them and only the key,
the base URL and the model id change. llama.cpp answers /chat/completions the way
OpenRouter does, so cleanup here is the same request too.

What is on this machine has no key, and its base URL is not known until a server
is up, which is the one thing this module has to fill in for it.
"""

import base64
import collections
import contextlib
import functools
import http.client
import io
import json
import os
import re
import secrets
import socket
import sys
import threading
import urllib.error
import urllib.request
import wave

import access
import ggml
import hub
from i18n import t

APP_URL = "https://github.com/yusufipk/dikte"
USER_AGENT = f"dikte/{hub.VERSION} (+{APP_URL})"
OPENAI_URL = "https://api.openai.com/v1"
GROQ_URL = "https://api.groq.com/openai/v1"
OPENROUTER_URL = "https://openrouter.ai/api/v1"
# Google's own API rather than the OpenAI-shaped layer beside it, which
# answers /chat/completions and has no /audio/transcriptions at all.
GOOGLE_URL = "https://generativelanguage.googleapis.com/v1beta"
# ElevenLabs answers /speech-to-text rather than /audio/transcriptions, and
# takes its key in a header of its own name.
ELEVENLABS_URL = "https://api.elevenlabs.io/v1"
# Z.ai's GLM models answer the endpoint a coding plan key opens, which
# speaks OpenAI's chat shape rather than the Anthropic format the
# pay-as-you-go API beside it serves.
ZAI_URL = "https://api.z.ai/api/coding/paas/v4"

# The floor for a local request. The timeouts elsewhere are sized for a hosted
# API, where a slow answer is a bill running; here the only thing being spent is
# time, and a long recording on a machine without a graphics card takes a good
# deal of it. Cutting that off would throw the work away for nothing.
LOCAL_TIMEOUT = 3600

# Where a transcription request goes; built by config.Config.transcribe_target().
# `service` is the name the user sees in an error, `provider` the one the code
# branches on. `keyterms` is whether a provider that takes a list of terms to
# listen for is sent the glossary as one; the setting is the user's, since the
# list is billed.
Target = collections.namedtuple(
    "Target", "provider service api_key base_url model local_settings file_model "
              "keyterms",
    defaults=[None, "", False],
)

# Only models whose speaker-labelled response is understood are offered.
OPENROUTER_FILE_MODEL = "openai/whisper-1"
OPENROUTER_DIARIZE = {
    "microsoft/mai-transcribe-2": {"azure": {"diarization": {"enabled": True}}},
    "elevenlabs/scribe-v2": {"elevenlabs": {"diarize": True}},
    "x-ai/grok-stt-1.0": {"xai": {"diarize": True}},
    "deepgram/nova-3": {"deepgram": {"diarize": True}},
}
OPENAI_DIARIZE = frozenset({"gpt-4o-transcribe-diarize"})


def diarize_model(target):
    """The supported model for file speaker labels, or an empty string."""
    if target.provider == "openrouter":
        for model in (target.file_model or OPENROUTER_FILE_MODEL, target.model):
            if model in OPENROUTER_DIARIZE:
                return model
    elif target.provider == "openai" and target.model in OPENAI_DIARIZE:
        return target.model
    elif target.provider in SPEECH and SPEECH[target.provider].speakers:
        # Every model it has tells the voices apart: the one chosen does.
        return timestamp_model(target.provider, target.model, target.file_model)
    return ""


def whole(target):
    """Whether a meeting channel or a file goes to `target` in one request.

    Every cut is a place a word can be lost and a voice renumbered, so where
    a provider takes the whole of it and has no gateway in front of it to
    give up on a long answer, it is sent whole.
    """
    return SPEECH[target.provider].whole


# What Scribe is told to listen for: its own limits on a term, and a list kept
# to a hundred. Past a hundred it bills every request for 20 seconds at least,
# which a dictation of a few seconds would pay several times over.
KEYTERM_LIMIT = 100
KEYTERM_CHARS = 50
KEYTERM_WORDS = 5
_KEYTERM_REFUSED = str.maketrans("", "", "<>{}[]\\")
# Documented for Scribe v2; v3 took the keyterms and diarize fields with a
# 200 answer when checked against the live API on 2026-11-11.
KEYTERM_MODELS = frozenset({"scribe_v3", "scribe_v2"})


def keyterms(prompt, limit=KEYTERM_LIMIT, chars=KEYTERM_CHARS, words=KEYTERM_WORDS):
    """The glossary as the list of terms Scribe takes: one a line, or
    between commas or semicolons, without the characters it refuses. A term
    too long for it is left out rather than cut, since half a name is
    another word; one given twice goes once, as it was first written and
    where it was last, its capitals read the Turkish way. Past `limit` the
    last terms are kept: a meeting's hint ends with the names in it. A
    glossary written by hand has bullets, heading marks and rules for what
    a word becomes ("yanlış = doğru"): the word it becomes is the term, and
    a line with no letter or digit is none."""
    spelled, order = {}, {}
    for piece in re.split(r"[\n,;]", prompt or ""):
        piece = re.split(r"=|->|→", piece)[-1]
        term = " ".join(piece.translate(_KEYTERM_REFUSED).split())
        # A bullet, a heading mark or a list number before it, a dash left
        # after it ("KDV -"), and the marks around it ("**KDV**", "`KDV`");
        # not a "#" or a hyphen that is part of it ("C#", "-ler").
        term = re.sub(r"^(?:[-–—•*·>#]+|\d+[.)])(?:\s+|$)", "", term)
        term = re.sub(r"\s+[-–—•*·>#]+$", "", term).strip("*`").strip()
        if (not any(char.isalnum() for char in term) or len(term) > chars
                or len(term.split()) > words):
            continue
        key = term.replace("I", "ı").replace("İ", "i").casefold()
        spelled.setdefault(key, term)
        order.pop(key, None)
        order[key] = None
    return [spelled[key] for key in list(order)[-limit:]]


MULTIPART_UPLOAD_LIMIT = 24 * 1024 * 1024   # the APIs take 25; leave the form room
# ElevenLabs takes 5 GB. The body is built in memory, so this is kept to what
# that can afford: an hour of meeting is about 20 MB as MP3, so nothing a
# meeting or a file makes comes near it.
SCRIBE_UPLOAD_LIMIT = 1024 * 1024 * 1024
# The most voices it is told there can be: its own ceiling.
SCRIBE_MAX_SPEAKERS = 32
# Google's audio does not go in as bytes. It goes into the JSON as base64,
# which is a third larger than what it stands for, against a body ceiling of
# 20 MB - so a chunk at the shared limit would arrive as 33 MB of request.
GOOGLE_UPLOAD_LIMIT = 14 * 1024 * 1024


def upload_limit(provider):
    """How many bytes of audio one request to that provider may carry."""
    return SPEECH[provider].upload_limit


def gives_timestamps(provider):
    """Whether a provider can say when in the audio each phrase was said.

    Everything that runs a whisper can, and so does Scribe - by the word
    rather than the phrase, which is more than is asked for. Google is a chat
    model instructed to transcribe, so it answers with the words and nothing
    else, which leaves out both the feature that turns a meeting into
    who-said-what and the one that writes subtitles.
    """
    return SPEECH[provider].timestamps


def timestamp_model(provider, selected="", file_model=""):
    """Which model answers with segment times: the row's word on it.

    OpenAI keeps them to whisper-1 and OpenRouter namespaces that id. Everything
    Groq transcribes with is a whisper, so the model already chosen does it and
    the fallback is only for a provider left on its default. So is everything the
    local server runs, whatever the file is called, and there asking for another
    model would name one it has never heard of. Both Scribe models time every
    word, and "whisper-1" is not a name ElevenLabs answers to at all: swapping
    one in would fail a meeting on its first chunk, for a model nobody chose.
    """
    if provider == "openrouter" and file_model:
        return file_model
    return SPEECH[provider].timestamp_model(selected)


def timestamp_model_note(target):
    """The note a timestamps run owes the user when the hearing changes hands.

    Meetings and subtitles need the times, and where a provider keeps them to
    one model, that model hears the audio whatever the setting says. The swap
    is felt in the bill and in the result, and nothing else in the interface
    mentions it, so the runs that take the times say it once before their
    first chunk. '' when the chosen model is the one listening.
    """
    if not target.model:
        # Nothing was chosen, so the model filled in below is a default
        # rather than a substitution: no choice was overruled.
        return ""
    standing_in = timestamp_model(target.provider, target.model, target.file_model)
    if standing_in == target.model:
        return ""
    return t("{service} gives segment times only through {model}, "
             "so it is doing the hearing instead of {selected}.",
             service=target.service, model=standing_in, selected=target.model)


class ApiError(Exception):
    def __init__(self, message, status=None, retryable=None):
        super().__init__(message)
        self.status = status
        # 524 is Cloudflare's own: it stopped waiting, often for a model
        # still loading, which a second try finds loaded.
        self.retryable = (status in {408, 429, 500, 502, 503, 504, 524}
                          if retryable is None else bool(retryable))


class EmptyTranscript(ApiError):
    """The model answered and heard no words: the audio had no speech in it."""


class Aborted(Exception):
    """A request that was cut off from another thread rather than answered."""


class Aborter:
    """A Stop button that reaches the call a worker thread is blocked inside.

    urlopen() hands nothing back until the server has answered, and a whisper on
    this machine is minutes away from answering, so a flag read between calls is
    a Stop that does nothing until the work it was meant to stop is already
    done. What is registered here is cut off where it stands instead.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._cancels = []
        self.aborted = False

    def abort(self):
        with self._lock:
            self.aborted = True
            pending, self._cancels = self._cancels, []
        for cancel in pending:
            cancel()

    def check(self):
        if self.aborted:
            raise Aborted

    @contextlib.contextmanager
    def holding(self, cancel):
        """Run `cancel` if an abort lands while this block is open."""
        with self._lock:
            if self.aborted:
                raise Aborted
            self._cancels.append(cancel)
        try:
            yield
        finally:
            with self._lock:
                with contextlib.suppress(ValueError):
                    self._cancels.remove(cancel)


class _Sockets:
    """The connections one request is using, and whether it may still use any.

    A stop can land at any point of the handful of lines urllib takes to get
    from "make a connection" to "wait for the reply", so this keeps the two
    halves of the answer together: what is already open is cut, and anything
    opened after that is refused rather than quietly left to block.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._conns = []
        self._cut = False

    def add(self, conn):
        with self._lock:
            if self._cut:
                raise Aborted
            self._conns.append(conn)

    def cut(self):
        with self._lock:
            self._cut = True
            conns = list(self._conns)
        for conn in conns:
            _stop_using(conn)


def _release_posix(sock):
    """close() alone leaves the read waiting for bytes which are never coming
    now; the shutdown is what makes it return."""
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def _release_windows(sock):
    """Winsock leaves a blocked recv blocked through a shutdown, and close()
    defers the real one until the file object urllib made over this socket lets
    go, which is the thread being blocked. Neither ends the read on its own.
    Taking the handle out and closing that does.
    """
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    with contextlib.suppress(OSError):
        socket.close(sock.detach())


def _release(sock):
    return (_release_windows(sock) if sys.platform == "win32"
            else _release_posix(sock))


def _stop_using(conn):
    """Take a connection out of use, connected or not.

    A connection whose socket is not open yet would open one on the next line,
    so the reconnect is turned off first. One that is open is being read from,
    and what ends that read differs by platform.
    """
    conn.auto_open = 0
    sock = getattr(conn, "sock", None)
    if sock is not None:
        _release(sock)
    with contextlib.suppress(OSError):
        conn.close()


class _TrackedHTTP(urllib.request.HTTPHandler):
    """urllib's own handler, handing the connection it opens to `sockets`.

    That connection is what a Stop is applied to, and urlopen() makes it out of
    sight, inside the call that is about to block on it.
    """

    def __init__(self, sockets):
        super().__init__()
        self._sockets = sockets

    def http_open(self, req):
        return self.do_open(self._connect, req)

    def _connect(self, host, **kwargs):
        conn = http.client.HTTPConnection(host, **kwargs)
        self._sockets.add(conn)
        return conn


class _TrackedHTTPS(urllib.request.HTTPSHandler):
    def __init__(self, sockets):
        super().__init__()
        self._sockets = sockets

    def https_open(self, req):
        return self.do_open(self._connect, req, context=self._context)

    def _connect(self, host, **kwargs):
        conn = http.client.HTTPSConnection(host, **kwargs)
        self._sockets.add(conn)
        return conn


@contextlib.contextmanager
def _opened(req, timeout, aborter):
    """The response, left where `aborter` can cut it off."""
    if aborter is None:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            yield resp
        return
    sockets = _Sockets()
    opener = urllib.request.build_opener(hub.PolicedRedirects(),
                                         _TrackedHTTP(sockets), _TrackedHTTPS(sockets))
    with aborter.holding(sockets.cut), opener.open(req, timeout=timeout) as resp:
        yield resp


def explain(exc, service, provider=""):
    """Turn an HTTP status into something the user can act on."""
    if exc.status == 401 and provider == "custom" and access.headers():
        # Behind Cloudflare Access a 401 is Access's own, given before the
        # server is reached: the token is wrong or its year has run out. The
        # server's verdict on its key is a 403.
        return ApiError(t("{service} turned the Cloudflare Access token away "
                          "(HTTP 401): it has expired or is wrong. Open Settings "
                          "and check it.", service=service),
                        exc.status, retryable=exc.retryable)
    if exc.status in (401, 403):
        return ApiError(t("{service} rejected the API key (HTTP {code}). Open "
                          "Settings and check it.", service=service, code=exc.status),
                        exc.status, retryable=exc.retryable)
    if exc.status == 402:
        return ApiError(t("{service} says the account is out of credit (HTTP 402).",
                          service=service), exc.status, retryable=exc.retryable)
    if exc.status == 429:
        return ApiError(t("{service} is rate limiting you (HTTP 429). Try again in "
                          "a moment.", service=service), exc.status,
                        retryable=exc.retryable)
    # The one branch with no wording of its own: whatever the provider said
    # about a status nobody foresaw is passed through behind a lead-in that
    # speaks the user's language.
    return ApiError(t("The call to {service} failed: {error}",
                      service=service, error=exc), exc.status,
                    retryable=exc.retryable)


def _guard_transport(url):
    """The one policy every outbound request passes before anything is put
    on the wire: a provider addressed over plaintext to anywhere but this
    machine is refused, because the key - and the audio with it - would
    travel unencrypted. The live socket holds the same policy (it lives in
    hub, under both), so one path's refusal of an address cannot be fallen
    back around into the other path sending to it."""
    if hub.plaintext_off_machine(url):
        raise ApiError(t(
            "The address {url} speaks plaintext: the API key and the audio "
            "would travel unencrypted. Set an https address in Settings.",
            url=url))


def _request(url, data, headers, timeout=120, aborter=None):
    _guard_transport(url)
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with _opened(req, timeout, aborter) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", "replace")
        except (OSError, http.client.HTTPException) as read_exc:
            if aborter is not None and aborter.aborted:
                raise Aborted from None
            raise ApiError(t("HTTP {code}: Could not read the error response: {error}",
                             code=exc.code, error=read_exc), exc.code) from read_exc
        raise ApiError(f"HTTP {exc.code}: {_extract_error(body)}", exc.code) from exc
    except (OSError, http.client.HTTPException) as exc:
        # A socket that went out from under the read is this run being stopped,
        # not the network failing. URLError is an OSError, so both land here.
        if aborter is not None and aborter.aborted:
            raise Aborted from None
        raise ApiError(t("Could not connect: {reason}",
                         reason=getattr(exc, "reason", exc)), retryable=True) from exc
    except ValueError as exc:
        # JSONDecodeError is one, and so is the UnicodeDecodeError of a body
        # that is not even text.
        raise ApiError(t("Could not parse the response: {error}", error=exc)) from exc


def _extract_error(body):
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return body[:300]
    err = payload.get("error")
    if isinstance(err, dict):
        return err.get("message") or json.dumps(err)[:300]
    if isinstance(err, str):
        return err
    return body[:300]


# The audio going up is audio this application wrote, so its type is known
# rather than guessed. mimetypes reads the registry on Windows and the shared
# MIME database on Linux, which answer differently for the same wav file and
# would put whatever a machine happens to say on the wire.
AUDIO_TYPES = {".wav": "audio/x-wav", ".mp3": "audio/mpeg"}


def _multipart(fields, file_field, file_path):
    """Build a multipart/form-data body; returns (body, content-type)."""
    with open(file_path, "rb") as fh:
        payload = fh.read()
    return _multipart_bytes(fields, file_field,
                            os.path.basename(file_path), payload)


def _multipart_bytes(fields, file_field, filename, payload):
    """The same, for audio that was never on the disk to begin with."""
    boundary = "----dikte" + secrets.token_hex(16)
    out = bytearray()
    for name, value in fields:
        if value is None or value == "":
            continue
        out += f"--{boundary}\r\n".encode()
        out += f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        out += str(value).encode("utf-8") + b"\r\n"

    ctype = AUDIO_TYPES.get(os.path.splitext(filename)[1].lower(),
                            "application/octet-stream")
    out += f"--{boundary}\r\n".encode()
    out += (
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n"
    ).encode()
    out += payload + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def _headers(provider, api_key, content_type=None):
    """The headers a provider reads, with the key where its row says it goes.

    A name with no row - the cleanup side asks under names of its own -
    speaks OpenAI's shape and takes a bearer token. An empty key sends no
    header at all: a server on this machine has nothing to authorise, and a
    made-up token would only be that.
    """
    row = SPEECH.get(provider)
    key_header = row.key_header if row else ""
    headers = {"User-Agent": USER_AGENT}
    if api_key:
        headers[key_header or "Authorization"] = (
            api_key if key_header else f"Bearer {api_key}")
    if content_type:
        headers["Content-Type"] = content_type
    if row:
        headers.update(row.extra_headers)
    if provider == "custom":
        # A server of one's own behind Cloudflare Access: its service token
        # goes beside the server's key, on every request made to it.
        headers.update(access.headers())
    return headers


def serving(server):
    """The base URL of a local server, started if it is not up yet.

    It picks its own port, so this is the first moment its address exists.
    serve() is idempotent: once it is running this costs nothing.
    """
    try:
        return server.serve()
    except ggml.LocalError as exc:
        raise ApiError(str(exc)) from None


def local_failure(service, server, exc):
    """A server that died mid-request, explained by its own output.

    Without this the message is that the connection dropped, when the reason for
    it was printed by the process at the other end.
    """
    detail = server.error()
    return ApiError(f"{service}: {exc}" + (f" ({detail})" if detail else ""),
                    exc.status, retryable=exc.retryable)


# What Google calls the two kinds of audio Dikte sends. Its own list, which is
# not the one the multipart body uses: audio/x-wav is not on it.
GOOGLE_AUDIO_TYPES = {".wav": "audio/wav", ".mp3": "audio/mp3"}

# It is a chat model rather than a transcriber, so it has to be told that the
# job is writing down the words instead of answering questions about them. The
# sentence about saying nothing else is what keeps "Sure, here is the
# transcript:" out of the middle of a dictation.
GOOGLE_INSTRUCTION = (
    "Transcribe this audio verbatim. Write only the words that are spoken, "
    "with no commentary, no preamble and no quotation marks around them. "
    "If the audio contains no speech, answer with nothing at all."
)


def _google_transcribe(target, audio_path, language, prompt, timeout, aborter):
    """Ask generateContent for the words, and hand back the shape the rest of
    this module reads: {"text": ...}."""
    said = [GOOGLE_INSTRUCTION]
    if language and language != "auto":
        said.append(f"The language spoken is {language}.")
    if prompt:
        said.append(f"Words and names that occur in it: {prompt}")
    with open(audio_path, "rb") as fh:
        audio = base64.b64encode(fh.read()).decode("ascii")
    mime = GOOGLE_AUDIO_TYPES.get(
        os.path.splitext(audio_path)[1].lower(), "audio/wav")

    body = json.dumps({
        "contents": [{"parts": [
            {"text": " ".join(said)},
            {"inline_data": {"mime_type": mime, "data": audio}},
        ]}],
        # Transcription is not a place for invention, and a model left at its
        # default temperature will tidy up what it thought it heard.
        "generationConfig": {"temperature": 0},
    }).encode("utf-8")

    url = (f"{target.base_url.rstrip('/')}/models/"
           f"{target.model}:generateContent")
    data = _request(url, body,
                    _headers(target.provider, target.api_key, "application/json"),
                    timeout=timeout, aborter=aborter)
    return {"text": _google_text(data)}


def _google_text(data):
    """The words out of a candidate, or an error saying why there are none.

    A refusal comes back with a 200 and no candidate at all, which read as an
    empty transcript would look like a microphone that heard nothing.
    """
    candidates = data.get("candidates") or []
    if not candidates:
        reason = ((data.get("promptFeedback") or {}).get("blockReason")
                  or t("no reason given"))
        raise ApiError(t("Google returned no transcript ({reason}).",
                         reason=reason))
    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    return "".join(part.get("text") or "" for part in parts)


# Scribe answers with one entry per word and no phrases, so where one segment
# ends and the next begins is decided here. A boundary is a sentence ending, a
# pause long enough to be one, or a run that has gone on too long to be a
# subtitle cue anybody can read.
SCRIBE_PAUSE = 0.8
SCRIBE_MAX_SEGMENT = 8.0
SENTENCE_ENDINGS = (".", "!", "?", "…", ":")


def _scribe_segments(data):
    """[(start, end, text)] from Scribe's word list."""
    segments = []
    words = [word for word in (data.get("words") or [])
             if word.get("type") in ("word", "spacing")]
    start = end = None
    said = []
    for word in words:
        if word.get("type") == "spacing":
            if said:
                said.append(word.get("text") or " ")
            continue
        began = float(word.get("start") or 0.0)
        # What is behind, not the last thing appended: the spacing between two
        # words is an entry of its own, so the full stop that ended the last
        # one is never what said[-1] holds.
        behind = "".join(said).rstrip()
        if start is not None and (began - end >= SCRIBE_PAUSE
                                  or began - start >= SCRIBE_MAX_SEGMENT
                                  or behind.endswith(SENTENCE_ENDINGS)):
            segments.append((start, end, "".join(said).strip()))
            said, start = [], None
        if start is None:
            start, said = began, []
        said.append(word.get("text") or "")
        end = float(word.get("end") or began)
    if said:
        segments.append((start, end, "".join(said).strip()))
    return [row for row in segments if row[2]]


def _scribe_words(data):
    """Scribe's words in the shape speaker_cues reads: {"word", "start",
    "end", "speaker"}.

    The gap between two words is an entry of its own there, where whisper
    puts a leading space on the word, so two words with no gap between them
    were one word to it and are joined back into one.
    """
    out, spaced = [], True
    for entry in data.get("words") or []:
        kind = entry.get("type")
        if kind == "spacing":
            spaced = True
            continue
        if kind != "word":
            continue
        text = entry.get("text") or ""
        began = float(entry.get("start") or 0.0)
        until = float(entry.get("end") or began)
        if out and not spaced:
            out[-1]["word"] += text
            out[-1]["end"] = until
        else:
            out.append({"word": text, "start": began, "end": until,
                        "speaker": entry.get("speaker_id")})
        spaced = False
    return out


def _scribe_transcribe(target, audio_path, language, prompt, response_format,
                       timeout, aborter, extra=()):
    """Ask /speech-to-text, and hand back the shape the rest of this reads."""
    fields = [("model_id", target.model),
              # Its own default is to write "(laughter)" into the transcript,
              # which is not something to type into somebody's document.
              ("tag_audio_events", "false"),
              ("timestamps_granularity",
               "word" if response_format != "json" else "none")]
    if language and language != "auto":
        fields.append(("language_code", language))
    if target.keyterms and target.model in KEYTERM_MODELS:
        # The field once per term: measured on 2026-11-05, and how its own
        # SDK sends a list.
        fields.extend(("keyterms", term) for term in keyterms(prompt))
    fields.extend(extra)
    body, ctype = _multipart(fields, "file", audio_path)
    data = _request(
        f"{target.base_url.rstrip('/')}/speech-to-text", body,
        _headers(target.provider, target.api_key, ctype), timeout=timeout,
        aborter=aborter,
    )
    if response_format == "json":
        return {"text": data.get("text") or ""}
    return {"text": data.get("text") or "",
            "segments": [{"start": start, "end": end, "text": text}
                         for start, end, text in _scribe_segments(data)],
            "words": _scribe_words(data)}


def _transcribe_request(target, audio_path, language, prompt, response_format,
                        granularity=None, timeout=300, aborter=None, extra=()):
    """The two refusals every provider shares, then the request in its own
    shape: what its row says it is."""
    row = SPEECH[target.provider]
    if row.needs_key and not target.api_key:
        raise ApiError(t("{service} API key is empty. Add it in Settings.",
                         service=target.service))
    if response_format != "json" and not row.timestamps:
        raise ApiError(t(
            "{service} returns the words without timestamps, so meetings and "
            "subtitles need one of the other providers.",
            service=target.service))
    options = {"extra": extra} if extra else {}
    return row.request(target, audio_path, language, prompt, response_format,
                       granularity, timeout, aborter, **options)


def _multipart_transcribe(target, audio_path, language, prompt, response_format,
                          granularity, timeout, aborter, hint=True, extra=()):
    """/audio/transcriptions: the shape OpenAI set, and the one the others
    took up. `hint` is whether the prompt field is sent."""
    fields = [("model", target.model), ("response_format", response_format), *extra]
    if language and language != "auto":
        fields.append(("language", language))
    if prompt and hint:
        fields.append(("prompt", prompt))
    if granularity:
        values = (granularity,) if isinstance(granularity, str) else granularity
        fields.extend(("timestamp_granularities[]", value) for value in values)
    body, ctype = _multipart(fields, "file", audio_path)
    return _request(
        f"{target.base_url.rstrip('/')}/audio/transcriptions", body,
        _headers(target.provider, target.api_key, ctype), timeout=timeout,
        aborter=aborter,
    )


def _hosted_transcribe(target, audio_path, language, prompt, response_format,
                       granularity, timeout, aborter, hint=True, extra=()):
    """The multipart request to a service, its failure explained in the
    service's name."""
    try:
        return _multipart_transcribe(target, audio_path, language, prompt,
                                     response_format, granularity, timeout,
                                     aborter, hint, extra)
    except ApiError as exc:
        raise explain(exc, target.service, target.provider) from None


def custom_base(base_url, service):
    """A custom server's address, trimmed, refused unless it is HTTP(S).

    It is typed in by hand, so an empty one is a setting not filled in yet,
    and urllib would otherwise open a file:// or ftp:// address just as
    readily. Plaintext to another machine is refused further on, by the
    policy every request passes.

    Nothing but a server goes in it: no host means nowhere to send to, the
    paths are added after a query or a fragment where they would not be
    read as paths, and a user name and password are what the key is for -
    and are never quoted back in the refusal.
    """
    base = (base_url or "").strip()
    if not base:
        raise ApiError(t("{service} address is empty. Add it in Settings.",
                         service=service))
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ApiError(t("{service} address must start with http:// or https://.",
                         service=service))
    try:
        host = parsed.hostname
        parsed.port
    except ValueError:
        host = None
    if not host or "@" in parsed.netloc or "?" in base or "#" in base:
        raise ApiError(t("{service} address must be a plain server address, "
                         "like https://example.com/v1, with no user name, "
                         "password or query.", service=service))
    return base


def _custom_transcribe(target, audio_path, language, prompt, response_format,
                       granularity, timeout, aborter):
    """The multipart request to a server of one's own.

    Its model has no default to fall back on, and the servers seen so far
    answer a missing one with a 422 only once the whole recording is up, so
    an empty one is said before anything is sent. The server is one's own
    too, so a run that can be stopped - a file, a meeting - waits as long as
    one on this machine. A dictation cannot be cut off, and those queued
    behind it wait with it, so it keeps the timeout it was given.
    """
    target = target._replace(base_url=custom_base(target.base_url, target.service),
                             model=target.model.strip())
    if not target.model:
        raise ApiError(t("{service} model is empty. Pick one in Settings.",
                         service=target.service))
    if aborter is not None:
        timeout = max(timeout, LOCAL_TIMEOUT)
    return _hosted_transcribe(target, audio_path, language, prompt,
                              response_format, granularity, timeout, aborter)


def _local_transcribe(target, audio_path, language, prompt, response_format,
                      granularity, timeout, aborter):
    """The same request to the whisper.cpp server on this machine, which
    picks its own port and explains its own failures."""
    # The timeouts here are sized for a hosted API, where a slow answer is a
    # bill running. Locally the only thing being spent is time.
    timeout = max(timeout, LOCAL_TIMEOUT)
    # Held for the length of the request: an hour of meeting takes the
    # server a while, and the idle unload has to count that as the model
    # being used rather than as nobody wanting it.
    try:
        with ggml.whisper.busy(aborter=aborter,
                               settings=target.local_settings):
            target = target._replace(base_url=serving(ggml.whisper))
            return _multipart_transcribe(target, audio_path, language, prompt,
                                         response_format, granularity, timeout,
                                         aborter)
    except ApiError as exc:
        raise local_failure(target.service, ggml.whisper, exc) from None


def _google_request(target, audio_path, language, prompt, response_format,
                    granularity, timeout, aborter):
    return _google_transcribe(target, audio_path, language, prompt, timeout,
                              aborter)


def _scribe_request(target, audio_path, language, prompt, response_format,
                    granularity, timeout, aborter, extra=()):
    try:
        return _scribe_transcribe(target, audio_path, language, prompt,
                                  response_format, timeout, aborter, extra)
    except ApiError as exc:
        raise explain(exc, target.service) from None


# Whisper marks the start of a word with a leading space, so a piece of text
# that does not begin with one continues the word before it rather than starting
# a new one. Both helpers below turn on that.
def _continues_a_word(previous, following):
    return bool(previous) and not previous[-1:].isspace() and not following[:1].isspace()


def _local_text(text):
    """whisper.cpp's segments, joined back into the flowing line OpenAI returns.

    Its plain text puts one segment per line, and a segment boundary falls
    wherever the tokens fell, which in Turkish lands inside a word about as
    often as between two. Nothing takes the line break's place: whisper's own
    leading spaces are what separate the words, and a break inside "değ|iller"
    has nothing on either side of it worth keeping.
    """
    return "".join(text.split("\n"))


def _merge_word_splits(segments):
    """Fold a segment that begins mid-word into the one it continues.

    The hosted whisper-1 hands back segments cut on sentences; whisper.cpp cuts
    them on tokens, and a subtitle cue reading "değ" is not a cue. The times are
    joined along with the text, so the merged segment still covers the whole
    word.
    """
    merged = []
    for seg in segments:
        text = seg.get("text") or ""
        if merged and _continues_a_word(merged[-1]["text"], text):
            merged[-1]["text"] += text
            merged[-1]["end"] = seg.get("end") or merged[-1]["end"]
            continue
        merged.append({"text": text, "start": seg.get("start") or 0.0,
                       "end": seg.get("end") or 0.0})
    return merged


# A cue built here is one a reader has time for: about two lines of subtitle,
# and no longer on screen than a sentence takes to say. Neither is a hard rule
# for a sentence that ends early, only the point past which one is broken.
MAX_CUE_SECONDS = 7.0
MAX_CUE_CHARS = 84
# The other end of it: a cue nobody can read because it was gone before they
# looked. A full stop this early in a cue is not the end of anything worth
# breaking on, which is what "1." and "Dr." are, and a cue that ends up short
# anyway is held on screen until the next one needs the space.
MIN_CUE_SECONDS = 1.2
# No whisper segment is longer than the window it was heard in, so a segment
# that runs past this came from a model that is not marking segments at all.
WHISPER_WINDOW = 30.0
SENTENCE_END = ".!?…"


def _too_coarse(segments):
    """Whether these segments are too long to be cues, or are not there at all.

    Not every model behind /audio/transcriptions marks segments the way whisper
    does. Some fill the field with one entry per paragraph, or with a single one
    covering the whole file, which turns a fourteen minute video into three
    subtitles. Word times are what those models do give, and cues built from
    them are better than what the segments would have been.
    """
    if not segments:
        return True
    return any(float(seg.get("end") or 0.0) - float(seg.get("start") or 0.0)
               > WHISPER_WINDOW for seg in segments)


def cues_from_words(words):
    """[(start, end, text)] cut out of word times, where segments were no use.

    A cue ends where a sentence does, and failing that wherever it has grown too
    long to read or too long to leave up. Nothing is ever cut between two words:
    the times that arrive are per word, and so are the ones that leave.
    """
    cues = []
    start = end = 0.0
    current = []

    def flush():
        nonlocal current
        if current:
            cues.append((start, max(end, start), " ".join(current)))
            current = []

    for word in words:
        text = (word.get("word") or "").strip()
        if not text:
            continue
        at = float(word.get("start") or 0.0)
        until = float(word.get("end") or at)
        if current:
            grown = len(" ".join(current)) + 1 + len(text)
            if grown > MAX_CUE_CHARS or until - start > MAX_CUE_SECONDS:
                flush()
        if not current:
            start = at
        current.append(text)
        end = until
        # A sentence can end inside the punctuation that closes a quote. What
        # is too short to have been a sentence is a list marker or a shortened
        # word, and the cue goes on rather than ending on it.
        if (end - start >= MIN_CUE_SECONDS
                and text.rstrip("\"')]»”’").endswith(tuple(SENTENCE_END))):
            flush()
    flush()
    return _held(cues)


def _held(cues):
    """Keep a cue that is still too short on screen, without covering the next.

    A one word sentence is a fifth of a second of audio and so a fifth of a
    second of subtitle, which is a flicker. It stays up until the cue after it
    starts, or for as long as it takes to read, whichever comes first.
    """
    out = []
    for index, (start, end, text) in enumerate(cues):
        if end - start < MIN_CUE_SECONDS:
            room = start + MIN_CUE_SECONDS
            if index + 1 < len(cues):
                room = min(room, cues[index + 1][0])
            end = max(end, room)
        out.append((start, end, text))
    return out


def transcribe(target, audio_path, language="", prompt="", timeout=300, aborter=None):
    data = _transcribe_request(
        target, audio_path, language, prompt, "json", timeout=timeout, aborter=aborter
    )
    text = SPEECH[target.provider].text(data.get("text") or "").strip()
    if not text:
        raise EmptyTranscript(t("Transcript came back empty."))
    return text


def transcribe_segments(target, audio_path, language="", prompt="", timeout=300,
                        aborter=None):
    """[(start_seconds, end_seconds, text)] using whisper-1's verbose response."""
    target = target._replace(model=timestamp_model(target.provider, target.model,
                                                   target.file_model))
    # The optional OpenRouter file model may report only word times. Keep the
    # existing provider requests unchanged and ask for both only on this path.
    words = (target.provider == "openrouter" and target.file_model
             and target.file_model != OPENROUTER_FILE_MODEL)
    try:
        data = _transcribe_request(
            target, audio_path, language, prompt, "verbose_json",
            granularity=("segment", "word") if words else "segment",
            timeout=timeout, aborter=aborter)
    except ApiError as exc:
        if not words or exc.status != 400:
            raise
        data = _transcribe_request(
            target, audio_path, language, prompt, "verbose_json",
            granularity="segment", timeout=timeout, aborter=aborter)
    row = SPEECH[target.provider]
    segments = row.segments(data.get("segments") or [])
    if words and _too_coarse(segments):
        cues = cues_from_words(data.get("words") or [])
        if cues:
            return cues
    out = []
    for seg in segments:
        text = (seg.get("text") or "").strip()
        if text:
            start = float(seg.get("start") or 0.0)
            end = float(seg.get("end") or 0.0)
            out.append((start, max(end, start), text))
    if not out:
        text = row.text(data.get("text") or "").strip()
        if not text:
            raise EmptyTranscript(t("Transcript came back empty."))
        out = [(0.0, 0.0, text)]
    return out


def transcribe_speakers(target, audio_path, language="", prompt="", timeout=300,
                        aborter=None, num_speakers=0):
    """[(start, end, text, speaker)] from a model that labels who is talking.

    `speaker` is the model's own label as a string ("0", "A"), or None where it
    gave none. Labels only mean something within one request: the same person
    can be "0" in one chunk and "1" in the next, which the caller sorts out.
    `num_speakers` is the most voices there can be, where that is known; Scribe
    is told it, and the others decide for themselves.
    """
    model = diarize_model(target)
    if not model:
        raise ApiError(t("{model} cannot tell speakers apart.", model=target.model))
    target = target._replace(model=model)
    if target.provider == "openai":
        # This one takes no prompt and no granularity, and answers in a format
        # of its own. Anything past thirty seconds has to name a chunking
        # strategy or the request is refused.
        data = _transcribe_request(target, audio_path, language, "", "diarized_json",
                                   timeout=timeout, aborter=aborter,
                                   extra=(("chunking_strategy", "auto"),))
    elif target.provider == "elevenlabs":
        extra = [("diarize", "true")]
        if num_speakers:
            extra.append(("num_speakers", min(int(num_speakers), SCRIBE_MAX_SPEAKERS)))
        data = _transcribe_request(target, audio_path, language, prompt, "verbose_json",
                                   timeout=timeout, aborter=aborter, extra=tuple(extra))
    else:
        options = json.dumps({"options": OPENROUTER_DIARIZE[model]})
        data = _transcribe_request(target, audio_path, language, prompt, "verbose_json",
                                   granularity=("segment", "word"), timeout=timeout,
                                   aborter=aborter, extra=(("provider", options),))
    out = speaker_cues(data)
    if not out:
        text = (data.get("text") or "").strip()
        if not text:
            raise EmptyTranscript(t("Transcript came back empty."))
        out = [(0.0, 0.0, text, None)]
    return out


def _label(value):
    return None if value is None else str(value)


def speaker_cues(data):
    """Cues out of a diarized answer, never one that runs across two speakers.

    Word times are the better source where they carry the label: a segment from
    a diarizing model can be a whole two minute monologue, which is no
    subtitle. Each speaker's run of words is cut into cues on its own, so a cue
    never starts with one voice and ends with the other.
    """
    words = [w for w in data.get("words") or [] if (w.get("word") or "").strip()]
    if words and any(w.get("speaker") is not None for w in words):
        cues, run = [], []
        for word in words + [None]:
            if run and (word is None or _label(word.get("speaker")) != run[0][0]):
                cues += [(start, end, text, run[0][0])
                         for start, end, text in cues_from_words([w for _, w in run])]
                run = []
            if word is not None:
                run.append((_label(word.get("speaker")), word))
        # A short cue is held on screen until the next one in its run, but the
        # other voice's answer is in another run and may come sooner.
        return [(start, min(end, cues[i + 1][0]) if i + 1 < len(cues)
                 and start < cues[i + 1][0] else end, text, who)
                for i, (start, end, text, who) in enumerate(cues)]
    out = []
    for seg in data.get("segments") or []:
        text = (seg.get("text") or "").strip()
        if text:
            start = float(seg.get("start") or 0.0)
            end = float(seg.get("end") or 0.0)
            out.append((start, max(end, start), text, _label(seg.get("speaker"))))
    return out


def _thinking(payload, provider, reasoning):
    """Ask for as much thinking as this provider understands, or for none.

    An empty level means "whatever the model does on its own", so nothing is
    sent. The two mean opposite things by that, which is why the setting is kept
    per provider: OpenRouter's cleanup models answer straight away, while a local
    model that was trained to think will think, and cleanup is punctuation rather
    than a job worth thinking about.
    """
    if not reasoning:
        return
    if provider == "local-llm":
        # What llama.cpp passes to the chat template. The models that think read
        # it; the ones that do not ignore it.
        payload["chat_template_kwargs"] = {"enable_thinking": reasoning != "none"}
    elif reasoning != "none":
        # The thinking itself is never shown, so ask for it to be left out.
        payload["reasoning"] = {"effort": reasoning, "exclude": True}


# How many tokens of thinking a local model is given, by rung of the effort
# ladder. llama.cpp counts the thinking towards max_tokens along with the
# answer it precedes, so a ceiling sized for the answer alone leaves a model
# that thinks nothing to answer with. The rungs double, starting where a small
# model lands when it barely thinks at all: cleanup is punctuation, and locally
# every one of these tokens is also a second of somebody standing in front of
# the screen, so the low rungs are the ones meant to be used.
THINKING_ROOM = {
    "minimal": 256, "low": 512, "medium": 1024,
    "high": 2048, "xhigh": 4096, "max": 8192,
}
# An empty level is the model's own default, and a model trained to think will.
DEFAULT_THINKING_ROOM = THINKING_ROOM["medium"]


def local_ceiling(text, reasoning="", context=0, prompt=""):
    """How much of a reply is worth waiting for from a model on this machine.

    Cleanup gives back what it was given, near enough, so a reply several times
    the length of the transcript is a model that has lost the thread rather than
    one doing the job. A small one will happily repeat the transcript until the
    context is full, and every one of those tokens is a second of somebody
    waiting. A hosted model is left alone: there the same runaway is rare, and
    a ceiling would cut the minutes short instead.

    The answer's share is the transcript's length in characters spent as a
    budget in tokens, so what it really allows is two to four times the
    transcript depending on how well the language tokenises. Thinking is added
    on top of that share rather than taken out of it: sharing one budget is
    what makes turning thinking up quietly cost the answer, and on a short
    dictation the 512 floor is the whole budget, so the answer is what goes
    missing first.

    `context` is what the server was started with, and the whole of it is the
    real limit whatever is asked for here: a ceiling above it is not a ceiling,
    because the runaway it exists to stop would run to the end of the context
    instead. So the ceiling is held below what the prompt leaves. Two
    characters to the token is under any tokeniser's rate for natural
    language, Turkish included, which makes the reserve an over-estimate rather
    than a promise of room that is not there.
    """
    answer = max(512, len(text))
    if reasoning != "none":
        answer += THINKING_ROOM.get(reasoning, DEFAULT_THINKING_ROOM)
    context = int(context or 0)
    if not context:
        return answer
    return max(256, min(answer, context - (len(prompt) + len(text)) // 2))


def fence(text):
    """The boundary every cleanup request puts around a transcript.

    The closing tag carries a nonce picked per call, because what is inside
    is speech and speech picks up more than the speaker: the far side of a
    meeting, a screen playing behind them. A fixed tag could be said out
    loud, and whatever came after it would land outside the fence, addressed
    to the model as an instruction; a tag nobody can predict closes the
    fence and nothing else does.
    """
    nonce = secrets.token_hex(8)
    return f"<transcript-{nonce}>\n{text}\n</transcript-{nonce}>"


def _google_cleanup(text, api_key, model, system_prompt, timeout, aborter,
                    service, base_url):
    """generateContent, asked to rewrite a transcript rather than to write
    one down: the same request the speech side makes, in its text shape."""
    body = json.dumps({
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [
            {"text": fence(text)},
        ]}],
        # Not a job that wants invention, wherever it runs.
        "generationConfig": {"temperature": 0},
    }).encode("utf-8")
    url = f"{base_url.rstrip('/')}/models/{model}:generateContent"
    try:
        data = _request(url, body,
                        _headers("google", api_key, "application/json"),
                        timeout=timeout, aborter=aborter)
    except ApiError as exc:
        raise explain(exc, service) from None
    try:
        content = _google_text(data).strip()
    except ApiError:
        # No candidate at all: a refusal with a 200 on the front of it,
        # which read as an empty answer would look like a model that
        # cleaned the transcript up to nothing.
        reason = ((data.get("promptFeedback") or {}).get("blockReason")
                  or t("no reason given"))
        raise ApiError(t("{service} answered with nothing ({reason}).",
                         service=service, reason=reason)) from None
    if not content:
        raise ApiError(t("The cleanup model returned an empty reply."))
    return content


def cleanup(text, api_key, model, system_prompt, reasoning="",
            base_url=None, timeout=180, provider="openrouter",
            service="OpenRouter", aborter=None, context=0):
    if not api_key and provider != "local-llm":
        raise ApiError(t("{service} API key is empty. Add it in Settings.",
                         service=service))
    if provider == "google":
        # The Gemini API is not OpenAI-shaped. `reasoning` is dropped here:
        # v1 has no stable public knob for thinking, and guessing at a
        # parameter name would send the setting nowhere.
        return _google_cleanup(text, api_key, model, system_prompt, timeout,
                               aborter, service, base_url or GOOGLE_URL)
    base_url = base_url or OPENROUTER_URL
    if provider == "zai":
        # The coding plan's endpoint speaks the same shape OpenRouter does,
        # so the request below is the request, on the base the caller
        # chose. `reasoning` is dropped here: the effort knob is
        # OpenRouter's own extension, and this endpoint was never asked
        # for it.
        reasoning = ""
    payload = {
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": fence(text)},
        ],
    }
    if provider == "local-llm":
        payload["max_tokens"] = local_ceiling(text, reasoning, context,
                                              system_prompt)
    _thinking(payload, provider, reasoning)
    try:
        data = _request(
            f"{base_url.rstrip('/')}/chat/completions",
            json.dumps(payload).encode("utf-8"),
            _headers(provider, api_key, "application/json"),
            timeout=timeout, aborter=aborter,
        )
    except ApiError as exc:
        raise explain(exc, service) from None
    choices = data.get("choices") or []
    if not choices:
        raise ApiError(_extract_error(json.dumps(data)))
    message = choices[0].get("message") or {}
    content = (message.get("content") or "").strip()
    if not content:
        # A thinking model can spend the whole reply on the thinking and leave
        # nothing to paste. Worth naming, because the fix is a setting rather
        # than a retry: cleanup is not a job that wants thinking.
        if message.get("reasoning_content") or message.get("reasoning"):
            raise ApiError(t("The cleanup model spent its whole reply on "
                             "thinking. Set Thinking to \u201cOff\u201d."))
        raise ApiError(t("The cleanup model returned an empty reply."))
    return content


def chat(messages, api_key, model, system_prompt, reasoning="",
         base_url=OPENROUTER_URL, timeout=180):
    """A conversation, rather than one transcript rewritten.

    The messages are the whole history and come back unchanged; the caller keeps
    them, because there is no session on OpenRouter's side to resume.
    """
    if not api_key:
        raise ApiError(t("{service} API key is empty. Add it in Settings.",
                         service="OpenRouter"))
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system_prompt}] + list(messages),
    }
    if reasoning:
        payload["reasoning"] = {"effort": reasoning, "exclude": True}
    try:
        data = _request(
            f"{base_url.rstrip('/')}/chat/completions",
            json.dumps(payload).encode("utf-8"),
            _headers("openrouter", api_key, "application/json"),
            timeout=timeout,
        )
    except ApiError as exc:
        raise explain(exc, "OpenRouter") from None
    choices = data.get("choices") or []
    if not choices:
        raise ApiError(_extract_error(json.dumps(data)))
    content = ((choices[0].get("message") or {}).get("content") or "").strip()
    if not content:
        raise ApiError(t("The model returned an empty reply."))
    return content


def _get_json(url, headers, timeout=20):
    _guard_transport(url)
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", "replace")
        except (OSError, http.client.HTTPException) as read_exc:
            raise ApiError(t("HTTP {code}: Could not read the error response: {error}",
                             code=exc.code, error=read_exc), exc.code) from read_exc
        raise ApiError(f"HTTP {exc.code}: {_extract_error(body)}", exc.code) from exc
    except (OSError, http.client.HTTPException) as exc:
        raise ApiError(t("Could not connect: {reason}",
                         reason=getattr(exc, "reason", exc)), retryable=True) from exc
    except ValueError as exc:
        raise ApiError(t("Could not parse the response: {error}", error=exc)) from exc


def openrouter_key_status(api_key, base_url=OPENROUTER_URL):
    """Check the key against OpenRouter's own /key endpoint.

    Only a 401 or a 403 is a verdict on the key. Anything else - a network
    that is down, a rate limit - says nothing about the key either way, so
    it is reported as the endpoint being unavailable rather than as a key
    that works or a key that is broken.
    """
    if not api_key:
        raise ApiError(t("{service} API key is empty. Add it in Settings.",
                         service="OpenRouter"))
    try:
        data = _get_json(f"{base_url.rstrip('/')}/key",
                         {"Authorization": f"Bearer {api_key}", "User-Agent": USER_AGENT})
    except ApiError as exc:
        if exc.status in (401, 403):
            raise explain(exc, "OpenRouter") from None
        return t("The key endpoint is unavailable ({error}), so the key was "
                 "not checked.", error=exc)
    info = data.get("data") or {}
    limit, usage = info.get("limit"), info.get("usage")
    if limit is None:
        return t("Key works, no spending limit set.")
    return t("Key works. Used {usage} of {limit}.",
             usage=round(float(usage or 0), 3), limit=round(float(limit), 3))


def _models_key_status(url, headers, service, list_key):
    """Check a key against a model list, claiming no more than the list said.

    A 401 or a 403 is a verdict on the key. Anything else - a network that
    is down, a rate limit, the 404 of an endpoint with no list at all -
    says nothing about the key either way, so it is reported as the list
    being unavailable rather than as a key that works or a key that is
    broken. Calling a working key broken is worse than not checking at all.
    """
    try:
        data = _get_json(url, headers)
        rows = _model_catalog(data, list_key, "name" if list_key == "models" else "id")
    except ApiError as exc:
        if exc.status in (401, 403):
            raise explain(exc, service) from None
        return t("The model list is unavailable ({error}), so the key was "
                 "not checked.", error=exc)
    return t("Key works. {count} models visible.",
             count=len(rows))


def google_key_status(api_key, base_url=GOOGLE_URL):
    """Check the key by asking Google what it is allowed to see.

    The key goes in the header rather than the query string it also accepts:
    a URL is written down in logs and in histories, and a header is not.
    Only a 401 or a 403 says the key is refused; anything else is the list
    being unavailable, and the key unchecked.
    """
    if not api_key:
        raise ApiError(t("{service} API key is empty. Add it in Settings.",
                         service="Google AI Studio"))
    return _models_key_status(f"{base_url.rstrip('/')}/models",
                              {"x-goog-api-key": api_key,
                               "User-Agent": USER_AGENT},
                              "Google AI Studio", "models")


# What the model box falls back to when Google's list cannot be read: the
# two a Google key can always clean a transcript up with, smallest first.
GEMINI_MODELS = ("gemini-3.5-flash-lite", "gemini-3.5-flash")


def google_models(api_key, base_url=GOOGLE_URL):
    """Model ids that can answer a prompt, without the "models/" Google
    prefixes them with: what goes in the box is what goes in the URL.

    Only the gemini models are kept, because they are the ones that take
    text and answer it; the same list carries models doing other jobs, and
    one of those in the box is a failure waiting to be picked. When the list
    cannot be read, or comes back with nothing on it, GEMINI_MODELS stands
    in rather than an empty box nobody can choose from.
    """
    if not api_key:
        raise ApiError(t("{service} API key is empty. Add it in Settings.",
                         service="Google AI Studio"))
    try:
        data = _get_json(f"{base_url.rstrip('/')}/models",
                         {"x-goog-api-key": api_key, "User-Agent": USER_AGENT})
        rows = _model_catalog(data, "models", "name")
        for model in rows:
            _catalog_strings(model, "supportedGenerationMethods")
    except ApiError:
        return list(GEMINI_MODELS)
    names = []
    for model in rows:
        if "generateContent" not in (model.get("supportedGenerationMethods") or []):
            continue
        name = (model.get("name") or "").split("/")[-1]
        if "gemini" in name:
            names.append(name)
    return sorted(names) or list(GEMINI_MODELS)


# What the model box falls back to when the list cannot be read: the GLM
# models a coding plan key can always clean a transcript up with.
ZAI_MODELS = ("glm-4.6", "glm-4.5-air", "glm-4.5-flash")


def zai_models(api_key, base_url=ZAI_URL):
    """The GLM model ids off the endpoint's own list, without the
    "models/" prefix some endpoints put on them.

    Only the GLM models are kept, because they are the ones a coding plan
    key runs; the same list can carry other vendors' models, and one of
    those in the box is a failure waiting to be picked. When the list
    cannot be read, or comes back with nothing on it, ZAI_MODELS stands in
    rather than an empty box nobody can choose from.
    """
    if not api_key:
        raise ApiError(t("{service} API key is empty. Add it in Settings.",
                         service="Z.ai"))
    try:
        data = _get_json(f"{base_url.rstrip('/')}/models",
                         {"Authorization": f"Bearer {api_key}",
                          "User-Agent": USER_AGENT})
        rows = _model_catalog(data)
    except ApiError:
        return list(ZAI_MODELS)
    names = []
    for model in rows:
        name = (model.get("id") or "").split("/")[-1]
        if "glm" in name:
            names.append(name)
    return sorted(names) or list(ZAI_MODELS)


def zai_key_status(api_key, base_url=ZAI_URL):
    """Check the key against the model list, claiming no more than it said.

    A 401 or a 403 is a verdict on the key. Anything else - including the
    404 of an endpoint with no list at all - says nothing about the key
    either way, so it is reported as the list being unavailable rather
    than as a key that works.
    """
    if not api_key:
        raise ApiError(t("{service} API key is empty. Add it in Settings.",
                         service="Z.ai"))
    return _models_key_status(f"{base_url.rstrip('/')}/models",
                              {"Authorization": f"Bearer {api_key}",
                               "User-Agent": USER_AGENT},
                              "Z.ai", "data")


# The Scribe models, newest first. Asked for rather than fetched: the
# /models endpoint there lists the voices and the text-to-speech models, and
# none of them transcribes anything.
ELEVENLABS_MODELS = ("scribe_v3", "scribe_v2", "scribe_v1")


def elevenlabs_models(api_key="", base_url=ELEVENLABS_URL):
    """What can transcribe. The key is not needed to say so."""
    return list(ELEVENLABS_MODELS)


# A tenth of a second of silence: their stated minimum, and what the key check
# sends. Sixteen-bit mono at 16 kHz, which is what everything else here records.
SCRIBE_PROBE_SECONDS = 0.1


def _silence(seconds=SCRIBE_PROBE_SECONDS, rate=16000):
    """A WAV of nothing, as bytes, for asking whether a key is taken."""
    frames = b"\0\0" * int(rate * seconds)
    body = io.BytesIO()
    with contextlib.closing(wave.open(body, "wb")) as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(frames)
    return body.getvalue()


def elevenlabs_key_status(api_key, base_url=ELEVENLABS_URL):
    """Check the key by transcribing with it.

    Not by reading the account behind it, which is what this used to do. A key
    there carries a scope per endpoint, and one made for transcription need not
    be allowed to read anything else: measured against a real one, /v1/user
    answered 401 "the API key you used is missing the permission" while
    speech-to-text worked perfectly. Asking the wrong endpoint calls a working
    key broken, which is worse than not checking at all.

    It is billed by the hour, so what is sent is a tenth of a second - about
    six millionths of a dollar. Silence comes back as an empty transcript,
    which is the expected answer and not a failure: the question is whether
    the key was taken.
    """
    if not api_key:
        raise ApiError(t("{service} API key is empty. Add it in Settings.",
                         service="ElevenLabs"))
    fields = [("model_id", ELEVENLABS_MODELS[0]),
              ("timestamps_granularity", "none")]
    body, ctype = _multipart_bytes(fields, "file", "probe.wav", _silence())
    try:
        _request(f"{base_url.rstrip('/')}/speech-to-text", body,
                 _headers("elevenlabs", api_key, ctype), timeout=60)
    except ApiError as exc:
        raise explain(exc, "ElevenLabs") from None
    return t("connection works, and the key may transcribe")


def _model_catalog(payload, field="data", identity="id"):
    """Reject malformed catalogs before the UI tries to read their rows."""
    if not isinstance(payload, dict) or not isinstance(payload.get(field), list):
        raise ApiError(t("The provider returned an invalid model catalog."))
    rows = payload[field]
    if any(not isinstance(row, dict)
           or not isinstance(row.get(identity, ""), str) for row in rows):
        raise ApiError(t("The provider returned an invalid model catalog."))
    return rows


def _catalog_strings(row, field):
    values = row.get(field)
    if values is None:
        return []
    if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
        raise ApiError(t("The provider returned an invalid model catalog."))
    return values


def openrouter_models(api_key="", transcription=False,
                      base_url=OPENROUTER_URL):
    """Model ids available on OpenRouter (no key required).

    `transcription` narrows the list to the speech-to-text models, the only ones
    /audio/transcriptions accepts. The filter is applied again on the result,
    because a query parameter the API stops honouring would otherwise quietly
    hand back all several hundred models.
    """
    url = f"{base_url.rstrip('/')}/models"
    if transcription:
        url += "?output_modalities=transcription"
    headers = {"User-Agent": USER_AGENT}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    models = _model_catalog(_get_json(url, headers))
    if transcription:
        audio = []
        for model in models:
            architecture = model.get("architecture")
            if architecture is None:
                architecture = {}
            if not isinstance(architecture, dict):
                raise ApiError(t("The provider returned an invalid model catalog."))
            if "transcription" in _catalog_strings(architecture, "output_modalities"):
                audio.append(model)
        models = audio
    return sorted(m["id"] for m in models if m.get("id"))


def openai_models(api_key, base_url=OPENAI_URL, service="OpenAI"):
    """The audio models of anything that speaks OpenAI's /models, Groq included.

    `service` is only the name an error is written in, so a Groq key that is
    refused says Groq rather than OpenAI.
    """
    if not api_key:
        raise ApiError(t("{service} API key is empty. Add it in Settings.",
                         service=service))
    try:
        data = _get_json(
            f"{base_url.rstrip('/')}/models",
            {"Authorization": f"Bearer {api_key}", "User-Agent": USER_AGENT},
        )
    except ApiError as exc:
        raise explain(exc, service) from None
    ids = [m["id"] for m in _model_catalog(data) if m.get("id")]
    audio = [i for i in ids if "transcribe" in i or "whisper" in i]
    return sorted(audio or ids)


# --- asking a provider whatever it answers to -----------------------------
#
# Three of the four speak OpenAI's /models. Google has an API of its own and
# takes its key in a header of its own name, and OpenRouter needs no key for a
# list and reports credit rather than a model count. Which is which lives here
# rather than in the settings window and the command line each: the command
# line was never told about Google, so it sent a bearer token to an API that
# does not take one and called a working key broken.

def models_for(provider, api_key, base_url, service, transcription=False):
    """Model ids a hosted provider offers, asked for the way its row says."""
    return SPEECH[provider].models(api_key, base_url, service, transcription)


def key_status(provider, api_key, base_url, service):
    """What is true about a hosted provider's key, in one line."""
    return SPEECH[provider].status(api_key, base_url, service)


def _openai_key_status(api_key, base_url, service):
    count = len(openai_models(api_key, base_url, service))
    return t("connection works, {count} models visible", count=count)


def custom_models(api_key, base_url, service):
    """What a server of one's own lists, the key sent only when there is one.

    A server that marks each model with its task - Speaches does - is taken
    at its word, and its voices are left out. One that does not lists what
    somebody put there by hand, so all of it is offered. One with no list at
    all - whisper.cpp's server answers /models with a 404 - offers none,
    which says nothing against the server: the model is typed in.
    """
    base = custom_base(base_url, service).rstrip("/")
    try:
        data = _get_json(f"{base}/models", _headers("custom", api_key))
    except ApiError as exc:
        if exc.status == 404:
            return []
        raise explain(exc, service, "custom") from None
    models = [m for m in _model_catalog(data) if m.get("id")]
    if any("task" in m for m in models):
        models = [m for m in models
                  if m.get("task") == "automatic-speech-recognition"]
    # Without tasks a gateway lists its chat models too: the ones named for
    # speech come first, where they are found at a glance.
    return sorted((m["id"] for m in models),
                  key=lambda i: (not re.search("whisper|transcribe", i, re.I), i))


def _custom_key_status(api_key, base_url, service):
    count = len(custom_models(api_key, base_url, service))
    if not count:
        return t("the server answered but does not list its models here; "
                 "type the model name (most addresses end in /v1)")
    return t("connection works, {count} models visible", count=count)


# --- the providers, one row each ---------------------------------------------
#
# Everything speech to text branches on per provider, in one place. What used
# to be an `if provider == ...` in seven functions is a row here, and a sixth
# provider is a sixth row beside its settings in config.TRANSCRIBERS; the
# tests hold the two tables against each other.
#
#   needs_key        whether an empty key is a refusal before any request
#   timestamps       whether it can say when each phrase was said
#   upload_limit     how many bytes of audio one request may carry
#   timestamp_model  the model that gives the times, given the one chosen
#   key_header       the header the key travels in; "" for a bearer token
#   extra_headers    what else every request to it carries
#   request          the request itself, in the shape it reads
#   text, segments   what its answer needs done to it before it is read
#   models, status   the model list and the key check, the way it offers them
#   whole            whether a meeting channel or a file goes up in one request
#   speakers         whether it tells the voices apart (transcribe_speakers)
#   keyterms         whether it takes the glossary as a list of terms
Speech = collections.namedtuple(
    "Speech", "needs_key timestamps upload_limit timestamp_model key_header "
              "extra_headers request text segments models status "
              "whole speakers keyterms",
    defaults=[False, False, False])


def _as_is(value):
    return value


def _openai_models(api_key, base_url, service, transcription):
    return openai_models(api_key, base_url, service)


SPEECH = {
    "openai": Speech(
        needs_key=True, timestamps=True, upload_limit=MULTIPART_UPLOAD_LIMIT,
        timestamp_model=lambda selected: "whisper-1",
        key_header="", extra_headers={},
        request=_hosted_transcribe, text=_as_is, segments=_as_is,
        models=_openai_models, status=_openai_key_status),
    "groq": Speech(
        needs_key=True, timestamps=True, upload_limit=MULTIPART_UPLOAD_LIMIT,
        timestamp_model=lambda selected: selected or "whisper-large-v3-turbo",
        key_header="", extra_headers={},
        request=_hosted_transcribe, text=_as_is, segments=_as_is,
        models=_openai_models, status=_openai_key_status),
    "openrouter": Speech(
        needs_key=True, timestamps=True, upload_limit=MULTIPART_UPLOAD_LIMIT,
        timestamp_model=lambda selected: "openai/whisper-1",
        # What OpenRouter attributes the calls to on its app leaderboard.
        key_header="", extra_headers={"HTTP-Referer": APP_URL, "X-Title": "Dikte"},
        # It takes the hint field and throws it away, so it is spared the
        # bytes; the same words still reach the cleanup model as a glossary.
        request=functools.partial(_hosted_transcribe, hint=False),
        text=_as_is, segments=_as_is,
        # No key is needed for the list, and the key reports credit rather
        # than a model count: it is the one that also pays for cleanup.
        models=lambda api_key, base_url, service, transcription:
            openrouter_models(api_key, transcription=transcription,
                              base_url=base_url),
        status=lambda api_key, base_url, service:
            openrouter_key_status(api_key, base_url=base_url)),
    "google": Speech(
        # A chat model told to transcribe: the words and nothing else, and the
        # audio goes into the JSON as base64, a third larger than it is.
        needs_key=True, timestamps=False, upload_limit=GOOGLE_UPLOAD_LIMIT,
        timestamp_model=_as_is,
        # Its own header and not a bearer token: sending one as well would
        # put the key somewhere it was never asked for.
        key_header="x-goog-api-key", extra_headers={},
        request=_google_request, text=_as_is, segments=_as_is,
        models=lambda api_key, base_url, service, transcription:
            google_models(api_key, base_url),
        status=lambda api_key, base_url, service: google_key_status(api_key, base_url)),
    "elevenlabs": Speech(
        needs_key=True, timestamps=True, upload_limit=SCRIBE_UPLOAD_LIMIT,
        timestamp_model=lambda selected: selected or ELEVENLABS_MODELS[0],
        # Its own header, like Google's.
        key_header="xi-api-key", extra_headers={},
        request=_scribe_request, text=_as_is, segments=_as_is,
        models=lambda api_key, base_url, service, transcription:
            elevenlabs_models(api_key, base_url),
        status=lambda api_key, base_url, service:
            elevenlabs_key_status(api_key, base_url),
        # No duration cap, a 5 GB file, the voices told apart and a list of
        # terms to listen for.
        whole=True, speakers=True, keyterms=True),
    "local": Speech(
        needs_key=False, timestamps=True, upload_limit=MULTIPART_UPLOAD_LIMIT,
        timestamp_model=lambda selected: selected or "whisper-large-v3-turbo",
        key_header="", extra_headers={},
        # whisper.cpp puts one segment per line and splits words across
        # segments; both are put back the way OpenAI would have answered.
        request=_local_transcribe, text=_local_text, segments=_merge_word_splits,
        # Nothing asks this machine for either: the command line and the
        # window offer the hosted providers alone. Asked anyway, it answers
        # as it always did, with the OpenAI-shaped reader's connection error.
        models=_openai_models, status=_openai_key_status),
    "custom": Speech(
        # Whatever answers OpenAI's audio endpoint at an address typed in by
        # hand. A key it may do without, and the times come from the model
        # chosen: there is no telling what else it serves.
        needs_key=False, timestamps=True, upload_limit=MULTIPART_UPLOAD_LIMIT,
        timestamp_model=_as_is,
        key_header="", extra_headers={},
        request=_custom_transcribe, text=_as_is, segments=_as_is,
        models=lambda api_key, base_url, service, transcription:
            custom_models(api_key, base_url, service),
        status=_custom_key_status),
}
