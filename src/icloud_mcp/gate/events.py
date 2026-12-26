"""MCP events: a client that supports them hears how requests to the owner end (docs/SENDGATE.md, "MCP events").

The protocol is the Events extension, SEP-3415 (`io.modelcontextprotocol/events`, beta, protocol revision 2026-07-28 and later):
https://github.com/modelcontextprotocol/experimental-ext-triggers-events/blob/main/specification/beta/events/events.mdx. No release
of the Python SDK has it (python-sdk #3822 is open), so this module serves its methods itself, on the SDK's low-level server.

Two event types:

- `approval.status`: a request's status changed, read from the status ledger (store.py). Unless the client names statuses it hears
  how requests ended: sent, unclear, discarded or expired. By poll, and by webhook when NOTICE_HOSTS names a host (notices.py keeps
  the subscriptions and delivers).
- `delivery.failed`: the owner (or one of the owner's standing rules) approved a request and the attempt to carry it out ended
  `failed`: it provably never went out, and the request waits for the owner again (or has expired), or `unclear`: it may have gone
  out; it is never sent again. A request that a stop of the server interrupted reads unclear too. A failed attempt changes no
  status, so the ledger does not have it. By poll.

`delivery.failed` covers every action type (iMessage, Beeper with the networks behind it, mail, calendar, gateway actions), because all
of them are carried out in one place (external.py, release). A Mac or a gateway that cannot be reached when the owner approves is a
failed attempt too. What the gate stops on purpose is none: a hold, a list that no longer allows it, a target its recheck finds changed.

What an event says: ids, codes, a hash and a time. Never a text, title, recipient, chat, network or an executor's own words.
approval_status(id=...) says more, to the same callers.

Push is not offered: it needs a response that streams, and this server answers with one JSON body by default (MCP_JSON_RESPONSE).
For a poll the server keeps nothing per client. The events are rows of the approval store, so a cursor survives a restart, and an
event lives as long as its request's row (AUDIT_KEEP_DAYS). Polls are not written to the activity log, a subscription is. Like
approval_status, all of it is answered while the owner has paused the server.

"""
from __future__ import annotations

import re
import sqlite3
import time
from typing import Annotated, Any, Callable

import anyio.to_thread
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError
from mcp.shared.inbound import MCP_NAME_HEADER, decode_header_value
from mcp_types import HEADER_MISMATCH, INTERNAL_ERROR, INVALID_PARAMS, METHOD_NOT_FOUND, PaginatedRequestParams, RequestParams
from pydantic import BaseModel, Field, StrictInt

from .notices import DECIDED, EVENT_TYPE as STATUS, FORBIDDEN, MAX_SUBSCRIPTIONS, STATUSES, HostNotAllowed, NoticeService, TooMany, _host_of, _iso_ms

NAME = "delivery.failed"
VERSIONS = frozenset({"2026-07-28"})
NOT_FOUND, EXHAUSTED, UNSUPPORTED = -32023, -32025, -32026          # SEP-3415, "Error Handling"
NEXT_POLL_MS = 30_000
DEFAULT_EVENTS, MAX_EVENTS = 50, 200
_CURSOR = re.compile(r"d([0-9]{1,18})")

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "action_types": {"type": "array", "maxItems": 50, "items": {"type": "string", "maxLength": 200},
                         "description": "Only these action types, for example imessage.send or beeper.message.send. Empty or left out: all."},
        "outcomes": {"type": "array", "maxItems": 2, "items": {"type": "string", "enum": ["failed", "unclear"]},
                     "description": "Only these outcomes. Empty or left out: both."},
    },
}
PAYLOAD_SCHEMA: dict[str, Any] = {
    "type": "object", "required": ["id", "action_type", "outcome", "attempt"],
    "properties": {
        "id": {"type": "string", "description": "The request's outbox_id. approval_status(id=...) says what became of it."},
        "action_type": {"type": ["string", "null"], "description": "What was to be carried out, for example imessage.send."},
        "outcome": {"type": "string", "enum": ["failed", "unclear"],
                    "description": "failed: it did not go out, and the request waits for the owner again unless it has expired. unclear: it may "
                                   "have gone out and is never sent again."},
        "attempt": {"type": "integer", "minimum": 1, "description": "Which attempt at this request this was."},
    },
}
EVENT_TYPE: dict[str, Any] = {
    "name": NAME,
    "description": "An approved message or other action could not be delivered, or it is not certain that it was. Carries ids and codes "
                   "only, no text and no recipient. Do not queue the request again because of it: tell the owner.",
    "delivery": ["poll"], "inputSchema": INPUT_SCHEMA, "payloadSchema": PAYLOAD_SCHEMA,
}


_NAMES = {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 64}}
STATUS_TYPE: dict[str, Any] = {
    "name": STATUS,
    "description": "A request that waited for the owner's approval changed its status. Unless statuses says otherwise: it was sent, "
                   "discarded, ran out, or it is not certain that it went out. Carries ids and codes only, no text and no recipient. Never "
                   "queue the request again because of it.",
    "inputSchema": {
        "type": "object", "additionalProperties": False,
        "properties": {
            "statuses": {"type": "array", "maxItems": len(STATUSES), "items": {"type": "string", "enum": list(STATUSES)},
                         "default": list(DECIDED), "description": "Only these statuses. Empty or left out: the default."},
            "kinds": {**_NAMES, "description": "Only these kinds, as approval_status names them, for example mail. Empty or left out: all."},
            "action_types": {**_NAMES, "description": "Only these action types, for example imessage.send. Empty or left out: all."},
        },
    },
    "payloadSchema": {
        "type": "object", "required": ["id", "kind", "action_type", "status", "reason", "edited", "sha256"],
        "properties": {
            "id": {"type": "string", "description": "The request's outbox_id. approval_status(id=...) says the same of it."},
            "kind": {"type": ["string", "null"]}, "action_type": {"type": ["string", "null"]},
            "status": {"type": "string", "enum": list(STATUSES)},
            "reason": {"type": ["string", "null"], "description": "A code, for example target_changed."},
            "edited": {"type": "boolean", "description": "Whether the owner changed the text before deciding."},
            "sha256": {"type": ["string", "null"], "description": "The hash of the request as it was decided."},
        },
    },
}


class EventParams(RequestParams):
    name: str
    arguments: dict[str, Any] | None = None
    cursor: str | None = None


class PollParams(EventParams):
    max_age_ms: Annotated[StrictInt, Field(ge=0)] | None = None
    max_events: Annotated[StrictInt, Field(ge=1)] | None = None


class Delivery(BaseModel):
    mode: str = "webhook"
    url: str
    secret: str = Field("", repr=False)


class SubscribeParams(EventParams):
    delivery: Delivery
    max_age_ms: Annotated[StrictInt, Field(ge=0)] | None = None
    ttl_ms: Annotated[StrictInt, Field(ge=0)] | None = None


class UnsubscribeParams(EventParams):
    delivery: Delivery


def _check(ctx: Any, params: EventParams, header_optional: bool = False) -> dict[str, Any]:
    """What every request that names an event type must pass. Returns its arguments.

    Over HTTP the Mcp-Name header must repeat the name (SEP-3415, "Routing Headers"); the SDK checks that for its own methods only.
    header_optional: a missing one passes, a wrong one does not. Hermes Agent 1.0.8 subscribes without it."""
    header = ctx.request.headers.get(MCP_NAME_HEADER) if ctx.request is not None else None
    if ctx.request is not None and not (header is None and header_optional) and decode_header_value(header) != params.name:
        raise MCPError(HEADER_MISMATCH, "The Mcp-Name header is missing or is not the event name in the request.")
    if params.name not in (NAME, STATUS):
        raise MCPError(NOT_FOUND, "No such event type. events/list names those there are.", {"kind": "event"})
    import jsonschema          # as in actions.py: loaded only when it is used
    arguments = params.arguments or {}
    problem = next(jsonschema.Draft202012Validator(INPUT_SCHEMA if params.name == NAME else STATUS_TYPE["inputSchema"]).iter_errors(arguments), None)
    if problem is not None:
        raise MCPError(INVALID_PARAMS, f"The arguments do not match the event type's inputSchema: {problem.message[:200]}")
    return arguments


def _gated(handler: Any) -> Any:
    """The handler for clients that speak a revision in VERSIONS; for any other the method does not exist."""
    async def call(ctx: Any, params: Any) -> Any:
        if ctx.protocol_version not in VERSIONS:
            raise MCPError(METHOD_NOT_FOUND, "Method not found", ctx.method)
        return await handler(ctx, params)
    return call


def _client() -> str | None:
    """The app behind this request, by the token the SDK verified."""
    token = get_access_token()
    return getattr(token, "client_id", None) or None


def _category(error: str | None) -> str | None:
    """notices.py's error code as one of the categories SEP-3415 allows."""
    if not error:
        return None
    if error.startswith("http_"):
        return "http_5xx" if error >= "http_5" else "http_4xx"
    return {"timeout": "timeout", "resolve_timeout": "timeout", "tls_failed": "tls_error"}.get(error, "connection_refused")


class DeliveryEvents(Extension):
    identifier = "io.modelcontextprotocol/events"

    def __init__(self, store: Any, notices: NoticeService | None = None, record: Callable[[str, str, list[str]], None] | None = None):
        """store: the approval store. notices: what reads the ledger and delivers; without it there is only delivery.failed.
        record("subscribed" | "unsubscribed", host, statuses) writes a line of the activity log for the calling app."""
        self.store, self.notices = store, notices
        self.record = record or (lambda what, host, statuses: None)

    def methods(self) -> list[MethodBinding]:
        return [MethodBinding("events/list", PaginatedRequestParams, self._list, VERSIONS),
                MethodBinding("events/poll", PollParams, self._poll, VERSIONS),
                MethodBinding("events/stream", EventParams, self._stream, VERSIONS),
                MethodBinding("events/subscribe", SubscribeParams, self._subscribe, VERSIONS),
                MethodBinding("events/unsubscribe", UnsubscribeParams, self._unsubscribe, VERSIONS)]

    def attach(self, server: Any) -> None:
        """Serve the methods on a low-level server that is already built, and say so in its capabilities. MCPServer takes
        extensions only when it is made, which is before the gate exists, and how it applies them differs between SDK versions."""
        for m in self.methods():
            server.add_request_handler(m.method, m.params_type, _gated(m.handler))
        server.extensions[self.identifier] = self.settings()

    def _webhooks(self) -> bool:
        return self.notices is not None and bool(self.notices.hosts)

    async def _list(self, ctx: Any, params: PaginatedRequestParams) -> dict[str, Any]:
        if params.cursor is not None:
            raise MCPError(INVALID_PARAMS, "There is one page of event types, so no cursor is valid.")
        status = [{**STATUS_TYPE, "delivery": ["poll", "webhook"] if self._webhooks() else ["poll"]}] if self.notices is not None else []
        return {"resultType": "complete", "events": [*status, EVENT_TYPE]}

    def _known(self, ctx: Any, params: EventParams, header_optional: bool = False) -> dict[str, Any]:
        arguments = _check(ctx, params, header_optional)
        if params.name == STATUS and self.notices is None:
            raise MCPError(NOT_FOUND, "No such event type. events/list names those there are.", {"kind": "event"})
        return arguments

    async def _stream(self, ctx: Any, params: EventParams) -> dict[str, Any]:
        self._known(ctx, params)
        raise MCPError(UNSUPPORTED, "This server does not stream events. events/list names how each type is delivered.",
                       {"feature": "deliveryMode", "value": "push"})

    async def _poll(self, ctx: Any, params: PollParams) -> dict[str, Any]:
        arguments = self._known(ctx, params)
        read = self.poll if params.name == NAME else self.poll_status
        return await self._run(read, arguments, params.cursor, params.max_age_ms, params.max_events)

    async def _run(self, fn: Any, *args: Any) -> Any:
        try:
            return await anyio.to_thread.run_sync(fn, *args)
        except (sqlite3.Error, OSError) as e:
            raise MCPError(INTERNAL_ERROR, "The approval store could not be used just now. Try again later.") from e

    def _webhook_call(self, ctx: Any, params: SubscribeParams | UnsubscribeParams) -> tuple[dict[str, Any], str]:
        """What subscribe and unsubscribe check first. Returns (arguments, client id)."""
        arguments = self._known(ctx, params, header_optional=True)
        if params.delivery.mode != "webhook" or params.name != STATUS or not self._webhooks():
            raise MCPError(UNSUPPORTED, "This event type is not delivered that way here. events/list names how each type is delivered.",
                           {"feature": "deliveryMode", "value": params.delivery.mode[:40]})
        client = _client()
        if client is None:
            raise MCPError(FORBIDDEN, "A webhook subscription needs a signed-in app.")
        return arguments, client

    async def _subscribe(self, ctx: Any, params: SubscribeParams) -> dict[str, Any]:
        arguments, client = self._webhook_call(ctx, params)
        got = await self._run(self.subscribe, client, arguments, params)
        if got.pop("new"):
            self.record("subscribed", _host_of(params.delivery.url), arguments.get("statuses") or list(DECIDED))
        return got

    def subscribe(self, client: str, arguments: dict[str, Any], params: SubscribeParams) -> dict[str, Any]:
        d = params.delivery
        try:
            got = self.notices.subscribe(client, d.url, arguments, d.secret, cursor=params.cursor,
                                         ttl=None if params.ttl_ms is None else params.ttl_ms / 1000,
                                         max_age=None if params.max_age_ms is None else params.max_age_ms / 1000)
        except HostNotAllowed as e:
            raise MCPError(FORBIDDEN, "The owner has not allowed the callback's host (NOTICE_HOSTS).", {"reason": "callback_host"}) from e
        except TooMany as e:
            raise MCPError(EXHAUSTED, "There are too many subscriptions.", {"limit": "subscriptions", "max": MAX_SUBSCRIPTIONS}) from e
        except ValueError as e:
            raise MCPError(INVALID_PARAMS, str(e)) from e
        out = {"resultType": "complete", "id": got["id"], "refreshBefore": _iso_ms(got["until"]), "cursor": got["cursor"],
               "truncated": got["truncated"], "new": got["new"]}
        if (st := got["status"]) is not None:
            out["deliveryStatus"] = {"active": True, "lastDeliveryAt": _iso_ms(st["last_ok_at"]) if st["last_ok_at"] else None,
                                     "lastError": _category(st["last_error"]),
                                     **({"failedSince": _iso_ms(st["failing_since"])} if st["failing_since"] else {})}
        return out

    async def _unsubscribe(self, ctx: Any, params: UnsubscribeParams) -> dict[str, Any]:
        arguments, client = self._webhook_call(ctx, params)
        if not await self._run(self.notices.unsubscribe, client, params.delivery.url, arguments):
            raise MCPError(NOT_FOUND, "There is no such subscription.", {"kind": "subscription"})
        self.record("unsubscribed", _host_of(params.delivery.url), [])
        return {"resultType": "complete"}

    def poll_status(self, arguments: dict[str, Any], cursor: str | None = None, max_age_ms: int | None = None,
                    max_events: int | None = None) -> dict[str, Any]:
        """One events/poll result for approval.status, with the cursors of approval_status(since=...)."""
        got = self.notices.poll(arguments, cursor, min(max_events or DEFAULT_EVENTS, MAX_EVENTS),
                                None if max_age_ms is None else max_age_ms / 1000)
        return {"resultType": "complete", "events": got["events"], "cursor": got["cursor"], "truncated": got["truncated"],
                "hasMore": got["more"], "nextPollMs": NEXT_POLL_MS}

    def poll(self, arguments: dict[str, Any], cursor: str | None = None, max_age_ms: int | None = None,
             max_events: int | None = None) -> dict[str, Any]:
        """One events/poll result for delivery.failed. No cursor starts from now. A cursor this server did not give out, or one that lies before what
        is still kept, answers truncated with a fresh cursor, never an error."""
        match = _CURSOR.fullmatch(cursor) if cursor is not None else None
        rows, seq, more, skipped = self.store.failures_after(
            int(match[1]) if match else None, min(max_events or DEFAULT_EVENTS, MAX_EVENTS),
            arguments.get("action_types") or (), arguments.get("outcomes") or (),
            time.time() - max_age_ms / 1000 if match and max_age_ms is not None else None)
        return {"resultType": "complete", "events": [occurrence(r) for r in rows], "cursor": f"d{seq}",
                "truncated": skipped or (cursor is not None and match is None), "hasMore": more, "nextPollMs": NEXT_POLL_MS}


def occurrence(row: dict[str, Any]) -> dict[str, Any]:
    """The event for one row, built from its fields by name."""
    return {"eventId": row["event_id"], "name": NAME, "timestamp": _iso_ms(row["at"]),
            "data": {"id": row["request_id"], "action_type": row["action_type"], "outcome": row["outcome"], "attempt": row["attempt"]}}
