"""The main application's platform edges.

Most of what dikte.py does needs a tray icon and a session to sit in. What is
here is the part decided before any of that exists and answered differently on
each platform, which is exactly the part a port gets wrong quietly.
"""

import signal
import unittest
from unittest import mock

import dikte
from tests.support import linux_only, windows_only


class ShutdownSignals(unittest.TestCase):
    """Which signals get a handler, so that shutdown() runs before the process
    goes and a whisper.cpp server is not left holding its model."""

    def test_the_two_signals_every_platform_has(self):
        installed = dikte._shutdown_signals()
        self.assertIn(signal.SIGINT, installed)
        self.assertIn(signal.SIGTERM, installed)

    def test_every_one_of_them_is_a_signal_this_platform_defines(self):
        for sig in dikte._shutdown_signals():
            self.assertEqual(getattr(signal, sig.name), sig)

    @linux_only
    def test_a_logout_arrives_as_sighup(self):
        self.assertIn(signal.SIGHUP, dikte._shutdown_signals())

    @windows_only
    def test_windows_has_no_sighup_to_hang_a_handler_on(self):
        self.assertEqual(dikte._shutdown_signals(),
                         (signal.SIGINT, signal.SIGTERM))


class EchoSuppression(unittest.TestCase):
    """What a verb off the socket means when the listener just saw the key.

    A KDE shortcut fires by sending its verb down that socket, so one arriving
    right behind a press the listener already handled is the desktop catching
    up on the same press, and the proof that the entry has gone live. Retiring
    the listener there stops every press being handled twice.

    Nothing echoes anything where the listener is the only thing catching keys,
    so the same arrival means somebody typed `dikte toggle`, and retiring for
    it would turn the shortcuts off until the next start.
    """

    def instance(self, since_the_press):
        timer = mock.Mock()
        timer.elapsed.return_value = since_the_press
        app = dikte.Dikte.__new__(dikte.Dikte)
        app.evdev = mock.Mock(running=True)
        app.last_evdev = {"toggle": timer}
        return app

    def external(self, app):
        """Returns (whether the listener was retired, whether it acted)."""
        handled = []
        with mock.patch.object(dikte.Dikte, "_retire_listener") as retire:
            dikte.Dikte._external(app, "toggle", lambda: handled.append(True))
        return retire.called, bool(handled)

    def test_a_desktop_register_catching_up_retires_the_listener(self):
        with mock.patch.object(dikte.hotkey, "listener_required",
                               return_value=False):
            retired, acted = self.external(self.instance(since_the_press=10))
        self.assertTrue(retired)
        self.assertFalse(acted)

    def test_nothing_is_retired_where_the_listener_is_all_there_is(self):
        with mock.patch.object(dikte.hotkey, "listener_required",
                               return_value=True):
            retired, acted = self.external(self.instance(since_the_press=10))
        self.assertFalse(retired)
        self.assertTrue(acted)

    def test_an_arrival_long_after_the_press_is_somebody_typing(self):
        with mock.patch.object(dikte.hotkey, "listener_required",
                               return_value=False):
            retired, acted = self.external(
                self.instance(since_the_press=dikte.ECHO_MS + 1))
        self.assertFalse(retired)
        self.assertTrue(acted)
