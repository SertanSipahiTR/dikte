"""The main application's platform edges.

Most of what dikte.py does needs a tray icon and a session to sit in. What is
here is the part decided before any of that exists and answered differently on
each platform, which is exactly the part a port gets wrong quietly.
"""

import signal
import unittest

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
