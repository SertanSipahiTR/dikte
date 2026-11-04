"""The program behind the focused window, and the profile written for it.

A dictation is for one application: the chat that wants it informal and in
Turkish, the editor that wants the English terms left alone, the terminal
that pastes with another key. The profile is chosen as the recording starts,
by whatever has focus then, since that is the window the words are for
whatever has focus by the time they are pasted.

Only Windows knows the answer so far: the foreground window's process, by
the file name of its executable. Linux answers with nothing, which is the
general settings, until a KWin or X11 reader is written for it.
"""

import fnmatch
import os
import sys
import time

# Dikte's own windows: the settings window has focus while somebody reads
# the Profiles tab, and is not what they came there to name.
OURS = frozenset(("dikte.exe", "dikte-cli.exe", "python.exe", "pythonw.exe"))


def application():
    """The focused window's program by its file name, lower-cased ("code.exe"),
    or "" when nothing can be told."""
    if sys.platform != "win32":
        return ""
    return _application_windows()


def matching(profiles, application):
    """The first profile whose pattern fits the application, or None.

    The pattern is a glob ("*teams*", "code") held against the file name
    with and without its .exe, case aside: "code" is what somebody types
    for Code.exe, and on Linux there would be no extension to type. A row
    that is not a profile, from a config file edited by hand, is stepped
    over.
    """
    name = (application or "").strip().lower()
    if not name:
        return None
    stem = name[:-4] if name.endswith(".exe") else name
    for row in profiles or ():
        if not isinstance(row, dict):
            continue
        pattern = str(row.get("match") or "").strip().lower()
        if pattern and (fnmatch.fnmatchcase(name, pattern)
                        or fnmatch.fnmatchcase(stem, pattern)):
            return row
    return None


# --- Windows -----------------------------------------------------------------

# How long a window brought back gets to become the foreground one, looked at
# every BACK_POLL seconds.
BACK_WAIT = 0.4
BACK_POLL = 0.05
SW_RESTORE = 9

_sleep = time.sleep


def foreground_window():
    """The handle of the window that has the keyboard, 0 when none does or
    the platform cannot say."""
    if sys.platform != "win32":
        return 0
    return int(_foreground_window() or 0)


def foreground_pid():
    """The process of the window that has the keyboard, 0 when none does or
    the platform cannot say.

    A Store app's window is a frame owned by ApplicationFrameHost.exe, while
    the app itself runs, and writes to the clipboard, in a process of its
    own: the frame's process would say nothing about the app, so that is 0.
    """
    if sys.platform != "win32":
        return 0
    hwnd = _foreground_window()
    if not hwnd or _window_class(hwnd) == "ApplicationFrameWindow":
        return 0
    return _window_pid(hwnd)


def _window_pid(hwnd):
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                ctypes.POINTER(wintypes.DWORD)]
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _window_class(hwnd):
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    name = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, name, len(name))
    return name.value


def bring_forward(hwnd):
    """Give the keyboard back to `hwnd`: True once it is the foreground window.

    Called right after a click in one of Dikte's own windows, which is what
    lets Windows hand the foreground on. A window that is gone, or one
    Windows will not raise, is False, and nothing is pressed into whatever
    has the keyboard instead.
    """
    if sys.platform != "win32" or not hwnd or not _is_window(hwnd):
        return False
    _restore_if_minimised(hwnd)
    _set_foreground(hwnd)
    for _ in range(int(BACK_WAIT / BACK_POLL)):
        if _foreground_window() == hwnd:
            return True
        _sleep(BACK_POLL)
    return _foreground_window() == hwnd


def _user32():
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    return user32


def _is_window(hwnd):
    return bool(_user32().IsWindow(hwnd))


def _restore_if_minimised(hwnd):
    user32 = _user32()
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)


def _set_foreground(hwnd):
    _user32().SetForegroundWindow(hwnd)


def _foreground_window():
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    return user32.GetForegroundWindow() or 0


def _application_windows():
    import ctypes
    from ctypes import wintypes

    hwnd = _foreground_window()
    if not hwnd:
        # The desktop between two windows, or a locked screen.
        return ""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                ctypes.POINTER(wintypes.DWORD)]
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    # The one right that asks nothing of the other process: enough for its
    # path, and granted for a window running as administrator too.
    limited_information = 0x1000
    handle = kernel32.OpenProcess(limited_information, False, pid.value)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        path = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, path,
                                                    ctypes.byref(size)):
            return ""
        return os.path.basename(path.value).lower()
    finally:
        kernel32.CloseHandle(handle)
