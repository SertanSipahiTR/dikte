"""The socket the running instance listens on, and one request over it.

A command typed at a terminal is answered rather than only obeyed: the reply
carries the transcript, the agent's answer, or the reason nothing happened,
which is what lets a script wait for a dictation instead of guessing when it is
done. One JSON object goes each way per connection. A bare verb is still
understood, because that is what earlier versions sent and what a stale KDE
shortcut may still send.
"""

import getpass
import json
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


def relaunch_command(*args):
    """The argument list that starts this application again.

    From a checkout there is an interpreter and a script to hand it. In a
    build there is neither: handing the executable a path to a dikte.py that
    is not there puts it in argv[1], which is where the verb is read from, so
    the application would come up and do nothing it was asked.
    """
    if frozen():
        return [sys.executable, *args]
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

    limit = (int(timeout * 1000) if timeout else -1) if wait else CONNECT_MS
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
