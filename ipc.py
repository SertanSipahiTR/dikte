"""The socket the running instance listens on, and one request over it.

A command typed at a terminal is answered rather than only obeyed: the reply
carries the transcript, the agent's answer, or the reason nothing happened,
which is what lets a script wait for a dictation instead of guessing when it
is done. One JSON object goes each way per connection. A bare verb is still
understood, because that is what earlier versions sent and what a stale KDE
shortcut may still send.
"""

import collections
import getpass
import json
import math
import os
import shlex
import subprocess
import sys

from PyQt6.QtNetwork import QLocalSocket


def _server_name_posix():
    return "dikte-" + str(os.getuid())


def _server_name_windows():
    """Windows has no user id, and the account name is what is unique instead.

    QLocalServer turns this into a named pipe, and a Windows account name
    cannot hold any of the characters a pipe name refuses.
    """
    return "dikte-" + getpass.getuser()


# One instance per user rather than per machine, so two accounts logged in at
# once do not talk to each other's recording.
SERVER_NAME = (_server_name_windows() if sys.platform == "win32"
               else _server_name_posix())

# Long enough for a process that is already running to answer, short enough that
# "nothing is running" is not a noticeable pause in front of a key press.
CONNECT_MS = 800


# One instance per user is enforced by asking the socket whether anybody
# answers. That question and the listen that answers it next time are about a
# second apart - a launch that finds nobody spends that long building a tray
# and reading settings first - and two launches inside that gap both find
# nobody. On Linux the second bind then fails on its own, because the socket
# file is already there. On Windows it does not: measured, two QLocalServers
# hold the same name, both reporting that they are listening, with no error
# between them. So there the question is asked of something that cannot answer
# twice.
ERROR_ALREADY_EXISTS = 183

Claim = collections.namedtuple("Claim", "held handle")

# What this process holds, so that replacing it can hand it over without the
# caller having to carry the claim around to do it.
_CLAIM = None


def claim_single_instance(name=None):
    """Claim the right to be the one Dikte. `held` is False when somebody has.

    Nothing to claim where the socket settles it, so there the answer is
    always yes and the socket does the work it already did.
    """
    if sys.platform != "win32":
        return Claim(True, None)

    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL,
                                      wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    # Local\ rather than Global\: one per session, which is what one per user
    # means on a machine two people are signed into at once.
    handle = kernel32.CreateMutexW(None, False, f"Local\\{name or SERVER_NAME}")
    if not handle:
        # Nothing to go on, so the socket has the last word as it always did.
        return Claim(True, None)
    claim = Claim(ctypes.get_last_error() != ERROR_ALREADY_EXISTS, handle)
    global _CLAIM
    if claim.held:
        _CLAIM = claim
    else:
        # A look that lost is a second launch on its way to the running
        # one; the handle the look opened is closed again at once, so it
        # holds nothing for the moment it takes to send a command and quit.
        kernel32.CloseHandle(handle)
        claim = Claim(False, None)
    return claim


def release_single_instance(claim=None):
    """Let go, so that the next one - a restart, usually - can have it.

    With nothing named, whatever this process is holding.
    """
    global _CLAIM
    if claim is None:
        claim, _CLAIM = _CLAIM, None
    elif claim is _CLAIM:
        _CLAIM = None
    if claim is None or claim.handle is None:
        return
    import ctypes

    ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(claim.handle)


def frozen():
    """Whether the interpreter running this is inside a build of it.

    PyInstaller and the rest set the attribute, and what it changes here is
    that sys.executable stops being something a script can be handed to and
    becomes the application itself.
    """
    return bool(getattr(sys, "frozen", False))


def script_path():
    return os.path.realpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "dikte.py")
    )


# The windowed executable of the Windows build, beside the console one.
WINDOWS_APP = "Dikte.exe"


def application_executable():
    """The executable that is the application: this one, or in a Windows
    build the windowed one beside it.

    The build is two executables in one directory - Dikte.exe, windowed, and
    dikte-cli.exe, with a console, which the `dikte` command runs - and a
    `dikte` typed with no instance running becomes the application. As the
    console one it became a tray application with a console window for as
    long as it ran. Beside rather than at a known place, because the setup
    program lays the two into the same directory wherever that was put.
    """
    if frozen() and sys.platform == "win32":
        windowed = os.path.join(os.path.dirname(sys.executable), WINDOWS_APP)
        if os.path.exists(windowed):
            return windowed
    return sys.executable


def relaunch_command(*args):
    """The argument list that starts this application again.

    From a checkout there is an interpreter and a script to hand it. In a
    build there is neither: handing the executable a path to a dikte.py that
    is not there puts it in argv[1], which is where the verb is read from, so
    the application would come up and do nothing it was asked.
    """
    if frozen():
        return [application_executable(), *args]
    return [sys.executable, script_path(), *args]


def relaunch(*args):
    """Replace this process with a fresh one. Does not come back.

    execv on Windows joins the arguments into a single command line and
    quotes none of them, so a path with a space in it arrives as two
    arguments: measured, a script under "John Smith" is looked for as
    "...\\John", and the call reports success while doing it. Quoting them
    here rather than spawning keeps this a replacement, so there is never a
    moment when two instances are both holding the socket.
    """
    # Handed over first. execv on Windows starts the replacement before this
    # one has finished going, so a claim still held here would turn the new
    # instance away at the door and Restart would quietly quit instead.
    release_single_instance()
    command = relaunch_command(*args)
    passed = ([subprocess.list2cmdline([part]) for part in command]
              if sys.platform == "win32" else command)
    os.execv(command[0], passed)


def command_for(verb):
    """The command line a desktop shortcut runs for one of the verbs.

    One string rather than a list, because that is what `Exec=` is, so the
    parts are quoted here: a home directory with a space in it would
    otherwise arrive as two arguments.
    """
    parts = relaunch_command(verb)
    if sys.platform == "win32":
        return subprocess.list2cmdline(parts)
    return shlex.join(parts)


def send(cmd, wait=False, timeout=0, **args):
    """Send one request; the reply, or None when no instance is running.

    `wait` asks the instance to hold its reply back until the job the request
    started is over, which is how a terminal gets the transcript rather than
    only the fact that recording began. `timeout` bounds that wait in seconds;
    0 waits for as long as the job takes.
    """
    # Validate before a socket is opened or a command is written. Qt takes a
    # signed 32-bit millisecond timeout; nan, infinity and overflow must not
    # send a command that the caller can no longer wait on safely.
    try:
        timeout = float(timeout)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("timeout must be a finite nonnegative number") from exc
    if not math.isfinite(timeout) or not 0 <= timeout <= 2147483.647:
        raise ValueError("timeout must be a finite nonnegative number within the timer limit")
    limit = (int(timeout * 1000) if timeout else -1) if wait else CONNECT_MS
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME)
    if not sock.waitForConnected(CONNECT_MS):
        return None

    request = {"cmd": cmd}
    request.update({key: value for key, value in args.items() if value is not None})
    if wait:
        request["wait"] = True
    # A verb carrying nothing goes as the bare word it used to be, so that an
    # instance still running the older code obeys it: that is the one request
    # that has to work across an update, since it is how you install the update.
    line = cmd if list(request) == ["cmd"] else json.dumps(request)
    sock.write((line + "\n").encode("utf-8"))
    sock.flush()
    sock.waitForBytesWritten(CONNECT_MS)

    buffer = b""
    while b"\n" not in buffer:
        if not sock.waitForReadyRead(limit):
            break
        buffer += bytes(sock.readAll())
    sock.disconnectFromServer()

    line = buffer.decode("utf-8", "replace").strip()
    if not line:
        # An instance from before replies existed answers by staying silent, and
        # for a fire-and-forget verb that silence means it went through. A wait
        # that ends this way did not: the run never reported back.
        return ({"ok": False, "legacy": True,
                 "error": "the running instance is too old to answer; "
                          "reload it with: dikte restart"}
                if wait else {"ok": True, "legacy": True})
    try:
        reply = json.loads(line)
    except json.JSONDecodeError:
        return {"ok": True, "legacy": True}
    return reply if isinstance(reply, dict) else {"ok": True, "legacy": True}


def subscribe(on_line):
    """Listen to the running instance rather than ask it one thing.

    Connects, says "subscribe", and hands every line that comes back to
    `on_line` until the instance goes away, which is the only ending: the
    stream is one-way, nothing is sent after the request, and there is no
    reply to it - the events are the answer. An instance from before
    subscribing existed answers with its unknown-command error and closes,
    which the lines say for themselves. Comes back None when nothing is
    running, the way send() does.

    The waits are bounded rather than endless so that a Ctrl+C lands between
    two of them; an empty one while still connected is a quiet moment, not
    an ending.
    """
    sock = QLocalSocket()
    sock.connectToServer(SERVER_NAME)
    if not sock.waitForConnected(CONNECT_MS):
        return None

    # The bare word, which is what send() sends a verb carrying nothing and
    # what an older instance parses the same either way.
    sock.write(b"subscribe\n")
    sock.flush()
    sock.waitForBytesWritten(CONNECT_MS)

    reader = LineReader()
    while sock.state() == QLocalSocket.LocalSocketState.ConnectedState:
        if not sock.waitForReadyRead(250):
            continue
        for line in reader.feed(sock.readAll()):
            on_line(line.decode("utf-8", "replace").strip())
    return True


# ---- what the server reads ----------------------------------------------
#
# The client above waits for a whole line before parsing its reply; the server
# has to do the same on its side, because what arrives is what Qt handed over
# rather than what was sent.


def parse_request(line):
    """One line off the socket, as a request or as nothing at all.

    A JSON object is the request. Anything else is a bare verb - what earlier
    versions sent and what a stale KDE shortcut may still send - wrapped the
    way it always was, so an unknown one is answered rather than acted on. A
    line that says nothing is no request: it used to become a command of "",
    which the handler reads as "settings", and the settings window opened by
    itself whenever a connection said nothing.
    """
    line = line.strip()
    if not line:
        return None
    try:
        request = json.loads(line)
        if not isinstance(request, dict):
            raise ValueError
    except (json.JSONDecodeError, ValueError):
        request = {"cmd": line}
    return request


class LineReader:
    """Turns arrivals into the lines they were sent as.

    A line ends at a newline and only there, so a request split across two
    arrivals is held until it is whole. One that never ends is a peer that
    cannot be reasoned with, and it is refused rather than allowed to hold
    the machine's memory while it does it.
    """

    def __init__(self, limit=1 << 20):
        self.limit = limit
        self._held = b""

    def feed(self, data):
        """Take one arrival; the whole lines it completed, oldest first."""
        self._held += bytes(data)
        lines = self._held.split(b"\n")
        self._held = lines.pop()
        if len(self._held) > self.limit:
            raise ValueError(f"no line within {self.limit} bytes")
        return lines
