"""MCP events (docs/SENDGATE.md, "MCP events"): the Events extension of SEP-3415 with one event type, delivery.failed. Every person,
chat and text here is made up. Each test says what it protects, the wrong result it rejects and what a green run does not prove."""
import asyncio
import itertools
import json
import os
import sqlite3

import jsonschema
import pytest

from icloud_mcp.bridge import BridgeError
from icloud_mcp.gate import actions as A
from icloud_mcp.gate import events as E
from icloud_mcp.gate import store as S
from icloud_mcp.gate.events import DeliveryEvents
from icloud_mcp.gate.external import ExternalApprovals
from icloud_mcp.imessage import IMessageError

import test_beeper as beeper
from test_beeper import gateway  # noqa: F401  (a fixture)
from test_dashboard import web  # noqa: F401  (a fixture)
from test_external_approvals import ECHO, PEOPLE, WORDS, FakeExecutor, hub  # noqa: F401  (hub is a fixture)
from test_imessage_send import release as release_imessage, s, send, svc  # noqa: F401  (s is a fixture)

_count = itertools.count(1)                  # an identical request that still waits would be answered with the first one


@pytest.fixture
def gate(tmp_path):
    """The gate with one made-up action type: (approvals, its events, the fake executor)."""
    reg, ex = A.ActionRegistry(), FakeExecutor()
    reg.register(ECHO, ex, PEOPLE)
    ext = ExternalApprovals(S.Store(str(tmp_path), "external", 3600, 50), reg)
    return ext, DeliveryEvents(ext.box), ex


def attempt(ext, ex, status, line="Anna's phone said no"):
    """Queue a request, approve it, and have it end as `status` says. Returns its id."""
    ex.answer = A.Result(status, line) if isinstance(status, str) else status
    q = ext.queue_external("test.echo", {"to": PEOPLE[0], "message": f"{WORDS} {next(_count)}", "times": 2}, "Claude")
    q = next(x for x in ext.pending() if x.id == (q.id if hasattr(q, "id") else q["outbox_id"]))
    try:
        ext.release(q)
    except A.ExternalError:
        pass
    return q.id


def outcomes(events, cursor="d0", **kw):
    return [(e["data"]["id"], e["data"]["outcome"], e["data"]["attempt"]) for e in events.poll({}, cursor, **kw)["events"]]


# -- what makes an event -----------------------------------------------------------------------------------------------------
def test_a_failed_and_an_unclear_attempt_each_make_one_event_and_a_sent_one_none(gate):
    """protects: a client hears of every approved request that did not go out or may not have, once per attempt.
    fails_when: failed, unclear, a crashing executor or a second failed attempt makes no event or two, or a sent request makes one.
    no_claim: that an executor tells failed and unclear apart correctly; each service's own tests say so."""
    ext, events, ex = gate
    failed = attempt(ext, ex, "failed")
    unclear = attempt(ext, ex, "unclear")
    crashed = attempt(ext, ex, RuntimeError("boom"))
    attempt(ext, ex, "sent")
    assert outcomes(events) == [(failed, "failed", 1), (unclear, "unclear", 1), (crashed, "unclear", 1)]
    ex.answer = A.Result("failed", "")
    with pytest.raises(A.ExternalError):
        ext.release(next(q for q in ext.pending() if q.id == failed))
    assert outcomes(events)[-1] == (failed, "failed", 2)
    ids = [e["eventId"] for e in events.poll({}, "d0")["events"]]
    assert len(set(ids)) == 4 and ids == [e["eventId"] for e in events.poll({}, "d0")["events"]]      # stable, for deduplication


def test_an_owners_no_and_a_changed_target_are_no_failed_delivery(gate, tmp_path):
    """protects: the event means a delivery went wrong, not that someone decided against it.
    fails_when: a discard, or a recheck that finds another target, makes an event; or a service that cannot be asked makes none.
    no_claim: approval.status, which tells of decisions, by webhook."""
    ext, events, ex = gate
    q = ext.queue_external("test.echo", {"to": PEOPLE[0], "message": WORDS, "times": 2}, "Claude")
    ext.discard(ext.pending()[0])
    answers = {"changed": "target_changed"}

    def recheck(_params):
        if "changed" in answers:
            return answers["changed"]
        raise OSError("no route")
    reg = A.ActionRegistry()
    reg.register(ECHO, ex, PEOPLE, recheck=recheck)
    ext.registry = reg
    with_change = attempt(ext, ex, "sent")
    assert ext.box.state_of(with_change)[0] == "discarded" and outcomes(events) == []
    answers.clear()
    unreachable = attempt(ext, ex, "sent")
    assert outcomes(events) == [(unreachable, "failed", 1)] and ex.calls == [] and q is not None


def test_a_request_the_server_was_carrying_out_when_it_stopped_is_an_event(tmp_path):
    """protects: a stop in the middle of a send is not silent. fails_when: the recovery at the next start writes no event, or a
    cursor from before the stop does not reach it. no_claim: a real kill; the lock is dropped by hand here."""
    st = S.Store(str(tmp_path), "external", 3600, 50)
    before = DeliveryEvents(st).poll({})["cursor"]
    q = st.add(b"{}", PEOPLE, action_type="test.echo")
    st.claim(q.id, "executing")
    st._db.close()
    os.close(S._locks.pop(str(tmp_path.resolve())))                    # as if the process stopped
    again = DeliveryEvents(S.Store(str(tmp_path), "external", 3600, 50))
    assert outcomes(again, before) == [(q.id, "unclear", 1)]


def test_the_event_and_the_change_it_tells_of_are_one_transaction(gate, monkeypatch):
    """protects: no event without its change, and no change without its event. fails_when: the request waits again although the
    event could not be written. no_claim: what the next start does with the row (test_status_ledger)."""
    ext, events, ex = gate
    monkeypatch.setattr(ext.box, "_failure", lambda *a: (_ for _ in ()).throw(sqlite3.OperationalError("disk full")))
    item = attempt(ext, ex, "failed")
    assert ext.box.state_of(item)[0] == "executing" and outcomes(events) == []


# -- the three channels ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("fail,answer,outcome", [
    (BridgeError("Messages does not know that conversation or handle (no iMessage). Nothing was sent."), None, "failed"),
    (None, {"status": "failed", "message_id": "m1"}, "unclear"), (None, {"status": "unconfirmed"}, "unclear")])
def test_an_imessage_that_does_not_arrive_is_an_event(s, tmp_path, fail, answer, outcome):
    """protects: iMessage failures reach a client that watches. fails_when: a refusal by the Mac, a "Not delivered" or a send
    without confirmation makes no event or the wrong outcome. no_claim: which answers the real Mac helper gives."""
    m, b, box = svc(s, tmp_path, **({"fail": fail} if fail else {}))
    if answer:
        real = m.bridge.call
        m.bridge.call = lambda op, a=None, **kw: dict(answer) if op == "imessage_send" else real(op, a, **kw)
    q = send(m, "Meet at nine", handle="anna@example.org")["outbox_id"]
    try:
        release_imessage(m, q)
    except IMessageError:
        pass
    (event,) = DeliveryEvents(box).poll({}, "d0")["events"]
    assert event["data"] == {"id": q, "action_type": "imessage.send", "outcome": outcome, "attempt": 1}
    assert "anna" not in json.dumps(event) and "Meet" not in json.dumps(event)


@pytest.mark.parametrize("network", ["Telegram", "WhatsApp"])
@pytest.mark.parametrize("mode,outcome", [("down", "failed"), ("lose", "unclear")])
async def test_a_beeper_message_that_does_not_arrive_is_an_event(web, hub, gateway, monkeypatch, network, mode, outcome):
    """protects: Beeper failures reach a client that watches, whatever network is behind the chat; Telegram goes this way.
    fails_when: a gateway that is down at the approval, or an answer lost after the send, makes no event or the wrong outcome, or the
    chat, its name, its network or the text is in it. no_claim: what Telegram itself reports back; Beeper does not pass it on."""
    gateway.chats[beeper.SINGLE]["network"] = network
    app, mcp, src = beeper.launch(web, hub)
    item = (await beeper.ask(mcp))["outbox_id"]
    real = beeper.B.Gateway.call

    def call(self, name, arguments):
        if mode == "down" or name == "beeper_send-send_message":
            gateway.mode = mode
        return real(self, name, arguments)
    monkeypatch.setattr(beeper.B.Gateway, "call", call)
    try:
        await asyncio.to_thread(src.release, src.pending()[0])           # as the dashboard does
    except A.ExternalError:
        pass
    assert len(gateway.sent) == (1 if mode == "lose" else 0)
    (event,) = DeliveryEvents(src.box).poll({}, "d0")["events"]
    assert event["data"] == {"id": item, "action_type": "beeper.message.send", "outcome": outcome, "attempt": 1}
    assert not [x for x in (beeper.SINGLE, "Example Person", network, beeper.WORDS) if x in json.dumps(event)]


def test_an_event_holds_ids_and_codes_only(gate):
    """protects: no text, person or executor's word leaves by an event or sits in its table. fails_when: a field is added without
    this list, or a value of the request is found. no_claim: an action type's id, which the owner writes."""
    ext, events, ex = gate
    item = attempt(ext, ex, "unclear")
    (event,) = events.poll({}, "d0")["events"]
    assert set(event) == {"eventId", "name", "timestamp", "data"} and set(event["data"]) == {"id", "action_type", "outcome", "attempt"}
    jsonschema.validate(event["data"], E.PAYLOAD_SCHEMA)
    row = dict(ext.box._db.execute("SELECT * FROM delivery_failure").fetchone())
    assert set(row) == {"seq", "event_id", "request_id", "action_type", "outcome", "attempt", "at"} and row["request_id"] == item
    for text in (json.dumps(event), json.dumps(row)):
        assert not [x for x in (WORDS, PEOPLE[0], "anna", "Anna", "Claude", "phone", "Echo test") if x in text]


# -- polling -----------------------------------------------------------------------------------------------------------------
def test_polling_starts_now_and_goes_on_from_the_cursor(gate, tmp_path):
    """protects: a client gets each event after its cursor once, also after a restart. fails_when: the first poll replays old
    events, a later one repeats or loses one, or the cursor dies with the process. no_claim: how often a client polls."""
    ext, events, ex = gate
    attempt(ext, ex, "failed")
    first = events.poll({})
    assert first == {"resultType": "complete", "events": [], "cursor": "d1", "truncated": False, "hasMore": False, "nextPollMs": 30000}
    new = attempt(ext, ex, "unclear")
    got = events.poll({}, first["cursor"])
    assert [e["data"]["id"] for e in got["events"]] == [new] and not got["truncated"]
    assert events.poll({}, got["cursor"])["events"] == []
    again = DeliveryEvents(S.Store(str(tmp_path), "external", 3600, 50))
    assert [e["data"]["id"] for e in again.poll({}, first["cursor"])["events"]] == [new]


def test_a_batch_is_capped_and_says_there_is_more(gate):
    """protects: a backlog is read in pages without a gap. fails_when: maxEvents is ignored, hasMore is wrong, or an event falls
    between two pages. no_claim: the default page size."""
    ext, events, ex = gate
    ids = [attempt(ext, ex, "unclear") for _ in range(5)]
    seen, cursor, more = [], "d0", True
    while more:
        got = events.poll({}, cursor, max_events=2)
        assert len(got["events"]) <= 2 and not got["truncated"]
        seen, cursor, more = seen + [e["data"]["id"] for e in got["events"]], got["cursor"], got["hasMore"]
    assert seen == ids


def test_filters_narrow_the_events_and_the_cursor_still_moves(gate):
    """protects: a client hears only what it subscribed to and never re-reads the rest. fails_when: another outcome or type comes
    through, or the cursor stays behind events the filter left out. no_claim: a type that does not exist; it matches nothing."""
    ext, events, ex = gate
    failed, unclear = attempt(ext, ex, "failed"), attempt(ext, ex, "unclear")
    for arguments, want in (({"outcomes": ["failed"]}, [failed]), ({"outcomes": ["unclear"]}, [unclear]), ({"outcomes": []}, [failed, unclear]),
                            ({"action_types": ["test.echo"]}, [failed, unclear]), ({"action_types": ["imessage.send"]}, [])):
        got = events.poll(arguments, "d0")
        assert [e["data"]["id"] for e in got["events"]] == want and got["cursor"] == "d2", arguments


def test_a_cursor_that_cannot_be_served_is_truncated_and_never_an_error(gate, monkeypatch):
    """protects: a gap is said, not hidden. fails_when: a foreign cursor, one past the end, dropped rows or maxAgeMs answer without
    truncated or raise, or maxAgeMs counts without a cursor. no_claim: a new DATA_DIR that has already grown past the old cursor."""
    ext, events, ex = gate
    old, new = attempt(ext, ex, "unclear"), attempt(ext, ex, "unclear")
    for cursor in ("x", "", "d-1", "d9", "d" + "9" * 40, "e1", "d١"):
        got = events.poll({}, cursor)
        assert got["truncated"] and got["events"] == [] and got["cursor"] == "d2", cursor
    box = ext.box
    box._db.execute("UPDATE delivery_failure SET at = at - 600 WHERE request_id = ?", (old,))
    got = events.poll({}, "d0", max_age_ms=300_000)
    assert got["truncated"] and [e["data"]["id"] for e in got["events"]] == [new]
    assert not events.poll({}, "d1", max_age_ms=300_000)["truncated"]
    assert not events.poll({}, None, max_age_ms=0)["truncated"]
    box._db.execute("UPDATE request SET decided_at = 1 WHERE id = ?", (old,))
    box._purged_at = 0.0
    box.pending()                                                        # the retention drops the request, and its event with it
    got = events.poll({}, "d0")
    assert got["truncated"] and [e["data"]["id"] for e in got["events"]] == [new]
