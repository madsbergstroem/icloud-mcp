"""What an event can carry to other people: alarms that send mail."""
import icalendar

import test_calendar_import_export as calendar_io

make_svc = calendar_io.make_svc


def alarm(action, *extra):
    return "\r\n".join(["BEGIN:VALARM", "TRIGGER:-PT15M", *([f"ACTION:{action}"] if action else []), "DESCRIPTION:x", *extra, "END:VALARM", ""])


def test_imported_alarms_stay_on_the_owners_devices(make_svc):
    alarms = (alarm("EMAIL", "SUMMARY:x", "ATTENDEE:mailto:other@example.net") + alarm("PROCEDURE", "ATTACH:https://example.net/x")
              + alarm("") + alarm("DISPLAY", alarm("EMAIL", "ATTENDEE:mailto:nested@example.net").strip()) + alarm("AUDIO", "ATTACH;VALUE=URI:https://example.net/x.aiff"))
    ics = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\nUID:a1\r\nDTSTAMP:20260924T120000Z\r\n"
           "DTSTART:20261001T090000Z\r\nDTEND:20261001T100000Z\r\nSUMMARY:Dentist\r\n" + alarms
           + "BEGIN:VLOCATION\r\nUID:l1\r\nNAME:Room 2\r\nEND:VLOCATION\r\n"
           "BEGIN:PARTICIPANT\r\nUID:p1\r\nCALENDAR-ADDRESS:mailto:guest@example.net\r\nEND:PARTICIPANT\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    cal = calendar_io.Cal("Calendar")
    svc = make_svc(cal)
    assert svc.import_events(ics)["events"][0]["alarms_not_carried_over"] == 3
    svc.import_events(ics, confirm=True)
    kept = icalendar.Calendar.from_ical(cal.saved[0]).walk("VALARM")
    assert sorted(str(a["action"]) for a in kept) == ["AUDIO", "DISPLAY"]
    assert "example.net" not in cal.saved[0] and "NAME:Room 2" in cal.saved[0]
