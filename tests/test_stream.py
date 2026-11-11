"""Transcribing as the words are spoken, over ElevenLabs' realtime socket.

The endpoint is stood in for by a WebSocket server on this machine, so the
tests say what is sent down the wire and what is made of what comes back:
the partial text as it arrives, the committed sentences as the transcript,
and every way the socket can fail into the recording that was kept anyway.
"""

import base64
import json
import unittest
from unittest import mock
from urllib.parse import parse_qs

from PyQt6.QtCore import QElapsedTimer, QTimer
from PyQt6.QtNetwork import QHostAddress
from PyQt6.QtWebSockets import QWebSocketServer
from PyQt6.QtWidgets import QApplication

import stream

_app = QApplication.instance() or QApplication([])

CHUNK = bytes(range(256)) * 4   # 1024 bytes of "PCM", recognisable on the way back


def spin(until, timeout_ms=3000):
    """Run the event loop until `until()` holds, or the time is up."""
    app = QApplication.instance() or QApplication([])
    clock = QElapsedTimer()
    clock.start()
    while not until() and clock.elapsed() < timeout_ms:
        app.processEvents()
    return until()


class FakeScribe:
    """ElevenLabs' realtime endpoint, on this machine.

    Keeps every message it was sent, and answers the way the test tells it
    to: `on_message(fake, socket, message)` is called for each, and
    `say(socket, payload)` sends a reply.
    """

    def __init__(self):
        self.server = QWebSocketServer("scribe", QWebSocketServer.SslMode.NonSecureMode)
        assert self.server.listen(QHostAddress.SpecialAddress.LocalHost, 0)
        self.server.newConnection.connect(self._accept)
        self.sockets = []
        self.requests = []
        self.messages = []
        self.on_message = None

    @property
    def url(self):
        return f"ws://127.0.0.1:{self.server.serverPort()}"

    @property
    def chunks(self):
        return [m for m in self.messages if m.get("message_type") == "input_audio_chunk"]

    def _accept(self):
        socket = self.server.nextPendingConnection()
        self.sockets.append(socket)
        self.requests.append(socket.request())
        socket.textMessageReceived.connect(
            lambda text, socket=socket: self._got(socket, text))
        self.say(socket, {"message_type": "session_started", "session_id": "s-1"})

    def _got(self, socket, text):
        message = json.loads(text)
        self.messages.append(message)
        if self.on_message:
            self.on_message(self, socket, message)

    def say(self, socket, payload):
        socket.sendTextMessage(json.dumps(payload))

    def close(self):
        for socket in self.sockets:
            socket.close()
        self.server.close()


class Live(unittest.TestCase):
    def setUp(self):
        QApplication.instance() or QApplication([])
        # Nothing a session counts is left to land in a later test's usage
        # file: the count runs on a thread of its own. Patched first, so it
        # is undone after the session below is cancelled.
        count = mock.patch.object(stream.cfg, "add_usage")
        count.start()
        self.addCleanup(count.stop)
        self.scribe = FakeScribe()
        self.addCleanup(self.scribe.close)
        self.live = stream.LiveTranscriber()
        self.live.finish_ms = 600
        self.partials, self.done, self.failures = [], [], []
        self.live.partial.connect(self.partials.append)
        self.live.done.connect(self.done.append)
        self.live.failed.connect(self.failures.append)
        self.addCleanup(self.live.cancel)

    def start(self, language="tr", key="sk_x"):
        self.live.start(key, language, self.scribe.url)
        self.assertTrue(spin(lambda: self.scribe.sockets), "the socket never opened")

    def query(self):
        return parse_qs(self.scribe.requests[0].url().query())

    def test_the_sound_reaches_the_server_as_base64_pcm_under_the_key(self):
        self.start()
        self.live.feed(CHUNK)
        self.live.feed(CHUNK[:100])
        self.assertTrue(spin(lambda: len(self.scribe.chunks) == 2))
        first, second = self.scribe.chunks
        self.assertEqual(base64.b64decode(first["audio_base_64"]), CHUNK)
        self.assertEqual(base64.b64decode(second["audio_base_64"]), CHUNK[:100])
        self.assertEqual(first["sample_rate"], 16000)
        self.assertFalse(first.get("commit", False))
        self.assertEqual(self.scribe.requests[0].rawHeader(b"xi-api-key"), b"sk_x")
        query = self.query()
        self.assertEqual(query["model_id"], [stream.MODEL])
        self.assertEqual(query["audio_format"], ["pcm_16000"])
        self.assertEqual(query["language_code"], ["tr"])
        # Manual: one commit, at the stop, and one answer to wait for. The
        # server's own pauses would commit as it went and leave the client
        # guessing whether the last words were settled or still on the way.
        self.assertEqual(query["commit_strategy"], ["manual"])

    def test_the_url_is_the_provider_s_with_the_socket_scheme(self):
        self.assertEqual(stream.realtime_url("https://api.elevenlabs.io/v1"),
                         "wss://api.elevenlabs.io/v1/speech-to-text/realtime")
        self.assertEqual(stream.realtime_url("http://127.0.0.1:9/v1/"),
                         "ws://127.0.0.1:9/v1/speech-to-text/realtime")

    def test_an_http_base_off_this_machine_is_refused(self):
        """The key rides the opening request, so an http base URL would put
        it on the wire unencrypted, and the dictation audio with it. Anywhere
        but this machine is refused, and the recording is transcribed the
        usual way."""
        self.live.start("sk_x", "tr", "http://api.example.com/v1")
        self.assertTrue(spin(lambda: self.failures), "the refusal never arrived")
        self.assertIn("https", self.failures[0])
        self.assertEqual(self.scribe.sockets, [])

    def test_a_ws_base_off_this_machine_is_refused_like_an_http_one(self):
        """The scheme can arrive already the socket's own; the policy is
        about plaintext, not about which spelling of it was configured."""
        self.live.start("sk_x", "tr", "ws://api.example.com/v1")
        self.assertTrue(spin(lambda: self.failures), "the refusal never arrived")
        self.assertEqual(self.scribe.sockets, [])

    def test_an_http_base_on_this_machine_is_still_spoken_to(self):
        """A proxy of one's own on the loopback is plaintext that never
        leaves the machine; refusing it would take the feature away from
        whoever set one up on purpose."""
        self.live.start("sk_x", "tr",
                        self.scribe.url.replace("ws://", "http://"))
        self.assertTrue(spin(lambda: self.scribe.sockets), "the socket never opened")

    def test_a_language_left_to_the_model_is_not_named(self):
        self.start(language="auto")
        self.assertNotIn("language_code", self.query())

    def test_the_glossary_goes_in_as_keyterms_one_per_parameter(self):
        """Documented for the socket as the query parameter repeated, at
        most fifty terms of twenty characters."""
        self.live.start("sk_x", "tr", self.scribe.url,
                        prompt="Paraşüt, OpenFrame\n" + "u" * 21)
        self.assertTrue(spin(lambda: self.scribe.sockets), "the socket never opened")
        self.assertEqual(self.query()["keyterms"], ["Paraşüt", "OpenFrame"])

    def test_no_glossary_names_no_keyterms(self):
        self.start()
        self.assertNotIn("keyterms", self.query())

    def test_the_socket_takes_fewer_and_shorter_terms(self):
        terms = stream.keyterms("\n".join(f"terim{n}" for n in range(80)))
        self.assertEqual(len(terms), 50)
        self.assertEqual(stream.keyterms("a" * 20 + ", " + "b" * 21), ["a" * 20])

    def test_what_is_heard_so_far_is_said_as_it_comes(self):
        heard = iter(["book", "book it", "book it for"])

        def answer(fake, socket, message):
            if message.get("message_type") == "input_audio_chunk":
                fake.say(socket, {"message_type": "partial_transcript",
                                  "text": next(heard)})

        self.scribe.on_message = answer
        self.start()
        for _ in range(3):
            self.live.feed(CHUNK)
        self.assertTrue(spin(lambda: len(self.partials) == 3))
        self.assertEqual(self.partials, ["book", "book it", "book it for"])

    def test_the_committed_sentences_are_the_transcript_once_finished(self):
        """A sentence the server settled on its own (VAD) and the one the
        finish commits, in that order, one transcript."""
        def answer(fake, socket, message):
            if message.get("commit"):
                fake.say(socket, {"message_type": "committed_transcript",
                                  "text": "Book it."})
            elif len(fake.chunks) == 1:
                fake.say(socket, {"message_type": "committed_transcript",
                                  "text": "Hello."})
            else:
                fake.say(socket, {"message_type": "partial_transcript",
                                  "text": "book"})

        self.scribe.on_message = answer
        self.start()
        self.live.feed(CHUNK)
        self.live.feed(CHUNK)
        self.assertTrue(spin(lambda: self.partials))
        self.live.finish()
        self.assertTrue(spin(lambda: self.done))
        self.assertEqual(self.done, ["Hello. Book it."])
        self.assertEqual(self.failures, [])
        self.assertTrue(self.scribe.chunks[-1]["commit"])
        self.assertFalse(self.live.busy)

    def test_a_finish_waits_for_the_commit_s_answer_however_slow(self):
        """Words said after the last settled sentence have no partial of
        their own yet when the stop comes; taking silence for "nothing
        left" handed over a transcript with its last sentence missing."""
        def answer(fake, socket, message):
            if message.get("commit"):
                QTimer.singleShot(350, lambda: fake.say(
                    socket, {"message_type": "committed_transcript",
                             "text": "And book it."}))
            elif len(fake.chunks) == 1:
                fake.say(socket, {"message_type": "committed_transcript",
                                  "text": "Hello."})

        self.scribe.on_message = answer
        self.start()
        self.live.feed(CHUNK)
        self.live.feed(CHUNK)
        self.assertTrue(spin(lambda: len(self.scribe.chunks) == 2))
        self.assertTrue(spin(lambda: self.partials))   # "Hello." has arrived
        self.live.finish()
        spin(lambda: False, timeout_ms=250)
        self.assertEqual(self.done, [])
        self.assertTrue(spin(lambda: self.done))
        self.assertEqual(self.done, ["Hello. And book it."])

    def test_a_commit_that_heard_no_speech_settles_what_there_was(self):
        def answer(fake, socket, message):
            if message.get("commit"):
                fake.say(socket, {"message_type": "insufficient_audio_activity"})
            else:
                fake.say(socket, {"message_type": "committed_transcript",
                                  "text": "Hello."})

        self.scribe.on_message = answer
        self.start()
        self.live.feed(CHUNK)
        self.assertTrue(spin(lambda: self.partials))
        self.live.finish()
        self.assertTrue(spin(lambda: self.done))
        self.assertEqual((self.done, self.failures), (["Hello."], []))

    def test_every_error_the_server_can_send_is_a_failure(self):
        for kind in ("auth_error", "quota_exceeded", "commit_throttled",
                     "unaccepted_terms", "rate_limited", "queue_overflow",
                     "resource_exhausted", "session_time_limit_exceeded",
                     "invalid_request", "chunk_size_exceeded", "input_error",
                     "transcriber_error", "error"):
            with self.subTest(kind=kind):
                before = len(self.failures)
                self.scribe.on_message = lambda fake, socket, message, kind=kind: \
                    fake.say(socket, {"message_type": kind, "error": "no"})
                self.live.start("sk_x", "tr", self.scribe.url)
                self.assertTrue(spin(lambda: len(self.scribe.sockets) > before))
                self.live.feed(CHUNK)
                self.assertTrue(spin(lambda: len(self.failures) > before), kind)
                self.assertFalse(self.live.busy)

    def test_a_socket_let_go_of_cannot_fail_the_one_after_it(self):
        """The old socket's own disconnect arrives a moment after the new
        one was opened; it is the old one's, and says nothing here."""
        self.start()
        self.live.cancel()
        self.live.start("sk_x", "tr", self.scribe.url)
        self.assertTrue(spin(lambda: len(self.scribe.sockets) == 2))
        spin(lambda: False, timeout_ms=300)
        self.assertEqual(self.failures, [])
        self.scribe.on_message = lambda fake, socket, message: fake.say(
            socket, {"message_type": "committed_transcript", "text": "Hi."})
        self.live.finish()
        self.assertTrue(spin(lambda: self.done))
        self.assertEqual(self.done, ["Hi."])

    def test_a_finish_the_server_never_answers_is_a_failure(self):
        """Words were heard and not settled: better the recording, transcribed
        the slow way, than a transcript with its last sentence missing."""
        def answer(fake, socket, message):
            if not message.get("commit"):
                fake.say(socket, {"message_type": "partial_transcript",
                                  "text": "book it"})

        self.scribe.on_message = answer
        self.start()
        self.live.feed(CHUNK)
        self.assertTrue(spin(lambda: self.partials))
        self.live.finish()
        self.assertTrue(spin(lambda: self.failures, timeout_ms=3000))
        self.assertEqual(self.done, [])
        self.assertFalse(self.live.busy)

    def test_sound_fed_before_the_socket_opened_is_not_lost(self):
        self.live.start("sk_x", "tr", self.scribe.url)
        for _ in range(3):
            self.live.feed(CHUNK)
        self.assertTrue(spin(lambda: len(self.scribe.chunks) == 3))

    def test_a_server_error_is_a_failure(self):
        def answer(fake, socket, message):
            fake.say(socket, {"message_type": "auth_error", "error": "bad key"})

        self.scribe.on_message = answer
        self.start()
        self.live.feed(CHUNK)
        self.assertTrue(spin(lambda: self.failures))
        self.assertIn("bad key", self.failures[0])
        self.assertFalse(self.live.busy)

    def test_the_connection_dropping_is_a_failure(self):
        self.start()
        self.scribe.sockets[0].close()
        self.assertTrue(spin(lambda: self.failures))
        self.assertFalse(self.live.busy)

    def test_a_server_that_cannot_be_reached_is_a_failure(self):
        port = self.scribe.server.serverPort()
        self.scribe.close()
        self.live.start("sk_x", "tr", f"ws://127.0.0.1:{port}")
        # Windows tries a closed port for a few seconds before giving up.
        self.assertTrue(spin(lambda: self.failures, timeout_ms=10000))
        self.assertIn("could not connect", self.failures[0])

    def test_a_cancel_closes_the_socket_and_says_nothing(self):
        self.start()
        self.live.feed(CHUNK)
        self.live.cancel()
        self.assertTrue(spin(lambda: not self.scribe.sockets[0].isValid()))
        spin(lambda: False, timeout_ms=100)
        self.assertEqual((self.done, self.failures), ([], []))
        self.assertFalse(self.live.busy)

    def counted(self, end):
        """What a session that carried one second of sound counted."""
        with mock.patch.object(stream.cfg, "add_usage") as count:
            self.start()
            self.live.feed(bytes(32000))   # one second at 16 kHz, 16 bit
            self.assertTrue(spin(lambda: len(self.scribe.chunks) == 1))
            end()
            self.assertTrue(spin(lambda: count.called))
        provider, seconds = count.call_args.args
        self.assertEqual(provider, "elevenlabs")
        return round(seconds, 1)

    def answer_the_commit(self, fake, socket, message):
        # The commit alone: an answer to the chunk of sound too would, on a
        # slow run, land in the transcript as a second "x".
        if message.get("commit"):
            fake.say(socket, {"message_type": "committed_transcript", "text": "x"})

    def test_the_sound_a_session_sent_is_counted(self):
        self.scribe.on_message = self.answer_the_commit
        self.assertEqual(self.counted(self.live.finish), 1.0)
        self.assertEqual(self.done, ["x"])

    def test_a_session_that_failed_is_counted_too(self):
        """ElevenLabs bills the audio the socket carried, though the
        recording was then sent again the usual way."""
        self.assertEqual(self.counted(lambda: self.scribe.sockets[0].close()), 1.0)
        self.assertTrue(self.failures)

    def test_a_count_that_cannot_start_still_ends_the_session(self):
        self.scribe.on_message = self.answer_the_commit
        self.start()
        self.live.feed(bytes(32000))
        self.assertTrue(spin(lambda: len(self.scribe.chunks) == 1))
        with mock.patch.object(stream.threading, "Thread",
                               side_effect=RuntimeError("can't start new thread")):
            self.live.finish()
            self.assertTrue(spin(lambda: self.done))
        self.assertEqual(self.done, ["x"])
        self.assertFalse(self.live.busy)

    def test_it_is_busy_from_the_start_to_the_answer(self):
        self.assertFalse(self.live.busy)
        self.start()
        self.assertTrue(self.live.busy)
        self.scribe.on_message = lambda fake, socket, message: fake.say(
            socket, {"message_type": "committed_transcript", "text": "Hi."})
        self.live.finish()
        self.assertTrue(spin(lambda: self.done))
        self.assertFalse(self.live.busy)


if __name__ == "__main__":
    unittest.main()
