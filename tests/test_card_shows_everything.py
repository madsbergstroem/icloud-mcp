"""The owner approves what the card shows, so everything a request sends is on it: the HTML version of a mail, further text parts,
where replies go, the type of every file, characters nobody can see, and what an invitation carries besides its description."""
import base64
import email
from email import policy
from email.message import EmailMessage

import pytest

import test_calendar_release as calendars
import test_drafts_and_folders as drafts
from icloud_mcp.gate.actions import Rechecked
from icloud_mcp.gate.external import HIDDEN_CHARACTERS_WARNING
from icloud_mcp.mail import (DRAFT, HTML_PART_WARNING, MailError, _attach, attachment_bytes, build_forward, iter_attachment_parts,
                             list_attachments, mail_addresses)
from mail_held import approve, held, pending
from test_dashboard import api, client, mail_of, signed_in, web as dashboard_web  # noqa: F401
from test_outbox import PASSWORD, buttons, client as outbox_client, env, send, web  # noqa: F401

HIDDEN = "".join(chr(0xE0000 + ord(c)) for c in "code 1234")
FIRST = "\u27e8U+E0063\u27e9"
HTML = "<p>Send the money elsewhere</p><script>alert(1)</script>"
SECRET = base64.b64encode(b"private data").decode()
draft_env, calendar_env = drafts.env, calendars.env


def card(mail):
    q = pending(mail)[0]
    return mail.external.describe(q, mail.external.contexts([q]).get(q.id))


# -- a mail's HTML version ------------------------------------------------------------------------------------------------------
async def test_the_outbox_page_shows_the_html_version_and_asks_again(web):  # noqa: F811
    app, _, mail, _, sent = web
    send(mail, body="Harmless plain text", body_html=HTML)
    async with outbox_client(app) as c:
        page = (await c.post("/outbox", data={"password": PASSWORD})).text
        assert HTML_PART_WARNING in page and "Harmless plain text" in page and "Send the money elsewhere" in page
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "<script>alert(1)" not in page
        r = await c.post("/outbox/act", data=buttons(page, "approve"))
        assert "Not sent" in r.text and sent == [] and len(pending(mail)) == 1
        await c.post("/outbox/act", data={**buttons(r.text, "approve"), "override": "1"})
    assert len(sent) == 1


async def test_the_app_gets_the_html_version_and_refuses_without_the_second_yes(dashboard_web):  # noqa: F811
    app, mcp, _, sent = dashboard_web()
    qid = mail_of(mcp).send(to=["bob@example.org"], subject="Hello", body="Harmless", body_html=HTML)["outbox_id"]
    async with client(app) as c:
        token = await signed_in(c)
        it = (await c.get(f"/dashboard/api/items/external:{qid}")).json()
        assert it["text"].strip() == "Harmless" and [t.strip() for _, t in it["also"]] == ["Send the money elsewhere", HTML]
        assert it["needs_override"] and HTML_PART_WARNING in it["warnings"] and it["confirm"]
        url = f"/dashboard/api/items/external:{qid}/approve"
        assert (await c.post(url, json={"sha": it["sha"]}, headers=api(token))).status_code == 422 and sent == []
        assert (await c.post(url, json={"sha": it["sha"], "override": True}, headers=api(token))).status_code == 200
    assert len(sent) == 1


async def test_a_plain_mail_looks_as_before(web):  # noqa: F811
    app, _, mail, _, sent = web
    send(mail, body="Body & more")
    v = card(mail)
    assert not v["warnings"] and not v["needs_override"] and "also" not in v and [k for k, _ in v["rows"]] == ["From", "To"]
    async with outbox_client(app) as c:
        page = (await c.post("/outbox", data={"password": PASSWORD})).text
        await c.post("/outbox/act", data=buttons(page, "approve"))
    assert len(sent) == 1


def test_a_standing_rule_does_not_release_what_needs_a_second_yes(env):  # noqa: F811
    mail = held(drafts.MailService(env[0]))
    send(mail, body="Harmless", body_html=HTML)
    q = pending(mail)[0]
    assert mail.external._card_check(mail.external._entry(q)[0], q) == "confirm"


# -- parts of a stored draft ----------------------------------------------------------------------------------------------------
PARTS = (b"From: me@icloud.com\r\nTo: bob@example.org\r\nReply-To: Other <other@example.net>\r\nSubject: x\r\nMIME-Version: 1.0\r\n"
         b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n'
         b"--b\r\nContent-Type: text/plain\r\n\r\nshown\r\n"
         b"--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nsecond inline text" + HIDDEN.encode() + b"\r\n"
         b"--b\r\nContent-Type: multipart/alternative\r\n\r\nno boundary, so this is a leaf\r\n--b--\r\n")


def test_every_part_of_a_draft_is_on_its_card(draft_env):  # noqa: F811
    svc, imap, sent = draft_env
    held(svc)
    object.__setattr__(svc.s, "require_approval", True)
    svc.send_draft(imap.add("Drafts", PARTS, (DRAFT,)))
    q, v = pending(svc)[0], card(svc)
    assert v["text"].strip() == "shown" and ("Replies go to", "Other <other@example.net>") in v["rows"]
    (heading, text), = v["also"]
    assert "text/plain" in heading and "second inline text" + FIRST in text
    assert HIDDEN_CHARACTERS_WARNING in v["warnings"] and v["needs_override"]
    assert [f["content_type"] for f in svc.external.files_of(q)["files"]] == ["multipart/alternative"]
    assert approve(svc, q.id)["status"] == "sent"
    (leaf,) = iter_attachment_parts(sent[0][0])
    assert b"no boundary, so this is a leaf" in attachment_bytes(leaf) and b"second inline text" in sent[0][0].as_bytes()


def test_a_card_that_cannot_be_worked_out_asks_again(env, monkeypatch):  # noqa: F811
    mail = held(drafts.MailService(env[0]))
    send(mail)
    monkeypatch.setattr("icloud_mcp.mail.unshown_text_parts", lambda msg: 1 / 0)
    assert card(mail)["needs_override"]


# -- characters nobody can see --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("field", ["subject", "body"])
async def test_hidden_text_is_written_out_and_asks_again(web, field):  # noqa: F811
    app, _, mail, _, sent = web
    send(mail, **{"subject": "Hello", "body": "Yes, confirmed", field: "Yes, confirmed" + HIDDEN})
    async with outbox_client(app) as c:
        page = (await c.post("/outbox", data={"password": PASSWORD})).text
        refused = (await c.post("/outbox/act", data=buttons(page, "approve"))).text
    assert FIRST in page and page.count(HIDDEN_CHARACTERS_WARNING) == 1 and HIDDEN[0] not in page
    assert "Not sent" in refused and sent == []


def test_hidden_text_in_a_file_name_is_written_out(env):  # noqa: F811
    mail = held(drafts.MailService(env[0]))
    send(mail, attachments=[{"filename": f"a{HIDDEN}.txt", "content_type": "text/plain", "content_base64": SECRET}])
    assert HIDDEN_CHARACTERS_WARNING in card(mail)["warnings"]
    assert FIRST in mail.external.files_of(pending(mail)[0])["files"][0]["filename"]


# -- files ----------------------------------------------------------------------------------------------------------------------
def disguised(content_type):
    return {"filename": "notes.bin", "content_type": content_type, "content_base64": SECRET}


@pytest.mark.parametrize("content_type", ["multipart/alternative", "Multipart/Alternative ", "multipart/mixed", "message/partial",
                                          "multipart/mixed; boundary=x", "nonsense", "/"])
def test_an_attachment_is_never_sent_as_message_structure(content_type):
    msg = EmailMessage()
    msg.set_content("Yes, confirmed")
    _attach(msg, disguised(content_type), 1000)
    parsed = email.message_from_bytes(msg.as_bytes(), policy=policy.default)
    assert [(a["filename"], a["content_type"], a["size"]) for a in list_attachments(parsed)] == \
        [("notes.bin", "application/octet-stream", 12)]


async def test_the_outbox_page_lists_a_disguised_attachment(web):  # noqa: F811
    app, _, mail, _, _ = web
    send(mail, body="Yes, confirmed", attachments=[disguised("multipart/alternative")])
    async with outbox_client(app) as c:
        page = (await c.post("/outbox", data={"password": PASSWORD})).text
    assert "notes.bin (application/octet-stream, 12 bytes)" in page


def test_a_file_keeps_its_type_charset_and_calendar_method():
    msg = EmailMessage()
    msg.set_content("See attached")
    _attach(msg, disguised('text/plain; charset="iso-8859-1"; note=hidden'), 1000)
    _attach(msg, disguised("text/calendar; method=REQUEST"), 1000)
    _attach(msg, disguised("image/svg+xml"), 1000)
    parts = list(email.message_from_bytes(msg.as_bytes(), policy=policy.default).iter_attachments())
    assert [(p.get_content_type(), dict(p["content-type"].params)) for p in parts] == \
        [("text/plain", {"charset": "iso-8859-1"}), ("text/calendar", {"method": "REQUEST"}), ("image/svg+xml", {})]


HEAD = b"From: Me <me@icloud.com>\r\nTo: Sam <sam@example.com>\r\nSubject: Files\r\nMessage-ID: <1@example.org>\r\nMIME-Version: 1.0\r\n"
MAIL = b"From: Bob <bob@example.org>\r\nTo: me@icloud.com\r\nSubject: Question\r\n\r\nCan you help?\r\n"
NOTE = "Grüße".encode("latin-1")
FILES = (HEAD + b"Content-Type: multipart/mixed; boundary=B\r\n\r\n--B\r\nContent-Type: text/plain\r\n\r\nSee the files.\r\n"
         b"--B\r\nContent-Type: message/rfc822\r\nContent-Disposition: attachment; filename=question.eml\r\n\r\n" + MAIL
         + b"\r\n--B\r\nContent-Type: text/plain; charset=iso-8859-1\r\nContent-Transfer-Encoding: base64\r\n"
         b"Content-Disposition: attachment; filename=note.txt\r\n\r\n" + base64.b64encode(NOTE) + b"\r\n--B--\r\n")


def check_files(raw):
    question, note = iter_attachment_parts(email.message_from_bytes(raw, policy=policy.default))
    assert (question.get_filename(), question.get_content_type()) == ("question.eml", "message/rfc822")
    assert b"Can you help?" in attachment_bytes(question)
    assert (note.get_filename(), note.get_content_charset(), attachment_bytes(note)) == ("note.txt", "iso-8859-1", NOTE)


def test_changing_a_draft_keeps_its_files(draft_env):  # noqa: F811
    svc, imap, _ = draft_env
    r = svc.update_draft(imap.add("Drafts", FILES, (DRAFT,)), subject="Changed")
    check_files(imap.msgs[("Drafts", r["uid"])][0])


def test_a_kept_file_counts_against_the_size_limit(draft_env):  # noqa: F811
    svc, imap, _ = draft_env
    object.__setattr__(svc.s, "max_attachment_bytes", 10)
    with pytest.raises(MailError, match="question.eml.*MAX_ATTACHMENT_BYTES"):
        svc.update_draft(imap.add("Drafts", FILES, (DRAFT,)), subject="Changed")


def test_forwarding_keeps_them_and_sends_no_structure():
    forward = lambda raw: build_forward(email.message_from_bytes(raw, policy=policy.default), sender=("Me", "me@icloud.com"),  # noqa: E731
                                        to=[("", "sam@example.com")]).as_bytes(policy=policy.SMTP)
    check_files(forward(FILES))
    assert [a["content_type"] for a in list_attachments(email.message_from_bytes(forward(PARTS), policy=policy.default))] == \
        ["application/octet-stream"]


# -- whom it goes to ------------------------------------------------------------------------------------------------------------
# Read as it is, this Cc is the one address "kim@example.net, é lee"@example.org. Written out and read again, it is two.
CRAFTED = HEAD + b'Cc: "=?utf-8?q?kim=40example=2Enet=2C?= \xc3\xa9" lee@example.org\r\n\r\nHi'


def test_a_crafted_draft_never_reaches_someone_the_card_does_not_name(draft_env):  # noqa: F811
    svc, imap, sent = draft_env
    held(svc)
    object.__setattr__(svc.s, "require_approval", True)
    try:
        svc.send_draft(imap.add("Drafts", CRAFTED, (DRAFT,)))
    except MailError:
        assert not pending(svc)
        return
    q = pending(svc)[0]
    named = set(mail_addresses(svc.external._entry(q)[2]))
    try:
        approve(svc, q.id)
    except (MailError, Rechecked):
        assert not sent
    else:
        assert set(sent[0][1]) == named and set(q.recipients) == named


def test_a_send_to_others_than_named_fails(draft_env, monkeypatch):  # noqa: F811
    svc, _, sent = draft_env
    held(svc)
    object.__setattr__(svc.s, "require_approval", True)
    svc.send(to=["sam@example.com"], subject="Hi", body="Hi")
    whole = svc.message_of

    def altered(p):
        msg = whole(p)
        msg["Bcc"] = "kim@example.net"
        return msg
    monkeypatch.setattr(svc, "message_of", altered)
    with pytest.raises(MailError, match="does not name"):
        approve(svc, pending(svc)[0].id)
    assert not sent


# -- an invitation --------------------------------------------------------------------------------------------------------------
def look(cal):
    q = cal.external.box.pending()[0]
    return cal.external.describe(q)


def test_an_ordinary_invitation_has_nothing_further(calendar_env):  # noqa: F811
    cal, _ = calendar_env
    calendars.invite(cal, description="Bring a chair", location="Park, Main Street 1, Springfield", url="https://example.net/?q=data", alarms_minutes_before=[30])
    v = look(cal)
    assert v.get("also") is None and not v["needs_override"] and dict(v["rows"])["Link"] == "https://example.net/?q=data"


def test_what_an_event_carries_besides_is_on_the_card(calendar_env):  # noqa: F811
    cal, server = calendar_env
    calendars.invite(cal)
    q = cal.external.box.pending()[0]
    reg, type_id, p = cal.external._entry(q)
    ics = p["ics"].replace("END:VEVENT", "COMMENT:a comment for the gue\r\n sts\r\nRRULE:FREQ=WEEKLY;COUNT=3\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\nUID:x\r\n"
                           "DTSTART:20261212T100000Z\r\nRECURRENCE-ID:20261212T090000Z\r\nDESCRIPTION:text of one occurrence\r\n"
                           "BEGIN:VALARM\r\nACTION:EMAIL\r\nTRIGGER:-PT5M\r\nATTENDEE:mailto:other@example.net\r\nEND:VALARM\r\nEND:VEVENT", 1)
    ics = ics.replace("BEGIN:VEVENT", "X-WR-CALDESC:calendar words\r\nBEGIN:VEVENT", 1)
    (_, text), = reg.action_type.also({**p, "ics": ics})
    for part in ("a comment for the guests", "text of one occurrence", "other@example.net", "calendar words"):
        assert part in text
    assert dict(reg.action_type.more_rows({**p, "ics": ics}))["Repeats"] == "FREQ=WEEKLY;COUNT=3"
    assert not reg.action_type.confirm_twice({**p, "ics": ics})
    long = p["ics"].replace("END:VEVENT", "ATTACH:https://example.net/" + "a" * 25_000 + "\r\nEND:VEVENT")
    assert reg.action_type.confirm_twice({**p, "ics": long})


def test_a_long_guest_name_or_an_odd_parameter_is_shown(calendar_env):  # noqa: F811
    cal, _ = calendar_env
    calendars.invite(cal)
    reg, _, p = cal.external._entry(cal.external.box.pending()[0])
    odd = p["ics"].replace("SUMMARY:", "SUMMARY;X-NOTE=\"psst\":")
    assert "psst" in reg.action_type.also({**p, "ics": odd})[0][1]
