"""MCP events: a client that supports them can watch for deliveries that failed (docs/SENDGATE.md, "MCP events").

The protocol is the Events extension, SEP-3415 (`io.modelcontextprotocol/events`, beta, protocol revision 2026-07-28 and later):
https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/seps/3415-events-extension.md. The Python SDK does not have it
yet, so this module serves its methods through the SDK's extension API.

One event type, `delivery.failed`: the owner (or one of the owner's standing rules) approved a request and the attempt to carry it
out ended

- `failed`: it provably never went out, and the request waits for the owner again (or has expired), or
- `unclear`: it may have gone out; it is never sent again. A request that a stop of the server interrupted reads unclear too.

It covers every action type (iMessage, Beeper with the networks behind it, mail, calendar, gateway actions), because all of them
are carried out in one place (external.py, release). A Mac or a gateway that cannot be reached when the owner approves is a failed
attempt too. What the gate stops on purpose is none: a hold, a list that no longer allows it, a target its recheck finds changed.

What an event says: the request's id, action type, outcome, attempt number and time. Never a text, title, recipient, chat, network
or an executor's own words. approval_status(id=...) says more, to the same callers.

Delivery is poll only. Push needs a response that streams, and this server answers with one JSON body by default
(MCP_JSON_RESPONSE); webhooks to receivers exist already, chosen by the owner (notices.py). A subscription is only the client's
own cursor: the server keeps nothing per client. The events are rows of the approval store, so a cursor survives a restart, and
an event lives as long as its request's row (AUDIT_KEEP_DAYS). Polls are not written to the activity log, and like approval_status
they are answered while the owner has paused the server.
"""
from __future__ import annotations

import re
import sqlite3
import time
from typing import Annotated, Any

import anyio.to_thread
from mcp.server.extension import Extension, MethodBinding
from mcp.shared.exceptions import MCPError
from mcp.shared.inbound import MCP_NAME_HEADER, decode_header_value
from mcp_types import HEADER_MISMATCH, INTERNAL_ERROR, INVALID_PARAMS, PaginatedRequestParams, RequestParams
from pydantic import Field, StrictInt

from .notices import _iso_ms

NAME = "delivery.failed"
VERSIONS = frozenset({"2026-07-28"})
NOT_FOUND, UNSUPPORTED = -32023, -32026          # SEP-3415, "Error Handling"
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


class EventParams(RequestParams):
    name: str
    arguments: dict[str, Any] | None = None
    cursor: str | None = None


class PollParams(EventParams):
    max_age_ms: Annotated[StrictInt, Field(ge=0)] | None = None
    max_events: Annotated[StrictInt, Field(ge=1)] | None = None


def _check(ctx: Any, params: EventParams) -> dict[str, Any]:
    """What every request that names an event type must pass. Returns its arguments.

    Over HTTP the Mcp-Name header must repeat the name (SEP-3415, "Routing Headers"); the SDK checks that for its own methods only."""
    if ctx.request is not None and decode_header_value(ctx.request.headers.get(MCP_NAME_HEADER)) != params.name:
        raise MCPError(HEADER_MISMATCH, "The Mcp-Name header is missing or is not the event name in the request.")
    if params.name != NAME:
        raise MCPError(NOT_FOUND, "No such event type. events/list names those there are.", {"kind": "event"})
    import jsonschema          # as in actions.py: loaded only when it is used
    arguments = params.arguments or {}
    problem = next(jsonschema.Draft202012Validator(INPUT_SCHEMA).iter_errors(arguments), None)
    if problem is not None:
        raise MCPError(INVALID_PARAMS, f"The arguments do not match the event type's inputSchema: {problem.message[:200]}")
    return arguments


class DeliveryEvents(Extension):
    identifier = "io.modelcontextprotocol/events"

    def __init__(self, store: Any):
        self.store = store

    def methods(self) -> list[MethodBinding]:
        return [MethodBinding("events/list", PaginatedRequestParams, self._list, VERSIONS),
                MethodBinding("events/poll", PollParams, self._poll, VERSIONS),
                MethodBinding("events/stream", EventParams, self._not_offered("push"), VERSIONS),
                MethodBinding("events/subscribe", EventParams, self._not_offered("webhook"), VERSIONS)]

    async def _list(self, ctx: Any, params: PaginatedRequestParams) -> dict[str, Any]:
        if params.cursor is not None:
            raise MCPError(INVALID_PARAMS, "There is one page of event types, so no cursor is valid.")
        return {"resultType": "complete", "events": [EVENT_TYPE]}

    def _not_offered(self, mode: str) -> Any:
        async def refuse(ctx: Any, params: EventParams) -> dict[str, Any]:
            _check(ctx, params)
            raise MCPError(UNSUPPORTED, "This server delivers events by events/poll only.", {"feature": "deliveryMode", "value": mode})
        return refuse

    async def _poll(self, ctx: Any, params: PollParams) -> dict[str, Any]:
        arguments = _check(ctx, params)
        try:
            return await anyio.to_thread.run_sync(self.poll, arguments, params.cursor, params.max_age_ms, params.max_events)
        except sqlite3.Error as e:
            raise MCPError(INTERNAL_ERROR, "The approval store could not be read just now. Poll again later.") from e

    def poll(self, arguments: dict[str, Any], cursor: str | None = None, max_age_ms: int | None = None,
             max_events: int | None = None) -> dict[str, Any]:
        """One events/poll result. No cursor starts from now. A cursor this server did not give out, or one that lies before what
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
