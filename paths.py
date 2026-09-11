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

import contextlib
import os
import pathlib
import shutil
import sys
import tempfile
import time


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

    def old(var, default):
        # The code being replaced read the XDG variables; a user who had
        # them set kept the files where they pointed.
        named = os.environ.get(var)
        return (pathlib.Path(named) if named else home / default) / "dikte"

    return (old("XDG_CONFIG_HOME", ".config"), old("XDG_DATA_HOME", ".local/share"),
            old("XDG_CACHE_HOME", ".cache"))


def _copy_into(source, staged):
    """A copy of one entry, files and directory trees alike."""
    if source.is_dir():
        shutil.copytree(source, staged)
    else:
        shutil.copy2(source, staged)


def _remove(path):
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            path.unlink()
        except OSError:
            pass


# How long a start waits for another one moving into the same directory
# before it leaves the move to that one this time. The first start after an
# upgrade can be copying gigabytes with no window yet to show for it; a
# second click in that time waits the copy out rather than touching it.
MOVE_WAIT = 600


def _lock(handle):
    """Take the lock on an open file without waiting: whether it was taken."""
    try:
        if sys.platform == "win32":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(handle):
    try:
        if sys.platform == "win32":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


@contextlib.contextmanager
def _one_mover(new):
    """Hold the lock every start takes before moving into `new`: True once
    held, False when another start held it past MOVE_WAIT. The system lets
    go of it for a holder that dies. The file stays: taken away under a
    waiter, a third start would lock a new one beside it."""
    handle = open(new / ".moving.lock", "a+b")
    try:
        deadline = time.monotonic() + MOVE_WAIT
        held = _lock(handle)
        if not held:
            print(f"dikte: another start is moving into {new}; waiting for it",
                  file=sys.stderr)
        while not held and time.monotonic() < deadline:
            time.sleep(0.1)
            held = _lock(handle)
        try:
            yield held
        finally:
            if held:
                _unlock(handle)
    finally:
        handle.close()


def _move_into(old, new):
    """Everything in `old` into `new`, entry by entry. Whether all of it went.

    Entry by entry rather than the directory whole, because the new place
    may already be there with something in it: the cache sits inside the
    data directory, and a cache written before the move is asked for would
    otherwise have kept the models from ever moving. A name already taken
    on the new side stays where it was, and is said on stderr; so is a move
    that fails.

    Each entry is copied beside its place and handed over with one rename,
    so a copy cut short - a disk that fills, a volume across the network
    that answers late - leaves the whole original where it was and nothing
    half-written under the name this program reads; the next start moves
    the original rather than adopting the half of it that arrived. The old
    directory goes once it is empty.
    """
    if not old.is_dir():
        # Nothing left to move: whole, and not an error. A caller that asks
        # twice - the second start after a move that finished - gets the
        # same answer as one that never had anything to move.
        return True
    new.mkdir(parents=True, exist_ok=True)
    # One mover at a time: a second start sweeping the ".moving" of a first
    # one still copying took it for a leftover, and the first then adopted
    # what was left of it and deleted the originals.
    with _one_mover(new) as held:
        if not held:
            print(f"dikte: another start is moving {old} to {new}; left to it",
                  file=sys.stderr)
            return False
        # The other one may have finished the move while this one waited.
        if not old.is_dir():
            return True
        return _move_entries(old, new)


def _move_entries(old, new):
    """The body of _move_into, under its lock."""
    # A copy cut short leaves a ".moving" behind; adopting it would run on
    # half a file, so the leftovers of the last attempt go before anything
    # is copied again.
    for leftover in new.glob("*.moving"):
        _remove(leftover)
    left = False
    for child in sorted(old.iterdir()):
        target = new / child.name
        if target.exists():
            print(f"dikte: {child} is still there, but {target} is what is read now",
                  file=sys.stderr)
            left = True
            continue
        staged = new / (child.name + ".moving")
        try:
            _copy_into(child, staged)
            os.replace(staged, target)
        except OSError as exc:
            print(f"dikte: could not move {child} to {target}: {exc}", file=sys.stderr)
            _remove(staged)
            left = True
            continue
        # The copy is the whole entry now; the original has nothing left to
        # be the only copy of.
        _remove(child)
    if not left:
        try:
            old.rmdir()
        except OSError:
            pass
    return not left


def sweep_temp(older_than=24 * 3600, root=None):
    """Delete Dikte's own leftovers from the temp directory: a recording
    orphaned by a crash between its making and its cleaning up, a meeting's
    or a file job's working directory, a prompt file nothing waited around
    to remove. Every temp file this program makes carries the one prefix,
    so that is all the sweep touches, and only what has sat for a day: the
    sweep runs at startup beside migrate(), and the youngest thing it can
    rightly meet is one boot old - nothing a running hand still holds is
    taken, here or in another account sharing the temp directory.

    Two things are spared however old they are: the kept- name, which the
    worker gives a recording it had nowhere better to put, and any path in
    the recovery ledger - the paths a user was told their words are
    sitting at, kept by config. A rename that failed leaves the scratch
    name on an advertised recording, so the name alone cannot be trusted
    to say what is leftover."""
    # config reads this module for its directories, so it can only be
    # imported once both are loaded - which, at the moment a sweep runs,
    # they are.
    import config as cfg

    spared = cfg.sweep_spares()
    root = pathlib.Path(root) if root is not None else pathlib.Path(tempfile.gettempdir())
    now = time.time()
    try:
        entries = list(root.glob("dikte-*"))
    except OSError:
        return
    for path in entries:
        # A recording that could move nowhere better is renamed under this
        # prefix by the worker and named to the user: it is the only copy of
        # what was said, and no age makes it the sweep's to take.
        if path.name.startswith("dikte-kept-"):
            continue
        # A ledger that cannot be read says nothing about which recordings
        # a user was told about: every one of them stays this time, and
        # only the rest of the leftovers go.
        if spared is None and path.suffix.lower() == ".wav":
            continue
        try:
            if spared and str(path.resolve()) in spared:
                continue
            if now - path.stat().st_mtime <= older_than:
                continue
            _remove(path)
        except OSError:
            pass


def migrate(platform=None, home=None):
    """Move what an earlier Dikte left in the old places to the new ones.

    The (old, new) pairs that moved whole. Run before anything is read, on
    every start: a start that finds nothing in the old places costs three
    directory checks.
    """
    moved = []
    current = (*directories(platform), cache_dir(platform))
    for old, new in zip(former(platform, home), current):
        if not old.is_dir() or old == new:
            continue
        try:
            whole = _move_into(old, new)
        except OSError as exc:
            print(f"dikte: could not move {old} to {new}: {exc}", file=sys.stderr)
            continue
        if whole:
            moved.append((old, new))
    return moved


CONFIG_DIR, DATA_DIR = directories()
CACHE_DIR = cache_dir()
