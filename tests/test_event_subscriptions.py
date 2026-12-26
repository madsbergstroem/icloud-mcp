"""MCP events (docs/SENDGATE.md, "MCP events"): approval.status by poll and by webhook, on the ledger and the delivery of
gate/notices.py. Every request, app, URL and secret here is made up. Each test says what it protects, the wrong result it rejects
and what a green run does not prove."""
import base64
import json
import os
from typing import Any

import httpx2
import jsonschema
import pytest
from mcp import types
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from pydantic import TypeAdapter

from icloud_mcp.gate import events as E
from icloud_mcp.gate import notices as N
from icloud_mcp.gate import store as S

import test_oauth_flow as oauth
from test_dashboard import web  # noqa: F401  (a fixture)
from test_events import rpc
from test_external_approvals import hub  # noqa: F401  (a fixture)
from test_notices import HOST, PUBLIC_IP, URL, HttpsReceiver, Receiver, add, every_row_of_the_status_table, kinds, release, reopen, rows, setup, verify
from test_oauth_logging import sign_in

APP = "app-one"


def secret(byte=1, size=32):
    return "whsec_" + base64.b64encode(bytes([byte]) * size).decode()


def end(st, how="sent", who="jana", text="Hello", action_type="t.echo"):
    """One request that ends as `how` says. Returns its id."""
    q = add(st, who, text, action_type)
    if how in ("discarded", "withdrawn"):
        st.claim(q.id, how)
    else:
        st.claim(q.id, "executing")
        st.finish(q.id, how)
    return q.id


# -- what is sent ------------------------------------------------------------------------------------------------------------
def test_a_subscription_hears_how_requests_end_and_nothing_else(tmp_path, monkeypatch):
    """protects: without a filter script at the receiver, a subscription brings sent, unclear, discarded and expired only, as a
    signed event of SEP-3415 that carries ids and codes. fails_when: waiting or withdrawn arrives, one is missing, the body has a
    top-level type (a client reads that as a control message), a text or recipient is in it, or the webhook-id repeats the
    event's id. no_claim: a client's own handling."""
    clock, st, svc, rx = setup(tmp_path, monkeypatch)
    got = svc.subscribe(APP, URL, {}, secret())
    want = every_row_of_the_status_table(tmp_path, st)
    reopen(st, svc, tmp_path)
    svc.run_once()
    ended = [(i, s, r) for i, s, r in want if s in ("sent", "unclear", "discarded", "expired")]
    assert sorted((b["data"]["id"], b["data"]["status"], b["data"]["reason"] or "") for b in rx.bodies()) == sorted((i, s, r or "") for i, s, r in ended)
    for call, b in zip(rx.calls, rx.bodies()):
        assert set(b) == {"eventId", "name", "timestamp", "data", "cursor"} and b["name"] == "approval.status"
        jsonschema.validate(b["data"], E.STATUS_TYPE["payloadSchema"])
        assert set(b["data"]) == set(E.STATUS_TYPE["payloadSchema"]["properties"])
        assert verify(secret(), call["headers"], call["body"], clock.now) and call["headers"]["x-mcp-subscription-id"] == got["id"]
        assert b["eventId"] not in call["headers"]["webhook-id"] and b"@example.org" not in call["body"]
    assert len({c["headers"]["webhook-id"] for c in rx.calls}) == len({b["eventId"] for b in rx.bodies()}) == len(ended)


def test_arguments_choose_statuses_kinds_and_action_types(tmp_path, monkeypatch):
    """protects: the filter is the subscription's own. fails_when: another status, kind or type gets through, or an empty list of
    statuses means every status. no_claim: the schema check, which the HTTP test covers."""
    _, st, svc, rx = setup(tmp_path, monkeypatch)
    svc.subscribe(APP, URL, {"statuses": ["withdrawn"], "action_types": ["t.echo"]}, secret())
    svc.subscribe(APP, URL + "/mail", {"statuses": [], "kinds": ["mail"]}, secret())
    end(st, "sent")
    withdrawn = end(st, "withdrawn", "tom")
    end(st, "withdrawn", "tom", action_type="mail.send")
    mail = end(st, "sent", "lea", action_type="mail.send")
    svc.run_once()
    assert sorted((c["path"], b["data"]["id"]) for c, b in zip(rx.calls, rx.bodies())) == [("/sendgate", withdrawn), ("/sendgate/mail", mail)]


def test_the_owners_receiver_and_a_subscription_do_not_change_each_other(tmp_path, monkeypatch):
    """protects: a switch from notices to events without a gap: both run side by side, each with its own body and filter.
    fails_when: a notice changes its form, the receiver loses waiting, or removing the receiver ends the subscription.
    no_claim: that the two are not handled twice by whoever gets both."""
    _, st, svc, rx = setup(tmp_path, monkeypatch)
    shown, _ = svc.add(URL + "/old")
    svc.subscribe(APP, URL + "/new", {}, secret())
    item = end(st)
    svc.run_once()
    old = [b for c, b in zip(rx.calls, rx.bodies()) if c["path"].endswith("/old")]
    new = [b for c, b in zip(rx.calls, rx.bodies()) if c["path"].endswith("/new")]
    assert [b["data"]["status"] for b in old] == ["waiting", "sent"] and all(b["type"] == "approval.status" and "cursor" in b["data"] for b in old)
    assert [b["data"]["status"] for b in new] == ["sent"] and new[0]["data"]["id"] == item
    assert [r["id"] for r in svc.receivers()] == [shown["id"]]                       # Settings lists the owner's receivers only
    svc.remove(shown["id"])
    rx.calls.clear()
    end(st, "discarded", "tom")
    svc.run_once()
    assert [(c["path"], b["data"]["status"]) for c, b in zip(rx.calls, rx.bodies())] == [("/sendgate/new", "discarded")]


# -- a subscription's life ---------------------------------------------------------------------------------------------------
def test_asking_again_keeps_one_subscription_and_a_new_secret_signs_beside_the_old_one(tmp_path, monkeypatch):
    """protects: a refresh is safe to repeat: same id, new end, no replay; a changed secret does not lose what is on its way.
    fails_when: it makes a second one, replays from the cursor, or the old secret signs after five minutes. no_claim: none."""
    clock, st, svc, rx = setup(tmp_path, monkeypatch)
    first = svc.subscribe(APP, URL, {}, secret(1))
    end(st)
    svc.run_once()
    clock.tick(3600)
    again = svc.subscribe(APP, URL, {}, secret(2), cursor="e0")
    assert (first["new"], again["new"], again["id"], again["until"]) == (True, False, first["id"], first["until"] + 3600)
    svc.run_once()
    assert len(rx.calls) == 1 and len(svc._subs) == 1
    end(st, who="tom")
    svc.run_once()
    call = rx.calls[-1]
    assert all(verify(secret(n), call["headers"], call["body"], clock.now) for n in (1, 2))
    clock.tick(N.ROTATION_GRACE + 1)
    end(st, who="lea")
    svc.run_once()
    call = rx.calls[-1]
    assert verify(secret(2), call["headers"], call["body"], clock.now) and not verify(secret(1), call["headers"], call["body"], clock.now)


def test_a_subscription_outlives_a_restart(tmp_path, monkeypatch):
    """protects: a client that refreshes once a day misses nothing after an update of the server. fails_when: the restart forgets
    the subscription, its secret or what was not delivered yet, or notices.json can be read by others. no_claim: a lost DATA_DIR."""
    clock, st, svc, rx = setup(tmp_path, monkeypatch, 500, 200)
    got = svc.subscribe(APP, URL, {}, secret())
    item = end(st)
    svc.run_once()                                                                   # refused once, so it is still to be delivered
    svc = N.NoticeService(str(tmp_path), [st], hosts=(HOST,), kinds=kinds, resolve=lambda h, p: [PUBLIC_IP], transport=rx)
    clock.tick(10)
    svc.run_once()
    assert [b["data"]["id"] for b in rx.bodies()] == [item, item] and rx.calls[0]["headers"]["webhook-id"] == rx.calls[1]["headers"]["webhook-id"]
    assert not svc.subscribe(APP, URL, {}, secret())["new"] and rx.calls[1]["headers"]["x-mcp-subscription-id"] == got["id"]
    assert os.stat(tmp_path / "notices.json").st_mode & 0o077 == 0


def test_one_that_ran_out_goes_on_from_the_clients_cursor(tmp_path, monkeypatch):
    """protects: a client that was away longer than the subscription lasts gets what it missed, once it asks with its cursor.
    fails_when: something is sent after the end, the missed event does not come, or comes twice. no_claim: events older than
    AUDIT_KEEP_DAYS, which are gone and answered with truncated."""
    clock, st, svc, rx = setup(tmp_path, monkeypatch)
    got = svc.subscribe(APP, URL, {}, secret(), ttl=60)
    assert got["until"] == clock.now + N.MIN_TTL
    clock.tick(N.MIN_TTL + 1)
    missed = end(st)
    svc.run_once()
    assert rx.calls == [] and svc._subs == []                                        # no farewell either: it simply ran out
    back = svc.subscribe(APP, URL, {}, secret(), cursor=got["cursor"], ttl=10 ** 9)
    assert back["new"] and back["id"] == got["id"] and back["until"] == clock.now + N.MAX_TTL and not back["truncated"]
    svc.run_once()
    svc.run_once()
    assert [b["data"]["id"] for b in rx.bodies()] == [missed]
    clock.tick(N.MAX_TTL + 1)
    assert svc.subscribe(APP, URL, {}, secret(), cursor="e999")["truncated"]
    assert svc.subscribe(APP, URL + "/2", {}, secret(), cursor=got["cursor"], max_age=60)["truncated"]


def test_signing_an_app_out_ends_its_subscriptions_and_tells_the_url_once(tmp_path, monkeypatch):
    """protects: an app the owner signed out hears nothing more. fails_when: a pending or later event still goes out, the farewell
    is missing, repeated or unsigned, or another app's subscription ends too. no_claim: what the URL's owner kept before."""
    clock, st, svc, rx = setup(tmp_path, monkeypatch)
    known = {APP, "app-two"}
    svc.client_known = known.__contains__
    svc.subscribe(APP, URL, {}, secret(1))
    svc.subscribe("app-two", URL, {}, secret(2))
    end(st)
    known.discard(APP)
    svc.run_once()
    svc.run_once()
    bye, event = rx.calls
    assert json.loads(bye["body"]) == {"type": "terminated", "error": {"code": -32024, "message": "Forbidden", "data": {"reason": "Access revoked"}}}
    assert verify(secret(1), bye["headers"], bye["body"], clock.now) and bye["headers"]["webhook-id"].startswith("msg_terminated_")
    assert verify(secret(2), event["headers"], event["body"], clock.now) and [s["client"] for s in svc._subs] == ["app-two"]


def test_another_app_cannot_end_a_subscription(tmp_path, monkeypatch):
    """protects: a subscription belongs to the app that made it. fails_when: another app, URL or other arguments end it, or it still
    delivers after its own app ended it. no_claim: two people behind one app's sign-in; this server has one owner."""
    _, st, svc, rx = setup(tmp_path, monkeypatch)
    svc.subscribe(APP, URL, {}, secret())
    for client, url, args in (("app-two", URL, {}), (APP, URL + "/x", {}), (APP, URL, {"statuses": ["sent"]})):
        assert not svc.unsubscribe(client, url, args)
    end(st)
    svc.fan_out()
    assert svc.unsubscribe(APP, URL, {}) and not svc.unsubscribe(APP, URL, {})
    svc.run_once()
    assert rx.calls == [] and rows(svc) == []


def test_what_is_refused(tmp_path, monkeypatch):
    """protects: only hosts the owner allowed, only https, only a real secret, and a bounded number. fails_when: one of these gets
    in, the message repeats the secret, or a refused one leaves something behind. no_claim: addresses, checked at delivery."""
    _, _, svc, _ = setup(tmp_path, monkeypatch)
    with pytest.raises(N.HostNotAllowed):
        svc.subscribe(APP, "https://elsewhere.example.net/x", {}, secret())
    with pytest.raises(ValueError):
        svc.subscribe(APP, URL.replace("https", "http"), {}, secret())
    for bad in ("", "whsec", "whsec_not base64", secret(size=23), secret(size=65), secret()[6:]):
        with pytest.raises(ValueError) as e:
            svc.subscribe(APP, URL, {}, bad)
        assert len(bad) < 7 or bad not in str(e.value)
    assert svc._subs == [] and not (tmp_path / "notices.json").exists()
    for n in range(N.MAX_SUBSCRIPTIONS):
        svc.subscribe(APP, f"{URL}/{n}", {}, secret())
    with pytest.raises(N.TooMany):
        svc.subscribe(APP, URL, {}, secret())
    assert not svc.subscribe(APP, f"{URL}/0", {}, secret())["new"]                   # a refresh is no new one


def test_a_delivery_given_up_on_does_not_hold_the_cursor(tmp_path, monkeypatch):
    """protects: SEP-3415's watermark: everything up to it is acknowledged or abandoned. fails_when: a dead delivery holds the
    cursor for good, or a pending one does not. no_claim: that a client asks again from an older cursor."""
    clock, st, svc, rx = setup(tmp_path, monkeypatch, 410, 500, 200)
    svc.subscribe(APP, URL, {}, secret())
    ids = [end(st, who=who) for who in ("jana", "tom", "lea")]
    svc.run_once()
    # jana's event is number 2 and was refused, tom's is 4 and failed, lea's is 6: hers may only say what lies before tom's
    assert [(b["data"]["id"], b["cursor"]) for b in rx.bodies()] == list(zip(ids, ("e3", "e5", "e3")))
    sub = svc._subs[0]
    svc._db.execute("UPDATE notice_delivery SET state = 'dead' WHERE state = 'pending'")
    assert svc.cursor_for(sub, 0) == st.event_head()


# -- by poll -----------------------------------------------------------------------------------------------------------------
def test_a_poll_gives_the_same_events_as_the_webhook(tmp_path, monkeypatch):
    """protects: a client can use either way, or both, and drop repeats by eventId. fails_when: the two differ in an id or in data,
    a page leaves one out or repeats it, or a cursor the server cannot serve is an error. no_claim: how often a client polls."""
    clock, st, svc, rx = setup(tmp_path, monkeypatch)
    svc.subscribe(APP, URL, {}, secret())
    start = svc.poll({}, None, 10)
    assert (start["events"], start["truncated"], start["more"]) == ([], False, False)
    for n, how in enumerate(("sent", "withdrawn", "discarded", "unclear")):
        end(st, how, text=str(n))
    svc.run_once()
    seen, cursor, more = [], start["cursor"], True
    while more:
        page = svc.poll({}, cursor, 1)
        assert len(page["events"]) <= 1 and not page["truncated"]
        seen, cursor, more = seen + page["events"], page["cursor"], page["more"]
    assert sorted(seen, key=str) == sorted(({k: v for k, v in b.items() if k != "cursor"} for b in rx.bodies()), key=str) and len(seen) == 3
    assert svc.poll({}, cursor, 10)["events"] == []
    for bad in ("x", "", "d0", "e-1", "e999", "e" + "9" * 40):
        got = svc.poll({}, bad, 10)
        assert got["truncated"] and got["events"] == [] and got["cursor"] == cursor, bad
    clock.tick(600)
    assert svc.poll({}, "e0", 10, max_age=60) == {"events": [], "cursor": cursor, "truncated": True, "more": False}


# -- over HTTP ---------------------------------------------------------------------------------------------------------------
def params(url=URL, **kw):
    return {"name": E.STATUS, "arguments": {}, "delivery": {"mode": "webhook", "url": url, "secret": secret()}, "ttlMs": 86_400_000, **kw}


async def test_subscribe_and_unsubscribe_over_http(web, hub):
    """protects: the wire form of both methods and their error codes. fails_when: a result lacks a field, a refusal has another
    code, a wrong Mcp-Name passes, the log names the URL's path or the secret, or signing out leaves the subscription.
    no_claim: a real client; the next test uses the SDK's."""
    app, mcp, *_ = web(NOTICE_HOSTS=HOST)
    svc = mcp._icloud_dashboard.notices
    svc.autostart = False
    async with oauth.client_for(app) as c:
        client_id, token, _ = await sign_in(c)

        async def ask(method, p, name=E.STATUS):
            r = await c.post("/mcp", **rpc(token, method, p, name=name))
            return r.status_code, r.json()

        _, got = await ask("events/list", {}, None)
        assert {k["name"]: k["delivery"] for k in got["result"]["events"]} == {E.STATUS: ["poll", "webhook"], E.NAME: ["poll"]}
        _, got = await ask("events/subscribe", params())
        first = got["result"]
        assert set(first) - {"_meta"} == {"resultType", "id", "refreshBefore", "cursor", "truncated"} and first["refreshBefore"].endswith("Z")
        _, got = await ask("events/subscribe", params(), None)                       # Hermes Agent sends no Mcp-Name
        assert got["result"]["id"] == first["id"]
        assert got["result"]["deliveryStatus"] == {"active": True, "lastDeliveryAt": None, "lastError": None}
        assert [s["client"] for s in svc._subs] == [client_id]
        bad = {**params()["delivery"], "secret": "short"}
        for p, name, code in ((params(), "other", -32020), (params("https://elsewhere.example.net/x"), E.STATUS, -32024),
                              (params(delivery=bad), E.STATUS, -32602), (params(URL.replace("https", "http")), E.STATUS, -32602),
                              (params(arguments={"statuses": ["lost"]}), E.STATUS, -32602), (params(ttlMs=-1), E.STATUS, -32602),
                              (params(delivery={**bad, "mode": "push"}), E.STATUS, -32026), (params(name=E.NAME), E.NAME, -32026)):
            status, got = await ask("events/subscribe", p, name)
            assert got["error"]["code"] == code, (p, got)
            assert "short" not in json.dumps(got) and (code != -32020 or status == 400)
        gone = {"name": E.STATUS, "arguments": {}, "delivery": {"url": URL}}
        assert (await ask("events/unsubscribe", gone))[1]["result"]["resultType"] == "complete"
        assert (await ask("events/unsubscribe", gone))[1]["error"] | {"message": ""} == {"code": -32023, "message": "", "data": {"kind": "subscription"}}
        lines = [e for e in mcp._icloud_dashboard.audit.entries(100) if e["action"].startswith("notice.")]
        assert sorted(e["action"] for e in lines) == ["notice.subscribed", "notice.unsubscribed"]
        assert "/sendgate" not in json.dumps(lines) and "whsec_" not in json.dumps(lines) and HOST in lines[0]["summary"]
        await ask("events/subscribe", params())
        mcp._icloud_dashboard.provider.sign_out(client_id)
        assert svc._live() == []


async def test_the_sdks_client_subscribes_the_way_hermes_agent_does(web, hub, tmp_path):
    """protects: Hermes Agent 1.0.8's calls: discover, events/list, events/subscribe and events/unsubscribe as untyped requests of
    the SDK's client, without Mcp-Name, then a delivery over real TLS. fails_when: one is refused, its answer lacks what Hermes
    stores (id, refreshBefore, cursor), or the event does not verify with the client's secret. no_claim: Hermes itself."""
    import time
    app, mcp, *_ = web(NOTICE_HOSTS=HOST, NOTICE_PRIVATE_HOSTS=HOST)
    svc = mcp._icloud_dashboard.notices
    svc.autostart = False
    rx = HttpsReceiver(tmp_path, [200], [secret()], time.time)
    svc.resolve, svc.ssl_context = (lambda h, p: ["127.0.0.1"]), rx.client_ctx
    url = f"https://{HOST}:{rx.port}/webhooks/mcp-icloud-0123"

    async def send(session, method, p):
        return await session.send_request(types.Request[dict[str, Any], str](method=method, params=p), TypeAdapter(dict[str, Any]))
    try:
        async with oauth.client_for(app) as c:
            _, token, _ = await sign_in(c)
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers={"Authorization": f"Bearer {token}"}) as http, \
                    streamable_http_client(f"{oauth.BASE}/mcp", http_client=http) as streams, ClientSession(streams[0], streams[1]) as session:
                await session.discover()
                assert E.STATUS in [e["name"] for e in (await send(session, "events/list", {}))["events"]]
                got = await send(session, "events/subscribe", params(url))
                assert got["id"].startswith("sub_") and got["refreshBefore"] and got["cursor"] == "e0"
                item = end(svc.boxes[0])
                svc.run_once()
                (call,) = rx.got
                assert call["valid"] and json.loads(call["body"])["data"]["id"] == item and call["headers"]["x-mcp-subscription-id"] == got["id"]
                gone = {"name": E.STATUS, "arguments": {}, "delivery": {"url": url}}
                await send(session, "events/unsubscribe", gone)
                with pytest.raises(MCPError) as e:
                    await send(session, "events/unsubscribe", gone)
                assert e.value.code == -32023
    finally:
        rx.close()


# -- a database that was lost or is older than what was given out ------------------------------------------------------------------
def fail(st, text):
    q = add(st, text=text)
    st.claim(q.id, "executing")
    st.restore(q, True)


@pytest.mark.parametrize("copy", [False, True], ids=["lost", "older-copy"])
def test_after_the_database_was_lost_or_restored_nothing_is_skipped_silently(tmp_path, monkeypatch, copy):
    """protects: numbers are given out once, whatever happens to approvals.db alone. fails_when: a cursor from before finds the
    new events passed already and does not say so, or a receiver or subscription waits for numbers that come again. no_claim: a
    copy of the whole DATA_DIR, which brings an old approvals.lock with it (docs/SENDGATE.md)."""
    _, st, svc, rx = setup(tmp_path, monkeypatch)
    end(st), fail(st, "one")
    db = tmp_path / "approvals.db"
    st._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    older = db.read_bytes()
    for n in range(3):
        end(st, text=f"later {n}"), fail(st, f"again {n}")
    svc.add(URL + "/owner")
    svc.subscribe(APP, URL + "/app", {}, secret())
    status, failed = svc.poll({}, None, 10)["cursor"], E.DeliveryEvents(st).poll({})["cursor"]
    st._db.close(), svc._db.close()
    release(tmp_path)
    for f in tmp_path.glob("approvals.db*"):
        f.unlink()
    if copy:
        db.touch(0o600)
        db.write_bytes(older)
    st = S.Store(str(tmp_path), "external", 3600, 50)
    svc = N.NoticeService(str(tmp_path), [st], hosts={HOST}, resolve=lambda h, p: [PUBLIC_IP], transport=rx)
    for n in range(6):                                                          # enough to pass the old numbers again
        end(st, text=f"new {n}"), fail(st, f"new failure {n}")
    got, lost = svc.poll({}, status, 50), E.DeliveryEvents(st).poll({}, failed)
    assert got["truncated"] and len(got["events"]) == 6 and lost["truncated"] and len(lost["events"]) == 6
    svc.run_once()
    sent = [c["path"] for c, b in zip(rx.calls, rx.bodies()) if b["data"].get("status") == "sent"]
    assert sent.count("/sendgate/owner") == sent.count("/sendgate/app") == 6
    st._db.close()
    release(tmp_path)
    again = S.Store(str(tmp_path), "external", 3600, 50)                         # an ordinary restart is no gap
    assert not E.DeliveryEvents(again).poll({}, lost["cursor"])["truncated"] and not svc.poll({}, got["cursor"], 10)["truncated"]


@pytest.mark.parametrize("missing", ["until", "generation", "client", "filter", "from_seq"])
def test_an_incomplete_subscription_in_the_file_is_left_out(tmp_path, monkeypatch, caplog, missing):
    """protects: one damaged entry stops neither the start nor the other receivers. fails_when: the service does not start, or
    nothing is delivered any more. no_claim: a wrong value in a complete entry."""
    _, st, svc, rx = setup(tmp_path, monkeypatch)
    svc.subscribe(APP, URL + "/app", {}, secret())
    svc.add(URL + "/owner")
    data = json.loads((tmp_path / "notices.json").read_text())
    del data["subscriptions"][0][missing]
    (tmp_path / "notices.json").write_text(json.dumps(data))
    svc = N.NoticeService(str(tmp_path), [st], hosts={HOST}, resolve=lambda h, p: [PUBLIC_IP], transport=rx)
    end(st)
    svc.run_once()
    assert {c["path"] for c in rx.calls} == {"/sendgate/owner"} and "incomplete" in caplog.text


def test_a_notices_file_that_cannot_be_read_is_logged(tmp_path, monkeypatch, caplog):
    """protects: receivers do not vanish without a word. fails_when: the log says nothing. no_claim: that they come back."""
    _, st, _, _ = setup(tmp_path, monkeypatch)
    (tmp_path / "notices.json").write_text("{x")
    assert N.NoticeService(str(tmp_path), [st], hosts={HOST}).receivers() == [] and "could not be read" in caplog.text
