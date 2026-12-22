"""The extraction bounds (audit L10): an .ics part stops after MAX_ICS_EVENTS events instead of walking
and parsing every one, and the JSON-LD walk gives up past its depth and node budgets."""
import json

from icloud_mcp.extract import from_ics, from_json_ld


def test_ics_reading_stops_at_the_event_bound():
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0"]
    for i in range(300):
        lines += ["BEGIN:VEVENT", f"UID:e{i}", "DTSTAMP:20260924T120000Z", "DTSTART:20261001T090000Z",
                  "DTEND:20261001T100000Z", f"SUMMARY:Event {i}", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    data = ("\r\n".join(lines) + "\r\n").encode()
    assert len(from_ics(data)) == 100   # the walk stops at the bound instead of parsing all 300 events


def test_json_ld_walk_stops_at_its_depth_budget():
    def reservation(name):
        return {"@type": "EventReservation", "reservationNumber": "T-1",
                "reservationFor": {"@type": "Event", "name": name, "startDate": "2026-09-22T20:00:00+02:00"}}

    def nest(node, levels):
        for _ in range(levels):
            node = {"@graph": [node]}
        return node

    html = "".join(f'<script type="application/ld+json">{json.dumps(d)}</script>'
                   for d in (nest(reservation("Shallow Show"), 3), nest(reservation("Deep Show"), 60)))
    got = from_json_ld(html)
    assert [g["calendar_event"]["summary"] for g in got] == ["Shallow Show"]   # the one buried past the depth budget is never reached
