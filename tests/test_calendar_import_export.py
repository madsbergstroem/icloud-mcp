"""Calendar import and export: export keeps the stored events whole (a series stays a series), import previews
first and creates only on confirm, guests and organizers are never carried over, and a file whose uids are
already on the target calendar imports as nothing the second time. The round trip export -> import -> export
preserves the events."""
import contextlib
import re

import icalendar
import pytest

from icloud_mcp.cal import CalendarError, CalendarService
from icloud_mcp.config import Settings

SOURCE = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//other//EN\r\n"
          "BEGIN:VTIMEZONE\r\nTZID:Europe/Amsterdam\r\nBEGIN:STANDARD\r\nDTSTART:19701025T030000\r\n"
          "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\r\nTZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\nTZNAME:CET\r\n"
          "END:STANDARD\r\nEND:VTIMEZONE\r\n"
          "BEGIN:VEVENT\r\nUID:series-1\r\nDTSTAMP:20260924T120000Z\r\nDTSTART;TZID=Europe/Amsterdam:20261005T090000\r\n"
          "DTEND;TZID=Europe/Amsterdam:20261005T100000\r\nRRULE:FREQ=WEEKLY;COUNT=4\r\nSUMMARY:Team standup\r\nEND:VEVENT\r\n"
          "BEGIN:VEVENT\r\nUID:one-off\r\nDTSTAMP:20260924T120000Z\r\nDTSTART:20261010T140000Z\r\nDTEND:20261010T150000Z\r\n"
          "SUMMARY:Dentist\r\nORGANIZER:mailto:someone@example.com\r\nATTENDEE:mailto:guest@example.com\r\nEND:VEVENT\r\n"
          "END:VCALENDAR\r\n")


class Obj:
    def __init__(self, url, data):
        self.url, self.data = url, data


class Cal:
    def __init__(self, name, objects=()):
        self.name = name
        self.url = f"https://caldav.example/123/calendars/{name.lower()}/"
        self.objects = list(objects)
        self.saved = []

    def search(self, start=None, end=None, event=True, expand=False):
        return list(self.objects)

    def save_event(self, ical):
        uid = re.search(r"^UID:(.+)$", ical, re.M).group(1).strip()
        self.objects.append(Obj(self.url + uid + ".ics", ical))
        self.saved.append(ical)


def by_href(cal, uid):
    return next((o for o in cal.objects if f"UID:{uid}" in o.data), None)


@pytest.fixture
def make_svc(tmp_path, monkeypatch):
    for k, v in dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="xxxx-xxxx-xxxx-xxxx", DATA_DIR=str(tmp_path),
                     MCP_PUBLIC_URL="https://mcp.example.com", MCP_OWNER_PASSWORD="o" * 16).items():
        monkeypatch.setenv(k, v)

    def make(cal):
        s = CalendarService(Settings.from_env())

        @contextlib.contextmanager
        def principal():
            yield object()
        monkeypatch.setattr(s, "_principal", principal)
        monkeypatch.setattr(s, "_pick", lambda p, name: [cal])
        monkeypatch.setattr(s, "_cal_name", lambda c: c.name)
        monkeypatch.setattr(s, "_default_calendar", lambda cals: cals[0])
        monkeypatch.setattr(s, "_by_href", by_href)
        return s
    return make


def summaries(ics_text):
    parsed = icalendar.Calendar.from_ical(ics_text)
    return sorted(str(c.get("summary")) for c in parsed.walk("VEVENT"))


def test_export_keeps_the_series_whole(make_svc):
    cal = Cal("Calendar", [Obj("https://caldav.example/123/calendars/calendar/a.ics", SOURCE)])
    out = make_svc(cal).export_events("2026-10-01", "2026-10-31")
    assert out["events"] == 2 and out["calendars"] == ["Calendar"]
    parsed = icalendar.Calendar.from_ical(out["ics"])
    events = parsed.walk("VEVENT")
    master = next(c for c in events if str(c.get("uid")) == "series-1")
    assert master.get("rrule") is not None                       # exported as a series, not expanded occurrences
    assert parsed.walk("VTIMEZONE")                             # the zone the times refer to travels with the file
    assert summaries(out["ics"]) == ["Dentist", "Team standup"]


def test_import_previews_then_creates_and_strips_guests(make_svc):
    cal = Cal("Calendar")
    s = make_svc(cal)
    preview = s.import_events(SOURCE)
    assert preview["imported"] is False and preview["would_create"] == 2 and preview["already_on_calendar"] == 0
    assert cal.saved == []                                       # the preview writes nothing
    dentist = next(e for e in preview["events"] if e["summary"] == "Dentist")
    assert dentist["guests_not_carried_over"] == 1
    done = s.import_events(SOURCE, confirm=True)
    assert done["imported"] is True and done["created"] == 2 and len(cal.saved) == 2
    joined = "\n".join(cal.saved)
    assert "ATTENDEE" not in joined and "ORGANIZER" not in joined   # importing never invites anyone
    assert sorted(x for doc in cal.saved for x in summaries(doc)) == ["Dentist", "Team standup"]


def test_importing_the_same_file_twice_creates_nothing_the_second_time(make_svc):
    cal = Cal("Calendar")
    s = make_svc(cal)
    assert s.import_events(SOURCE, confirm=True)["created"] == 2
    again = s.import_events(SOURCE)
    assert again["would_create"] == 0 and again["already_on_calendar"] == 2
    assert s.import_events(SOURCE, confirm=True)["created"] == 0 and len(cal.saved) == 2


def test_a_series_and_its_exception_import_as_one_object(make_svc):
    two = SOURCE.replace("END:VCALENDAR",
                         "BEGIN:VEVENT\r\nUID:series-1\r\nDTSTAMP:20260924T120000Z\r\n"
                         "RECURRENCE-ID;TZID=Europe/Amsterdam:20261012T090000\r\n"
                         "DTSTART;TZID=Europe/Amsterdam:20261012T110000\r\nDTEND;TZID=Europe/Amsterdam:20261012T120000\r\n"
                         "SUMMARY:Team standup (moved)\r\nEND:VEVENT\r\nEND:VCALENDAR")
    cal = Cal("Calendar")
    done = make_svc(cal).import_events(two, confirm=True)
    assert done["created"] == 2 and done["count"] == 3           # two stored objects, three events between them
    series = next(x for x in cal.saved if "RRULE" in x)
    assert "Team standup (moved)" in series                      # the exception rides in the same object as its master


def test_round_trip_export_import_export(make_svc):
    source = Cal("Calendar", [Obj("https://caldav.example/123/calendars/calendar/a.ics", SOURCE)])
    exported = make_svc(source).export_events("2026-10-01", "2026-10-31")["ics"]
    target = Cal("Work")
    assert make_svc(target).import_events(exported, confirm=True)["created"] == 2
    again = make_svc(target).export_events("2026-10-01", "2026-10-31")
    assert again["events"] == 2 and summaries(again["ics"]) == ["Dentist", "Team standup"]
    uids = sorted(str(c.get("uid")) for c in icalendar.Calendar.from_ical(again["ics"]).walk("VEVENT"))
    assert uids == ["one-off", "series-1"]


UID_LESS = """BEGIN:VCALENDAR\r
VERSION:2.0\r
PRODID:-//x//EN\r
BEGIN:VEVENT\r
DTSTAMP:20261201T100000Z\r
DTSTART:20261222T090000\r
DTEND:20261222T100000\r
SUMMARY:No uid here\r
END:VEVENT\r
END:VCALENDAR\r
"""


def test_import_of_a_uid_less_file_still_dedupes(make_svc):
    """An event without a uid gets one derived from its contents, so importing the same file twice adds nothing."""
    cal = Cal("Calendar")
    s = make_svc(cal)
    assert s.import_events(UID_LESS, confirm=True)["created"] == 1
    again = s.import_events(UID_LESS)
    assert again["would_create"] == 0 and again["already_on_calendar"] == 1
    assert len(cal.saved) == 1


def test_import_refuses_files_it_cannot_use(make_svc):
    s = make_svc(Cal("Calendar"))
    with pytest.raises(CalendarError, match="not a readable iCalendar"):
        s.import_events("this is not a calendar file")
    with pytest.raises(CalendarError, match="holds no events"):
        s.import_events("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nEND:VCALENDAR\r\n")
    with pytest.raises(CalendarError, match="too large"):
        s.import_events("x" * 2_000_001)


def test_the_tools_are_registered_and_import_is_a_write(tmp_path, monkeypatch):
    import asyncio
    import dataclasses  # noqa: F401  (keeps the import block parallel with the other tool tests)
    from icloud_mcp.server import create_server
    for k, v in dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="xxxx-xxxx-xxxx-xxxx", DATA_DIR=str(tmp_path),
                     MCP_PUBLIC_URL="https://mcp.example.com", MCP_OWNER_PASSWORD="o" * 16, BRIDGE_TOKEN="b" * 40).items():
        monkeypatch.setenv(k, v)
    settings = Settings.from_env()

    async def listed(s):
        mcp, _ = create_server(s)
        return {t.name: t for t in await mcp.list_tools()}
    tools = asyncio.run(listed(settings))
    assert tools["calendar_export_events"].annotations.read_only_hint is True
    assert tools["calendar_import_events"].annotations.read_only_hint is False
    tools = asyncio.run(listed(dataclasses.replace(settings, read_only=True)))
    assert "calendar_import_events" not in tools and "calendar_export_events" in tools
