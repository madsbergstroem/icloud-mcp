"""Sections inside a reminders list and subtasks under a reminder: what the server sends to the Mac, what it refuses
before the Mac is asked, and how the results come back. Both features live in the private ReminderKit bridge on the
Mac (helper 0.9.7); EventKit has neither, which the CHANGELOG entry for 0.9.0 said in so many words."""
import asyncio
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from icloud_mcp.config import Settings
from icloud_mcp.server import create_server


@pytest.fixture
def s(tmp_path, monkeypatch):
    for k, v in dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="test-app-password", DATA_DIR=str(tmp_path),
                     MCP_PUBLIC_URL="https://mcp.example.com", MCP_OWNER_PASSWORD="x" * 16, BRIDGE_TOKEN="t" * 40,
                     ENABLE_REMINDERS="true").items():
        monkeypatch.setenv(k, v)
    return Settings.from_env()


def run(s, tool, args, answer=None):
    seen = []

    async def go():
        mcp, _ = create_server(s)
        mcp._icloud_bridge.call = lambda op, a=None: seen.append((op, a)) or (answer(op, a) if callable(answer) else answer)
        r = await mcp.call_tool(tool, args)
        return json.loads(r.content[0].text)
    return asyncio.run(go()), seen


def test_list_sections_crosses_the_bridge_and_carries_the_notice(s):
    out, seen = run(s, "reminders_list_sections", {"list_id": "L1"},
                    {"list": "Groceries", "list_id": "L1", "account": "iCloud", "memberships_available": True,
                     "sections": [{"id": "S1", "name": "Produce", "reminder_ids": ["R1"]}]})
    assert seen == [("reminder_sections", {"list_id": "L1"})]
    assert out["sections"] == [{"id": "S1", "name": "Produce", "reminder_ids": ["R1"]}]
    assert out["memberships_available"] is True and "notice" in out


def test_create_section_sends_name_and_list(s):
    out, seen = run(s, "reminders_create_section", {"name": "Produce", "list_name": "Groceries"}, {"id": "S1", "name": "Produce"})
    assert seen == [("reminder_section_create", {"name": "Produce", "list": "Groceries"})]
    assert out == {"created": {"id": "S1", "name": "Produce"}}


def test_create_reminder_can_go_straight_into_a_section(s):
    _, seen = run(s, "reminders_create_reminder", {"title": "Bananas", "section_id": "S1"}, {"id": "R1"})
    assert seen == [("reminder_create", {"title": "Bananas", "section_id": "S1"})]
    _, seen = run(s, "reminders_create_reminder", {"title": "Bananas", "section_name": "Produce"}, {"id": "R1"})
    assert seen == [("reminder_create", {"title": "Bananas", "section": "Produce"})]
    _, seen = run(s, "reminders_create_reminder", {"title": "Bananas"}, {"id": "R1"})
    assert seen == [("reminder_create", {"title": "Bananas"})]          # no section keys at all when none was given


def test_set_reminder_section_needs_a_target(s):
    with pytest.raises(ToolError, match="section_name or section_id"):
        run(s, "reminders_move_reminder_to_section", {"id": "R1"}, {"id": "R1"})
    _, seen = run(s, "reminders_move_reminder_to_section", {"id": "R1", "section_id": "S1"}, {"id": "R1", "section_id": "S1"})
    assert seen == [("reminder_section_set", {"id": "R1", "section_id": "S1"})]
    _, seen = run(s, "reminders_move_reminder_to_section", {"id": "R1", "clear_section": True}, {"id": "R1"})
    assert seen == [("reminder_section_set", {"id": "R1", "clear_section": True})]


def test_subtasks_list_and_create(s):
    out, seen = run(s, "reminders_list_subtasks", {"id": "R1"},
                    {"id": "R1", "subtasks": [{"id": "R2", "title": "Step one", "completed": False, "parent_id": "R1"}]})
    assert seen == [("reminder_subtasks", {"id": "R1"})]
    assert out["subtasks"][0]["parent_id"] == "R1"
    out, seen = run(s, "reminders_create_subtask", {"parent_id": "R1", "title": "Step two", "due": "2026-10-01", "priority": 1},
                    {"id": "R3", "title": "Step two", "parent_id": "R1"})
    assert seen == [("reminder_subtask_create", {"id": "R1", "title": "Step two", "due": "2026-10-01", "priority": 1})]
    assert out["created"]["parent_id"] == "R1"


def test_the_new_ops_are_in_both_ops_tables():
    import icloud_mcp.bridge as bridge_mod
    for op in ("reminder_sections", "reminder_section_create", "reminder_section_set", "reminder_subtasks", "reminder_subtask_create"):
        assert op in bridge_mod.OPS
    assert set(bridge_mod.OPS["reminder_create"]) >= {"section", "section_id"}
