"""calendar_delete_event is a two-step delete: the first call previews and deletes nothing, a token
bound to the event as read is required for the second, and a stale token is refused."""
import contextlib

import pytest

from icloud_mcp.cal import CalendarError, CalendarService
from icloud_mcp.config import Settings

ICS = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\nUID:ev1\r\nDTSTAMP:20260924T120000Z\r\n"
       "DTSTART:20261001T090000Z\r\nDTEND:20261001T100000Z\r\nSUMMARY:Dentist\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


class Obj:
    def __init__(self, url, data):
        self.url, self.data = url, data


class Cal:
    def __init__(self, name):
        self.name, self.url = name, f"https://caldav.example/123/calendars/{name.lower()}/"


@pytest.fixture
def svc(tmp_path, monkeypatch):
    for k, v in dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="<redacted>", DATA_DIR=str(tmp_path),
                     MCP_PUBLIC_URL="https://mcp.example.com", MCP_OWNER_PASSWORD="<redacted>" * 16).items():
        monkeypatch.setenv(k, v)
    s = CalendarService(Settings.from_env())
    cal = Cal("Calendar")
    obj = Obj(cal.url + "ev1.ics", ICS)
    deleted = []

    @contextlib.contextmanager
    def principal():
        yield object()
    monkeypatch.setattr(s, "_principal", principal)
    monkeypatch.setattr(s, "_find", lambda p, uid, name: (cal, obj))
    monkeypatch.setattr(s, "_cal_name", lambda c: c.name)
    monkeypatch.setattr(s, "_delete_conditional", lambda o, uid: deleted.append(uid))
    return s, deleted


def test_delete_event_previews_then_deletes(svc):
    s, deleted = svc
    r = s.delete_event("ev1")
    assert r["deleted"] is False and r["event"] == {"uid": "ev1", "summary": "Dentist", "calendar": "Calendar"}
    assert r["confirm_token"] and deleted == []
    with pytest.raises(CalendarError, match="confirm_token"):
        s.delete_event("ev1", confirm_token="bogus")
    assert deleted == []
    r = s.delete_event("ev1", confirm_token=r["confirm_token"])
    assert r["deleted"] is True and r["summary"] == "Dentist" and deleted == ["ev1"]
