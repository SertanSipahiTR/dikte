"""The clipboard and the key press, which is where a dictation actually lands.

Everything here shells out, so the tools are faked. What the tests hold onto is
the command line: a paste that presses the wrong keys, or in the wrong order,
types nothing and looks like a hang.

Both desktops owe the same promises, so those are written once and run against
each of them. A third one added to paste.py inherits the same list rather than
needing its own copy of it.
"""

import os
import subprocess
import unittest
from typing import ClassVar
from unittest import mock

import paste
from tests.support import (DikteTest, FakeCompleted, linux_only, only_these_tools,
                           windows_only)


@linux_only
class Chooser(DikteTest):
    """Which pair of programs this session's clipboard goes through."""

    def under(self, **env):
        with mock.patch.dict(os.environ, env, clear=True):
            return paste.desktop()

    def test_a_wayland_session(self):
        self.assertIs(self.under(XDG_SESSION_TYPE="wayland",
                                 WAYLAND_DISPLAY="wayland-0"), paste.WAYLAND)

    def test_an_x11_session(self):
        self.assertIs(self.under(XDG_SESSION_TYPE="x11", DISPLAY=":0"), paste.X11)

    def test_a_display_with_no_wayland_beside_it(self):
        self.assertIs(self.under(DISPLAY=":0"), paste.X11)

    def test_an_x11_display_under_wayland_is_still_wayland(self):
        """XWayland sets DISPLAY too; the session type is the one to believe."""
        self.assertIs(self.under(XDG_SESSION_TYPE="wayland",
                                 DISPLAY=":0", WAYLAND_DISPLAY="wayland-0"),
                      paste.WAYLAND)

    def test_nothing_set_at_all(self):
        self.assertIs(self.under(), paste.WAYLAND)


class DesktopContract:
    """What both desktops owe. Each of them subclasses this once, below."""

    env: ClassVar[dict] = {}
    here = None

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, self.env, clear=True))

    # ---- reading the clipboard -------------------------------------------

    def test_no_reader_installed(self):
        with only_these_tools():
            self.assertIsNone(paste.read_clipboard())

    def test_what_is_on_the_clipboard_comes_back_as_bytes(self):
        with only_these_tools(self.here.read_command[0]), \
                mock.patch.object(subprocess, "run",
                                  return_value=FakeCompleted(stdout=b"hello")) as run:
            self.assertEqual(paste.read_clipboard(), b"hello")
        self.assertEqual(run.call_args.args[0], self.here.read_command)

    def test_an_empty_clipboard_is_not_an_error(self):
        with only_these_tools(self.here.read_command[0]), \
                mock.patch.object(subprocess, "run",
                                  return_value=FakeCompleted(returncode=1)):
            self.assertIsNone(paste.read_clipboard())

    def test_a_reader_that_will_not_run(self):
        with only_these_tools(self.here.read_command[0]), \
                mock.patch.object(subprocess, "run", side_effect=OSError("nope")):
            self.assertIsNone(paste.read_clipboard())

    # ---- copying ----------------------------------------------------------

    def test_no_clipboard_tool_installed_says_what_to_install(self):
        with only_these_tools(), self.assertRaises(paste.PasteError) as caught:
            paste.copy("hello")
        self.assertIn(self.here.clipboard, str(caught.exception))
        self.assertIn(self.here.packages.split(" and ")[0], str(caught.exception))

    def test_the_text_goes_in_as_utf8(self):
        with only_these_tools(self.here.clipboard), \
                mock.patch.object(subprocess, "run",
                                  return_value=FakeCompleted()) as run:
            paste.copy("günaydın")
        self.assertEqual(run.call_args.args[0], self.here.copy_command)
        self.assertEqual(run.call_args.kwargs["input"], "günaydın".encode())

    def test_the_pipes_are_closed_so_the_call_can_return(self):
        """The clipboard owner forks; a pipe nobody drains hangs the caller."""
        with only_these_tools(self.here.clipboard), \
                mock.patch.object(subprocess, "run",
                                  return_value=FakeCompleted()) as run:
            paste.copy("hello")
        self.assertEqual(run.call_args.kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_a_non_zero_exit_is_reported(self):
        with only_these_tools(self.here.clipboard), \
                mock.patch.object(subprocess, "run",
                                  return_value=FakeCompleted(returncode=1)), \
                self.assertRaises(paste.PasteError):
            paste.copy("hello")

    def test_a_clipboard_tool_that_will_not_run(self):
        with only_these_tools(self.here.clipboard), \
                mock.patch.object(subprocess, "run", side_effect=OSError("nope")), \
                self.assertRaises(paste.PasteError):
            paste.copy("hello")

    def test_there_is_nothing_to_restore(self):
        with only_these_tools(self.here.clipboard), \
                mock.patch.object(subprocess, "run") as run:
            paste.copy_bytes(None)
        run.assert_not_called()

    def test_restoring_never_raises(self):
        """It runs after the paste went in; failing here must not undo that."""
        with only_these_tools(self.here.clipboard), \
                mock.patch.object(subprocess, "run", side_effect=OSError("nope")):
            paste.copy_bytes(b"whatever was there before")

    def test_the_bytes_go_back_untouched(self):
        with only_these_tools(self.here.clipboard), \
                mock.patch.object(subprocess, "run",
                                  return_value=FakeCompleted()) as run:
            paste.copy_bytes(b"\x89PNG\r\n")
        self.assertEqual(run.call_args.kwargs["input"], b"\x89PNG\r\n")

    # ---- pressing the key -------------------------------------------------

    def press(self, shortcut, result=None):
        with only_these_tools(self.here.keyboard), \
                mock.patch.object(paste.time, "sleep", lambda seconds: None), \
                mock.patch.object(subprocess, "run",
                                  return_value=result or FakeCompleted()) as run:
            paste.press(shortcut)
        return run.call_args.args[0]

    def test_no_keyboard_tool_installed(self):
        with only_these_tools():
            self.assertFalse(paste.paste_ready())
            with self.assertRaises(paste.PasteError) as caught:
                paste.press()
        self.assertIn(self.here.keyboard, str(caught.exception))

    def test_case_and_spacing_do_not_matter(self):
        self.assertEqual(self.press(" Ctrl + V "), self.press("ctrl+v"))

    def test_a_key_nobody_mapped_is_refused_before_the_tool_runs(self):
        """Whichever desktop it is, the shortcut is held to one table."""
        with only_these_tools(self.here.keyboard), \
                mock.patch.object(subprocess, "run") as run, \
                self.assertRaises(paste.PasteError) as caught:
            paste.press("ctrl+f13")
        self.assertIn("f13", str(caught.exception))
        run.assert_not_called()

    def test_a_tool_that_will_not_run(self):
        with only_these_tools(self.here.keyboard), \
                mock.patch.object(paste.time, "sleep", lambda seconds: None), \
                mock.patch.object(subprocess, "run", side_effect=OSError("nope")), \
                self.assertRaises(paste.PasteError):
            paste.press("ctrl+v")

    def test_a_failed_key_press_names_the_tool_and_what_it_said(self):
        with self.assertRaises(paste.PasteError) as caught:
            self.press("ctrl+v", FakeCompleted(returncode=1, stderr="no socket"))
        self.assertIn(self.here.keyboard, str(caught.exception))
        self.assertIn("no socket", str(caught.exception))


@linux_only
class Wayland(DesktopContract, DikteTest):
    env: ClassVar[dict] = {"XDG_SESSION_TYPE": "wayland",
                           "WAYLAND_DISPLAY": "wayland-0"}
    here = paste.WAYLAND

    def test_ydotool_presses_down_then_lets_go_in_reverse(self):
        self.assertEqual(self.press("ctrl+v"),
                         ["ydotool", "key", "29:1", "47:1", "47:0", "29:0"])

    def test_three_keys(self):
        self.assertEqual(self.press("ctrl+shift+v"),
                         ["ydotool", "key", "29:1", "42:1", "47:1",
                          "47:0", "42:0", "29:0"])

    def test_the_synonyms_land_on_the_same_codes(self):
        self.assertEqual(self.press("control+insert"),
                         ["ydotool", "key", "29:1", "110:1", "110:0", "29:0"])
        self.assertEqual(self.press("super+enter"), self.press("meta+return"))

    def test_a_failure_asks_after_the_daemon(self):
        """ydotool needs ydotoold, and says nothing useful when it is not up."""
        with self.assertRaises(paste.PasteError) as caught:
            self.press("ctrl+v", FakeCompleted(returncode=1, stderr="no socket"))
        self.assertIn("ydotoold", str(caught.exception))


@linux_only
class X11(DesktopContract, DikteTest):
    env: ClassVar[dict] = {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"}
    here = paste.X11

    def test_xdotool_takes_the_combination_as_one_argument(self):
        self.assertEqual(self.press("ctrl+v"),
                         ["xdotool", "key", "--clearmodifiers", "ctrl+v"])

    def test_three_keys(self):
        self.assertEqual(self.press("ctrl+shift+v"),
                         ["xdotool", "key", "--clearmodifiers", "ctrl+shift+v"])

    def test_the_keys_x_spells_differently(self):
        """xdotool wants keysyms, not the names the code table is keyed by."""
        self.assertEqual(self.press("control+insert")[-1], "ctrl+Insert")
        self.assertEqual(self.press("meta+enter")[-1], "super+Return")

    def test_no_daemon_to_ask_after(self):
        with self.assertRaises(paste.PasteError) as caught:
            self.press("ctrl+v", FakeCompleted(returncode=1, stderr="bad keysym"))
        self.assertNotIn("ydotoold", str(caught.exception))


class Restore(DikteTest):
    """What putting the old clipboard back is allowed to write over.

    The paste key having gone in says nothing about the target having read
    the text yet, and nothing about the clipboard still being ours: a
    clipboard manager, or whoever was pasted into, may have taken it while
    the key was going in. The old contents go back only when the clipboard
    still holds the transcript, so the restore cannot eat another
    application's copy.
    """

    def restore(self, read):
        """One restore with the clipboard reading back `read`, and the
        three things it touches as mocks. `read` is bytes the clipboard
        holds, or an exception for the read-back to raise."""
        def reading():
            if isinstance(read, BaseException):
                raise read
            return read

        with mock.patch.object(paste.time, "sleep") as sleep, \
                mock.patch.object(paste, "read_clipboard",
                                  side_effect=reading) as read_clipboard, \
                mock.patch.object(paste, "copy_bytes") as copy_bytes:
            paste.restore(b"what was there before", "Book it.")
        return sleep, read_clipboard, copy_bytes

    def test_the_old_contents_go_back_when_it_is_still_ours(self):
        _sleep, _read, copy_bytes = self.restore("Book it.".encode())
        copy_bytes.assert_called_once_with(b"what was there before")

    def test_nothing_goes_back_when_somebody_else_took_the_clipboard(self):
        """The old code restored blindly, over whatever was there."""
        _sleep, _read, copy_bytes = self.restore(b"copied from elsewhere")
        copy_bytes.assert_not_called()

    def test_a_read_back_that_cannot_be_made_puts_nothing_back(self):
        """An unreadable clipboard says nothing about whose it is, and the
        restore must not undo the paste by failing loudly either."""
        _sleep, _read, copy_bytes = self.restore(OSError("nope"))
        copy_bytes.assert_not_called()

    def test_there_is_nothing_to_restore(self):
        with mock.patch.object(paste.time, "sleep") as sleep, \
                mock.patch.object(paste, "read_clipboard") as read, \
                mock.patch.object(paste, "copy_bytes") as copy_bytes:
            paste.restore(None, "Book it.")
        sleep.assert_not_called()
        read.assert_not_called()
        copy_bytes.assert_not_called()

    def test_the_wait_happens_before_the_read_back(self):
        """The target application reads the clipboard some time after the
        key press, not at the instant of it."""
        sleep, _read, _copy = self.restore("Book it.".encode())
        sleep.assert_called_once_with(paste.RESTORE_DELAY)

    def test_the_two_waits_are_pinned(self):
        """Named rather than magic, and their values unchanged."""
        self.assertEqual(paste.PRESS_DELAY, 0.12)
        self.assertEqual(paste.RESTORE_DELAY, 0.35)


class WindowsKeyEvents(DikteTest):
    """The order a combination is sent in, which is the whole of a paste.

    Pure enough to run anywhere, and worth it: a paste that lets go of Ctrl
    before it lets go of V types a v into the document instead of pasting.
    """

    def test_it_goes_down_in_order_and_up_in_reverse(self):
        ctrl, v = paste.VIRTUAL_KEYS["ctrl"], paste.VIRTUAL_KEYS["v"]
        self.assertEqual(paste._key_events_windows("ctrl+v"),
                         [(ctrl, True), (v, True), (v, False), (ctrl, False)])

    def test_three_keys(self):
        ctrl = paste.VIRTUAL_KEYS["ctrl"]
        shift = paste.VIRTUAL_KEYS["shift"]
        v = paste.VIRTUAL_KEYS["v"]
        self.assertEqual(paste._key_events_windows("ctrl+shift+v"),
                         [(ctrl, True), (shift, True), (v, True),
                          (v, False), (shift, False), (ctrl, False)])

    def test_every_key_the_shared_table_allows_has_one_here(self):
        """paste._keys() is what decides a shortcut is spellable, and it is
        the same table on both platforms, so a key it accepts and this cannot
        send is a shortcut that parses and then does nothing."""
        for key in paste.KEYCODES:
            with self.subTest(key=key):
                self.assertIn(key, paste.VIRTUAL_KEYS)

    def test_a_key_nobody_mapped_is_refused(self):
        with self.assertRaises(paste.PasteError) as caught:
            paste._key_events_windows("ctrl+f13")
        self.assertIn("f13", str(caught.exception))

    def test_case_and_spacing_do_not_matter(self):
        self.assertEqual(paste._key_events_windows(" Ctrl + V "),
                         paste._key_events_windows("ctrl+v"))


@windows_only
class WindowsClipboard(DikteTest):
    """The promises DesktopContract holds the other two to, kept here by the
    operating system rather than by a pair of programs."""

    def test_there_is_always_something_to_paste_with(self):
        """Nothing to install and nothing to find on a PATH: the key press and
        the clipboard are both the operating system's own."""
        with only_these_tools():
            self.assertTrue(paste.paste_ready())

    def test_the_text_survives_the_round_trip(self):
        self.fake_win32()
        paste.copy("günaydın")
        self.assertEqual(paste.read_clipboard(), "günaydın".encode())

    def test_the_bytes_go_back_untouched(self):
        self.fake_win32()
        paste.copy("something else entirely")
        paste.copy_bytes("günaydın".encode())
        self.assertEqual(paste.read_clipboard(), "günaydın".encode())

    def test_there_is_nothing_to_restore(self):
        self.fake_win32()
        paste.copy("left alone")
        paste.copy_bytes(None)
        self.assertEqual(paste.read_clipboard(), b"left alone")

    def test_the_block_is_sized_in_utf_16_units_rather_than_characters(self):
        """An emoji is one character and two UTF-16 units. Sized by the
        character, the block came out two bytes short, and the closing NUL
        was the part that did not fit: whoever pasted read on past the end
        of it until they happened on a zero."""
        import ctypes
        _user32, kernel32 = self.fake_win32()
        paste._clipboard_set_windows("\U0001f600")
        self.assertEqual(kernel32.GlobalAlloc.call_args.args[1],
                         ctypes.sizeof(ctypes.create_unicode_buffer("\U0001f600")))

    def test_restoring_never_raises(self):
        """It runs after the paste went in; failing here must not undo that."""
        with mock.patch.object(paste, "_clipboard_set_windows",
                               side_effect=OSError("nope")):
            paste.copy_bytes(b"whatever was there before")

    def test_a_clipboard_that_will_not_open_is_reported(self):
        with mock.patch.object(paste, "_clipboard_set_windows",
                               side_effect=OSError("nope")), \
                self.assertRaises(paste.PasteError):
            paste.copy("hello")

    def fake_win32(self, opens=True, sets=True):
        """user32 and kernel32, as much of them as the clipboard touches.

        GlobalAlloc hands back a number that stands for the block, so a test
        can see whether it was ever given back, and the clipboard holds
        that one block: what a copy memmoves into it is what a read finds
        there, so the round trip runs without the machine's own clipboard,
        which another program may be holding, or reading, at the time.
        """
        import ctypes

        user32, kernel32 = mock.Mock(), mock.Mock()
        # Somewhere real to copy into: the code memmoves to whatever the lock
        # hands back, and a made-up address is a made-up address.
        self._block = ctypes.create_unicode_buffer(4096)
        held = {}
        kernel32.GlobalAlloc.return_value = 0xB10C
        kernel32.GlobalLock.return_value = ctypes.addressof(self._block)
        user32.OpenClipboard.side_effect = lambda _h: 1 if opens else 0
        user32.EmptyClipboard.side_effect = lambda: held.clear() or 1

        def take(_format, block):
            if not sets:
                return 0
            held["block"] = block
            return 1

        user32.SetClipboardData.side_effect = take
        user32.GetClipboardData.side_effect = lambda _f: held.get("block", 0)
        self.patch_attr(paste, "_win32", lambda: (user32, kernel32))
        return user32, kernel32

    def test_the_block_is_given_back_when_the_clipboard_will_not_open(self):
        """The clipboard owns that memory once it has been handed it, and
        until then nobody else does. Every failure after the allocation left
        it behind - a small leak, once per failed dictation, forever."""
        _user32, kernel32 = self.fake_win32(opens=False)
        with self.assertRaises(OSError):
            paste._clipboard_set_windows("hello")
        kernel32.GlobalFree.assert_called_once_with(0xB10C)

    def test_the_block_is_given_back_when_the_clipboard_refuses_it(self):
        _user32, kernel32 = self.fake_win32(sets=False)
        with self.assertRaises(OSError):
            paste._clipboard_set_windows("hello")
        kernel32.GlobalFree.assert_called_once_with(0xB10C)

    def test_a_block_the_clipboard_took_is_not_freed_here(self):
        """Freeing it then would be freeing what somebody else now holds."""
        _user32, kernel32 = self.fake_win32()
        paste._clipboard_set_windows("hello")
        self.assertFalse(kernel32.GlobalFree.called)

    def test_a_clipboard_somebody_else_is_holding_is_waited_for(self):
        """Another process owns it for a moment at a time, all the time, and
        one refusal used to end the paste."""
        user32, _kernel32 = self.fake_win32()
        attempts = []

        def open_clipboard(_handle):
            attempts.append(True)
            return 1 if len(attempts) >= 3 else 0

        user32.OpenClipboard.side_effect = open_clipboard
        paste._clipboard_set_windows("hello")
        self.assertGreaterEqual(len(attempts), 3)

    def test_reading_waits_for_a_clipboard_somebody_else_is_holding(self):
        """Clipboard history, a clipboard manager and the application that
        just copied each hold it for a moment; one refusal lost the read."""
        user32, _kernel32 = self.fake_win32()
        paste.copy("hello")
        attempts = []

        def open_clipboard(_handle):
            attempts.append(True)
            return 1 if len(attempts) >= 3 else 0

        user32.OpenClipboard.side_effect = open_clipboard
        self.assertEqual(paste.clipboard_text(), "hello")
        self.assertGreaterEqual(len(attempts), 3)

    def test_the_libraries_are_loaded_once(self):
        self.assertIs(paste._win32()[0], paste._win32()[0])

    def test_a_key_press_actually_reaches_windows(self):
        """A bare Ctrl down and up: no application acts on one, and SendInput
        either takes the pair or refuses the call.

        Worth doing for real. SendInput checks the size of the structure it is
        handed against the one it was compiled with, and an INPUT whose union
        holds only the keyboard half measures eight bytes short of it on a 64
        bit process: every mocked test passes on that, every actual paste is
        refused with ERROR_INVALID_PARAMETER, and the pair comes back as a
        clean zero or a clean two, never half of one.

        A zero is also the system's to give for its own reasons - a locked
        screen, a foreground window of another integrity level - so it is not
        a failure of the paste. What would be is one event of two taken.
        """
        ctrl = paste.VIRTUAL_KEYS["ctrl"]
        self.assertIn(paste._send_key_events_windows([(ctrl, True),
                                                      (ctrl, False)]), (0, 2))

    def test_the_refusal_says_which_error_it_was(self):
        """"A window running as administrator" is one reason among several,
        and on its own it sends somebody looking for a window that is not
        there."""
        with mock.patch.object(paste, "_send_key_events_windows",
                               return_value=0), \
                mock.patch.object(paste.time, "sleep", lambda seconds: None), \
                self.assertRaises(paste.PasteError) as caught:
            paste.press("ctrl+v")
        self.assertRegex(str(caught.exception), r"\d")

    def test_a_key_press_that_goes_nowhere_is_reported(self):
        with mock.patch.object(paste, "_send_key_events_windows",
                               return_value=0), \
                mock.patch.object(paste.time, "sleep", lambda seconds: None), \
                self.assertRaises(paste.PasteError):
            paste.press("ctrl+v")


class ClipboardBlocks(DikteTest):
    """Every format on the clipboard copied out as bytes and put back, over a
    clipboard and a heap faked well enough that the bytes are real: what is
    locked is a ctypes buffer, and what is read out of it is what went in."""

    def setUp(self):
        super().setUp()
        import ctypes
        import itertools

        self.user32, self.kernel32, self.gdi32 = mock.Mock(), mock.Mock(), mock.Mock()
        self.memory, self.board, self.metafiles = {}, {}, {}
        handles = itertools.count(0x1000)

        def alloc(_flags, size):
            handle = next(handles)
            self.memory[handle] = ctypes.create_string_buffer(size)
            return handle

        k, u, g = self.kernel32, self.user32, self.gdi32
        k.GlobalAlloc.side_effect = alloc
        k.GlobalLock.side_effect = lambda h: (ctypes.addressof(self.memory[h])
                                              if h in self.memory else 0)
        k.GlobalSize.side_effect = lambda h: (ctypes.sizeof(self.memory[h])
                                              if h in self.memory else 0)
        k.GlobalUnlock.return_value = 1
        k.GlobalFree.side_effect = lambda h: self.memory.pop(h, None) and 0
        u.OpenClipboard.return_value = 1
        u.CloseClipboard.return_value = 1
        u.EmptyClipboard.side_effect = lambda: self.board.clear() or 1
        u.SetClipboardData.side_effect = lambda f, h: self.board.__setitem__(f, h) or h
        u.GetClipboardData.side_effect = lambda f: self.board.get(f, 0)

        def emf_bits(handle, size, buffer):
            bits = self.metafiles[handle]
            if buffer:
                ctypes.memmove(buffer, bits, len(bits))
            return len(bits)

        def emf_from_bits(size, data):
            handle = next(handles)
            self.metafiles[handle] = bytes(ctypes.string_at(data, size))
            return handle

        g.GetEnhMetaFileBits.side_effect = emf_bits
        g.SetEnhMetaFileBits.side_effect = emf_from_bits
        g.DeleteEnhMetaFile.side_effect = lambda h: self.metafiles.pop(h, None) and 1
        self.patch_attr(paste, "_win32", lambda: (u, k))
        self.patch_attr(paste, "_gdi32", lambda: g)
        # Only Windows' ctypes has get_last_error; the error paths read it.
        patcher = mock.patch.object(ctypes, "get_last_error", lambda: 5, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def hold(self, fmt, data):
        import ctypes
        handle = self.kernel32.GlobalAlloc(paste.GMEM_MOVEABLE, len(data))
        ctypes.memmove(self.memory[handle], data, len(data))
        self.board[fmt] = handle

    def test_every_block_comes_out_as_its_bytes(self):
        self.hold(13, "a\tb".encode("utf-16-le") + b"\0\0")
        self.hold(0xC0F1, b"<table>...</table>")
        self.assertEqual(paste.clipboard_blocks([13, 0xC0F1]),
                         [(13, "a\tb".encode("utf-16-le") + b"\0\0"),
                          (0xC0F1, b"<table>...</table>")])

    def test_the_blocks_go_back_in_the_order_they_were_offered(self):
        blocks = [(0xC0F1, b"<b>x</b>"), (13, "x".encode("utf-16-le") + b"\0\0")]
        self.hold(1, b"something else")
        paste.put_blocks(blocks)
        self.assertEqual(list(self.board), [0xC0F1, 13])
        self.assertEqual(paste.clipboard_blocks([0xC0F1, 13]), blocks)

    def test_an_enhanced_metafile_goes_back_as_its_bits(self):
        self.metafiles[0x77] = b"EMF-bits"
        self.board[14] = 0x77
        blocks = paste.clipboard_blocks([14])
        self.assertEqual(blocks, [(14, b"EMF-bits")])
        self.board.clear()
        paste.put_blocks(blocks)
        self.assertEqual(self.metafiles[self.board[14]], b"EMF-bits")

    def test_a_format_the_owner_will_not_render_is_an_error(self):
        """Put back without it, the clipboard would not be what it was."""
        self.hold(13, b"x\0\0")
        with self.assertRaises(OSError):
            paste.clipboard_blocks([13, 0xC0F1])

    def test_a_clipboard_that_will_not_open_is_an_error_both_ways(self):
        self.user32.OpenClipboard.return_value = 0
        self.patch_attr(paste.time, "sleep", lambda _s: None)
        with self.assertRaises(OSError):
            paste.clipboard_blocks([13])
        with self.assertRaises(OSError):
            paste.put_blocks([(13, b"x\0\0")])

    def test_a_block_the_clipboard_refuses_is_given_back(self):
        self.user32.SetClipboardData.side_effect = lambda f, h: 0
        with self.assertRaises(OSError):
            paste.put_blocks([(13, b"x\0\0")])
        self.assertEqual(self.memory, {})

    def test_a_metafile_the_clipboard_refuses_is_deleted(self):
        self.user32.SetClipboardData.side_effect = lambda f, h: 0
        with self.assertRaises(OSError):
            paste.put_blocks([(14, b"EMF-bits")])
        self.assertEqual(self.metafiles, {})


@windows_only
class TheRealClipboard(DikteTest):
    """The primitives the selection assistant reads the clipboard through,
    against this machine's own clipboard - read only: whoever runs the suite
    keeps what they copied."""

    def test_the_readers_answer_without_changing_anything(self):
        start = paste.clipboard_sequence()
        formats = paste.clipboard_formats()
        self.assertIsInstance(formats, list)
        self.assertTrue(all(isinstance(code, int) and code for code in formats))
        if paste.CF_UNICODETEXT in formats:
            self.assertIsInstance(paste.clipboard_text(), str)
        self.assertEqual(paste.clipboard_sequence(), start)
        self.assertFalse(paste.key_down(0x87))   # F24: on no keyboard

    def test_what_is_on_it_can_be_held_for_putting_back(self):
        """Read only: every format it offers is copied out, nothing is
        written. The selection assistant's snapshot, against the real thing."""
        import selection
        snap = selection.snapshot()
        self.assertIn(snap.kind, ("empty", "blocks", "keep"))
        if snap.kind == "blocks":
            self.assertTrue(all(isinstance(data, bytes) for _fmt, data in snap.data))

    def test_a_named_format_gets_a_number(self):
        self.assertGreater(paste.registered_format("Clipboard Viewer Ignore"), 0)


if __name__ == "__main__":
    unittest.main()
