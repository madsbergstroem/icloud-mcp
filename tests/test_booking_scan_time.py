"""A message cannot make the scan for booking markup slow, however its script tags are built."""
import json
import time

import pytest

from icloud_mcp.extract import MAX_HTML, from_json_ld


@pytest.mark.parametrize("unit", ['<script type="application/ld+json">', "<script ", '<script type="application/ld+json"', "</script", '<script type="application/ld+json">' + "</script " * 20,
                                  "<script type=" + " " * 50])
def test_unclosed_script_tags_do_not_stall_the_booking_scan(unit):
    html = (unit * (MAX_HTML // len(unit) + 1))[:MAX_HTML]
    t0 = time.monotonic()
    assert from_json_ld(html) == []
    assert time.monotonic() - t0 < 5                       # was minutes, with the interpreter lock held


def test_bookings_are_still_found_between_other_scripts():
    doc = json.dumps({"@type": "EventReservation", "reservationNumber": "T-1", "reservationFor": {
        "@type": "Event", "name": "Show", "startDate": "2026-09-22T20:00:00+02:00"}})
    html = f"<script>var a = 1;</script><SCRIPT id='x' type = 'application/ld+json'>\n{doc}\n</SCRIPT ><script src='y'></script>"
    assert [b["calendar_event"]["summary"] for b in from_json_ld(html)] == ["Show"]


@pytest.mark.parametrize("before", ["<script src='y'/>", "<script>var a = 1;", "<script async src='y'>\n<p>text</p>"])
def test_a_script_left_open_does_not_hide_the_booking_after_it(before):
    doc = json.dumps({"@type": "EventReservation", "reservationNumber": "T-1", "reservationFor": {
        "@type": "Event", "name": "Show", "startDate": "2026-09-22T20:00:00+02:00"}})
    assert len(from_json_ld(f'{before}<script type="application/ld+json">{doc}</script>')) == 1


def test_deeply_nested_markup_is_skipped():
    assert from_json_ld('<script type="application/ld+json">' + "[" * 200_000 + "</script>") == []


def test_a_longer_tag_name_does_not_end_the_booking():
    doc = json.dumps({"@type": "EventReservation", "reservationNumber": "T-1", "description": "uses </script-editor>", "reservationFor": {
        "@type": "Event", "name": "Show", "startDate": "2026-09-22T20:00:00+02:00"}})
    assert len(from_json_ld(f'<script type="application/ld+json">{doc}</script>')) == 1
