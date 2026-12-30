"""Files a waiting mail asks for: the agent gives only a name, the mail waits, and the owner (the item in the dashboard app) or an upload
(PUT /files/<token>) adds the file. Nothing goes out while a file is missing, also with owner approval switched off."""
import base64
import email
import json
from email import policy

import pytest

from icloud_mcp.gate.actions import ExternalError
from icloud_mcp.mail import PENDING_HEADER, MailError
from test_dashboard import BASE, SAME, client, signed_in, web  # noqa: F401  -- web is a fixture

PDF = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"


def mail_of(mcp):
    """The mail service; since package 6b its mail waits as actions of the mail types on the external source."""
    return mcp._icloud_dashboard.sources["external"].registry.get("mail.send").executor.svc


def waiting_mail(mcp):
    return mcp._icloud_dashboard.sources["external"].box.pending()


def ask(mcp, **kw):
    return mail_of(mcp).send(to=["anna@example.org"], subject="Quote for the spring order", body="Hi Anna, here is the quote.",
                             attachments=[{"filename": "Quote-2026.pdf", "content_base64": None}], **kw)


def token_of(result):
    return result["files_to_add"][0]["upload_url"].rsplit("/", 1)[1]


def api(token):
    return {**SAME, "x-csrf": token}


async def item(c, qid):
    return (await c.get(f"/dashboard/api/items/external:{qid}")).json()


async def approve(c, token, qid, sha):
    return await c.post(f"/dashboard/api/items/external:{qid}/approve", json={"sha": sha}, headers=api(token))


async def test_a_mail_without_its_file_waits_and_cannot_be_sent(web, tmp_path):
    app, mcp, _, sent = web()
    r = ask(mcp)
    assert r["status"] == "queued_waiting_for_files" and r["sent"] is False
    assert r["owner_link"] == f"{BASE}/dashboard#/item/mail:{r['outbox_id']}"
    assert r["files_to_add"][0]["filename"] == "Quote-2026.pdf" and r["files_to_add"][0]["upload_url"].startswith(f"{BASE}/files/")
    stored = b"".join(p.read_bytes() for p in tmp_path.glob("approvals.db*"))     # the approval store since package 6a
    assert token_of(r).encode() not in stored                          # only the token's hash is kept on the server
    with pytest.raises(ExternalError, match="still waits for Quote-2026.pdf"):
        mcp._icloud_dashboard.sources["external"].release(waiting_mail(mcp)[0])
    async with client(app) as c:
        token = await signed_in(c)
        q = waiting_mail(mcp)[0]
        resp = await approve(c, token, q.id, q.sha256)
        assert resp.status_code == 409 and "a file is still missing" in resp.json()["error"]
        it = await item(c, q.id)
        assert it["blocked"] is True and it["missing"] == [{"index": 0, "filename": "Quote-2026.pdf"}]
        assert it["max_bytes"] == mcp._icloud_dashboard.s.max_attachment_bytes          # package 6b: the card says it, not a note
        waiting = (await c.get("/dashboard/api/today")).json()["waiting"]
        assert waiting[0]["key"] == f"external:{q.id}" and waiting[0]["blocked"] is True
    assert sent == [] and len(waiting_mail(mcp)) == 1      # still waiting, nothing went out


def test_it_waits_even_when_owner_approval_is_off(web):
    _, mcp, _, sent = web(SEND_REQUIRES_APPROVAL="false")
    assert ask(mcp)["status"] == "queued_waiting_for_files" and sent == []


def test_a_draft_cannot_wait_for_a_file(web):
    _, mcp, _, _ = web()
    with pytest.raises(MailError, match="draft cannot wait"):
        ask(mcp, draft=True)


def test_without_the_dashboard_a_file_cannot_wait(tmp_path, monkeypatch):
    from icloud_mcp.config import Settings
    from icloud_mcp.mail import MailService
    for k, v in dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="aaaa-bbbb-cccc-dddd", MCP_PUBLIC_URL=BASE,
                     DATA_DIR=str(tmp_path), ALLOW_SEND="true", DASHBOARD="false").items():
        monkeypatch.setenv(k, v)
    with pytest.raises(MailError, match="needs the dashboard"):
        MailService(Settings.from_env()).send(to=["anna@example.org"], subject="x", body="y",
                                              attachments=[{"filename": "Quote-2026.pdf", "content_base64": None}])


async def test_an_agent_upload_fills_the_file_and_the_owner_sends_it(web):
    app, mcp, _, sent = web()
    r = ask(mcp)
    async with client(app) as c:
        put = await c.put(f"/files/{token_of(r)}", content=PDF, headers={"content-type": "application/pdf"})
        assert put.status_code == 200 and put.json()["ok"] and put.json()["still_waiting"] == []
        again = await c.put(f"/files/{token_of(r)}", content=PDF)
        assert again.status_code == 404                                # one file, one upload
        assert (await c.put("/files/not-a-token", content=PDF)).status_code == 404
        token = await signed_in(c)
        q = waiting_mail(mcp)[0]
        it = await item(c, q.id)
        assert it["blocked"] is False and it["missing"] == [] and [f["filename"] for f in it["files"]] == ["Quote-2026.pdf"]
        resp = await approve(c, token, q.id, it["sha"])
        assert resp.status_code == 200 and resp.json()["ok"], resp.text
    msg, rcpts = sent[0]
    out = email.message_from_bytes(msg.as_bytes(policy=policy.SMTP), policy=policy.default)
    atts = [p for p in out.iter_attachments()]
    assert rcpts == ["anna@example.org"] and [a.get_filename() for a in atts] == ["Quote-2026.pdf"]
    assert atts[0].get_content() == PDF and atts[0].get_content_type() == "application/pdf"
    assert PENDING_HEADER.lower() not in out.as_string().lower()      # the placeholder's header never leaves


async def test_the_owner_adds_the_file_in_the_app_and_sends_it(web):
    app, mcp, _, sent = web()
    r = ask(mcp)
    qid = r["outbox_id"]
    path = f"/dashboard/attach/{qid}"
    async with client(app) as c:
        out = await c.get(path)                                        # the agent's old link opens the item in the app
        assert out.status_code == 303 and out.headers["location"] == f"/dashboard#/item/mail:{qid}"
        signed_out = await c.post(f"{path}/file", headers=SAME, data={"csrf": "x", "index": "0"},
                                  files={"file": ("Offer_final.pdf", PDF, "application/pdf")})
        assert signed_out.status_code == 401
        token = await signed_in(c)
        it = await item(c, qid)
        assert it["missing"] == [{"index": 0, "filename": "Quote-2026.pdf"}] and it["blocked"] is True
        assert it["text"].strip() == "Hi Anna, here is the quote." and it["to"] == "anna@example.org"
        up = await c.post(f"{path}/file", headers=SAME, data={"csrf": token, "index": "0"},
                          files={"file": ("Offer_final.pdf", PDF, "application/pdf")})
        got = up.json()
        assert up.status_code == 200 and got["ok"] and got["waiting"] == [] and got["other_name"] and got["asked"] == "Quote-2026.pdf"
        it = await item(c, qid)
        assert it["blocked"] is False and it["missing"] == [] and it["approve_label"] == "Send" and it["sha"] == got["sha"]
        act = await approve(c, token, qid, got["sha"])
        assert act.json()["ok"], act.text
        assert (await c.get(f"/dashboard/api/items/external:{qid}")).status_code == 404   # sent: no longer waiting
    att = next(sent[0][0].iter_attachments())
    assert att.get_filename() == "Offer_final.pdf" and att.get_content() == PDF


async def test_an_old_hash_or_a_foreign_origin_changes_nothing(web):
    app, mcp, _, sent = web()
    r = ask(mcp)
    old = waiting_mail(mcp)[0].sha256
    async with client(app) as c:
        await c.put(f"/files/{token_of(r)}", content=PDF)
        token = await signed_in(c)
        stale = await approve(c, token, r["outbox_id"], old)
        assert stale.status_code == 409 and sent == []                 # approved what the owner saw, not what is there now
        foreign = await c.post(f"/dashboard/attach/{r['outbox_id']}/file", headers={"origin": "https://evil.example.net"},
                               data={"csrf": token, "index": "0"}, files={"file": ("x.pdf", PDF, "application/pdf")})
        assert foreign.status_code == 403
        no_token = await c.post(f"/dashboard/attach/{r['outbox_id']}/file", headers=SAME,
                                data={"csrf": "wrong", "index": "0"}, files={"file": ("x.pdf", PDF, "application/pdf")})
        assert no_token.status_code == 403
    assert [f["filename"] for f in mcp._icloud_dashboard.sources["external"].files_of(waiting_mail(mcp)[0])["files"]] == ["Quote-2026.pdf"]


async def test_uploads_keep_to_the_size_limit(web):
    app, mcp, _, _ = web(MAX_ATTACHMENT_BYTES="1000")
    r = ask(mcp)
    async with client(app) as c:
        big = await c.put(f"/files/{token_of(r)}", content=b"x" * 1001)
        assert big.status_code == 413 and "MAX_ATTACHMENT_BYTES" in big.json()["error"]
        empty = await c.put(f"/files/{token_of(r)}", content=b"")
        assert empty.status_code == 400 and "empty" in empty.json()["error"]
        ok = await c.put(f"/files/{token_of(r)}?filename=../../Quote.pdf", content=PDF)
        assert ok.status_code == 200 and json.loads(ok.text)["filename"] == "Quote.pdf"   # no folders in a file name


class _Ctx:
    """What the tool sees of the request: the protocol, the client's capabilities and an echoed request_state."""
    def __init__(self, url: bool, version: str = "2026-07-28", state: str | None = None):
        from mcp.types import ClientCapabilities, ElicitationCapability, FormElicitationCapability, UrlElicitationCapability
        self.protocol_version, self.request_state = version, state
        self.client_capabilities = ClientCapabilities(elicitation=ElicitationCapability(
            url=UrlElicitationCapability() if url else None, form=None if url else FormElicitationCapability()))


ARGS = {"to": ["anna@example.org"], "subject": "Quote for the spring order", "body": "Hi Anna, here is the quote.",
        "attachments": [{"filename": "Quote-2026.pdf"}]}


async def test_a_client_that_opens_links_shows_the_owner_the_item_and_the_mail_is_queued_once(web):
    from mcp.types import InputRequiredResult
    _, mcp, _, _ = web()
    tool = mcp._tool_manager.get_tool("mail_send_message")
    first = await tool.run(ARGS, context=_Ctx(url=True))
    assert isinstance(first, InputRequiredResult)
    ask = first.input_requests["add_file"].params
    assert ask.mode == "url" and ask.url == f"{BASE}/dashboard#/item/mail:{waiting_mail(mcp)[0].id}" and "Quote-2026.pdf" in ask.message
    assert len(waiting_mail(mcp)) == 1
    again = await tool.run(ARGS, context=_Ctx(url=True, state=first.request_state))    # the client's retry after the link
    text = again if isinstance(again, str) else again.content[0].text
    assert json.loads(text)["status"] == "queued_waiting_for_files" and "upload_url" in text
    assert len(waiting_mail(mcp)) == 1                                    # asked once, queued once


@pytest.mark.parametrize("ctx", [_Ctx(url=False), _Ctx(url=True, version="2025-11-25")], ids=["form-only", "older-protocol"])
async def test_other_clients_get_the_link_in_the_result(web, ctx):
    _, mcp, _, _ = web()
    out = await mcp._tool_manager.get_tool("mail_send_message").run(ARGS, context=ctx)
    text = out if isinstance(out, str) else out.content[0].text
    assert json.loads(text)["owner_link"].startswith(f"{BASE}/dashboard#/item/mail:")


async def test_the_activity_log_says_the_mail_waits_and_was_not_sent(web, tmp_path):
    _, mcp, _, _ = web()
    await mcp._tool_manager.get_tool("mail_send_message").run(ARGS, context=_Ctx(url=False))
    line = [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines() if '"mail_send_message"' in x or "send message" in x][-1]
    assert "waiting for your approval" in line["summary"] and not line["summary"].startswith("Sent")


async def test_the_owner_replaces_an_added_file_before_sending(web):
    app, mcp, _, sent = web()
    r = ask(mcp)
    path = f"/dashboard/attach/{r['outbox_id']}"
    async with client(app) as c:
        await c.put(f"/files/{token_of(r)}", content=b"%PDF-1.4 the wrong one\n", headers={"content-type": "application/pdf"})
        token = await signed_in(c)
        files = (await item(c, r["outbox_id"]))["files"]
        assert [(f["filename"], f["added"], f["asked"]) for f in files] == [("Quote-2026.pdf", True, "Quote-2026.pdf")]   # can be replaced or removed
        up = await c.post(f"{path}/file", headers=SAME, data={"csrf": token, "index": "0"},
                          files={"file": ("Offer_final.pdf", PDF, "application/pdf")})
        got = up.json()
        assert up.status_code == 200 and got["ok"] and got["index"] == 0 and got["asked"] == "Quote-2026.pdf" and got["other_name"]
        files = (await item(c, r["outbox_id"]))["files"]
        assert [(f["filename"], f["added"], f["asked"]) for f in files] == [("Offer_final.pdf", True, "Quote-2026.pdf")]
        act = await approve(c, token, r["outbox_id"], got["sha"])
        assert act.json()["ok"], act.text
    out = email.message_from_bytes(sent[0][0].as_bytes(policy=policy.SMTP), policy=policy.default)
    atts = list(out.iter_attachments())
    assert [a.get_filename() for a in atts] == ["Offer_final.pdf"] and atts[0].get_content() == PDF   # one file, the new one
    assert "x-icloud-mcp" not in out.as_string().lower()                # the server's own headers never leave


async def test_removing_an_added_file_makes_the_mail_wait_again(web):
    app, mcp, _, sent = web()
    r = ask(mcp)
    path = f"/dashboard/attach/{r['outbox_id']}"
    async with client(app) as c:
        await c.put(f"/files/{token_of(r)}", content=PDF)
        token = await signed_in(c)
        rm = await c.post(f"{path}/remove", headers=SAME, data={"csrf": token, "index": "0"})
        got = rm.json()
        assert rm.status_code == 200 and got["ok"] and got["waiting"] == ["Quote-2026.pdf"] and got["asked"] == "Quote-2026.pdf"
        it = await item(c, r["outbox_id"])
        assert it["blocked"] is True and it["missing"] == [{"index": 0, "filename": "Quote-2026.pdf"}] and it["sha"] == got["sha"]
        act = await approve(c, token, r["outbox_id"], got["sha"])
        assert act.status_code == 409 and sent == []                   # waiting for the file again, nothing went out
        assert (await c.put(f"/files/{token_of(r)}", content=PDF)).status_code == 404   # the agent's link stays used up
        again = await c.post(f"{path}/remove", headers=SAME, data={"csrf": token, "index": "0"})
        assert again.status_code == 409                                # a placeholder is not a file to remove
        up = await c.post(f"{path}/file", headers=SAME, data={"csrf": token, "index": "0"},
                          files={"file": ("Quote-2026.pdf", PDF, "application/pdf")})
        assert up.json()["ok"] and up.json()["waiting"] == []          # the owner adds it again


async def test_the_agents_own_attachment_cannot_be_removed_or_replaced(web):
    import base64
    app, mcp, _, _ = web()
    r = mail_of(mcp).send(to=["anna@example.org"], subject="Quote", body="Hi Anna.",
                          attachments=[{"filename": "Terms.pdf", "content_base64": base64.b64encode(PDF).decode()},
                                       {"filename": "Quote-2026.pdf", "content_base64": None}])
    path = f"/dashboard/attach/{r['outbox_id']}"
    async with client(app) as c:
        token = await signed_in(c)
        it = await item(c, r["outbox_id"])
        assert [(f["filename"], f["added"]) for f in it["files"]] == [("Terms.pdf", False)]   # the agent's own: not the owner's to remove
        rm = await c.post(f"{path}/remove", headers=SAME, data={"csrf": token, "index": "0"})
        up = await c.post(f"{path}/file", headers=SAME, data={"csrf": token, "index": "0"},
                          files={"file": ("x.pdf", PDF, "application/pdf")})
        assert rm.status_code == 409 and up.status_code == 409
        foreign = await c.post(f"{path}/remove", headers={"origin": "https://evil.example.net"}, data={"csrf": token, "index": "1"})
        assert foreign.status_code == 403


async def test_a_token_prefix_names_the_server_in_the_upload_path(web):
    """One proxy in front of several servers sends each upload to the right one by its path, without reading the body."""
    app, mcp, _, _ = web(FILE_TOKEN_PREFIX="a")
    r = ask(mcp)
    url = r["files_to_add"][0]["upload_url"]
    assert url.startswith(f"{BASE}/files/a.") and len(token_of(r)) > 40
    async with client(app) as c:
        assert (await c.put(f"/files/{token_of(r).removeprefix('a.')}", content=PDF)).status_code == 404   # the prefix is part of the key
        ok = await c.put(f"/files/{token_of(r)}", content=PDF)
        assert ok.status_code == 200 and ok.json()["still_waiting"] == []



@pytest.mark.parametrize("declared, stored", [("message/partial", "application/pdf"), ("message/external-body", "application/pdf"),
                                              ("message/delivery-status", "application/pdf"), ("multipart/mixed", "application/pdf"),
                                              ("message/rfc822", "message/rfc822")])
async def test_an_uploaded_file_is_on_the_card_whatever_type_it_claims(web, declared, stored):
    app, mcp, _, sent = web()
    r = ask(mcp)
    data = b"Subject: inner\r\n\r\ninner text\r\n" if stored == "message/rfc822" else PDF
    async with client(app) as c:
        assert (await c.put(f"/files/{token_of(r)}", content=data, headers={"content-type": declared})).status_code == 200
        token = await signed_in(c)
        q = waiting_mail(mcp)[0]
        it = await item(c, q.id)
        assert [(f["filename"], f["content_type"]) for f in it["files"]] == [("Quote-2026.pdf", stored)] and "also" not in it
        assert (await approve(c, token, q.id, it["sha"])).status_code == 200
    out = email.message_from_bytes(sent[0][0].as_bytes(policy=policy.SMTP), policy=policy.default)
    att, = out.iter_attachments()
    assert att.get_content_type() == stored
    assert att.get_content()["Subject"] == "inner" if stored == "message/rfc822" else att.get_content() == PDF


def test_a_file_an_earlier_version_hid_keeps_the_mail_from_going_out(web):
    _, mcp, _, _ = web()
    ask(mcp)
    svc, src = mail_of(mcp), mcp._icloud_dashboard.sources["external"]
    reg, _, p = src._entry(waiting_mail(mcp)[0])
    from icloud_mcp.gate.export_queue import BLOB_HEADER
    rest = svc.rest_of(p)
    part, = rest.iter_attachments()
    for h in ("Content-Type", PENDING_HEADER):
        del part[h]
    part["Content-Type"], part[BLOB_HEADER] = "message/partial", svc._stage(b"hidden")
    hidden = {**p, "message": rest.as_bytes(policy=policy.SMTP).decode("latin-1")}
    assert "cannot show" in reg.action_type.blocked(hidden)


def test_a_mail_that_cannot_be_put_together_counts_as_not_sent(web, monkeypatch):
    _, mcp, _, sent = web()
    svc = mail_of(mcp)
    monkeypatch.setattr(svc, "message_of", lambda p: (_ for _ in ()).throw(AttributeError("policy")))
    got = svc.deliver({"to": "anna@example.org"})
    assert got.status == "failed" and got.line.startswith("Not sent") and sent == []


async def test_a_mail_too_broken_to_write_again_is_added_as_a_plain_file(web):
    app, mcp, _, _ = web()
    data = b"Date:\x0bx\r\nSubject: inner\r\n\r\ntext\r\n"
    async with client(app) as c:
        assert (await c.put(f"/files/{token_of(ask(mcp))}", content=data, headers={"content-type": "message/rfc822"})).status_code == 200
    q = waiting_mail(mcp)[0]
    src = mcp._icloud_dashboard.sources["external"]
    assert src.files_of(q)["files"][0]["content_type"] == "application/octet-stream" and src.file_content(q, 0)[0] == data


def test_an_attached_mail_kept_under_a_base64_label_goes_out_readable(web):
    """A draft another app wrote, or a file an earlier version stored, may label an attached mail base64."""
    _, mcp, _, _ = web()
    svc = mail_of(mcp)
    raw = (b"From: me@icloud.com\r\nTo: anna@example.org\r\nSubject: s\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=b\r\n\r\n"
           b"--b\r\nContent-Type: text/plain\r\n\r\nhi\r\n--b\r\nContent-Type: message/rfc822\r\nContent-Transfer-Encoding: base64\r\n"
           b"Content-Disposition: attachment; filename=\"a.eml\"\r\n\r\n" + base64.encodebytes(b"Subject: inner\r\n\r\ninner text\r\n") + b"--b--\r\n")
    out = svc.message_of(svc.params_of(email.message_from_bytes(raw, policy=policy.default), None))
    att, = out.iter_attachments()
    assert "base64" not in str(att.get("Content-Transfer-Encoding") or "") and b"inner text" in out.as_bytes()
