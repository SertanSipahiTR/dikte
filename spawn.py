"""How to start a child process without putting a console on the screen.

Windows gives a console-subsystem program its own window when the parent has
no console to lend it, which is every windowed build of this application, and
it brings that window to the front. Dictation finishes by sending Ctrl+V to
whatever is focused, so an ffmpeg console opening and closing around a
recording is enough to paste the text into the wrong place.

A constant rather than a wrapper: the call sites want quite different things
from subprocess (Popen and run, pipes and files, timeouts), and the one thing
they have in common is this flag.
"""

import subprocess

# Nothing on the platforms that have no consoles to hide, so passing it is
# free and no call site has to know which platform it is running on.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
