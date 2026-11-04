"""GNOME/KDE global-shortcut installation plus a built-in evdev listener."""

import ast
import collections
import glob
import os
import pathlib
import re
import select
import shutil
import struct
import subprocess
import sys
import threading
import time

from PyQt6.QtCore import QObject, pyqtSignal

import spawn
from i18n import t

OWNER = "io.github.sertansipahitr.dikte"
SOURCE_ROOT = pathlib.Path(__file__).resolve().parent
DESKTOP_ID = f"{OWNER}-toggle.desktop"
CANCEL_DESKTOP_ID = f"{OWNER}-cancel.desktop"
MEETING_DESKTOP_ID = f"{OWNER}-meeting.desktop"
ASK_DESKTOP_ID = f"{OWNER}-ask.desktop"
PAUSE_DESKTOP_ID = f"{OWNER}-pause.desktop"
ASSIST_DESKTOP_ID = f"{OWNER}-assist.desktop"
APPLICATIONS_DIR = pathlib.Path.home() / ".local/share/applications"
DESKTOP_FILE = APPLICATIONS_DIR / DESKTOP_ID
SHORTCUTS_FILE = pathlib.Path.home() / ".config/kglobalshortcutsrc"
GNOME_MEDIA_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys"
GNOME_BINDING_SCHEMA = "org.gnome.settings-daemon.plugins.media-keys.custom-keybinding"

Shortcut = collections.namedtuple("Shortcut", "verb desktop_id name setting fallback")

# The key the application is unusable without, and the one thing about it that
# is not the same on both platforms.
#
# The evdev listener does not swallow a combination: the focused application
# sees Ctrl+Space too, so sharing it with Excel or an editor costs neither of
# them anything. RegisterHotKey does swallow it, so whatever is chosen here is
# taken away from every other program for as long as Dikte runs. That rules
# out Ctrl+Space, which is a column in Excel and a completion in most editors,
# both reached constantly while typing. Ctrl+J costs a download pane in a
# browser and an alignment in a word processor: occasional, and both still on
# a menu.
DEFAULT_TOGGLE = "Ctrl+J" if sys.platform == "win32" else "Ctrl+Space"

# The same argument for discarding one, and next to the key that starts it.
# Ctrl+Alt+Space is a combination other programs on Windows do register, and a
# default that RegisterHotKey turns down is an error message on every start
# about a shortcut nobody chose.
DEFAULT_CANCEL = "Ctrl+Alt+J" if sys.platform == "win32" else "Ctrl+Alt+Space"

# Every global shortcut in one place, because there are six of them and the
# command line, the settings window and the installer each used to carry their
# own copy of the list. `fallback` is what to register when the setting is
# empty: only the toggle has one, since it is the key the application is
# unusable without.
SHORTCUTS = {
    "toggle": Shortcut("toggle", DESKTOP_ID, "Dikte (sertansipahitr): start/stop recording",
                       "shortcut", DEFAULT_TOGGLE),
    "cancel": Shortcut("cancel", CANCEL_DESKTOP_ID, "Dikte (sertansipahitr): discard the recording",
                       "cancel_shortcut", ""),
    "ask": Shortcut("ask", ASK_DESKTOP_ID, "Dikte (sertansipahitr): ask Claude Code",
                    "assistant_shortcut", ""),
    "meeting": Shortcut("meeting", MEETING_DESKTOP_ID,
                        "Dikte (sertansipahitr): start/end a meeting recording",
                        "meeting_shortcut", ""),
    "pause": Shortcut("pause", PAUSE_DESKTOP_ID,
                      "Dikte (sertansipahitr): pause/resume the recording", "pause_shortcut", ""),
    "assist": Shortcut("assist", ASSIST_DESKTOP_ID,
                       "Dikte (sertansipahitr): ask about the selected text",
                       "selection_assist_shortcut", ""),
}

# --- evdev key codes (linux/input-event-codes.h) --------------------------

EV_KEY = 0x01
KEYS = {
    "space": 57, "tab": 15, "enter": 28, "return": 28, "esc": 1, "escape": 1,
    "backspace": 14, "insert": 110, "delete": 111, "home": 102, "end": 107,
    "pgup": 104, "pgdown": 109, "up": 103, "down": 108, "left": 105, "right": 106,
    "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
    "q": 16, "w": 17, "e": 18, "r": 19, "t": 20, "y": 21, "u": 22, "i": 23, "o": 24,
    "p": 25, "a": 30, "s": 31, "d": 32, "f": 33, "g": 34, "h": 35, "j": 36, "k": 37,
    "l": 38, "z": 44, "x": 45, "c": 46, "v": 47, "b": 48, "n": 49, "m": 50,
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64, "f7": 65, "f8": 66,
    "f9": 67, "f10": 68, "f11": 87, "f12": 88,
}
MODS = {
    "ctrl": (29, 97), "control": (29, 97),
    "shift": (42, 54),
    "alt": (56, 100),
    "meta": (125, 126), "super": (125, 126),
}
ALL_MOD_CODES = {code for pair in MODS.values() for code in pair}


def parse_shortcut(text):
    """'Ctrl+Space' -> ({'ctrl'}, 57), or (None, None) when unparsable."""
    parts = [p.strip().lower() for p in str(text).split("+") if p.strip()]
    if not parts:
        return None, None
    mods, key = set(), None
    for part in parts:
        if part in MODS:
            mods.add("ctrl" if part == "control" else "super" if part == "meta" else part)
        else:
            key = KEYS.get(part)
            if key is None:
                return None, None
    if key is None:
        return None, None
    return mods, key


# --- Windows --------------------------------------------------------------

# What RegisterHotKey takes in place of the evdev codes above. MOD_NOREPEAT is
# not a modifier anybody types: without it a held combination fires as fast as
# the key repeats, which starts and stops a recording over and over.
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 0x0001, 0x0002, 0x0004, 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
PM_REMOVE = 0x0001

WINDOWS_MODS = {
    "ctrl": MOD_CONTROL, "control": MOD_CONTROL, "shift": MOD_SHIFT,
    "alt": MOD_ALT, "meta": MOD_WIN, "super": MOD_WIN,
}

# The same keys KEYS holds, as virtual key codes. A test keeps the two in step,
# because a key the settings window offers and this cannot register is a
# shortcut somebody sets and then finds does nothing at all.
WINDOWS_KEYS = {
    "space": 0x20, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "insert": 0x2D,
    "delete": 0x2E, "home": 0x24, "end": 0x23, "pgup": 0x21, "pgdown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    **{str(digit): 0x30 + digit for digit in range(10)},
    **{chr(ord("a") + step): 0x41 + step for step in range(26)},
    **{f"f{number}": 0x6F + number for number in range(1, 13)},
}


def parse_shortcut_windows(text):
    """'Ctrl+Space' -> (modifier flags, virtual key), or (None, None)."""
    parts = [part.strip().lower() for part in str(text).split("+") if part.strip()]
    if not parts:
        return None, None
    mods, key = MOD_NOREPEAT, None
    for part in parts:
        if part in WINDOWS_MODS:
            mods |= WINDOWS_MODS[part]
        else:
            key = WINDOWS_KEYS.get(part)
            if key is None:
                return None, None
    if key is None:
        return None, None
    return mods, key


_USER32 = None


def _user32():
    """user32, loaded once.

    The peek that waits for a key press asks for this several times a second
    for as long as the application runs, and the answer is the same library
    every time. The loop itself costs no measurable processor time and is
    left alone; building a fresh handle for it was the part worth not doing.
    """
    global _USER32
    if _USER32 is not None:
        return _USER32

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int,
                                      wintypes.UINT, wintypes.UINT]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wintypes.BOOL
    user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                    wintypes.UINT, wintypes.UINT, wintypes.UINT]
    user32.PeekMessageW.restype = wintypes.BOOL
    _USER32 = user32
    return user32


def _register_hotkey_windows(ident, mods, key):
    """Claim one combination for this thread. False when somebody else has it.

    A null window means the message lands on the queue of the thread that
    registered, which is why every one of these runs on the listener's own
    thread rather than where start() was called.
    """
    return bool(_user32().RegisterHotKey(None, ident, mods, key))


def _unregister_hotkey_windows(ident):
    _user32().UnregisterHotKey(None, ident)


def _next_hotkey_windows(timeout):
    """The id of a combination that was pressed, or None once `timeout` is up.

    Peeking rather than waiting, so that stop() does not sit behind a call that
    only comes back when somebody presses a key.
    """
    import ctypes
    from ctypes import wintypes

    user32 = _user32()
    message = wintypes.MSG()
    deadline = time.monotonic() + timeout
    while True:
        if user32.PeekMessageW(ctypes.byref(message), None,
                               WM_HOTKEY, WM_HOTKEY, PM_REMOVE):
            return int(message.wParam)
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.01)


class WindowsHotkey(QObject):
    """Catches global shortcuts through RegisterHotKey.

    Unlike the evdev listener this does swallow the key, so the focused
    application never sees the combination, and it needs no group membership
    or device permission to work.
    """

    triggered = pyqtSignal(str)   # the name the binding was registered under
    failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = None
        self._stop = threading.Event()
        self._bindings = []   # (id, name, shortcut, mods, key)

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self, bindings):
        """`bindings` is {name: 'Ctrl+Space'}; an empty combination is skipped.

        True once there is something to listen for. Whether the combination
        was free is not known yet and cannot be: RegisterHotKey has to run on
        the thread its messages arrive on, so a combination another program
        already holds is reported through `failed` from there.
        """
        self.stop()
        wanted = []
        for name, shortcut in bindings.items():
            if not shortcut:
                continue
            mods, key = parse_shortcut_windows(shortcut)
            if key is None:
                self.failed.emit(
                    t("Could not parse the shortcut: {shortcut}", shortcut=shortcut)
                )
                continue
            wanted.append((len(wanted) + 1, name, shortcut, mods, key))
        if not wanted:
            return False
        self._bindings = wanted
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, args=(wanted,),
                                        daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        self._thread = None

    def _loop(self, wanted):
        held = {}
        for ident, name, shortcut, mods, key in wanted:
            if _register_hotkey_windows(ident, mods, key):
                held[ident] = name
            else:
                self.failed.emit(t(
                    "{shortcut} is already taken by another program.",
                    shortcut=shortcut))
        try:
            while not self._stop.is_set():
                ident = _next_hotkey_windows(0.15)
                if ident in held:
                    self.triggered.emit(held[ident])
        finally:
            for ident in held:
                _unregister_hotkey_windows(ident)


# --- built-in listener ----------------------------------------------------

class EvdevHotkey(QObject):
    """Catches global shortcuts by reading /dev/input directly.

    It does not swallow the key; the focused application sees the combination
    too. This is the fallback that works before the KDE shortcut goes live.
    """

    triggered = pyqtSignal(str)   # the name the binding was registered under
    failed = pyqtSignal(str)

    EVENT_FMT = "llHHi"
    EVENT_SIZE = struct.calcsize(EVENT_FMT)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = None
        self._stop = threading.Event()
        self._bindings = {}   # key code -> [(mods, name)]

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self, bindings):
        """`bindings` is {name: 'Ctrl+Space'}; an empty combination is skipped."""
        self.stop()
        parsed = {}
        for name, shortcut in bindings.items():
            if not shortcut:
                continue
            mods, key = parse_shortcut(shortcut)
            if key is None:
                self.failed.emit(
                    t("Could not parse the shortcut: {shortcut}", shortcut=shortcut)
                )
                continue
            parsed.setdefault(key, []).append((mods, name))
        if not parsed:
            return False
        devices = self._open_devices()
        if not devices:
            self.failed.emit(t(
                "Cannot read /dev/input. Your user needs to be in the 'input' group:\n"
                "  sudo usermod -aG input $USER   (then log out and back in)"
            ))
            return False
        self._bindings = parsed
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, args=(devices,), daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.5)
        self._thread = None

    def _open_devices(self):
        fds = []
        for path in sorted(glob.glob("/dev/input/event*")):
            try:
                fds.append(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
            except OSError:
                continue
        return fds

    def _loop(self, fds):
        held = set()
        try:
            while not self._stop.is_set():
                # Short enough that stop() does not stall its caller waiting for
                # the read to come back around.
                ready, _, _ = select.select(fds, [], [], 0.15)
                for fd in ready:
                    try:
                        data = os.read(fd, self.EVENT_SIZE * 64)
                    except (BlockingIOError, OSError):
                        continue
                    for offset in range(0, len(data) - self.EVENT_SIZE + 1, self.EVENT_SIZE):
                        _s, _us, etype, code, value = struct.unpack(
                            self.EVENT_FMT, data[offset:offset + self.EVENT_SIZE]
                        )
                        if etype != EV_KEY:
                            continue
                        if code in ALL_MOD_CODES:
                            held.add(code) if value else held.discard(code)
                        elif value == 1:
                            for mods, name in self._bindings.get(code, ()):
                                if self._mods_match(held, mods):
                                    self.triggered.emit(name)
        finally:
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass

    @staticmethod
    def _mods_match(held, wanted):
        # MODS lists each modifier under two names and parse_shortcut keeps
        # "ctrl" and "super", so those are the two names read here.
        for name, codes in MODS.items():
            if name in ("control", "meta"):
                continue
            pressed = any(code in held for code in codes)
            if pressed != (name in wanted):
                return False
        return True


# --- the desktop's own shortcut -------------------------------------------

def _gnome():
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    return "gnome" in desktop and shutil.which("gsettings") is not None


def _gnome_path(desktop_id):
    name = re.sub(r"[^a-zA-Z0-9_-]+", "-", desktop_id.removesuffix(".desktop"))
    return f"/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/{name}/"


def _legacy_id(desktop_id):
    prefix = f"{OWNER}-"
    return "dikte-" + desktop_id[len(prefix):] if desktop_id.startswith(prefix) else ""


def _expected_command(desktop_id):
    spec = next((item for item in SHORTCUTS.values()
                 if item.desktop_id == desktop_id), None)
    if spec is None:
        return None
    import ipc
    return ipc.command_for(spec.verb)


def gnome_accelerator(shortcut):
    """Translate Qt-style Ctrl+Alt+A into GNOME's <Primary><Alt>a syntax."""
    parts = [part.strip() for part in str(shortcut).split("+") if part.strip()]
    modifiers = []
    key = ""
    names = {
        "ctrl": "<Primary>", "control": "<Primary>",
        "alt": "<Alt>", "shift": "<Shift>",
        "super": "<Super>", "meta": "<Super>",
    }
    for part in parts:
        modifier = names.get(part.lower())
        if modifier:
            if modifier not in modifiers:
                modifiers.append(modifier)
        else:
            key = part.lower() if len(part) == 1 else part
    return "".join(modifiers) + key if key else ""


def display_accelerator(accelerator):
    """Translate a GNOME accelerator back to the form shown in Dikte."""
    text = str(accelerator)
    parts = []
    for token, label in (("<Primary>", "Ctrl"), ("<Control>", "Ctrl"),
                         ("<Alt>", "Alt"), ("<Shift>", "Shift"),
                         ("<Super>", "Super")):
        if token.lower() in text.lower():
            parts.append(label)
            text = re.sub(re.escape(token), "", text, flags=re.IGNORECASE)
    key = text.strip()
    if len(key) == 1:
        key = key.upper()
    if key:
        parts.append(key)
    return "+".join(parts)


def _gsettings(*args, check=True):
    return subprocess.run(
        ["gsettings", *args], capture_output=True, text=True, timeout=10, check=check,
        creationflags=spawn.NO_WINDOW,
    )


def _gsettings_array(value):
    """Parse a gsettings string-array, including the empty `@as []` form."""
    text = str(value).strip()
    if text.startswith("@as "):
        text = text[4:].strip()
    parsed = ast.literal_eval(text) if text else []
    if not isinstance(parsed, (list, tuple)):
        raise ValueError(f"not a string array: {value}")
    return list(parsed)


def install_gnome_shortcut(shortcut, exec_command,
                           name="Dikte (sertansipahitr): start/stop recording",
                           desktop_id=DESKTOP_ID):
    path = _gnome_path(desktop_id)
    try:
        current = _gsettings(
            "get", GNOME_MEDIA_SCHEMA, "custom-keybindings"
        ).stdout.strip()
        paths = _gsettings_array(current)
        schema = f"{GNOME_BINDING_SCHEMA}:{path}"
        if path in paths:
            existing_name = ast.literal_eval(
                _gsettings("get", schema, "name").stdout.strip())
            existing_command = ast.literal_eval(
                _gsettings("get", schema, "command").stdout.strip())
            if (not str(existing_name).startswith("Dikte (sertansipahitr): ") or
                    existing_command != exec_command):
                return False, t("A different application owns this shortcut")
        if path not in paths:
            paths.append(path)
            _gsettings("set", GNOME_MEDIA_SCHEMA, "custom-keybindings", repr(paths))
        _gsettings("set", schema, "name", repr(name))
        _gsettings("set", schema, "command", repr(exec_command))
        accelerator = gnome_accelerator(shortcut)
        if not accelerator:
            raise ValueError(t("Could not parse the shortcut: {shortcut}",
                               shortcut=shortcut))
        _gsettings("set", schema, "binding", repr(accelerator))
        # This fork used unqualified `dikte-*.desktop` paths before it had an
        # application namespace. Retire one only when its command still names
        # this checkout; an upstream or other checkout keeps its binding.
        legacy_id = _legacy_id(desktop_id)
        legacy_path = _gnome_path(legacy_id) if legacy_id else ""
        if legacy_path in paths:
            old_schema = f"{GNOME_BINDING_SCHEMA}:{legacy_path}"
            old_command = ast.literal_eval(
                _gsettings("get", old_schema, "command").stdout.strip())
            if old_command == exec_command:
                paths.remove(legacy_path)
                _gsettings("set", GNOME_MEDIA_SCHEMA, "custom-keybindings",
                           repr(paths))
    except (ValueError, SyntaxError, subprocess.SubprocessError, OSError) as exc:
        return False, t("Could not register the GNOME shortcut: {error}", error=exc)
    return True, t("Shortcut saved: {shortcut}", shortcut=shortcut)


def remove_gnome_shortcut(desktop_id=DESKTOP_ID):
    path = _gnome_path(desktop_id)
    try:
        current = _gsettings(
            "get", GNOME_MEDIA_SCHEMA, "custom-keybindings"
        ).stdout.strip()
        paths = _gsettings_array(current)
        if path in paths:
            schema = f"{GNOME_BINDING_SCHEMA}:{path}"
            name = ast.literal_eval(_gsettings("get", schema, "name").stdout.strip())
            command = ast.literal_eval(
                _gsettings("get", schema, "command").stdout.strip())
            if (not str(name).startswith("Dikte (sertansipahitr): ") or
                    command != _expected_command(desktop_id)):
                return
            paths.remove(path)
            _gsettings("set", GNOME_MEDIA_SCHEMA, "custom-keybindings", repr(paths))
    except (ValueError, SyntaxError, subprocess.SubprocessError, OSError):
        pass


def _remove_legacy_gnome_shortcut(desktop_id, exec_command):
    legacy_id = _legacy_id(desktop_id)
    if not legacy_id or exec_command is None:
        return
    path = _gnome_path(legacy_id)
    try:
        paths = _gsettings_array(_gsettings(
            "get", GNOME_MEDIA_SCHEMA, "custom-keybindings").stdout.strip())
        if path not in paths:
            return
        schema = f"{GNOME_BINDING_SCHEMA}:{path}"
        command = ast.literal_eval(_gsettings(
            "get", schema, "command").stdout.strip())
        if command == exec_command:
            paths.remove(path)
            _gsettings("set", GNOME_MEDIA_SCHEMA, "custom-keybindings", repr(paths))
    except (ValueError, SyntaxError, subprocess.SubprocessError, OSError):
        pass


def gnome_shortcut_status(desktop_id=DESKTOP_ID):
    path = _gnome_path(desktop_id)
    try:
        current = _gsettings(
            "get", GNOME_MEDIA_SCHEMA, "custom-keybindings"
        ).stdout.strip()
        paths = _gsettings_array(current)
        if path not in paths:
            return None
        value = _gsettings(
            "get", f"{GNOME_BINDING_SCHEMA}:{path}", "binding"
        ).stdout.strip()
        accelerator = ast.literal_eval(value)
        return display_accelerator(accelerator) if accelerator else None
    except (ValueError, SyntaxError, subprocess.SubprocessError, OSError):
        return None


def listener(parent=None):
    """The thing that catches the shortcuts, whichever one this platform has."""
    return (WindowsHotkey(parent) if sys.platform == "win32"
            else EvdevHotkey(parent))


def parses(text):
    """Whether the thing that catches keys here can make sense of that.

    Nothing used to ask. A combination naming a key this platform has no code
    for saved, reported success, and then did nothing at all - which reads as
    a shortcut that was set and is broken rather than one that was refused.
    """
    parser = parse_shortcut_windows if sys.platform == "win32" else parse_shortcut
    _mods, key = parser(text)
    return key is not None


def installable():
    """Whether there is a register to put a shortcut into.

    A Linux desktop keeps one and what goes in outlives the application.
    Windows has none: a shortcut is held by the running process through
    RegisterHotKey and goes away with it, so there is nothing to install,
    nothing to remove, and nothing that could be reported as registered.
    """
    return sys.platform != "win32"


def listener_required():
    """Whether the built-in listener is the only thing that can catch a key.

    On Linux it is a fallback: KDE and GNOME each keep a register of global
    shortcuts, and once the entry there goes live the listener is turned off
    for doubling every key press. Windows has no such register, so turning the
    listener off would be turning the shortcuts off.
    """
    return sys.platform == "win32"


def install_shortcut(shortcut, exec_command, name="Dikte (sertansipahitr): start/stop recording",
                     desktop_id=DESKTOP_ID):
    """Register the combination with the desktop, where there is one to ask.

    Windows has no such register. A shortcut there is held by the running
    application through RegisterHotKey and goes away with it, so there is
    nothing to install and nothing that would outlive this process.
    """
    if sys.platform == "win32":
        return True, ""
    if _gnome():
        return install_gnome_shortcut(shortcut, exec_command, name, desktop_id)
    return install_kde_shortcut(shortcut, exec_command, name, desktop_id)


def remove_shortcut(desktop_id=DESKTOP_ID):
    if sys.platform == "win32":
        return
    if _gnome():
        remove_gnome_shortcut(desktop_id)
        _remove_legacy_gnome_shortcut(desktop_id, _expected_command(desktop_id))
    else:
        remove_kde_shortcut(desktop_id)
        _remove_legacy_kde_shortcut(desktop_id, _expected_command(desktop_id))


def shortcut_status(desktop_id=DESKTOP_ID):
    """What the desktop has registered, or None when nothing has."""
    if sys.platform == "win32":
        return None
    return (gnome_shortcut_status(desktop_id) if _gnome()
            else kde_shortcut_status(desktop_id))


def desktop_name():
    if sys.platform == "win32":
        return "Windows"
    return "GNOME" if _gnome() else "KDE"


# --- KDE ------------------------------------------------------------------

def _owns_kde_shortcut(path):
    """Only a regular desktop file carrying this fork's marker is ours."""
    if path.is_symlink() or not path.is_file():
        return False
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        return (f"X-Dikte-Owner={OWNER}" in lines and
                f"X-Dikte-Source={SOURCE_ROOT}" in lines)
    except OSError:
        return False


def _legacy_kde_owned(path, exec_command):
    if path.is_symlink() or not path.is_file():
        return False
    try:
        return f"Exec={exec_command}" in path.read_text(
            encoding="utf-8").splitlines()
    except OSError:
        return False


def _remove_legacy_kde_shortcut(desktop_id, exec_command):
    legacy_id = _legacy_id(desktop_id)
    legacy_file = APPLICATIONS_DIR / legacy_id if legacy_id else None
    if not legacy_file or exec_command is None or not _legacy_kde_owned(
            legacy_file, exec_command):
        return
    try:
        legacy_file.unlink()
    except OSError:
        return
    for key in ("_launch", "_k_friendly_name"):
        try:
            subprocess.run(
                ["kwriteconfig6", "--notify", "--file", "kglobalshortcutsrc",
                 "--group", "services", "--group", legacy_id,
                 "--key", key, "--delete"],
                capture_output=True, timeout=10,
                creationflags=spawn.NO_WINDOW,
            )
        except (subprocess.SubprocessError, OSError):
            pass


def install_kde_shortcut(shortcut, exec_command, name="Dikte (sertansipahitr): start/stop recording",
                         desktop_id=DESKTOP_ID):
    """Write the desktop file and the kglobalshortcutsrc entry.

    KWin only reads that file at startup, so the entry goes live after the next
    login. Returns (True, message) or (False, error).
    """
    desktop_file = APPLICATIONS_DIR / desktop_id
    try:
        desktop_file.parent.mkdir(parents=True, exist_ok=True)
        if desktop_file.is_symlink() or (desktop_file.exists() and
                not _owns_kde_shortcut(desktop_file)):
            return False, t("A different application owns this shortcut")
        desktop_file.write_text(
            "[Desktop Entry]\n"
            f"Exec={exec_command}\n"
            f"Name={name}\n"
            f"X-Dikte-Owner={OWNER}\n"
            f"X-Dikte-Source={SOURCE_ROOT}\n"
            "NoDisplay=true\n"
            "StartupNotify=false\n"
            "Type=Application\n"
            "X-KDE-GlobalAccel-CommandShortcut=true\n",
            encoding="utf-8",
        )
    except OSError as exc:
        return False, t("Could not write the desktop file: {error}", error=exc)

    try:
        subprocess.run(
            ["kwriteconfig6", "--notify", "--file", "kglobalshortcutsrc",
             "--group", "services", "--group", desktop_id,
             "--key", "_launch", shortcut],
            capture_output=True, text=True, timeout=10, check=True,
            creationflags=spawn.NO_WINDOW,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        return False, t("Could not write kglobalshortcutsrc: {error}", error=exc)

    _remove_legacy_kde_shortcut(desktop_id, exec_command)

    return True, t(
        "Shortcut saved: {shortcut}\nKWin only reads this file at startup, so it "
        "will not fire until you log out and back in. To use it right away, turn "
        "on the built-in listener.",
        shortcut=shortcut,
    )


def remove_kde_shortcut(desktop_id=DESKTOP_ID):
    desktop_file = APPLICATIONS_DIR / desktop_id
    if not _owns_kde_shortcut(desktop_file):
        return
    try:
        desktop_file.unlink(missing_ok=True)
    except OSError:
        pass
    # kwriteconfig6 deletes keys rather than groups, so both of the ones KDE
    # keeps in there go and the empty group is left behind harmlessly.
    for key in ("_launch", "_k_friendly_name"):
        try:
            subprocess.run(
                ["kwriteconfig6", "--notify", "--file", "kglobalshortcutsrc",
                 "--group", "services", "--group", desktop_id,
                 "--key", key, "--delete"],
                capture_output=True, timeout=10,
                creationflags=spawn.NO_WINDOW,
            )
        except (subprocess.SubprocessError, OSError):
            pass


def kde_shortcut_status(desktop_id=DESKTOP_ID):
    """The registered shortcut, or None."""
    if not _owns_kde_shortcut(APPLICATIONS_DIR / desktop_id):
        return None
    try:
        text = SHORTCUTS_FILE.read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.search(
        r"\[services\]\[" + re.escape(desktop_id) + r"\]\n_launch=([^\n]*)", text
    )
    if not match:
        return None
    value = match.group(1).split("\t")[0].strip()
    return value or None


def conflicting_shortcuts(shortcut, desktop_id=DESKTOP_ID):
    """Names of other KDE entries bound to the same combination.

    Empty on Windows, where there is no list of everybody's shortcuts to read.
    RegisterHotKey refusing the combination is the only notice another
    program's claim on it ever gives, and the listener reports that.
    """
    if sys.platform == "win32":
        return []
    try:
        text = SHORTCUTS_FILE.read_text(encoding="utf-8")
    except OSError:
        return []
    legacy_id = _legacy_id(desktop_id)
    legacy_owned = False
    if legacy_id and (APPLICATIONS_DIR / legacy_id).is_file():
        command = _expected_command(desktop_id)
        if command is not None:
            legacy_owned = _legacy_kde_owned(
                APPLICATIONS_DIR / legacy_id, command)
    hits, section = [], ""
    for line in text.splitlines():
        if line.startswith("["):
            section = line.strip("[]").replace("][", " / ")
            continue
        if ("=" not in line or desktop_id in section or
                (legacy_owned and section.endswith(" / " + legacy_id))):
            continue
        key, _, value = line.partition("=")
        if shortcut.lower() in value.lower().split(","):
            hits.append(f"{section} → {key}")
        elif any(shortcut.lower() == part.strip().lower()
                 for part in re.split(r"[,\t]", value)):
            hits.append(f"{section} → {key}")
    return hits
