"""Which calendar entry is the Teams meeting on now.

The pick is plain data in, one entry out, so it runs everywhere. Only the
reading of the classic Outlook calendar is Windows', and Outlook itself is
never started by it.
"""

import contextlib
import threading
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import outlook
from tests.support import linux_only, windows_only

NOW = datetime(2026, 10, 23, 10, 0)


def item(subject="Weekly", start=NOW - timedelta(minutes=5), hours=1,
         all_day=False, teams=True, participants=("Ada", "Bob")):
    return {"start": start, "end": start + timedelta(hours=hours),
            "all_day": all_day, "teams": teams, "subject": subject,
            "participants": list(participants)}


class Picking(unittest.TestCase):
    def test_the_meeting_on_now_whose_subject_is_in_the_title_is_it(self):
        mine = item("Budget")
        later = item("Later", start=NOW + timedelta(hours=3))
        self.assertIs(outlook.pick_meeting([later, mine], "Budget | Microsoft Teams", NOW), mine)

    def test_a_lone_meeting_on_now_is_not_taken_for_another_window(self):
        # An ad hoc call while a calendar meeting is on: its name and people
        # would be wrong, so none is better.
        self.assertIsNone(outlook.pick_meeting([item("Budget")],
                                               "Ada | Microsoft Teams", NOW))

    def test_a_bare_teams_window_title_does_not_name_a_lone_meeting(self):
        # A call before Teams has renamed its window.
        self.assertIsNone(outlook.pick_meeting([item("Budget")], "Microsoft Teams", NOW))

    def test_an_all_day_item_is_never_it(self):
        self.assertIsNone(outlook.pick_meeting([item(all_day=True)], "Weekly", NOW))

    def test_a_meeting_fifteen_minutes_early_counts_sixteen_does_not(self):
        at = lambda minutes: [item(start=NOW + timedelta(minutes=minutes))]
        self.assertIsNotNone(outlook.pick_meeting(at(15), "Weekly - Teams", NOW))
        self.assertIsNone(outlook.pick_meeting(at(16), "Weekly - Teams", NOW))

    def test_two_at_once_are_told_apart_by_the_window_title(self):
        a, b = item("Budget review"), item("Standup")
        self.assertIs(outlook.pick_meeting([a, b], "standup | Microsoft Teams", NOW), b)

    def test_two_at_once_that_the_title_cannot_tell_apart_are_neither(self):
        a, b = item("Budget review"), item("Standup")
        self.assertIsNone(outlook.pick_meeting([a, b], "Microsoft Teams", NOW))
        both = [item("Sync"), item("Sync call")]
        self.assertIsNone(outlook.pick_meeting(both, "Sync call - Teams", NOW))

    def test_a_meeting_without_a_subject_is_not_told_by_the_title(self):
        blank, other = item(""), item("Standup")
        self.assertIsNone(outlook.pick_meeting([blank, other], "Budget - Teams", NOW))
        self.assertIs(outlook.pick_meeting([blank, other], "Standup - Teams", NOW), other)

    def test_a_subject_that_is_only_whitespace_names_nothing(self):
        self.assertIsNone(outlook.pick_meeting([item(" ")], "Ada | Microsoft Teams", NOW))

    def test_a_subject_found_only_in_the_product_name_names_nothing(self):
        self.assertIsNone(outlook.pick_meeting([item("Teams")], "Ada | Microsoft Teams", NOW))
        self.assertIsNone(outlook.pick_meeting([item("Microsoft")], "Ada | Microsoft Teams", NOW))

    def test_spaces_in_the_subject_or_the_title_do_not_hide_the_meeting(self):
        for subject in ("Budget  review", " Budget review", "Budget review "):
            mine = item(subject)
            self.assertIs(outlook.pick_meeting(
                [mine], "Budget review | Microsoft Teams", NOW), mine, subject)
        mine = item("Budget review")
        self.assertIs(outlook.pick_meeting(
            [mine], "Budget   review | Microsoft Teams", NOW), mine)

    def test_a_non_teams_meeting_is_not_it(self):
        self.assertIsNone(outlook.pick_meeting([item(teams=False)], "Weekly", NOW))

    def test_the_meeting_comes_out_as_a_title_and_a_participant_list(self):
        with mock.patch.object(outlook, "calendar_items",
                               return_value=[item("Budget", participants=("Ada", "Bob"))]):
            self.assertEqual(outlook.current_meeting("Budget - Teams", NOW),
                             {"subject": "Budget", "participants": "Ada\nBob"})
        with mock.patch.object(outlook, "calendar_items", return_value=[]):
            self.assertIsNone(outlook.current_meeting("", NOW))


class FakeRecipients:
    """Outlook's Recipients, late-bound: counted, and indexed from 1."""

    def __init__(self, names):
        self._names = names
        self.Count = len(names)

    def Item(self, n):
        if not 1 <= n <= self.Count:
            raise IndexError(n)
        return SimpleNamespace(Name=self._names[n - 1])


class FakeItems:
    """A calendar's Items: Restrict hands back the entries to walk, with
    GetFirst/GetNext and None past the last, as late binding does. Dates
    come as naive datetimes, an empty text as None."""

    def __init__(self, entries):
        self._entries = entries
        self.IncludeRecurrences = False
        self.sorted_by = self.restricted_to = None
        self._at = 0

    def Sort(self, key):
        self.sorted_by = key

    def Restrict(self, condition):
        self.restricted_to = condition
        return self

    def GetFirst(self):
        self._at = 0
        return self.GetNext()

    def GetNext(self):
        if self._at >= len(self._entries):
            return None
        self._at += 1
        return self._entries[self._at - 1]


def entry(subject, start, hours=1, location=None, body=None, all_day=False,
          names=()):
    return SimpleNamespace(Subject=subject, Start=start,
                           End=start + timedelta(hours=hours), AllDayEvent=all_day,
                           Location=location, Body=body,
                           Recipients=FakeRecipients(list(names)))


class ReadingTheCalendar(unittest.TestCase):
    """The walk of the calendar, on a fake of what Outlook answers."""

    def client(self, *entries):
        items = FakeItems(list(entries))
        client = mock.Mock()
        app = client.GetActiveObject.return_value
        app.GetNamespace.return_value.GetDefaultFolder.return_value.Items = items
        return client, items

    def test_outlook_is_joined_late_bound_so_no_wrapper_is_generated_first(self):
        """Bound early, comtypes writes Outlook's, Office's and stdole's
        wrappers on the first lookup - seconds in the packaged application,
        past the cutoff - so the first meeting would always go unnamed
        (found in review)."""
        client, _ = self.client()
        outlook._read_calendar(client, NOW)
        client.GetActiveObject.assert_called_once_with("Outlook.Application",
                                                       dynamic=True)

    def test_the_calendar_comes_out_as_plain_entries(self):
        start = NOW - timedelta(minutes=5)
        client, items = self.client(
            entry("Budget", start, location="Microsoft Teams Meeting",
                  names=("Ada", "Bob")),
            entry("Lunch", start, body="https://teams.microsoft.com/l/meetup-join/x"),
            entry(None, start, all_day=True))
        found = outlook._read_calendar(client, NOW)
        self.assertTrue(items.IncludeRecurrences)
        self.assertEqual(items.sorted_by, "[Start]")
        self.assertEqual(items.restricted_to,
                         "[Start] >= '10/22/2026 10:00 AM' AND [Start] < '10/24/2026 10:00 AM'")
        self.assertEqual(found[0], {"start": start, "end": start + timedelta(hours=1),
                                    "all_day": False, "teams": True,
                                    "subject": "Budget", "participants": ["Ada", "Bob"]})
        self.assertTrue(found[1]["teams"])
        self.assertEqual((found[2]["subject"], found[2]["all_day"], found[2]["teams"],
                          found[2]["participants"]), ("", True, False, []))
        self.assertEqual(len(found), 3)

    def test_a_date_given_as_days_is_read_as_one(self):
        self.assertEqual(outlook._local(46318.5), datetime(2026, 10, 23, 12, 0))
        self.assertEqual(outlook._local(NOW), NOW)


class Reading(unittest.TestCase):
    @linux_only
    def test_no_calendar_on_linux(self):
        self.assertEqual(outlook.calendar_items(NOW), [])

    @windows_only
    def test_a_calendar_that_is_not_running_is_empty(self):
        # On a worker thread, as in use: the test runner's own thread must
        # not be the one to bring comtypes in.
        result = []

        def read():
            with mock.patch("comtypes.client.GetActiveObject", side_effect=OSError):
                result.append(outlook.calendar_items(NOW))

        thread = threading.Thread(target=read)
        thread.start()
        thread.join()
        self.assertEqual(result, [[]])


class FakeMail:
    """A new MailItem: the signature Outlook puts in its body, and whether it
    was shown or sent."""

    def __init__(self):
        self.Recipients = mock.Mock()
        self.Subject = ""
        self.HTMLBody = ""
        self.shown = self.sent = False

    def Display(self, modal=False):
        self.shown = True
        # What a signature looks like once the window is open.
        self.HTMLBody = ("<html><head></head><body lang=TR>"
                         "<p>-- </p><p>Mehmet Demir</p></body></html>")

    def Send(self):
        self.sent = True


class FakeTo:
    """A mail's Recipients once resolved: each one's address entry, as the
    address book in `book` has it, indexed from 1 and taken out by index. A
    name the book does not know has no entry Outlook will answer about."""

    def __init__(self, book):
        self._book = book
        self.names = []

    def Add(self, name):
        self.names.append(name)

    def ResolveAll(self):
        return True

    @property
    def Count(self):
        return len(self.names)

    def Item(self, n):
        name = self.names[n - 1]
        if name not in self._book:
            raise RuntimeError("COMError stand-in: no address entry")
        return SimpleNamespace(Name=name, AddressEntry=SimpleNamespace(ID=self._book[name]))

    def Remove(self, n):
        del self.names[n - 1]


class DraftingAMail(unittest.TestCase):
    """Review focus 4: the minutes as a draft in the running Outlook, shown
    and never sent; an Outlook that is not there is a plain message."""

    def client(self, me="Mehmet Demir"):
        client = mock.Mock()
        app = client.GetActiveObject.return_value
        app.Session.CurrentUser.Name = me
        self.mail = FakeMail()
        app.CreateItem.return_value = self.mail
        return client

    def test_the_draft_is_shown_and_never_sent(self):
        outlook._draft(self.client(), ["Ali Veli"], "Bütçe", "<p>Özet</p>")
        self.assertTrue(self.mail.shown)
        self.assertFalse(self.mail.sent)

    def test_the_invitees_but_me_go_in_the_to_line(self):
        outlook._draft(self.client(), ["Ali Veli", "mehmet demir", "Finans-Ekibi"],
                       "Bütçe", "")
        added = [call.args[0] for call in self.mail.Recipients.Add.call_args_list]
        self.assertEqual(added, ["Ali Veli", "Finans-Ekibi"])
        self.mail.Recipients.ResolveAll.assert_called_once_with()

    def test_me_named_another_way_is_left_out_once_resolved(self):
        """An invite lists the user by address, as "Last, First" or with the
        company after the name; only the address book can tell that is the
        user, and the user stayed in To (found in review)."""
        me = "/o=ExampleOrg/ou=Exchange/cn=Recipients/cn=mehmet"
        client = self.client()
        session = client.GetActiveObject.return_value.Session
        session.CurrentUser.AddressEntry.ID = me
        # One entry can have two IDs that are not the same string; Outlook's
        # own comparison says whether they are the same entry.
        session.CompareEntryIDs.side_effect = lambda one, two: one.casefold() == two.casefold()
        self.mail.Recipients = FakeTo({
            "mehmet.demir@example.com": me, "Ali Veli": "/cn=ali",
            "Demir, Mehmet": me.upper(), "Mehmet Demir (Acme Gıda)": me})
        outlook._draft(client, ["mehmet.demir@example.com", "Ali Veli",
                                "Demir, Mehmet", "Finans-Ekibi",
                                "Mehmet Demir (Acme Gıda)"], "Bütçe", "")
        # Finans-Ekibi is one Outlook cannot say who it is: it stays.
        self.assertEqual(self.mail.Recipients.names, ["Ali Veli", "Finans-Ekibi"])

    def test_a_name_that_does_not_resolve_stays_as_text(self):
        client = self.client()
        self.mail.Recipients.ResolveAll.side_effect = OSError("not in the book")
        outlook._draft(client, ["Ali"], "Bütçe", "<p>x</p>")
        self.assertTrue(self.mail.shown)
        self.assertEqual(self.mail.Recipients.Add.call_args.args, ("Ali",))

    def test_the_minutes_go_above_the_signature(self):
        outlook._draft(self.client(), [], "Bütçe", "<p>Özet</p>")
        self.assertEqual(self.mail.Subject, "Bütçe")
        self.assertIn("<body lang=TR><p>Özet</p><p>-- </p>", self.mail.HTMLBody)

    def test_a_body_with_no_signature_is_the_minutes(self):
        client = self.client()
        self.mail.Display = lambda modal=False: setattr(self.mail, "shown", True)
        outlook._draft(client, [], "Bütçe", "<p>Özet</p>")
        self.assertEqual(self.mail.HTMLBody, "<p>Özet</p>")

    @linux_only
    def test_no_outlook_on_linux(self):
        with self.assertRaises(outlook.Unavailable):
            outlook.draft_mail(["Ali"], "Bütçe", "<p>x</p>")

    @windows_only
    def test_an_outlook_that_is_not_running_is_said_plainly(self):
        self.assertIn("Outlook is not running", self.drafted(
            mock.patch("comtypes.client.GetActiveObject", side_effect=OSError)))

    @windows_only
    def test_a_com_error_is_said_plainly(self):
        self.assertIn("COM said no", self.drafted(
            mock.patch.object(outlook, "_draft", side_effect=RuntimeError("COM said no"))))

    @windows_only
    def test_what_com_made_is_let_go_before_com_is(self):
        """A COM object released after CoUninitialize may crash the process:
        an Outlook with a dialog open refuses Display, and the draft, the
        application and the recipients must be gone while COM still is."""
        message, released = self.refused("Display")
        self.assertIn("a dialog box is open", message)
        self.assertEqual(sorted(released),
                         [("application", True), ("mail", True), ("recipients", True)])

    @windows_only
    def test_a_draft_shown_without_the_minutes_is_said_to_be_open(self):
        """Once shown, the draft is on the user's screen with the signature
        in it; a body Outlook then refuses leaves it there blank, which is
        not "no draft" (found in review). What COM made still goes first."""
        message, released = self.refused("HTMLBody")
        self.assertEqual(message, "Outlook opened the draft but could not put "
                                  "the minutes in it: HTMLBody refused")
        self.assertEqual(sorted(released),
                         [("application", True), ("mail", True), ("recipients", True)])

    def refused(self, step):
        """The message a draft_mail ends in when Outlook refuses `step`, and
        each COM object it made, with whether COM was still joined when that
        one was let go."""
        state = {"in_com": False, "released": []}

        @contextlib.contextmanager
        def com():
            state["in_com"] = True
            try:
                yield True
            finally:
                state["in_com"] = False

        class Held:
            def __init__(self, name):
                self.name = name

            def __del__(self):
                state["released"].append((self.name, state["in_com"]))

        class Mail(Held):
            def __init__(self):
                super().__init__("mail")
                self.Recipients = Held("recipients")
                self.Recipients.Add = lambda name: None
                self.Recipients.ResolveAll = lambda: None

            def Display(self, modal=False):
                if step == "Display":
                    raise RuntimeError("a dialog box is open")

            @property
            def HTMLBody(self):
                return "<html><body><p>-- </p></body></html>"

            @HTMLBody.setter
            def HTMLBody(self, value):
                raise RuntimeError("HTMLBody refused")

        class App(Held):
            Session = None

            def CreateItem(self, kind):
                return Mail()

        @contextlib.contextmanager
        def patched():
            with mock.patch("teams._com", com), mock.patch(
                    "comtypes.client.GetActiveObject",
                    side_effect=lambda *a, **k: App("application")):
                yield

        return self.drafted(patched()), state["released"]

    def drafted(self, patch):
        """The message a draft_mail on a worker thread ended in, as in use."""
        result = []

        def draft():
            with patch:
                try:
                    outlook.draft_mail(["Ali"], "Bütçe", "<p>x</p>")
                except outlook.Unavailable as exc:
                    result.append(str(exc))

        thread = threading.Thread(target=draft)
        thread.start()
        thread.join()
        return result[0]


if __name__ == "__main__":
    unittest.main()
