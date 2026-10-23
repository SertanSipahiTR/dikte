"""Which calendar entry is the Teams meeting on now.

The pick is plain data in, one entry out, so it runs everywhere. Only the
reading of the classic Outlook calendar is Windows', and Outlook itself is
never started by it.
"""

import threading
import unittest
from datetime import datetime, timedelta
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
    def test_the_one_teams_meeting_on_now_is_it(self):
        mine = item("Budget")
        later = item("Later", start=NOW + timedelta(hours=3))
        self.assertIs(outlook.pick_meeting([later, mine], "Teams", NOW), mine)

    def test_an_all_day_item_is_never_it(self):
        self.assertIsNone(outlook.pick_meeting([item(all_day=True)], "Weekly", NOW))

    def test_a_meeting_fifteen_minutes_early_counts_sixteen_does_not(self):
        at = lambda minutes: [item(start=NOW + timedelta(minutes=minutes))]
        self.assertIsNotNone(outlook.pick_meeting(at(15), "", NOW))
        self.assertIsNone(outlook.pick_meeting(at(16), "", NOW))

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

    def test_a_non_teams_meeting_is_not_it(self):
        self.assertIsNone(outlook.pick_meeting([item(teams=False)], "Weekly", NOW))

    def test_the_meeting_comes_out_as_a_title_and_a_participant_list(self):
        with mock.patch.object(outlook, "calendar_items",
                               return_value=[item("Budget", participants=("Ada", "Bob"))]):
            self.assertEqual(outlook.current_meeting("", NOW),
                             {"subject": "Budget", "participants": "Ada\nBob"})
        with mock.patch.object(outlook, "calendar_items", return_value=[]):
            self.assertIsNone(outlook.current_meeting("", NOW))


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
