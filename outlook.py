"""The Teams meeting that is on now, named from the classic Outlook calendar,
and the minutes of one handed back to Outlook as a mail draft.

A recording that starts in a Teams meeting is better titled by the meeting's
subject than by a timestamp, and its invitees are the likeliest speakers.
The calendar knows both. pick_meeting() chooses the entry from plain data and
runs anywhere; calendar_items() reads the entries and is Windows' alone, as
draft_mail() is, which opens the minutes as a mail to the invitees and only
ever shows it.

Outlook is only ever joined, never started: a Dikte that launched a mail
client for a recording would be a surprise. Not running, or not answering,
means no entries, and the recording carries on without a name.

Times are naive local time on both sides: that is what Outlook's COM
interface hands back, and what the caller's datetime.now() is.
"""

import gc
import re
import sys
from datetime import datetime, timedelta

from i18n import t

# A meeting is joined a little before it is due, so an entry counts from
# this long before its start.
EARLY = timedelta(minutes=15)

# What the caller allows a reading before it goes on without one.
OUTLOOK_TIMEOUT = 3.0

_TEAMS_LINKS = ("teams.microsoft.com/l/meetup-join", "teams.microsoft.com/meet/")
_CALENDAR = 9   # olFolderCalendar


def pick_meeting(items, window_title, now):
    """The entry for the Teams meeting on at `now`, or None.

    An entry is on from EARLY before its start until its end, is not an
    all-day one, and is a Teams meeting. Of those, the window's title decides:
    the one whose subject the meeting's name in it contains (not the product
    suffix, so "Teams" names nothing), spaces and case aside. Where no entry
    or several match, none is chosen. A lone entry on now is not proof: an ad
    hoc meeting, or a call during a calendar meeting, would take its name and
    its people, and a wrong name is worse than none.
    """
    candidates = [i for i in items
                  if i["teams"] and not i["all_day"]
                  and i["start"] - EARLY <= now <= i["end"]]
    import teams
    squeeze = lambda text: " ".join(text.split()).casefold()
    name = squeeze(teams.meeting_name(window_title, False))
    # An empty subject is in every name, and names nothing.
    named = [i for i in candidates
             if squeeze(i["subject"]) and squeeze(i["subject"]) in name]
    return named[0] if len(named) == 1 else None


def current_meeting(window_title, now):
    """The meeting on now as {"subject", "participants"} (one name a line),
    or None. Blocks on Outlook: call it from a worker thread."""
    found = pick_meeting(calendar_items(now), window_title, now)
    if found is None:
        return None
    return {"subject": found["subject"],
            "participants": "\n".join(found["participants"])}


def calendar_items(now):
    """The calendar entries around `now` as plain dicts (start, end, all_day,
    teams, subject, participants), or [] when Outlook is not running, cannot
    be read, or this is not Windows.

    Meant for a worker thread: it joins COM for the thread and imports
    comtypes there, so that neither lands on the GUI thread, where comtypes
    would take the apartment Qt's clipboard needs. Everything COM made is
    gone from the result, which holds only strings, numbers and datetimes.
    """
    if sys.platform != "win32":
        return []
    import teams
    try:
        with teams._com():
            try:
                import comtypes.client
                return _read_calendar(comtypes.client, now)
            except Exception:
                # Not running (OSError), a mailbox that is busy or locked, a
                # policy that refuses: all the same to the caller. Caught
                # inside the block so that what COM made, held by the
                # traceback, is let go before COM leaves the thread.
                return []
            finally:
                gc.collect()
    except Exception:
        return []   # COM itself could not be joined


def _read_calendar(client, now):
    # Every COM object lives in this frame, which is gone before COM is.
    # Bound late: bound early, comtypes would first write wrappers for
    # Outlook's, Office's and stdole's type libraries, which in the packaged
    # application takes longer than the caller waits.
    app = client.GetActiveObject("Outlook.Application", dynamic=True)
    items = app.GetNamespace("MAPI").GetDefaultFolder(_CALENDAR).Items
    items.IncludeRecurrences = True
    items.Sort("[Start]")
    # Outlook parses the filter in the US format whatever the locale.
    day = "%m/%d/%Y %I:%M %p"
    found = items.Restrict("[Start] >= '{}' AND [Start] < '{}'".format(
        (now - timedelta(days=1)).strftime(day), (now + timedelta(days=1)).strftime(day)))
    result = []
    # Walked with GetFirst/GetNext: with recurrences included the collection
    # reports a count of 2**31 - 1 and cannot be indexed or iterated.
    appointment = found.GetFirst()
    while appointment is not None and len(result) < 200:
        location = (appointment.Location or "").casefold()
        link = location + "\n" + (appointment.Body or "").casefold()
        result.append({
            "start": _local(appointment.Start),
            "end": _local(appointment.End),
            "all_day": bool(appointment.AllDayEvent),
            "teams": "teams" in location
                     or any(known in link for known in _TEAMS_LINKS),
            "subject": appointment.Subject or "",
            "participants": _names(appointment.Recipients),
        })
        appointment = found.GetNext()
    return result


def _local(value):
    """A COM date as naive local time. Late-bound, comtypes hands back a
    datetime; bound early it handed back the OLE number of days since
    1899-12-30, which is read as well."""
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    return datetime(1899, 12, 30) + timedelta(days=value)


def _names(recipients):
    # Indexed from 1, as Outlook does; iterating a COM collection fails here.
    return [recipients.Item(n).Name for n in range(1, recipients.Count + 1)]


class Unavailable(Exception):
    """Outlook could not be reached, or would not make the draft or fill it;
    the message says so in words a person can act on."""


def draft_mail(to, subject, html):
    """A new mail in the running classic Outlook, shown for the user to read,
    change and send: `to` the names (one is resolved where the address book
    knows it, and stays as text where not), the user's own left out.

    Only ever shown, never sent. Outlook is joined, not started, as for the
    calendar. Blocks on Outlook: call it from a worker thread. Raises
    Unavailable.
    """
    if sys.platform != "win32":
        raise Unavailable(t("A mail draft needs the classic Outlook on Windows."))
    import teams
    error = None
    try:
        with teams._com():
            try:
                import comtypes.client
                _draft(comtypes.client, to, subject, html)
            except Unavailable as exc:
                error = str(exc)
            except OSError:
                error = t("Outlook is not running. Open it and try again.")
            except Exception as exc:
                error = t("Outlook did not make the draft: {error}", error=exc)
            finally:
                # Only the words are kept: an exception raised in here would
                # hold what COM made, through its traceback, past the point
                # COM leaves the thread, and a release after that may crash.
                gc.collect()
    except Exception as exc:
        error = t("Outlook did not make the draft: {error}", error=exc)
    if error:
        raise Unavailable(error)


def _draft(client, to, subject, html):
    # Every COM object lives in this frame, which is gone before COM is.
    app = client.GetActiveObject("Outlook.Application", dynamic=True)
    try:
        me = (app.Session.CurrentUser.Name or "").casefold()
    except Exception:
        me = ""
    mail = app.CreateItem(0)   # olMailItem
    for name in to:
        if name.strip() and name.strip().casefold() != me:
            mail.Recipients.Add(name.strip())
    try:
        mail.Recipients.ResolveAll()
    except Exception:
        pass    # a name the address book does not know stays as it is written
    # The user named another way - by address, as "Last, First", with the
    # company after the name - is told only by the entry it resolved to.
    # Taken out from the last, so the indexes still to look at stay right.
    try:
        session = app.Session
        mine = session.CurrentUser.AddressEntry.ID
        recipients = mail.Recipients
        for n in range(recipients.Count, 0, -1):
            try:
                # Outlook's own comparison: one entry can have two IDs that
                # are not the same string.
                if session.CompareEntryIDs(recipients.Item(n).AddressEntry.ID, mine):
                    recipients.Remove(n)
            except Exception:
                pass    # one Outlook will not say who it is stays in
    except Exception:
        pass    # nor is anyone taken out while it will not say who the user is
    mail.Subject = subject
    # Shown first: that is when Outlook puts the signature in, and the
    # minutes go above it.
    mail.Display(False)
    try:
        body = mail.HTMLBody or ""
        opening = re.search(r"<body[^>]*>", body, re.IGNORECASE)
        mail.HTMLBody = (body[:opening.end()] + html + body[opening.end():]
                         if opening else html + body)
    except Exception as exc:
        # The draft is on the user's screen by now, blank but for the
        # signature: "no draft" would send them looking for another.
        raise Unavailable(t("Outlook opened the draft but could not put the "
                            "minutes in it: {error}", error=exc)) from None
