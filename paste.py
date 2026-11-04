"""Clipboard and key injection, through whichever pair of programs is here.

A Wayland session has wl-clipboard and ydotool, an X11 one has xclip and
xdotool, and a session is one or the other. Which it is gets decided in one
place, and each desktop is a small group of functions below it: another desktop,
or another operating system, adds a group and a line to the chooser rather than
a branch inside every function here.
"""

import collections
import os
import shutil
import subprocess
import sys
import threading
import time

import spawn
from i18n import t

# A dictation, a command to the agent and a question about the selection can
# reach for the clipboard at the same moment. Each use is several steps that
# must not interleave (read what is there, put ours there, press a key, put
# the old back), so they all take this one lock. Not re-entrant: none of them
# takes it twice.
effects_lock = threading.Lock()

# Linux input event codes (linux/input-event-codes.h), which is what ydotool
# takes. They are also the list of keys a paste shortcut may be built from, so
# xdotool is held to the same table rather than being handed the text as typed.
KEYCODES = {
    "ctrl": 29, "control": 29, "shift": 42, "alt": 56, "super": 125, "meta": 125,
    "v": 47, "insert": 110, "enter": 28, "return": 28,
}

# xdotool speaks X keysyms, which spell some of those differently.
KEYSYMS = {"control": "ctrl", "meta": "super", "insert": "Insert",
           "enter": "Return", "return": "Return"}


class PasteError(Exception):
    pass


# The keys that press nothing on their own.
MODIFIERS = frozenset(("ctrl", "control", "shift", "alt", "super", "meta"))


def valid_shortcut(shortcut):
    """Whether a shortcut presses a key at all: every part one we know, and
    at least one of them not a modifier. "ctrl+" would press Ctrl and call
    it a paste."""
    try:
        keys = _keys(shortcut)
    except PasteError:
        return False
    return any(key not in MODIFIERS for key in keys)


def _keys(shortcut):
    """'Ctrl+V' -> ['ctrl', 'v'], every one of them a key we know."""
    parts = [key.strip().lower() for key in str(shortcut).split("+") if key.strip()]
    for key in parts:
        if key not in KEYCODES:
            raise PasteError(t("Unknown key: {key}", key=key))
    return parts


def _ydotool_command(shortcut):
    """ydotool wants a press event per key, then a release in reverse."""
    codes = [KEYCODES[key] for key in _keys(shortcut)]
    return ["ydotool", "key", *[f"{code}:1" for code in codes],
            *[f"{code}:0" for code in reversed(codes)]]


def _xdotool_command(shortcut):
    """xdotool takes the whole combination as one argument."""
    keys = [KEYSYMS.get(key, key) for key in _keys(shortcut)]
    return ["xdotool", "key", "--clearmodifiers", "+".join(keys)]


Desktop = collections.namedtuple(
    "Desktop",
    # The two programs, the packages to install them from, how to build the key
    # press, and what else to say when the key press fails.
    "clipboard keyboard packages read_command copy_command key_command key_hint",
)

WAYLAND = Desktop(
    clipboard="wl-copy",
    keyboard="ydotool",
    packages="wl-clipboard and ydotool",
    read_command=["wl-paste", "--no-newline"],
    copy_command=["wl-copy"],
    key_command=_ydotool_command,
    key_hint="Is ydotoold running? (systemctl --user status ydotool)",
)

X11 = Desktop(
    clipboard="xclip",
    keyboard="xdotool",
    packages="xclip and xdotool",
    read_command=["xclip", "-selection", "clipboard", "-out"],
    copy_command=["xclip", "-selection", "clipboard", "-in"],
    key_command=_xdotool_command,
    key_hint="",
)


# --- Windows ---------------------------------------------------------------

# The same keys KEYCODES holds, in the numbers SendInput takes. The two tables
# are kept in step by a test: a key a shortcut may be spelled with and this
# cannot send is a shortcut that parses and then does nothing.
VIRTUAL_KEYS = {
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12,
    "super": 0x5B, "meta": 0x5B,
    "v": 0x56, "insert": 0x2D, "enter": 0x0D, "return": 0x0D,
}

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
KEYEVENTF_KEYUP = 0x0002
INPUT_KEYBOARD = 1


def _key_events_windows(shortcut):
    """[(virtual key, pressed)] for one combination.

    Down in the order written and up in reverse, which is what a focused
    application expects: letting go of Ctrl before V types a v into the
    document rather than pasting into it.
    """
    codes = [VIRTUAL_KEYS[key] for key in _keys(shortcut)]
    return ([(code, True) for code in codes]
            + [(code, False) for code in reversed(codes)])


_WIN32 = None


def _win32():
    """user32 and kernel32 with the signatures spelled out, loaded once.

    Every one of them, not only the ones that look like they matter: a handle
    left to default comes back as a 32 bit int, which on a 64 bit process is
    half a pointer, and the crash lands later in whatever is handed it.

    Built afresh for each clipboard operation before, which is a pair of
    LoadLibrary calls and a page of signatures per dictation for two handles
    that never change.
    """
    global _WIN32
    if _WIN32 is not None:
        return _WIN32

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.EnumClipboardFormats.argtypes = [wintypes.UINT]
    user32.EnumClipboardFormats.restype = wintypes.UINT
    user32.GetClipboardSequenceNumber.argtypes = []
    user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = wintypes.SHORT
    user32.GetClipboardOwner.argtypes = []
    user32.GetClipboardOwner.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL
    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    _WIN32 = (user32, kernel32)
    return _WIN32


def _clipboard_get_windows():
    """What is on the clipboard as text, or None.

    Only text. An image left on the clipboard is not handed back, and so is
    not put back afterwards either, which is the one thing the restore does
    not cover here.
    """
    import ctypes
    user32, kernel32 = _win32()
    # Waited for like every other opening: clipboard history and the
    # application that has just copied each hold it for a moment.
    if not _open_clipboard_windows(user32):
        raise OSError(ctypes.get_last_error(), "could not open the clipboard")
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return None
        try:
            return ctypes.c_wchar_p(pointer).value
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


CLIPBOARD_TRIES = 6
CLIPBOARD_WAIT = 0.03


def _open_clipboard_windows(user32):
    """Take the clipboard, waiting out whoever has it. False when nobody let go.

    Under a fifth of a second in total, which is shorter than the pause before
    the paste key goes in anyway.
    """
    for attempt in range(CLIPBOARD_TRIES):
        if user32.OpenClipboard(None):
            return True
        if attempt + 1 < CLIPBOARD_TRIES:
            time.sleep(CLIPBOARD_WAIT)
    return False


def _clipboard_set_windows(text):
    """Put text on the clipboard, which owns the memory once it has it.

    The block is allocated moveable and handed over rather than freed: the
    clipboard takes ownership, and freeing it here would be freeing what
    somebody else now holds.
    """
    import ctypes
    user32, kernel32 = _win32()
    # Sized by the buffer, not by the characters: a character outside the
    # BMP is two UTF-16 units, and counted as one it left the closing NUL
    # without a place in the block.
    buffer = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(buffer)
    block = kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
    if not block:
        raise OSError(ctypes.get_last_error(), "out of memory for the clipboard")
    pointer = kernel32.GlobalLock(block)
    if not pointer:
        raise OSError(ctypes.get_last_error(), "could not lock the clipboard block")
    ctypes.memmove(pointer, buffer, size)
    kernel32.GlobalUnlock(block)

    # Nobody owns that block until the clipboard takes it, so every way out
    # from here without handing it over has to give it back. Losing it is a
    # small leak, once per failed dictation, for as long as Dikte runs.
    taken = False
    try:
        # The clipboard is owned by one process at a time and something is
        # always taking it for a moment - a browser, a password manager, the
        # editor being pasted into. One refusal used to end the dictation.
        if not _open_clipboard_windows(user32):
            raise OSError(ctypes.get_last_error(), "could not open the clipboard")
        try:
            user32.EmptyClipboard()
            if not user32.SetClipboardData(CF_UNICODETEXT, block):
                raise OSError(ctypes.get_last_error(),
                              "could not set the clipboard")
            taken = True
        finally:
            user32.CloseClipboard()
    finally:
        if not taken:
            kernel32.GlobalFree(block)


def clipboard_formats():
    """The formats on the clipboard, in the order offered; [] when it is
    empty. OSError when it could not be opened. Windows only."""
    import ctypes
    user32, _kernel32 = _win32()
    if not _open_clipboard_windows(user32):
        raise OSError(ctypes.get_last_error(), "could not open the clipboard")
    try:
        formats = []
        current = user32.EnumClipboardFormats(0)
        while current:
            formats.append(current)
            current = user32.EnumClipboardFormats(current)
        return formats
    finally:
        user32.CloseClipboard()


def clipboard_sequence():
    """A number that moves on every write to the clipboard, by anybody."""
    user32, _kernel32 = _win32()
    return int(user32.GetClipboardSequenceNumber())


def clipboard_owner_pid():
    """The process whose window last wrote to the clipboard, or 0 when none
    did or it cannot be told: a program may write with no window at all."""
    import ctypes
    from ctypes import wintypes

    user32, _kernel32 = _win32()
    hwnd = user32.GetClipboardOwner()
    if not hwnd:
        return 0
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def clipboard_text():
    """The clipboard's text, or None when it holds none. OSError when it could
    not be opened."""
    return _clipboard_get_windows()


def empty_clipboard():
    import ctypes
    user32, _kernel32 = _win32()
    if not _open_clipboard_windows(user32):
        raise OSError(ctypes.get_last_error(), "could not open the clipboard")
    try:
        if not user32.EmptyClipboard():
            raise OSError(ctypes.get_last_error(), "could not empty the clipboard")
    finally:
        user32.CloseClipboard()


CF_ENHMETAFILE = 14
_GDI32 = None


def _gdi32():
    """gdi32, for the one GDI handle on a clipboard that can be copied out
    as bytes and made again from them: the enhanced metafile."""
    global _GDI32
    if _GDI32 is not None:
        return _GDI32

    import ctypes
    from ctypes import wintypes

    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    gdi32.GetEnhMetaFileBits.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p]
    gdi32.GetEnhMetaFileBits.restype = wintypes.UINT
    gdi32.SetEnhMetaFileBits.argtypes = [wintypes.UINT, ctypes.c_void_p]
    gdi32.SetEnhMetaFileBits.restype = wintypes.HANDLE
    gdi32.DeleteEnhMetaFile.argtypes = [wintypes.HANDLE]
    gdi32.DeleteEnhMetaFile.restype = wintypes.BOOL
    _GDI32 = gdi32
    return _GDI32


def clipboard_blocks(formats):
    """Each of `formats` as (format, bytes), in one opening of the clipboard.

    A block of memory is copied out whole, the enhanced metafile as its bits.
    OSError when the clipboard could not be opened or one of them could not
    be read - its owner declined to render it, say: put back without it, the
    clipboard would not be what it was. Windows only.
    """
    import ctypes
    user32, kernel32 = _win32()
    if not _open_clipboard_windows(user32):
        raise OSError(ctypes.get_last_error(), "could not open the clipboard")
    try:
        blocks = []
        for fmt in formats:
            handle = user32.GetClipboardData(fmt)
            if not handle:
                raise OSError(ctypes.get_last_error(),
                              f"clipboard format {fmt} could not be read")
            if fmt == CF_ENHMETAFILE:
                gdi32 = _gdi32()
                size = gdi32.GetEnhMetaFileBits(handle, 0, None)
                buffer = ctypes.create_string_buffer(size)
                if not size or gdi32.GetEnhMetaFileBits(handle, size, buffer) != size:
                    raise OSError(ctypes.get_last_error(),
                                  "the metafile could not be read")
                blocks.append((fmt, buffer.raw))
                continue
            size = kernel32.GlobalSize(handle)
            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                raise OSError(ctypes.get_last_error(),
                              f"clipboard format {fmt} could not be locked")
            try:
                blocks.append((fmt, ctypes.string_at(pointer, size)))
            finally:
                kernel32.GlobalUnlock(handle)
        return blocks
    finally:
        user32.CloseClipboard()


def put_blocks(blocks):
    """Empty the clipboard and put `blocks` on it, in the order given.

    The clipboard owns every block it takes; one it refuses is given back
    here. OSError when it could not be opened or refused one, in which case
    whatever went on before stays on. Windows only.
    """
    import ctypes
    user32, kernel32 = _win32()
    if not _open_clipboard_windows(user32):
        raise OSError(ctypes.get_last_error(), "could not open the clipboard")
    try:
        if not user32.EmptyClipboard():
            raise OSError(ctypes.get_last_error(), "could not empty the clipboard")
        for fmt, data in blocks:
            if fmt == CF_ENHMETAFILE:
                gdi32 = _gdi32()
                bits = ctypes.create_string_buffer(data, len(data))
                handle = gdi32.SetEnhMetaFileBits(len(data), bits)
                if not handle:
                    raise OSError(ctypes.get_last_error(),
                                  "the metafile could not be made again")
                if not user32.SetClipboardData(fmt, handle):
                    gdi32.DeleteEnhMetaFile(handle)
                    raise OSError(ctypes.get_last_error(),
                                  "could not set the clipboard")
                continue
            # A block of nothing is not one GlobalAlloc hands out usably.
            block = kernel32.GlobalAlloc(GMEM_MOVEABLE, max(len(data), 1))
            if not block:
                raise OSError(ctypes.get_last_error(),
                              "out of memory for the clipboard")
            pointer = kernel32.GlobalLock(block)
            if not pointer:
                kernel32.GlobalFree(block)
                raise OSError(ctypes.get_last_error(),
                              "could not lock the clipboard block")
            ctypes.memmove(pointer, data, len(data))
            kernel32.GlobalUnlock(block)
            if not user32.SetClipboardData(fmt, block):
                kernel32.GlobalFree(block)
                raise OSError(ctypes.get_last_error(), "could not set the clipboard")
    finally:
        user32.CloseClipboard()


def registered_format(name):
    """The number Windows gave a named clipboard format, 0 when it would not."""
    user32, _kernel32 = _win32()
    return int(user32.RegisterClipboardFormatW(name))


def key_down(code):
    """Whether the key with this virtual-key code is held down right now."""
    user32, _kernel32 = _win32()
    return bool(user32.GetAsyncKeyState(code) & 0x8000)


def _send_key_events_windows(events):
    """Send key events; the number of them that went in.

    SendInput reports how many it accepted, and a zero is the interesting
    answer: a window running as administrator refuses input from a process
    that is not, and nothing else says so.
    """
    import ctypes
    from ctypes import wintypes

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG))]

    class MOUSEINPUT(ctypes.Structure):
        """Never filled in, and it cannot be left out.

        SendInput checks the size of the structure it is handed against the one
        it was built with, and what sets that size is the largest member of the
        union rather than the one being used. A union holding only the keyboard
        half measures eight bytes short on a 64 bit process, and every call is
        refused with ERROR_INVALID_PARAMETER.
        """
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG))]

    class INPUT(ctypes.Structure):
        class _VALUE(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]
        _anonymous_ = ("value",)
        _fields_ = [("type", wintypes.DWORD), ("value", _VALUE)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT

    batch = (INPUT * len(events))()
    for slot, (code, pressed) in zip(batch, events):
        slot.type = INPUT_KEYBOARD
        slot.ki = KEYBDINPUT(wVk=code, wScan=0,
                             dwFlags=0 if pressed else KEYEVENTF_KEYUP,
                             time=0, dwExtraInfo=None)
    return user32.SendInput(len(batch), batch, ctypes.sizeof(INPUT))


def desktop():
    """The pair of programs this session's clipboard and keyboard go through.

    Read every time rather than settled at import: a session started before the
    display server was up would otherwise be stuck with the wrong answer, and a
    test would have nowhere to say which one it means.
    """
    if os.environ.get("XDG_SESSION_TYPE") == "x11":
        return X11
    if os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return X11
    return WAYLAND


# --- the clipboard ---------------------------------------------------------

def _read_clipboard_linux():
    here = desktop()
    if not shutil.which(here.read_command[0]):
        return None
    try:
        res = subprocess.run(here.read_command, capture_output=True, timeout=5,
                             creationflags=spawn.NO_WINDOW)
    except (subprocess.SubprocessError, OSError):
        return None
    return res.stdout if res.returncode == 0 else None


def _read_clipboard_windows():
    try:
        text = _clipboard_get_windows()
    except OSError:
        return None
    return None if text is None else text.encode("utf-8")


def read_clipboard():
    return (_read_clipboard_windows() if sys.platform == "win32"
            else _read_clipboard_linux())


def _run_copy(payload):
    """The clipboard owner forks to keep holding the selection; leaving its
    pipes open makes subprocess.run wait for EOF forever, hence DEVNULL."""
    return subprocess.run(
        desktop().copy_command,
        input=payload,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=spawn.NO_WINDOW,
        timeout=10,
    )


def _copy_linux(text):
    here = desktop()
    if not shutil.which(here.clipboard):
        raise PasteError(t("{tool} not found. Install {packages}.",
                           tool=here.clipboard, packages=here.packages))
    try:
        res = _run_copy(text.encode("utf-8"))
    except (subprocess.SubprocessError, OSError) as exc:
        raise PasteError(t("Could not copy to clipboard: {error}", error=exc)) from exc
    if res.returncode != 0:
        raise PasteError(t("{tool} exited with code {code}.",
                           tool=here.clipboard, code=res.returncode))


def _copy_windows(text):
    try:
        _clipboard_set_windows(text)
    except OSError as exc:
        raise PasteError(t("Could not copy to clipboard: {error}", error=exc)) from exc


def copy(text):
    return _copy_windows(text) if sys.platform == "win32" else _copy_linux(text)


def _copy_bytes_linux(data):
    if not shutil.which(desktop().clipboard):
        return
    try:
        _run_copy(data)
    except (subprocess.SubprocessError, OSError):
        pass


def _copy_bytes_windows(data):
    try:
        _clipboard_set_windows(data.decode("utf-8"))
    except (OSError, UnicodeDecodeError):
        pass


def copy_bytes(data):
    """Put back what was on the clipboard before. Never raises: it runs after
    the paste has already gone in, and failing here must not undo that."""
    if data is None:
        return
    return (_copy_bytes_windows(data) if sys.platform == "win32"
            else _copy_bytes_linux(data))


# How long to wait after the paste key before looking at the clipboard
# again. The target application reads the clipboard some time after the key
# press, not at the instant of it, so restoring sooner can put the old
# contents back before the paste has been read.
RESTORE_DELAY = 0.35


def restore(previous, expected):
    """Put the old clipboard back, only if it is still ours to replace.

    Never raises: the paste has already gone in, and failing here must not
    undo that. `expected` is the text this run copied, and the clipboard is
    read back after the wait: a clipboard manager, or whoever was pasted
    into, may have taken ownership while the key was going in, and writing
    the old contents over theirs is how a dictation eats somebody else's
    copy. When ownership moved - or nobody can say, because the read-back
    itself failed - the clipboard is left alone, which loses the user's old
    text but cannot destroy anyone's.
    """
    if previous is None:
        return
    time.sleep(RESTORE_DELAY)
    try:
        still_ours = read_clipboard() == expected.encode("utf-8")
    except OSError:
        still_ours = False
    if still_ours:
        copy_bytes(previous)


# --- the key press ---------------------------------------------------------

# How long to wait before the key goes in. The press lands in whatever has
# focus at that moment, and focus takes a moment to come back to the window
# being pasted into after the dictation started; too soon and the text is
# typed into the wrong window.
PRESS_DELAY = 0.12


def paste_ready():
    """Windows has nothing to install for this and nothing to find on a PATH:
    the clipboard and the key press are both the operating system's own."""
    if sys.platform == "win32":
        return True
    return shutil.which(desktop().keyboard) is not None


def _press_windows(shortcut, delay):
    import ctypes

    events = _key_events_windows(shortcut)   # before the wait, so a bad key is quick
    time.sleep(delay)                        # let focus come back
    try:
        sent = _send_key_events_windows(events)
    except OSError as exc:
        raise PasteError(t("Could not send the key press: {error}",
                           error=exc)) from exc
    if sent != len(events):
        # Which of the reasons it was matters, and the code is the only thing
        # that separates them: a window running as administrator refuses input
        # from a program that is not, and so does a locked screen, and so does
        # a structure Windows did not recognise.
        raise PasteError(t(
            "The key press was refused (error {code}, {sent} of {total} sent). "
            "A window running as administrator does not take one from a "
            "program that is not.",
            code=ctypes.get_last_error(), sent=sent, total=len(events)))


def _press_linux(shortcut, delay):
    here = desktop()
    if not paste_ready():
        raise PasteError(t("{tool} not found, cannot paste automatically.",
                           tool=here.keyboard))

    command = here.key_command(shortcut)
    time.sleep(delay)  # let the selection settle and focus come back
    try:
        res = subprocess.run(command, capture_output=True, text=True, timeout=10,
                             creationflags=spawn.NO_WINDOW)
    except (subprocess.SubprocessError, OSError) as exc:
        raise PasteError(t("Could not run {tool}: {error}",
                           tool=here.keyboard, error=exc)) from exc
    if res.returncode != 0:
        message = t("{tool} failed: {error}", tool=here.keyboard,
                    error=res.stderr.strip() or "unknown error")
        raise PasteError(f"{message}\n{t(here.key_hint)}" if here.key_hint
                         else message)


def press(shortcut="ctrl+v", delay=PRESS_DELAY):
    """Press a key combination, e.g. 'ctrl+v'."""
    return (_press_windows(shortcut, delay) if sys.platform == "win32"
            else _press_linux(shortcut, delay))
