"""Where Dikte keeps its settings, its data and its cache, for the system it is on.

A module of its own because three others need the answer and one of them
cannot ask another: config.py imports ggml.py, so ggml.py cannot import
config.py back, and hub.py sits below both. Left alone, each worked it out for
itself from the XDG variables, on every system. On Windows that put the
settings in ~\\.config and the models, hundreds of megabytes of them, in
~\\.local\\share: two dot-directories at the top of the profile that nothing
on Windows looks in and no cleanup tool knows to empty. Windows keeps the two
apart on purpose - settings roam with the account, and the models are exactly
what a roaming profile must not carry - and keeps a cache where a backup skips.

directories() and cache_dir() take the platform as an argument so that a test
can stand on the other one. migrate() moves what an earlier Dikte left in the
old places, once, before anything is read.
"""

import os
import pathlib
import shutil
import sys


def env_path(var, default):
    """The directory a variable names, or the one it stands in for."""
    return pathlib.Path(os.environ.get(var) or os.path.expanduser(default))


def directories(platform=None):
    """(settings, data), in the two places this system keeps them."""
    if (platform or sys.platform) == "win32":
        return (env_path("APPDATA", "~/AppData/Roaming") / "Dikte",
                env_path("LOCALAPPDATA", "~/AppData/Local") / "Dikte")
    return (env_path("XDG_CONFIG_HOME", "~/.config") / "dikte",
            env_path("XDG_DATA_HOME", "~/.local/share") / "dikte")


def cache_dir(platform=None):
    """The directory for answers worth keeping but never worth backing up:
    losing it costs a network request, not a model or a setting."""
    if (platform or sys.platform) == "win32":
        return env_path("LOCALAPPDATA", "~/AppData/Local") / "Dikte" / "cache"
    return env_path("XDG_CACHE_HOME", "~/.cache") / "dikte"


def former(platform=None, home=None):
    """Where an earlier Dikte kept the three on Windows: (settings, data,
    cache). Empty elsewhere, where nothing has moved."""
    if (platform or sys.platform) != "win32":
        return ()
    home = pathlib.Path(home) if home else pathlib.Path.home()
    return (home / ".config" / "dikte", home / ".local" / "share" / "dikte",
            home / ".cache" / "dikte")


def migrate(platform=None, home=None):
    """Move what an earlier Dikte left in the old places to the new ones.

    The moves made, as (old, new) pairs. A new place already taken is left
    as it is and the old one is left where it was, said on stderr: whichever
    Dikte wrote the new one is the one whose files are read now. A move that
    fails is said the same way and skipped.
    """
    moved = []
    current = (*directories(platform), cache_dir(platform))
    for old, new in zip(former(platform, home), current):
        if not old.is_dir() or old == new:
            continue
        if new.exists():
            print(f"dikte: {old} is still there, but {new} is what is read now",
                  file=sys.stderr)
            continue
        try:
            new.parent.mkdir(parents=True, exist_ok=True)
            # A move rather than a rename: a roaming AppData can be a
            # directory on another volume, redirected by the domain.
            shutil.move(str(old), str(new))
        except OSError as exc:
            print(f"dikte: could not move {old} to {new}: {exc}", file=sys.stderr)
            continue
        moved.append((old, new))
    return moved


CONFIG_DIR, DATA_DIR = directories()
CACHE_DIR = cache_dir()
