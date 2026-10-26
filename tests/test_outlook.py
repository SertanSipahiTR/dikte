"""Which calendar entry is the Teams meeting on now.

The pick is plain data in, one entry out, so it runs everywhere. Only the
reading of the classic Outlook calendar is Windows', and Outlook itself is
never started by it.
"""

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


if __name__ == "__main__":
    unittest.main()
