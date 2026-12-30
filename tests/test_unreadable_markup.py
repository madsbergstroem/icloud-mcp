"""One message with markup or a charset the libraries cannot handle can still be read, and does not close the approval pages."""
import email
from email import policy

import pytest

from icloud_mcp.mail import html_to_text
from test_dashboard import PASSWORD, client, signed_in, web  # noqa: F401
from test_drafts_and_folders import env  # noqa: F401

LIST = "<p>Fish &amp; chips</p><ol start><li>SECRET</ol>"                    # html2text raises AssertionError on a start without a number
HEAD = "From: Sam <sam@example.com>\r\nTo: me@icloud.com\r\nSubject: Report\r\nMessage-ID: <1@example.org>\r\nMIME-Version: 1.0\r\n"
MAILS = {"list": f"{HEAD}Content-Type: text/html; charset=utf-8\r\n\r\n{LIST}".encode(),
         "charset": f"{HEAD}Content-Type: text/plain; charset=idna\r\n\r\nSECRET ".encode() + b"\xe9"}


def test_the_words_remain_when_html2text_fails():
    text = html_to_text(LIST)
    assert "Fish & chips" in text and "SECRET" in text and "<" not in text


@pytest.mark.parametrize("raw", MAILS.values(), ids=MAILS)
def test_a_received_message_can_be_read(env, raw):  # noqa: F811
    mail, imap, _ = env
    assert "SECRET" in mail.get_message("INBOX", imap.add("INBOX", raw))["text"]


@pytest.mark.parametrize("raw", MAILS.values(), ids=MAILS)
async def test_the_approval_pages_open(web, raw):  # noqa: F811
    app, mcp, *_ = web()
    mail = mcp._icloud_dashboard.sources["external"].registry.get("mail.send").executor.svc
    mail.send(to=["bob@example.org"], subject="Lunch", body="See you.")
    msg = email.message_from_bytes(raw.replace(b"sam@example.com", b"me@icloud.com"), policy=policy.default)
    qid = mail._queue_checked(msg)["outbox_id"]
    async with client(app) as c:
        await signed_in(c)
        it = (await c.get(f"/dashboard/api/items/external:{qid}")).json()
        assert "SECRET" in it["text"]
        assert (await c.get("/dashboard/api/today")).status_code == 200
    app, *_ = web(DASHBOARD="false")                    # the same data folder, so the same queue
    async with client(app) as c:
        page = (await c.post("/outbox", data={"password": PASSWORD})).text
    assert "Lunch" in page and "SECRET" in page
