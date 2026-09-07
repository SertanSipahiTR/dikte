"""How to start a child process without putting a console on the screen, and
where a build keeps the programs it carries.

Windows gives a console-subsystem program its own window when the parent has
no console to lend it, which is every windowed build of this application, and
it brings that window to the front. Dictation finishes by sending Ctrl+V to
whatever is focused, so an ffmpeg console opening and closing around a
recording is enough to paste the text into the wrong place.

A constant rather than a wrapper: the call sites want quite different things
from subprocess (Popen and run, pipes and files, timeouts), and the one thing
they have in common is this flag.
"""

import os
import pathlib
import subprocess
import sys

# Nothing on the platforms that have no consoles to hide, so passing it is
# free and no call site has to know which platform it is running on.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def bundled_bin():
    """Where a build keeps the programs it carries: bin\\ beside the executable.

    The Windows build ships an ffmpeg there. Recording goes through one, and
    Windows has nothing like it preinstalled, so a machine that downloaded
    Dikte and nothing else could not record at all.
    """
    return pathlib.Path(sys.executable).parent / "bin"


def add_bundled_tools():
    """Put that directory in front of PATH, in a build that has one. Whether
    it did.

    Everything that reaches for ffmpeg goes through shutil.which, so this is
    the whole of the arrangement. In front rather than behind on purpose: the
    carried build is the one the format strings in audio.py are known to work
    against. A checkout has no such directory and uses whatever PATH has.
    """
    if not getattr(sys, "frozen", False):
        return False
    directory = bundled_bin()
    if not directory.is_dir():
        return False
    os.environ["PATH"] = f"{directory}{os.pathsep}{os.environ.get('PATH', '')}"
    return True
