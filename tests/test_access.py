"""The Cloudflare Access service token that lets requests through to the
custom server, kept apart from the settings and their keys."""

import os
import sys
import unittest
import uuid

import tests
import access


class TheSandboxStore(unittest.TestCase):
    def setUp(self):
        access.save("", "")

    def test_the_tests_never_reach_the_machine_store(self):
        self.assertTrue(access.store_file().startswith(tests._SANDBOX))

    def test_nothing_stored_sends_nothing(self):
        self.assertEqual(access.load(), ("", ""))
        self.assertEqual(access.headers(), {})

    def test_a_stored_token_is_two_headers(self):
        access.save(" abc.access ", " s3cret ")
        self.assertEqual(access.load(), ("abc.access", "s3cret"))
        self.assertEqual(access.headers(), {"CF-Access-Client-Id": "abc.access",
                                            "CF-Access-Client-Secret": "s3cret"})

    def test_half_a_token_sends_nothing(self):
        """Cloudflare turns away either half alone, as it does no token."""
        access.save("abc.access", "")
        self.assertEqual(access.headers(), {})

    def test_an_emptied_token_is_gone(self):
        access.save("abc.access", "s3cret")
        access.save("", "")
        self.assertEqual(access.load(), ("", ""))
        self.assertFalse(os.path.exists(access.store_file()))


@unittest.skipUnless(sys.platform == "win32", "Windows' Credential Manager")
class TheWindowsStore(unittest.TestCase):
    def test_a_round_trip_under_a_throwaway_name(self):
        target = f"Dikte-test/{uuid.uuid4().hex}"
        try:
            access._cred_write(target, "abc.access", "s3cret")
            self.assertEqual(access._cred_read(target), ("abc.access", "s3cret"))
        finally:
            access._cred_delete(target)
        self.assertEqual(access._cred_read(target), ("", ""))

    def test_deleting_what_is_not_there_is_no_error(self):
        access._cred_delete(f"Dikte-test/{uuid.uuid4().hex}")


if __name__ == "__main__":
    unittest.main()
