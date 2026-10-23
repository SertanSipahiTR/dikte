"""The request a terminal sends to the running instance, and the reply it reads.

The wire format has to stay backwards compatible in both directions: a stale KDE
shortcut still sends a bare verb, and an instance from before replies existed
answers by saying nothing at all.
"""

import json
import os
import pathlib
import shlex
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import ipc
from tests.support import linux_only, windows_only


class FakeSocket:
    """QLocalSocket, as much of it as ipc.send() touches."""

    def __init__(self, connected=True, reply=b""):
        self.connected = connected
        self.reply = reply
        self.written = b""
        self.server = ""
        self.disconnected = False
        self.read_limits = []
        self._served = False

    def connectToServer(self, name):
        self.server = name

    def waitForConnected(self, ms):
        return self.connected

    def write(self, data):
        self.written += bytes(data)

    def flush(self):
        pass

    def waitForBytesWritten(self, ms):
        return True

    def waitForReadyRead(self, ms):
        self.read_limits.append(ms)
        if self._served or not self.reply:
            return False
        self._served = True
        return True

    def readAll(self):
        return self.reply

    def disconnectFromServer(self):
        self.disconnected = True


class InvalidTimeout(unittest.TestCase):
    def test_invalid_timeout_is_rejected_before_socket_creation(self):
        for timeout in (float("nan"), float("inf"), -1, 2147483.648,
                        "wrong", None):
            with self.subTest(timeout=timeout), \
                    mock.patch.object(ipc, "QLocalSocket") as socket:
                with self.assertRaises(ValueError):
                    ipc.send("record", wait=True, timeout=timeout)
                socket.assert_not_called()


class Paths(unittest.TestCase):
    def test_script_path_points_at_dikte(self):
        self.assertTrue(ipc.script_path().endswith("dikte.py"))
        self.assertTrue(os.path.exists(ipc.script_path()))

    def test_the_shortcut_command_runs_it_with_this_interpreter(self):
        command = ipc.command_for("toggle")
        self.assertTrue(command.startswith(sys.executable))
        self.assertTrue(command.endswith(" toggle"))


class OnlyOne(unittest.TestCase):
    """What stops a second Dikte becoming a second Dikte.

    The rule is one per user, and what enforces it is asking the socket
    whether anybody answers. That question and the answer to it are a second
    apart in real life - a launch that finds nobody then spends about that
    long building a tray and reading settings before it listens - and two
    launches inside that gap both find nobody.

    On Linux the second bind then fails and is caught. On Windows it does not:
    measured, two QLocalServers hold the same name, both saying they are
    listening, with no error between them. Two applications, two tray icons,
    and the second one's shortcut refused by the first.
    """

    def name(self):
        """One name per test. A claim is held until it is let go, so a name
        two of these share is one test standing on another's answer."""
        return f"dikte-test-{os.getpid()}-{self.id().rsplit('.', 1)[-1]}"

    def test_the_first_one_gets_it(self):
        claim = ipc.claim_single_instance(self.name())
        self.addCleanup(ipc.release_single_instance, claim)
        self.assertTrue(claim.held)

    @windows_only
    def test_the_second_one_does_not(self):
        name = self.name()
        first = ipc.claim_single_instance(name)
        self.addCleanup(ipc.release_single_instance, first)
        second = ipc.claim_single_instance(name)
        self.addCleanup(ipc.release_single_instance, second)
        self.assertTrue(first.held)
        self.assertFalse(second.held, "two of them were allowed to run")

    @windows_only
    def test_letting_go_lets_the_next_one_have_it(self):
        """Restart replaces the process, and a claim nobody released would
        stop the new one from ever starting."""
        name = self.name()
        first = ipc.claim_single_instance(name)
        ipc.release_single_instance(first)
        second = ipc.claim_single_instance(name)
        self.addCleanup(ipc.release_single_instance, second)
        self.assertTrue(second.held)

    @windows_only
    def test_replacing_this_process_hands_the_claim_over(self):
        """Restart execs a new one, and on Windows that starts before this one
        has finished going. A claim still held then would turn the new
        instance away at the door, and Restart would quietly quit instead."""
        claim = ipc.claim_single_instance(self.name())
        self.assertTrue(claim.held)
        with mock.patch.object(os, "execv"):
            ipc.relaunch("--gui")
        again = ipc.claim_single_instance(self.name())
        self.addCleanup(ipc.release_single_instance, again)
        self.assertTrue(again.held, "the replacement was locked out")

    @linux_only
    def test_the_socket_is_what_settles_it_there(self):
        """A second bind fails on its own, so there is nothing to add."""
        claim = ipc.claim_single_instance(self.name())
        self.addCleanup(ipc.release_single_instance, claim)
        self.assertTrue(claim.held)


class Relaunching(unittest.TestCase):
    """The argument list that starts this application over again.

    It is what a shortcut runs, what the command line falls back to when no
    instance answers, and what Restart execs. Run from a checkout there is an
    interpreter and a script to hand it. Built, there is neither: the
    executable is the application, and a script path handed to it lands in
    argv[1], which is where the application reads its verb from.
    """

    def frozen(self, yes):
        return mock.patch.object(ipc, "frozen", return_value=yes)

    def test_from_a_checkout_the_interpreter_is_given_the_script(self):
        with self.frozen(False):
            self.assertEqual(ipc.relaunch_command("toggle"),
                             [sys.executable, ipc.script_path(), "toggle"])

    def test_a_build_is_the_application_and_takes_the_verb_itself(self):
        with self.frozen(True):
            self.assertEqual(ipc.relaunch_command("toggle"),
                             [sys.executable, "toggle"])

    def test_the_console_executable_starts_the_windowed_one_beside_it(self):
        """The Windows build is two executables in one directory: Dikte.exe,
        windowed, and dikte-cli.exe, with a console, which is what the
        `dikte` command runs. A `dikte` typed with no instance running
        becomes the application, and became it as the console one: a tray
        application with a console window for as long as it ran."""
        root = pathlib.Path(tempfile.mkdtemp(prefix="dikte-two-"))
        self.addCleanup(shutil.rmtree, root, True)
        (root / "Dikte.exe").write_bytes(b"MZ")
        with self.frozen(True),                 mock.patch.object(sys, "platform", "win32"),                 mock.patch.object(sys, "executable", str(root / "dikte-cli.exe")):
            self.assertEqual(ipc.relaunch_command("--gui"),
                             [str(root / "Dikte.exe"), "--gui"])

    def test_a_build_of_one_executable_is_still_the_application_itself(self):
        root = pathlib.Path(tempfile.mkdtemp(prefix="dikte-one-"))
        self.addCleanup(shutil.rmtree, root, True)
        with self.frozen(True),                 mock.patch.object(sys, "platform", "win32"),                 mock.patch.object(sys, "executable", str(root / "dikte-cli.exe")):
            self.assertEqual(ipc.relaunch_command("--gui"),
                             [str(root / "dikte-cli.exe"), "--gui"])

    def test_no_verb_is_no_empty_argument(self):
        """An empty string in the list is an argument, and the application
        reads argv[1] as the verb it was asked for."""
        for built in (False, True):
            with self.subTest(frozen=built), self.frozen(built):
                self.assertNotIn("", ipc.relaunch_command())

    def test_the_verb_reaches_the_application_it_was_asked_of(self):
        """The whole point of the list. dikte.main reads sys.argv[1:], drops
        --gui and hands the rest on, and run_app takes the first of them as
        the verb. An interpreter keeps the script path for argv[0], so it
        never reaches that; a build has no script path to keep, and the old
        form passed one anyway - it landed where the verb is read from, and
        the application came up having been asked nothing.
        """
        for built in (False, True):
            with self.subTest(frozen=built), self.frozen(built):
                command = ipc.relaunch_command("toggle", "--gui")
                # What sys.argv[1:] is in the process this starts.
                passed = command[1:] if built else command[2:]
                self.assertEqual([a for a in passed if a != "--gui"],
                                 ["toggle"])

    def relaunch_with(self, command):
        with mock.patch.object(ipc, "relaunch_command", return_value=command), \
                mock.patch.object(os, "execv") as execv:
            ipc.relaunch("toggle")
        return execv.call_args.args

    @windows_only
    def test_the_arguments_are_quoted_because_execv_will_not(self):
        """Measured on this platform: execv joins the arguments into one
        command line and quotes none of them, so a script under "John Smith"
        is looked for as "...\\John" and nothing starts. It reports success
        while doing it, so Restart and the fallback that opens the window
        both fail silently for anyone whose account name has a space."""
        spacey = "C:\\Users\\John Smith\\dikte.py"
        program, passed = self.relaunch_with(["py.exe", spacey, "toggle"])
        self.assertEqual(program, "py.exe")
        self.assertEqual(passed[1], f'"{spacey}"')

    @linux_only
    def test_the_arguments_are_passed_as_they_are(self):
        """execv there takes a list and hands it over untouched, so quoting
        would arrive as part of the path."""
        spacey = "/home/John Smith/dikte.py"
        program, passed = self.relaunch_with(["python3", spacey, "toggle"])
        self.assertEqual(program, "python3")
        self.assertEqual(passed[1], spacey)

    def test_the_shortcut_command_survives_a_space_in_the_path(self):
        """`Exec=` is one string, so a home directory with a space in it
        would otherwise arrive as two arguments and start nothing."""
        spacey = "/home/John Smith/dikte.py"
        with self.frozen(False), \
                mock.patch.object(ipc, "script_path", return_value=spacey):
            command = ipc.command_for("toggle")
        self.assertIn(spacey, shlex.split(command)
                      if os.name != "nt" else command)

    @unittest.skipUnless(hasattr(os, "getuid"),
                         "the socket is named after a user id, which Windows "
                         "has no equivalent of")
    def test_the_socket_is_per_user(self):
        self.assertEqual(ipc._server_name_posix(), f"dikte-{os.getuid()}")

    def test_the_windows_socket_is_named_after_the_account(self):
        with mock.patch.object(ipc.getpass, "getuser", return_value="ada"):
            self.assertEqual(ipc._server_name_windows(), "dikte-ada")

    def test_the_socket_is_named_on_every_platform(self):
        """Whatever the platform, there is a name and it is the user's own."""
        self.assertTrue(ipc.SERVER_NAME.startswith("dikte-"))
        self.assertNotEqual(ipc.SERVER_NAME, "dikte-")


class Send(unittest.TestCase):
    def send(self, socket, *args, **kwargs):
        with mock.patch.object(ipc, "QLocalSocket", return_value=socket):
            return ipc.send(*args, **kwargs)

    def written_line(self, socket):
        return socket.written.decode("utf-8").strip()

    def test_nothing_running(self):
        sock = FakeSocket(connected=False)
        self.assertIsNone(self.send(sock, "toggle"))
        self.assertEqual(sock.written, b"")

    def test_a_verb_on_its_own_goes_as_the_bare_word(self):
        """An older instance only understands this, and it is how updates land."""
        sock = FakeSocket(reply=b'{"ok": true}\n')
        self.send(sock, "restart")
        self.assertEqual(self.written_line(sock), "restart")

    def test_a_verb_with_arguments_goes_as_json(self):
        sock = FakeSocket(reply=b'{"ok": true}\n')
        self.send(sock, "ask", text="what time is it")
        self.assertEqual(json.loads(self.written_line(sock)),
                         {"cmd": "ask", "text": "what time is it"})

    def test_arguments_that_are_none_are_left_out(self):
        sock = FakeSocket(reply=b'{"ok": true}\n')
        self.send(sock, "record", seconds=None, paste=False)
        self.assertEqual(json.loads(self.written_line(sock)),
                         {"cmd": "record", "paste": False})

    def test_asking_to_be_waited_for_says_so(self):
        sock = FakeSocket(reply=b'{"ok": true, "text": "hello"}\n')
        reply = self.send(sock, "toggle", wait=True)
        self.assertTrue(json.loads(self.written_line(sock))["wait"])
        self.assertEqual(reply["text"], "hello")

    def test_a_wait_with_no_timeout_reads_without_a_deadline(self):
        sock = FakeSocket(reply=b'{"ok": true}\n')
        self.send(sock, "toggle", wait=True)
        self.assertEqual(sock.read_limits[0], -1)

    def test_a_timeout_is_passed_on_in_milliseconds(self):
        sock = FakeSocket(reply=b'{"ok": true}\n')
        self.send(sock, "toggle", wait=True, timeout=2.5)
        self.assertEqual(sock.read_limits[0], 2500)

    def test_a_fire_and_forget_verb_does_not_wait_around(self):
        sock = FakeSocket(reply=b'{"ok": true}\n')
        self.send(sock, "cancel")
        self.assertEqual(sock.read_limits[0], ipc.CONNECT_MS)

    def test_the_reply_comes_back_as_it_was_sent(self):
        sock = FakeSocket(reply=b'{"ok": false, "error": "no microphone"}\n')
        self.assertEqual(self.send(sock, "toggle"),
                         {"ok": False, "error": "no microphone"})

    def test_silence_from_an_old_instance_means_the_verb_went_through(self):
        sock = FakeSocket(reply=b"")
        reply = self.send(sock, "cancel")
        self.assertTrue(reply["ok"])
        self.assertTrue(reply["legacy"])

    def test_silence_during_a_wait_is_a_failure_with_a_way_out(self):
        sock = FakeSocket(reply=b"")
        reply = self.send(sock, "toggle", wait=True)
        self.assertFalse(reply["ok"])
        self.assertIn("dikte restart", reply["error"])

    def test_a_reply_that_is_not_json(self):
        sock = FakeSocket(reply=b"ok\n")
        self.assertEqual(self.send(sock, "toggle"), {"ok": True, "legacy": True})

    def test_a_reply_that_is_json_but_not_an_object(self):
        sock = FakeSocket(reply=b"[1, 2, 3]\n")
        self.assertEqual(self.send(sock, "toggle"), {"ok": True, "legacy": True})

    def test_the_socket_is_always_let_go_of(self):
        sock = FakeSocket(reply=b'{"ok": true}\n')
        self.send(sock, "toggle")
        self.assertTrue(sock.disconnected)


class ParsingALine(unittest.TestCase):
    """One line off the socket, as the instance reading it has to see it.

    A request is a JSON object or a bare verb, and which of the two it is
    gets decided per whole line. A line that says nothing is not a request
    at all: it used to become a command of "", which the handler reads as
    "settings", and the settings window opened by itself whenever a
    connection said nothing.
    """

    def test_a_json_object_is_the_request_itself(self):
        self.assertEqual(ipc.parse_request('{"cmd": "ask", "text": "hi"}'),
                         {"cmd": "ask", "text": "hi"})

    def test_a_bare_verb_is_taken_as_the_command(self):
        """What earlier versions sent, and what a stale KDE shortcut may
        still send."""
        self.assertEqual(ipc.parse_request("toggle"), {"cmd": "toggle"})

    def test_the_ends_of_the_line_are_not_part_of_the_verb(self):
        self.assertEqual(ipc.parse_request(" toggle\r\n"), {"cmd": "toggle"})

    def test_an_empty_line_is_no_request_at_all(self):
        for line in ("", " ", "\r\n", "\t"):
            with self.subTest(line=line):
                self.assertIsNone(ipc.parse_request(line))

    def test_json_that_is_not_an_object_is_a_bare_verb(self):
        """Exactly the fallback the reader always had: the line becomes the
        command, and an unknown one is answered rather than acted on."""
        self.assertEqual(ipc.parse_request("[1,2]"), {"cmd": "[1,2]"})
        self.assertEqual(ipc.parse_request("42"), {"cmd": "42"})

    def test_words_that_are_not_json_are_a_bare_verb(self):
        self.assertEqual(ipc.parse_request("toggle --paste"),
                         {"cmd": "toggle --paste"})


class ReadingLines(unittest.TestCase):
    """Turning arrivals into the lines they were sent as.

    Qt hands over whatever has arrived, not whatever was sent: a request can
    come in halves and several can come at once. The reader holds the part
    that is not a line yet, and refuses to hold it without end.
    """

    def test_a_line_split_across_arrivals_is_one_line(self):
        reader = ipc.LineReader()
        self.assertEqual(reader.feed(b'{"cmd": "ask", '), [])
        self.assertEqual(reader.feed(b'"text": "hi"}\n'),
                         [b'{"cmd": "ask", "text": "hi"}'])

    def test_several_lines_in_one_arrival_are_several_lines(self):
        reader = ipc.LineReader()
        self.assertEqual(reader.feed(b"toggle\ncancel\n"),
                         [b"toggle", b"cancel"])

    def test_the_unterminated_tail_is_held_for_the_next_arrival(self):
        reader = ipc.LineReader()
        reader.feed(b"toggle\ncanc")
        self.assertEqual(reader.feed(b"el\n"), [b"cancel"])

    def test_a_line_that_never_ends_is_refused(self):
        """A peer that never sends a newline cannot be allowed to hold the
        machine's memory while it does it."""
        reader = ipc.LineReader(limit=16)
        with self.assertRaises(ValueError):
            reader.feed(b"x" * 17)

    def test_a_tail_exactly_at_the_limit_is_still_held(self):
        reader = ipc.LineReader(limit=16)
        self.assertEqual(reader.feed(b"x" * 16), [])


class Subscribing(unittest.TestCase):
    """The other shape of a connection: one that listens rather than asks.

    A subscribe request is the one not answered with an object and a goodbye.
    The connection stays open and the lines keep coming, so the client is a
    loop rather than a read: a wait that comes back empty while the socket
    is still connected is only a quiet moment, not an ending, and the ending
    itself is the instance going away.
    """

    class Stream(FakeSocket):
        """QLocalSocket as the listening side reads it: events, then an end.

        `quiet` is how many waits come back empty before the first event, to
        stand for the stretches where nothing is happening.
        """

        def __init__(self, *events, connected=True, interrupt_after=None,
                     quiet=0):
            super().__init__(connected=connected)
            self.events = list(events)
            self.interrupt_after = interrupt_after
            self.quiet = quiet
            self._waits = 0
            self.gone = False

        def waitForReadyRead(self, ms):
            self._waits += 1
            if (self.interrupt_after is not None
                    and self._waits > self.interrupt_after):
                raise KeyboardInterrupt
            if self.quiet:
                self.quiet -= 1
                return False
            if self.events:
                return True
            self.gone = self.interrupt_after is None
            return False

        def readAll(self):
            return self.events.pop(0) if self.events else b""

        def state(self):
            return (ipc.QLocalSocket.LocalSocketState.UnconnectedState
                    if self.gone
                    else ipc.QLocalSocket.LocalSocketState.ConnectedState)

    def listen(self, socket):
        heard = []
        with mock.patch.object(ipc, "QLocalSocket", return_value=socket):
            ended = ipc.subscribe(heard.append)
        return ended, heard

    def test_the_request_goes_as_the_bare_verb(self):
        """The one word an instance from before subscribing existed parses
        the same way it parses every other verb it never heard of."""
        sock = self.Stream(b'{"event": "state"}\n')
        self.listen(sock)
        self.assertEqual(sock.written, b"subscribe\n")

    def test_every_line_is_handed_over_as_it_arrives(self):
        sock = self.Stream(b'{"event": "state"}\n', b'{"event": "stage"}\n')
        ended, heard = self.listen(sock)
        self.assertEqual(heard, ['{"event": "state"}', '{"event": "stage"}'])
        self.assertIs(ended, True)

    def test_nobody_running_is_reported_the_way_send_reports_it(self):
        ended, heard = self.listen(self.Stream(connected=False))
        self.assertIsNone(ended)
        self.assertEqual(heard, [])

    def test_a_quiet_moment_is_waited_out_rather_than_taken_for_an_end(self):
        sock = self.Stream(b'{"event": "state"}\n', quiet=3)
        ended, heard = self.listen(sock)
        self.assertEqual(heard, ['{"event": "state"}'])
        self.assertIs(ended, True)

    def test_a_ctrl_c_between_the_waits_comes_out_to_be_handled(self):
        with self.assertRaises(KeyboardInterrupt):
            self.listen(self.Stream(interrupt_after=0))


if __name__ == "__main__":
    unittest.main()
